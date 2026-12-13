"""Session and services on Windows: volume, power actions (never a real one), keeping awake."""

import os
import time

import pytest

from aivoicecontrol.mcp_servers import session, system

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows session")


def test_volume_read_and_set_to_what_it_is():
    from aivoicecontrol.platform.windows import audio

    level, muted, name = audio.get_volume()
    assert 0 <= level <= 100 and name
    audio.set_volume(level, muted)  # nothing heard changes
    assert audio.get_volume()[:2] == (level, muted)
    assert session.volume("get").startswith(("Volume : ", "Son coupé"))


def test_power_actions_are_scheduled_and_cancelled(monkeypatch):
    from aivoicecontrol.platform.windows import power

    started = {}
    monkeypatch.setattr(
        power, "start", lambda kind, action, seconds, text: started.update({kind: (action, seconds, text)})
    )
    monkeypatch.setattr(power, "scheduled", lambda kind: None)
    assert session.power_action("poweroff", delay_minutes=60).startswith("Extinction à ")
    assert started["power"][:2] == ("poweroff", 3600)
    assert session.power_action("reboot") == "Redémarrage dans 5 s."
    assert session.cancel_power_action() == "Aucune action programmée."


def test_kept_awake_by_a_waiting_process_then_released():
    from aivoicecontrol.platform.windows import power

    out = session.keep_awake(30)
    assert out.startswith("Pas de mise en veille automatique jusqu'à ")
    assert power.scheduled("awake") == out.removeprefix("Pas de mise en veille automatique ").rstrip(".")
    assert "Maintenu éveillé : " in session.session_info()
    assert session.keep_awake(0) == "La mise en veille automatique est de nouveau permise."
    time.sleep(0.2)
    assert power.scheduled("awake") is None and session.keep_awake(0) == "Rien ne la retenait."


def test_session_info_says_what_the_computer_allows():
    assert session.session_info().startswith("Session Windows.")


def test_windows_services():
    assert "(Spooler)" in system.service_status("spooler")  # the print spooler, on every Windows
    assert (
        system.service_status("aucun-service-de-ce-nom")
        == "Aucun service ne correspond à « aucun-service-de-ce-nom »."
    )
    assert system.service_status().startswith(
        ("Services à démarrage automatique arrêtés", "Tous les services")
    )
