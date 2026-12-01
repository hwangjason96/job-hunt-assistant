"""Placeholders with the same shape as BraveSearch, to be filled in later."""
from __future__ import annotations


class _Stub:
    built = False

    def __init__(self, api_key: str):
        self.api_key = api_key

    def search(self, query: str, n: int = 10) -> list[dict]:
        raise NotImplementedError(f"{type(self).__name__} is not built yet.")


class SerperSearch(_Stub):
    pass


class SerpApiSearch(_Stub):
    pass
