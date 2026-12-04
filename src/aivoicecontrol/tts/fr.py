"""French text made speakable: what a speech synthesizer reads badly, written as it is said.

The model's answers hold numbers (« 52 Go », « 18 h 30 », « 12,4 »), dates, paths, file
names and acronyms; small synthesizers read digits and abbreviations poorly (Pocket TTS
says « APSF » for « 18 h 30 »). Spelling numbers out by hand is enough for them to be
understood. Written here rather than taken from num2words (LGPL).
"""

from __future__ import annotations

import re
import unicodedata

from aivoicecontrol.userdirs import PLAIN_CHARS

UNITS = [
    "zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix",
    "onze", "douze", "treize", "quatorze", "quinze", "seize", "dix-sept", "dix-huit", "dix-neuf",
]  # fmt: skip
TENS = {2: "vingt", 3: "trente", 4: "quarante", 5: "cinquante", 6: "soixante"}
MONTHS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]  # fmt: skip
LETTERS = {
    "a": "a", "b": "bé", "c": "cé", "d": "dé", "e": "e", "f": "èf", "g": "gé", "h": "ache",
    "i": "i", "j": "ji", "k": "ka", "l": "èl", "m": "èm", "n": "èn", "o": "o", "p": "pé",
    "q": "ku", "r": "èr", "s": "èss", "t": "té", "u": "u", "v": "vé", "w": "double vé",
    "x": "ixe", "y": "i grec", "z": "zède",
}  # fmt: skip

# After a number: (singular, plural, feminine)
NUMBER_UNITS = {
    "%": ("pour cent", "pour cent", False),
    "°C": ("degré", "degrés", False),
    "°": ("degré", "degrés", False),
    "To": ("téraoctet", "téraoctets", False),
    "Go": ("gigaoctet", "gigaoctets", False),
    "Mo": ("mégaoctet", "mégaoctets", False),
    "Ko": ("kilooctet", "kilooctets", False),
    "ko": ("kilooctet", "kilooctets", False),
    "TB": ("téraoctet", "téraoctets", False),
    "GB": ("gigaoctet", "gigaoctets", False),
    "MB": ("mégaoctet", "mégaoctets", False),
    "KB": ("kilooctet", "kilooctets", False),
    "GHz": ("gigahertz", "gigahertz", False),
    "MHz": ("mégahertz", "mégahertz", False),
    "Hz": ("hertz", "hertz", False),
    "km/h": ("kilomètre heure", "kilomètres heure", False),
    "km": ("kilomètre", "kilomètres", False),
    "kg": ("kilogramme", "kilogrammes", False),
    "kW": ("kilowatt", "kilowatts", False),
    "W": ("watt", "watts", False),
    "ms": ("milliseconde", "millisecondes", True),
    "min": ("minute", "minutes", True),
    "s": ("seconde", "secondes", True),
    "j": ("jour", "jours", False),
    "€": ("euro", "euros", False),
    "$": ("dollar", "dollars", False),
    "o": ("octet", "octets", False),
}
# File extensions read as words; the others are spelled when they hold no vowel (pdf, txt…)
SPELLED_EXTENSIONS = {
    "odt",
    "ods",
    "odp",
    "xls",
    "py",
    "mp3",
    "mp4",
    "iso",
    "deb",
    "rpm",
    "exe",
    "svg",
    "avi",
}
VOWELS = set("aeiouyàâäéèêëîïôöùûüœæ")

SPACES = "[   ]"
MONTH_ABBREVIATIONS = {
    "janv": "janvier", "févr": "février", "avr": "avril", "juil": "juillet",
    "sept": "septembre", "oct": "octobre", "nov": "novembre", "déc": "décembre",
}  # fmt: skip


# --- numbers ---------------------------------------------------------------------------------


def _below_100(n: int) -> str:
    if n < 20:
        return UNITS[n]
    tens, unit = divmod(n, 10)
    if tens in (7, 9):  # soixante-dix, quatre-vingt-dix…
        base = "soixante" if tens == 7 else "quatre-vingt"
        if n == 71:
            return "soixante et onze"
        return f"{base}-{UNITS[10 + unit]}"
    if tens == 8:
        return "quatre-vingts" if unit == 0 else f"quatre-vingt-{UNITS[unit]}"
    if unit == 0:
        return TENS[tens]
    if unit == 1:
        return f"{TENS[tens]} et un"
    return f"{TENS[tens]}-{UNITS[unit]}"


def _below_1000(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    if not hundreds:
        return _below_100(rest)
    head = "cent" if hundreds == 1 else f"{UNITS[hundreds]} cent{'s' if rest == 0 else ''}"
    return head if rest == 0 else f"{head} {_below_100(rest)}"


def number_words(n: int, *, feminine: bool = False) -> str:
    """« quatre-vingt-dix-sept », « deux mille vingt-six », « vingt et une » (feminine)."""
    if n < 0:
        return "moins " + number_words(-n, feminine=feminine)
    if n >= 10**12:  # too long to be a quantity: read digit by digit
        return " ".join(UNITS[int(d)] for d in str(n))
    words = []
    for value, name in ((10**9, "milliard"), (10**6, "million")):
        count, n = divmod(n, value)
        if count:
            words.append(f"{_below_1000(count)} {name}{'s' if count > 1 else ''}")
    thousands, n = divmod(n, 1000)
    if thousands:
        # « deux cent mille », « quatre-vingt mille »: no plural s before mille
        words.append("mille" if thousands == 1 else f"{_below_1000(thousands).removesuffix('s')} mille")
    if n or not words:
        words.append(_below_1000(n))
    text = " ".join(words)
    if feminine and (text == "un" or text.endswith((" un", "-un"))):
        text += "e"
    return text


def ordinal_words(n: int, *, feminine: bool = False) -> str:
    """« premier », « deuxième », « vingt et unième »."""
    if n == 1:
        return "première" if feminine else "premier"
    words = number_words(n)
    if words.endswith("cinq"):
        return words + "uième"
    if words.endswith("neuf"):
        return words[:-1] + "vième"
    words = words.removesuffix("s")  # quatre-vingts, deux cents
    if words.endswith("e"):
        words = words[:-1]
    return words + "ième"


def decimal_words(integer: str, decimals: str, separator: str = "virgule") -> str:
    """« 12,4 » → « douze virgule quatre » ; « 0,05 » → « zéro virgule zéro cinq »."""
    zeros = len(decimals) - len(decimals.lstrip("0"))
    rest = decimals[zeros:]
    if len(rest) > 3:  # read digit by digit
        rest = " ".join(UNITS[int(d)] for d in rest)
    elif rest:
        rest = number_words(int(rest))
    tail = rest
    after = " ".join(["zéro"] * zeros + ([tail] if tail else []))
    return f"{number_words(int(integer))} {separator} {after}"


def _number_value(text: str) -> tuple[str, float]:
    """Words and value of « 1 250 », « 12,4 » or « 3.5 » (a dot is read « point »)."""
    text = re.sub(SPACES, "", text)
    for separator, word in ((",", "virgule"), (".", "point")):
        if separator in text:
            integer, decimals = text.split(separator, 1)
            return decimal_words(integer, decimals, word), float(f"{integer}.{decimals}")
    return number_words(int(text)), float(text)


# --- the different forms ------------------------------------------------------------------------

NUMBER = rf"\d{{1,3}}(?:{SPACES}\d{{3}})+(?![\d,.]\d)|\d+(?:[,.]\d+)?"


def _units_pattern() -> str:
    names = sorted(NUMBER_UNITS, key=len, reverse=True)
    return "|".join(re.escape(n) for n in names)


UNIT_RE = re.compile(
    rf"(?<![\w.,])(-?)({NUMBER}){SPACES}?({_units_pattern()})(?![\w/])",
)


def _with_unit(match: re.Match[str]) -> str:
    sign, number, unit = match.groups()
    singular, plural, feminine = NUMBER_UNITS[unit]
    words, value = _number_value(number)
    if feminine and "," not in number and "." not in number:
        words = number_words(int(re.sub(SPACES, "", number)), feminine=True)
    return f"{'moins ' if sign else ''}{words} {plural if abs(value) >= 2 else singular}"


def _time(match: re.Match[str]) -> str:
    """« 18 h 30 », « 18h », « 18:30 » → « dix-huit heures trente »."""
    minutes = match["m"] if match["m"] is not None else match["m2"]
    if match["m2"] is None and "h" not in match[0].lower():
        return match[0]
    hours = int(match["h"])
    if hours > 23 or (minutes is not None and int(minutes) > 59):
        return match[0]
    text = f"{number_words(hours, feminine=True)} heure{'s' if hours >= 2 else ''}"
    if minutes and int(minutes):
        text += f" {number_words(int(minutes), feminine=True)}"
    return text


def _date(match: re.Match[str]) -> str:
    year, month, day = int(match[1]), int(match[2]), int(match[3])
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return match[0]
    day_words = "premier" if day == 1 else number_words(day)
    return f"{day_words} {MONTHS[month - 1]} {number_words(year)}"


def _ordinal(match: re.Match[str]) -> str:
    n, suffix = int(match[1]), match[2].lower()
    return ordinal_words(n, feminine=suffix in ("re", "ère"))


def _dotted_numbers(match: re.Match[str]) -> str:  # 192.168.1.20, version 3.5.1
    return " point ".join(number_words(int(part)) for part in match[0].split("."))


def _plain_number(match: re.Match[str]) -> str:
    sign, number = match.groups()
    return ("moins " if sign else "") + _number_value(number)[0]


# --- names ----------------------------------------------------------------------------------------


def spell(word: str) -> str:
    """« ssh » → « èss èss ache » ; digits are read as numbers."""
    return " ".join(LETTERS.get(c, c) if not c.isdigit() else UNITS[int(c)] for c in word.lower())


def _has_vowel(word: str) -> bool:
    return any(c in VOWELS for c in word.lower())


def _path(match: re.Match[str]) -> str:
    """« ~/Documents/rapport.pdf » → « rapport.pdf, dans Documents »: the name and its folder."""
    parts = [p for p in match[0].split("/") if p not in ("", "~", ".", "..")]
    if not parts:
        return " ton dossier personnel " if match[0].startswith("~") else match[0]
    if len(parts) == 1:
        return parts[0]
    return f"{parts[-1]}, dans {parts[-2]}"


def _spoken_extension(ext: str) -> str:
    return spell(ext) if ext.lower() in SPELLED_EXTENSIONS or not _has_vowel(ext) else ext


def _extension(match: re.Match[str]) -> str:
    stem, ext = match[1], match[2]
    if ext.isdigit():
        return match[0]
    return f"{stem} point {_spoken_extension(ext)}"


def _acronym(match: re.Match[str]) -> str:
    word = match[0]
    if word.isupper() and len(word) <= 5 and word not in ("OK",):
        return spell(word)
    if word.isalpha() and len(word) >= 2 and not _has_vowel(word):
        return spell(word)
    return word


URL_RE = re.compile(r"\bhttps?://(?:www\.)?([^\s/]+)\S*")
PATH_RE = re.compile(
    r"(?<![\w/])(?:~(?=/|\b)|\.{1,2}(?=/))?(?:/[\w\-.]+)+/?|(?<![\w/])[\w\-.]+(?:/[\w\-.]+){2,}/?"
)
TIME_RE = re.compile(
    rf"(?<![\d:,.])(?P<h>\d{{1,2}})(?:{SPACES}?[hH]{SPACES}?(?P<m>\d{{2}})?|:(?P<m2>\d{{2}}))(?![\d\w])"
)
ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
ORDINAL_RE = re.compile(r"\b(\d+)(er|re|ère|e|ème)\b")
DOTTED_RE = re.compile(r"(?<![\w.,])\d+(?:\.\d+){2,}(?!\.?\d)")
NUMBER_RE = re.compile(rf"(?<![\w.,])(-?)({NUMBER})(?![\w])")
RANGE_RE = re.compile(r"(?<=\d)-(?=\d)")
BETWEEN_RE = re.compile(r"\b(entre\s+\d+)-(?=\d)", re.IGNORECASE)
FILE_RE = re.compile(r"\b([\w\-]+)\.([A-Za-z0-9]{1,12})\b(?!\.?\w)")  # also sshd.service, meteo.fr
LONE_EXTENSION_RE = re.compile(r"(?<![\w.])\.([A-Za-z0-9]{1,5})\b(?!\.?\w)")  # « un fichier .doc »
ROOT_RE = re.compile(r"(?<!\S)/(?=[\s,.;:)]|$)")  # « sur / » : the root of the disk
MONTH_ABBREVIATION_RE = re.compile(rf"\b({'|'.join(MONTH_ABBREVIATIONS)})\.", re.IGNORECASE)
NUMBER_LETTERS_RE = re.compile(r"\b(\d+)([A-Z]{1,2})\b")  # 5G, 4K
WORD_RE = re.compile(r"\b[A-Za-z]{2,}\b")
SYMBOLS = {
    "&": " et ", "+": " plus ", "=": " égale ", "@": " arobase ", "~": " ", "*": "", "#": "",
    "_": " ", "|": ", ", "→": ", ", "->": ", ", "«": "", "»": "", "“": "", "”": "", "(": ", ", ")": ", ",
    "[": ", ", "]": ", ", "\\": " ",
}  # fmt: skip


def speakable(text: str) -> str:
    """The text as it should be said: numbers, dates, units, paths and acronyms in words."""
    text = unicodedata.normalize("NFC", text).translate(PLAIN_CHARS)  # lettre‑mairie (U+2011)
    text = "".join(c for c in text if c == "°" or unicodedata.category(c) not in ("So", "Cs", "Co"))  # emoji
    text = URL_RE.sub(lambda m: m[1], text)
    text = PATH_RE.sub(_path, text)
    text = ROOT_RE.sub("la racine", text)
    text = MONTH_ABBREVIATION_RE.sub(lambda m: MONTH_ABBREVIATIONS[m[1].lower()], text)
    text = ISO_DATE_RE.sub(_date, text)
    text = TIME_RE.sub(_time, text)
    text = BETWEEN_RE.sub(r"\1 et ", text)  # entre 10-12 → entre 10 et 12
    text = RANGE_RE.sub(" à ", text)
    text = UNIT_RE.sub(_with_unit, text)
    text = ORDINAL_RE.sub(_ordinal, text)
    text = DOTTED_RE.sub(_dotted_numbers, text)
    text = FILE_RE.sub(_extension, text)
    text = LONE_EXTENSION_RE.sub(lambda m: f"point {_spoken_extension(m[1])}", text)
    text = NUMBER_LETTERS_RE.sub(lambda m: f"{number_words(int(m[1]))} {spell(m[2])}", text)
    text = NUMBER_RE.sub(_plain_number, text)
    text = WORD_RE.sub(_acronym, text)
    for symbol, words in SYMBOLS.items():
        text = text.replace(symbol, words)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", text)  # « (95 %) ; » → « 95 %, »
    return re.sub(r"\s+", " ", text).strip(" ,")
