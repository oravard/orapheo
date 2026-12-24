"""A laptop's graphics card left in its low-power state is noticed, and said once."""

from types import SimpleNamespace

import pytest

from orapheo.config import Config
from orapheo.dictation import service as service_module
from orapheo.dictation.pipeline import Stage, Status
from orapheo.dictation.service import DictationService
from orapheo.stt.gpu_state import GpuState, GpuWatch

STUCK = GpuState(810, 7001, plugged_in=True, too_hot=False)  # measured on 23 December 2026
HEALTHY = GpuState(7001, 7001, plugged_in=True, too_hot=False)


@pytest.mark.parametrize(
    ("state", "held_back"),
    [
        (STUCK, True),
        (HEALTHY, False),
        (GpuState(810, 7001, plugged_in=False, too_hot=False), False),  # saving the battery
        (GpuState(810, 7001, plugged_in=True, too_hot=True), False),
        (GpuState(0, 0, plugged_in=True, too_hot=False), False),
    ],
)
def test_held_back(state, held_back):
    assert state.held_back is held_back


def test_said_once_until_recovered():
    watch = GpuWatch(lambda: STUCK)
    assert [watch.transcribed(4.5) for _ in range(4)] == [False, True, False, False]
    assert not watch.transcribed(0.7)  # recovered
    assert [watch.transcribed(4.5) for _ in range(2)] == [False, True]


def test_card_not_read_after_a_quick_transcription():
    def read():
        raise AssertionError("no reading expected")

    assert not GpuWatch(read).transcribed(0.7)


@pytest.mark.parametrize("state", [None, HEALTHY])
def test_slow_for_another_reason(state):
    watch = GpuWatch(lambda: state)
    assert not any(watch.transcribed(5.0) for _ in range(5))


@pytest.mark.parametrize("on_gpu", [True, False])
@pytest.mark.parametrize("powerd", [True, False])
def test_service_tells_the_user(monkeypatch, on_gpu, powerd):
    monkeypatch.setattr(service_module, "has_powerd", lambda: powerd)
    statuses = []
    service = DictationService(Config(), statuses.append, engine=SimpleNamespace(on_gpu=on_gpu))
    service._gpu_watch = GpuWatch(lambda: STUCK)
    for _ in range(3):
        service._on_status(Status(Stage.TYPED, text="Bonjour.", stt_s=4.5))
    notices = [s for s in statuses if s.stage is Stage.NOTICE]
    assert len(notices) == (1 if on_gpu else 0)
    if on_gpu:
        assert notices[0].lasting  # missed by the user when it vanished after 10 s
        assert ("nvidia-powerd" in notices[0].message) is powerd
