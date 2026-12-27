"""The hub's pages. The numbers are what the last pull saved; Settings changes how it runs."""
import datetime as dt
import os
import sqlite3
import threading
from contextlib import asynccontextmanager, closing

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import (
    amazon,
    asobeast,
    auth,
    charts,
    db,
    forms,
    keywords,
    metrics,
    play,
    play_reports,
    rules,
    scheduler,
    settings,
    status,
    web_auth,
    web_settings,
)
from .access import AccessCheck
from .guard import Guard, SignedIn, cloudflare_access
from .ui import HERE, STORE_NAMES, all_actions, conn_and_config, money, num, page, saved


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Under `serve`: say how to set up a new hub, and start the hub's clock."""
    stop = threading.Event()
    if os.environ.get("ASO_HUB_SERVING") == "1":
        conn = db.connect(settings.load().database_path)
        with closing(conn):
            if not cloudflare_access() and not auth.import_password_file(conn) and auth.account(conn) is None:
                print(f"ASO Hub: open the hub to create your account. Setup code: {auth.setup_code(conn)}",
                      flush=True)
        if os.environ.get("ASO_HUB_SCHEDULER", "").lower() != "off":
            scheduler.start(stop)
    yield
    stop.set()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
# Added innermost first: a request meets Guard, then Cloudflare Access, then the sign-in.
app.add_middleware(SignedIn)
app.add_middleware(AccessCheck)
app.add_middleware(Guard)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
app.include_router(web_auth.router)
app.include_router(web_settings.router)


@app.exception_handler(forms.TooLarge)
def too_large(request: Request, error: forms.TooLarge):
    return PlainTextResponse("That's too much to send.", status_code=413)


def _ratio(part: float, whole: float) -> float | None:
    return part / whole if whole else None


def play_numbers(conn: sqlite3.Connection, app_cfg: settings.App, days: int = 7,
                 on: str | None = None) -> dict | None:
    """Google Play's report files for one app over the last `days`, ending on `on` or the
    latest day Google has reported installs for (it runs a few days behind)."""
    if app_cfg.store != "google_play":
        return None
    latest = play_reports.latest_day(conn, app_cfg, "user_installs")
    if not latest:
        return {"empty": True}
    end = metrics.up_to(latest, on)
    get = {m: play_reports.daily(conn, app_cfg, m) for m in
           ("user_installs", "user_uninstalls", "active_devices", "visitors", "acquisitions", "purchases")}
    installs_us = play_reports.daily(conn, app_cfg, "user_installs", "US")
    store_end = metrics.up_to(play_reports.latest_day(conn, app_cfg, "visitors"), on)
    sales_end = metrics.up_to(play_reports.latest_day(conn, app_cfg, "purchases"), on)
    first = metrics.shift(end, -(days - 1))
    before = (metrics.shift(first, -days), metrics.shift(first, -1))

    def period(metric: str, last: str | None) -> float | None:
        return metrics.sum_range(get[metric], metrics.shift(last, -(days - 1)), last) if last else None

    rows = []
    for label, a, b in metrics.buckets(end, days):
        store_ready = bool(store_end and a <= store_end)
        rows.append({"label": label, "first": a, "last": b,
                     "installs": metrics.sum_range(get["user_installs"], a, b),
                     "installs_us": metrics.sum_range(installs_us, a, b),
                     "uninstalls": metrics.sum_range(get["user_uninstalls"], a, b),
                     "visitors": metrics.sum_range(get["visitors"], a, b) if store_ready else None,
                     "acquisitions": metrics.sum_range(get["acquisitions"], a, b) if store_ready else None,
                     "purchases": metrics.sum_range(get["purchases"], a, b)})
    visitors, acquisitions = period("visitors", store_end), period("acquisitions", store_end)
    installs = metrics.sum_range(get["user_installs"], first, end)
    earnings = [dict(r) for r in conn.execute(
        "SELECT date, SUM(CASE WHEN metric = 'earnings_net_usd' THEN value END) AS net, "
        "SUM(CASE WHEN metric = 'earnings_gross_usd' THEN value END) AS gross FROM play_rows "
        "WHERE package = ? AND metric LIKE 'earnings_%' GROUP BY date ORDER BY date DESC LIMIT 12",
        (app_cfg.google_package,))]
    return {
        "empty": False, "latest": latest, "since": min(get["user_installs"]), "covered": min(get["user_installs"]),
        "end": end, "store_end": store_end, "sales_end": sales_end, "rows": rows,
        "installs_period": installs, "installs_change": installs - metrics.sum_range(get["user_installs"], *before),
        "installs_us_period": metrics.sum_range(installs_us, first, end),
        "countries": metrics.top_countries(play_reports.by_country(conn, app_cfg, "user_installs", first, end)),
        "installs_day": get["user_installs"].get(end, 0),
        "uninstalls_period": metrics.sum_range(get["user_uninstalls"], first, end),
        "active_devices": get["active_devices"].get(end),
        "visitors_period": visitors, "acquisitions_period": acquisitions,
        "conversion": _ratio(acquisitions or 0, visitors or 0),
        "purchases_period": period("purchases", sales_end) or 0,
        "earnings": earnings,
    }


def store_numbers(conn: sqlite3.Connection, app_cfg: settings.App, days: int = 7,
                  on: str | None = None) -> dict | None:
    """Everything from App Store Connect for one app over the last `days` (up to `on`, if given), or None
    for a store the hub doesn't read numbers from yet (Google Play)."""
    if app_cfg.store != "app_store":
        return None
    apple_id = app_cfg.apple_id
    downloads = metrics.downloads(conn, apple_id)
    downloads_us = metrics.downloads(conn, apple_id, "US")
    # Total counts, not unique devices: what App Store Connect and ASO Atlas show.
    impressions = db.daily_totals(conn, apple_id, "impressions")
    page_views = db.daily_totals(conn, apple_id, "page_views")
    search = db.daily_totals(conn, apple_id, "search_impressions")
    # Days saved before the hub counted search impressions can't say how many came from search.
    unsplit = [d for d in impressions if d not in search]
    deletions = db.daily_totals(conn, apple_id, "deletions")
    proceeds = db.daily_totals(conn, apple_id, "proceeds_usd")
    latest = metrics.latest_sales_day(conn)
    sales_day = metrics.up_to(latest, on)
    analytics_since = metrics.first_analytics_day(conn, apple_id)

    def analytics_end(report: str) -> str | None:
        """The last day to show from one report; None for a day from before its first one."""
        end = metrics.up_to(metrics.latest_analytics_day(conn, apple_id, report), on)
        since = metrics.first_analytics_day(conn, apple_id, report)
        return end if end and since and end >= since else None

    analytics_day = analytics_end(metrics.DISCOVERY)
    # Apple's deletions report can end a day earlier than the impressions report.
    deletions_day = analytics_end(metrics.INSTALLS)
    sources_day = analytics_end(metrics.DOWNLOADS)
    if not sales_day:
        return {"empty": True}

    def window(end: str | None) -> tuple[str, str] | None:
        return (metrics.shift(end, -(days - 1)), end) if end else None

    sales_window = window(sales_day)
    before = (metrics.shift(sales_window[0], -days), metrics.shift(sales_window[0], -1))
    analytics_window = window(analytics_day)
    deletions_window = window(deletions_day)
    sources_window = window(sources_day)
    sources = metrics.download_sources(conn, apple_id, *sources_window) if sources_window else None
    named = metrics.referrers(conn, apple_id, *sources_window) if sources_window else []

    funnel = None
    if analytics_window:
        shown = {k: metrics.sum_range(v, *analytics_window)
                 for k, v in (("impressions", impressions), ("page_views", page_views), ("downloads", downloads))}
        funnel = shown | {
            "end": analytics_day,
            "view_rate": _ratio(shown["page_views"], shown["impressions"]),
            "download_rate": _ratio(shown["downloads"], shown["page_views"]),
            "conversion": _ratio(shown["downloads"], shown["impressions"]),
        }
        first, last = analytics_window
        gaps = [d for d in unsplit if first <= d <= last]
        partial = bool(gaps)
        # A part total starts after the last day that can't be split, so the dates it names have no holes.
        start = metrics.shift(max(gaps), 1) if gaps else first
        known = [d for d in search if start <= d <= last]
        seen = metrics.sum_range(search, start, last) if known or not partial else None
        funnel |= {"search": seen,
                   "search_since": min(known) if known and partial else None,
                   "search_share": None if partial else _ratio(seen, shown["impressions"])}

    rows = []
    for label, first, last in metrics.buckets(sales_day, days):
        ready = bool(analytics_day and analytics_since and first <= analytics_day and last >= analytics_since)
        deletions_ready = ready and deletions_day is not None and first <= deletions_day
        split = ready and not any(first <= d <= last for d in unsplit)
        rows.append({"label": label, "first": first, "last": last,
                     "downloads": metrics.sum_range(downloads, first, last),
                     "downloads_us": metrics.sum_range(downloads_us, first, last),
                     "impressions": metrics.sum_range(impressions, first, last) if ready else None,
                     "page_views": metrics.sum_range(page_views, first, last) if ready else None,
                     "search": metrics.sum_range(search, first, last) if split else None,
                     "deletions": metrics.sum_range(deletions, first, last) if deletions_ready else None,
                     "proceeds": metrics.sum_range(proceeds, first, last) if ready else None})
    downloads_period = metrics.sum_range(downloads, *sales_window)
    return {
        "empty": False,
        "latest": latest,
        "since": min(downloads, default=latest),
        "covered": min(metrics.first_sales_day(conn), *downloads),  # before this day a 0 would be a guess
        "sales_day": sales_day,
        "analytics_day": analytics_day,
        # Set when the period reaches back before the analytics the hub has saved.
        "analytics_since": (analytics_since if analytics_since
                            and analytics_since > (analytics_window or sales_window)[0] else None),
        "downloads_day": downloads.get(sales_day, 0),
        "downloads_period": downloads_period,
        "downloads_change": downloads_period - metrics.sum_range(downloads, *before),
        "countries": metrics.top_countries(metrics.downloads_by_country(conn, apple_id, *sales_window)),
        "proceeds_day": proceeds.get(analytics_day, 0) if analytics_day else None,
        "proceeds_period": metrics.sum_range(proceeds, *analytics_window) if analytics_window else None,
        "deletions_day": deletions_day,
        "deletions_period": metrics.sum_range(deletions, *deletions_window) if deletions_window else None,
        "downloads_deletions_period": metrics.sum_range(downloads, *deletions_window) if deletions_window else None,
        "funnel": funnel,
        "rows": rows,
        "sources_day": sources_day,
        "sources": sources,
        "referrers": named,
        # Only named downloads from the days split by source count against the split.
        "unnamed": metrics.unnamed(sources, metrics.referrers(conn, apple_id, sources["since"], sources_window[1])
                                   if sources and sources["since"] else named),
    }


def amazon_numbers(conn: sqlite3.Connection, app_cfg: settings.App, days: int = 7,
                   on: str | None = None) -> dict | None:
    """The Amazon files uploaded for one app, over the last `days` ending on `on` or the latest day
    they cover. Active users are a level on each day: a week or month row shows their average.
    Installs come from the acquisition files, or from the sales files' downloads until there are any."""
    if app_cfg.store != "amazon":
        return None
    asin = app_cfg.amazon_asin
    source = amazon.install_metric(conn, asin)
    latest, engagement_end = amazon.latest_day(conn, asin, source), amazon.latest_day(conn, asin, "dau")
    latest = latest or engagement_end
    if not latest:
        return {"empty": True}
    end, engagement_end = metrics.up_to(latest, on), metrics.up_to(engagement_end, on)
    get = {m: amazon.daily(conn, asin, m) for m in ("install_events", "current_installs", "dau", "mau")}
    get["installs"] = amazon.daily(conn, asin, source)
    from_sales = source == "downloads"
    sales_months = {d[:7] for d in get["installs"]} if from_sales else set()
    first = metrics.shift(end, -(days - 1))
    before = (metrics.shift(first, -days), metrics.shift(first, -1))
    rows = []
    for label, a, b in metrics.buckets(end, days):
        active = [v for d, v in get["dau"].items() if a <= d <= b]
        # A sales file lists only days with sales, so in a month it covers a day without one is 0, not missing.
        has_installs = (any(a <= d <= b for d in get["installs"]) or
                        (from_sales and any(a[:7] <= m <= b[:7] for m in sales_months)))
        rows.append({"label": label, "first": a, "last": b,
                     "installs": metrics.sum_range(get["installs"], a, b) if has_installs else None,
                     "install_events": metrics.sum_range(get["install_events"], a, b)
                     if has_installs and not from_sales else None,
                     "dau": sum(active) / len(active) if active else None})
    installs = metrics.sum_range(get["installs"], first, end)
    covered = any(r["installs"] is not None for r in rows)  # a picked day can fall between two files
    return {
        "empty": False, "latest": latest, "since": min([*get["installs"], *get["dau"]]),
        "end": end, "engagement_end": engagement_end, "rows": rows,
        "has_installs": bool(get["installs"]), "from_sales": from_sales,
        "installs_period": installs if covered else None,
        "installs_change": installs - metrics.sum_range(get["installs"], *before) if covered else None,
        "install_events_period": metrics.sum_range(get["install_events"], first, end) if covered else None,
        "current_installs": get["current_installs"].get(end),
        "dau": get["dau"].get(engagement_end) if engagement_end else None,
        "mau": get["mau"].get(engagement_end) if engagement_end else None,
        "stores": metrics.top_countries(amazon.by_store(conn, asin, source, first, end)),
        "uploaded_at": amazon.last_upload(conn, asin),
    }


def play_issues(conn: sqlite3.Connection, app_cfg: settings.App) -> list[dict]:
    """Google Play crash and ANR issues, most recent first."""
    body, _ = db.latest_snapshot(conn, "play_issues", app_cfg.slug)
    issues = [i | {"label": play.issue_label(i)} for i in (body or {}).get("issues", [])]
    return sorted(issues, key=lambda i: i.get("lastErrorReportTime", ""), reverse=True)


PERIOD_COOKIE = "period"
PERIOD_SECONDS = 365 * 24 * 3600


def _period(request: Request, days: int | None) -> int:
    """The time range asked for, else the last one picked on this browser, else 7 days."""
    if days is None:
        saved_days = request.cookies.get(PERIOD_COOKIE, "")
        days = int(saved_days) if saved_days.isascii() and saved_days.isdigit() else None
    return days if days in metrics.PERIODS else 7


def _keep_period(response, request: Request, days: int | None):
    """Remember a range picked from the page, so the side menu and later visits open on it."""
    if days in metrics.PERIODS:
        web_auth.cookie(response, request, PERIOD_COOKIE, str(days), PERIOD_SECONDS)
    return response


def _picked_day(days: int, text: str | None) -> str | None:
    """The day picked with the 1 day range's arrows ("2026-10-27"), or None for the latest."""
    if days != 1 or not text:
        return None
    try:
        picked = dt.datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None
    return picked.isoformat() if picked.year >= 2008 else None  # the App Store's first year


SORT_COOKIE = "sort"
STORE_ORDER = list(STORE_NAMES)


def _figure(name: str):
    return lambda r: r["figures"][name] if r["figures"] else None


# Each column the overview sorts by: the value it sorts on (None goes last) and whether
# its first tap puts the highest first. A leading "-" in the choice flips the order.
SORTS = {
    "name": (lambda r: (r["app"].name.casefold(), STORE_ORDER.index(r["app"].store)), False),
    "downloads": (_figure("value"), True),
    "change": (_figure("change"), True),
    "rating": (lambda r: r["ratings"]["average"] if r["ratings"] and r["ratings"]["count"] else None, True),
    "todo": (lambda r: r["todo"], True),
}


def _sort_choice(request: Request, sort: str | None) -> str:
    """The column asked for, else the last one picked on this browser, else name."""
    for choice in (sort, request.cookies.get(SORT_COOKIE)):
        if choice and choice.removeprefix("-") in SORTS:
            return choice
    return "name"


def _sorted(rows: list[dict], choice: str) -> list[dict]:
    """The overview's rows in the chosen order. Apps with nothing to sort on go last,
    by name; ties keep name order."""
    rows = sorted(rows, key=SORTS["name"][0])
    for rank, row in enumerate(rows):
        row["name_rank"] = rank   # name order, for sorting in the browser
    value, high_first = SORTS[choice.removeprefix("-")]
    if choice.startswith("-"):
        high_first = not high_first
    known = [r for r in rows if value(r) is not None]
    return sorted(known, key=value, reverse=high_first) + [r for r in rows if value(r) is None]


def _reply_at(cfg: settings.Settings) -> float:
    return cfg.rules.get("new_review", {}).get("reply_at_or_below", asobeast.REPLY_AT_OR_BELOW)


def _numbers(conn: sqlite3.Connection, a: settings.App, days: int, on: str | None) -> tuple:
    """The App Store, Google Play and Amazon numbers for one app (None for the stores it isn't
    in), then whichever of them has any."""
    found = [read(conn, a, days, on) for read in (store_numbers, play_numbers, amazon_numbers)]
    return *found, next((n for n in found if n and not n["empty"]), None)


def overview_row(conn: sqlite3.Connection, cfg: settings.Settings, a: settings.App, days: int,
                 on: str | None = None) -> dict:
    """One app's line on the overview: downloads (installs on Google Play) over the period,
    the change, the trend, the rating and the open actions. With a day picked (`on`), an app
    has figures only if its store has reported that day."""
    store, gp, az, numbers = _numbers(conn, a, days, on)
    if store and not store["empty"]:
        figures = {"value": store["downloads_period"], "change": store["downloads_change"],
                   "end": store["sales_day"], "spark": charts.sparkline(store["rows"], "downloads"),
                   # A picked day's total takes no proceeds from the day before it.
                   "proceeds": store["proceeds_period"] if on in (None, store["analytics_day"]) else None}
    elif gp and not gp["empty"]:
        figures = {"value": gp["installs_period"], "change": gp["installs_change"], "end": gp["end"],
                   "spark": charts.sparkline(gp["rows"], "installs"), "proceeds": None}
    elif az and not az["empty"] and az["has_installs"] and az["installs_period"] is not None:
        figures = {"value": az["installs_period"], "change": az["installs_change"], "end": az["end"],
                   "spark": charts.sparkline(az["rows"], "installs"), "proceeds": None}
    else:
        figures = None
    if on and numbers and not numbers.get("covered", on) <= on <= numbers["latest"]:
        figures = None
    open_items = all_actions(conn, cfg, a.slug)
    return {"app": a, "figures": figures, "numbers": numbers, "ratings": keywords.ratings(conn, a),
            "todo": sum(1 for x in open_items if x["kind"] == "do"),
            "fyi": sum(1 for x in open_items if x["kind"] == "fyi")}


@app.get("/", response_class=HTMLResponse)
def overview(request: Request, days: int | None = None, sort: str | None = None, day: str | None = None):
    cfg, conn = conn_and_config()
    asked, days = days, _period(request, days)
    order, on = _sort_choice(request, sort), _picked_day(days, day)
    with closing(conn):
        rows = [overview_row(conn, cfg, a, days, on) for a in cfg.apps]
        known = [r["numbers"] for r in rows if r["numbers"]]
        newest = max((n["latest"] for n in known), default=None)
        if on and (newest is None or on >= newest):  # nothing later to show: the latest day of each store
            on, rows = None, [overview_row(conn, cfg, a, days) for a in cfg.apps]
        step = metrics.steps(on, min(n["since"] for n in known), newest) if days == 1 and known else None
        rows = _sorted(rows, order)
        shown = [r["figures"] for r in rows if r["figures"]]
        proceeds = [f["proceeds"] for f in shown if f["proceeds"] is not None]
        reviews = keywords.all_reviews(conn, cfg.apps, _reply_at(cfg))["reviews"]
        # One day of reviews starts yesterday: today's have mostly not been pulled yet.
        since = (dt.date.today() - dt.timedelta(days=max(days - 1, 1))).isoformat()
        review_days = [(r.get("reviewedAt") or "")[:10] for r in reviews]
        # Downloads need store numbers; reviews and actions don't.
        totals = {"figures": bool(shown), "downloads": sum(f["value"] for f in shown) if shown else None,
                  "change": sum(f["change"] for f in shown), "proceeds": sum(proceeds) if proceeds else None,
                  "todo": sum(r["todo"] for r in rows), "fyi": sum(r["fyi"] for r in rows),
                  "reviews": sum(1 for d in review_days if (d == on if on else d >= since)),
                  "waiting": sum(1 for r in reviews if r["wants_reply"])}
        response = _keep_period(page(request, "overview.html", cfg, conn, rows=rows, totals=totals, days=days,
                                     sort=order, on=on, step=step), request, asked)
        # Not HttpOnly: the page's own script saves the choice when it sorts without a reload.
        # Set on every visit, which also replaces an HttpOnly one from 2.8.0 the script couldn't change.
        web_auth.cookie(response, request, SORT_COOKIE, order, PERIOD_SECONDS, httponly=False)
        return response


@app.get("/apps/{slug}", response_class=HTMLResponse)
def app_page(request: Request, slug: str, days: int | None = None, show_all: bool = Query(False, alias="all"),
             day: str | None = None):
    cfg, conn = conn_and_config()
    asked, days = days, _period(request, days)
    on = _picked_day(days, day)
    with closing(conn):
        app_cfg = cfg.app(slug)
        if app_cfg is None:
            raise HTTPException(404)
        tables = [t for t in (keywords.keyword_table(conn, app_cfg, cfg.keywords, c, show_all)
                              for c in app_cfg.markets) if t is not None]
        store, gp, az, numbers = _numbers(conn, app_cfg, days, on)
        if on and numbers and on < numbers["since"]:  # nothing that far back: the app's first day
            on = numbers["since"]
            store, gp, az, numbers = _numbers(conn, app_cfg, days, on)
        step = metrics.steps(on, numbers["since"], numbers["latest"]) if days == 1 and numbers else None
        if store and not store["empty"]:
            trend = charts.charts(store["rows"], days, num, money)
        elif gp and not gp["empty"]:
            trend = charts.charts(gp["rows"], days, num, money, charts.PLAY_CHARTS)
        elif az and not az["empty"]:
            trend = [c for c in charts.charts(az["rows"], days, num, money, charts.AMAZON_CHARTS) if not c["empty"]]
        else:
            trend = []
        crashes = play_issues(conn, app_cfg) if app_cfg.store == "google_play" else None
        response = page(request, "app.html", cfg, conn, app=app_cfg, store=store, play=gp, amazon=az, charts=trend,
                        crashes=crashes, step=step,
                        actions=all_actions(conn, cfg, slug), days=days, tables=tables, show_all=show_all,
                        ratings=keywords.ratings(conn, app_cfg, reply_at=_reply_at(cfg)),
                        reply_where=rules.REPLY_WHERE,
                        asobeast_web=cfg.asobeast_web_url)
        return _keep_period(response, request, asked)


@app.get("/actions", response_class=HTMLResponse)
def actions_page(request: Request):
    cfg, conn = conn_and_config()
    with closing(conn):
        return page(request, "actions.html", cfg, conn, actions=all_actions(conn, cfg),
                     asobeast_web=cfg.asobeast_web_url)


@app.post("/actions/snooze")
async def snooze_action(request: Request):
    """Snooze one of the hub's own to-dos for a week, or wake it (days=0)."""
    form = await forms.read(request)
    days = form.text("days")
    if days not in ("0", str(rules.SNOOZE_DAYS)):
        raise HTTPException(400, "Unknown snooze.")
    back = form.text("back")
    # Only a page of this hub: a path, never another site's address.
    if not back.startswith("/") or back.startswith("//") or "\\" in back:
        back = "/actions"

    def run():
        _, conn = conn_and_config()
        with closing(conn):
            if not rules.snooze(conn, form.text("rule"), form.text("app"), form.text("key"), int(days)):
                return saved(back, "That to-do is already gone.")
        return saved(back, "Woken." if days == "0" else f"Snoozed for {days} days.")

    return await run_in_threadpool(run)


@app.get("/reviews", response_class=HTMLResponse)
def reviews_page(request: Request, needs_reply: bool = False):
    cfg, conn = conn_and_config()
    with closing(conn):
        reply_at = _reply_at(cfg)
        found = keywords.all_reviews(conn, cfg.apps, reply_at)
        waiting = [r for r in found["reviews"] if r["wants_reply"]]
        rated = [(a, keywords.ratings(conn, a)) for a in cfg.apps]
        return page(request, "reviews.html", cfg, conn, reviews=waiting if needs_reply else found["reviews"],
                    total=len(found["reviews"]), waiting=len(waiting), needs_reply=needs_reply, reply_at=reply_at,
                    longer=found["longer"], rated=[(a, r) for a, r in rated if r],
                    reply_where=rules.REPLY_WHERE, asobeast_web=cfg.asobeast_web_url)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    cfg, conn = conn_and_config()
    with closing(conn):
        plan = scheduler.schedule(conn)
        return page(request, "settings/overview.html", cfg, conn, sign_ins=status.sign_ins(conn),
                    connections=status.sources(cfg), plan=plan, days=scheduler.DAYS, version=status.VERSION)


@app.get("/healthz")
def healthz():
    conn = db.connect(settings.load().database_path)
    with closing(conn):
        conn.execute("SELECT 1")
    return JSONResponse({"ok": True})
