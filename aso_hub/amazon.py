"""Amazon Appstore report files, uploaded by hand under Settings → Connections.

Amazon offers no way to fetch installs or active users: the Developer Console's
Download Center has them as one CSV a month (Reports → Download Center), about
three days behind for installs and four for active users. The hub reads two:

- Acquisition: daily installs (unique), install events and current user installs.
- Engagement: daily, weekly and monthly active users.

Each row is one day, device type (Fire TV, Fire Tablet) and Amazon store
(Amazon.com, Amazon.co.uk, ...). Amazon lists "ALL" among the stores and device
types, so a file may hold total rows beside the others; totals use them when
they are there and add up the others when they aren't, never both.

Uploading a file again (Amazon rewrites the current month every day) replaces
the days it covers, so nothing is counted twice.
"""
import csv
import datetime as dt
import io
import re
import sqlite3
import zipfile

from . import db

ALL = "ALL"
# Amazon's column -> the hub's metric, per kind of file.
KINDS = {
    "installs": {"Daily Installs (unique)": "installs", "Daily Install Events": "install_events",
                 "Current User Installs": "current_installs"},
    "active users": {"Daily Active Users": "dau", "Weekly Active Users": "wau", "Monthly Active Users": "mau"},
}
# Levels on a day, not counts over it: never added up across days.
LEVELS = {"current_installs", "dau", "wau", "mau"}
ASIN = re.compile(r"[A-Z0-9]{10}")
UNZIPPED_LIMIT = 50_000_000  # what a .zip may hold once opened; a month of rows is far less


class FileError(Exception):
    """Why a file wasn't read, in plain words."""


def _key(header: str) -> str:
    """"Daily Installs (unique)" -> "dailyinstallsunique", so spacing and case don't matter."""
    return re.sub(r"[^a-z0-9]", "", (header or "").lower())


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        raise FileError("That file isn't plain text, or it's cut short. Choose the .csv file from Amazon's "
                        "Download Center.") from None


def _date(text: str) -> str:
    """Amazon's MM-DD-YYYY (also MM/DD/YYYY or YYYY-MM-DD) -> YYYY-MM-DD."""
    text = (text or "").strip()
    for pattern in ("%m-%d-%Y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    raise FileError(f"A row has a date the hub can't read: “{text[:20]}”.")


def _number(text: str) -> float | None:
    text = (text or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        raise FileError(f"A row has a number the hub can't read: “{text[:20]}”.") from None


def _csv_files(raw: bytes) -> list[str]:
    """The CSV text in an upload: the file itself, or each .csv inside a .zip."""
    if raw[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                names = [n for n in z.namelist() if n.lower().endswith(".csv")]
                if not names:
                    raise FileError("That .zip file has no .csv file inside.")
                # Counted while opening, not from the sizes the .zip claims, so a tiny file can't unpack to gigabytes.
                left, texts = UNZIPPED_LIMIT, []
                for n in names:
                    with z.open(n) as member:
                        data = member.read(left + 1)
                    left -= len(data)
                    if left < 0:
                        raise FileError("That .zip file is far bigger once opened than an Amazon report.")
                    texts.append(_text(data))
                return texts
        except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, EOFError):
            raise FileError("That .zip file can't be opened.") from None
    return [_text(raw)]


def parse(raw: bytes) -> tuple[str, list[tuple[str, str, str, str, str, float]]]:
    """(kind, rows) from one upload, each row (asin, date, store, device, metric, value)."""
    if not raw.strip():
        raise FileError("That file is empty.")
    kinds, out = set(), []
    for text in _csv_files(raw):
        reader = csv.DictReader(io.StringIO(text))
        columns = {_key(h): h for h in reader.fieldnames or []}
        kind = next((k for k, metrics in KINDS.items() if all(_key(c) in columns for c in metrics)), None)
        if kind is None:
            if any(w in " ".join(columns) for w in ("review", "rating", "star")):
                raise FileError("That looks like a reviews file. The hub reads Amazon's acquisition (installs) and "
                                "engagement (active users) files so far.")
            if "transactionid" in columns or "estimatedearnings" in columns:
                raise FileError("That's a sales or earnings file. The hub reads Amazon's acquisition (installs) "
                                "and engagement (active users) files so far.")
            raise FileError("The hub doesn't recognize that file. Choose an acquisition or engagement report from "
                            "Amazon's Download Center.")
        need = ("date", "devicetype", "marketplace", "appasin")
        if not all(n in columns for n in need):
            raise FileError("That file is missing the Date, Device Type, Marketplace or App ASIN column.")
        kinds.add(kind)
        for row in reader:
            if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
                continue  # a blank line
            asin = (row[columns["appasin"]] or "").strip().upper()
            if not ASIN.fullmatch(asin):
                raise FileError(f"A row has an App ASIN the hub can't read: “{asin[:20]}”.")
            day = _date(row[columns["date"]])
            store = (row[columns["marketplace"]] or "").strip() or ALL
            device = (row[columns["devicetype"]] or "").strip() or ALL
            for column, metric in KINDS[kind].items():
                value = _number(row[columns[_key(column)]])
                if value is not None:
                    out.append((asin, day, ALL if store.upper() == ALL else store,
                                ALL if device.upper() == ALL else device, metric, value))
    if len(kinds) > 1:
        raise FileError("Upload the installs file and the active users file one at a time.")
    if not out:
        raise FileError("That file has no rows yet.")
    return kinds.pop(), out


def save(conn: sqlite3.Connection, name: str, raw: bytes) -> dict:
    """Read one upload and keep its numbers, replacing the days it covers for its apps."""
    kind, rows = parse(raw)
    metrics = tuple(KINDS[kind].values())
    covered = sorted({(asin, day) for asin, day, *_ in rows})
    asins = sorted({asin for asin, _ in covered})
    days = sorted({day for _, day in covered})
    marks = ",".join("?" * len(metrics))
    with conn:  # all or nothing
        for asin, day in covered:
            conn.execute(f"DELETE FROM amazon_rows WHERE asin = ? AND date = ? AND metric IN ({marks})",  # noqa: S608
                         (asin, day, *metrics))
        # A file can repeat a row (the same day, store and device): its numbers are added together.
        totals: dict[tuple, float] = {}
        for asin, day, store, device, metric, value in rows:
            key = (asin, day, store, device, metric)
            totals[key] = totals.get(key, 0) + value
        conn.executemany("INSERT INTO amazon_rows VALUES (?, ?, ?, ?, ?, ?)",
                         [(*key, value) for key, value in totals.items()])
        conn.execute("INSERT INTO amazon_files (name, kind, uploaded_at, first_date, last_date, asins, rows) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     ((name or "upload.csv")[:200], kind, db.now(), days[0], days[-1], ",".join(asins), len(rows)))
    return {"kind": kind, "asins": asins, "first": days[0], "last": days[-1], "days": len(days)}


def _pick(rows: list[sqlite3.Row], column: str) -> list[sqlite3.Row]:
    """The total rows for one dimension when the file has them, else every row."""
    totals = [r for r in rows if r[column] == ALL]
    return totals or rows


def _total(rows: list[sqlite3.Row]) -> float:
    """One day's total: Amazon's all-stores rows if there are any, else each store's, and within
    each store its all-devices row if it has one, else its devices added up."""
    stores: dict[str, list[sqlite3.Row]] = {}
    for r in _pick(rows, "marketplace"):
        stores.setdefault(r["marketplace"], []).append(r)
    return sum(r["value"] for group in stores.values() for r in _pick(group, "device"))


def daily(conn: sqlite3.Connection, asin: str, metric: str) -> dict[str, float]:
    """Day -> the app's total for one metric, over every Amazon store and device."""
    by_day: dict[str, list[sqlite3.Row]] = {}
    for r in conn.execute("SELECT date, marketplace, device, value FROM amazon_rows WHERE asin = ? AND metric = ?",
                          (asin, metric)):
        by_day.setdefault(r["date"], []).append(r)
    return {d: _total(rows) for d, rows in sorted(by_day.items())}


def by_store(conn: sqlite3.Connection, asin: str, metric: str, first: str, last: str) -> list[tuple[str, float]]:
    """One counted metric per Amazon store from `first` to `last`, most first."""
    cells: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for r in conn.execute("SELECT date, marketplace, device, value FROM amazon_rows WHERE asin = ? AND metric = ? "
                          "AND marketplace != ? AND date BETWEEN ? AND ?", (asin, metric, ALL, first, last)):
        cells.setdefault((r["date"], r["marketplace"]), []).append(r)
    totals: dict[str, float] = {}
    for (_, store), rows in cells.items():
        totals[store] = totals.get(store, 0) + sum(r["value"] for r in _pick(rows, "device"))
    return sorted(((s, v) for s, v in totals.items() if v), key=lambda sv: (-sv[1], sv[0]))


def latest_day(conn: sqlite3.Connection, asin: str, metric: str) -> str | None:
    row = conn.execute("SELECT MAX(date) AS d FROM amazon_rows WHERE asin = ? AND metric = ?",
                       (asin, metric)).fetchone()
    return row["d"] if row else None


def uploads(conn: sqlite3.Connection, limit: int = 8) -> list[dict]:
    """The latest files read, newest first."""
    return [dict(r) for r in conn.execute("SELECT * FROM amazon_files ORDER BY id DESC LIMIT ?", (limit,))]


def last_upload(conn: sqlite3.Connection, asin: str, kind: str = "installs") -> str | None:
    """When a file with this app's numbers of this kind was last read."""
    row = conn.execute("SELECT MAX(uploaded_at) AS at FROM amazon_files WHERE kind = ? AND ',' || asins || ',' LIKE ?",
                       (kind, f"%,{asin},%")).fetchone()
    return row["at"] if row else None
