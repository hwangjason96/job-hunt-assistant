"""Claude, through Anthropic's Messages API (its request format differs from
the OpenAI one, so it has its own adapter)."""
from __future__ import annotations

import httpx

from .base import LLMError, complete_json

API_VERSION = "2023-06-01"


class AnthropicLLM:
    def __init__(self, base_url: str, model: str, api_key: str | None = None,
                 timeout: float = 600, max_tokens: int = 8192):
        self.base_url = (base_url or "https://api.anthropic.com").rstrip("/")
        if self.base_url.endswith("/v1"):
            self.base_url = self.base_url[:-3]
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.max_tokens = max_tokens

    def _headers(self) -> dict:
        return {"x-api-key": self.api_key or "", "anthropic-version": API_VERSION}

    def _send(self, method: str, path: str, **kw) -> httpx.Response:
        if not self.api_key:
            raise LLMError("No API key is saved for Claude. Open Settings and paste one.")
        try:
            call = httpx.post if method == "POST" else httpx.get
            r = call(self.base_url + path, headers=self._headers(), **kw)
        except httpx.ConnectError:
            raise LLMError(f"Could not connect to {self.base_url}. Check your connection.")
        except httpx.TimeoutException:
            raise LLMError("The model took too long to answer and the request timed out.")
        except httpx.HTTPError as e:
            raise LLMError(f"Network problem talking to the model: {e}")
        if r.status_code in (401, 403):
            raise LLMError("The API key was rejected by the provider.")
        if r.status_code == 404:
            raise LLMError(f"The model '{self.model}' was not found at {self.base_url}.")
        if r.status_code == 429:
            raise LLMError("The provider says the account is over its rate or spending limit.")
        if r.status_code >= 400:
            raise LLMError(f"The provider returned an error ({r.status_code}): {r.text[:300]}")
        return r

    def _chat(self, system: str, prompt: str) -> str:
        r = self._send("POST", "/v1/messages", timeout=self.timeout, json={
            "model": self.model, "max_tokens": self.max_tokens, "system": system,
            "messages": [{"role": "user", "content": prompt}]})
        try:
            data = r.json()
            if data.get("stop_reason") == "refusal":
                raise LLMError("The model declined to answer this request.")
            return "".join(b["text"] for b in data["content"]
                           if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise LLMError("The provider sent a reply this app could not read.")

    def complete(self, system: str, prompt: str, json_schema: dict | None = None):
        if json_schema is None:
            return self._chat(system, prompt)
        return complete_json(self._chat, system, prompt, json_schema)

    def list_models(self) -> list[str]:
        r = self._send("GET", "/v1/models", timeout=10, params={"limit": 100})
        try:
            data = r.json()["data"]
            if not isinstance(data, list):
                raise TypeError("data is not a list")
            return [m["id"] for m in data if isinstance(m, dict) and isinstance(m.get("id"), str)]
        except (ValueError, TypeError, KeyError, AttributeError):
            raise LLMError("The provider sent a model list this app could not read.")
