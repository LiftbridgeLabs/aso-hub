"""App Store Connect: downloads, impressions, page views, deletions, proceeds.

Reads the Analytics Reports API with the hub's own team key (Sales role).
ASO Atlas already created an ongoing report request for each app, and a
second create fails, so this only lists and reads existing requests.
"""
import csv
import datetime as dt
import gzip
import io
import re
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable, Iterator

import httpx
import jwt

from . import db
from .metrics import DISCOVERY, DOWNLOADS, REFERRERS

API = "https://api.appstoreconnect.apple.com"
LOOKUP = "https://itunes.apple.com/lookup"
LOOKUP_TIMEOUT = 10  # seconds: a name is nice to have, never worth holding up a pull
LOOKUPS_PER_PULL = 25
# Apple revises recent days for a while; re-read files this new on every pull.
REFRESH_DAYS = 5


class AscError(Exception):
    """A problem worth showing on the page, in plain words."""


class NoReportRequest(AscError):
    """The app has no ongoing analytics report request yet (a new app). Its sales
    still count; only the store page numbers wait until a request exists."""


# Where a first-time download started (the Source Type column). Apple's rarer values,
# such as "Unavailable" or "Institutional purchase", count as other.
SOURCES = {"App Store search": "from_search", "App Store browse": "from_browse",
           "App referrer": "from_app", "Web referrer": "from_web"}
OTHER_SOURCE = "from_other"
SOURCE_METRICS = (*SOURCES.values(), OTHER_SOURCE)


def _source(row: dict) -> str:
    return SOURCES.get(row["Source Type"].strip(), OTHER_SOURCE)


# Each report the hub reads, and how one of its rows turns into
# (metric, value, unique devices) entries. Rows that map to nothing are skipped.
def _downloads(row: dict) -> list[tuple[str, float, float | None]]:
    kind = {"First-time download": "first_time_downloads", "Redownload": "redownloads"}.get(row["Download Type"])
    if not kind:
        return []
    entries = [(kind, _num(row["Counts"]), None)]
    if kind == "first_time_downloads":
        entries.append((_source(row), entries[0][1], None))
    return entries


def _referrers(row: dict) -> list[tuple[str, float, float | None]]:
    """The detailed file names the app or website a first-time download came from, and the
    campaign on the link, where enough downloads share one (Apple leaves small ones out).
    Saved as "via:<source>:<app or website>" and "campaign:<name>"."""
    if row["Download Type"] != "First-time download":
        return []
    count, entries = _num(row["Counts"]), []
    info, campaign = (row.get("Source Info") or "").strip(), (row.get("Campaign") or "").strip()
    if info:
        entries.append((f"via:{_source(row)}:{info}", count, None))
    if campaign:
        entries.append((f"campaign:{campaign}", count, None))
    return entries


def _discovery(row: dict) -> list[tuple[str, float, float | None]]:
    kind = {"Impression": "impressions", "Page view": "page_views"}.get(row["Event"])
    if not kind:
        return []
    entries = [(kind, _num(row["Counts"]), _num(row["Unique Counts"]))]
    if kind == "impressions":
        # Saved even when zero, so a file read for it can be told from one read before the hub did.
        searched = row["Source Type"].strip().lower() == "app store search"
        entries.append(("search_impressions", *((entries[0][1], entries[0][2]) if searched else (0.0, 0.0))))
    return entries


def _installs(row: dict) -> list[tuple[str, float, float | None]]:
    kind = {"Install": "installs", "Delete": "deletions"}.get(row["Event"])
    return [(kind, _num(row["Counts"]), _num(row["Unique Devices"]))] if kind else []


def _purchases(row: dict) -> list[tuple[str, float, float | None]]:
    return [("purchases", _num(row["Purchases"]), _num(row["Paying Users"])),
            ("proceeds_usd", _num(row["Proceeds in USD"]), None),
            ("sales_usd", _num(row["Sales in USD"]), None)]


REPORTS: dict[str, Callable[[dict], list[tuple[str, float, float | None]]]] = {
    DOWNLOADS: _downloads,
    "App Store Discovery and Engagement Standard": _discovery,
    "App Store Installation and Deletion Standard": _installs,
    "App Store Purchases Standard": _purchases,
    REFERRERS: _referrers,
}
# Read when the app's request has it; its absence is no error.
OPTIONAL_REPORTS = {REFERRERS}
# Files saved before the hub split a total this way are read once more while Apple still has them:
# report -> (the total, the metrics that split it).
SPLITS = {DISCOVERY: ("impressions", ("search_impressions",)),
          DOWNLOADS: ("first_time_downloads", SOURCE_METRICS)}


def _num(text: str) -> float:
    text = (text or "").strip().replace(",", "")
    return float(text) if text else 0.0


Totals = dict[tuple[str, str, str, str], list]  # (date, territory, device, metric) -> [value, uniques]


def new_totals() -> Totals:
    return defaultdict(lambda: [0.0, None])


def add_report(name: str, data: bytes, totals: Totals) -> Totals:
    """Add one gzipped report file's rows into `totals`."""
    mapper = REPORTS[name]
    text = gzip.decompress(data).decode("utf-8-sig")
    for row in csv.DictReader(io.StringIO(text), delimiter="\t"):
        for metric, value, uniques in mapper(row):
            entry = totals[(row["Date"], row["Territory"], row["Device"], metric)]
            entry[0] += value
            if uniques is not None:
                entry[1] = (entry[1] or 0.0) + uniques
    return totals


SERVER_ERROR_WAIT = (5, 20)  # seconds before the 2nd and 3rd try after an Apple 5xx


class Client:
    def __init__(self, issuer_id: str, key_id: str, private_key: str, transport: httpx.BaseTransport | None = None,
                 allow: tuple[str, ...] | None = None):
        self._issuer_id, self._key_id, self._key = issuer_id, key_id, private_key
        # With `allow` set, only paths matching one of these patterns are ever asked for.
        self._allow = tuple(re.compile(a) for a in allow) if allow is not None else None
        self._token, self._token_exp = "", 0.0
        self._api = httpx.Client(base_url=API, timeout=60, transport=transport)
        # Report files come from presigned storage links that must not get our token.
        self._files = httpx.Client(timeout=120, transport=transport)

    def _bearer(self) -> str:
        # Apple allows tokens of at most 20 minutes; renew a few minutes early.
        if time.time() > self._token_exp - 180:
            issued = int(time.time())
            self._token_exp = issued + 1200
            self._token = jwt.encode(
                {"iss": self._issuer_id, "iat": issued, "exp": self._token_exp, "aud": "appstoreconnect-v1"},
                self._key, algorithm="ES256", headers={"kid": self._key_id, "typ": "JWT"})
        return self._token

    def _request(self, path: str, params: dict | None = None, allow_missing: bool = False) -> httpx.Response | None:
        if self._allow is not None and not any(a.fullmatch(path.split("?")[0]) for a in self._allow):
            raise AscError(f"This key is limited to crash diagnostics; {path.split('?')[0]} isn't one of them.")
        for attempt in range(3):
            r = self._api.get(path, params=params, headers={"Authorization": f"Bearer {self._bearer()}"})
            if r.status_code == 429 and attempt < 2:
                time.sleep(min(int(r.headers.get("Retry-After", "10")), 60))
                continue
            if r.status_code >= 500 and attempt < 2:
                time.sleep(SERVER_ERROR_WAIT[attempt])  # Apple's own hiccups often pass in seconds
                continue
            if r.status_code >= 500:
                raise AscError(f"App Store Connect had a server error ({r.status_code}) for {path}. "
                               "That's on Apple's side; the hub tries again at its next pull.")
            if r.status_code == 404 and allow_missing:
                return None
            if r.status_code == 401:
                raise AscError("Apple refused the hub's App Store Connect key (revoked or wrong key ID).")
            if r.status_code == 403:
                raise AscError(f"The hub's App Store Connect key isn't allowed to read {path}.")
            if r.status_code >= 400:
                raise AscError(f"App Store Connect answered {r.status_code} for {path}.")
            return r
        raise AscError("App Store Connect kept saying to slow down (rate limit).")

    def get(self, path: str, params: dict | None = None, allow_missing: bool = False) -> dict:
        """With `allow_missing`, a 404 reads as an empty answer."""
        r = self._request(path, params, allow_missing=allow_missing)
        return r.json() if r is not None else {}

    def sales_report(self, vendor_number: str, day: str) -> bytes | None:
        """One day's gzipped Sales and Trends summary, or None when Apple has none
        (no sales that day, or not published yet)."""
        r = self._request("/v1/salesReports", {
            "filter[frequency]": "DAILY", "filter[reportType]": "SALES", "filter[reportSubType]": "SUMMARY",
            "filter[vendorNumber]": vendor_number, "filter[reportDate]": day, "filter[version]": "1_1",
        }, allow_missing=True)
        return r.content if r is not None else None

    def paged(self, path: str, params: dict | None = None) -> Iterator[dict]:
        page = self.get(path, params)
        while True:
            yield from page.get("data", [])
            nxt = page.get("links", {}).get("next")
            if not nxt:
                return
            page = self.get(nxt.removeprefix(API))

    def download(self, url: str) -> bytes:
        r = self._files.get(url)
        if r.status_code >= 400:
            raise AscError(f"Couldn't download an Apple report file ({r.status_code}).")
        return r.content

    def app_name(self, bundle_id: str) -> str | None:
        """An app's name from Apple's public store lookup (no key, so no token is sent),
        or None when the store doesn't list it."""
        r = self._files.get(LOOKUP, params={"bundleId": bundle_id}, timeout=LOOKUP_TIMEOUT)
        if r.status_code >= 400:
            raise AscError(f"Apple's app lookup answered {r.status_code}.")
        found = r.json().get("results") or []
        return (found[0].get("trackName") or None) if found else None


def ongoing_request_id(client: Client, app_id: str) -> str:
    stopped = False
    for req in client.paged(f"/v1/apps/{app_id}/analyticsReportRequests"):
        attrs = req["attributes"]
        if attrs["accessType"] == "ONGOING":
            if not attrs.get("stoppedDueToInactivity"):
                return req["id"]
            stopped = True
    if stopped:
        # Apple stops a request nobody reads; only a new request starts the files again.
        raise AscError(f"Apple stopped the analytics reports for app {app_id} (unused too long). "
                       "A new report request is needed to start them again.")
    raise NoReportRequest(f"App {app_id} has no active ongoing analytics report request in App Store Connect.")


def pull_app(conn: sqlite3.Connection, client: Client, app_id: str, today: dt.date | None = None) -> int:
    """Read every daily file not yet saved, plus the last few days again. Returns files read."""
    today = today or dt.date.today()
    refresh_from = (today - dt.timedelta(days=REFRESH_DAYS)).isoformat()
    request_id = ongoing_request_id(client, app_id)
    reports = {r["attributes"]["name"]: r["id"]
               for r in client.paged(f"/v1/analyticsReportRequests/{request_id}/reports", {"limit": 200})}
    missing = [name for name in REPORTS if name not in reports and name not in OPTIONAL_REPORTS]
    if missing:
        raise AscError(f"App {app_id} is missing Apple reports: {', '.join(missing)}.")

    saved = {(r["report"], r["processing_date"]) for r in conn.execute(
        "SELECT report, processing_date FROM asc_instances WHERE app_id = ?", (app_id,))}
    # Files read before the hub split a total (search impressions, download sources) are read once more.
    unsplit: set[tuple[str, str]] = set()
    for name, (whole, parts) in SPLITS.items():
        marks = ", ".join("?" * len(parts))
        unsplit |= {(name, r["processing_date"]) for r in conn.execute(
            "SELECT processing_date FROM asc_rows WHERE app_id = ? AND report = ? GROUP BY processing_date "  # noqa: S608
            f"HAVING SUM(metric = ?) > 0 AND SUM(metric IN ({marks})) = 0", (app_id, name, whole, *parts))}
    read = 0
    for name in REPORTS:
        if name not in reports:
            continue  # an optional report this app's request doesn't have
        instances = client.paged(f"/v1/analyticsReports/{reports[name]}/instances",
                                 {"filter[granularity]": "DAILY", "limit": 200})
        for inst in instances:
            day = inst["attributes"]["processingDate"]
            again = (name, day) in unsplit
            if (name, day) in saved and day < refresh_from and not again:
                continue
            totals = new_totals()
            for seg in client.paged(f"/v1/analyticsReportInstances/{inst['id']}/segments"):
                add_report(name, client.download(seg["attributes"]["url"]), totals)
            if again and not any(metric in SPLITS[name][1] for *_, metric in totals):
                continue  # nothing new in it: keep what's saved
            save_instance(conn, app_id, name, day, inst["id"], totals)
            read += 1
    return read


def save_instance(conn: sqlite3.Connection, app_id: str, report: str, processing_date: str, instance_id: str,
                  totals: Totals) -> None:
    """Replace one file's rows, all or nothing."""
    with conn:
        conn.execute("DELETE FROM asc_rows WHERE app_id = ? AND report = ? AND processing_date = ?",
                     (app_id, report, processing_date))
        conn.executemany(
            "INSERT INTO asc_rows (app_id, report, processing_date, date, territory, device, metric, value, uniques) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(app_id, report, processing_date, d, t, dev, m, v, u) for (d, t, dev, m), (v, u) in totals.items()])
        conn.execute("INSERT OR REPLACE INTO asc_instances VALUES (?, ?, ?, ?, ?)",
                     (app_id, report, processing_date, instance_id, db.now()))


# Apple's own apps aren't in its store lookup.
APPLE_APPS = {"com.apple.Safari": "Safari", "com.apple.mobilesafari": "Safari",
              "com.apple.MobileSMS": "Messages", "com.apple.mobilemail": "Mail"}


def name_referrers(conn: sqlite3.Connection, client: Client) -> int:
    """Look up the name of each app that sent downloads and hasn't been looked up yet, at most
    LOOKUPS_PER_PULL a pull. An app the store doesn't list is remembered as unnamed. The first failed
    lookup ends the round (the lookup is down or busy), and the rest wait for the next pull."""
    ids = {r["metric"].split(":", 2)[2] for r in conn.execute(
        "SELECT DISTINCT metric FROM asc_rows WHERE report = ? AND metric LIKE 'via:from_app:%'", (REFERRERS,))}
    known = {r["bundle_id"] for r in conn.execute("SELECT bundle_id FROM app_names")}
    named, asked = 0, 0
    for bundle_id in sorted(ids - known):
        name = APPLE_APPS.get(bundle_id)
        if not name:
            if asked == LOOKUPS_PER_PULL:
                break
            asked += 1
            try:
                name = client.app_name(bundle_id)
            except (AscError, httpx.HTTPError, ValueError):
                break
        with conn:
            conn.execute("INSERT OR REPLACE INTO app_names VALUES (?, ?, ?)", (bundle_id, name, db.now()))
        named += 1
    return named


# Apple's own list of an app's reviews: every country, and the reply posted in App Store
# Connect. The Sales-role key can read it. At most this many pages of 200, newest first.
REVIEW_PAGES = 5


def _utc(text: str) -> str:
    """Apple's "2026-11-26T10:13:17-08:00" -> "2026-11-26T18:13:17Z", the form AsoBeast uses."""
    return dt.datetime.fromisoformat(text).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_reviews(client: Client, app_id: str) -> dict:
    """{"reviews": [...newest first], "total": how many Apple has}. Apple doesn't say which
    app version a review was left on; AsoBeast's copy does, for the reviews it has."""
    page = client.get(f"/v1/apps/{app_id}/customerReviews", {
        "sort": "-createdDate", "limit": 200, "include": "response",
        "fields[customerReviewResponses]": "responseBody,lastModifiedDate,state"})
    total = (page.get("meta") or {}).get("paging", {}).get("total")
    reviews = []
    for read in range(1, REVIEW_PAGES + 1):
        replies = {r["id"]: r["attributes"] for r in page.get("included", [])
                   if r.get("type") == "customerReviewResponses"}
        for item in page.get("data", []):
            a = item["attributes"]
            link = ((item.get("relationships") or {}).get("response") or {}).get("data") or {}
            reply = replies.get(link.get("id"))
            reviews.append({
                "reviewId": item["id"], "score": a["rating"], "title": a.get("title"), "text": a.get("body"),
                "userName": a.get("reviewerNickname"), "reviewedAt": _utc(a["createdDate"]),
                "territory": a.get("territory"),
                "appleReply": {"text": reply.get("responseBody"), "state": reply.get("state"),
                               "at": reply.get("lastModifiedDate")} if reply else None})
        nxt = (page.get("links") or {}).get("next")
        if not nxt or read == REVIEW_PAGES:
            break  # past the last page read, a failed request would lose the pages already read
        page = client.get(nxt.removeprefix(API))
    return {"reviews": reviews, "total": max(total or 0, len(reviews))}


# Apple's crash counts by app version, device and OS version. Apple fills this
# report only from users who share analytics with developers, and only once at
# least five of them hit crashes; a day can still grow for five days.
CRASH_REPORT = "App Crashes"


def parse_crashes(data: bytes) -> dict[tuple[str, str, str, str], list[float]]:
    """A gzipped App Crashes file -> {(date, app version, device, OS version): [crashes, devices]}."""
    totals: dict[tuple[str, str, str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
    text = gzip.decompress(data).decode("utf-8-sig")
    for row in csv.DictReader(io.StringIO(text), delimiter="\t"):
        entry = totals[(row["Date"], row["App Version"], row["Device"], row["Platform Version"])]
        entry[0] += _num(row["Crashes"])
        entry[1] += _num(row["Unique Devices"])
    return dict(totals)


def pull_crashes(conn: sqlite3.Connection, client: Client, app_id: str, today: dt.date | None = None) -> int:
    """Read every App Crashes daily file not yet saved, plus the last few days
    again. Returns files read. Apple writes a file only for days it has crashes
    to show, so none at all is normal for a small app."""
    today = today or dt.date.today()
    refresh_from = (today - dt.timedelta(days=REFRESH_DAYS)).isoformat()
    request_id = ongoing_request_id(client, app_id)
    report_id = next((r["id"] for r in client.paged(f"/v1/analyticsReportRequests/{request_id}/reports",
                                                    {"limit": 200})
                      if r["attributes"]["name"] == CRASH_REPORT), None)
    if report_id is None:
        raise AscError(f"App {app_id} has no {CRASH_REPORT} report in its analytics report request.")
    saved = {r["processing_date"] for r in conn.execute(
        "SELECT processing_date FROM asc_instances WHERE app_id = ? AND report = ?", (app_id, CRASH_REPORT))}
    read = 0
    for inst in client.paged(f"/v1/analyticsReports/{report_id}/instances",
                             {"filter[granularity]": "DAILY", "limit": 200}):
        day = inst["attributes"]["processingDate"]
        if day in saved and day < refresh_from:
            continue
        totals: dict[tuple[str, str, str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for seg in client.paged(f"/v1/analyticsReportInstances/{inst['id']}/segments"):
            for key, (crashes, devices) in parse_crashes(client.download(seg["attributes"]["url"])).items():
                totals[key][0] += crashes
                totals[key][1] += devices
        save_crashes(conn, app_id, day, inst["id"], totals)
        read += 1
    return read


def save_crashes(conn: sqlite3.Connection, app_id: str, processing_date: str, instance_id: str,
                 totals: dict[tuple[str, str, str, str], list[float]]) -> None:
    """Replace one App Crashes file's rows, all or nothing."""
    with conn:
        conn.execute("DELETE FROM apple_crash_rows WHERE app_id = ? AND processing_date = ?",
                     (app_id, processing_date))
        conn.executemany("INSERT INTO apple_crash_rows VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         [(app_id, processing_date, d, v, dev, os, c, n)
                          for (d, v, dev, os), (c, n) in totals.items()])
        conn.execute("INSERT OR REPLACE INTO asc_instances VALUES (?, ?, ?, ?, ?)",
                     (app_id, CRASH_REPORT, processing_date, instance_id, db.now()))


# Sales and Trends product types: first-time downloads and repeat downloads
# (iPhone, universal, iPad, Mac and the Apple Arcade/education variants).
# Updates (7, 7F, ...) and in-app purchases (IA1, ...) are left out.
FIRST_TIME_TYPES = {"1", "1F", "1T", "F1", "1E", "1EP", "1EU"}
REDOWNLOAD_TYPES = {"3", "3F", "3T", "F3"}
# Apple keeps a year of daily sales reports.
SALES_HISTORY_DAYS = 365


def parse_sales(data: bytes) -> dict[tuple[str, str, str, str], float]:
    """A gzipped daily sales summary -> {(app_id, territory, device, metric): units}."""
    totals: dict[tuple[str, str, str, str], float] = defaultdict(float)
    text = gzip.decompress(data).decode("utf-8-sig")
    for row in csv.DictReader(io.StringIO(text), delimiter="\t"):
        kind = row["Product Type Identifier"]
        metric = ("first_time_units" if kind in FIRST_TIME_TYPES
                  else "redownload_units" if kind in REDOWNLOAD_TYPES else None)
        if metric:
            totals[(row["Apple Identifier"], row["Country Code"], row["Device"], metric)] += _num(row["Units"])
    return dict(totals)


def pull_sales(conn: sqlite3.Connection, client: Client, vendor_number: str, today: dt.date | None = None) -> int:
    """Read every daily sales report of the past year not yet saved, plus the
    last few days again. Keeps every app on the account. Returns days read."""
    today = today or dt.date.today()
    refresh_from = (today - dt.timedelta(days=REFRESH_DAYS)).isoformat()
    saved = {r["date"] for r in conn.execute("SELECT date FROM sales_days")}
    read = 0
    for back in range(SALES_HISTORY_DAYS, 0, -1):
        day = (today - dt.timedelta(days=back)).isoformat()
        if day in saved and day < refresh_from:
            continue
        data = client.sales_report(vendor_number, day)
        with conn:
            if data is not None:
                conn.execute("DELETE FROM sales_rows WHERE date = ?", (day,))
                conn.executemany("INSERT INTO sales_rows VALUES (?, ?, ?, ?, ?, ?)",
                                 [(day, a, t, d, m, v) for (a, t, d, m), v in parse_sales(data).items()])
            conn.execute("INSERT OR REPLACE INTO sales_days VALUES (?, ?, ?)", (day, db.now(), int(data is not None)))
        read += 1
    return read
