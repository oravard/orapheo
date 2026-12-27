"""The application's folders (appdirs.py): those of AIVoiceControl, its name until 19 December
2026, moved to Orapheo's at the first start."""


import pytest

from orapheo import appdirs


@pytest.fixture
def folders(tmp_path, monkeypatch):
    for name in ("config", "state", "data", "cache"):
        monkeypatch.setenv(f"XDG_{name.upper()}_HOME", str(tmp_path / name))
    monkeypatch.setattr(appdirs.Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def old(folders, name):
    path = folders / name / "aivoicecontrol"
    path.mkdir(parents=True)
    return path


def test_the_old_folders_moved_with_their_files(folders):
    conf = old(folders, "config")
    (conf / "macros.toml").write_text("[[macro]]\n")
    (conf / "config.toml").write_text(
        "[tts]\n"
        f'api_key_file = "{conf / "tts-api-key"}"\n'
        "[llm]\n"
        'api_key_file = "~/config/aivoicecontrol/llm-api-key"\n'
        'other = "/elsewhere/aivoicecontrol/file"\n'
    )
    (old(folders, "state") / "actions.jsonl").write_text("{}\n")
    (old(folders, "data") / "voice").mkdir()
    old(folders, "cache")
    moved = appdirs.migrate()
    assert [new for _, new in moved] == [
        appdirs.config_dir(),
        appdirs.state_dir(),
        appdirs.data_dir(),
        appdirs.cache_dir(),
    ]
    assert not any(
        (folders / name / "aivoicecontrol").exists() for name in ("config", "state", "data", "cache")
    )
    assert (appdirs.config_dir() / "macros.toml").read_text() == "[[macro]]\n"
    assert (appdirs.state_dir() / "actions.jsonl").exists()
    assert (appdirs.data_dir() / "voice").is_dir()
    text = (appdirs.config_dir() / "config.toml").read_text()
    assert f'api_key_file = "{appdirs.config_dir() / "tts-api-key"}"' in text
    assert 'api_key_file = "~/config/orapheo/llm-api-key"' in text
    assert '"/elsewhere/aivoicecontrol/file"' in text  # not one of its folders
    assert appdirs.migrate() == []  # once only


def test_a_folder_already_there_is_never_replaced(folders):
    (old(folders, "state") / "tasks.json").write_text("old")
    appdirs.state_dir().mkdir(parents=True)
    (appdirs.state_dir() / "tasks.json").write_text("new")
    assert appdirs.migrate() == []
    assert (appdirs.state_dir() / "tasks.json").read_text() == "new"
    assert (folders / "state" / "aivoicecontrol" / "tasks.json").read_text() == "old"


def test_paths_rewritten_when_an_installer_moved_the_configuration(folders):
    """install.sh / install.ps1 move the configuration folder themselves (they write in it
    before the first start): its paths are rewritten at the start all the same."""
    appdirs.config_dir().mkdir(parents=True)
    old_key = folders / "config" / "aivoicecontrol" / "tts-api-key"
    (appdirs.config_dir() / "config.toml").write_text(f'api_key_file = "{old_key}"\n')
    appdirs.migrate()
    assert (appdirs.config_dir() / "config.toml").read_text() == (
        f'api_key_file = "{appdirs.config_dir() / "tts-api-key"}"\n'
    )


def test_old_key_variables_still_read(monkeypatch):
    from orapheo.config import LlmConfig, resolve_llm_api_key

    monkeypatch.delenv("ORAPHEO_LLM_API_KEY", raising=False)
    monkeypatch.setenv("AIVC_LLM_API_KEY", " old-key ")
    assert resolve_llm_api_key(LlmConfig()) == "old-key"
    monkeypatch.setenv("ORAPHEO_LLM_API_KEY", "new-key")
    assert resolve_llm_api_key(LlmConfig()) == "new-key"


def test_one_folder_for_all_but_the_running_instance(tmp_path, monkeypatch):
    """A trial (scripts/try_wizard.py): the desktop's own XDG folders are not moved."""
    monkeypatch.setenv("ORAPHEO_HOME", str(tmp_path / "trial"))
    assert appdirs.config_dir() == tmp_path / "trial" / "config" / "orapheo"
    assert appdirs.state_dir() == tmp_path / "trial" / "state" / "orapheo"
    assert appdirs.runtime_dir() == tmp_path / "run" / "orapheo"
