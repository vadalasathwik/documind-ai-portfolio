"""Reviewed, exact-match medical reference catalog boundary.

The shipped catalog is intentionally empty until source content is approved for a
specific market and license. Tests may inject fictional entries.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class ReferenceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reference_id: str = Field(min_length=1, max_length=120)
    kind: Literal["laboratory_explanation", "medicine"]
    exact_identity: str = Field(min_length=1, max_length=240)
    source_url: HttpUrl
    publisher: str = Field(min_length=1, max_length=160)
    source_version: str = Field(min_length=1, max_length=120)
    verified_on: date
    applicable_market: str = Field(min_length=1, max_length=120)
    licensing_status: Literal["approved", "pending", "restricted", "unknown"]
    review_status: Literal["approved", "pending", "withdrawn"]
    english_text: str = Field(min_length=1, max_length=4000)
    telugu_text: str | None = Field(default=None, max_length=4000)
    generic_name: str | None = Field(default=None, max_length=240)
    active_ingredients: tuple[str, ...] = ()
    strength: str | None = Field(default=None, max_length=240)
    formulation: str | None = Field(default=None, max_length=240)
    uses_text: str | None = Field(default=None, max_length=4000)
    precautions_text: str | None = Field(default=None, max_length=4000)
    uses_telugu_text: str | None = Field(default=None, max_length=4000)
    precautions_telugu_text: str | None = Field(default=None, max_length=4000)


class ReferenceCatalog:
    """Exact, reviewed lookups. Aliases and fuzzy matching are deliberately absent."""

    def __init__(self, entries: tuple[ReferenceEntry, ...] = ()) -> None:
        self._entries = tuple(entries)

    @staticmethod
    def _key(value: str) -> str:
        return " ".join(value.casefold().split())

    def lookup(self, kind: str, exact_identity: str) -> ReferenceEntry | None:
        key = self._key(exact_identity)
        if not key:
            return None
        return next((entry for entry in self._entries
                     if entry.kind == kind and self._key(entry.exact_identity) == key
                     and entry.licensing_status == "approved" and entry.review_status == "approved"), None)


# No third-party reference content is approved for the supported application market.
APPROVED_REFERENCE_CATALOG = ReferenceCatalog()
