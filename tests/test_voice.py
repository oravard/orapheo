"""The name recognized in the user's voice: comparison, templates, confirmation, standby."""

import numpy as np
import pytest

from orapheo.audio.wav import SAMPLE_RATE
from orapheo.wake import voice as v
from orapheo.wake.listener import WakeEvent, WakeListener, WakeOptions
from orapheo.wake.names import from_name, name_starts_sentence

# --- comparison -------------------------------------------------------------------------------


def test_sdtw_finds_a_template_said_slower():
    rng = np.random.default_rng(1)
    template = rng.standard_normal((10, 16)).astype(np.float32)
    slow = np.repeat(template, [1, 2] * 5, axis=0)  # 1.5 times slower
    ref = np.concatenate([rng.standard_normal((30, 16)), slow, rng.standard_normal((20, 16))]).astype(
        np.float32
    )
    cost, start = v.sdtw(template, ref)
    end = int(np.argmin(cost))
    assert end in (30 + len(slow) - 2, 30 + len(slow) - 1)  # the last frame is said twice
    assert cost[end] < 1e-5
    assert start[end] == 30
    assert cost[:25].min() > 0.3  # random frames are far from it


def test_feature_stream_encodes_half_seconds_with_context():
    windows = []

    def encoder(audio):
        windows.append(len(audio))
        return np.full((len(audio) // 320, 512), len(windows), dtype=np.float32)

    stream = v.FeatureStream(encoder)
    blocks = [b for _ in range(8) for b in stream.push(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))]
    assert [len(b) for b in blocks] == [25] * 8  # one block of 20 ms frames per half second
    step = SAMPLE_RATE // 2
    assert windows == [step, 2 * step, 3 * step, 4 * step, 5 * step, 5 * step, 5 * step, 5 * step]
    assert stream.push(np.zeros(100, dtype=np.float32)) == []  # not half a second yet


class FakeStream:
    """Gives the blocks it is told to, one per push."""

    def __init__(self, blocks):
        self.blocks = list(blocks)
        self._new = 0

    def reset(self):
        pass

    def skip(self, audio):
        pass

    def push(self, audio):
        return [self.blocks.pop(0)] if self.blocks else []


def test_matcher_alerts_once_on_the_name():
    rng = np.random.default_rng(2)
    name = rng.standard_normal((12, 512)).astype(np.float32)
    model = v.VoiceModel("Jason", [("near", name)], threshold=0.2)
    matcher = v.VoiceMatcher(model, encoder=lambda a: None)
    noise = [rng.standard_normal((25, 512)).astype(np.float32) for _ in range(4)]
    with_name = np.concatenate([noise[0][:10], name, noise[1][:3]])
    matcher.stream = FakeStream([noise[2], with_name, noise[3]])
    half = np.zeros(SAMPLE_RATE // 2, dtype=np.float32)
    assert matcher.push(half) == []
    alerts = matcher.push(half)
    assert len(alerts) == 1
    a = alerts[0]
    assert a.score < 0.01 and a.position == "near"
    assert a.end_ago == pytest.approx(3 * v.HOP_S, abs=0.001)  # 3 frames after the name
    assert a.start_ago == pytest.approx((12 + 3) * v.HOP_S, abs=0.001)
    assert matcher.push(half) == []


def test_matcher_is_idle_without_speech():
    model = v.VoiceModel("Jason", [("near", np.ones((5, 512), dtype=np.float32))])
    calls = []
    matcher = v.VoiceMatcher(model, encoder=lambda a: calls.append(len(a)) or np.ones((len(a) // 320, 512)))
    matcher.push(np.zeros(3 * SAMPLE_RATE, dtype=np.float32), active=False)
    assert calls == []
    matcher.push(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))  # speech: with the silence as context
    assert calls == [int(2.5 * SAMPLE_RATE)]


def _feature_rows(audio, fn):
    hops = len(audio) // 320
    return np.stack([fn(audio[k * 320 : (k + 1) * 320]) for k in range(hops)]).astype(np.float32)


def test_a_template_like_the_rooms_noise_is_set_aside():
    """A far take where only the noise was recorded alerted every few seconds in a noisy room
    (seen: 0.12 from pure noise): checked against the room without speech, then set aside."""
    rng = np.random.default_rng(4)
    names = [("near", rng.standard_normal((15, 512)).astype(np.float32)) for _ in range(4)]
    hum = np.zeros(512, dtype=np.float32)
    hum[7] = 1.0  # what the encoder makes of the room's noise
    model = v.VoiceModel("Jason", [*names, ("far", np.tile(hum, (12, 1)))], threshold=0.36)
    matcher = v.VoiceMatcher(model, encoder=lambda a: _feature_rows(a, lambda h: hum))
    room = 0.001 * rng.standard_normal(3 * SAMPLE_RATE).astype(np.float32)
    assert matcher.background(room) == []  # once: not yet
    muted = matcher.background(room)
    assert [(i, p) for i, p, _ in muted] == [(4, "far")] and muted[0][2] < 0.01
    matcher.reset()
    assert matcher.muted == {4}  # for the session
    assert matcher.background(room) == []


def test_never_fewer_than_three_templates_kept():
    hum = np.ones((10, 512), dtype=np.float32)
    model = v.VoiceModel("Jason", [("far", hum)] * 4, threshold=0.36)
    matcher = v.VoiceMatcher(model, encoder=lambda a: np.ones((len(a) // 320, 512), dtype=np.float32))
    room = np.zeros(3 * SAMPLE_RATE, dtype=np.float32)
    for _ in range(3):
        matcher.background(room)
    assert len(matcher.muted) == 1  # the name must still be found


def test_tuning_leaves_out_the_takes_like_the_rooms_noise():
    """Far takes where the level saw a sound but the encoder hears the room's noise."""
    rng = np.random.default_rng(5)
    voice, room = np.zeros(512, np.float32), np.zeros(512, np.float32)
    voice[1], room[2] = 1.0, 1.0

    def encoder(audio):  # a voiced hop (an offset, here) or the room
        return _feature_rows(audio, lambda h: voice if h.mean() > 0.05 else room)

    def recording(kinds):
        parts = []
        for kind in kinds:
            parts.append(0.001 * rng.standard_normal(SAMPLE_RATE))
            burst = 0.05 * rng.standard_normal(int(0.5 * SAMPLE_RATE))
            parts.append(burst + (0.2 if kind == "name" else 0.0))
        parts.append(0.001 * rng.standard_normal(SAMPLE_RATE))
        return np.concatenate(parts).astype(np.float32)

    recordings = {"near": recording(["name"] * 5), "far": recording(["name"] * 3 + ["noise"] * 3)}
    model, tuning = v.build_voice("Jason", recordings, encoder, voice=lambda clip: 0.6)
    assert tuning.takes == {"near": 5, "far": 6}
    assert tuning.noisy == {"far": 3}
    assert [p for p, _ in model.templates] == ["near"] * 5 + ["far"] * 3
    assert any("bruit de la pièce" in w for w in tuning.warnings)


# --- the user's recording ---------------------------------------------------------------------


def test_voice_model_saved_and_loaded():
    t = np.arange(20 * 512, dtype=np.float32).reshape(20, 512)
    model = v.VoiceModel("Poséidon", [("near", t), ("far", t[:10])], threshold=0.37, created="2026-12-06")
    path = model.save()
    assert path == v.voice_path("Poséidon") and path.name == "poseidon.npz"
    back = v.VoiceModel.for_name("poséidon")
    assert back.name == "Poséidon" and back.threshold == 0.37
    assert [p for p, _ in back.templates] == ["near", "far"]
    assert np.array_equal(back.templates[1][1], t[:10])
    assert back.count("near") == 1
    assert v.VoiceModel.for_name("Jason") is None


def test_names_recorded_for_another_name():
    assert v.other_recorded_names("Lucia") == []  # nothing recorded: no warning
    v.VoiceModel("Jason", [("near", np.ones((5, 512), np.float32))]).save()
    v.VoiceModel("Orphéus", [("near", np.ones((5, 512), np.float32))], encoder="other").save()  # unusable
    assert v.recorded_names() == ["Jason"]
    assert v.other_recorded_names("Lucia") == ["Jason"]
    assert v.other_recorded_names("jason") == []  # recorded: no warning


def test_voice_model_of_another_encoder_is_ignored():
    v.VoiceModel("Jason", [("near", np.ones((5, 512), np.float32))], encoder="other").save()
    assert v.VoiceModel.for_name("Jason") is None


def test_takes_found_by_their_level():
    rng = np.random.default_rng(3)
    parts = []
    for _ in range(5):
        parts += [
            0.001 * rng.standard_normal(SAMPLE_RATE),
            0.2 * rng.standard_normal(int(0.45 * SAMPLE_RATE)),
        ]
    parts.append(0.001 * rng.standard_normal(SAMPLE_RATE))
    audio = np.concatenate(parts).astype(np.float32)
    takes = v.find_takes(audio, voice=lambda clip: 0.6)
    assert len(takes) == 5
    for k, (s, e) in enumerate(takes):
        start = 1.0 + k * 1.45
        assert abs(s - start) < 0.1 and 0.3 < e - s < 0.7
    # Sounds in which Silero hears no voice: the room's surges, not names (9 takes for 5 names)
    voiced = iter([0.6, 0.05, 0.6, 0.09, 0.6])
    assert len(v.find_takes(audio, voice=lambda clip: next(voiced))) == 3
    assert v.find_takes(audio) == []  # white noise bursts: no voice for the real Silero


def test_encoder_layers_on_tiny_weights():
    """The numpy encoder runs on any length (no padding to 30 s); shapes and determinism."""
    rng = np.random.default_rng(4)
    d, f = 8, 16

    def r(*shape):
        return (0.1 * rng.standard_normal(shape)).astype(np.float32)

    w = {
        "conv1.weight": r(d, 80, 3), "conv1.bias": r(d), "conv2.weight": r(d, d, 3), "conv2.bias": r(d),
        "embed_positions.weight": r(1500, d),
    }  # fmt: skip
    for name in ("self_attn_layer_norm", "final_layer_norm"):
        w[f"layers.0.{name}.weight"], w[f"layers.0.{name}.bias"] = (
            np.ones(d, np.float32),
            np.zeros(d, np.float32),
        )
    for proj in ("q", "k", "v", "out"):
        w[f"layers.0.self_attn.{proj}_proj.weight"] = r(d, d)
        if proj != "k":
            w[f"layers.0.self_attn.{proj}_proj.bias"] = r(d)
    w.update({"layers.0.fc1.weight": r(f, d), "layers.0.fc1.bias": r(f), "layers.0.fc2.weight": r(d, f)})
    w["layers.0.fc2.bias"] = r(d)
    encoder = v.Encoder(w)
    encoder.heads = 2
    audio = (0.1 * rng.standard_normal(SAMPLE_RATE)).astype(np.float32)
    out = encoder(audio)
    assert out.shape == (50, d) and out.dtype == np.float32  # 1 s: 50 frames of 20 ms
    assert np.array_equal(out, encoder(audio))


def test_gelu_matches_the_exact_one():
    import math

    xs = np.linspace(-6, 6, 101, dtype=np.float32)
    exact = np.array([0.5 * x * (1 + math.erf(x / math.sqrt(2))) for x in xs], dtype=np.float32)
    assert np.abs(v._gelu(xs) - exact).max() < 1e-5
    assert v._gelu(xs).dtype == np.float32


# --- confirmation by Whisper ------------------------------------------------------------------


def words(*items):
    return [(w, s, e) for w, s, e in items]


def test_name_starting_the_clip_is_confirmed():
    heard = words((" Jason,", 0.5, 0.9), (" ferme", 1.0, 1.2), (" la", 1.2, 1.3), (" fenêtre.", 1.3, 1.6))
    assert name_starts_sentence(heard, "Jason", 0.95) == "ferme la fenêtre."


def test_name_after_a_sentence_end_is_confirmed():
    heard = words((" C'est", 0.0, 0.2), (" bon.", 0.2, 0.5), (" Jason", 0.8, 1.1), (" ferme", 1.2, 1.4))
    assert name_starts_sentence(heard, "Jason", 1.2) == "ferme"


def test_name_alone():
    assert name_starts_sentence(words((" Jason.", 0.4, 0.9)), "Jason", 0.9) == ""


@pytest.mark.parametrize(
    "heard",
    [
        words(
            (" Tu", 0.0, 0.1), (" as", 0.1, 0.2), (" vu", 0.2, 0.4), (" Jason", 0.5, 0.9), (" ce", 1.0, 1.1)
        ),
        words((" J'ai", 0.0, 0.2), (" son", 0.2, 0.5), (" numéro.", 0.5, 0.9)),  # not the name
        words((" Jason,", 0.0, 0.4), (" ouvre", 0.5, 0.8)),  # a name, but far from the alert
    ],
)
def test_real_names_and_other_words_are_not_confirmed(heard):
    assert name_starts_sentence(heard, "Jason", 2.5 if heard[0][0] == " Jason," else 0.95) is None


@pytest.mark.parametrize(
    ("rest", "echo"),
    [
        ("ouvre le dossier.", True),  # Whisper copying its prompt on noise
        ("ouvre le dossier Documents. jason, ouvre le", True),
        ("Ouvre le dossier Documents.", True),
        # Whisper going on after the copied words (measurement day of 21 December)
        ("ouvre le dossier. jason, ouvre le dossier.", True),
        ("ouvre le dossier, c'est parti.", True),
        ("ouvre le dossier et c'est du coup.", True),
        ("ouvre le dossier Téléchargements.", True),  # checked again, kept if really said
        ("ouvre le", True),
        ("ouvre le navigateur.", False),
        ("ouvre", False),  # one word only
        ("ouvre la fenêtre.", False),
        ("ferme le dossier.", False),
        ("", False),  # the name alone
    ],
)
def test_text_like_the_prompt_command(rest, echo):
    from orapheo.wake.names import echoes_prompt

    assert echoes_prompt(rest, "Bon, c'est fait. jason, ouvre le dossier Documents.", "Jason") is echo
    assert not echoes_prompt(rest, "Pas de prénom ici.", "Jason")


def test_request_from_the_name_on():
    assert from_name("moi. Jason, ferme la fenêtre.", "Jason") == "Jason, ferme la fenêtre."
    assert from_name("Jason, ferme la fenêtre.", "Jason") == "Jason, ferme la fenêtre."
    assert from_name("dis à Jason bonjour", "Jason") == "dis à Jason bonjour"  # not a sentence end


# --- standby in the user's voice --------------------------------------------------------------


class FakeMatcher:
    """Alerts at the given audio times (seconds): (time of the name's end, its length)."""

    def __init__(self, alerts):
        self.alerts = list(alerts)
        self.received = 0
        self.resets = 0
        self.active = []
        self.backgrounds = []

    def reset(self):
        self.resets += 1

    def background(self, audio):
        self.backgrounds.append(len(audio) / SAMPLE_RATE)
        return []

    def push(self, audio, *, active=True):
        self.received += len(audio)
        self.active.append(active)
        now = self.received / SAMPLE_RATE
        out = []
        while self.alerts and self.alerts[0][0] <= now:
            end, length = self.alerts.pop(0)
            out.append(v.Alert(0.2, now - end + length, now - end, "near"))
        return out


def speech(seconds):
    return np.ones(int(seconds * SAMPLE_RATE), dtype=np.float32)


def silence(seconds):
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


class VoiceHarness:
    def __init__(self, alerts, confirms, busy=False, **options):
        self.matcher = FakeMatcher(alerts)
        self.confirms = list(confirms)
        self.asked = []
        self.events = []
        self.is_busy = busy
        self.listener = WakeListener(
            "Jason",
            lambda audio: pytest.fail("no transcription of every utterance in the user's voice"),
            lambda event, audio: self.events.append((event, audio)),
            vad=lambda frames: (np.abs(frames).max(axis=1) > 0.5).astype(np.float32),
            busy=lambda: self.is_busy,
            options=WakeOptions(**options),
            voice=self.matcher,
            confirm=self._confirm,
        )

    def _confirm(self, audio, at):
        self.asked.append((len(audio) / SAMPLE_RATE, at))
        return self.confirms.pop(0)

    def feed(self, *parts):
        for part in parts:
            self.listener.feed(part)

    @property
    def kinds(self):
        return [event for event, _ in self.events]


def test_name_in_the_flow_of_speech_wakes_after_confirmation():
    """« Bon, c'est bon pour moi. Jason, ferme la fenêtre. »: no pause before the name."""
    h = VoiceHarness([(3.5, 0.5)], ["ferme la fenêtre."])
    h.feed(silence(1), speech(4))
    assert h.kinds == [WakeEvent.WAKE]
    clip, at = h.asked[0]
    assert at == pytest.approx(clip - 1.0, abs=0.07)  # confirmed one second after the name
    assert 2.9 < clip < 3.2  # with the end of the sentence before it (1.5 s before the name)
    assert h.listener.named
    h.feed(silence(2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]
    request = len(h.events[-1][1]) / SAMPLE_RATE
    assert 0.5 + 0.2 + 1.0 < request < 0.5 + 0.2 + 1.5 + 1.6  # from the name on, not the start


def test_alert_not_confirmed_is_forgotten():
    h = VoiceHarness([(2.0, 0.4)], [None])
    h.feed(speech(4), silence(2))
    assert h.events == [] and len(h.asked) == 1


def test_name_alone_waits_for_the_request():
    h = VoiceHarness([(1.5, 0.5)], [""], wait_after_name_s=6.0)
    h.feed(silence(1), speech(0.5), silence(2))
    assert h.kinds == [WakeEvent.WAKE]
    h.feed(speech(1.5), silence(2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_no_comparison_while_the_assistant_speaks():
    h = VoiceHarness([(1.0, 0.4)], ["ouvre"], busy=True)
    h.feed(speech(2), silence(1))
    assert h.events == [] and h.asked == []
    assert h.matcher.resets > 1


def test_comparison_idle_in_silence():
    h = VoiceHarness([], [])
    h.feed(silence(4))
    assert not any(h.matcher.active)
    h.feed(speech(0.5), silence(1))
    assert h.matcher.active[-1]  # speech within the last 2.5 s


def test_far_speech_keeps_the_capture_going():
    """During a capture, a Silero probability of 0.3 (speech from afar) is still speech."""
    probs = {"value": 0.0}
    events = []
    listener = WakeListener(
        "Jason",
        lambda a: "Jason, ouvre le navigateur",
        lambda e, a: events.append(e),
        vad=lambda frames: np.full(len(frames), probs["value"], dtype=np.float32),
        options=WakeOptions(end_silence_s=1.0),
    )
    listener._start_capture([np.zeros(512, np.float32)], awaiting=False)
    probs["value"] = 0.32
    listener.feed(silence(2))  # a faint voice: under 0.5, over the capture's threshold
    assert events == [WakeEvent.WAKE]
    probs["value"] = 0.0
    listener.feed(silence(1.2))
    assert events == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_templates_checked_against_the_room_while_it_is_quiet():
    h = VoiceHarness([], [])
    h.feed(silence(14))
    assert h.matcher.backgrounds == []
    h.feed(silence(2))
    assert h.matcher.backgrounds == [pytest.approx(3.0, abs=0.05)]  # the last 3 s without voice
    h.feed(speech(10))  # speech: not the room's noise
    assert len(h.matcher.backgrounds) == 1
