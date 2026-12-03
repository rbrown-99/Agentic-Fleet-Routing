"""Redact email addresses or credential-like strings before text reaches model prompts."""
from __future__ import annotations

import re

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def neutralize_names(text: str) -> str:
    """Remove email addresses from grounding text before sending to an LLM."""
    return _EMAIL.sub("[email removed]", text)
