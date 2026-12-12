from aivoicecontrol.dictation.pipeline import Stage, Status
from aivoicecontrol.dictation.timings import TimingLog, read_log, summarize


def typed(speech_s, latency_s, text="Bonjour."):
    return Status(
        Stage.TYPED, text=text, raw=text, speech_s=speech_s, audio_s=speech_s + 0.5,
        latency_s=latency_s, vad_s=0.01, stt_s=latency_s - 0.1, type_s=0.05,
    )  # fmt: skip


def test_log_records_typed_dictations_only(tmp_path):
    path = tmp_path / "sub" / "latency.csv"
    log = TimingLog("local/large-v3-turbo", path)
    log.record(typed(1.0, 0.4, "Un texte secret."))
    log.record(Status(Stage.NO_SPEECH))
    log.record(typed(2.0, 0.5))
    rows = read_log(path)
    assert len(rows) == 2
    assert rows[0]["engine"] == "local/large-v3-turbo"
    assert rows[0]["chars"] == "16" and rows[0]["latency_s"] == "0.400"
    assert "secret" not in path.read_text(encoding="utf-8")


def test_log_failure_is_not_fatal(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    TimingLog("x", blocker / "latency.csv").record(typed(1.0, 0.4))  # parent is a file


def test_missing_log_reads_empty(tmp_path):
    assert read_log(tmp_path / "none.csv") == []


def test_summary_per_engine_and_length(tmp_path):
    path = tmp_path / "latency.csv"
    local, cloud = TimingLog("local/m", path), TimingLog("openai/m", path)
    for latency in (0.3, 0.4, 0.5):
        local.record(typed(1.0, latency))
    local.record(typed(12.0, 1.2))
    cloud.record(typed(5.0, 0.8))
    summary = summarize(read_log(path))
    assert [(s.engine, s.speech, s.count) for s in summary] == [
        ("local/m", "< 3 s", 3),
        ("local/m", "> 10 s", 1),
        ("openai/m", "3-10 s", 1),
    ]
    assert summary[0].median["latency_s"] == 0.4
    assert 0.4 < summary[0].p90_latency <= 0.5
    assert summary[1].p90_latency == 1.2
