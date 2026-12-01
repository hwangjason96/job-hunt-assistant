"""One adapter for everything that speaks the OpenAI chat-completions format:
Ollama, LM Studio, OpenAI, Gemini's compatible endpoint, Mistral, Groq,
OpenRouter, Together, and others."""
from __future__ import annotations

import httpx

from .base import LLMError, complete_json


class OpenAICompatLLM:
    def __init__(self, base_url: str, model: str, api_key: str | None = None,
                 timeout: float = 600):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self._formats = ["json_schema", "json_object", None]  # tried in order

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _post(self, body: dict) -> httpx.Response:
        try:
            return httpx.post(self.base_url + "/chat/completions", json=body,
                              headers=self._headers(), timeout=self.timeout)
        except httpx.ConnectError:
            raise LLMError(f"Could not connect to {self.base_url}. Is the service running?")
        except httpx.TimeoutException:
            raise LLMError("The model took too long to answer and the request timed out.")
        except httpx.HTTPError as e:
            raise LLMError(f"Network problem talking to the model: {e}")

    def _chat(self, system: str, prompt: str, schema: dict | None) -> str:
        body = {"model": self.model, "temperature": 0.2,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": prompt}]}
        formats = self._formats if schema else [None]
        r = None
        for fmt in list(formats):
            b = dict(body)
            if fmt == "json_schema":
                b["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": "answer", "schema": schema}}
            elif fmt == "json_object":
                b["response_format"] = {"type": "json_object"}
            r = self._post(b)
            if r.status_code in (400, 422) and fmt is not None:
                # This service does not accept that response_format; remember and move on.
                self._formats = [f for f in self._formats if f != fmt]
                continue
            break
        if r.status_code in (401, 403):
            raise LLMError("The API key was rejected by the provider.")
        if r.status_code == 404:
            raise LLMError(f"The model '{self.model}' was not found at {self.base_url}.")
        if r.status_code >= 400:
            raise LLMError(f"The provider returned an error ({r.status_code}): {r.text[:300]}")
        try:
            content = r.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise LLMError("The provider sent a reply this app could not read.")
        if content is None:
            return ""
        if not isinstance(content, str):
            raise LLMError("The provider sent a reply this app could not read.")
        return content

    def complete(self, system: str, prompt: str, json_schema: dict | None = None):
        if json_schema is None:
            return self._chat(system, prompt, None)
        return complete_json(lambda s, p: self._chat(s, p, json_schema),
                             system, prompt, json_schema)

    def list_models(self) -> list[str]:
        try:
            r = httpx.get(self.base_url + "/models", headers=self._headers(), timeout=10)
        except httpx.HTTPError:
            raise LLMError(f"Could not reach {self.base_url}. Check your connection.")
        if r.status_code in (401, 403):
            raise LLMError("The API key was rejected by the provider.")
        if r.status_code >= 400:
            raise LLMError(f"The provider would not list its models ({r.status_code}).")
        try:
            data = r.json()["data"]
            if not isinstance(data, list):
                raise TypeError("data is not a list")
            ids = [m["id"] for m in data if isinstance(m, dict) and isinstance(m.get("id"), str)]
        except (ValueError, AttributeError, TypeError, KeyError):
            raise LLMError("The provider sent a model list this app could not read.")
        # Gemini's compatible endpoint lists models as "models/<name>".
        return [i.removeprefix("models/") for i in ids if i]
