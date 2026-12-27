import datetime as dt
import json
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from aso_hub import db, metrics, rules, web
from conftest import add_analytics, add_sales_day

LUMEN = "1000000001"


@pytest.fixture
def page(cfg):
    return TestClient(web.app)


def add_play_day(conn, day: str, installs: float) -> None:
    with conn:
        conn.execute("INSERT INTO play_rows (file, package, date, territory, metric, value) "
                     "VALUES ('f', ?, ?, '', ?, ?)",
                     ("com.example.lumen", day, "user_installs", installs))


def words(html: str) -> str:
    """A page's text without its tags, one space between words."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_pages_render_with_no_data(page):
    for path in ("/", "/apps/lumen-ios", "/apps/lumen-android", "/apps/kettle-ios", "/apps/tandem-ios",
                 "/apps/atlas-ios", "/actions"):
        r = page.get(path)
        assert r.status_code == 200, path
        assert "hasn't been read yet" in r.text


def test_unknown_app_is_404(page):
    assert page.get("/apps/nope").status_code == 404


def test_numbers_and_actions_show(cfg, page):
    conn = db.connect(cfg.database_path)
    for d in metrics.days_back("2026-10-27", 7):
        add_sales_day(conn, d, {(LUMEN, "US", "iPhone", "first_time_units"): 2,
                                (LUMEN, "GB", "iPhone", "first_time_units"): 1})
    add_analytics(conn, LUMEN, metrics.DISCOVERY, "2026-10-27", {
        ("2026-10-26", "US", "iPhone", "impressions"): (500, 400),
        ("2026-10-26", "US", "iPhone", "page_views"): (40, 30)})
    run = db.start_run(conn, "asc")
    db.finish_run(conn, run, True, "ok")
    rules.evaluate(cfg, conn)
    conn.close()

    home = words(page.get("/").text)
    assert "Lumen App Store 21 to Oct 27" in home
    assert "To do 0 1 worth knowing" in home  # low downloads is an FYI, not a to-do
    app_page = page.get("/apps/lumen-ios").text
    assert "United States 14 66.7%" in words(app_page) and "United Kingdom 7 33.3%" in words(app_page)
    assert "Funnel, 7 days to Oct 26" in app_page
    assert "Worth knowing" in app_page
    assert "US downloads are low" in app_page
    # The analytics day (Oct 26) is behind the sales day, so Oct 27 shows dashes.
    assert "–" in app_page


def test_failed_pull_is_shown(cfg, page):
    conn = db.connect(cfg.database_path)
    run = db.start_run(conn, "asc")
    db.finish_run(conn, run, False, "Apple refused the hub's App Store Connect key.")
    conn.close()
    assert "The last App Store Connect pull failed: Apple refused" in page.get("/").text


def test_healthz(page):
    assert page.get("/healthz").json() == {"ok": True}


@pytest.mark.parametrize("days, heading", [(1, "Daily"), (7, "Daily"), (14, "Daily"), (30, "Daily"),
                                           (90, "Weekly"), (365, "Monthly")])
def test_time_ranges(cfg, page, days, heading):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-27", {(LUMEN, "US", "iPhone", "first_time_units"): 3})
    add_sales_day(conn, "2026-01-15", {(LUMEN, "US", "iPhone", "first_time_units"): 5})
    add_analytics(conn, LUMEN, metrics.DISCOVERY, "2026-10-28", {
        ("2026-10-15", "US", "iPhone", "impressions"): (100, 90),
        ("2026-10-27", "US", "iPhone", "impressions"): (100, 90)})
    conn.close()
    text = page.get(f"/apps/lumen-ios?days={days}").text
    assert f"<h2>{heading}</h2>" in text
    # Only the 12-month range reaches January's 5 downloads (3 + 5 = 8).
    assert ('<div class="value">8</div>' in text) == (days == 365)
    # Analytics only start Oct 15: inside 7 days back from Oct 27, before the longer ranges.
    assert ("start Oct 15" in text) == (days >= 14)
    assert ('<div class="charts">' in text) == (days > 1)  # one bar isn't a trend


def test_one_day_shows_the_latest_day_against_the_day_before(cfg, page):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-26", {(LUMEN, "US", "iPhone", "first_time_units"): 3})
    add_sales_day(conn, "2026-10-27", {(LUMEN, "US", "iPhone", "first_time_units"): 5})
    conn.close()
    home = page.get("/?days=1").text
    assert '<span aria-current="page">1 day</span>' in home and '<th class="trend">' not in home
    assert "Downloads, 1 day 5 ▲ +2 vs the day before" in words(home)
    assert "Lumen App Store 5 on Oct 27 ▲ +2" in words(home)
    app_page = words(page.get("/apps/lumen-ios").text)
    assert "5 ▲ +2 vs the day before" in app_page and "Oct 27 · 1 country" in app_page
    assert "Oct 26" not in app_page


def links(html: str) -> dict[str, str]:
    """The 1 day arrows on a page: what each says -> where it goes."""
    nav = html[html.index('<nav class="steps"'):]
    return {label: href.replace("&amp;", "&") for href, label in
            re.findall(r'<a href="([^"]+)"\s+aria-label="([^"]+)"', nav[:nav.index("</nav>")])}


def test_arrows_step_one_day_at_a_time(cfg, page):
    conn = db.connect(cfg.database_path)
    for day, units in (("2026-10-25", 3), ("2026-10-26", 4), ("2026-10-27", 9)):
        add_sales_day(conn, day, {(LUMEN, "US", "iPhone", "first_time_units"): units})
    add_play_day(conn, "2026-10-24", 2)
    add_play_day(conn, "2026-10-25", 6)
    conn.close()
    assert '<nav class="steps"' not in page.get("/?days=7").text

    home = page.get("/?days=1").text
    assert "‹ Latest day ›" in words(home)
    assert links(home) == {"Day before, Mon, Oct 26": "?days=1&day=2026-10-26"}
    assert "Lumen Google Play 6 on Oct 25" in words(home)  # each store's own latest day

    home = page.get("/?days=1&day=2026-10-26").text
    assert "‹ Mon, Oct 26 ›" in words(home) and "Downloads, Oct 26 4 ▲ +1 vs the day before" in words(home)
    assert "Lumen Google Play Not reported yet for Oct 26" in words(home)
    assert links(home) == {"Day before, Sun, Oct 25": "?days=1&day=2026-10-25", "Latest day": "?days=1"}
    assert '/apps/lumen-ios?days=1&amp;day=2026-10-26"' in home  # an app opens on the same day
    assert 'href="?sort=-name&amp;days=1&amp;day=2026-10-26"' in home

    home = page.get("/?days=1&day=2026-10-25").text
    assert "Downloads, Oct 25 9" in words(home)  # 3 on the App Store and 6 on Google Play
    assert links(home)["Day after, Mon, Oct 26"] == "?days=1&day=2026-10-26"
    # The first day with any numbers is as far back as the arrows go. The App Store's start a
    # day later: unknown, not 0.
    home = page.get("/?days=1&day=2026-10-24").text
    assert list(links(home)) == ["Day after, Sun, Oct 25"]
    assert "Lumen App Store No numbers saved for Oct 24" in words(home) and "Downloads, Oct 24 2 " in words(home)
    assert '/apps/lumen-ios?days=1"' in home  # so its page opens on its latest day


def test_a_day_with_nothing_sold_is_0(cfg, page):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-25", {("1000000002", "US", "iPhone", "first_time_units"): 1})
    add_sales_day(conn, "2026-10-26", {(LUMEN, "US", "iPhone", "first_time_units"): 4})
    add_sales_day(conn, "2026-10-27", {(LUMEN, "US", "iPhone", "first_time_units"): 4})
    conn.close()
    # Apple reported Oct 25 and Lumen wasn't in it.
    assert "Lumen App Store 0 on Oct 25" in words(page.get("/?days=1&day=2026-10-25").text)
    # Lumen's own arrows start at its first download, and an earlier address opens there.
    app_page = page.get("/apps/lumen-ios?days=1&day=2026-10-20").text
    assert "‹ Mon, Oct 26 ›" in words(app_page) and list(links(app_page)) == ["Latest day"]


def test_arrows_on_an_app_page_follow_its_own_days(cfg, page):
    conn = db.connect(cfg.database_path)
    for day, units in (("2026-10-25", 3), ("2026-10-26", 4), ("2026-10-27", 9)):
        add_sales_day(conn, day, {(LUMEN, "US", "iPhone", "first_time_units"): units})
    add_analytics(conn, LUMEN, metrics.DISCOVERY, "2026-10-27", {
        ("2026-10-26", "US", "iPhone", "impressions"): (500, 400)})
    add_play_day(conn, "2026-10-24", 2)
    add_play_day(conn, "2026-10-25", 6)
    conn.close()
    app_page = page.get("/apps/lumen-ios?days=1").text
    assert "‹ Tue, Oct 27 ›" in words(app_page) and "Downloads, on Oct 27 9" in words(app_page)
    app_page = page.get("/apps/lumen-ios?days=1&day=2026-10-26").text
    assert "Funnel, Oct 26 Impressions 500" in words(app_page) and "Downloads, on Oct 26 4" in words(app_page)
    # Oct 25 is from before the hub's first analytics: unknown, not 0.
    app_page = words(page.get("/apps/lumen-ios?days=1&day=2026-10-25").text)
    assert "Downloads, on Oct 25 3" in app_page and "start Oct 26" in app_page and "Funnel" not in app_page
    # Google Play has nothing for Oct 27 yet: its page stays on its latest day.
    assert "‹ Sun, Oct 25 ›" in words(page.get("/apps/lumen-android?days=1&day=2026-10-27").text)
    assert "Installs (new users) 2" in words(page.get("/apps/lumen-android?days=1&day=2026-10-24").text)


@pytest.mark.parametrize("day", ["", "nope", "2026-13-40", "0001-01-01", "2030-01-01", "2026-10-27"])
def test_a_day_with_nothing_later_shows_the_latest(cfg, page, day):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-26", {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    add_sales_day(conn, "2026-10-27", {(LUMEN, "US", "iPhone", "first_time_units"): 5})
    conn.close()
    assert "‹ Latest day ›" in words(page.get(f"/?days=1&day={day}").text)
    assert "Downloads, on Oct 27 5" in words(page.get(f"/apps/lumen-ios?days=1&day={day}").text)


def test_a_picked_day_counts_only_its_own_reviews(cfg, page, monkeypatch):
    conn = db.connect(cfg.database_path)
    for day in ("2026-10-25", "2026-10-26", "2026-10-27"):
        add_sales_day(conn, day, {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    conn.close()
    reviews = [{"reviewedAt": f"2026-10-{d}T12:00:00Z", "wants_reply": False} for d in (25, 26, 26, 27)]
    monkeypatch.setattr(web.keywords, "all_reviews", lambda *a: {"reviews": reviews})
    assert "New reviews, Oct 26 2" in words(page.get("/?days=1&day=2026-10-26").text)


def test_one_day_of_reviews_starts_yesterday(cfg, page, monkeypatch):
    now = dt.date.today()
    reviews = [{"reviewedAt": f"{now - dt.timedelta(days=back)}T12:00:00Z", "wants_reply": False}
               for back in (0, 1, 2)]
    monkeypatch.setattr(web.keywords, "all_reviews", lambda *a: {"reviews": reviews})
    assert "New reviews, since yesterday 2" in words(page.get("/?days=1").text)
    assert "New reviews, 7 days 3" in words(page.get("/?days=7").text)


def test_unknown_range_falls_back_to_7_days(page):
    r = page.get("/?days=12")
    assert r.status_code == 200
    assert '<span aria-current="page">7 days</span>' in r.text


def test_picked_range_is_remembered_across_pages(cfg, page):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-27", {(LUMEN, "US", "iPhone", "first_time_units"): 3})
    conn.close()
    assert '<span aria-current="page">30 days</span>' in page.get("/apps/lumen-ios?days=30").text
    # The side menu and Home link carry no range: they open on the one picked last.
    assert '<span aria-current="page">30 days</span>' in page.get("/").text
    assert '<span aria-current="page">30 days</span>' in page.get("/apps/lumen-ios").text
    assert '<span aria-current="page">12 months</span>' in page.get("/?days=365").text
    assert '<span aria-current="page">12 months</span>' in page.get("/apps/lumen-ios").text
    # A range the hub doesn't offer shows 7 days and leaves the saved one alone.
    assert '<span aria-current="page">7 days</span>' in page.get("/?days=12").text
    assert '<span aria-current="page">12 months</span>' in page.get("/").text


# '"\\262"' is a quoted "²", which counts as a digit but isn't a number.
@pytest.mark.parametrize("saved_value", ["12", "abc", "-30", "", '"\\262"'])
def test_odd_saved_range_falls_back_to_7_days(page, saved_value):
    page.cookies.set(web.PERIOD_COOKIE, saved_value)
    assert '<span aria-current="page">7 days</span>' in page.get("/").text


def test_style_and_script_addresses_change_with_their_contents(cfg):
    page = TestClient(web.app)
    css = re.search(r'href="(/static/hub\.css\?v=[0-9a-f]{10})"', page.get("/").text).group(1)
    assert page.get(css).status_code == 200


def test_top_bar_shows_store_icons_only_over_https(cfg, page):
    conn = db.connect(cfg.database_path)
    with conn:
        db.save_snapshot(conn, "2026-10-28", "app", "lumen-ios", {"iconUrl": "https://is1-ssl.mzstatic.com/x.png"})
        db.save_snapshot(conn, "2026-10-28", "app", "kettle-ios", {"iconUrl": "javascript:alert(1)"})
    conn.close()
    text = page.get("/apps/lumen-ios").text
    assert 'src="https://is1-ssl.mzstatic.com/x.png"' in text
    assert "javascript:" not in text
    assert '<a href="/apps/lumen-ios" aria-current="page">' in text


def test_search_impressions_show_and_older_days_are_dashes(cfg, page):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-27", {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    # Oct 20 was saved before the hub counted search impressions; Oct 26 after.
    add_analytics(conn, LUMEN, metrics.DISCOVERY, "2026-10-21", {
        ("2026-10-21", "US", "iPhone", "impressions"): (300, 200)})
    add_analytics(conn, LUMEN, metrics.DISCOVERY, "2026-10-27", {
        ("2026-10-26", "US", "iPhone", "impressions"): (500, 400),
        ("2026-10-26", "US", "iPhone", "search_impressions"): (123, 100)})
    conn.close()

    app_page = page.get("/apps/lumen-ios").text
    assert "Seen in App Store search 123 from Oct 26 on" in words(app_page)
    assert "<th>Seen in search</th>" in app_page


def test_a_search_part_total_has_no_holes(cfg):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-27", {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    # Oct 22 can't be split, between two days that can: only the days after it are counted.
    for day, search in (("2026-10-21", 4), ("2026-10-22", None), ("2026-10-23", 6)):
        rows = {(day, "US", "iPhone", "impressions"): (10, 8)}
        if search:
            rows[(day, "US", "iPhone", "search_impressions")] = (search, search)
        add_analytics(conn, LUMEN, metrics.DISCOVERY, day, rows)
    funnel = web.store_numbers(conn, cfg.app("lumen-ios"))["funnel"]
    conn.close()
    assert (funnel["search"], funnel["search_since"], funnel["search_share"]) == (6, "2026-10-23", None)


def test_downloads_by_country_take_the_higher_count_each_day(cfg):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-26", {(LUMEN, "US", "iPhone", "first_time_units"): 5,
                                       (LUMEN, "DE", "iPhone", "first_time_units"): 1})
    add_sales_day(conn, "2026-10-27", {(LUMEN, "US", "iPhone", "first_time_units"): 2})
    # The analytics count more in Germany on Oct 26 and fewer in the US: each day and country takes the higher.
    add_analytics(conn, LUMEN, metrics.INSTALLS, "2026-10-27", {
        ("2026-10-26", "US", "iPhone", "first_time_downloads"): (3, 3),
        ("2026-10-26", "DE", "iPhone", "first_time_downloads"): (4, 4)})
    found = metrics.downloads_by_country(conn, LUMEN, "2026-10-26", "2026-10-27")
    assert found == [("US", 7), ("DE", 4)]
    assert metrics.downloads_by_country(conn, LUMEN, "2026-10-27", "2026-10-27") == [("US", 2)]
    conn.close()


def test_top_countries_keep_ten_and_group_the_rest():
    codes = ["US", "GB", "DE", "CA", "AU", "FR", "NL", "IN", "JP", "BR", "SE", "MX"]
    found = [(c, 12 - i) for i, c in enumerate(codes)]
    top = metrics.top_countries(found)
    assert [r["code"] for r in top["rows"]] == ["US", "GB", "DE", "CA", "AU", "FR", "NL", "IN", "JP", "BR"]
    assert top["count"] == 12 and top["rest"] == {"count": 2, "value": 3, "share": 3 / 78}
    assert metrics.top_countries(found[:3])["rest"] is None


def test_overview_adds_up_the_apps(cfg, page):
    conn = db.connect(cfg.database_path)
    for d in metrics.days_back("2026-10-27", 14):
        add_sales_day(conn, d, {(LUMEN, "US", "iPhone", "first_time_units"): 2,
                                ("1000000002", "US", "iPhone", "first_time_units"): 1})
    add_sales_day(conn, "2026-10-27", {(LUMEN, "CA", "iPhone", "first_time_units"): 4})
    conn.close()
    home = words(page.get("/").text)
    # Lumen 7 × 2 + 4 = 18 and Kettle 7 × 1 = 7; the week before had 14 + 7 = 21.
    assert "Downloads, 7 days 25 ▲ +4 vs the 7 days before" in home
    assert "Lumen App Store 18 to Oct 27 ▲ +4" in home and "Kettle App Store 7 to Oct 27 0" in home
    assert "Beacon Google Play No Google Play report files read yet." in home


def test_overview_sorts_by_the_column_picked_and_remembers_it(cfg, page):
    conn = db.connect(cfg.database_path)
    for d in metrics.days_back("2026-10-27", 7):
        add_sales_day(conn, d, {(LUMEN, "US", "iPhone", "first_time_units"): 2,
                                ("1000000002", "US", "iPhone", "first_time_units"): 1})
    conn.close()

    def order(text: str) -> list[str]:
        table = text[text.index('<table class="apps" data-sortable>'):text.index("</table>")]
        return [f"{n} {s}" for n, s in re.findall(r"<strong>([^<]+)</strong><small>([^<]+)</small>", table)]

    # Same name: App Store, then Google Play, then Amazon.
    by_name = ["Atlas App Store", "Beacon Google Play", "Beacon Amazon Appstore", "Kettle App Store",
               "Lumen App Store", "Lumen Google Play", "Tandem App Store"]
    assert order(page.get("/").text) == by_name
    # Most downloads first; apps with no numbers go last, by name.
    text = page.get("/?sort=downloads").text
    # Atlas and Tandem sold nothing (0, tied, so by name); the rest have no store numbers at all.
    assert order(text) == ["Lumen App Store", "Kettle App Store", "Atlas App Store", "Tandem App Store",
                           "Beacon Google Play", "Beacon Amazon Appstore", "Lumen Google Play"]
    assert 'aria-sort="descending"' in text and 'href="?sort=-downloads"' in text
    # The choice stays when Overview is opened again, until another is picked.
    assert order(page.get("/").text)[0] == "Lumen App Store"
    assert order(page.get("/?sort=-downloads").text)[:4] == ["Atlas App Store", "Tandem App Store",
                                                             "Kettle App Store", "Lumen App Store"]
    assert order(page.get("/?sort=-name").text) == by_name[::-1]
    assert order(page.get("/?sort=nonsense").text) == by_name[::-1]
    # The page's script updates the choice itself, so this cookie can't be HttpOnly.
    cookie = page.get("/?sort=todo").headers["set-cookie"]
    assert cookie.startswith("sort=todo;") and "httponly" not in cookie.lower()
    # A plain visit saves the choice again in a form the script can change.
    cookie = page.get("/").headers["set-cookie"]
    assert cookie.startswith("sort=todo;") and "httponly" not in cookie.lower()


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node to run the page's script")
def test_sorting_in_the_browser_gives_the_hubs_order(cfg, page):
    conn = db.connect(cfg.database_path)
    for d in metrics.days_back("2026-10-27", 14):
        add_sales_day(conn, d, {(LUMEN, "US", "iPhone", "first_time_units"): 2 if d > "2026-10-20" else 1,
                                ("1000000002", "US", "iPhone", "first_time_units"): 1})
    conn.close()

    def rows(text: str) -> list[dict]:
        found = re.findall(r'<tr data-name="(\d+)" data-downloads="([^"]*)"\s+data-change="([^"]*)" '
                           r'data-todo="([^"]*)"\s+data-rating="([^"]*)">.*?<strong>([^<]+)</strong><small>([^<]+)',
                           text, re.S)
        return [dict(zip(("name", "downloads", "change", "todo", "rating", "app", "store"), r, strict=True))
                for r in found]

    script = (web.HERE / "static" / "sort.js").read_text()
    shown = rows(page.get("/").text)
    assert len(shown) == 7
    for choice in ("name", "-name", "downloads", "-downloads", "change", "-change", "rating", "todo", "-todo"):
        program = script + f"""
const rows = {json.dumps(shown)};
const value = (r, k) => (r[k] === "" ? null : Number(r[k]));
console.log(JSON.stringify(orderRows(rows, {json.dumps(choice)}, value).map((r) => r.app + " " + r.store)));"""
        # The program is the hub's own script plus rows from its own test page, never outside input.
        in_browser = json.loads(subprocess.run([shutil.which("node"), "-e", program],  # noqa: S603
                                               capture_output=True, text=True, check=True).stdout)
        from_hub = [f"{r['app']} {r['store']}" for r in rows(page.get(f"/?sort={choice}").text)]
        assert in_browser == from_hub, choice


def test_side_menu_lists_each_app_once_with_its_stores(cfg, page):
    text = page.get("/apps/lumen-android").text
    menu = text[text.index('<nav class="side-apps"'):text.index("</nav>", text.index('<nav class="side-apps"'))]
    assert words(menu).startswith("L Lumen App Store Google Play K Kettle App Store")
    assert menu.count("Lumen") == 1
    assert '<a href="/apps/lumen-android" aria-current="page">Google Play</a>' in menu


def test_country_names_from_two_and_three_letter_codes():
    from aso_hub import territories
    assert territories.name("SK") == territories.name("SVK") == "Slovakia"
    assert territories.name("gb") == "United Kingdom"
    assert territories.name("PR") == "Puerto Rico"   # Google Play only
    assert territories.name("Other") == "Other"      # Google's group for the rest


def test_overview_counts_reviews_before_any_store_numbers(cfg, page):
    import datetime as dt
    now = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = db.connect(cfg.database_path)
    with conn:
        db.save_snapshot(conn, now[:10], "apple_reviews", "lumen-ios", {"total": 1, "reviews": [
            {"reviewId": "a1", "score": 2, "title": "Stuck", "text": "Won't sign in.", "userName": "sam",
             "reviewedAt": now, "territory": "SVK", "appleReply": None}]})
    conn.close()
    home = words(page.get("/").text)
    assert "Downloads, 7 days – no store numbers yet" in home
    assert "New reviews, 7 days 1 1 waiting for a reply" in home


def test_download_sources_start_after_days_saved_before_the_split(cfg):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-22", {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    # Oct 20 was saved before the hub split downloads by source; Oct 21 and 22 after.
    for day, split in (("2026-10-20", {}), ("2026-10-21", {"from_search": 2, "from_app": 1}),
                       ("2026-10-22", {"from_app": 4})):
        rows = {(day, "US", "iPhone", "first_time_downloads"): (sum(split.values()) or 5, None)}
        rows |= {(day, "US", "iPhone", m): (v, None) for m, v in split.items()}
        add_analytics(conn, LUMEN, metrics.DOWNLOADS, day, rows)
    sources = web.store_numbers(conn, cfg.app("lumen-ios"))["sources"]
    assert metrics.download_sources(conn, LUMEN, "2026-10-16", "2026-10-20") is None  # nothing split yet
    conn.close()
    assert (sources["total"], sources["since"]) == (7, "2026-10-21")
    assert [(r["label"], r["value"]) for r in sources["rows"]] == [
        ("App Store search", 2), ("Browsing the App Store", 0), ("Links in other apps", 5), ("Links on websites", 0)]



def test_unnamed_rest_counts_only_names_from_the_split_days(cfg):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-10-22", {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    add_analytics(conn, LUMEN, metrics.DOWNLOADS, "2026-10-20",
                  {("2026-10-20", "US", "iPhone", "first_time_downloads"): (9, None)})   # saved before the split
    add_analytics(conn, LUMEN, metrics.DOWNLOADS, "2026-10-22", {
        ("2026-10-22", "US", "iPhone", "first_time_downloads"): (10, None),
        ("2026-10-22", "US", "iPhone", "from_app"): (10, None)})
    add_analytics(conn, LUMEN, metrics.REFERRERS, "2026-10-23", {
        ("2026-10-20", "US", "iPhone", "via:from_app:net.example.deals"): (8, None),
        ("2026-10-22", "US", "iPhone", "via:from_app:net.example.deals"): (2, None)})
    numbers = web.store_numbers(conn, cfg.app("lumen-ios"))
    conn.close()
    assert numbers["sources"]["since"] == "2026-10-21"
    assert numbers["referrers"][0]["value"] == 10   # the table still shows the whole period
    assert numbers["unnamed"] == 8                  # 10 linked on Oct 22, 2 of them named


def test_app_page_shows_where_downloads_came_from(cfg, page):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-12-07", {(LUMEN, "US", "iPhone", "first_time_units"): 1})
    for day, app_count in (("2026-12-06", 9), ("2026-12-07", 6)):
        add_analytics(conn, LUMEN, metrics.DOWNLOADS, day, {
            (day, "US", "iPhone", "first_time_downloads"): (app_count + 3, None),
            (day, "US", "iPhone", "from_app"): (app_count, None), (day, "US", "iPhone", "from_search"): (3, None)})
    add_analytics(conn, LUMEN, metrics.REFERRERS, "2026-12-08", {
        ("2026-12-06", "US", "iPhone", "via:from_app:net.example.deals"): (5, None),
        ("2026-12-07", "US", "iPhone", "via:from_app:net.example.deals"): (4, None),
        ("2026-12-07", "US", "iPhone", "via:from_app:com.example.unlisted"): (2, None),
        ("2026-12-07", "US", "iPhone", "via:from_web:<b>blog.example.com</b>"): (2, None),
        ("2026-12-06", "US", "iPhone", "campaign:launch"): (3, None)})
    conn.execute("INSERT INTO app_names VALUES ('net.example.deals', 'Deals Daily', '2026-12-08')")
    conn.commit()
    conn.close()

    html = page.get("/apps/lumen-ios").text
    text = words(html)
    assert '<a href="#sources">Sources</a>' in html
    assert "Links in other apps 15 71.4%" in text and "App Store search 6 28.6%" in text
    assert "Deals Daily net.example.deals App 9 Dec 6 to Dec 7" in text
    assert "launch Campaign link 3 Dec 6" in text
    assert "com.example.unlisted App 2 Dec 7" in text  # no store name: the id itself
    assert "<td>&lt;b&gt;blog.example.com&lt;/b&gt;</td><td>Website</td>" in html  # Apple's text is never markup
    assert "Apple doesn't say" not in text  # an empty "other" row is left out
    # 15 from links in other apps and 0 on websites, 13 of them named (9 + 2 + 2; campaigns overlap).
    assert "Others Apple didn't name Apps and websites 2" in text


def test_no_sources_section_without_split_downloads(cfg, page):
    conn = db.connect(cfg.database_path)
    add_sales_day(conn, "2026-12-07", {(LUMEN, "US", "iPhone", "first_time_units"): 4})
    conn.close()
    html = page.get("/apps/lumen-ios").text
    assert "Where downloads came from" not in html and "#sources" not in html
