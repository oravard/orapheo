from aivoicecontrol.config import Config, load_config, resolve_api_key


def test_missing_file_gives_defaults(tmp_path):
    assert load_config(tmp_path / "none.toml") == Config()


def test_defaults_are_french_local_dictee():
    c = Config()
    assert c.language == "fr"
    assert c.stt.engine == "local"
    assert c.stt.model == "large-v3-turbo"
    assert c.dictation.punctuation == "dictee"


def test_partial_file_overrides_only_given_values(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        'language = "en"\n'
        '[stt]\nengine = "openai"\napi_model = "whisper-large-v3"\n'
        '[dictation]\nvocabulary = ["AIVoiceControl", "pytest"]\n',
        encoding="utf-8",
    )
    c = load_config(path)
    assert c.language == "en"
    assert c.stt.engine == "openai"
    assert c.stt.api_model == "whisper-large-v3"
    assert c.stt.model == "large-v3-turbo"  # untouched default
    assert c.dictation.vocabulary == ["AIVoiceControl", "pytest"]
    assert c.hotkey.dictation_key == "KEY_RIGHTCTRL"


def test_unknown_keys_are_ignored(tmp_path, caplog):
    path = tmp_path / "config.toml"
    path.write_text('typo = 1\n[stt]\nmodle = "x"\n', encoding="utf-8")
    c = load_config(path)
    assert c == Config()
    assert "typo" in caplog.text and "stt.modle" in caplog.text


def test_api_key_env_wins_over_file(tmp_path, monkeypatch):
    key_file = tmp_path / "key"
    key_file.write_text("from-file\n", encoding="utf-8")
    stt = Config().stt
    stt.api_key_file = str(key_file)
    monkeypatch.delenv("AIVC_API_KEY", raising=False)
    assert resolve_api_key(stt) == "from-file"
    monkeypatch.setenv("AIVC_API_KEY", "from-env")
    assert resolve_api_key(stt) == "from-env"
