"""Paths, YAML config, and .env handling."""
from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
STATIC_DIR = Path(__file__).resolve().parent / "static"
ENV_PATH = ROOT / ".env"

USER_AGENT = "JobHuntAssistant/0.1 (personal desktop tool)"

# Keys the first-run screen asks for. label, sign-up link, what it turns on.
API_KEYS = {
    "BRAVE_API_KEY": ("Brave Search API key", "https://brave.com/search/api/",
                      "Finds company careers pages and people"),
    "ADZUNA_APP_ID": ("Adzuna app id", "https://developer.adzuna.com/",
                      "Broad job discovery"),
    "ADZUNA_APP_KEY": ("Adzuna app key", "https://developer.adzuna.com/",
                       "Broad job discovery"),
}
# Shown on the same screen under "Optional". Everything works without them.
OPTIONAL_KEYS = {
    "SERPAPI_KEY": ("SerpAPI key (optional)", "https://serpapi.com/",
                    "Adds openings from Google's jobs panel"),
    "GITHUB_TOKEN": ("GitHub token (optional)", "https://github.com/settings/tokens",
                     "Lets the people search read more GitHub profiles per hour; "
                     "a token with no permissions ticked is enough"),
    "BLS_API_KEY": ("Bureau of Labor Statistics key (optional)",
                    "https://data.bls.gov/registrationEngine/",
                    "More labor statistics requests per day; not needed for normal use"),
}


def data_dir() -> Path:
    d = Path(os.environ.get("JHA_DATA_DIR", ROOT / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path() -> Path:
    return data_dir() / "app.db"


def resumes_dir() -> Path:
    d = data_dir() / "resumes"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load(name: str) -> dict:
    with open(CONFIG_DIR / name, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def scoring() -> dict:
    return _load("scoring.yaml")


def models() -> dict:
    return _load("models.yaml")


def sources() -> dict:
    return _load("sources.yaml")


def tailoring() -> dict:
    return _load("tailoring.yaml")


def qualifications() -> dict:
    return _load("qualifications.yaml")


def labor() -> dict:
    return _load("labor.yaml")


def people() -> dict:
    return _load("people.yaml")


def aliases_for(company: str) -> list[str]:
    """Other names this target company posts under (config/aliases.yaml)."""
    try:
        table = _load("aliases.yaml").get("aliases") or {}
    except OSError:
        return []
    want = " ".join(company.lower().split())
    for name, others in table.items():
        if " ".join(str(name).lower().split()) == want:
            return [str(x) for x in (others or [])]
    return []


def env(key: str) -> str | None:
    """Read a secret: real environment first, then the .env file."""
    v = os.environ.get(key)
    if v:
        return v
    if ENV_PATH.exists():
        return dotenv_values(ENV_PATH).get(key) or None
    return None


def set_env_value(key: str, value: str) -> None:
    """Set KEY=value in .env, keeping every other line as it is."""
    # Keys are letters, digits and a few symbols. Anything else (a space, a quote,
    # a $) would be read back from the file as something different, or not at all.
    if not value or len(value) > 500 or any(
            not (c.isascii() and (c.isalnum() or c in "._~+/=:@-")) for c in value):
        raise ValueError("value is not in the shape of a key")
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    out, done = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == key:
            out.append(f"{key}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        ENV_PATH.chmod(0o600)
    except OSError:
        pass
