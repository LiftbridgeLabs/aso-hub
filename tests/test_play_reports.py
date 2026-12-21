import dataclasses
import datetime as dt
import io
import re
import zipfile
from urllib.parse import unquote

import httpx
from fastapi.testclient import TestClient
from test_play import KEY

from aso_hub import db, play, play_reports, web

PKG = "com.example.lumen"
BUCKET = "pubsite_prod_1"


def utf16(text: str) -> bytes:
    return text.encode("utf-16")  # with a byte-order mark, as Play writes them


def zipped(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, "﻿" + text)
    return buf.getvalue()


INSTALLS = ("Date,Package name,Daily Device Installs,Daily Device Uninstalls,Daily Device Upgrades,Total User Installs,"
            "Daily User Installs,Daily User Uninstalls,Active Device Installs,Install events,Update events,"
            "Uninstall events\n"
            f"2026-10-25,{PKG},0,0,0,0,0,0,44,0,0,0\n"
            f"2026-10-26,{PKG},2,0,0,0,2,1,40,2,0,2\n")
COUNTRY = ("Date,Package name,Country,Daily Device Installs,Daily Device Uninstalls,Daily Device Upgrades,Total User "
           "Installs,Daily User Installs,Daily User Uninstalls,Active Device Installs,Install events,Update events,"
           "Uninstall events\n"
           f"2026-10-26,{PKG},US,1,0,0,0,1,1,12,1,0,1\n"
           f"2026-10-26,{PKG},SE,1,0,0,0,1,0,1,1,0,0\n")
STORE = ("Date,Package name,Country / region,Store listing acquisitions,Store listing visitors,"
         "Store listing conversion rate\n"
         f"2026-10-24,{PKG},Other,2,8,0.25\n"
         f"2026-10-24,{PKG},US,1,4,0.25\n")
SALES = ("Order Number,Order Charged Date,Financial Status,Product Title,Package ID,Currency of Sale,Item Price,"
         "City of Buyer,Postal Code of Buyer\n"
         f"GPA.1,2026-10-26,Charged,Lumen Unlock,{PKG},DKK,25.60,Copenhagen,1000\n"
         f"GPA.2,2026-10-26,Charged,Lumen Unlock,{PKG},USD,3.99,Denver,80202\n"
         f"GPA.3,2026-10-27,Refund,Lumen Unlock,{PKG},USD,3.99,Denver,80202\n"
         "GPA.4,2026-10-26,Charged,Other app,com.example.other,USD,1.99,Austin,73301\n")
EARNINGS = ("Description,Transaction Date,Transaction Type,Package ID,Buyer Postal Code,Amount (Merchant Currency)\n"
            f"GPA.1,\"Sep 19, 2026\",Charge,{PKG},SW1A,3.90\n"
            f"GPA.1,\"Sep 19, 2026\",Google fee,{PKG},SW1A,-0.59\n")

FILES = {
    f"stats/installs/installs_{PKG}_202610_overview.csv": utf16(INSTALLS),
    f"stats/installs/installs_{PKG}_202610_country.csv": utf16(COUNTRY),
    f"stats/installs/installs_{PKG}_202610_device.csv": utf16("not read"),
    f"stats/store_performance/store_performance_{PKG}_202610_country.csv": utf16(STORE),
    "sales/salesreport_202610.zip": zipped("salesreport_202610.csv", SALES),
    "earnings/earnings_202609_1-1.zip": zipped("PlayApps_202609.csv", EARNINGS),
}


class FakeBucket:
    def __init__(self):
        self.files = dict(FILES)
        self.updated = dict.fromkeys(FILES, "2026-10-30T10:00:00Z")
        self.downloads = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        path = request.url.path
        if path.startswith("/v1beta1/"):
            return httpx.Response(200, json={"errorIssues": []})
        if path == f"/storage/v1/b/{BUCKET}/o":
            return httpx.Response(200, json={"items": [{"name": n, "updated": self.updated[n]} for n in self.files]})
        name = unquote(request.url.raw_path.decode().split("/o/", 1)[1].split("?")[0])
        self.downloads.append(name)
        return httpx.Response(200, content=self.files[name])


def setup(cfg, conn):
    bucket = FakeBucket()
    client = play.Client(KEY, transport=httpx.MockTransport(bucket))
    return dataclasses.replace(cfg, play_bucket=BUCKET), client, bucket


def test_reads_each_report_and_keeps_only_totals(cfg, conn):
    cfg, client, bucket = setup(cfg, conn)
    assert play_reports.pull(conn, cfg, client) == "read 5 report files and 0 reviews"  # the device file isn't needed
    app = cfg.app("lumen-android")
    assert play_reports.daily(conn, app, "user_installs") == {"2026-10-25": 0, "2026-10-26": 2}
    assert play_reports.daily(conn, app, "user_installs", "US") == {"2026-10-26": 1}
    assert play_reports.daily(conn, app, "visitors") == {"2026-10-24": 12}      # summed over countries
    assert play_reports.daily(conn, app, "purchases") == {"2026-10-26": 2}      # other apps' orders left out
    assert play_reports.daily(conn, app, "refunds") == {"2026-10-27": 1}
    assert play_reports.daily(conn, app, "earnings_net_usd") == {"2026-09-01": 3.31}
    stored = " ".join(str(v) for r in conn.execute("SELECT * FROM play_rows") for v in tuple(r))
    assert "Denver" not in stored and "80202" not in stored and "SW1A" not in stored


def test_unchanged_files_are_skipped_and_rewritten_ones_replaced(cfg, conn):
    cfg, client, bucket = setup(cfg, conn)
    play_reports.pull(conn, cfg, client)
    bucket.downloads.clear()
    assert play_reports.pull(conn, cfg, client) == "read 0 report files and 0 reviews"
    name = f"stats/installs/installs_{PKG}_202610_overview.csv"
    bucket.files[name] = utf16(INSTALLS.replace(f"2026-10-26,{PKG},2,0,0,0,2,1", f"2026-10-26,{PKG},3,0,0,0,3,1"))
    bucket.updated[name] = "2026-10-31T10:00:00Z"
    assert play_reports.pull(conn, cfg, client) == "read 1 report file and 0 reviews"
    # replaced, not added to
    assert play_reports.daily(conn, cfg.app("lumen-android"), "user_installs")["2026-10-26"] == 3


def test_play_pull_reads_reports_after_crashes(cfg, conn):
    cfg, client, bucket = setup(cfg, conn)
    assert play.pull(conn, cfg, client) == "read 0 crash and ANR issues; read 5 report files and 0 reviews"


def test_android_page_shows_play_numbers(cfg):
    conn = db.connect(cfg.database_path)
    cfg2, client, _ = setup(cfg, conn)
    play_reports.pull(conn, cfg2, client)
    conn.close()
    page = TestClient(web.app)
    text = " ".join(page.get("/apps/lumen-android").text.split())
    assert "7 days to Oct 26" in text and "Store listing visitors" in text and "Devices with Lumen" in text
    assert "$3.31" in text and "Sep 2026" in text
    assert "Installs by country" in text and "United States 1 50.0%" in " ".join(
        re.sub(r"<[^>]+>", " ", page.get("/apps/lumen-android").text).split())
    home = " ".join(re.sub(r"<[^>]+>", " ", page.get("/").text).split())
    assert "Lumen Google Play 2 to Oct 26" in home


def test_a_new_app_rereads_the_account_wide_files(cfg, conn):
    cfg, client, bucket = setup(cfg, conn)
    play_reports.pull(conn, cfg, client)
    extra = dataclasses.replace(cfg.app("lumen-android"), slug="other-android", google_package="com.example.other")
    cfg = dataclasses.replace(cfg, apps=[*cfg.apps, extra])
    bucket.downloads.clear()
    play_reports.pull(conn, cfg, client)
    assert "sales/salesreport_202610.zip" in bucket.downloads
    assert play_reports.daily(conn, extra, "purchases") == {"2026-10-26": 1}


def test_other_country_header_spellings():
    raw = utf16("Date,Package name,Country/region,Store listing acquisitions,Store listing visitors\n"
                f"2026-10-24,{PKG},US,1,4\n")
    rows = play_reports.parse(f"stats/store_performance/store_performance_{PKG}_202610_country.csv", raw, PKG)
    assert ("2026-10-24", "US", "visitors", 4.0) in rows


REVIEW_COLUMNS = ("Package Name,App Version Code,App Version Name,Reviewer Language,Device,"
                  "Review Submit Date and Time,Review Submit Millis Since Epoch,Review Last Update Date and Time,"
                  "Review Last Update Millis Since Epoch,Star Rating,Review Title,Review Text,"
                  "Developer Reply Date and Time,Developer Reply Millis Since Epoch,Developer Reply Text,Review Link\n")
REVIEWS_OCT = REVIEW_COLUMNS + (
    f"{PKG},21,1.0,en,tegu,2026-10-23T05:26:39Z,1792733199540,2026-10-23T05:26:39Z,1792733199540,5,,"
    "Works with my server,2026-10-29T10:37:52Z,1793270272899,Thanks for the review!,http://play.google.com/console\n"
    f"{PKG},21,1.0,de,a16x,2026-10-25T08:00:00Z,1792915200000,2026-10-25T08:00:00Z,1792915200000,2,,"
    "Stürzt beim Start ab,,,,http://play.google.com/console\n")
REVIEWS_NOV = REVIEW_COLUMNS + (
    f"{PKG},31,1.0,en,XQ-BQ72,2026-10-27T07:07:52Z,1793084872693,2026-10-27T07:07:52Z,1793084872693,1,,,,,,\n")


def with_reviews(bucket):
    bucket.files |= {f"reviews/reviews_{PKG}_202610.csv": utf16(REVIEWS_OCT),
                     f"reviews/reviews_{PKG}_202611.csv": utf16(REVIEWS_NOV),
                     "reviews/reviews_com.example.other_202611.csv": utf16(REVIEWS_NOV),
                     f"reviews/reviews_{PKG}_beta_202611.csv": utf16(REVIEWS_NOV)}  # another app, same start
    bucket.updated |= dict.fromkeys(bucket.files, "2026-10-30T10:00:00Z")


def test_play_review_files_cover_every_language_with_replies(cfg, conn):
    cfg, client, bucket = setup(cfg, conn)
    with_reviews(bucket)
    assert play_reports.pull(conn, cfg, client).endswith("and 3 reviews")  # the other app's file isn't read
    saved, _ = db.latest_snapshot(conn, "play_reviews", "lumen-android")
    newest, german, english = saved["reviews"]
    assert (newest["score"], newest["text"], newest["version"]) == (1, None, "1.0 (31)")
    assert (german["language"], german["text"], german["repliedAt"]) == ("de", "Stürzt beim Start ab", None)
    assert english["reviewedAt"] == "2026-10-23T05:26:39.540Z" and english["replyText"] == "Thanks for the review!"
    assert english["repliedAt"] == "2026-10-29T10:37:52.899Z"


def test_play_reviews_merge_with_asobeast_and_star_only_ratings_need_no_reply(cfg, monkeypatch):
    from aso_hub import asobeast, rules

    monkeypatch.setattr(rules, "_today", lambda: dt.date(2026, 10, 28))
    conn = db.connect(cfg.database_path)
    cfg2, client, bucket = setup(cfg, conn)
    with_reviews(bucket)
    play_reports.pull(conn, cfg2, client)
    with conn:
        db.save_snapshot(conn, "2026-10-28", "reviews", "lumen-android", {"reviews": [
            {"reviewId": "6efb3d7d", "userName": "Braithe", "score": 5, "title": None, "text": "Works with my server",
             "version": "1.0", "reviewedAt": "2026-10-23T05:26:39.540Z", "repliedAt": "2026-10-29T10:37:52.899Z",
             "replyText": "Thanks for the review!", "reply": None}]})
    merged = asobeast.saved_reviews(conn, cfg.app("lumen-android"))["reviews"]
    assert [(r["reviewId"], r["userName"]) for r in merged][2] == ("play-1792733199540", "Braithe")
    assert len(merged) == 3

    found = {f.title: f for f in rules.findings(
        dataclasses.replace(cfg, rules={n: r | {"enabled": n == "new_review"} for n, r in cfg.rules.items()}), conn)}
    assert found["New 2★ review"].kind == "do" and "Lumen (Android), Oct 25, German, version 1.0 (21)" in \
        found["New 2★ review"].detail
    assert found["New 1★ rating"].kind == "fyi" and "stars only" in found["New 1★ rating"].detail
    assert found["New 1★ rating"].post and not found["New 2★ review"].post  # the rating still posts to Discord
    conn.close()

    text = " ".join(TestClient(web.app).get("/reviews").text.split())
    assert "Stars only, no written review." in text and "German" in text and "Braithe" in text
    assert "Worth a reply (1)" in text                                       # the 2★ one, not the star-only one


def test_a_play_review_keeps_its_id_when_the_review_file_catches_up(cfg, conn):
    from aso_hub import asobeast

    app = cfg.app("lumen-android")
    seen_first = {"reviewId": "google-id", "userName": "Ana", "score": 2, "title": None, "text": "Crashes",
                  "reviewedAt": "2026-10-25T08:00:00.000Z", "repliedAt": None}
    with conn:
        db.save_snapshot(conn, "2026-10-25", "reviews", "lumen-android", {"reviews": [seen_first]})
    [before] = asobeast.saved_reviews(conn, app)["reviews"]
    cfg2, client, bucket = setup(cfg, conn)
    with_reviews(bucket)
    play_reports.pull(conn, cfg2, client)
    after = {r["reviewId"]: r for r in asobeast.saved_reviews(conn, app)["reviews"]}
    assert before["reviewId"] == "play-1792915200000" and after[before["reviewId"]]["userName"] == "Ana"


def test_the_hub_counts_play_ratings_when_google_shows_none(cfg):
    conn = db.connect(cfg.database_path)
    cfg2, client, bucket = setup(cfg, conn)
    with_reviews(bucket)
    # The 2-star review edited in November is in both months' files: counted once, as edited.
    edited = REVIEWS_OCT.splitlines()[2].replace(",2,,Stürzt", ",4,,Läuft jetzt").replace(
        "2026-10-25T08:00:00Z,1792915200000,2026-10-25T08:00:00Z,1792915200000",
        "2026-10-25T08:00:00Z,1792915200000,2026-11-02T08:00:00Z,1793606400000")
    bucket.files[f"reviews/reviews_{PKG}_202611.csv"] = utf16(REVIEWS_NOV + edited + "\n")
    play_reports.pull(conn, cfg2, client)
    with conn:
        db.save_snapshot(conn, "2026-10-28", "app", "lumen-android",
                         {"latestSnapshot": {"ratingAvg": None, "ratingCount": None}})
    conn.close()
    page = TestClient(web.app)

    def words(path):
        return " ".join(re.sub(r"<[^>]+>", " ", page.get(path).text).split())

    text = words("/apps/lumen-android")
    assert "3.33 ★ 3 ratings, every country, counted by the hub" in text   # (5 + 4 + 1) / 3
    assert "Läuft jetzt" in text and "Stürzt" not in text
    assert "3 ratings, every country, counted by the hub" in words("/reviews")

    conn = db.connect(cfg.database_path)
    with conn:  # once Google shows its own rating, that one is shown
        db.save_snapshot(conn, "2026-10-29", "app", "lumen-android",
                         {"latestSnapshot": {"ratingAvg": 4.2, "ratingCount": 12}})
    conn.close()
    assert "4.20 ★ 12 ratings, US store" in words("/apps/lumen-android")


def test_two_reviews_in_the_same_millisecond_both_count(cfg, conn):
    cfg, client, bucket = setup(cfg, conn)
    twin = REVIEWS_OCT.splitlines()[2].replace(",2,,Stürzt beim Start ab", ",3,,Ganz okay")
    bucket.files[f"reviews/reviews_{PKG}_202610.csv"] = utf16(REVIEWS_OCT + twin + "\n")
    bucket.updated[f"reviews/reviews_{PKG}_202610.csv"] = "2026-10-30T10:00:00Z"
    play_reports.pull(conn, cfg, client)
    saved, _ = db.latest_snapshot(conn, "play_reviews", "lumen-android")
    assert sorted(r["score"] for r in saved["reviews"]) == [2, 3, 5]
