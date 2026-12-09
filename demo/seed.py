"""Fill a throwaway database with made-up numbers, to look at the pages or take screenshots.

    python demo/seed.py /tmp/demo.db
    HUB_CONFIG=demo/config.toml DATABASE_PATH=/tmp/demo.db python -m aso_hub serve

Everything here is invented (the apps in demo/config.toml are examples too). Run from the repo root.
"""
import datetime as dt
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aso_hub import amazon, asc, db, metrics, rules, settings  # noqa: E402

rng = random.Random(7)  # noqa: S311 (made-up numbers, not security)
TODAY = dt.date.today()
DAYS = 60
# Per app: (daily first-time downloads, impressions per download, page views per download, paid share)
SHAPE = {"lumen-ios": (14, 55, 9, .22), "kettle-ios": (6, 40, 8, 0), "tandem-ios": (3, 30, 7, .1),
         "atlas-ios": (9, 45, 8, 0)}
KEYWORDS = {
    "lumen-ios": [("offline audiobook player", 14, 41), ("audiobook speed control", 22, 18), ("sleep timer", 9, 28),
                  ("podcast and audiobook", 31, 33), ("listen offline", 6, 7), ("self hosted media", 48, 51),
                  ("bookmark audio", 12, 12), ("chapter list", 61, 64)],
    "kettle-ios": [("read it later", 19, 18), ("rss reader", 33, 29), ("save articles", 17, 21),
                   ("feed organizer", 8, 5)],
    "tandem-ios": [("recipe scaler", 4, 4), ("cooking timer", 27, 25), ("meal planner", 55, 52)],
    "atlas-ios": [("photo map", 11, 15), ("trip photos", 24, 22), ("geotag photos", 7, 9)],
}


# Where downloads come from: a big home market and a long tail.
COUNTRIES = {"US": 52, "GB": 10, "DE": 8, "CA": 7, "AU": 5, "FR": 4, "NL": 3, "IN": 3, "JP": 2, "BR": 2, "SE": 1.5,
             "ES": 1.2, "IT": 1, "MX": .8, "PL": .6, "NZ": .5, "IE": .4, "ZA": .3}


def spread(total: int) -> dict[str, int]:
    """Split a day's downloads across COUNTRIES, at random but in proportion."""
    picks = rng.choices(list(COUNTRIES), weights=list(COUNTRIES.values()), k=total)
    return {c: picks.count(c) for c in set(picks)}


def day_str(back: int) -> str:
    return (TODAY - dt.timedelta(days=back)).isoformat()


def wobble(base: float, d: int) -> float:
    week = 1 + .18 * math.sin(d / 7 * 2 * math.pi)
    growth = 1 + .006 * (DAYS - d)
    return max(0, base * week * growth * rng.uniform(.7, 1.3))


# Where first-time downloads start, and one made-up burst from a deals app (days back -> downloads).
SOURCE_MIX = {"from_search": 55, "from_browse": 20, "from_app": 14, "from_web": 9, "from_other": 2}
BURST = {"lumen-ios": {6: 38, 5: 22}}
source_rng = random.Random(11)  # noqa: S311 (its own, so the other made-up numbers stay as they were)


def seed_sources(day: str, by_country: dict[str, int], extra: int, dl: dict, refs: dict) -> None:
    """One day of the download report: per country, split by source, plus what Apple names."""
    web = 0
    for c, n in (by_country | {"US": by_country.get("US", 0)}).items():
        burst = extra if c == "US" else 0
        dl[(day, c, "iPhone", "first_time_downloads")] = (n + burst, None)
        picks = source_rng.choices(list(SOURCE_MIX), weights=list(SOURCE_MIX.values()), k=n)
        for m in SOURCE_MIX:
            if picks.count(m) or (burst and m == "from_app"):
                dl[(day, c, "iPhone", m)] = (picks.count(m) + (burst if m == "from_app" else 0), None)
        web += picks.count("from_web")
    if extra:
        refs[(day, "US", "iPhone", "via:from_app:com.example.dealfinder")] = (round(extra * .7), None)
    if web >= 2:
        refs[(day, "US", "iPhone", "via:from_web:blog.example.com")] = (web - 1, None)
    if day.endswith(("1", "5")):
        refs[(day, "US", "iPhone", "campaign:newsletter")] = (2, None)


def seed_numbers(conn, cfg) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO app_names VALUES (?, ?, ?)",
                     ("com.example.dealfinder", "Deal Finder (example)", db.now()))
    for app in cfg.apps:
        if app.store != "app_store" or app.slug not in SHAPE:
            continue
        daily, imp_per, pv_per, paid = SHAPE[app.slug]
        disc, inst, buys, dl, refs = {}, {}, {}, {}, {}
        for d in range(DAYS, 0, -1):
            day = day_str(d)
            downloads = round(wobble(daily, d))
            by_country = spread(downloads)
            with conn:
                conn.executemany("INSERT INTO sales_rows VALUES (?, ?, ?, ?, ?, ?)",
                                 [(day, app.apple_id, c, "iPhone", "first_time_units", n)
                                  for c, n in by_country.items()])
                conn.execute("INSERT OR REPLACE INTO sales_days VALUES (?, ?, 1)", (day, db.now()))
            seed_sources(day, by_country, BURST.get(app.slug, {}).get(d, 0), dl, refs)
            impressions = round(downloads * wobble(imp_per, d))
            views = round(downloads * wobble(pv_per, d))
            disc[(day, "US", "iPhone", "impressions")] = (impressions, round(impressions * .8))
            disc[(day, "US", "iPhone", "search_impressions")] = (round(impressions * .6), round(impressions * .5))
            disc[(day, "US", "iPhone", "page_views")] = (views, round(views * .85))
            inst[(day, "US", "iPhone", "installs")] = (downloads, downloads)
            inst[(day, "US", "iPhone", "deletions")] = (round(downloads * .25), round(downloads * .25))
            if paid:
                buys[(day, "US", "iPhone", "proceeds_usd")] = (round(downloads * paid * 3.4, 2), None)
                buys[(day, "US", "iPhone", "purchases")] = (round(downloads * paid), round(downloads * paid))
        for report, rows in ((metrics.DISCOVERY, disc), (metrics.INSTALLS, inst),
                             ("App Store Purchases Standard", buys), (metrics.DOWNLOADS, dl),
                             (metrics.REFERRERS, refs)):
            if rows:
                asc.save_instance(conn, app.apple_id, report, day_str(0), f"demo-{app.slug}-{report}", rows)
    seed_play(conn, cfg)
    seed_amazon(conn, cfg)
    for source in ("asc", "asobeast", "play"):
        db.finish_run(conn, db.start_run(conn, source), True, "demo data")


def seed_play(conn, cfg) -> None:
    """Google Play's report files, as the hub saves them: whole-app installs, installs by
    country, and store visitors. Google runs a few days behind, so these end 3 days ago."""
    for app in cfg.apps:
        if app.store != "google_play":
            continue
        rows = []
        for d in range(DAYS, 2, -1):
            day = day_str(d)
            month = day[:7].replace("-", "")
            installs = round(wobble(5, d))
            visitors = round(installs * wobble(4, d))
            rows += [(f"demo/installs_{month}_overview.csv", day, "", "user_installs", installs),
                     (f"demo/installs_{month}_overview.csv", day, "", "user_uninstalls", round(installs * .3)),
                     (f"demo/installs_{month}_overview.csv", day, "", "active_devices", 400 + 3 * (DAYS - d))]
            rows += [(f"demo/installs_{month}_country.csv", day, c, "user_installs", n)
                     for c, n in spread(installs).items()]
            rows += [(f"demo/store_performance_{month}_country.csv", day, "US", "visitors", visitors),
                     (f"demo/store_performance_{month}_country.csv", day, "US", "acquisitions", installs)]
        with conn:
            conn.executemany("INSERT INTO play_rows VALUES (?, ?, ?, ?, ?, ?)",
                             [(f, app.google_package, day, t, m, v) for f, day, t, m, v in rows])


# Amazon stores and their share of a Fire TV app's installs.
AMAZON_STORES = {"Amazon.com": 70, "Amazon.co.uk": 12, "Amazon.de": 9, "Amazon.ca": 5, "Amazon.co.jp": 2,
                 "Amazon.fr": 2}


def seed_amazon(conn, cfg) -> None:
    """Amazon's acquisition and engagement files, uploaded through the same reader the
    Settings page uses: rows per store, plus Amazon's own "ALL" totals. They end 3 and 4
    days ago, as Amazon's do."""
    for app in cfg.apps:
        if app.store != "amazon":
            continue
        installs = ["Date,Device Type,Marketplace,App ASIN,App Name,Daily Installs (unique),Daily Install Events,"
                    "Current User Installs"]
        active = ["Date,Device Type,Marketplace,App ASIN,App Name,Daily Active Users,Weekly Active Users,"
                  "Monthly Active Users"]
        base = 300
        for d in range(DAYS, 2, -1):
            day = (TODAY - dt.timedelta(days=d)).strftime("%m-%d-%Y")
            picks = rng.choices(list(AMAZON_STORES), weights=list(AMAZON_STORES.values()), k=round(wobble(4, d)))
            counts = {s: picks.count(s) for s in AMAZON_STORES}
            base += sum(counts.values()) - 1
            for store, n in counts.items():
                installs.append(f"{day},Fire TV,{store},{app.amazon_asin},{app.name},{n},{n + (n > 2)},"
                                f"{round(base * AMAZON_STORES[store] / 100)}")
            total = sum(counts.values())
            installs.append(f"{day},ALL,ALL,{app.amazon_asin},{app.name},{total},{total + (total > 2)},{base}")
            if d > 3:
                dau = round(base * rng.uniform(.18, .26))
                active.append(f"{day},ALL,ALL,{app.amazon_asin},{app.name},{dau},{round(dau * 2.6)},{round(base * .7)}")
        amazon.save(conn, "demo_acquisition.csv", "\n".join(installs).encode())
        amazon.save(conn, "demo_engagement.csv", "\n".join(active).encode())
        db.finish_run(conn, db.start_run(conn, "amazon"), True, "demo data")


def seed_keywords(conn, cfg) -> None:
    for app in cfg.apps:
        for country in app.markets[:1]:
            rows, series = [], []
            for i, (text, now, before) in enumerate(KEYWORDS.get(app.slug, [])):
                kid = f"{app.slug}-{i}"
                rows.append({"keywordId": kid, "text": text, "country": country, "source": "MANUAL",
                             "latestPosition": now, "latestDepth": 200, "previousPosition": before,
                             "traffic": round(rng.uniform(1.5, 6), 1), "difficulty": round(rng.uniform(1.5, 5.5), 1),
                             "tags": []})
                path = [round(before + (now - before) * min(1, j / 8) + rng.uniform(-2, 2)) for j in range(15)]
                if text == "sleep timer":  # steady near #9, then three bad checks: raises a to-do
                    path = [9, 8, 10, 9, 9, 10, 8, 9, 9, 10, 9, 28, 29, 30, 28]
                series.append({"keywordId": kid, "text": text, "store": "APP_STORE", "country": country, "points": [
                    {"date": day_str(14 - j), "position": max(1, p), "depth": 200} for j, p in enumerate(path)]})
            if rows:
                db.save_snapshot(conn, day_str(0), "keywords", f"{app.slug}:{country}", rows)
                db.save_snapshot(conn, day_str(0), "rankings", app.slug, {"series": series})
        if app.store == "app_store":
            db.save_snapshot(conn, day_str(0), "app", app.slug,
                             {"iconUrl": "", "latestSnapshot": {"version": "1.4", "ratingAvg": 4.6,
                                                               "ratingCount": 38 if app.slug == "lumen-ios" else 9}})
            reviews = [{"reviewId": f"{app.slug}-r1", "score": 5, "title": "Does what it says",
                        "text": "Simple, fast, and nothing extra.", "reviewedAt": day_str(9) + "T12:00:00Z",
                        "version": "1.3", "repliedAt": day_str(8), "userName": "river_reader"}]
            if app.slug == "lumen-ios":  # one review waiting for a reply raises a to-do
                reviews.append({"reviewId": "lumen-r2", "score": 4, "title": "Great, one wish",
                                "text": "Would love a widget.", "reviewedAt": day_str(1) + "T09:30:00Z",
                                "version": "1.4"})
            db.save_snapshot(conn, day_str(0), "reviews", app.slug, {"reviews": reviews})
            if app.slug == "lumen-ios":  # Apple's own list adds a review from another country, with its reply
                db.save_snapshot(conn, day_str(0), "apple_reviews", app.slug, {"reviews": [
                    {"reviewId": "lumen-a1", "score": 2, "title": "Won't connect", "userName": "berlin_listener",
                     "text": "Stuck on the sign-in screen.", "reviewedAt": day_str(3) + "T08:15:00Z",
                     "territory": "DEU", "appleReply": {"text": "Sorry about that! Could you email us?",
                                                        "state": "PUBLISHED", "at": day_str(2) + "T10:00:00Z"}}]})


def main() -> None:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "demo.db")
    if path.exists():
        sys.exit(f"{path} already exists; pick a new name so nothing real is overwritten")
    import os
    os.environ["DATABASE_PATH"] = str(path)
    os.environ.setdefault("HUB_CONFIG", str(Path(__file__).resolve().parent / "config.toml"))
    cfg = settings.load()
    conn = db.connect(path)
    seed_numbers(conn, cfg)
    seed_keywords(conn, cfg)
    rules.evaluate(cfg, conn)
    conn.close()
    print(f"Wrote {path}. Run it with: HUB_CONFIG=demo/config.toml DATABASE_PATH={path} ASO_HUB_SCHEDULER=off "
          "python -m aso_hub serve (it prints the setup code for the first sign-in)")


if __name__ == "__main__":
    main()
