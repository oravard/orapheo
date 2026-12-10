"""Local channel to the running service (control.py) and the dictation asked by the agent."""

import socket
import stat

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol.agent.settings_tools import dictation_result
from aivoicecontrol.control import ControlServer, send


@pytest.fixture
def channel(tmp_path):
    path = tmp_path / "control.sock"
    received = []

    def handle(request, emit):
        received.append(request)
        emit({"event": "status", "stage": "dictating", "message": "Dictée pour la commande en cours."})
        emit({"event": "question", "text": "Je vais ouvrir le document. Je peux y aller ?"})
        emit({"event": "answer", "answer": f"Fait : {request}", "error": ""})

    server = ControlServer(handle, path)
    server.start()
    yield path, received
    server.stop()


def test_a_command_and_its_progress(channel):
    path, received = channel
    events = list(send("ouvre le compte rendu", path))
    assert received == ["ouvre le compte rendu"]
    assert [e["event"] for e in events] == ["status", "question", "answer"]
    assert events[-1]["answer"] == "Fait : ouvre le compte rendu"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600  # the user only


def test_bad_lines_get_an_answer(channel):
    path, received = channel
    for line in (b"pas du json\n", b'{"request": "  "}\n'):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(str(path))
            sock.sendall(line)
            reply = sock.makefile("rb").readline()
        assert b'"event": "answer"' in reply and b"error" in reply
    assert received == []


def test_no_service_listening(tmp_path):
    with pytest.raises(ConnectionError, match="aucun service"):
        list(send("x", tmp_path / "absent.sock"))


def test_what_the_model_is_told_of_a_dictation():
    out = dictation_result("Pour conclure, cette sortie a été une réussite.", "finished")
    assert out.startswith("Dictée terminée (l'utilisateur a dit que c'était fini). Texte tapé")
    assert out.endswith("(ne pas le retaper) :\nPour conclure, cette sortie a été une réussite.")
    assert dictation_result("", "silent").startswith("Rien n'a été dicté")
    assert dictation_result("  ", "idle").startswith("Rien n'a été dicté")
    with pytest.raises(ToolError, match="déjà en cours"):
        dictation_result("", "busy")
    with pytest.raises(ToolError, match="Whisper"):
        dictation_result("", "unavailable")


def test_a_new_paragraph_starts_plain_in_libreoffice(monkeypatch):
    from aivoicecontrol.agent.settings_tools import new_paragraph_keys
    from aivoicecontrol.desktop import wayland

    front = wayland.Window(
        "w", "compte rendu.odt — LibreOffice Writer", "libreoffice-writer", {wayland.ACTIVATED}
    )
    monkeypatch.setattr(wayland, "front_window", lambda watcher=None: front)
    assert new_paragraph_keys() == "Return ctrl+m"  # not the look of a signature before it
    front.app_id = "org.gnome.TextEditor"
    assert new_paragraph_keys() == "Return"
