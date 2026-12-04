import dataclasses
import datetime as dt
import json

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from test_crash_digest import LUMEN_HOOK, TODAY, FakeAsc, FakeDiscord, FakePlay, digest_cfg  # noqa: F401

from aso_hub import asc, crash_digest, diagnostics

WEEK_START, WEEK_END = dt.date(2026, 11, 16), dt.date(2026, 11, 23)


def make_key() -> str:
    return ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


class FakeApple:
    """Answers the few paths the crash review key may read, and records every request."""

    def __init__(self, status: dict[str, int] | None = None):
        self.seen: list[tuple[str, str]] = []
        self.status = status or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.seen.append((request.method, path))
        if path in self.status:
            return httpx.Response(self.status[path], json={"errors": [{"code": "X"}]})
        if path == "/v1/builds":
            return httpx.Response(200, json={
                "data": [{"id": "b2", "attributes": {"version": "41"},
                          "relationships": {"preReleaseVersion": {"data": {"id": "p1"}}}},
                         {"id": "b1", "attributes": {"version": "40"}, "relationships": {}}],
                "included": [{"type": "preReleaseVersions", "id": "p1",
                              "attributes": {"version": "1.4", "platform": "IOS"}}]})
        if path == "/v1/builds/b2/diagnosticSignatures":
            kind = request.url.params["filter[diagnosticType]"]
            data = [{"attributes": {"signature": "Player.seek() blocked the main thread", "weight": 0.415,
                                    "diagnosticType": "HANGS"}}] if kind == "HANGS" else []
            return httpx.Response(200, json={"data": data})
        if path == "/v1/builds/b1/diagnosticSignatures":
            return httpx.Response(200, json={"data": []})
        if path == "/v1/apps/1000000001/betaFeedbackCrashSubmissions":
            return httpx.Response(200, json={"data": [
                {"attributes": {"createdDate": "2026-11-20T10:00:00Z", "deviceModel": "iPhone18,1",
                                "osVersion": "27.1"},
                 "relationships": {"build": {"data": {"id": "b2"}}}},
                {"attributes": {"createdDate": "2026-11-17T10:00:00Z"}},
                {"attributes": {"createdDate": "2026-11-23T10:00:00Z"}},  # after the week
                {"attributes": {"createdDate": "2026-11-10T10:00:00Z"}}]})
        return httpx.Response(500)


@pytest.fixture
def apple():
    return FakeApple()


@pytest.fixture
def client(apple):
    return diagnostics.client_for("issuer", "KEY2", make_key(), transport=httpx.MockTransport(apple))


def test_review_reads_builds_signatures_and_testflight_crashes(client, apple):
    r = diagnostics.review(client, "1000000001", WEEK_START, WEEK_END)
    assert r.builds == ["iOS 1.4 (41)", "build 40"]
    assert [(s.kind, s.weight, s.build) for s in r.signatures] == [("HANGS", 0.415, "iOS 1.4 (41)")]
    assert len(r.testflight_crashes) == 2
    assert diagnostics.lines(r) == [
        "Newest builds: iOS 1.4 (41), build 40.",
        "Top diagnostics:",
        "• Hang: Player.seek() blocked the main thread · 42% of reports, iOS 1.4 (41)",
        "TestFlight: 2 crash reports from testers this week.",
        "• Nov 20: iOS 1.4 (41) on iPhone18,1, OS 27.1",
        "• Nov 17: unknown build on unknown device"]
    assert {m for m, _ in apple.seen} == {"GET"}


def test_the_key_can_only_ask_for_diagnostic_paths(client, apple):
    for path in ("/v1/apps", "/v1/users", "/v1/salesReports", "/v1/builds/b1/betaBuildLocalizations",
                 "/v1/apps/1/analyticsReportRequests", "/v1/builds/b1/diagnosticSignatures/../../users"):
        with pytest.raises(asc.AscError, match="limited to crash diagnostics"):
            client.get(path)
    assert apple.seen == []  # refused before anything left the hub


def test_a_missing_key_is_said():
    with pytest.raises(asc.AscError, match="crash review key isn't set up"):
        diagnostics.client_for("issuer", None, None)


def test_a_refusal_is_reported_not_hidden(apple):
    apple.status["/v1/builds/b2/diagnosticSignatures"] = 403
    client = diagnostics.client_for("issuer", "KEY2", make_key(), transport=httpx.MockTransport(apple))
    r = diagnostics.review(client, "1000000001", WEEK_START, WEEK_END)
    assert not r.signatures
    assert any("isn't allowed to read" in line for line in diagnostics.lines(r))


def test_no_diagnostics_says_so(apple):
    apple.status["/v1/apps/1000000001/betaFeedbackCrashSubmissions"] = 404
    r = diagnostics.Review(builds=["1.4 (41)"])
    assert "Apple shows no hang, launch or disk diagnostics" in "\n".join(diagnostics.lines(r))


def test_digest_adds_diagnostics_when_the_key_is_saved(conn, digest_cfg, client):  # noqa: F811
    discord = FakeDiscord()
    cfg = dataclasses.replace(digest_cfg, asc_crash_key_id="KEY2")
    ok = crash_digest.run(cfg, conn, today=TODAY, asc_client=FakeAsc({}), diag_client=client,
                          play_client=FakePlay([], []), transport=httpx.MockTransport(discord))
    assert ok
    [(url, text)] = discord.posts
    assert url == LUMEN_HOOK
    assert "No crashes reported" in text and "• Hang: Player.seek() blocked the main thread" in text


def test_digest_is_unchanged_without_the_key(conn, digest_cfg):  # noqa: F811
    discord = FakeDiscord()
    assert crash_digest.run(digest_cfg, conn, today=TODAY, asc_client=FakeAsc({}),
                            play_client=FakePlay([], []), transport=httpx.MockTransport(discord))
    assert "Newest builds" not in discord.posts[0][1]


def test_a_diagnostics_problem_alerts_admin_but_keeps_the_crash_numbers(conn, digest_cfg, apple):  # noqa: F811
    apple.status["/v1/builds"] = 401
    bad = diagnostics.client_for("issuer", "KEY2", make_key(), transport=httpx.MockTransport(apple))
    discord = FakeDiscord()
    cfg = dataclasses.replace(digest_cfg, asc_crash_key_id="KEY2")
    ok = crash_digest.run(cfg, conn, today=TODAY, asc_client=FakeAsc({}), diag_client=bad,
                          play_client=FakePlay([], []), transport=httpx.MockTransport(discord))
    assert not ok
    assert "No crashes reported" in discord.posts[0][1]
    assert "Couldn't read Apple's build diagnostics" in discord.posts[0][1]
    assert "Lumen, iOS (Apple)" in discord.posts[1][1]
    assert json.dumps(discord.posts).count("BEGIN") == 0


def test_a_part_refused_still_alerts_admin(conn, digest_cfg, apple):  # noqa: F811
    apple.status["/v1/builds/b2/diagnosticSignatures"] = 403
    partly = diagnostics.client_for("issuer", "KEY2", make_key(), transport=httpx.MockTransport(apple))
    discord = FakeDiscord()
    cfg = dataclasses.replace(digest_cfg, asc_crash_key_id="KEY2")
    ok = crash_digest.run(cfg, conn, today=TODAY, asc_client=FakeAsc({}), diag_client=partly,
                          play_client=FakePlay([], []), transport=httpx.MockTransport(discord))
    assert not ok and "No crashes reported" in discord.posts[0][1] and len(discord.posts) == 2


def test_an_unreadable_key_file_keeps_the_digest(conn, digest_cfg, tmp_path):  # noqa: F811
    bad = tmp_path / "crash.p8"
    bad.write_bytes(b"\xff\xfe\x00")
    discord = FakeDiscord()
    cfg = dataclasses.replace(digest_cfg, asc_crash_key_id="KEY2", asc_crash_key_path=bad)
    ok = crash_digest.run(cfg, conn, today=TODAY, asc_client=FakeAsc({}), play_client=FakePlay([], []),
                          transport=httpx.MockTransport(discord))
    assert not ok and "No crashes reported" in discord.posts[0][1]
    assert "saved crash review key couldn't be read" in discord.posts[0][1]


def test_a_build_with_no_diagnostics_is_not_a_failure(apple):
    apple.status["/v1/builds/b1/diagnosticSignatures"] = 404
    client = diagnostics.client_for("issuer", "KEY2", make_key(), transport=httpx.MockTransport(apple))
    r = diagnostics.review(client, "1000000001", WEEK_START, WEEK_END)
    assert not r.notes and len(r.signatures) == 1


def test_a_long_list_of_testflight_crashes_is_cut(apple):
    crash = diagnostics.Crash(dt.date(2026, 11, 20), "iPhone18,1", "27.1", "iOS 1.4 (41)")
    out = diagnostics.lines(diagnostics.Review(builds=["iOS 1.4 (41)"], testflight_crashes=[crash] * 7))
    assert sum(line.startswith("• Nov 20") for line in out) == 5
    assert out[-1] == "and 2 more in App Store Connect."
