"""Small generic string helpers reused across the GUI, export, and extraction layers.
Company-name/domain normalization specific to deduplication lives in ati.core.dedup instead,
since that logic is tightly coupled to how merging works.
"""

from __future__ import annotations

import re

_WHITESPACE_RE = re.compile(r"\s+")


def collapse_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def truncate(text: str, max_len: int, suffix: str = "...") -> str:
    if len(text) <= max_len:
        return text
    return text[: max(0, max_len - len(suffix))].rstrip() + suffix
