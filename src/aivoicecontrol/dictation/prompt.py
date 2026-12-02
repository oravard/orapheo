"""Whisper initial prompt: steers transcription style and vocabulary.

In "dictee" mode, a lowercase prompt with spelled-out punctuation makes Whisper
transcribe punctuation words literally ("virgule") instead of guessing symbols,
which the post-processing then converts reliably (see spikes/REPORT.md, 2.0.1).
"""

from __future__ import annotations

# Per-language style examples for spoken-punctuation dictation.
DICTEE_STYLE = {
    "fr": (
        "bonjour virgule je vous écris au sujet du projet point à la ligne "
        "pouvez-vous me répondre rapidement point d'interrogation merci point"
    ),
}


def build_prompt(language: str, punctuation: str, vocabulary: list[str]) -> str | None:
    """Prompt for the given punctuation mode, or None when no steering is needed."""
    terms = " ".join(t.strip() for t in vocabulary if t.strip())
    if punctuation == "dictee":
        style = DICTEE_STYLE.get(language)
        parts = [p for p in (style, terms) if p]
        return " ".join(parts) or None
    # "auto": keep Whisper's own punctuation; only bias the vocabulary.
    return f"{', '.join(t.strip() for t in vocabulary if t.strip())}." if terms else None
