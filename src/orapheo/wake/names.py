"""The assistant's name in a transcription: found at the start, removed from the request.

Whisper writes a name in several ways (« Jason », « jazon », « Poseidon » without its accent):
the comparison ignores case and accents, and tolerates one close spelling. Spike 4.1
(spikes/REPORT.md) showed that a Whisper prompt holding the name *inside a command*
(« Jason, ouvre le dossier… ») makes it recognized every time, while the name alone as a
prompt (« Jason. ») sometimes makes Whisper drop it from the start of the request.
"""

from __future__ import annotations

import difflib
import re
import unicodedata

FUZZY = 0.8  # similarity for a close spelling (« jazon » for « Jason »)
_SEPARATORS = re.compile(r"[\s'’\-]+")
_LEADING_PUNCTUATION = re.compile(r"^[\s,.;:!?…»«\"]+")


def fold(text: str) -> str:
    """Lowercase letters and digits only, without accents."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if c.isalnum())


def tokens(text: str) -> list[str]:
    return [t for t in (fold(w) for w in _SEPARATORS.split(text)) if t]


def _same_word(word: str, target: str) -> bool:
    return word == target or difflib.SequenceMatcher(None, word, target).ratio() >= FUZZY


def starts_with_name(text: str, name: str) -> bool:
    """True when ``text`` begins with ``name`` (several words allowed: « Jean Michel »)."""
    wanted = tokens(name)
    found = tokens(text)[: len(wanted)]
    return bool(wanted) and len(found) == len(wanted) and all(map(_same_word, found, wanted))


def has_name(text: str, name: str) -> bool:
    """True when ``name`` is anywhere in ``text``, a close spelling included."""
    wanted, words = tokens(name), tokens(text)
    n = len(wanted)
    return bool(n) and any(all(map(_same_word, words[i:], wanted)) for i in range(len(words) - n + 1))


def strip_name(text: str, name: str) -> str:
    """``text`` without the name at its start and the punctuation after it; unchanged if the
    name is not there. The rest starts with a capital: « Jason, ouvre… » -> « Ouvre… »."""
    if not starts_with_name(text, name):
        return text
    words = text.split()
    rest, needed = words, len(tokens(name))
    while needed > 0 and rest:  # whitespace-separated words holding the name's tokens
        needed -= len(tokens(rest[0])) or 0
        rest = rest[1:]
    remainder = _LEADING_PUNCTUATION.sub("", " ".join(rest))
    return remainder[:1].upper() + remainder[1:]


def name_prompt(name: str, base: str | None) -> str:
    """Whisper prompt for a request starting with the name: the name followed by an example
    command (``base``, the language's command style, possibly with vocabulary)."""
    if not base:
        return f"{name}."
    return f"{name}, {base[:1].lower()}{base[1:]}"


def is_phrase(text: str, phrases: tuple[str, ...], politeness: tuple[str, ...] = ()) -> bool:
    """True when ``text`` is one of ``phrases`` (case, accents, punctuation and courtesy words
    such as « s'il te plaît » ignored): « Arrête d'écouter, s'il te plaît. »."""
    words = tokens(text)
    courtesy = sorted((tokens(p) for p in politeness), key=len, reverse=True)
    changed = True
    while changed and words:
        changed = False
        for c in courtesy:
            if c and words[-len(c) :] == c:
                words, changed = words[: -len(c)], True
            elif c and words[: len(c)] == c:
                words, changed = words[len(c) :], True
    return bool(words) and any(words == tokens(p) for p in phrases)


_SEGMENTS = re.compile(r"[.,;:!?…]+")


def is_cancel(text: str, rules) -> bool:
    """« Laisse tomber », « annule »… as the whole request, or ending it after a comma or a
    sentence end (« Ouvre le navigateur, non, laisse tomber. »), words such as « non »,
    « en fait » before it ignored. Not inside a sentence: « vérifie si le vol est annulé »."""
    segments = [s for s in _SEGMENTS.split(text) if tokens(s)]
    courtesy = [tokens(p) for p in rules.politeness]
    while len(segments) > 1 and tokens(segments[-1]) in courtesy:  # « …laisse tomber, merci »
        segments.pop()
    if not segments or not rules.cancel_phrases:
        return False
    words = tokens(segments[-1])
    lead_ins = sorted((tokens(w) for w in rules.cancel_lead_ins), key=len, reverse=True)
    changed = True
    while changed and words:
        changed = False
        for lead in lead_ins:
            if lead and words[: len(lead)] == lead and len(words) > len(lead):
                words, changed = words[len(lead) :], True
    return is_phrase(" ".join(words), rules.cancel_phrases, rules.politeness)


def _contains(words: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return bool(n) and any(words[i : i + n] == phrase for i in range(len(words) - n + 1))


def answer_kind(text: str, rules, name: str = "") -> str | None:
    """A spoken answer to a confirmation: "yes", "no", or None (not understood). A no anywhere
    refuses, even mixed with a yes; a yes is only made of yes words (with « merci », « euh »,
    the assistant's name): « oui, mais pas celui-là » is a no, « oui, le premier » not
    understood. Never a yes by default."""
    if name and starts_with_name(text, name):
        text = strip_name(text, name)
    words = tokens(text)
    if any(_contains(words, tokens(p)) for p in rules.no_answers):
        return "no"
    yes = sorted((tokens(p) for p in rules.yes_answers), key=len, reverse=True)
    other = sorted((tokens(p) for p in (*rules.politeness, *rules.fillers)), key=len, reverse=True)
    found = False
    while words:
        for phrase in yes:
            if phrase and words[: len(phrase)] == phrase:
                words, found = words[len(phrase) :], True
                break
        else:
            for phrase in other:
                if phrase and words[: len(phrase)] == phrase:
                    words = words[len(phrase) :]
                    break
            else:
                return None
    return "yes" if found else None


_SENTENCE_END = (".", "!", "?", "…")


def name_index(words: list[tuple[str, float, float]], name: str, at: float) -> int | None:
    """The index, in Whisper's words (text, start, end), of the name ending nearest ``at``
    seconds (within 1.5 s before, 1 s after), wherever it is in the sentence; None if absent."""
    wanted = tokens(name)
    if len(wanted) != 1:
        return None
    found = [
        i for i, (w, _, end) in enumerate(words)
        if (t := tokens(w)) and len(t) == 1 and _same_word(t[0], wanted[0]) and at - 1.5 <= end <= at + 1.0
    ]  # fmt: skip
    return min(found, key=lambda k: abs(words[k][2] - at)) if found else None


def name_starts_sentence(words: list[tuple[str, float, float]], name: str, at: float) -> str | None:
    """Whisper's words (text, start, end) around an alert for the name ending near ``at``
    seconds: the text after the name if it starts a sentence (first word, or after « . ! ? … »),
    else None. Rules out a real person's name inside a sentence (« Tu as vu Jason ce matin ? »)
    while accepting « …c'est bon pour moi. Jason, ferme la fenêtre. » (spike 4.4). One-word
    names only (the alert is on a single word)."""
    i = name_index(words, name, at)
    if i is None:
        return None
    before = [w for w, _, _ in words[:i] if tokens(w)]
    if before and not words[i - 1][0].strip().endswith(_SENTENCE_END):
        return None
    rest = " ".join(w.strip() for w, _, _ in words[i + 1 :])
    return _LEADING_PUNCTUATION.sub("", rest).strip()


def echoes_prompt(rest: str, prompt: str, name: str) -> bool:
    """True when ``rest`` (what Whisper wrote after the name) begins like the example command
    of its ``prompt`` (« …{name}, ouvre le dossier Documents. »), at least two words of it: on
    noise, Whisper copies the end of its prompt. The test day of 20 December 2026 on a laptop's
    microphone: 50 false wakes out of 51 were « jason, ouvre le dossier. ». Whatever follows
    the copied words does not matter (measurement day of 21 December: « ouvre le dossier.
    jason, ouvre le dossier. », « ouvre le dossier, c'est parti. »): three words of the
    command are enough, or all the words heard when there are fewer (at least two). Only a
    trigger: the text is then transcribed again with other prompts, which keeps real speech."""
    if name.lower() not in prompt.lower():
        return False
    command = tokens(strip_name(prompt[prompt.lower().index(name.lower()) :], name))
    heard = tokens(rest)
    same = 0
    while same < min(len(heard), len(command)) and heard[same] == command[same]:
        same += 1
    return same >= 2 and (same == len(heard) or same >= min(3, len(command)))


def from_name(text: str, name: str, *, within: int = 3) -> str:
    """``text`` from the name on, when a few words ending a sentence come before it (the end
    of the previous sentence caught with the name: « moi. Jason, ferme la fenêtre. »);
    unchanged otherwise (« dis à Jason bonjour »)."""
    if starts_with_name(text, name):
        return text
    words = text.split()
    for k in range(1, min(within, len(words) - 1) + 1):
        rest = " ".join(words[k:])
        if words[k - 1].endswith(_SENTENCE_END) and starts_with_name(rest, name):
            return rest
    return text
