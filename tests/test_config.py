import os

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


def test_save_then_load_roundtrip(tmp_path):
    from aivoicecontrol.config import save_config

    c = Config()
    c.language = "en"
    c.stt.engine = "openai"
    c.audio.input_device = "Razer"
    c.dictation.vocabulary = ["AIVoiceControl", "Jean"]
    path = save_config(c, tmp_path / "sub" / "config.toml")
    assert load_config(path) == c


def test_save_keeps_comments_and_removes_none(tmp_path):
    from aivoicecontrol.config import save_config

    path = tmp_path / "config.toml"
    path.write_text(
        '# my settings\n[audio]\ninput_device = "Razer"  # USB mic\n[dictation]\npunctuation = "auto"\n',
        encoding="utf-8",
    )
    c = load_config(path)
    c.audio.input_device = None
    c.language = "de"
    save_config(c, path)
    text = path.read_text(encoding="utf-8")
    assert "# my settings" in text
    assert "input_device" not in text
    assert load_config(path) == c


def test_save_writes_only_non_default_values(tmp_path):
    from aivoicecontrol.config import save_config

    path = tmp_path / "config.toml"
    path.write_text('[injection]\nkey_delay_ms = 0.5\nmethod = "auto"\n', encoding="utf-8")
    c = load_config(path)  # 0.5 is the default: removed, like the whole emptied table
    c.llm.models = ["some/model:free"]
    save_config(c, path)
    text = path.read_text(encoding="utf-8")
    assert "injection" not in text and "key_delay_ms" not in text
    assert 'models = ["some/model:free"]' in text
    assert "api_base_url" not in text
    assert load_config(path) == c
    save_config(Config(), path)
    assert path.read_text(encoding="utf-8").strip() == ""


def test_permission_profiles_merge_with_defaults(tmp_path):
    from aivoicecontrol.config import save_config

    path = tmp_path / "config.toml"
    c = Config()
    c.permissions.models["openai/gpt-x"] = {"risky": "deny", "tools": {"trash_path": "confirm"}}
    c.permissions.models["nvidia/nemotron-3.5-lightning:free"]["tools"] = {"move_path": "allow"}
    save_config(c, path)
    text = path.read_text(encoding="utf-8")
    assert "super-vl" not in text  # unchanged default profile: not written
    loaded = load_config(path)
    assert loaded == c
    assert loaded.permissions.models["nvidia/nemotron-3.5-lightning:free"]["risky"] == "confirm"


def test_store_api_key_is_private(tmp_path, monkeypatch):
    from aivoicecontrol.config import API_KEY_ENV, SttConfig, store_api_key

    monkeypatch.delenv(API_KEY_ENV, raising=False)
    stt = SttConfig(api_key_file=str(tmp_path / "key"))
    path = store_api_key(stt, " secret \n")
    assert os.name == "nt" or path.stat().st_mode & 0o777 == 0o600
    assert resolve_api_key(stt) == "secret"


def test_hands_free_defaults_and_loading(tmp_path):
    c = Config()
    assert not c.wake.enabled and c.wake.name == "Jason"  # opt-in: the microphone stays open
    path = tmp_path / "config.toml"
    path.write_text('[wake]\nenabled = true\nname = "Poséidon"\nfollow_up_s = 0\n', encoding="utf-8")
    loaded = load_config(path)
    assert loaded.wake.enabled and loaded.wake.name == "Poséidon" and loaded.wake.follow_up_s == 0


def test_a_file_held_a_moment_is_replaced_once_free(tmp_path, monkeypatch):
    """Windows refuses the replacement while another program has the file open (antivirus,
    indexer): tried again."""
    from pathlib import Path

    from aivoicecontrol import appdirs

    target, tmp = tmp_path / "macros.toml", tmp_path / "macros.tmp"
    target.write_text("old", encoding="utf-8")
    tmp.write_text("new", encoding="utf-8")
    refusals = [PermissionError(13, "Accès refusé")] * 2
    real = Path.replace

    def replace(self, other):
        if refusals:
            raise refusals.pop()
        return real(self, other)

    monkeypatch.setattr(appdirs.os, "name", "nt")
    monkeypatch.setattr(appdirs.time, "sleep", lambda s: None)
    monkeypatch.setattr(Path, "replace", replace)
    appdirs.replace_file(tmp, target)
    assert target.read_text(encoding="utf-8") == "new" and not refusals
