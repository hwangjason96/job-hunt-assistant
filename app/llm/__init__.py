"""LLM providers behind one small interface (SPEC 4.1):

    complete(system, prompt, json_schema=None) -> str | dict

The chosen provider is stored in app_state (adapter, base URL, model name).
API keys live only in the operating system keychain."""
from __future__ import annotations

import keyring

from .. import db
from .anthropic import AnthropicLLM
from .base import LLMError
from .openai_compat import OpenAICompatLLM

KEYRING_SERVICE = "job-hunt-assistant"

__all__ = ["LLMError", "OpenAICompatLLM", "AnthropicLLM", "build", "current", "current_choice",
           "save_choice", "get_key", "set_key"]


def get_key(base_url: str) -> str | None:
    try:
        return keyring.get_password(KEYRING_SERVICE, f"llm:{base_url}")
    except Exception:
        return None


def set_key(base_url: str, key: str) -> None:
    keyring.set_password(KEYRING_SERVICE, f"llm:{base_url}", key)


def build(adapter: str, base_url: str, model: str, api_key: str | None = None):
    if adapter == "openai_compat":
        return OpenAICompatLLM(base_url, model, api_key)
    if adapter == "anthropic":
        return AnthropicLLM(base_url, model, api_key)
    raise LLMError(f"The '{adapter}' adapter is not built yet.")


def current_choice() -> dict | None:
    model = db.get_state("llm_model")
    if not model:
        return None
    return {"adapter": db.get_state("llm_adapter"), "base_url": db.get_state("llm_base_url"),
            "model": model, "option": db.get_state("llm_option"),
            "local": db.get_state("llm_local") == "1"}


def save_choice(adapter: str, base_url: str, model: str, option: str, local: bool) -> None:
    for k, v in (("llm_adapter", adapter), ("llm_base_url", base_url), ("llm_model", model),
                 ("llm_option", option), ("llm_local", "1" if local else "0")):
        db.set_state(k, v)


def current():
    c = current_choice()
    if not c:
        raise LLMError("No LLM has been chosen yet. Open Settings to pick one.")
    key = None if c["local"] else get_key(c["base_url"])
    return build(c["adapter"], c["base_url"], c["model"], key)
