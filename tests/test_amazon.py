import io
import re
import zipfile
from urllib.parse import unquote_plus

import pytest
from fastapi.testclient import TestClient

from aso_hub import amazon, db, web

ASIN = "B0DEMO0001"  # Beacon (Amazon) in demo/config.toml
HEAD = ("Date,Device Type,Marketplace,App ASIN,App Name,Daily Installs (unique),Daily Install Events,"
        "Current User Installs\n")
ACTIVE = "Date,Device Type,Marketplace,App ASIN,App Name,Daily Active Users,Weekly Active Users,Monthly Active Users\n"
# Two days, two stores, and Amazon's own total rows.
WITH_TOTALS = HEAD + (f"12-01-2026,Fire TV,Amazon.com,{ASIN},Beacon,3,4,100\n"
                      f"12-01-2026,Fire TV,Amazon.co.uk,{ASIN},Beacon,1,1,20\n"
                      f"12-01-2026,ALL,ALL,{ASIN},Beacon,4,5,120\n"
                      f"12-02-2026,Fire TV,Amazon.com,{ASIN},Beacon,2,2,102\n"
                      f"12-02-2026,ALL,ALL,{ASIN},Beacon,2,2,122\n")

# Amazon's sales report: one row per transaction. A free app's downloads are purchases at 0.
SALES_HEAD = ("Transaction ID,Transaction Time,Transaction Type,Adjustment,ASIN,Vendor SKU,Title,Item Name,"
              "Item Type,In-App Subscription Term,In-App Subscription Status,Units,Usage Time,Marketplace,"
              "Marketplace Currency,Sales Price,Estimated Earning,Device Type,Country/Region Code\n")
SALES = SALES_HEAD + (
    f"t1,12/11/26 09:15:02 PST,Purchase,N,{ASIN},beacon,Beacon,Beacon,App,,,1,,Amazon.com,USD,0.00,0.00,Fire TV,US\n"
    f"t2,12/11/26 23:40:10 EST,Purchase,N,{ASIN},beacon,Beacon,Beacon,App,,,1,,Amazon.ca,CAD,0.00,0.00,Fire TV,CA\n"
    f"t3,12/12/26 10:00:00 PST,Purchase,N,B0DEMOGEMS,gems,Beacon,Gems,Consumable,,,5,,Amazon.com,USD,0.99,0.69,"
    "Fire TV,US\n"
    f"t4,12/13/26 08:00:00 PST,Purchase,N,{ASIN},beacon,Beacon,Beacon,App,,,1,,Amazon.com,USD,0.00,0.00,"
    "Fire Tablet,US\n"
    f"t5,12/14/26 08:00:00 PST,Refund,Y,{ASIN},beacon,Beacon,Beacon,App,,,1,,Amazon.com,USD,0.00,0.00,"
    "Fire Tablet,US\n")


def words(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_totals_use_amazons_all_rows_and_stores_leave_them_out(conn):
    assert amazon.save(conn, "acq.csv", WITH_TOTALS.encode()) == {
        "kind": "installs", "asins": [ASIN], "first": "2026-12-01", "last": "2026-12-02", "days": 2}
    assert amazon.daily(conn, ASIN, "installs") == {"2026-12-01": 4, "2026-12-02": 2}
    assert amazon.daily(conn, ASIN, "current_installs") == {"2026-12-01": 120, "2026-12-02": 122}
    assert amazon.by_store(conn, ASIN, "installs", "2026-12-01", "2026-12-02") == [("Amazon.com", 5),
                                                                                  ("Amazon.co.uk", 1)]


def test_without_total_rows_the_stores_and_devices_add_up(conn):
    text = HEAD + (f"12-01-2026,Fire TV,Amazon.com,{ASIN},Beacon,3,3,100\n"
                   f"12-01-2026,Fire Tablet,Amazon.com,{ASIN},Beacon,1,1,10\n"
                   f"12-01-2026,Fire TV,Amazon.de,{ASIN},Beacon,2,2,30\n")
    amazon.save(conn, "acq.csv", text.encode())
    assert amazon.daily(conn, ASIN, "installs") == {"2026-12-01": 6}
    assert amazon.by_store(conn, ASIN, "installs", "2026-12-01", "2026-12-01") == [("Amazon.com", 4),
                                                                                  ("Amazon.de", 2)]


def test_a_device_total_inside_a_store_counts_once(conn):
    text = HEAD + (f"12-01-2026,ALL,Amazon.com,{ASIN},Beacon,5,5,100\n"
                   f"12-01-2026,Fire TV,Amazon.com,{ASIN},Beacon,4,4,90\n"
                   f"12-01-2026,Fire Tablet,Amazon.com,{ASIN},Beacon,1,1,10\n")
    amazon.save(conn, "acq.csv", text.encode())
    assert amazon.daily(conn, ASIN, "installs") == {"2026-12-01": 5}
    assert amazon.by_store(conn, ASIN, "installs", "2026-12-01", "2026-12-01") == [("Amazon.com", 5)]


def test_each_store_uses_its_own_device_total(conn):
    text = HEAD + (f"12-01-2026,ALL,Amazon.com,{ASIN},Beacon,5,5,100\n"
                   f"12-01-2026,Fire TV,Amazon.com,{ASIN},Beacon,5,5,100\n"
                   f"12-01-2026,Fire TV,Amazon.co.uk,{ASIN},Beacon,7,7,10\n"
                   f"12-01-2026,Fire Tablet,Amazon.co.uk,{ASIN},Beacon,11,11,10\n")
    amazon.save(conn, "acq.csv", text.encode())
    assert amazon.daily(conn, ASIN, "installs") == {"2026-12-01": 23}


def test_a_cut_short_utf16_file_and_an_oversized_zip_are_refused(conn, monkeypatch):
    with pytest.raises(amazon.FileError, match="cut short"):
        amazon.save(conn, "x.csv", "Date".encode("utf-16")[:-1])
    monkeypatch.setattr(amazon, "UNZIPPED_LIMIT", 10_000)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.csv", HEAD + f"12-01-2026,ALL,ALL,{ASIN},Beacon,1,1,1\n" * 2_000)
    assert len(buf.getvalue()) < 10_000
    with pytest.raises(amazon.FileError, match="far bigger"):
        amazon.save(conn, "big.zip", buf.getvalue())


def test_a_newer_copy_of_the_month_replaces_its_days_and_kinds_stay_apart(conn):
    amazon.save(conn, "acq.csv", WITH_TOTALS.encode())
    amazon.save(conn, "active.csv", (ACTIVE + f"12-01-2026,ALL,ALL,{ASIN},Beacon,40,90,150\n").encode())
    newer = WITH_TOTALS.replace(f"12-02-2026,ALL,ALL,{ASIN},Beacon,2,2,122",
                                f"12-02-2026,ALL,ALL,{ASIN},Beacon,7,7,127")
    newer += f"12-03-2026,ALL,ALL,{ASIN},Beacon,1,1,128\n"
    amazon.save(conn, "acq (1).csv", newer.encode())
    assert amazon.daily(conn, ASIN, "installs") == {"2026-12-01": 4, "2026-12-02": 7, "2026-12-03": 1}
    assert amazon.daily(conn, ASIN, "dau") == {"2026-12-01": 40}  # the installs file left active users alone
    assert [f["name"] for f in amazon.uploads(conn)] == ["acq (1).csv", "active.csv", "acq.csv"]


def test_headers_dates_and_zip_files_amazon_might_send(conn):
    text = ("date,device type,marketplace,app asin,app name,DAILY INSTALLS (UNIQUE),Daily install events,"
            "Current user installs\r\n"
            f"2026-12-01,Fire TV,Amazon.com,{ASIN.lower()},Beacon,\"1,200\",3,9\r\n\r\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("acquisition_202612.csv", "﻿" + text)
    assert amazon.save(conn, "acq.zip", buf.getvalue())["days"] == 1
    assert amazon.daily(conn, ASIN, "installs") == {"2026-12-01": 1200}


@pytest.mark.parametrize(("text", "says"), [
    ("", "empty"),
    ("Review Date,Star Rating,Review Text,App ASIN\n12-01-2026,5,Great,B0DEMO0001\n", "reviews file"),
    ("Marketplace,Country/Region Code,Transaction Id,Units,Estimated Earnings\nAmazon.com,US,1,1,0.7\n",
     "earnings or payments"),
    (SALES_HEAD + "t1,12/11/26 09:15:02 PST,Purchase,N,not-an-asin,,Beacon,Beacon,App,,,1,,Amazon.com,USD,0,0,"
     "Fire TV,US\n", "ASIN"),
    (SALES_HEAD + "t1,12/41/26 09:15:02 PST,Purchase,N,B0DEMO0001,,Beacon,Beacon,App,,,1,,Amazon.com,USD,0,0,"
     "Fire TV,US\n", "date"),
    ("Something,Else\n1,2\n", "doesn't recognize"),
    (HEAD, "no rows"),
    (HEAD + "13-45-2026,Fire TV,Amazon.com,B0DEMO0001,Beacon,1,1,1\n", "date"),
    (HEAD + "12-01-2026,Fire TV,Amazon.com,not-an-asin,Beacon,1,1,1\n", "App ASIN"),
    (HEAD + "12-01-2026,Fire TV,Amazon.com,B0DEMO0001,Beacon,lots,1,1\n", "number"),
])
def test_files_the_hub_cant_read_say_why(conn, text, says):
    with pytest.raises(amazon.FileError, match=says):
        amazon.save(conn, "x.csv", text.encode())
    assert conn.execute("SELECT COUNT(*) FROM amazon_rows").fetchone()[0] == 0


@pytest.fixture
def hub(cfg):
    return TestClient(web.app, headers={"sec-fetch-site": "same-origin"}, follow_redirects=False)


def upload(hub, text: str, name: str = "acquisition.csv"):
    return hub.post("/settings/connections/amazon", files={"file": (name, text.encode(), "text/csv")})


def test_uploading_in_settings_shows_on_the_app_page_and_the_overview(cfg, hub):
    answer = upload(hub, WITH_TOTALS)
    assert answer.status_code == 303
    assert "Read Amazon's installs file, Dec 1 to Dec 2, for Beacon." in unquote_plus(answer.headers["location"])
    settings_page = words(hub.get("/settings/connections").text)
    assert "acquisition.csv Installs Dec 1 to Dec 2 Beacon" in settings_page

    page = words(hub.get("/apps/beacon-amazon").text)
    assert "Beacon (Amazon)" in page and "Amazon Appstore" in page
    assert "7 days to Dec 2" in page and "Installs 6" in page and "Devices with Beacon 122" in page
    assert "Installs by Amazon store" in page and "Amazon.com 5 83.3%" in page and "Amazon.co.uk 1 16.7%" in page
    assert "Daily active users – no engagement file yet" in page

    home = words(hub.get("/").text)
    assert "Beacon Amazon Appstore 6 to Dec 2" in home
    assert "Amazon: Dec" in home  # the side menu's Updated list


def test_an_upload_names_apps_missing_from_the_list(hub):
    answer = upload(hub, WITH_TOTALS.replace(ASIN, "B0OTHER001"))
    assert "B0OTHER001, which isn't on the app list" in unquote_plus(answer.headers["location"])


def test_a_wrong_or_missing_file_is_refused_on_the_page(hub):
    answer = upload(hub, "Something,Else\n1,2\n")
    assert answer.status_code == 400 and "doesn&#39;t recognize that file" in answer.text
    answer = hub.post("/settings/connections/amazon", files={"file": ("", b"", "application/octet-stream")})
    assert answer.status_code == 400 and "Choose a file first." in answer.text
    assert hub.post("/settings/connections/amazon", data={"file": "x"}).status_code == 400


def test_an_amazon_app_with_no_files_says_how_to_get_them(hub):
    page = words(hub.get("/apps/beacon-amazon").text)
    assert "No Amazon files yet" in page and "Download Center" in page
    assert "No Amazon acquisition or sales file uploaded yet." in words(hub.get("/").text)


def test_amazon_apps_are_added_by_asin(cfg, hub):
    answer = hub.post("/settings/apps/add", data={"name": "Bobcat", "store": "amazon", "store_id": "b0bobcat01",
                                                  "markets": "us"})
    assert answer.status_code == 303
    assert "Amazon files you upload" in unquote_plus(answer.headers["location"])
    conn = db.connect(cfg.database_path)
    saved = db.get_setting(conn, "apps")
    conn.close()
    assert saved == [{"slug": "bobcat-amazon", "name": "Bobcat", "store": "amazon", "markets": ["us"],
                      "amazon_asin": "B0BOBCAT01"}]
    assert "Bobcat (Amazon)" in words(hub.get("/settings/apps").text)
    refused = hub.post("/settings/apps/add",
                       data={"name": "X", "store": "amazon", "store_id": "B0SHORT", "markets": "us"})
    assert refused.status_code == 400 and "Amazon ASIN" in refused.text


def test_the_side_menu_lists_amazon_under_the_apps_name(hub):
    html = hub.get("/").text
    beacon = html[html.index('<p><span class="icon s"'):]
    assert re.search(r"Beacon</span></p>\s*<a href=\"/apps/beacon-android\">Google Play</a>\s*"
                     r"<a href=\"/apps/beacon-amazon\">Amazon Appstore</a>", beacon)


def test_a_sales_file_counts_the_apps_downloads(conn):
    assert amazon.save(conn, "sales.csv", SALES.encode()) == {
        "kind": "sales", "asins": [ASIN], "first": "2026-12-11", "last": "2026-12-14", "days": 3}
    # The in-app item is left out; the refund takes a download back on its own day.
    assert amazon.daily(conn, ASIN, "downloads") == {"2026-12-11": 2, "2026-12-13": 1, "2026-12-14": -1}
    assert amazon.install_metric(conn, ASIN) == "downloads"
    amazon.save(conn, "sales (1).csv", SALES.replace("t4,12/13/26", "t4,12/12/26").encode())
    assert amazon.daily(conn, ASIN, "downloads") == {"2026-12-11": 2, "2026-12-12": 1, "2026-12-14": -1}
    # One upload with two apps, each in its own month, replaces only those app-months.
    row = "t9,{} 08:00:00 PST,Purchase,N,{},o,O,O,App,,,1,,Amazon.com,USD,0,0,Fire TV,US\n"
    amazon.save(conn, "other.csv", (SALES_HEAD + row.format("11/02/26", "B0OTHER001")).encode())
    amazon.save(conn, "two.csv", (SALES_HEAD + row.format("12/05/26", "B0OTHER001")
                                  + row.format("11/20/26", ASIN)).encode())
    assert amazon.daily(conn, "B0OTHER001", "downloads") == {"2026-11-02": 1, "2026-12-05": 1}
    assert amazon.daily(conn, ASIN, "downloads") == {"2026-11-20": 1, "2026-12-11": 2, "2026-12-12": 1,
                                                     "2026-12-14": -1}
    amazon.save(conn, "acq.csv", WITH_TOTALS.encode())
    assert amazon.install_metric(conn, ASIN) == "installs"


def test_sales_and_other_files_go_up_one_at_a_time(conn):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("sales.csv", SALES)
        z.writestr("acquisition.csv", WITH_TOTALS)
    with pytest.raises(amazon.FileError, match="one at a time"):
        amazon.save(conn, "both.zip", buf.getvalue())


def test_arrows_reach_active_users_from_before_the_first_installs_file(hub, cfg):
    upload(hub, SALES, "sales.csv")
    conn = db.connect(cfg.database_path)
    with conn:
        conn.execute("INSERT INTO amazon_rows (date, asin, marketplace, device, metric, value) "
                     "VALUES ('2026-11-30', ?, 'Amazon.com', 'Fire TV', 'dau', 7)", (ASIN,))
    conn.close()
    page = words(hub.get("/apps/beacon-amazon?days=1&day=2026-11-30").text)
    # November has no installs file: unknown, not 0.
    assert "‹ Mon, Nov 30 ›" in page and "Downloads – no uploaded file covers this day" in page
    assert "Daily active users 7" in page
    assert "Beacon Amazon Appstore No uploaded file covers Nov 30" in words(hub.get("/?days=1&day=2026-11-30").text)


def test_downloads_from_sales_show_until_an_acquisition_file_is_in(hub):
    answer = upload(hub, SALES, "sales.csv")
    assert "Read Amazon's sales file, Dec 11 to Dec 14, for Beacon." in unquote_plus(answer.headers["location"])
    assert "sales.csv Sales Dec 11 to Dec 14 Beacon" in words(hub.get("/settings/connections").text)

    page = words(hub.get("/apps/beacon-amazon").text)
    assert "7 days to Dec 14" in page and "Downloads 2" in page
    assert "Install events" not in page and "Devices with Beacon" not in page
    assert "Downloads come from Amazon's sales report" in page
    # A sales file covers its whole month: a December day without a sale is 0.
    assert "Dec 14 -1 – Dec 13 1 – Dec 12 0 – Dec 11 2 – Dec 10 0 –" in page
    month = words(hub.get("/apps/beacon-amazon?days=30").text)
    assert "30 days to Dec 14" in month and "Dec 1 0 – Nov 30 – –" in month  # November: no file
    assert "Downloads by Amazon store" in page and "Amazon.com 1" in page and "Amazon.ca 1" in page
    assert "Beacon Amazon Appstore 2 to Dec 14" in words(hub.get("/").text)

    upload(hub, WITH_TOTALS)
    page = words(hub.get("/apps/beacon-amazon?days=7").text)  # the 30 days picked above stick, like in a browser
    assert "7 days to Dec 2" in page and "Installs 6" in page and "Devices with Beacon 122" in page
    assert "Downloads come from" not in page
