"""Conditions in a macro (« si la page affiche un nouveau bug, envoie un mail ; sinon… »).

Written as lines of their own among the steps, so that the file stays easy to edit by hand::

    ouvrir la page des bugs
    SI la page affiche un nouveau bug
        envoyer un mail à Paul
    SINON
        me dire qu'il n'y a rien
    FIN SI
    fermer l'onglet

The lines between them are exactly the steps under the condition. The model only answers the
question; which steps are then left out is decided here (agent/plan.py), not by the model.
« SI » is in capitals: « si je ne suis pas connecté, cliquer… » is an ordinary step, whose
condition the model judges alone, as before. The English words (IF, ELSE, END IF) are the same.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from orapheo.translations import N_, tr

STEP, IF, ELSE, END = "step", "if", "else", "end"
_IF = re.compile(r"^(?:SI|IF)(?:\s+(?P<what>.*?))?[\s:,]*$")
_ELSE = re.compile(r"^(?:sinon|else)[\s:,]*$", re.IGNORECASE)
_END = re.compile(r"^(?:fin[ -]?(?:du )?si|end[ -]?if)[\s:,.]*$", re.IGNORECASE)
WORDS = {IF: N_("SI"), ELSE: N_("SINON"), END: N_("FIN SI")}  # as written for the user
INDENT = "    "


def kind(line: str) -> tuple[str, str]:
    """What a line is, and its text (the question of an « SI », the step)."""
    line = " ".join(line.split())
    if m := _IF.match(line):
        return IF, m.group("what") or ""
    if _ELSE.match(line):
        return ELSE, ""
    if _END.match(line):
        return END, ""
    return STEP, line


def written(lines: Iterable[str]) -> list[str]:
    """The lines with the words of the user's language (the model may write the other ones)."""
    done = []
    for line in lines:
        what, text = kind(line)
        done.append(text if what == STEP else f"{tr(WORDS[what])} {text}".strip())
    return done


def depths(lines: Iterable[str]) -> list[int]:
    """How far each line is indented."""
    found, depth = [], 0
    for line in lines:
        what, _ = kind(line)
        if what in (ELSE, END):
            found.append(max(depth - 1, 0))
        else:
            found.append(depth)
        depth = max(depth + {IF: 1, END: -1}.get(what, 0), 0)
    return found


def indented(lines: list[str]) -> list[str]:
    return [INDENT * depth + line for depth, line in zip(depths(lines), lines, strict=True)]


@dataclass
class Step:
    text: str
    # The conditions it is under: (their number among the steps, from 1; True under « SI », False
    # under « SINON »), the outermost first
    under: tuple[tuple[int, bool], ...] = ()
    condition: bool = False


def parse(lines: Iterable[str]) -> list[Step]:
    """The steps, a condition being one (the model answers it); a marker out of place is ignored."""
    steps: list[Step] = []
    under: list[tuple[int, bool]] = []
    for line in lines:
        what, text = kind(line)
        if what == ELSE:
            if under:
                under[-1] = (under[-1][0], False)
        elif what == END:
            if under:
                under.pop()
        elif text:
            steps.append(Step(text, tuple(under), what == IF))
            if what == IF:
                under.append((len(steps), True))
    return steps


def problem(lines: Iterable[str]) -> str:
    """Why these lines cannot be followed ("" when they can)."""
    opened: list[dict] = []
    for line in lines:
        what, text = kind(line)
        if what == IF:
            if not text:
                return "« SI » sans condition : écrire par exemple « SI la page affiche un nouveau message »."
            opened.append({"what": text, "steps": 0, "else": False})
        elif what == ELSE:
            if not opened:
                return "« SINON » sans « SI » avant."
            if opened[-1]["else"]:
                return f"Deux « SINON » pour « SI {opened[-1]['what']} »."
            opened[-1]["else"] = True
        elif what == END:
            if not opened:
                return "« FIN SI » sans « SI » avant."
            block = opened.pop()
            if not block["steps"]:
                return f"Aucune étape sous « SI {block['what']} »."
            if opened:
                opened[-1]["steps"] += 1
        elif text and opened:
            opened[-1]["steps"] += 1
    if opened:
        return f"« SI {opened[-1]['what']} » sans « FIN SI » après ses étapes."
    return ""


# --- said ------------------------------------------------------------------------------------


@dataclass
class _Block:
    what: str
    yes: list = field(default_factory=list)
    no: list = field(default_factory=list)


def _tree(lines: Iterable[str]) -> list:
    root: list = []
    into, stack = root, []
    for line in lines:
        what, text = kind(line)
        if what == IF:
            block = _Block(text)
            into.append(block)
            stack.append((block, into))
            into = block.yes
        elif what == ELSE and stack:
            into = stack[-1][0].no
        elif what == END and stack:
            into = stack.pop()[1]
        elif what == STEP and text:
            into.append(text.rstrip(" ."))
    return root


def _said(nodes: list) -> str:
    said, run = "", []

    def close() -> None:
        nonlocal said, run
        if run:
            steps = run[0] if len(run) == 1 else ", ".join(run[:-1]) + tr(", puis ") + run[-1]
            said += (tr(" ; ensuite, dans tous les cas : ") if said else "") + steps
        run = []

    for node in nodes:
        if isinstance(node, str):
            run.append(node)
            continue
        close()
        said += (" ; " if said else "") + tr("si {condition} : {steps}").format(
            condition=node.what, steps=_said(node.yes) or tr("rien")
        )
        if node.no:
            said += tr(" ; sinon : {steps}").format(steps=_said(node.no))
    close()
    return said


def has_conditions(lines: Iterable[str]) -> bool:
    return any(kind(line)[0] == IF for line in lines)


def spoken(lines: Iterable[str]) -> str:
    """« ouvrir la page ; si elle affiche un bug : envoyer un mail ; sinon : … ; ensuite, dans
    tous les cas : fermer l'onglet »."""
    return _said(_tree(lines))


def listed(lines: list[str]) -> str:
    """Numbered as the plan will be: « 1. ouvrir ; 2. SI … ; 3. … ; SINON ; 4. … ; FIN SI »."""
    shown, number = [], 0
    for line in written(lines):
        if kind(line)[0] in (ELSE, END):
            shown.append(line)
        else:
            number += 1
            shown.append(f"{number}. {line}")
    return " ; ".join(shown)
