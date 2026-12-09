"""The scheduled pull: read every source into the database, then check the rules.

One source failing doesn't stop the others; each run is recorded so the pages
can say what is fresh and what isn't.
"""
import datetime as dt
import sqlite3
import sys
import traceback

import httpx

from . import asc, asobeast, db, notify, overlay, play, rules
from .settings import Settings

# AsoBeast first: it can add apps that the store pulls then read.
SOURCES = ("asobeast", "asc", "play")


def _pull_asc(settings: Settings, conn: sqlite3.Connection) -> str:
    if not any(a.store == "app_store" for a in settings.apps):
        return "no App Store apps to read"
    key = settings.read_secret(settings.asc_key_path)
    if not (settings.asc_issuer_id and settings.asc_key_id and key and settings.asc_vendor_number):
        raise asc.AscError("App Store Connect isn't set up "
                           "(ASC_ISSUER_ID, ASC_KEY_ID, ASC_KEY_PATH, ASC_VENDOR_NUMBER).")
    client = asc.Client(settings.asc_issuer_id, settings.asc_key_id, key)
    days = asc.pull_sales(conn, client, settings.asc_vendor_number)
    files, reviews, waiting, failed = 0, 0, [], []
    for app in settings.apps:
        if app.store == "app_store":
            try:
                files += asc.pull_app(conn, client, app.apple_id)
            except asc.NoReportRequest:
                # A new app: its downloads still come from the sales reports above.
                waiting.append(app.label)
            except asc.AscError as e:
                failed.append(f"{app.label}: {e}")
            except httpx.HTTPError as e:
                # Network errors can carry a report file's presigned link; keep only the kind.
                failed.append(f"{app.label}: couldn't reach Apple ({type(e).__name__})")
            # Reviews need no report request, so a new app gets them too.
            try:
                found = asc.fetch_reviews(client, app.apple_id)
                with conn:
                    db.save_snapshot(conn, dt.date.today().isoformat(), "apple_reviews", app.slug, found)
                reviews += len(found["reviews"])
            except asc.AscError as e:
                failed.append(f"{app.label} reviews: {e}")
            except httpx.HTTPError as e:
                failed.append(f"{app.label} reviews: couldn't reach Apple ({type(e).__name__})")
    # Names for the apps that sent downloads; a lookup that fails is tried again next time.
    asc.name_referrers(conn, client)
    if failed:
        # Raised after the loop, so one app's problem doesn't stop the apps after it.
        raise asc.AscError("; ".join(failed))
    message = f"read {days} sales days, {files} analytics files and {reviews} reviews"
    return message + (f"; no store page reports requested yet: {', '.join(waiting)}" if waiting else "")


def _pull_asobeast(settings: Settings, conn: sqlite3.Connection) -> str:
    return asobeast.pull(conn, settings)


def _pull_play(settings: Settings, conn: sqlite3.Connection) -> str:
    if not any(a.store == "google_play" for a in settings.apps):
        return "no Google Play apps to read"
    return play.pull(conn, settings)


PULLS = {"asc": _pull_asc, "asobeast": _pull_asobeast, "play": _pull_play}
KNOWN_ERRORS = (asc.AscError, asobeast.AsoBeastError, play.PlayError)


def run(settings: Settings, conn: sqlite3.Connection, sources=SOURCES) -> bool:
    all_ok = True
    for source in sources:
        run_id = db.start_run(conn, source)
        try:
            message = PULLS[source](overlay.effective(settings, conn), conn)
            db.finish_run(conn, run_id, True, message)
            print(f"{source}: {message}")
        except KNOWN_ERRORS as e:
            all_ok = False
            db.finish_run(conn, run_id, False, str(e))
            print(f"{source} failed: {e}", file=sys.stderr)
        except httpx.HTTPError as e:
            # Network errors can carry a report file's presigned link; keep only the kind.
            all_ok = False
            db.finish_run(conn, run_id, False, f"Couldn't reach {source} ({type(e).__name__}).")
            print(f"{source} failed: {type(e).__name__}", file=sys.stderr)
        except Exception as e:
            all_ok = False
            db.finish_run(conn, run_id, False, f"Unexpected error: {type(e).__name__}. See the hub's log.")
            traceback.print_exc()
    settings = overlay.effective(settings, conn)
    rules.evaluate(settings, conn)
    all_ok = _notify(settings, conn) and all_ok
    return all_ok


def _notify(settings: Settings, conn: sqlite3.Connection) -> bool:
    """Post new to-dos. A failed post is retried on the next pull, since nothing is marked sent."""
    run_id = db.start_run(conn, "discord")
    try:
        message = notify.send(conn, settings)
    except notify.NotifyError as e:
        db.finish_run(conn, run_id, False, str(e))
        print(f"discord failed: {e}", file=sys.stderr)
        return False
    db.finish_run(conn, run_id, True, message)
    print(f"discord: {message}")
    return True
