"""AsoBeast: rankings, competitors, keyword coverage, actions, ratings and reviews.

The hub reads AsoBeast's API inside the server (http://asobeast-api:4000) with a
read-only token, and saves each answer as a daily snapshot. Built against
AsoBeast 1.13.0; test the hub after changing ASOBEAST_VERSION.
"""
import datetime as dt
import sqlite3

import httpx

from . import db, discover
from .settings import App, Settings

STORES = {"app_store": "APP_STORE", "google_play": "GOOGLE_PLAY"}
RANKING_DAYS = 30
REVIEW_DAYS = 60
# AsoBeast's own words for how a keyword got tracked; MANUAL means you added it.
AUTO_SOURCES = {"TITLE", "SUBTITLE", "KEYWORD_FIELD"}


class AsoBeastError(Exception):
    """A problem worth showing on the page, in plain words."""


class Client:
    def __init__(self, base_url: str, token: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=base_url, timeout=60, transport=transport,
                                  headers={"Authorization": f"Bearer {token}"})

    def get(self, path: str, params: dict | None = None):
        r = self._http.get(path, params=params)
        if r.status_code == 401:
            raise AsoBeastError("AsoBeast refused the hub's token (revoked or expired). Make a new read-only one.")
        if r.status_code >= 400:
            raise AsoBeastError(f"AsoBeast answered {r.status_code} for {path}.")
        return r.json()


def read_apps(client: Client) -> dict[str, dict]:
    """AsoBeast app id -> its details, for the apps you track (competitors aren't listed)."""
    return {item["id"]: client.get(f"/apps/{item['id']}") for item in client.get("/apps")}


def match_apps(details: dict[str, dict], apps: list[App]) -> dict[str, str]:
    """Hub app slug -> AsoBeast app id, matched by store and store id."""
    wanted = {(STORES[a.store], a.store_id): a.slug for a in apps}
    found = {}
    for aid, detail in details.items():
        slug = wanted.get((detail["store"], detail.get("storeAppId")))
        if slug:
            found[slug] = aid
    return found


def markets(client: Client, aid: str, home: str | None) -> list[str]:
    """The countries an app tracks keywords in, its home storefront first."""
    answer = client.get(f"/apps/{aid}/keyword-countries")
    countries = [c["country"] for c in answer if isinstance(c, dict) and c.get("country")] if answer else []
    countries.sort(key=lambda c: (c != home, c))
    return countries or ([home] if home else [])


def pull(conn: sqlite3.Connection, settings: Settings, client: Client | None = None,
         today: dt.date | None = None) -> str:
    if client is None:
        token = settings.read_secret(settings.asobeast_token_file)
        if not token:
            raise AsoBeastError("The AsoBeast token isn't set up (ASOBEAST_TOKEN_FILE).")
        client = Client(settings.asobeast_url, token)
    today = today or dt.datetime.now(dt.UTC).date()  # AsoBeast's days are UTC dates
    details = read_apps(client)
    configured = [a for a in settings.apps if not a.auto]
    discovered = []
    if settings.add_apps:
        listed = {(STORES[a.store], a.store_id) for a in configured}
        for aid, d in details.items():
            # Apps that won't be added aren't asked about, so they can't fail the pull.
            if ((d["store"], d.get("storeAppId")) not in listed and not d.get("delistedAt")
                    and d.get("storeAppId") not in settings.ignore_apps):
                details[aid] = d | {"markets": markets(client, aid, d.get("country"))}
        previous, _ = db.latest_snapshot(conn, "discovered", "all")
        discovered = discover.describe(list(details.values()), settings, (previous or {}).get("apps", []))
    apps = configured + [App(**d, auto=True) for d in discovered]
    ids = match_apps(details, apps)

    # Fetch everything, then save it in one go, so a failed pull leaves the last good day intact.
    snapshots: list[tuple[str, str, object]] = [
        ("ids", "all", ids), ("actions", "all", client.get("/actions")),
        ("discovered", "all", {"apps": discovered}),
        # Visibility, audit score and their 7-day changes, per app and per linked group
        # (Lumen's Apple and Android listings), for the Monday post.
        ("portfolio", "all", client.get("/portfolio")),
        ("portfolio_insights", "all", client.get("/portfolio/insights")),
    ]
    rankings_from = (today - dt.timedelta(days=RANKING_DAYS)).isoformat()
    reviews_from = (today - dt.timedelta(days=REVIEW_DAYS)).isoformat()
    for app in apps:
        aid = ids.get(app.slug)
        if not aid:
            continue
        snapshots += [
            ("app", app.slug, client.get(f"/apps/{aid}")),
            ("compare", app.slug, client.get(f"/apps/{aid}/keywords/compare")),
            ("rankings", app.slug, client.get(f"/apps/{aid}/rankings",
                                              {"from": rankings_from, "to": today.isoformat()})),
            ("reviews", app.slug, client.get(f"/apps/{aid}/reviews", {"limit": 100})),
            ("ratings", app.slug, client.get(f"/apps/{aid}/ratings-history",
                                             {"from": reviews_from, "to": today.isoformat()})),
        ]
        for country in app.markets:
            snapshots += [
                ("keywords", f"{app.slug}:{country}", client.get(f"/apps/{aid}/keywords", {"country": country})),
                ("audit", f"{app.slug}:{country}", client.get(f"/apps/{aid}/metadata/audit", {"country": country})),
            ]
            if app.store == "app_store":
                # Every keyword field a market's search reads (the US store also reads Spanish (Mexico)).
                snapshots.append(("market", f"{app.slug}:{country}",
                                  client.get(f"/apps/{aid}/keyword-fields/market", {"country": country})))
    with conn:
        for kind, key, body in snapshots:
            db.save_snapshot(conn, today.isoformat(), kind, key, body)
    missing = [a.label for a in configured if a.slug not in ids]
    message = f"read {len(ids)} apps"
    if discovered:
        message += f" ({len(discovered)} added from AsoBeast)"
    return message + (f"; not tracked in AsoBeast: {', '.join(missing)}" if missing else "")


# A review of this many stars or fewer is one worth a reply; better ones are just good news.
REPLY_AT_OR_BELOW = 3


def reply_state(review: dict) -> str:
    """"replied", "draft" or "open". A Google Play reply is on the review itself, an
    App Store Connect reply under `appleReply`; what you mark or write in AsoBeast for
    any review sits under `reply`."""
    reply = review.get("reply") or {}
    if review.get("appleReply") or review.get("repliedAt") or reply.get("repliedAt"):
        return "replied"
    return "draft" if (reply.get("text") or "").strip() else "open"


def has_words(review: dict) -> bool:
    """A written review, not stars alone (Google Play lets you reply only to written ones)."""
    return bool((review.get("title") or "").strip() or (review.get("text") or "").strip())


def wants_reply(review: dict, reply_at_or_below: float = REPLY_AT_OR_BELOW) -> bool:
    return review["score"] <= reply_at_or_below and reply_state(review) != "replied" and has_words(review)


EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _left_at(review: dict) -> dt.datetime:
    return dt.datetime.fromisoformat(review["reviewedAt"].replace("Z", "+00:00")).astimezone(dt.UTC)


def _same_review(review: dict, by_name: bool) -> tuple:
    """A store's and AsoBeast's copies of a review: on the App Store, the same name and second;
    on Google Play (whose review files name no one), the same millisecond."""
    when = _left_at(review)
    return (review.get("userName"), when.replace(microsecond=0)) if by_name else (play_id(review),)


def play_id(review: dict) -> str:
    """A Google Play review's lasting id: the millisecond it was left, which Play's review file
    and AsoBeast's copy share, so a review seen first in one keeps its to-do when the other catches up."""
    return f"play-{(_left_at(review) - EPOCH) // dt.timedelta(milliseconds=1)}"


# What AsoBeast's copy fills in when the store's own copy lacks it.
FROM_ASOBEAST = ("userName", "version", "reply", "repliedAt", "replyText", "language", "translation")


def saved_reviews(conn: sqlite3.Connection, app: App) -> dict:
    """An app's saved reviews: {"reviews": [...], "total": how many the store has}. AsoBeast
    reads one country's store. The hub also reads the store's own list, every country with
    the replies posted there: App Store Connect's for an Apple app, Play Console's review
    files for a Google Play app. The two are merged, keeping AsoBeast's reviewer name, app
    version, draft and replied mark, and any review only AsoBeast has. A copy that could
    match more than one review is left unmerged, so no reply mark moves to the wrong review."""
    beast = db.latest_snapshot(conn, "reviews", app.slug)[0] or {}
    own = db.latest_snapshot(conn, "apple_reviews" if app.store == "app_store" else "play_reviews", app.slug)[0]
    play = app.store == "google_play"
    if own is None:
        found = beast.get("reviews", [])
        return {"reviews": [r | {"reviewId": play_id(r)} for r in found] if play else found,
                "total": beast.get("total")}
    by_name, mine = not play, own.get("reviews", [])
    theirs: dict[tuple, list[dict]] = {}
    for r in beast.get("reviews", []):
        theirs.setdefault(_same_review(r, by_name), []).append(r)
    ours: dict[tuple, int] = {}
    for r in mine:
        ours[_same_review(r, by_name)] = ours.get(_same_review(r, by_name), 0) + 1
    merged = []
    for r in mine:
        key = _same_review(r, by_name)
        if ours[key] == 1 and len(theirs.get(key, [])) == 1:
            match = theirs.pop(key)[0]
            r = r | {k: match[k] for k in FROM_ASOBEAST if r.get(k) is None and match.get(k) is not None}
        merged.append(r | {"reviewId": play_id(r)} if play else r)
    merged += [r | {"reviewId": play_id(r)} if play else r for rs in theirs.values() for r in rs]
    # AsoBeast's extra reviews may be ones past the newest the store gave, so they aren't added to its total.
    return {"reviews": merged, "total": max(own.get("total") or 0, len(merged))}


def is_hidden(keyword: dict, prefs: dict) -> bool:
    """Single words AsoBeast added from the listing itself (it re-adds them every
    day), unless config.toml keeps them. Keywords you added always show."""
    if not prefs.get("hide_single_words") or keyword.get("source") not in AUTO_SOURCES:
        return False
    text = keyword["text"]
    return " " not in text.strip() and text not in prefs.get("keep_single_words", [])


def hidden_ids(conn: sqlite3.Connection, app: App, prefs: dict) -> set[str]:
    out = set()
    for country in app.markets:
        keywords, _ = db.latest_snapshot(conn, "keywords", f"{app.slug}:{country}")
        out |= {k["keywordId"] for k in keywords or [] if is_hidden(k, prefs)}
    return out


def ranked(point: dict) -> int:
    """A position for comparing: not found within the checked depth counts as just past it."""
    return point["position"] if point.get("position") is not None else (point.get("depth") or 200) + 1


def position_label(position: int | None, depth: int | None) -> str:
    if position is not None:
        return f"#{position}"
    return f"not in top {depth}" if depth else "not checked yet"


def has_rankings(conn: sqlite3.Connection, app: App, country: str) -> bool:
    """Whether any keyword positions have been read for this app in one market."""
    series, _ = db.latest_snapshot(conn, "rankings", app.slug)
    return any(s["country"] == country and s["points"] for s in (series or {}).get("series", []))


def moves(conn: sqlite3.Connection, app: App, prefs: dict, country: str, days: int = 7) -> list[dict]:
    """How each shown keyword's position changed over the last `days` checked days
    in one market, biggest moves first. `change` > 0 means it moved up."""
    series, _ = db.latest_snapshot(conn, "rankings", app.slug)
    hidden = hidden_ids(conn, app, prefs)
    out = []
    for s in (series or {}).get("series", []):
        if s["country"] != country or s["keywordId"] in hidden or not s["points"]:
            continue
        points = sorted(s["points"], key=lambda p: p["date"])
        latest = points[-1]
        cutoff = (dt.date.fromisoformat(latest["date"]) - dt.timedelta(days=days)).isoformat()
        earlier = next((p for p in reversed(points) if p["date"] <= cutoff), points[0])
        if earlier is latest or (earlier.get("position") is None and latest.get("position") is None):
            continue
        out.append({"keywordId": s["keywordId"], "text": s["text"], "country": country,
                    "before": earlier, "after": latest, "change": ranked(earlier) - ranked(latest)})
    return sorted(out, key=lambda m: -abs(m["change"]))
