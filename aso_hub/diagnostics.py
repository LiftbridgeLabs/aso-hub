"""Apple's build diagnostics and TestFlight crash reports, read with a second key.

This key is separate from the Sales key and meant for the Developer role. The
client built here can only ever ask for the few read-only paths listed in
ALLOWED, so a key with more power than that still can't change anything.

What Apple offers through its API is narrower than Xcode's Organizer: hang,
launch and disk-write signatures per build (from users who share analytics),
and crash reports TestFlight testers sent. Production crashes themselves stay
in Xcode (and in the App Crashes report the Sales key reads).
"""
import datetime as dt
from dataclasses import dataclass, field

import httpx

from . import asc

# The only paths this key is ever used for, all reads.
ALLOWED = (
    r"/v1/builds",
    r"/v1/builds/[A-Za-z0-9._-]+/diagnosticSignatures",
    r"/v1/apps/[0-9]+/betaFeedbackCrashSubmissions",
)
KINDS = {"HANGS": "Hang", "LAUNCHES": "Slow launch", "DISK_WRITES": "Heavy disk writes"}
BUILDS = 3  # the newest builds to look at
TOP = 3
CRASHES_SHOWN = 5
# Apple numbers each platform's builds separately, so a build is only clear with its platform.
PLATFORMS = {"IOS": "iOS", "TV_OS": "tvOS", "MAC_OS": "macOS", "VISION_OS": "visionOS"}
# Only these are asked for: a TestFlight report also holds the tester's email, which the hub has no use for.
CRASH_FIELDS = "createdDate,deviceModel,osVersion,build"


def client_for(issuer_id: str | None, key_id: str | None, key: str | None,
               transport: httpx.BaseTransport | None = None) -> asc.Client:
    if not (issuer_id and key_id and key):
        raise asc.AscError("The crash review key isn't set up (Settings → Connections).")
    return asc.Client(issuer_id, key_id, key, transport=transport, allow=ALLOWED)


@dataclass
class Signature:
    kind: str
    text: str
    # Percent, 0 to 100. Apple's documentation says 0 to 1, but its API really sends
    # percentages: two signatures of one build came back as 50.0 and 50.0 (Dec 2026).
    weight: float
    build: str


@dataclass
class Crash:
    day: dt.date
    device: str
    os: str
    build: str


@dataclass
class Review:
    builds: list[str] = field(default_factory=list)
    signatures: list[Signature] = field(default_factory=list)
    testflight_crashes: list[Crash] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _builds(client: asc.Client, params: dict) -> list[tuple[str, str]]:
    """(id, label) per build, the label like "iOS 1.3.1 (24)"."""
    page = client.get("/v1/builds", params | {"include": "preReleaseVersion",
                                               "fields[preReleaseVersions]": "version,platform"})
    included = {i["id"]: i["attributes"] for i in page.get("included", []) if i.get("type") == "preReleaseVersions"}
    out = []
    for b in page.get("data", []):
        rel = ((b.get("relationships") or {}).get("preReleaseVersion") or {}).get("data") or {}
        pre, number = included.get(rel.get("id", ""), {}), b["attributes"].get("version", "?")
        platform = PLATFORMS.get(pre.get("platform"), "")
        label = f"{pre['version']} ({number})" if pre.get("version") else f"build {number}"
        out.append((b["id"], f"{platform} {label}".strip()))
    return out


def latest_builds(client: asc.Client, app_id: str, count: int = BUILDS) -> list[tuple[str, str]]:
    return _builds(client, {"filter[app]": app_id, "sort": "-uploadedDate", "limit": count})


def review(client: asc.Client, app_id: str, week_start: dt.date, week_end: dt.date) -> Review:
    """Hang, launch and disk-write signatures for the newest builds, and the week's TestFlight crashes."""
    out = Review()
    builds = latest_builds(client, app_id)
    out.builds = [label for _, label in builds]
    for build_id, label in builds:
        for kind in KINDS:
            try:
                # Apple answers 404 for a build it has no diagnostics for; that isn't a failure.
                page = client.get(f"/v1/builds/{build_id}/diagnosticSignatures",
                                  {"filter[diagnosticType]": kind, "limit": 10}, allow_missing=True)
            except asc.AscError as e:
                out.notes.append(str(e))
                break
            for sig in page.get("data", []):
                a = sig["attributes"]
                out.signatures.append(Signature(kind, a.get("signature") or "unnamed", float(a.get("weight") or 0),
                                                label))
    out.testflight_crashes = _testflight_crashes(client, app_id, week_start, week_end, out)
    out.signatures.sort(key=lambda s: -s.weight)
    return out


def _testflight_crashes(client: asc.Client, app_id: str, start: dt.date, end: dt.date, out: Review) -> list[Crash]:
    found: list[tuple[Crash, str]] = []  # each with its build's id
    try:
        for item in client.paged(f"/v1/apps/{app_id}/betaFeedbackCrashSubmissions",
                                 {"limit": 200, "sort": "-createdDate", "include": "build",
                                  "fields[betaFeedbackCrashSubmissions]": CRASH_FIELDS}):
            a = item["attributes"]
            created = (a.get("createdDate") or "")[:10]
            if not created:
                continue
            day = dt.date.fromisoformat(created)
            if day < start:
                break
            if day < end:
                rel = ((item.get("relationships") or {}).get("build") or {}).get("data") or {}
                crash = Crash(day, a.get("deviceModel") or "unknown device", a.get("osVersion") or "", "unknown build")
                found.append((crash, rel.get("id", "")))
        ids = list(dict.fromkeys(i for _, i in found if i))[:200]
        if ids:
            labels = dict(_builds(client, {"filter[id]": ",".join(ids), "limit": 200}))
            for crash, build_id in found:
                crash.build = labels.get(build_id, crash.build)
    except asc.AscError as e:
        out.notes.append(str(e))
    return [crash for crash, _ in found]


def lines(r: Review, top: int = TOP) -> list[str]:
    """Discord lines for one app's review."""
    out = [f"Newest builds: {', '.join(r.builds)}." if r.builds else "No builds found for this app."]
    if r.signatures:
        out.append("Top diagnostics:")
        for s in r.signatures[:top]:
            name = s.text if len(s.text) <= 90 else s.text[:89].rstrip() + "…"
            out.append(f"• {KINDS[s.kind]}: {name} · {s.weight:.0f}% of reports, {s.build}")
    elif r.builds and not r.notes:
        out.append("Apple shows no hang, launch or disk diagnostics for these builds.")
    if r.testflight_crashes:
        n = len(r.testflight_crashes)
        out.append(f"TestFlight: {n} crash report{'' if n == 1 else 's'} from testers this week.")
        for c in r.testflight_crashes[:CRASHES_SHOWN]:
            on = f"{c.device}, OS {c.os}" if c.os else c.device
            out.append(f"• {c.day:%b} {c.day.day}: {c.build} on {on}")
        if n > CRASHES_SHOWN:
            out.append(f"and {n - CRASHES_SHOWN} more in App Store Connect.")
    out += [f"Couldn't read part of it: {note}" for note in dict.fromkeys(r.notes)]
    return out
