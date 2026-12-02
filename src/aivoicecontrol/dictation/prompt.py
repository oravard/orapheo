"""Whisper initial prompt: steers transcription style and vocabulary.

In "dictee" mode, a lowercase prompt with spelled-out punctuation makes Whisper
transcribe punctuation words literally ("virgule") instead of guessing symbols,
which the post-processing then converts reliably (see spikes/REPORT.md, 2.0.1).
"""

from __future__ import annotations

from aivoicecontrol.i18n import get_rules


def build_prompt(language: str, punctuation: str, vocabulary: list[str]) -> str | None:
    """Prompt for the given punctuation mode, or None when no steering is needed."""
    terms = " ".join(t.strip() for t in vocabulary if t.strip())
    if punctuation == "dictee":
        parts = [p for p in (get_rules(language).dictee_style, terms) if p]
        return " ".join(parts) or None
    # "auto": keep Whisper's own punctuation; only bias the vocabulary.
    return f"{', '.join(t.strip() for t in vocabulary if t.strip())}." if terms else None
