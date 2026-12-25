"""Post-processing of transcriptions into the text to type.

- known hallucinations removed, hesitations dropped;
- the user's replacements (« gite hub = GitHub »);
- "dictee" mode: Whisper's punctuation is discarded and spoken punctuation ("virgule",
  "point à la ligne"…) is converted, unless the context shows an ordinary word ("sur ce point");
- "auto" mode: Whisper's punctuation is kept;
- typography of the language (French no-break spaces, « », apostrophe), elisions, vocabulary
  casing, sentence capitalization ("dictee" mode);
- editing commands ("efface le dernier mot") and whole-dictation voice commands ("annule",
  "ponctuation automatique");
- translated dictation (dictation/translate.py): the formatted text translated before it is
  typed; what is remembered is what was typed, so editing commands act on the translation.

:class:`DictationFormatter` remembers what it typed during the session, so a dictation continues
the previous one (spacing, capitalization) and commands can act on it. That memory assumes the
cursor has not moved; it is dropped after a pause (:data:`CONTEXT_TIMEOUT_S`).
"""

from __future__ import annotations

import copy
import logging
import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal, Protocol

from orapheo.dictation.prompt import build_prompt
from orapheo.i18n import NBSP, NNBSP, LanguageRules, Spacing, SpokenSymbol, get_rules
from orapheo.translations import tr

log = logging.getLogger(__name__)

CONTEXT_TIMEOUT_S = 300.0  # after this pause, the text before the cursor is considered unknown
MAX_CONTEXT_CHARS = 5000
MAX_UNDO = 50

Punctuation = Literal["dictee", "auto"]

_SPACES = " \u00a0\u202f"
_LEADING = '«(“"'
_TRAILING = ',.;:!?…)»”"'
_QUOTE_MAP = {"“": "«", "”": "»"}
_WORD_SPACING = Spacing(None, " ")


@dataclass
class Edit:
    """What to do in the focused window: delete characters before the cursor, then type text."""

    backspaces: int = 0
    text: str = ""
    message: str = ""  # voice command applied, for the user

    @property
    def empty(self) -> bool:
        return not self.backspaces and not self.text


class Formatter(Protocol):
    @property
    def prompt(self) -> str | None: ...

    def format(self, raw: str) -> Edit: ...

    def leading_mode_switch(self, raw: str) -> bool:
        """Apply a mode command starting ``raw``; True if the audio must be transcribed again."""
        ...

    def reset(self) -> None: ...

    def moved(self) -> None:
        """The cursor may have moved (the user typed a key, another window is in front): the
        text before it is forgotten at the next dictation. Called from any thread."""

    @property
    def command_prompt(self) -> str | None:
        """Prompt for voice commands: vocabulary only, Whisper's own punctuation."""
        ...

    def clean_request(self, raw: str) -> str:
        """A voice command's transcription without hallucinations; empty if nothing was said."""
        ...


class PlainFormatter:
    """No post-processing: the transcription followed by a space."""

    def __init__(self, prompt: str | None = None) -> None:
        self.prompt = prompt
        self.command_prompt = prompt

    def clean_request(self, raw: str) -> str:
        return raw.strip()

    def format(self, raw: str) -> Edit:
        text = raw.strip()
        return Edit(text=text + " ") if text else Edit()

    def leading_mode_switch(self, raw: str) -> bool:
        return False

    def reset(self) -> None:
        pass

    def moved(self) -> None:
        pass


@dataclass
class _Item:
    text: str
    symbol: bool = False
    keep_case: bool = False  # vocabulary term: casing is never changed
    fixed: bool = False  # written by a replacement: never a command nor a spoken symbol

    @property
    def low(self) -> str:
        return self.text.lower()


class DictationFormatter:
    def __init__(
        self,
        language: str = "fr",
        punctuation: Punctuation = "dictee",
        vocabulary: Iterable[str] = (),
        *,
        replacements: Iterable[str] = (),
        nonbreaking_spaces: bool = True,
        typographic_apostrophe: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.language = language
        self.rules: LanguageRules = get_rules(language)
        self.punctuation: Punctuation = punctuation
        self.vocabulary = [t.strip() for t in vocabulary if t.strip()]
        self.nonbreaking_spaces = nonbreaking_spaces
        self.typographic_apostrophe = typographic_apostrophe
        self._clock = clock
        self._symbols = sorted(self.rules.symbols, key=lambda s: -len(s.phrase))
        self._edits = sorted(self.rules.edit_commands.items(), key=lambda kv: -len(kv[0]))
        self._vocab = sorted(
            (([w.lower() for w in t.split()], t.split()) for t in self.vocabulary), key=lambda v: -len(v[0])
        )
        self._replacements = sorted(parse_replacements(replacements).items(), key=lambda r: -len(r[0]))
        self._hallucinations = {_normalize(h) for h in self.rules.hallucinations}
        # Vocabulary terms as normalized words, longest first: a request made of them alone
        # is Whisper copying the end of its prompt on a noise (« Orapheo, DeepSeek. »).
        self._vocab_words = sorted(
            {tuple(w) for t in self.vocabulary if (w := _normalize(t).split())}, key=len, reverse=True
        )
        self._voice_commands = {_normalize(k): v for k, v in self.rules.voice_commands.items()}
        self._mode_phrases = sorted(
            ((tuple(k.split()), v) for k, v in self._voice_commands.items() if v.startswith("punctuation_")),
            key=lambda kv: -len(kv[0]),
        )
        self._context = ""  # text typed before the cursor during this session
        self._history: list[tuple[str, str]] = []  # (deleted, typed) for each edit, for "annule"
        self._last_use = float("-inf")
        self._moved = False  # set from another thread: applied at the next dictation
        # Translated dictation: (text, text typed before) -> translation; None: typed as said
        self.translate: Callable[[str, str], str] | None = None
        self.translate_to = ""  # its target language (its typography)

    @property
    def prompt(self) -> str | None:
        return build_prompt(self.language, self.punctuation, self.vocabulary)

    @property
    def command_prompt(self) -> str | None:
        parts = [self.rules.command_style, build_prompt(self.language, "auto", self.vocabulary)]
        return " ".join(p for p in parts if p) or None

    def copy(self) -> DictationFormatter:
        """A copy to try a text on: formatting with it leaves this one untouched (streaming
        dictation: where would a sentence end?)."""
        probe = copy.copy(self)
        probe._history = list(self._history)
        probe.translate = None  # a try: nothing sent to the model
        return probe

    def moved(self) -> None:
        self._moved = True

    def reset(self) -> None:
        """Forget the text before the cursor (it moved, or typing failed)."""
        self._context = ""
        self._history.clear()

    def clean_request(self, raw: str) -> str:
        """Voice commands are not post-processed: only known hallucinations are removed
        (a model once cleaned the disk in answer to a hallucinated « Merci. »)."""
        text = raw
        for pattern in self.rules.hallucination_patterns:
            text = pattern.sub(" ", text)
        key = _normalize(text)
        if not key or key in self._hallucinations or self._vocabulary_only(key.split()):
            return ""
        text = " ".join(text.split())
        if self.rules.path_separators:  # « Documents slash Factures » -> « Documents/Factures »
            words = "|".join(re.escape(w) for w in self.rules.path_separators)
            text = re.sub(rf"\s*\b(?:{words})\b\s*", "/", text, flags=re.IGNORECASE)
        return text

    def _vocabulary_only(self, words: list[str]) -> bool:
        """True when ``words`` are nothing but vocabulary terms: the vocabulary ends the
        command prompt, and Whisper hearing no speech in a noise (a session opening, a sound
        in the room) writes it back. Nobody asks for « Orapheo. » alone."""
        i = 0
        while i < len(words):
            term = next((t for t in self._vocab_words if tuple(words[i : i + len(t)]) == t), None)
            if term is None:
                return False
            i += len(term)
        return bool(words)

    # --- entry point ------------------------------------------------------------------

    def format(self, raw: str) -> Edit:
        now = self._clock()
        if self._moved or now - self._last_use > CONTEXT_TIMEOUT_S:
            self._moved = False
            self.reset()
        self._last_use = now

        text = raw
        for pattern in self.rules.hallucination_patterns:
            text = pattern.sub(" ", text)
        key = _normalize(text)
        if not key or key in self._hallucinations:
            return Edit()
        if action := self._voice_commands.get(key):
            return self._voice_command(action)

        tokens = _tokenize(text, keep_punctuation=self.punctuation == "auto")
        message = ""
        if found := self._mode_command_at_start(tokens):  # already applied by leading_mode_switch
            action, tokens = found
            message = self._voice_command(action).message
        pending = None
        if found := self._mode_command_at_end(tokens):  # applies from the next dictation
            pending, tokens = found

        tokens = self._replaced(tokens)

        view = _ContextView(self._context)
        items = self._convert(tokens, view)
        items = self._apply_vocabulary(self._apply_elisions(_dedupe(items)))
        typed = self._render(items, view)
        if typed and self.translate is not None:
            typed, problem = self._translated(typed, view.text)
            message = ", ".join(m for m in (message, problem) if m)
        if pending:
            message = self._voice_command(pending).message
        if not typed and not view.backspaces:
            return Edit(message=message)
        self._commit(view, typed)
        return Edit(view.backspaces, typed, message)

    def _translated(self, typed: str, before: str) -> tuple[str, str]:
        """``typed`` translated, its spacing with the text before kept; on failure, as said and
        a message saying it."""
        from orapheo.dictation.translate import TranslationError

        match = re.fullmatch(r"([\s\u00a0\u202f]*)(.*?)([\s\u00a0\u202f]*)", typed, re.DOTALL)
        lead, core, trail = match.groups() if match else ("", typed, "")
        if not any(c.isalpha() for c in core):  # punctuation, numbers: nothing to translate
            translated = core
        else:
            try:
                translated = self.translate(core, before)
            except TranslationError as exc:
                log.warning("Dictation not translated: %s", exc)
                return typed, tr("non traduit : le modèle n'a pas répondu")
        if self.translate_to != "fr":  # French spacing (no-break space before « ? »…) left out
            if lead and translated[:1] in ";:!?»":
                lead = ""
            lead = lead.replace(NBSP, " ").replace(NNBSP, " ")
            trail = trail.replace(NBSP, " ").replace(NNBSP, " ")
        return lead + translated + trail, ""

    def leading_mode_switch(self, raw: str) -> bool:
        """Switch mode if the dictation starts with a mode command.

        Returns True when the mode changed: the transcription was made with the other mode's
        prompt, so the audio must be transcribed again (the command is then removed by
        :meth:`format`).
        """
        found = self._mode_command_at_start(_tokenize(raw, keep_punctuation=False))
        if not found:
            return False
        before = self.punctuation
        self._voice_command(found[0])
        return self.punctuation != before

    # --- voice commands ---------------------------------------------------------------

    def _voice_command(self, action: str) -> Edit:
        if action == "undo":
            if not self._history:
                return Edit(message=tr("rien à annuler"))
            deleted, typed = self._history.pop()
            self._context = self._context[: len(self._context) - len(typed)] + deleted
            return Edit(len(typed), deleted, tr("dernière dictée annulée"))
        if action == "punctuation_auto":
            self.punctuation = "auto"
            return Edit(message=tr("ponctuation automatique"))
        if action == "punctuation_dictee":
            self.punctuation = "dictee"
            return Edit(message=tr("ponctuation dictée"))
        raise ValueError(f"unknown voice command: {action}")

    def _mode_command_at_start(self, tokens: list[_Item]) -> tuple[str, list[_Item]] | None:
        i = 0
        while i < len(tokens) and tokens[i].symbol:
            i += 1
        for phrase, action in self._mode_phrases:
            if _phrase_at(tokens, i, phrase):
                j = i + len(phrase)
                while j < len(tokens) and tokens[j].symbol and tokens[j].text in (",", ".", ":", "!"):
                    j += 1  # Whisper's punctuation after the command
                return action, tokens[j:]
        return None

    def _mode_command_at_end(self, tokens: list[_Item]) -> tuple[str, list[_Item]] | None:
        end = len(tokens)
        while end > 0 and tokens[end - 1].symbol:
            end -= 1
        for phrase, action in self._mode_phrases:
            start = end - len(phrase)
            if start > 0 and _phrase_at(tokens, start, phrase):
                while start > 0 and tokens[start - 1].symbol and tokens[start - 1].text == ",":
                    start -= 1  # a comma left dangling before the command
                return action, tokens[:start]
        return None

    def _commit(self, view: _ContextView, typed: str) -> None:
        deleted = self._context[len(view.text) :]
        self._context = (view.text + typed)[-MAX_CONTEXT_CHARS:]
        self._history = [*self._history, (deleted, typed)][-MAX_UNDO:]

    def _replaced(self, tokens: list[_Item]) -> list[_Item]:
        """The user's replacements, the longest first."""
        if not self._replacements:
            return tokens
        out: list[_Item] = []
        i = 0
        while i < len(tokens):
            found = next(((h, w) for h, w in self._replacements if _phrase_at(tokens, i, h)), None)
            if found is None:
                out.append(tokens[i])
                i += 1
                continue
            heard, written = found
            if written:  # ordinary words take the capital of a sentence, a name or an address does not
                plain = all(c.isalpha() or c in " '-" for c in written) and written == written.lower()
                out.append(_Item(written, keep_case=not plain, fixed=True))
            i += len(heard)
        return out

    # --- tokens -> items --------------------------------------------------------------

    def _convert(self, tokens: list[_Item], view: _ContextView) -> list[_Item]:
        tokens = [t for t in tokens if t.symbol or t.low not in self.rules.fillers]
        dictee = self.punctuation == "dictee"
        items: list[_Item] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok.symbol:
                items.append(tok)
                i += 1
                continue
            if edit := self._match_edit(tokens, i):
                action, n = edit
                self._edit(action, items, view)
                i += n
                if i < len(tokens) and tokens[i].symbol and tokens[i].text in (",", "."):
                    i += 1  # Whisper's punctuation around the command
                continue
            if dictee and (match := self._match_symbol(tokens, i, items, view)):
                symbol, n = match
                nxt = tokens[i + n] if i + n < len(tokens) else None
                prev = items[-1] if items else None
                if (
                    symbol.symbol in (",", ".")
                    and prev is not None
                    and nxt is not None
                    and _is_number(prev)
                    and _is_number(nxt)
                ):  # "3 virgule 5" -> "3,5"
                    prev.text += symbol.symbol + nxt.text
                    i += n + 1
                    continue
                items.append(_Item(symbol.symbol, symbol=True))
                i += n
                continue
            items.append(tok)
            i += 1
        return items

    def _match_edit(self, tokens: list[_Item], i: int) -> tuple[str, int] | None:
        for phrase, action in self._edits:
            if _phrase_at(tokens, i, phrase):
                return action, len(phrase)
        return None

    def _match_symbol(
        self, tokens: list[_Item], i: int, items: list[_Item], view: _ContextView
    ) -> tuple[SpokenSymbol, int] | None:
        prev = items[-1].low if items and not items[-1].symbol else None
        line_start = items[-1].text.endswith("\n") if items else view.text.endswith("\n")
        if prev in self.rules.noun_adjectives and len(items) > 1 and not items[-2].symbol:
            prev = items[-2].low  # « le dernier point »: the determiner decides
        for sym in self._symbols:
            if not _phrase_at(tokens, i, sym.phrase):
                continue
            if prev in sym.word_if_before or (sym.line_start_only and not line_start):
                continue
            after = i + len(sym.phrase)
            if any(_context_at(tokens, after, pattern) for pattern in sym.word_if_after):
                continue
            return sym, len(sym.phrase)
        return None

    def _edit(self, action: str, items: list[_Item], view: _ContextView) -> None:
        had_words = any(not it.symbol for it in items)
        while items and items[-1].symbol:
            items.pop()
        if action == "delete_word":
            if had_words:
                items.pop()
            else:
                view.delete_word()
        elif action == "delete_sentence":
            if not had_words:
                view.delete_sentence(strip_end=True)
                return
            while items and not self._ends_sentence(items[-1]):
                items.pop()
            if not items:  # the sentence started in a previous dictation
                view.delete_sentence(strip_end=False)
        else:
            raise ValueError(f"unknown edit command: {action}")

    def _ends_sentence(self, item: _Item) -> bool:
        return item.symbol and (item.text.endswith("\n") or item.text[-1] in self.rules.sentence_end)

    # --- word-level rules -------------------------------------------------------------

    def _apply_elisions(self, items: list[_Item]) -> list[_Item]:
        out: list[_Item] = []
        for item in items:
            prev = out[-1] if out else None
            if prev is not None and not prev.symbol and not item.symbol:
                elision = self.rules.elisions.get(prev.low)
                if elision and item.low in elision[1]:
                    form = elision[0]
                    if prev.text[0].isupper():
                        form = form[0].upper() + form[1:]
                    prev.text = form + item.text
                    continue
            out.append(item)
        return out

    def _apply_vocabulary(self, items: list[_Item]) -> list[_Item]:
        for low_words, words in self._vocab:
            n = len(low_words)
            for i in range(len(items) - n + 1):
                window = items[i : i + n]
                if all(not it.symbol and it.low == w for it, w in zip(window, low_words, strict=True)):
                    for it, w in zip(window, words, strict=True):
                        it.text, it.keep_case = w, True
        return items

    # --- rendering --------------------------------------------------------------------

    def _spacing(self, item: _Item) -> Spacing:
        if not item.symbol:
            return _WORD_SPACING
        return self.rules.spacing.get(item.text, _WORD_SPACING)

    def _render(self, items: list[_Item], view: _ContextView) -> str:
        if not items:
            return ""
        before = view.text.rstrip(_SPACES)
        capitalize = self.punctuation == "dictee"
        cap_next = not before or before.endswith("\n") or before[-1] in self.rules.sentence_end
        after_colon = before.endswith(":")

        parts: list[str] = []
        prev_after: str | None = None
        for item in items:
            spacing = self._spacing(item)
            if prev_after is None:  # first item: the context already ends with a space, or not
                if item.symbol and item.text in _SENTENCE_STOPS and before.endswith(_PAUSES):
                    view.delete(len(view.text) - len(before) + 1)  # « virgule » then « point »
                    before = view.text
                if spacing.before is not None and view.text and view.text[-1] in _SPACES:
                    view.delete(1)
                gap = spacing.before if spacing.before is not None and view.text else ""
            else:
                gap = spacing.before if spacing.before is not None else prev_after
            text = spacing.text or item.text
            if not item.symbol:
                if capitalize and cap_next and not item.keep_case:
                    text = _capitalize(text)
                if self.typographic_apostrophe:
                    text = text.replace("'", "’")
                cap_next = after_colon = False
            elif self._ends_sentence(item):
                cap_next, after_colon = True, False
            elif item.text == ":":
                after_colon = True
            elif item.text == "«":
                cap_next = cap_next or (after_colon and self.rules.capitalize_quote_after_colon)
            elif item.text != "(":
                cap_next = after_colon = False
            parts.append(gap + text)
            prev_after = spacing.after
        typed = "".join(parts) + (prev_after or "")

        if self.rules.space_before_percent:
            typed = re.sub(r"(\d)[ \u00a0\u202f]?%", "\\1\u00a0%", typed)
        if not self.nonbreaking_spaces:
            typed = typed.replace(NBSP, " ").replace(NNBSP, " ")
        return typed


class _ContextView:
    """The text before the cursor, with deletions applied (counted as backspaces)."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.backspaces = 0

    def delete(self, count: int) -> None:
        count = min(count, len(self.text))
        self.text = self.text[: len(self.text) - count]
        self.backspaces += count

    def _cut(self, start: int) -> None:
        self.delete(len(self.text) - start)

    def delete_word(self) -> None:
        text = self.text
        j = len(text.rstrip(_SPACES + "\n"))
        while j > 0 and _is_punctuation(text[j - 1]):
            j -= 1
        j = len(text[:j].rstrip(_SPACES))
        while j > 0 and not text[j - 1].isspace() and text[j - 1] not in _SPACES:
            j -= 1
        self._cut(j)

    def delete_sentence(self, *, strip_end: bool) -> None:
        text = self.text
        j = len(text.rstrip(_SPACES + "\n"))
        if strip_end:
            while j > 0 and (_is_punctuation(text[j - 1]) or text[j - 1] in _SPACES):
                j -= 1
        while j > 0 and text[j - 1] not in ".!?…\n":
            j -= 1
        while j < len(text) and text[j] in _SPACES:
            j += 1
        self._cut(j)


# --- helpers ---------------------------------------------------------------------------


def _normalize(text: str) -> str:
    """Lowercase text without punctuation, for matching whole-dictation phrases."""
    text = text.replace("’", "'").lower()
    text = "".join(" " if unicodedata.category(c).startswith("P") and c not in "'-" else c for c in text)
    return " ".join(text.split())


def parse_replacements(lines: Iterable[str]) -> dict[tuple[str, ...], str]:
    """« heard = written » lines: the words heard (lowercase, no punctuation) -> what is typed,
    nothing when the right side is empty. A line without « = » or without words is left out."""
    found = {}
    for line in lines:
        heard, equals, written = line.partition("=")
        words = tuple(_normalize(heard).split())
        if equals and words:
            found[words] = written.strip()
    return found


def _tokenize(text: str, *, keep_punctuation: bool) -> list[_Item]:
    """Words, plus Whisper's punctuation as symbols when kept."""
    text = text.replace("’", "'").replace("...", "…")
    items: list[_Item] = []
    after_dropped_end = False
    for chunk in text.split():
        lead: list[str] = []
        trail: list[str] = []
        while chunk and chunk[0] in _LEADING:
            lead.append("«" if chunk[0] == '"' else _QUOTE_MAP.get(chunk[0], chunk[0]))
            chunk = chunk[1:]
        while chunk and chunk[-1] in _TRAILING:
            trail.insert(0, "»" if chunk[-1] == '"' else _QUOTE_MAP.get(chunk[-1], chunk[-1]))
            chunk = chunk[:-1]
        if keep_punctuation:
            items.extend(_Item(s, symbol=True) for s in lead)
        if chunk:
            if after_dropped_end and chunk[0].isupper() and chunk[1:].islower():
                chunk = chunk[0].lower() + chunk[1:]  # capital only due to a sentence end Whisper guessed
            items.append(_Item(chunk))
            after_dropped_end = False
        if keep_punctuation:
            items.extend(_Item(s, symbol=True) for s in trail)
        elif any(c in ".!?…" for c in trail):
            after_dropped_end = True
    return items


def _phrase_at(tokens: list[_Item], i: int, phrase: tuple[str, ...]) -> bool:
    if i + len(phrase) > len(tokens):
        return False
    window = tokens[i : i + len(phrase)]
    return all(not (t.symbol or t.fixed) and t.low == w for t, w in zip(window, phrase, strict=True))


def _context_at(tokens: list[_Item], i: int, pattern: tuple[str, ...]) -> bool:
    if i + len(pattern) > len(tokens):
        return False
    for tok, pat in zip(tokens[i : i + len(pattern)], pattern, strict=True):
        if tok.symbol:
            return False
        if pat == "#":
            if not tok.text[0].isdigit():
                return False
        elif pat.endswith("*"):
            if not tok.low.startswith(pat[:-1]):
                return False
        elif tok.low != pat:
            return False
    return True


_SENTENCE_STOPS = (".", "?", "!", "…")
_PAUSES = (",", ";")


def _dedupe(items: list[_Item]) -> list[_Item]:
    """Drop a repeated , . ; : (spoken and also guessed by Whisper, said twice…). A sentence
    end right after a comma replaces it: the user changed their mind (« d'accord virgule
    point »)."""
    out: list[_Item] = []
    for item in items:
        if (
            item.symbol
            and out
            and out[-1].symbol
            and out[-1].text == item.text
            and item.text in (",", ".", ";", ":")
        ):
            continue
        if (
            item.symbol
            and item.text in _SENTENCE_STOPS
            and out
            and out[-1].symbol
            and out[-1].text in _PAUSES
        ):
            out.pop()
        out.append(item)
    return out


def _is_number(item: _Item) -> bool:
    return not item.symbol and item.text.isdigit()


def _is_punctuation(char: str) -> bool:
    return unicodedata.category(char).startswith("P")


def _capitalize(word: str) -> str:
    return word[:1].upper() + word[1:]
