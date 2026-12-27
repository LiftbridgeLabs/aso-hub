"""Daily numbers per app, ready for the pages and the rules.

Apple leaves out days with nothing to report, so every series here is filled
with zeros between its first and last day.
"""
import datetime as dt
import sqlite3

from . import db

DISCOVERY = "App Store Discovery and Engagement Standard"
INSTALLS = "App Store Installation and Deletion Standard"


def day(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def days_back(end: str, count: int) -> list[str]:
    """The `count` days ending on `end`, oldest first."""
    last = day(end)
    return [(last - dt.timedelta(days=i)).isoformat() for i in range(count - 1, -1, -1)]


def total(values: dict[str, float], end: str, count: int) -> float:
    return sum(values.get(d, 0) for d in days_back(end, count))


def shift(text: str, days: int) -> str:
    return (day(text) + dt.timedelta(days=days)).isoformat()


def sum_range(values: dict[str, float], first: str, last: str) -> float:
    return sum(v for d, v in values.items() if first <= d <= last)


# The time ranges the pages offer, in days.
PERIODS = {1: "1 day", 7: "7 days", 14: "14 days", 30: "30 days", 90: "3 months", 365: "12 months"}


def span(days: int, end: str) -> str:
    """A range as the pages write it: "7 days to Oct 27", or just "Oct 27" for one day."""
    return short_date(end) if days == 1 else f"{PERIODS[days]} to {short_date(end)}"


def before(days: int) -> str:
    """What a range is compared with: "the 7 days before", or "the day before"."""
    return "the day before" if days == 1 else f"the {PERIODS[days]} before"


def up_to(end: str | None, on: str | None) -> str | None:
    """The last day to show: `on` when a day was picked, but never past `end`, the last one reported."""
    return min(end, on) if end and on else end


def steps(on: str | None, first: str, newest: str) -> dict:
    """The arrows of the 1 day range: the day shown, and the days before and after it.
    `later` is "" when the next step is the latest day, which has no date in its address."""
    shown = on if on and on < newest else newest
    after = shift(shown, 1)
    return {"day": shown, "latest": shown == newest,
            "earlier": shift(shown, -1) if shown > first else None,
            "later": None if shown == newest else "" if after >= newest else max(after, first)}


def buckets(end: str, days: int) -> list[tuple[str, str, str]]:
    """Table rows for a period ending on `end`, newest first, as (label, first day,
    last day): one row a day up to 30 days, a week for 3 months, a month for a year."""
    if days <= 30:
        return [(short_date(d), d, d) for d in reversed(days_back(end, days))]
    if days <= 90:
        rows = []
        for i in range(-(-days // 7)):
            last = shift(end, -7 * i)
            rows.append((f"Week to {short_date(last)}", shift(last, -6), last))
        return rows
    start = shift(end, -(days - 1))
    rows = []
    month = day(end).replace(day=1)
    while True:
        month_end = (month + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
        first, last = max(month.isoformat(), start), min(month_end.isoformat(), end)
        label = f"{month:%b %Y}" + ("" if first == month.isoformat() else f" (from {short_date(first)})")
        rows.append((label, first, last))
        if first == start:
            return rows
        month = (month - dt.timedelta(days=1)).replace(day=1)


def downloads(conn: sqlite3.Connection, apple_id: str, territory: str | None = None) -> dict[str, float]:
    """First-time downloads per day: the larger of the sales report's units
    and the analytics count, as ASO Atlas does (each misses some on some days)."""
    sales = db.daily_totals(conn, apple_id, "first_time_units", territory, table="sales_rows")
    analytics = db.daily_totals(conn, apple_id, "first_time_downloads", territory)
    return {d: max(sales.get(d, 0), analytics.get(d, 0)) for d in sorted(set(sales) | set(analytics))}


def downloads_by_country(conn: sqlite3.Connection, apple_id: str, first: str, last: str) -> list[tuple[str, float]]:
    """First-time downloads per country from `first` to `last`, most first. Like downloads():
    each day and country takes the larger of the sales report and the analytics count."""
    per_day: dict[tuple[str, str], float] = {}
    # Both names are fixed here, never from a request.
    for table, metric in (("sales_rows", "first_time_units"), ("asc_current", "first_time_downloads")):
        rows = conn.execute(f"SELECT date, territory, SUM(value) AS v FROM {table} "  # noqa: S608
                            "WHERE app_id = ? AND metric = ? AND date BETWEEN ? AND ? GROUP BY date, territory",
                            (apple_id, metric, first, last))
        for r in rows:
            key = (r["date"], r["territory"].upper())
            per_day[key] = max(per_day.get(key, 0), r["v"] or 0)
    totals: dict[str, float] = {}
    for (_, country), value in per_day.items():
        totals[country] = totals.get(country, 0) + value
    return sorted(((c, v) for c, v in totals.items() if v), key=lambda cv: (-cv[1], cv[0]))


DOWNLOADS = "App Downloads Standard"
REFERRERS = "App Downloads Detailed"
# Where first-time downloads started, in the order the page lists them (asc.SOURCES names the metrics).
SOURCE_LABELS = {"from_search": "App Store search", "from_browse": "Browsing the App Store",
                 "from_app": "Links in other apps", "from_web": "Links on websites", "from_other": "Apple doesn't say"}


def download_sources(conn: sqlite3.Connection, apple_id: str, first: str, last: str) -> dict | None:
    """First-time downloads from `first` to `last` split by where they started, from Apple's
    download report. Days saved before the hub split them leave a gap: the split then starts
    after the last such day (`since`). None when there's nothing to split."""
    whole = db.daily_totals(conn, apple_id, "first_time_downloads")
    parts = {m: db.daily_totals(conn, apple_id, m) for m in SOURCE_LABELS}
    split = {d for values in parts.values() for d in values}
    gaps = [d for d, v in whole.items() if first <= d <= last and v and d not in split]
    start = shift(max(gaps), 1) if gaps else first
    if start > last:
        return None
    rows = [(m, sum_range(parts[m], start, last)) for m in SOURCE_LABELS]
    total = sum(v for _, v in rows)
    if not total:
        return None
    return {"total": total, "since": start if gaps else None,
            "rows": [{"key": m, "label": SOURCE_LABELS[m], "value": v, "share": v / total}
                     for m, v in rows if v or m != "from_other"]}


def referrers(conn: sqlite3.Connection, apple_id: str, first: str, last: str) -> list[dict]:
    """The apps, websites and campaign links Apple names for first-time downloads from `first`
    to `last`, most first. Apple names one only on days enough downloads share it."""
    names = {r["bundle_id"]: r["name"] for r in conn.execute("SELECT bundle_id, name FROM app_names")}
    found = []
    for r in conn.execute("SELECT metric, SUM(value) AS v, MIN(date) AS first, MAX(date) AS last "
                          "FROM asc_current WHERE app_id = ? AND report = ? AND date BETWEEN ? AND ? "
                          "GROUP BY metric", (apple_id, REFERRERS, first, last)):
        if not r["v"]:
            continue
        kind, _, rest = r["metric"].partition(":")
        if kind == "via":
            source, _, info = rest.partition(":")
            what = {"from_app": "App", "from_web": "Website"}.get(source, SOURCE_LABELS.get(source, source))
            name = names.get(info) if source == "from_app" else None
            found.append({"name": name or info, "detail": info if name else None, "what": what,
                          "value": r["v"], "first": r["first"], "last": r["last"]})
        elif kind == "campaign":
            found.append({"name": rest, "detail": None, "what": "Campaign link", "value": r["v"],
                          "first": r["first"], "last": r["last"]})
    return sorted(found, key=lambda f: (-f["value"], f["name"].lower()))


def unnamed(sources: dict | None, named: list[dict]) -> float:
    """Downloads from links in other apps and on websites that Apple didn't name (too few
    from each on any one day). Never below 0: the two reports can differ slightly."""
    if not sources:
        return 0
    linked = sum(r["value"] for r in sources["rows"] if r["key"] in ("from_app", "from_web"))
    return max(linked - sum(r["value"] for r in named if r["what"] in ("App", "Website")), 0)


def _whole(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


SPIKE_TIMES = 2   # a day with at least twice the downloads of the week before it...
SPIKE_MIN = 10    # ...and at least this many


def spike(conn: sqlite3.Connection, apple_id: str, last: str | None = None) -> dict | None:
    """`last` (by default the newest day Apple has split by source), when it had a download
    spike: how many, the usual day before it, the biggest source and the apps or sites Apple
    names. None on an ordinary day."""
    last = last or latest_analytics_day(conn, apple_id, DOWNLOADS)
    sources = download_sources(conn, apple_id, last, last) if last else None
    if not sources:
        return None
    daily = downloads(conn, apple_id)
    before = [daily.get(d, 0) for d in days_back(shift(last, -1), 7) if d >= min(daily)]
    usual = sum(before) / len(before) if before else 0
    count = max(daily.get(last, 0), sources["total"])
    if count < SPIKE_MIN or count < SPIKE_TIMES * usual:
        return None
    top = max(sources["rows"], key=lambda r: r["value"])
    return {"date": last, "downloads": _whole(count), "usual": round(usual, 1),
            "top": {"key": top["key"], "label": top["label"], "share": round(top["share"], 3)},
            "named": [{"name": r["name"], "what": r["what"], "value": _whole(r["value"])}
                      for r in referrers(conn, apple_id, last, last)[:3]]}


def top_countries(found: list[tuple[str, float]], shown: int = 10) -> dict:
    """The first `shown` countries with each one's share, and the rest as one row."""
    total = sum(v for _, v in found)
    rest = found[shown:]
    return {"total": total, "count": len(found),
            "rows": [{"code": c, "value": v, "share": v / total} for c, v in found[:shown]],
            "rest": {"count": len(rest), "value": sum(v for _, v in rest),
                     "share": sum(v for _, v in rest) / total} if rest else None}


def latest_sales_day(conn: sqlite3.Connection) -> str | None:
    """The newest day Apple has published a sales report for."""
    row = conn.execute("SELECT MAX(date) AS d FROM sales_days WHERE found = 1").fetchone()
    return row["d"]


def first_sales_day(conn: sqlite3.Connection) -> str | None:
    """The oldest day the hub has asked Apple's sales reports about: a day before it is unknown, not 0."""
    row = conn.execute("SELECT MIN(date) AS d FROM sales_days").fetchone()
    return row["d"]


def latest_analytics_day(conn: sqlite3.Connection, apple_id: str, report: str = DISCOVERY) -> str | None:
    """The newest day an analytics report covers for this app."""
    row = conn.execute("SELECT MAX(date) AS d FROM asc_current WHERE app_id = ? AND report = ?",
                       (apple_id, report)).fetchone()
    return row["d"]


def first_analytics_day(conn: sqlite3.Connection, apple_id: str, report: str = DISCOVERY) -> str | None:
    """The oldest day the saved analytics cover (Apple keeps only about 31 days,
    so this starts near the hub's first pull and stays there)."""
    row = conn.execute("SELECT MIN(date) AS d FROM asc_current WHERE app_id = ? AND report = ?",
                       (apple_id, report)).fetchone()
    return row["d"]


def weekday_date(text: str) -> str:
    """'2026-10-27' -> 'Tue, Oct 27'."""
    return f"{day(text):%a}, {short_date(text)}"


def short_date(text: str | None) -> str:
    """'2026-10-27' -> 'Oct 27'."""
    if not text:
        return "no data yet"
    d = day(text[:10])
    return f"{d:%b} {d.day}"
