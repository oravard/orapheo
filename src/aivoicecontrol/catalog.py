"""Tool servers of other programs we tried, offered when their application is installed.

Unlike WordCraft (connectors.py), whose server comes inside the application, these servers are
programs of other authors, fetched apart (``uvx``, which our installer puts in place): the user
is told the application is installed and can add its server (settings window, « Outils
ajoutés »); adding it is trusting it (agent/trust.py). Its settings come from here: the
version we tried (a new one asks the user again: its command changes), the tools kept, those
only reading, the advice to the model. A ``[[mcp.servers]]`` of the same name takes precedence
(the user's own). Nothing of these servers is shipped with the assistant.

The model is told of an application installed but whose server is not added (``offer_only``):
asked for it, it says the user can add it, rather than doing it some other way.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aivoicecontrol.userdirs import normalize

if TYPE_CHECKING:
    from aivoicecontrol.agent.tools import ServerSpec
    from aivoicecontrol.config import Config
    from aivoicecontrol.desktop.applications import App

log = logging.getLogger(__name__)

INSTALL_TIMEOUT_S = 180  # uvx fetches the package the first time


@dataclass(frozen=True)
class CatalogServer:
    key: str  # the server's name, as the model sees it
    name: str  # the application's
    app_ids: tuple[str, ...]  # its launchers (Linux)
    app_word: str  # a word of its name recognising it elsewhere (Windows: « GIMP 3.0.4 »)
    package: str  # fetched by uvx, at the version we tried
    origin: str  # shown to the user: who makes it, its licence, where it comes from
    entry: dict[str, Any] = field(default_factory=dict)  # its [[mcp.servers]] fields
    install_note: str = ""  # shown before it is added, when its part in the application is missing
    warning: str = ""  # shown before it is added (what it opens, what to do in the application)
    ready: str = ""  # shown once added (what the user does in the application)

    @property
    def command(self) -> tuple[str, list[str]]:
        return "uvx", [self.package]


GIMP_TOOLS = (
    "list_images", "set_active_image", "get_image_metadata", "list_layers", "get_histogram",
    "get_pixel_color", "scale_image", "scale_to_fit", "crop_to_rect", "rotate_image", "flip_image",
    "adjust_brightness_contrast", "adjust_hue_saturation", "adjust_color_balance", "auto_levels",
    "desaturate", "sharpen", "denoise", "apply_gaussian_blur", "apply_vignette", "add_text",
    "duplicate_layer", "export_image", "export_web_optimized", "get_state_snapshot",
)  # fmt: skip  # tried by voice (14 Dec 2026); call_api (Python inside GIMP) never offered
GIMP_START = "Outils › MCP › Start MCP Server"

GIMP = CatalogServer(
    "gimp",
    "GIMP",
    ("gimp.desktop", "org.gimp.GIMP.desktop", "gimp_gimp.desktop"),
    "gimp",
    "gimp3-mcp==0.2.0",
    "gimp3-mcp 0.2.0, de tifyr (licence GPL-3.0), https://github.com/tifyr/gimp3-mcp",
    {
        "description": "GIMP : retouche de l'image ouverte dans GIMP (taille, recadrage, rotation, "
        "couleurs, netteté, texte, export)",
        "keywords": ["gimp"],
        "tools": list(GIMP_TOOLS),
        "safe_tools": [
            "list_images",
            "get_image_metadata",
            "list_layers",
            "get_histogram",
            "get_pixel_color",
            "get_state_snapshot",
        ],
        "advice": (
            "L'utilisateur voit l'image dans la fenêtre de GIMP et juge lui-même le résultat. Ne "
            "jamais écraser le fichier d'origine : exporter seulement sur demande. "
            "export_web_optimized et export_image écrivent sous le nom de l'image (photo.jpg, "
            "photo.png) : leur donner toujours un sous-dossier « export » du dossier de l'image "
            "(export_web_optimized : output_dir = ce sous-dossier ; export_image : un chemin complet "
            "dans ce sous-dossier, créé d'abord par create_folder s'il n'existe pas), jamais le "
            "dossier de l'original. Dire à l'utilisateur où le fichier a été écrit. Pour annuler, "
            "ctrl+z dans la fenêtre de GIMP. Tu n'as aucun filtre artistique (peinture à l'huile, "
            "impressionnisme, cubisme…) : dis-le à l'utilisateur au lieu de l'imiter (flou, "
            "saturation), il peut l'appliquer lui-même par le menu Filtres › Artistiques. Quand une "
            "demande dépend de ce que montre l'image (« recadre sur la maison », « est-ce trop "
            "sombre ? »), regarde-la avec get_state_snapshot(max_size=768), une fois, pas à chaque "
            "retouche ; l'aperçu est réduit : pour recadrer, convertis ses coordonnées à l'échelle "
            "de l'image (largeur de l'image / largeur de l'aperçu). Si un outil répond « Could not "
            "connect to GIMP » : GIMP n'est pas ouvert ou son serveur pas démarré ; dire à "
            f"l'utilisateur d'ouvrir GIMP et de choisir {GIMP_START}, sans réessayer."
        ),
    },
    install_note="Son greffon sera installé dans GIMP (dossier des greffons de GIMP 3).",
    warning=(
        f"Dans GIMP, {GIMP_START} démarre son greffon ; tant qu'il tourne, tout programme de "
        "votre session peut piloter GIMP, et lui faire exécuter du code, par le port local 9877 : "
        "démarrez-le quand "
        "vous voulez que l'assistant s'en serve, et refermez GIMP ensuite."
    ),
    ready=f"dans GIMP, {GIMP_START} avant de demander une retouche",
)
CATALOG = (GIMP,)
BY_KEY = {s.key: s for s in CATALOG}


def entry_of(server: CatalogServer) -> dict[str, Any]:
    command, args = server.command
    return {"name": server.key, "command": command, "args": args, **server.entry}


def spec_of(server: CatalogServer, *, offer_only: bool = False) -> ServerSpec:
    from aivoicecontrol.agent.tools import spec_from_entry

    spec = spec_from_entry(entry_of(server))
    spec.offer_only = offer_only
    return spec


def is_app(server: CatalogServer, app: App) -> bool:
    return app.id in server.app_ids or server.app_word in normalize(app.name).split()


def installed(server: CatalogServer, apps: list[App]) -> App | None:
    return next((a for a in apps if is_app(server, a)), None)


def user_servers(config: Config) -> set[str]:
    """Names of the servers the user wrote themselves (they take precedence)."""
    return {str(entry.get("name", "")) for entry in config.mcp.servers}


def offered(config: Config, apps: list[App]) -> list[CatalogServer]:
    """Servers whose application is installed, not added yet."""
    own = user_servers(config)
    return [s for s in CATALOG if s.key not in config.mcp.catalog and s.key not in own and installed(s, apps)]


def catalog_specs(config: Config, apps: list[App] | None = None) -> list[ServerSpec]:
    """The servers added from the catalog, and those that could be (``offer_only``: never
    started, the model only told of them)."""
    own = user_servers(config)
    specs = [spec_of(BY_KEY[k]) for k in config.mcp.catalog if k in BY_KEY and k not in own]
    if apps is None:
        from aivoicecontrol.desktop.applications import installed_apps

        apps = installed_apps()
    return specs + [spec_of(s, offer_only=True) for s in offered(config, apps)]


# --- GIMP's plugin ----------------------------------------------------------------------


def gimp_settings_bases(home: Path | None = None) -> list[Path]:
    """Where GIMP keeps its settings per version (as gimp3-mcp's install-plugin looks)."""
    home = home or Path.home()
    if sys.platform == "win32":
        return [Path(os.environ.get("APPDATA", home / "AppData" / "Roaming")) / "GIMP"]
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "GIMP"]
    return [
        Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")) / "GIMP",
        home / "snap" / "gimp" / "current" / ".config" / "GIMP",
        home / ".var" / "app" / "org.gimp.GIMP" / "config" / "GIMP",
    ]


def gimp3_settings(home: Path | None = None) -> Path | None:
    """The settings folder of the newest GIMP 3.x (made at its first start), or None."""
    found = [
        folder
        for base in gimp_settings_bases(home)
        if base.is_dir()
        for folder in base.iterdir()
        if folder.is_dir() and re.fullmatch(r"3\.\d+", folder.name)
    ]
    return max(found, key=lambda f: int(f.name.split(".")[1]), default=None)


def gimp_plugin(home: Path | None = None) -> Path | None:
    """The plugin file in the newest GIMP 3's settings, when installed."""
    settings = gimp3_settings(home)
    if settings is None:
        return None
    plugin = settings / "plug-ins" / "gimp-mcp-plugin" / "gimp-mcp-plugin.py"
    return plugin if plugin.is_file() else None


def plugin_state(server: CatalogServer, home: Path | None = None) -> tuple[bool, str]:
    """(ready, what is said of the part installed in the application)."""
    if server is not GIMP:
        return True, ""
    if gimp_plugin(home) is not None:
        return True, f"greffon installé dans GIMP {gimp3_settings(home).name}"  # type: ignore[union-attr]
    if gimp3_settings(home) is None:
        return False, "GIMP 3 n'a encore jamais été lancé (GIMP 2 ne convient pas) : lancez-le une fois"
    return False, "greffon pas encore installé dans GIMP"


def install_plugin(server: CatalogServer) -> str:
    """Install the part that runs inside the application (GIMP's plugin, by the server's own
    ``install-plugin``): what it said. RuntimeError when it failed."""
    command, args = server.command
    program = shutil.which(command)
    if program is None:
        raise RuntimeError(f"{command} introuvable (il vient avec l'installation de l'assistant)")
    try:
        done = subprocess.run(
            [program, *args, "install-plugin"],
            capture_output=True,
            text=True,
            timeout=INSTALL_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"installation du greffon impossible : {exc}") from exc
    said = (done.stdout or done.stderr).strip()
    if done.returncode != 0:
        raise RuntimeError(f"installation du greffon refusée : {said[-400:]}")
    log.info("Plugin of %s installed: %s", server.key, said)
    return said
