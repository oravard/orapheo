import subprocess

import pytest

from aivoicecontrol.platform.base import PlatformError
from aivoicecontrol.platform.linux import wtype as wtype_mod


@pytest.fixture
def injector(monkeypatch):
    monkeypatch.setattr(wtype_mod.shutil, "which", lambda name: "/usr/bin/wtype")
    return wtype_mod.WtypeInjector()


def test_text_goes_through_stdin(injector, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw["input"]))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(wtype_mod.subprocess, "run", fake_run)
    injector.type_text("-n « déjà » ;\n")
    assert calls == [(["/usr/bin/wtype", "-"], "-n « déjà » ;\n")]


def test_empty_text_types_nothing(injector, monkeypatch):
    monkeypatch.setattr(wtype_mod.subprocess, "run", lambda *a, **k: pytest.fail("should not run"))
    injector.type_text("")


def test_failure_raises_platform_error(injector, monkeypatch):
    monkeypatch.setattr(
        wtype_mod.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 1, "", "Compositor does not support virtual keyboard"
        ),
    )
    with pytest.raises(PlatformError, match="virtual keyboard"):
        injector.type_text("x")


def test_missing_wtype(monkeypatch):
    monkeypatch.setattr(wtype_mod.shutil, "which", lambda name: None)
    with pytest.raises(PlatformError, match="not installed"):
        wtype_mod.WtypeInjector()


def test_delete_backward_sends_backspace_keys(injector, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(wtype_mod.subprocess, "run", fake_run)
    injector.delete_backward(2)
    injector.delete_backward(0)
    assert calls == [["/usr/bin/wtype", "-k", "BackSpace", "-k", "BackSpace"]]
