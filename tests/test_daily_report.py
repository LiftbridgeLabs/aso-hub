from aso_hub import amazon, daily_report, db, metrics
from conftest import add_analytics, add_sales_day

LUMEN = "1000000001"


def keyword(text, position, source="MANUAL"):
    return {"keywordId": text, "text": text, "source": source, "latestPosition": position}


def test_snapshot_has_the_shape_the_discord_report_reads(cfg, conn):
    # Apple leaves out days with nothing sold: Nov 11 is missing and counts as 0.
    add_sales_day(conn, "2026-11-10", {(LUMEN, "US", "iPhone", "first_time_units"): 5})
    add_sales_day(conn, "2026-11-12", {(LUMEN, "US", "iPhone", "first_time_units"): 8})
    with conn:
        db.save_snapshot(conn, "2026-11-12", "keywords", "lumen-ios:us",
                         [keyword("offline audiobook", 41), keyword("player", None, "TITLE"),
                          keyword("bookorbit", 2, "SUBTITLE")])

    snap = daily_report.snapshot(conn, cfg)

    assert snap["source"] == "hub"
    lumen = next(a for a in snap["apps"] if a["id"] == "lumen-ios")
    assert lumen["name"] == "Lumen" and lumen["platform"] == "ios"
    # Starts at Lumen's first day with numbers, not a full week of zeros.
    assert lumen["downloads"] == [{"date": "2026-11-10", "value": 5}, {"date": "2026-11-11", "value": 0},
                                   {"date": "2026-11-12", "value": 8}]
    assert all(type(p["value"]) is int for p in lumen["downloads"])
    assert [p["value"] for p in lumen["proceeds"]] == [0, 0, 0]
    # Single words from the listing stay hidden, as on the hub's pages; kept names show.
    assert lumen["ranks"] == [{"term": "offline audiobook", "country": "us", "position": 41},
                               {"term": "bookorbit", "country": "us", "position": 2}]
    android = next(a for a in snap["apps"] if a["id"] == "lumen-android")
    assert android["platform"] == "android" and android["downloads"] == [] and android["proceeds"] == []


def test_an_app_with_no_numbers_yet_has_empty_series(cfg, conn):
    add_sales_day(conn, "2026-11-12", {(LUMEN, "US", "iPhone", "first_time_units"): 8})
    snap = daily_report.snapshot(conn, cfg)
    atlas = next(a for a in snap["apps"] if a["id"] == "atlas-ios")
    assert atlas["downloads"] == [] and atlas["ranks"] == []


def test_visibility_and_audit_come_per_app_and_per_linked_group(cfg, conn):
    add_sales_day(conn, "2026-11-12", {(LUMEN, "US", "iPhone", "first_time_units"): 8})
    with conn:
        db.save_snapshot(conn, "2026-11-23", "ids", "all", {"lumen-ios": "a1", "lumen-android": "a2",
                                                            "tandem-ios": "a3"})
        db.save_snapshot(conn, "2026-11-23", "portfolio", "all", {
            "apps": [{"id": "a1", "visibility": {"current": 13.9, "delta7d": 1.6}},
                     {"id": "a2", "visibility": {"current": 11.9, "delta7d": None}},
                     {"id": "a3", "visibility": {"current": 16.4, "delta7d": 0.6}},
                     {"id": "zz", "visibility": {"current": 1.0, "delta7d": 0.0}}],  # not in config.toml
            "groups": [{"id": "g1", "name": "Lumen Audiobook Player", "memberAppIds": ["a1", "a2"],
                        "visibility": {"current": 13.2, "delta7d": 1.5}}]})
        db.save_snapshot(conn, "2026-11-23", "portfolio_insights", "all", {
            "apps": [{"appId": "a1", "audit": {"current": 70, "delta7d": 0.2}},
                     {"appId": "a3", "audit": None}]})

    snap = daily_report.snapshot(conn, cfg)

    by_id = {a["id"]: a for a in snap["apps"]}
    assert by_id["lumen-ios"]["visibility"] == {"current": 13.9, "delta7d": 1.6}
    assert by_id["lumen-ios"]["audit"] == {"current": 70, "delta7d": 0.2}
    assert by_id["lumen-android"]["visibility"] == {"current": 11.9, "delta7d": None}
    assert by_id["tandem-ios"]["audit"] is None
    assert "visibility" not in by_id["atlas-ios"]  # not in AsoBeast's answer
    # The group takes the hub's short name, shared by both of its listings.
    assert snap["groups"] == [{"name": "Lumen", "visibility": {"current": 13.2, "delta7d": 1.5}}]


def test_no_portfolio_yet_means_no_visibility(cfg, conn):
    snap = daily_report.snapshot(conn, cfg)
    assert snap["groups"] == [] and all("visibility" not in a for a in snap["apps"])


def test_a_group_with_an_app_no_longer_in_config_is_left_out(cfg, conn):
    with conn:
        db.save_snapshot(conn, "2026-11-23", "ids", "all", {"lumen-ios": "a1", "retired-android": "a2"})
        db.save_snapshot(conn, "2026-11-23", "portfolio", "all", {
            "apps": [{"id": "a1", "visibility": {"current": 13.9, "delta7d": 1.6}},
                     {"id": "a2", "visibility": {"current": 11.9, "delta7d": 1.3}}],
            "groups": [{"id": "g1", "name": "Lumen Audiobook Player", "memberAppIds": ["a1", "a2"],
                        "visibility": {"current": 13.2, "delta7d": 1.5}}]})

    snap = daily_report.snapshot(conn, cfg)

    assert snap["groups"] == []
    assert next(a for a in snap["apps"] if a["id"] == "lumen-ios")["visibility"]["current"] == 13.9


def _downloads_split(conn, day: str, split: dict[str, int]) -> None:
    rows = {(day, "US", "iPhone", "first_time_downloads"): (sum(split.values()), None)}
    rows |= {(day, "US", "iPhone", m): (v, None) for m, v in split.items()}
    add_analytics(conn, LUMEN, metrics.DOWNLOADS, day, rows)


def test_a_spike_says_where_it_came_from(cfg, conn):
    for day in metrics.days_back("2026-12-05", 7):
        add_sales_day(conn, day, {(LUMEN, "US", "iPhone", "first_time_units"): 3})
    add_sales_day(conn, "2026-12-06", {(LUMEN, "US", "iPhone", "first_time_units"): 30})
    _downloads_split(conn, "2026-12-06", {"from_app": 24, "from_search": 6})
    add_analytics(conn, LUMEN, metrics.REFERRERS, "2026-12-07", {
        ("2026-12-06", "US", "iPhone", "via:from_app:net.example.deals"): (14, None),
        ("2026-12-06", "US", "iPhone", "via:from_web:blog.example.com"): (5, None)})
    with conn:
        conn.execute("INSERT INTO app_names VALUES ('net.example.deals', 'Deals Daily', '2026-12-07')")

    lumen = next(a for a in daily_report.snapshot(conn, cfg)["apps"] if a["id"] == "lumen-ios")
    assert lumen["spike"] == {
        "date": "2026-12-06", "downloads": 30, "usual": 3.0,
        "top": {"key": "from_app", "label": "Links in other apps", "share": 0.8},
        "named": [{"name": "Deals Daily", "what": "App", "value": 14},
                  {"name": "blog.example.com", "what": "Website", "value": 5}]}


def test_an_ordinary_day_has_no_spike(cfg, conn):
    for day in metrics.days_back("2026-12-05", 7):
        add_sales_day(conn, day, {(LUMEN, "US", "iPhone", "first_time_units"): 8})
    add_sales_day(conn, "2026-12-06", {(LUMEN, "US", "iPhone", "first_time_units"): 12})
    _downloads_split(conn, "2026-12-06", {"from_search": 12})   # 12 is under twice the usual 8
    lumen = next(a for a in daily_report.snapshot(conn, cfg)["apps"] if a["id"] == "lumen-ios")
    assert "spike" not in lumen


def test_a_small_app_needs_ten_downloads_for_a_spike(cfg, conn):
    add_sales_day(conn, "2026-12-05", {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    _downloads_split(conn, "2026-12-06", {"from_app": 9})   # nine times the usual, but only 9
    lumen = next(a for a in daily_report.snapshot(conn, cfg)["apps"] if a["id"] == "lumen-ios")
    assert "spike" not in lumen


def test_an_amazon_app_lists_its_uploaded_installs(cfg, conn):
    beacon = next(a for a in daily_report.snapshot(conn, cfg)["apps"] if a["id"] == "beacon-amazon")
    assert beacon["platform"] == "amazon" and beacon["downloads"] == [] and beacon["proceeds"] == []

    amazon.save(conn, "acq.csv", (
        b"Date,Device Type,Marketplace,App ASIN,App Name,Daily Installs (unique),Daily Install Events,"
        b"Current User Installs\n"
        b"12-01-2026,Fire TV,Amazon.com,B0DEMO0001,Beacon,3,4,100\n"
        b"12-01-2026,Fire TV,Amazon.co.uk,B0DEMO0001,Beacon,1,1,20\n"
        b"12-03-2026,Fire TV,Amazon.com,B0DEMO0001,Beacon,2,2,102\n"))
    beacon = next(a for a in daily_report.snapshot(conn, cfg)["apps"] if a["id"] == "beacon-amazon")
    # Every store added up; a day missing from the file counts as 0, like Apple's.
    assert beacon["downloads"] == [{"date": "2026-12-01", "value": 4}, {"date": "2026-12-02", "value": 0},
                                   {"date": "2026-12-03", "value": 2}]
    assert beacon["ranks"] == [] and "spike" not in beacon


def test_an_amazon_app_uses_sales_downloads_until_there_are_installs(cfg, conn):
    amazon.save(conn, "sales.csv", (
        b"Transaction ID,Transaction Time,Transaction Type,ASIN,Item Type,Units,Marketplace\n"
        b"t1,12/11/26 09:15:02 PST,Purchase,B0DEMO0001,App,1,Amazon.com\n"
        b"t2,12/11/26 11:00:00 PST,Purchase,B0DEMO0001,App,1,Amazon.ca\n"))
    beacon = next(a for a in daily_report.snapshot(conn, cfg)["apps"] if a["id"] == "beacon-amazon")
    assert beacon["downloads"] == [{"date": "2026-12-11", "value": 2}]
