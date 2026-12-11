import sqlite3
import threading

from aso_hub import db

OLD_VIEW = """CREATE VIEW IF NOT EXISTS asc_current AS
SELECT r.* FROM asc_rows r
JOIN (SELECT app_id, report, date, MAX(processing_date) AS newest FROM asc_rows GROUP BY app_id, report, date) n
  ON r.app_id = n.app_id AND r.report = n.report AND r.date = n.date AND r.processing_date = n.newest"""


def test_newest_file_counts_and_an_older_database_gets_the_faster_view(tmp_path):
    path = tmp_path / "hub.db"
    with sqlite3.connect(path) as old:   # a database from before 2.8.2
        old.execute("CREATE TABLE asc_rows (app_id TEXT NOT NULL, report TEXT NOT NULL, processing_date TEXT NOT NULL,"
                    " date TEXT NOT NULL, territory TEXT NOT NULL, device TEXT NOT NULL, metric TEXT NOT NULL,"
                    " value REAL NOT NULL, uniques REAL,"
                    " PRIMARY KEY (app_id, report, processing_date, date, territory, device, metric))")
        old.execute(OLD_VIEW)
        # Dec 6 in two files (Apple restates it, revised up), Dec 7 in one; another app and report alongside.
        old.executemany("INSERT INTO asc_rows VALUES (?, ?, ?, ?, 'US', 'iPhone', 'm', ?, NULL)", [
            ("a", "r", "2026-12-07", "2026-12-06", 5), ("a", "r", "2026-12-08", "2026-12-06", 7),
            ("a", "r", "2026-12-08", "2026-12-07", 3), ("b", "r", "2026-12-07", "2026-12-06", 9),
            ("a", "s", "2026-12-09", "2026-12-06", 1)])

    conn = db.connect(path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'asc_current'").fetchone()["sql"]
    assert sql == db.ASC_CURRENT
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'asc_rows_newest'").fetchone()
    assert db.daily_totals(conn, "a", "m") == {"2026-12-06": 8, "2026-12-07": 3}   # 7 (newest r) + 1 (s)
    assert db.daily_totals(conn, "b", "m") == {"2026-12-06": 9}
    plan = " ".join(r["detail"] for r in conn.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM asc_current WHERE app_id = 'a' AND metric = 'm'"))
    assert "asc_rows_newest" in plan and "SCAN" not in plan   # never reads every app's rows
    conn.close()
    # Opening it again leaves the view alone.
    conn = db.connect(path)
    assert conn.execute("SELECT sql FROM sqlite_master WHERE name = 'asc_current'").fetchone()["sql"] == db.ASC_CURRENT
    conn.close()


def test_a_second_connection_waits_and_finds_the_view_replaced(tmp_path):
    path = tmp_path / "hub.db"
    db.connect(path).close()
    with sqlite3.connect(path) as old:
        old.execute("DROP VIEW asc_current")
        old.execute(OLD_VIEW)
    first = sqlite3.connect(path, isolation_level=None)
    first.row_factory = sqlite3.Row
    first.execute("BEGIN IMMEDIATE")   # another connection is replacing it right now
    first.execute("DROP VIEW asc_current")
    first.execute(db.ASC_CURRENT)
    seen = {}

    def open_hub():
        conn = db.connect(path)
        seen["sql"] = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'asc_current'").fetchone()["sql"]
        conn.close()

    waiting = threading.Thread(target=open_hub)
    waiting.start()
    waiting.join(0.3)
    assert waiting.is_alive()          # waits for the write lock instead of failing
    first.execute("COMMIT")
    waiting.join(5)
    assert seen["sql"] == db.ASC_CURRENT
    first.close()
