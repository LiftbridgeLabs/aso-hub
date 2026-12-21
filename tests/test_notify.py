import dataclasses
import datetime as dt
import json

import httpx
import pytest

from aso_hub import db, keywords, notify

WEBHOOK = "https://discord.com/api/webhooks/123/secret-part"


class FakeDiscord:
    def __init__(self, status=200):
        self.posts = []
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.params["wait"] == "true"
        self.posts.append(json.loads(request.content))
        return httpx.Response(self.status, json={"id": "1"})


@pytest.fixture
def hooked(cfg, tmp_path):
    path = tmp_path / "discord-webhook"
    path.write_text(WEBHOOK + "\n")
    return dataclasses.replace(cfg, discord_webhook_file=path)


def add_action(conn, key, kind="do", priority="medium", first_seen="2026-10-28T13:00:00+00:00", resolved=None):
    with conn:
        conn.execute("INSERT OR REPLACE INTO hub_actions (rule, app_slug, key, title, detail, priority, kind, "
                     "first_seen, last_seen, resolved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     ("keyword_drop", "lumen-ios", key, f"Title {key}", f"Detail {key}", priority, kind,
                      first_seen, first_seen, resolved))


def add_asobeast(conn, items):
    with conn:
        db.save_snapshot(conn, "2026-10-28", "ids", "all", {"lumen-android": "a2"})
        db.save_snapshot(conn, "2026-10-28", "actions", "all", {"items": items})


def beast_item(iid, status="OPEN", reopen=0, rule="keyword.push_to_top10"):
    return {"id": iid, "rule": rule, "status": status, "priority": "high", "reopenCount": reopen,
            "firstSeenAt": "2026-10-25T03:09:08Z", "scope": {"appId": "a2", "country": "us", "keywordText": "x"},
            "evidence": {}}


def test_new_todos_post_once(hooked, conn):
    add_action(conn, "us:k1", priority="low")
    add_action(conn, "us:k2", kind="fyi")
    add_asobeast(conn, [beast_item("b1"), beast_item("b2", status="SNOOZED")])
    discord = FakeDiscord()
    transport = httpx.MockTransport(discord)

    assert notify.send(conn, hooked, transport) == "posted 2 new to-dos"
    [post] = discord.posts
    text = post["content"]
    assert text.startswith("**ASO Hub: 2 new to-dos**")
    assert text.index("Push a keyword into the top 10") < text.index("Title us:k1")  # high before low
    assert "Title us:k2" not in text                                    # worth knowing stays on the page
    assert text.endswith("<http://localhost:8690/actions>")
    assert post["allowed_mentions"] == {"parse": []} and post["flags"] == 4

    assert notify.send(conn, hooked, transport) == "no new to-dos"
    assert len(discord.posts) == 1


def test_defend_a_keyword_is_worth_knowing_not_a_to_do(hooked, conn):
    add_asobeast(conn, [beast_item("b1", rule="keyword.defend")])
    discord = FakeDiscord()

    assert notify.send(conn, hooked, httpx.MockTransport(discord)) == "no new to-dos"
    assert discord.posts == []
    [item] = keywords.asobeast_actions(conn, hooked)
    assert item["kind"] == "fyi" and item["priority"] == "low"


def test_a_reopened_action_posts_again(hooked, conn):
    discord = FakeDiscord()
    transport = httpx.MockTransport(discord)
    add_action(conn, "us:k1")
    add_asobeast(conn, [beast_item("b1")])
    notify.send(conn, hooked, transport)

    add_action(conn, "us:k1", first_seen="2026-10-30T13:00:00+00:00")
    add_asobeast(conn, [beast_item("b1", reopen=1)])
    assert notify.send(conn, hooked, transport) == "posted 2 new to-dos"


def test_failed_post_is_retried_and_never_shows_the_address(hooked, conn):
    add_action(conn, "us:k1")
    with pytest.raises(notify.NotifyError, match="HTTP 500") as err:
        notify.send(conn, hooked, httpx.MockTransport(FakeDiscord(status=500)))
    assert "secret-part" not in str(err.value)

    def unreachable(request):
        raise httpx.ConnectError(f"can't reach {request.url}")

    with pytest.raises(notify.NotifyError) as err:
        notify.send(conn, hooked, httpx.MockTransport(unreachable))
    assert "secret-part" not in str(err.value)
    assert notify.send(conn, hooked, httpx.MockTransport(FakeDiscord())) == "posted 1 new to-do"


def test_no_webhook_posts_nothing(cfg, conn):
    add_action(conn, "us:k1")
    assert notify.send(conn, cfg, httpx.MockTransport(FakeDiscord())) == "no Discord webhook saved; nothing posted"


def test_a_wrong_address_is_refused(hooked, conn):
    hooked.discord_webhook_file.write_text("https://example.com/hook")
    with pytest.raises(notify.NotifyError, match="isn't a Discord webhook"):
        notify.send(conn, hooked, httpx.MockTransport(FakeDiscord()))


def test_a_long_list_goes_out_in_several_messages(hooked, conn):
    for i in range(30):
        add_action(conn, f"us:k{i:02}")
    conn.execute("UPDATE hub_actions SET detail = ?", ("d" * 400,))
    discord = FakeDiscord()
    assert notify.send(conn, hooked, httpx.MockTransport(discord)) == "posted 30 new to-dos"
    assert len(discord.posts) > 1
    assert all(len(p["content"]) <= notify.LIMIT for p in discord.posts)
    text = "".join(p["content"] for p in discord.posts)
    assert all(f"Title us:k{i:02}" in text for i in range(30))


def test_a_failed_second_message_keeps_its_items_for_next_time(hooked, conn):
    for i in range(30):
        add_action(conn, f"us:k{i:02}")
    conn.execute("UPDATE hub_actions SET detail = ?", ("d" * 400,))
    answers = iter([200, 500])
    transport = httpx.MockTransport(lambda r: httpx.Response(next(answers), json={"id": "1"}))
    with pytest.raises(notify.NotifyError):
        notify.send(conn, hooked, transport)
    done = conn.execute("SELECT COUNT(*) FROM sent_alerts").fetchone()[0]
    assert 0 < done < 30
    assert notify.send(conn, hooked, httpx.MockTransport(FakeDiscord())) == f"posted {30 - done} new to-dos"


def test_a_snoozed_hub_todo_stays_quiet_and_wakes(hooked, conn, monkeypatch):
    from fastapi.testclient import TestClient

    from aso_hub import rules, web

    monkeypatch.setattr(rules, "_today", lambda: dt.date(2026, 10, 28))
    add_action(conn, "us:k1", priority="high")
    add_action(conn, "us:k2")
    hub = TestClient(web.app, headers={"sec-fetch-site": "same-origin"}, follow_redirects=False)
    page = hub.get("/actions").text
    assert page.count("Snooze a week") == 2

    form = {"rule": "keyword_drop", "app": "lumen-ios", "key": "us:k1", "days": "7", "back": "/apps/lumen-ios"}
    r = hub.post("/actions/snooze", data=form)
    assert r.status_code == 303 and r.headers["location"].startswith("/apps/lumen-ios?saved=Snoozed")
    assert conn.execute("SELECT snoozed_until FROM hub_actions WHERE key = 'us:k1'").fetchone()[0] == "2026-11-04"
    # Quiet in Discord, listed last, and out of the menu's count.
    assert [i["title"] for i in notify.open_todos(conn, hooked)] == ["Title us:k2"]
    page = hub.get("/actions").text
    assert page.index("Title us:k2") < page.index("Title us:k1")
    assert "snoozed until Nov 4" in page and "Wake it" in page

    assert hub.post("/actions/snooze", data=form | {"days": "0"}).headers["location"].startswith(
        "/apps/lumen-ios?saved=Woken")
    assert len(notify.open_todos(conn, hooked)) == 2
    # A week later it would have woken by itself.
    hub.post("/actions/snooze", data=form)
    monkeypatch.setattr(rules, "_today", lambda: dt.date(2026, 11, 4))
    assert len(notify.open_todos(conn, hooked)) == 2


def test_snoozing_refuses_odd_requests(cfg, conn):
    from fastapi.testclient import TestClient

    from aso_hub import web

    add_action(conn, "us:k1")
    hub = TestClient(web.app, headers={"sec-fetch-site": "same-origin"}, follow_redirects=False)
    form = {"rule": "keyword_drop", "app": "lumen-ios", "key": "us:k1", "days": "7", "back": "//evil.example"}
    assert hub.post("/actions/snooze", data=form | {"days": "365"}).status_code == 400
    # Never sends you off the hub.
    assert hub.post("/actions/snooze", data=form).headers["location"].startswith("/actions?")
    assert "already+gone" in hub.post("/actions/snooze", data=form | {"key": "nope"}).headers["location"]
    # A post from another site is turned away before it gets here.
    other = TestClient(web.app, headers={"sec-fetch-site": "cross-site"}, follow_redirects=False)
    assert other.post("/actions/snooze", data=form | {"days": "0"}).status_code == 403
    assert conn.execute("SELECT snoozed_until FROM hub_actions WHERE key = 'us:k1'").fetchone()[0]  # still snoozed


def test_a_poor_stars_only_rating_posts_though_its_only_worth_knowing(hooked, conn, monkeypatch):
    from aso_hub import rules
    monkeypatch.setattr(rules, "_today", lambda: dt.date(2026, 10, 28))
    stars_only = [{"reviewId": f"r{n}", "userName": "Someone", "score": n, "title": None, "text": None,
                   "territory": "SVK", "reviewedAt": "2026-10-27T05:00:00Z", "reply": None} for n in (1, 5)]
    with conn:
        db.save_snapshot(conn, "2026-10-28", "reviews", "lumen-ios", {"reviews": stars_only, "total": 2})
    only_reviews = dataclasses.replace(
        hooked, rules={n: r | {"enabled": n == "new_review"} for n, r in hooked.rules.items()})
    rules.evaluate(only_reviews, conn)
    discord = FakeDiscord()
    assert notify.send(conn, only_reviews, httpx.MockTransport(discord)) == "posted 1 new to-do"
    [post] = discord.posts
    assert post["content"].startswith("**ASO Hub: 1 new item**")
    assert "New 1★ rating" in post["content"] and "Slovakia" in post["content"]
    assert "5★" not in post["content"]
    # Still only worth knowing: no to-do count, and it posts once.
    assert conn.execute("SELECT kind FROM hub_actions WHERE key = 'r1'").fetchone()["kind"] == "fyi"
    assert notify.send(conn, only_reviews, httpx.MockTransport(discord)) == "no new to-dos"
