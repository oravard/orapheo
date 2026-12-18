"""GIMP's tool server, started when the assistant needs it (PLAN 3.28, the user's remark: asked
to edit an image, the model could neither open GIMP nor load the image in it).

gimp3-mcp's tools reach a plugin inside GIMP (port 9877), started from its menu (Tools › MCP ›
Start MCP Server). Before a call of one of its tools, when nothing listens there:

- GIMP open, its plugin not started: started by a batch command, which GIMP passes to the
  window already open (D-Bus);
- GIMP closed: opened with the same command, for ``open_image`` only (the other tools have no
  image to work on: the model is told to open one).

Not from GIMP's start: the plugin lets any program of the session make GIMP run code, so it is
started only for a request of the user (the settings say so).

Tried on GIMP 3.2.6 (18 Dec 2026): ready 3 s after a cold start; started in an open GIMP in
1 s. The plugin's procedure never returns while its server runs (its own loop): started in an
open GIMP, it holds GIMP's D-Bus queue, so a file sent later from outside (« Open with GIMP »)
waits until GIMP is closed; not when GIMP was opened by the command. Closing GIMP stays clean.
Linux only (D-Bus; not tried on Windows): elsewhere the model tells the user the menu.
"""

from __future__ import annotations

import logging
import socket
import sys
import threading
import time

log = logging.getLogger(__name__)

PORT = 9877  # its plugin's, fixed (gimp3_mcp's GIMP_PORT)
START_WAIT_S = 45.0  # a cold start, fonts and plugins read: 3 s here, much more the first time
POLL_S = 0.25
OPENS = "open_image"  # the one tool worth opening GIMP for
BUS_NAME = "org.gimp.GIMP.UI"  # owned by a running GIMP (its single instance)
# run by GIMP's Python interpreter: the plugin's procedure, as its menu does
START_CODE = (
    "from gi.repository import Gimp; p = Gimp.get_pdb().lookup_procedure('plug-in-mcp-server'); "
    "c = p.create_config(); c.set_property('run-mode', Gimp.RunMode.NONINTERACTIVE); p.run(c)"
)
START_ARGS = ["--batch-interpreter=python-fu-eval", "-b", START_CODE]

NOT_OPEN = (
    "GIMP n'est pas ouvert : aucune image à retoucher. Pour en retoucher une, open_image avec son "
    "chemin complet (GIMP s'ouvre alors avec elle)."
)
NO_PLUGIN = (
    "Le greffon MCP de GIMP n'est pas installé : dire à l'utilisateur de l'installer dans "
    "Réglages › Applications pilotées (« Installer le greffon »), sans réessayer."
)
NO_APP = "GIMP est introuvable sur cet ordinateur : le dire à l'utilisateur, sans réessayer."
NO_ANSWER = (
    "GIMP a été lancé mais son serveur d'outils ne répond pas : dire à l'utilisateur de choisir "
    "{start} dans la fenêtre de GIMP, puis de redemander ; ne pas réessayer."
)

_lock = threading.Lock()  # two calls at once: GIMP started once


def listening(port: int = PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def running() -> bool:
    """GIMP open in this session (its D-Bus name owned); False when it cannot be known."""
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        bus = DBusAddress(
            "/org/freedesktop/DBus", bus_name="org.freedesktop.DBus", interface="org.freedesktop.DBus"
        )
        with open_dbus_connection(bus="SESSION") as conn:
            reply = conn.send_and_get_reply(new_method_call(bus, "NameHasOwner", "s", (BUS_NAME,)), timeout=2)
        return bool(reply.body[0])
    except Exception as exc:
        log.debug("GIMP's D-Bus name not checked: %s", exc)
        return False


def prepare(tool: str) -> str:
    """Before a call of gimp3-mcp's ``tool``: "" when it can be made (its plugin listens, or was
    just started), else what to tell the model instead of calling it."""
    if listening():
        return ""
    if sys.platform != "linux":
        return ""  # the tool answers « Could not connect to GIMP »: its advice says the menu
    with _lock:
        if listening():  # started by the call before
            return ""
        return _start(tool)


def _start(tool: str) -> str:
    from aivoicecontrol.catalog import GIMP, GIMP_START, gimp_plugin, installed
    from aivoicecontrol.desktop.applications import installed_apps
    from aivoicecontrol.mcp_servers.apps import launch_args

    if gimp_plugin() is None:
        return NO_PLUGIN
    if tool != OPENS and not running():
        return NOT_OPEN
    app = installed(GIMP, installed_apps())
    if app is None:
        return NO_APP
    began = time.monotonic()
    try:
        launch_args(app, START_ARGS)
    except Exception as exc:
        log.warning("GIMP not started: %s", exc)
        return f"GIMP n'a pas pu être lancé ({exc}) : le dire à l'utilisateur."
    while time.monotonic() - began < START_WAIT_S:
        time.sleep(POLL_S)
        if listening():
            log.info("GIMP's tool server started for %s in %.1f s", tool, time.monotonic() - began)
            return ""
    log.warning("GIMP's tool server not listening %.0f s after its start", START_WAIT_S)
    return NO_ANSWER.format(start=GIMP_START)
