"""Where the hub finds its config, data and secrets.

Secrets are files outside the repo, named by environment variables, so a value
never sits in the environment or in a log. config.toml (in the repo) holds the
apps and rule thresholds.
"""
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Stands in for a folder: a secret "file" here is one saved in the app (see overlay.py).
STORED = Path("/saved-in-the-hub")


@dataclass(frozen=True)
class App:
    slug: str
    name: str
    store: str  # "app_store", "google_play" or "amazon"
    markets: list[str] = field(default_factory=lambda: ["us"])
    apple_id: str | None = None
    google_package: str | None = None
    amazon_asin: str | None = None
    auto: bool = False  # picked up from AsoBeast, not listed in config.toml
    saved: bool = False  # listed in the app's Settings

    @property
    def store_id(self) -> str | None:
        return getattr(self, ID_FIELDS.get(self.store, "google_package"))

    @property
    def label(self) -> str:
        return f"{self.name} ({self.platform})"

    @property
    def platform(self) -> str:
        """How Discord posts and pages name the store: Apple covers iPhone, iPad and Apple TV."""
        return {"google_play": "Android", "amazon": "Amazon"}.get(self.store, "Apple")


# Each store's id field: the App Store number, the Google Play package, the Amazon ASIN.
ID_FIELDS = {"app_store": "apple_id", "google_play": "google_package", "amazon": "amazon_asin"}


@dataclass(frozen=True)
class Settings:
    apps: list[App]
    rules: dict
    keywords: dict
    database_path: Path
    crash_digest: dict = field(default_factory=dict)
    asc_issuer_id: str | None = None
    asc_key_id: str | None = None
    asc_key_path: Path | None = None
    asc_vendor_number: str | None = None
    # A second key (Developer role) for build diagnostics; the issuer id is the same team's.
    asc_crash_key_id: str | None = None
    asc_crash_key_path: Path | None = None
    asobeast_url: str = "http://asobeast-api:4000"
    asobeast_token_file: Path | None = None
    discord_webhook_file: Path | None = None
    google_key_path: Path | None = None
    play_bucket: str | None = None
    # The folder holding the #alerts webhooks: alerts-<app> per app (alerts-lumen)
    # and alerts-admin, the channel where failures go.
    alerts_webhook_dir: Path | None = None
    # Whether apps tracked in AsoBeast join the list by themselves, and store ids to leave out.
    add_apps: bool = True
    ignore_apps: frozenset[str] = frozenset()
    asobeast_web_url: str = "https://asobeast.example"  # for links to AsoBeast
    hub_url: str = "http://localhost:8690"  # for links to the hub
    # Secrets saved in the app, and ones saved with a key the hub no longer has.
    stored_secrets: dict = field(default_factory=dict, repr=False)
    broken_secrets: frozenset[str] = frozenset()

    def app(self, slug: str) -> App | None:
        return next((a for a in self.apps if a.slug == slug), None)

    @staticmethod
    def webhook_slug(name: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")

    def alerts_webhook_file(self, name: str) -> Path | None:
        """The webhook file for an app's #alerts ("Lumen" -> alerts-lumen), or "admin"."""
        slug = self.webhook_slug(name)
        if f"alerts-{slug}" in self.stored_secrets:
            return STORED / f"alerts-{slug}"
        return self.alerts_webhook_dir / f"alerts-{slug}" if self.alerts_webhook_dir else None

    def read_secret(self, path: Path | None) -> str | None:
        if path is None:
            return None
        if path.parent == STORED:
            return self.stored_secrets.get(path.name)
        if not path.exists():
            return None
        return path.read_text().strip() or None


def _path(name: str) -> Path | None:
    value = os.environ.get(name)
    return Path(value).expanduser() if value else None


def load(config_path: Path | None = None) -> Settings:
    config_path = config_path or _path("HUB_CONFIG") or ROOT / "config.toml"
    with open(config_path, "rb") as f:
        config = tomllib.load(f)
    apps = [App(**a) for a in config.get("apps", [])]
    beast = config.get("asobeast", {})
    return Settings(
        apps=apps,
        rules=config.get("rules", {}),
        keywords=config.get("keywords", {}),
        crash_digest=config.get("crash_digest", {}),
        add_apps=beast.get("add_apps", True),
        ignore_apps=frozenset(str(i) for i in beast.get("ignore", [])),
        database_path=_path("DATABASE_PATH") or ROOT / "data" / "aso-hub.db",
        asc_issuer_id=os.environ.get("ASC_ISSUER_ID"),
        asc_key_id=os.environ.get("ASC_KEY_ID"),
        asc_key_path=_path("ASC_KEY_PATH"),
        asc_vendor_number=os.environ.get("ASC_VENDOR_NUMBER"),
        asc_crash_key_id=os.environ.get("ASC_CRASH_KEY_ID"),
        asc_crash_key_path=_path("ASC_CRASH_KEY_PATH"),
        asobeast_url=(os.environ.get("ASOBEAST_URL") or "http://asobeast-api:4000").rstrip("/"),
        asobeast_token_file=_path("ASOBEAST_TOKEN_FILE"),
        discord_webhook_file=_path("DISCORD_WEBHOOK_FILE"),
        google_key_path=_path("GOOGLE_KEY_PATH"),
        play_bucket=os.environ.get("PLAY_BUCKET"),
        alerts_webhook_dir=_path("ALERTS_WEBHOOK_DIR"),
        asobeast_web_url=os.environ.get("ASOBEAST_WEB_URL") or "https://asobeast.example",
        hub_url=(os.environ.get("ASO_HUB_URL") or "http://localhost:8690").rstrip("/"),
    )
