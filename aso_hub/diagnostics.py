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


def client_for(issuer_id: str | None, key_id: str | None, key: str | None,
               transport: httpx.BaseTransport | None = None) -> asc.Client:
    if not (issuer_id and key_id and key):
        raise asc.AscError("The crash review key isn't set up (Settings → Connections).")
    return asc.Client(issuer_id, key_id, key, transport=transport, allow=ALLOWED)


@dataclass
class Signature:
    kind: str
    text: str
    weight: float  # share of the build's reports, 0 to 1
    build: str


@dataclass
class Review:
    builds: list[str] = field(default_factory=list)
    signatures: list[Signature] = field(default_factory=list)
    testflight_crashes: int = 0
    notes: list[str] = field(default_factory=list)


def latest_builds(client: asc.Client, app_id: str, count: int = BUILDS) -> list[tuple[str, str]]:
    page = client.get("/v1/builds", {"filter[app]": app_id, "sort": "-uploadedDate", "limit": count,
                                      "include": "preReleaseVersion", "fields[preReleaseVersions]": "version"})
    included = {i["id"]: i["attributes"].get("version", "") for i in page.get("included", [])
                if i.get("type") == "preReleaseVersions"}
    out = []
    for b in page.get("data", []):
        rel = ((b.get("relationships") or {}).get("preReleaseVersion") or {}).get("data") or {}
        version, number = included.get(rel.get("id", ""), ""), b["attributes"].get("version", "?")
        out.append((b["id"], f"{version} ({number})" if version else str(number)))
    return out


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


def _testflight_crashes(client: asc.Client, app_id: str, start: dt.date, end: dt.date, out: Review) -> int:
    n = 0
    try:
        for item in client.paged(f"/v1/apps/{app_id}/betaFeedbackCrashSubmissions",
                                 {"limit": 200, "sort": "-createdDate"}):
            created = (item["attributes"].get("createdDate") or "")[:10]
            if not created:
                continue
            day = dt.date.fromisoformat(created)
            if day < start:
                break
            if day < end:
                n += 1
    except asc.AscError as e:
        out.notes.append(str(e))
    return n


def lines(r: Review, top: int = TOP) -> list[str]:
    """Discord lines for one app's review."""
    out = [f"Newest builds: {', '.join(r.builds)}." if r.builds else "No builds found for this app."]
    if r.signatures:
        out.append("Top diagnostics:")
        for s in r.signatures[:top]:
            name = s.text if len(s.text) <= 90 else s.text[:89].rstrip() + "…"
            out.append(f"• {KINDS[s.kind]}: {name} · {s.weight * 100:.0f}% of reports, {s.build}")
    elif r.builds and not r.notes:
        out.append("Apple shows no hang, launch or disk diagnostics for these builds.")
    if r.testflight_crashes:
        n = r.testflight_crashes
        out.append(f"TestFlight: {n} crash report{'' if n == 1 else 's'} from testers this week.")
    out += [f"Couldn't read part of it: {note}" for note in dict.fromkeys(r.notes)]
    return out
