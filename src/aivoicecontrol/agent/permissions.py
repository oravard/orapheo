"""Per-model permissions: which tools a model may use, and which need the user's confirmation.

Enforced by the application when a tool is called, never by the model. For a given model and
tool, the first setting found wins:

1. the model profile's ``tools`` entry for this tool;
2. the model profile's ``categories`` entry for the tool's category (its server: files, apps…);
3. the global ``tools`` entry for this tool (reading a window: confirmed by default);
4. the model profile's ``safe`` / ``risky`` level;
5. the global ``safe`` / ``risky`` levels (default: safe allowed, risky denied).

A model without a profile thus gets the most restrictive treatment of risky tools.
"""

from __future__ import annotations

import fnmatch
import logging
from typing import Any, Literal

from aivoicecontrol.config import PermissionsConfig

log = logging.getLogger(__name__)

# Tools changing what the assistant may do (its model, that model's permissions): confirmed
# every time, whatever the settings, and never approved for the session. Otherwise a model, or
# a web page it reads, could grant itself more rights.
ALWAYS_CONFIRM = frozenset({"set_model", "set_model_permission"})

Level = Literal["deny", "confirm", "allow"]
LEVELS: tuple[Level, ...] = ("deny", "confirm", "allow")
LABELS = {"deny": "interdit", "confirm": "avec confirmation", "allow": "autorisé"}


class Policy:
    def __init__(self, config: PermissionsConfig) -> None:
        self.config = config

    def profile(self, model: str) -> dict[str, Any]:
        """The model's profile: exact id first, then the first matching pattern ("nvidia/*")."""
        models = self.config.models
        if model in models:
            return models[model]
        for pattern, profile in models.items():
            if any(c in pattern for c in "*?[") and fnmatch.fnmatchcase(model, pattern):
                return profile
        return {}

    def level(self, model: str, tool: str, category: str, risky: bool) -> Level:
        profile = self.profile(model)
        risk = "risky" if risky else "safe"
        candidates = [
            (profile.get("tools") or {}).get(tool),
            (profile.get("categories") or {}).get(category),
            (self.config.tools or {}).get(tool),
            profile.get(risk),
            getattr(self.config, risk),
        ]
        for value in candidates:
            if value is None:
                continue
            if value in LEVELS:
                return "confirm" if tool in ALWAYS_CONFIRM and value == "allow" else value
            log.warning("Invalid permission level %r for %s (expected deny, confirm or allow)", value, model)
        return "deny"
