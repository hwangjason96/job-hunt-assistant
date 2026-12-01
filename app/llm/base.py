from __future__ import annotations

import json
import re

import jsonschema


class LLMError(Exception):
    """A problem worth showing to the user in plain language."""


def extract_json(raw: str):
    """Pull the JSON value out of a model reply (drops reasoning blocks and code fences)."""
    s = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S).strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, flags=re.S)
    if m:
        s = m.group(1).strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    start = min((i for i in (s.find("{"), s.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("the reply contained no JSON")
    return json.JSONDecoder().raw_decode(s[start:])[0]


def complete_json(ask, system: str, prompt: str, schema: dict) -> dict:
    """ask(system, prompt) -> raw text. Validates against the schema and retries
    once, telling the model what was wrong. Raises LLMError after two failures."""
    sys2 = (system + "\n\nReply with a single JSON value and nothing else. "
            "It must match this JSON schema:\n" + json.dumps(schema))
    p, last = prompt, ""
    for _ in range(2):
        raw = ask(sys2, p)
        try:
            data = extract_json(raw)
            jsonschema.validate(data, schema)
            return data
        except (ValueError, jsonschema.ValidationError) as e:
            last = getattr(e, "message", None) or str(e)
            p = (prompt + "\n\nYour previous reply was rejected: " + last[:400] +
                 "\nReply again with only valid JSON matching the schema.")
    raise LLMError("The model's answer did not match the required format twice in a row "
                   f"({last[:200]}).")
