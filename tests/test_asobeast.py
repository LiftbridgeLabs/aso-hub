import dataclasses
import datetime as dt

import httpx
import pytest
from fastapi.testclient import TestClient

from aso_hub import asobeast, db, rules, web
from conftest import add_sales_day

TODAY = dt.date(2026, 10, 28)
LUMEN = "1000000001"


def keyword(kid, text, source="MANUAL", position=10, depth=200):
    return {"keywordId": kid, "text": text, "country": "us", "source": source, "latestPosition": position,
            "latestDepth": depth, "previousPosition": position, "traffic": 2.0, "difficulty": 3.0, "tags": []}


def series(kid, text, positions, country="us", end="2026-10-27"):
    last = dt.date.fromisoformat(end)
    points = [{"date": (last - dt.timedelta(days=len(positions) - 1 - i)).isoformat(), "position": p, "depth": 200}
              for i, p in enumerate(positions)]
    return {"keywordId": kid, "text": text, "store": "APP_STORE", "country": country, "points": points}


class FakeAsoBeast:
    def __init__(self):
        self.calls = []
        self.fail_on = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if path == self.fail_on:
            return httpx.Response(500)
        details = {"a1": ("APP_STORE", LUMEN), "a2": ("GOOGLE_PLAY", "com.example.lumen"),
                   "x9": ("APP_STORE", "999")}
        if path == "/apps":
            return httpx.Response(200, json=[{"id": i} for i in details])
        if path.count("/") == 2 and path.startswith("/apps/"):
            store, sid = details[path.split("/")[2]]
            return httpx.Response(200, json={"store": store, "storeAppId": sid,
                                             "latestSnapshot": {"ratingAvg": 4.5, "ratingCount": 4}})
        if path == "/actions":
            return httpx.Response(200, json={"items": []})
        if path.endswith("/keywords"):
            return httpx.Response(200, json=[keyword("k1", "offline audiobook")])
        if path.endswith("/rankings"):
            return httpx.Response(200, json={"series": []})
        if path.endswith("/reviews"):
            return httpx.Response(200, json={"reviews": []})
        if path.endswith("/ratings-history"):
            return httpx.Response(200, json={"points": []})
        return httpx.Response(200, json={})


@pytest.fixture
def beast():
    return FakeAsoBeast()


@pytest.fixture
def client(beast):
    return asobeast.Client("http://asobeast-api:4000", "token", transport=httpx.MockTransport(beast))


def test_pull_matches_apps_by_store_id_and_saves_each_market(cfg, conn, client, beast):
    message = asobeast.pull(conn, cfg, client, TODAY)
    assert message == ("read 2 apps; not tracked in AsoBeast: Kettle (Apple), Tandem (Apple), Atlas (Apple), "
                       "Beacon (Android)")
    assert all(r.method == "GET" for r in beast.calls)
    assert db.latest_snapshot(conn, "ids", "all")[0] == {"lumen-ios": "a1", "lumen-android": "a2"}
    saved = {r["key"] for r in conn.execute("SELECT key FROM asobeast_snapshots WHERE kind = 'keywords'")}
    assert saved == {"lumen-ios:us", "lumen-ios:gb", "lumen-ios:de", "lumen-android:us"}
    assert {r.url.params["country"] for r in beast.calls if r.url.path == "/apps/a1/keywords"} == {"us", "gb", "de"}
    # Visibility and audit trends for the Monday post.
    kinds = {r["kind"] for r in conn.execute("SELECT kind FROM asobeast_snapshots WHERE key = 'all'")}
    assert {"portfolio", "portfolio_insights"} <= kinds


def test_failed_pull_saves_nothing(cfg, conn, client, beast):
    beast.fail_on = "/apps/a2/reviews"
    with pytest.raises(asobeast.AsoBeastError, match="500"):
        asobeast.pull(conn, cfg, client, TODAY)
    assert conn.execute("SELECT COUNT(*) FROM asobeast_snapshots").fetchone()[0] == 0


def test_refused_token_gives_a_plain_message(cfg, conn):
    client = asobeast.Client("http://x", "t", transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(asobeast.AsoBeastError, match="refused the hub's token"):
        asobeast.pull(conn, cfg, client, TODAY)


@pytest.mark.parametrize("kw, hidden", [
    (keyword("1", "player", "TITLE"), True),
    (keyword("2", "grimmory", "KEYWORD_FIELD"), True),
    (keyword("3", "audiobooks", "MANUAL"), False),          # you added it
    (keyword("4", "audiobook player", "TITLE"), False),     # more than one word
    (keyword("5", "lumen", "TITLE"), False),               # kept in config
])
def test_which_keywords_are_hidden(kw, hidden):
    prefs = {"hide_single_words": True, "keep_single_words": ["lumen"]}
    assert asobeast.is_hidden(kw, prefs) is hidden


def test_hiding_can_be_turned_off():
    assert not asobeast.is_hidden(keyword("1", "player", "TITLE"), {"hide_single_words": False})


def save(conn, kind, key, body, day="2026-10-28"):
    with conn:
        db.save_snapshot(conn, day, kind, key, body)


def only(cfg, *names):
    return dataclasses.replace(cfg, rules={n: r | {"enabled": n in names} for n, r in cfg.rules.items()})


def test_keyword_drop_fires_after_three_days_down(cfg, conn):
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "offline audiobook"), keyword("k2", "player", "TITLE")])
    save(conn, "rankings", "lumen-ios", {"series": [
        series("k1", "offline audiobook", [12, 10, 11, 12, 10, 11, 12, 30, 31, None]),  # down 3 days
        series("k2", "player", [5, 5, 5, 5, 5, 5, 5, 90, 90, 90]),  # hidden auto word: ignored
        series("k3", "hörbuch", [5, 5, 5, 5, 5, 5, 5, 90, 90, 90], country="fr"),  # not a tracked market
    ]})
    found = rules.findings(only(cfg, "keyword_drop"), conn)
    assert [(f.key, f.title) for f in found] == [("us:k1", "“offline audiobook” dropped in US")]
    detail = found[0].detail
    assert "usually #11 the week before, 15+ places lower on the last 3 checks (#30, #31, not in top 200)" in detail


def test_keyword_drop_quiet_when_it_recovers(cfg, conn):
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "offline audiobook")])
    save(conn, "rankings", "lumen-ios", {"series": [
        series("k1", "offline audiobook", [10, 10, 10, 10, 10, 10, 10, 30, 12, 31])]})
    assert rules.findings(only(cfg, "keyword_drop"), conn) == []


def test_keyword_drop_ignores_one_good_day(cfg, conn):
    # Usually around #42 with one day at #20: 50, 97, 53 is a swing, not a drop from #20.
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "audiobook shelf")])
    save(conn, "rankings", "lumen-ios", {"series": [
        series("k1", "audiobook shelf", [40, 42, 45, 20, 44, 41, 43, 50, 97, 53])]})
    assert rules.findings(only(cfg, "keyword_drop"), conn) == []


def test_keyword_drop_needs_a_full_week_before(cfg, conn):
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "audiobook shelf")])
    save(conn, "rankings", "lumen-ios", {"series": [series("k1", "audiobook shelf", [20, 50, 97, 53])]})
    assert rules.findings(only(cfg, "keyword_drop"), conn) == []


def test_searches_falling_together_are_one_whole_app_drop(cfg, conn):
    # Morrow, Dec 2026: unrelated searches fell 25-60 places on the same checks.
    save(conn, "keywords", "lumen-ios:us", [keyword(k, k) for k in ("k1", "k2", "k3", "k4")])
    save(conn, "rankings", "lumen-ios", {"series": [
        series("k1", "self hosted audiobook", [20, 21, 20, 22, 20, 21, 20, 46, 48, 53]),
        series("k2", "apple tv audiobook", [29, 30, 29, 29, 30, 29, 29, 61, 61, 60]),
        series("k3", "offline audiobook", [62, 63, 62, 59, 62, 63, 62, 115, 118, 129]),  # past the top 50
        series("k4", "morrow audiobook", [1] * 10),  # held
    ]})
    found = rules.findings(only(cfg, "keyword_drop"), conn)
    assert [(f.key, f.title, f.priority) for f in found] == [
        ("us:app", "Lumen (Apple) fell across 3 US searches", "high")]
    assert ("“self hosted audiobook” #20 → #53, “apple tv audiobook” #29 → #60, “offline audiobook” #62 → #129. "
            "Searches with different apps on top don't fall together") in found[0].detail


def test_two_drops_stay_separate(cfg, conn):
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "a"), keyword("k2", "b")])
    save(conn, "rankings", "lumen-ios", {"series": [
        series("k1", "self hosted audiobook", [20] * 7 + [46, 48, 53]),
        series("k2", "offline audiobook", [62] * 7 + [115, 118, 129])]})  # falls, but past the top 50
    # Two searches falling isn't the whole app; the one past the top 50 gets no to-do of its own.
    assert [f.key for f in rules.findings(only(cfg, "keyword_drop"), conn)] == ["us:k1"]


def test_falls_only_past_the_top_50_are_not_a_whole_app_drop(cfg, conn):
    save(conn, "keywords", "lumen-ios:us", [keyword(k, k) for k in ("k1", "k2", "k3")])
    save(conn, "rankings", "lumen-ios", {"series": [
        series(k, k, [70] * 7 + [120, 121, 122]) for k in ("k1", "k2", "k3")]})
    assert rules.findings(only(cfg, "keyword_drop"), conn) == []


def review(rid, score, day, replied=False):
    return {"reviewId": rid, "score": score, "title": "Nice", "text": "Works with my server.", "version": "1.12",
            "reviewedAt": f"{day}T10:00:00.000Z", "repliedAt": f"{day}T12:00:00.000Z" if replied else None}


def test_new_reviews_and_ratings(cfg, conn, monkeypatch):
    monkeypatch.setattr(rules, "_today", lambda: TODAY)
    save(conn, "reviews", "lumen-ios", {"reviews": [
        review("r1", 2, "2026-10-26"), review("r2", 5, "2026-10-25", replied=True), review("r3", 4, "2026-10-01")]})
    save(conn, "ratings", "lumen-ios", {"points": [
        {"date": "2026-10-25", "ratingAvg": 4.66667, "ratingCount": 3},
        {"date": "2026-10-26", "ratingAvg": 4.5, "ratingCount": 4}]})
    found = rules.findings(only(cfg, "new_review"), conn)
    assert [(f.rule, f.key, f.kind, f.priority) for f in found] == [
        ("new_review", "r1", "do", "medium"), ("new_rating", "2026-10-26", "fyi", "low")]
    assert "3 → 4 ratings" in found[1].detail


def test_low_downloads_names_keywords_that_fell(cfg, conn):
    from aso_hub import metrics

    for d in metrics.days_back("2026-10-27", 7):
        add_sales_day(conn, d, {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "offline audiobook")])
    save(conn, "rankings", "lumen-ios", {"series": [
        series("k1", "offline audiobook", [8, 8, 8, 9, 20, 25, 30, 30])]})
    found = rules.findings(only(cfg, "low_downloads"), conn)
    assert "“offline audiobook” #8 → #30" in found[0].detail


def test_app_page_shows_keywords_and_asobeast_actions(cfg):
    conn = db.connect(cfg.database_path)
    save(conn, "ids", "all", {"lumen-ios": "a1"})
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "offline audiobook", position=46),
                                             keyword("k2", "player", "TITLE", position=None)])
    save(conn, "compare", "lumen-ios", {"competitors": [{"id": "c1", "name": "Rival"}],
                                         "rows": [{"keywordId": "k1", "positions": {"c1": 4}}]})
    save(conn, "audit", "lumen-ios:us", {"fields": [{"field": "title", "value": "Lumen", "chars": 6, "limit": 30}],
                                          "coverage": [{"keywordId": "k1", "uncovered": False,
                                                        "fields": [{"field": "keywordField", "covered": True}]}]})
    save(conn, "actions", "all", {"items": [{
        "rule": "keyword.defend", "status": "OPEN", "priority": "medium", "impact": 39,
        "firstSeenAt": "2026-10-25T03:09:08Z", "scope": {"appId": "a1", "country": "us", "keywordText": "grimmory"},
        "evidence": {"yourPosition": 13, "previousPosition": 22}}]})
    conn.close()
    page = TestClient(web.app)

    text = page.get("/apps/lumen-ios").text
    assert "offline audiobook" in text and "Rival #4" in text and "Keyword field" in text
    assert "1 single word AsoBeast added from the listing" in text
    assert ">player<" not in text
    assert ">player <small>auto</small>" in page.get("/apps/lumen-ios?all=1").text

    actions = page.get("/actions").text
    assert "Defend a keyword" in actions
    assert "“grimmory” · US · you&#39;re #13 (was #22) · impact 39/100" in actions


def test_keyword_drop_ignores_keywords_that_were_far_down(cfg, conn):
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "rss news")])
    save(conn, "rankings", "lumen-ios", {"series": [
        series("k1", "rss news", [124, 124, 124, 124, 124, 124, 124, None, None, None])]})
    assert rules.findings(only(cfg, "keyword_drop"), conn) == []


def test_words_are_checked_across_fields_and_languages(cfg):
    conn = db.connect(cfg.database_path)
    save(conn, "keywords", "lumen-ios:us", [keyword("k1", "self hosted audiobook"),
                                             keyword("k2", "audiobookshelf app"),
                                             keyword("k3", "audiolibros gratis")])
    save(conn, "audit", "lumen-ios:us", {"fields": [
        {"field": "title", "value": "Lumen Audiobook Player", "indexed": True},
        {"field": "subtitle", "value": "For BookOrbit & Audiobookshelf", "indexed": True},
        {"field": "keywordField", "value": "self,hosted,carplay", "indexed": True},
        {"field": "description", "value": "an app that is gratis", "indexed": False}], "coverage": []})
    save(conn, "market", "lumen-ios:us", {"localizations": [
        {"localization": "en-US", "role": "default", "shipped": True, "phrases": ["self", "hosted"]},
        {"localization": "es-MX", "role": "additional", "shipped": True, "phrases": ["audiolibros"]},
        {"localization": "fr", "role": "additional", "shipped": False, "phrases": []}]})
    conn.close()
    text = " ".join(TestClient(web.app).get("/apps/lumen-ios").text.split())
    assert "all words, across fields" in text           # self + hosted (keyword field) + audiobook (title)
    assert "missing: app" in text
    assert "missing: gratis" in text                    # the description isn't searched
    assert "including the es-MX keyword field" in text


def test_review_says_where_to_reply(cfg, conn, monkeypatch):
    monkeypatch.setattr(rules, "_today", lambda: TODAY)
    save(conn, "reviews", "lumen-android", {"reviews": [review("r1", 2, "2026-10-26")]})
    [found] = rules.findings(only(cfg, "new_review"), conn)
    assert found.detail.endswith("Reply in Play Console (Ratings and reviews).")


def test_play_review_without_a_title_or_rating(cfg):
    conn = db.connect(cfg.database_path)
    save(conn, "app", "lumen-android", {"latestSnapshot": {"ratingAvg": None, "ratingCount": None}})
    save(conn, "reviews", "lumen-android", {"reviews": [review("r1", 5, "2026-10-26") | {"title": None}]})
    conn.close()
    text = TestClient(web.app).get("/apps/lumen-android").text
    assert "Works with my server." in text and "None" not in text
    assert "Google Play isn't showing a star rating yet." in text


@pytest.mark.parametrize("extra, state", [
    ({"repliedAt": None}, "open"),
    ({"repliedAt": "2026-10-27T10:00:00Z"}, "replied"),                        # a Google Play reply
    ({"repliedAt": None, "reply": {"text": "", "repliedAt": "2026-10-27T10:00:00Z"}}, "replied"),  # marked in AsoBeast
    ({"repliedAt": None, "reply": {"text": "Thanks!", "repliedAt": None}}, "draft"),
])
def test_reply_state(extra, state):
    assert asobeast.reply_state(review("r1", 5, "2026-10-26") | extra) == state


def test_a_review_marked_replied_raises_no_todo(cfg, conn, monkeypatch):
    monkeypatch.setattr(rules, "_today", lambda: TODAY)
    marked = review("r1", 2, "2026-10-26") | {"reply": {"text": "", "repliedAt": "2026-10-27T10:00:00Z"}}
    save(conn, "reviews", "lumen-ios", {"reviews": [marked]})
    assert rules.findings(only(cfg, "new_review"), conn) == []


def test_reviews_page_lists_every_app_and_filters(cfg):
    page = TestClient(web.app)
    assert "No reviews yet." in page.get("/reviews").text

    conn = db.connect(cfg.database_path)
    save(conn, "reviews", "lumen-ios", {"total": 140, "reviews": [
        review("r1", 5, "2026-08-01", replied=True) | {"title": "Old favorite"}]})
    save(conn, "reviews", "lumen-android", {"reviews": [
        review("r2", 2, "2026-10-26") | {"title": "Crashes <b>often</b>"}]})
    save(conn, "app", "lumen-ios", {"latestSnapshot": {"ratingAvg": 5, "ratingCount": 1}})  # the app page needs it
    conn.close()

    everything = page.get("/reviews").text
    assert everything.index("Crashes &lt;b&gt;often") < everything.index("Old favorite")  # newest first, escaped
    assert "All (2)" in everything and "Worth a reply (1)" in everything and "Only the newest are listed" in everything
    waiting = page.get("/reviews?needs_reply=1").text
    assert "Crashes" in waiting and "Old favorite" not in waiting
    assert "Reply in Play Console" in waiting
    assert "Old favorite" in page.get("/apps/lumen-ios").text


def test_only_poor_reviews_ask_for_a_reply(cfg, conn, monkeypatch):
    monkeypatch.setattr(rules, "_today", lambda: TODAY)
    save(conn, "reviews", "lumen-ios", {"reviews": [review("poor", 3, "2026-10-26"), review("good", 5, "2026-10-26")]})
    found = {f.key: f for f in rules.findings(only(cfg, "new_review"), conn)}
    assert (found["poor"].kind, found["poor"].priority) == ("do", "medium") and "Reply in" in found["poor"].detail
    assert (found["good"].kind, found["good"].priority) == ("fyi", "low") and "Reply in" not in found["good"].detail
    stricter = {n: r | {"reply_at_or_below": 5} for n, r in cfg.rules.items()}
    found = {f.key: f for f in rules.findings(dataclasses.replace(only(cfg, "new_review"), rules=stricter | {
        "new_review": cfg.rules["new_review"] | {"reply_at_or_below": 5}}), conn)}
    assert found["good"].kind == "do"


def test_reviews_page_marks_only_poor_ones(cfg):
    conn = db.connect(cfg.database_path)
    save(conn, "reviews", "lumen-ios", {"reviews": [
        review("a", 2, "2026-10-26") | {"title": "Broken"}, review("b", 5, "2026-10-27") | {"title": "Lovely"}]})
    conn.close()
    text = TestClient(web.app).get("/reviews").text
    assert "Worth a reply (1)" in text and text.count("no reply yet") == 1


def apple_review(rid, score, when, territory, user, reply=None):
    return {"reviewId": rid, "score": score, "title": "Setup issue", "text": "Keeps loading the start page.",
            "userName": user, "reviewedAt": when, "territory": territory, "appleReply": reply}


def test_apple_reviews_cover_every_country_and_keep_asobeast_drafts(cfg, conn, monkeypatch):
    monkeypatch.setattr(rules, "_today", lambda: TODAY)
    save(conn, "apple_reviews", "lumen-ios", {"total": 3, "reviews": [
        apple_review("x1", 1, "2026-10-26T18:13:17Z", "SVK", "Marek"),
        apple_review("x2", 4, "2026-10-18T18:48:08Z", "USA", "Billy")]})
    save(conn, "reviews", "lumen-ios", {"reviews": [
        review("14682698287", 4, "2026-10-18") | {"userName": "Billy", "reviewedAt": "2026-10-18T18:48:08.000Z",
                                                  "reply": {"text": "Great to hear", "repliedAt": None}},
        review("14616981649", 5, "2026-10-02") | {"userName": "Jason"}]})   # only AsoBeast has it
    merged = asobeast.saved_reviews(conn, cfg.apps[0])
    assert [r["userName"] for r in merged["reviews"]] == ["Marek", "Billy", "Jason"]
    assert merged["reviews"][1]["version"] == "1.12" and merged["reviews"][1]["reply"]["text"] == "Great to hear"
    assert merged["total"] == 3                                              # Apple's 3 cover AsoBeast's extra one

    [found] = [f for f in rules.findings(only(cfg, "new_review"), conn) if f.rule == "new_review"]
    assert found.key == "x1" and found.kind == "do" and "Lumen (Apple), Oct 26, Slovakia: “Setup issue”" in found.detail

    text = " ".join(TestClient(web.app).get("/reviews").text.split())
    assert "Marek · Slovakia" in text and "Draft: Great to hear" in text and "Jason" in text
    assert "Worth a reply (1)" in text


def test_a_reply_in_app_store_connect_counts_as_replied(cfg, conn, monkeypatch):
    monkeypatch.setattr(rules, "_today", lambda: TODAY)
    reply = {"text": "Could you email us?", "state": "PENDING_PUBLISH", "at": "2026-10-27T10:00:00Z"}
    save(conn, "apple_reviews", "lumen-ios", {"reviews": [
        apple_review("x1", 1, "2026-10-26T18:13:17Z", "SVK", "Marek", reply)]})
    assert rules.findings(only(cfg, "new_review"), conn) == []
    text = " ".join(TestClient(web.app).get("/reviews").text.split())
    assert "Worth a reply (0)" in text and "replied" in text
    assert "Your reply (Apple hasn't published it yet): Could you email us?" in text


def test_google_play_apps_keep_asobeast_reviews(cfg, conn):
    save(conn, "apple_reviews", "lumen-android", {"reviews": [
        apple_review("x1", 1, "2026-10-26T18:13:17Z", "SVK", "M")]})
    save(conn, "reviews", "lumen-android", {"reviews": [review("r1", 5, "2026-10-26")]})
    android = next(a for a in cfg.apps if a.slug == "lumen-android")
    assert [r["score"] for r in asobeast.saved_reviews(conn, android)["reviews"]] == [5]  # AsoBeast's, not Apple's


def test_an_ambiguous_copy_moves_no_reply_mark(cfg, conn):
    marked = {"text": "", "repliedAt": "2026-10-27T10:00:00Z"}
    save(conn, "apple_reviews", "lumen-ios", {"reviews": [
        apple_review("x1", 1, "2026-10-26T18:13:17Z", "SVK", "Sam"),
        apple_review("x2", 2, "2026-10-26T18:13:17Z", "SVK", "Sam")]})
    save(conn, "reviews", "lumen-ios", {"reviews": [
        review("b1", 2, "2026-10-26") | {"userName": "Sam", "reviewedAt": "2026-10-26T18:13:17.000Z",
                                         "reply": marked}]})
    merged = asobeast.saved_reviews(conn, cfg.apps[0])["reviews"]
    assert [asobeast.reply_state(r) for r in merged] == ["open", "open", "replied"]  # kept apart, none lost
