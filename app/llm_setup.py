"""Everything behind the "Choose your LLM" screen (SPEC 4.3): what this machine
can run, Ollama status, downloads with progress, the JSON test, health check."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time

import httpx

from . import config, llm


def ollama_url() -> str:
    return config.models().get("ollama_url", "http://localhost:11434").rstrip("/")


def memory_gb() -> float:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except (ValueError, OSError, AttributeError):
        return 0.0


def ollama_installed() -> bool:
    return bool(shutil.which("ollama")) or os.path.exists("/Applications/Ollama.app")


def ollama_running() -> bool:
    try:
        return httpx.get(ollama_url() + "/api/version", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def installed_models() -> list[dict]:
    try:
        r = httpx.get(ollama_url() + "/api/tags", timeout=5)
        r.raise_for_status()
        return [{"tag": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1)}
                for m in r.json().get("models", [])]
    except (httpx.HTTPError, ValueError, KeyError):
        return []


def _has(tag: str, installed: list[dict]) -> bool:
    names = {m["tag"] for m in installed}
    return tag in names or (":" not in tag and f"{tag}:latest" in names)


def start_ollama() -> bool:
    if ollama_running():
        return True
    exe = shutil.which("ollama")
    try:
        if exe:
            subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        elif os.path.exists("/Applications/Ollama.app"):
            subprocess.Popen(["open", "-a", "Ollama"])
        else:
            return False
    except OSError:
        return False
    for _ in range(20):
        time.sleep(0.5)
        if ollama_running():
            return True
    return False


def options() -> dict:
    """The option list for the chooser, with availability and reasons."""
    mem = memory_gb()
    installed_flag, running = ollama_installed(), ollama_running()
    have = installed_models() if running else []
    blocked = None
    if not installed_flag:
        blocked = "Ollama is not installed. Run ./install.sh to add it, or choose a hosted option."
    elif not running:
        blocked = "Ollama is installed but not running."

    catalog = []
    for m in config.models().get("models", []):
        fits = mem >= m["min_memory_gb"]
        reason = blocked
        if not fits:
            reason = (f"Needs {m['min_memory_gb']} GB of memory; "
                      f"this machine has {mem:.0f} GB.")
        catalog.append({**m, "available": fits and not blocked, "reason": reason,
                        "downloaded": _has(m["tag"], have)})
    fitting = [m for m in catalog if mem >= m["min_memory_gb"]]
    local_base = {"adapter": "openai_compat", "base_url": ollama_url() + "/v1", "local": True,
                  "leaves_machine": False, "cost": "Free"}
    opts = []
    for key, title, m in (("recommended", "Local, recommended for this machine",
                           fitting[0] if fitting else None),
                          ("smaller", "Local, smaller and faster",
                           fitting[1] if len(fitting) > 1 else None)):
        if m:
            opts.append({**local_base, "key": key, "title": title, "model": m["tag"],
                         "model_name": m["name"], "quality": m["quality"],
                         "download_gb": m["download_gb"], "downloaded": m["downloaded"],
                         "available": m["available"], "reason": m["reason"]})
    opts.append({**local_base, "key": "installed", "title": "Local, already installed",
                 "models": have, "available": bool(have) and not blocked,
                 "reason": blocked or (None if have else "Ollama has no models downloaded yet."),
                 "quality": "Depends on the model", "download_gb": 0, "downloaded": True})
    hosted = [{"key": p["key"], "name": p["name"], "adapter": p["adapter"],
               "base_url": p["base_url"].rstrip("/"), "model": p.get("model") or "",
               "models": list(p.get("models") or []), "key_url": p.get("key_url"),
               "has_key": bool(llm.get_key(p["base_url"].rstrip("/")))}
              for p in config.models().get("hosted", [])]
    opts.append({"key": "preset", "title": "Hosted, preset (Claude, OpenAI, Gemini)",
                 "available": bool(hosted), "local": False, "leaves_machine": True,
                 "cost": "Billed by the provider to your own account", "quality": "Best",
                 "providers": hosted,
                 "reason": None if hosted else "No hosted services are listed in config/models.yaml."})
    opts.append({"key": "custom", "title": "Hosted, custom (any OpenAI-compatible service)",
                 "adapter": "openai_compat", "available": True, "local": False,
                 "leaves_machine": True, "cost": "Billed by the provider to your own account",
                 "quality": "Depends on the model", "reason": None})
    return {"memory_gb": round(mem, 1), "ollama_installed": installed_flag,
            "ollama_running": running, "options": opts, "catalog": catalog,
            "current": llm.current_choice()}


# ---- downloads ---------------------------------------------------------------

_pull: dict = {"tag": None, "running": False, "done": False, "error": None,
               "status": "", "total": 0, "completed": 0}
_pull_lock = threading.Lock()


def pull_status() -> dict:
    return dict(_pull)


def start_pull(tag: str) -> dict:
    with _pull_lock:
        if _pull["running"]:
            return pull_status()
        _pull.update(tag=tag, running=True, done=False, error=None, status="starting",
                     total=0, completed=0)
    threading.Thread(target=_do_pull, args=(tag,), daemon=True).start()
    return pull_status()


def _do_pull(tag: str) -> None:
    """Ollama resumes a cancelled pull from where it stopped, so calling this
    again after an interruption simply continues."""
    layers: dict[str, tuple[int, int]] = {}
    try:
        with httpx.stream("POST", ollama_url() + "/api/pull", json={"model": tag},
                          timeout=httpx.Timeout(None, connect=10)) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line.strip():
                    continue
                d = json.loads(line)
                if d.get("error"):
                    raise RuntimeError(d["error"])
                if d.get("digest"):
                    layers[d["digest"]] = (d.get("total", 0), d.get("completed", 0))
                _pull.update(status=d.get("status", ""),
                             total=sum(t for t, _ in layers.values()),
                             completed=sum(c for _, c in layers.values()))
        _pull.update(done=True, status="success")
    except Exception as e:  # noqa: BLE001 - reported to the user
        _pull.update(error=f"The download stopped: {e}. Press Continue to resume it.")
    finally:
        _pull["running"] = False


# ---- test and health ---------------------------------------------------------

TEST_SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "city": {"type": "string"},
                   "years_experience": {"type": "integer"},
                   "skills": {"type": "array", "items": {"type": "string"}}},
    "required": ["name", "city", "years_experience", "skills"],
}
TEST_PROMPT = ("Extract the facts from this sentence: "
               "\"Dana Reyes has 4 years of experience with Python and SQL and lives in Austin.\"")


def test_model(adapter: str, base_url: str, model: str, api_key: str | None) -> dict:
    """One short request that must come back as JSON matching a schema."""
    slow = config.models().get("test", {}).get("slow_seconds", 30)
    t0 = time.monotonic()
    try:
        client = llm.build(adapter, base_url, model, api_key)
        answer = client.complete("You extract structured data.", TEST_PROMPT, TEST_SCHEMA)
    except llm.LLMError as e:
        return {"ok": False, "error": str(e), "seconds": round(time.monotonic() - t0, 1)}
    secs = round(time.monotonic() - t0, 1)
    return {"ok": True, "answer": answer, "seconds": secs, "slow": secs > slow,
            "slow_limit": slow}


def health() -> dict:
    """Checked on every boot. fix is one of: start_ollama, settings, None."""
    c = llm.current_choice()
    if not c:
        return {"ok": False, "problem": "No LLM has been chosen yet.", "fix": "settings"}
    if c["local"]:
        if not ollama_running():
            if not ollama_installed():
                return {"ok": False, "fix": "settings",
                        "problem": "Ollama is not installed, so the local model cannot run."}
            return {"ok": False, "fix": "start_ollama", "problem": "Ollama is not running."}
        if not _has(c["model"], installed_models()):
            return {"ok": False, "fix": "settings",
                    "problem": f"The model {c['model']} is no longer on this machine."}
        return {"ok": True, "model": c["model"]}
    try:
        llm.build(c["adapter"], c["base_url"], c["model"], llm.get_key(c["base_url"])).list_models()
    except llm.LLMError as e:
        return {"ok": False, "fix": "settings", "problem": str(e)}
    return {"ok": True, "model": c["model"]}


def list_models(adapter: str, base_url: str, api_key: str | None) -> list[str]:
    """What the provider itself says it offers, for the hosted options."""
    return sorted(llm.build(adapter, base_url, "", api_key).list_models())
