import os

import pytest

from podcast.cli import main
from podcast.config import DEFAULT_DATA_DIR, ConfigError, load_config, load_secrets, resolve_data_dir

MINIMAL = "topics: [{name: T, keywords: [x]}]\n"
NAMES = ("PODCAST_TEST_A", "PODCAST_TEST_B", "PODCAST_TEST_C", "PODCAST_TEST_D", "NOTEBOOKLM_HOME")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """load_config writes secrets into os.environ; register the names so monkeypatch restores them afterwards."""
    for name in NAMES:
        monkeypatch.setenv(name, "placeholder")
        monkeypatch.delenv(name)


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "podcast"
    d.mkdir()
    (d / "config.yaml").write_text(MINIMAL)
    return d


def test_secrets_yaml_beats_environment_which_beats_dotenv(data, monkeypatch):
    (data / ".env").write_text("PODCAST_TEST_A=from-dotenv\nPODCAST_TEST_B=from-dotenv\nPODCAST_TEST_C=from-dotenv\n")
    (data / "secrets.yaml").write_text('podcast_test_a: "from-secrets"\n')  # names are case-insensitive
    (data / "secrets.yaml").chmod(0o600)
    monkeypatch.setenv("PODCAST_TEST_A", "from-env")
    monkeypatch.setenv("PODCAST_TEST_B", "from-env")
    load_config(data)
    assert os.environ["PODCAST_TEST_A"] == "from-secrets"
    assert os.environ["PODCAST_TEST_B"] == "from-env"
    assert os.environ["PODCAST_TEST_C"] == "from-dotenv"


@pytest.mark.parametrize("value", ["0123", "12345", "yes", "1.5", "[a, b]"])
def test_secrets_must_be_quoted_text(data, value):
    (data / "secrets.yaml").write_text(f"PODCAST_TEST_D: {value}\n")
    with pytest.raises(ConfigError, match="PODCAST_TEST_D.*quotes"):
        load_config(data)


def test_quoted_values_are_kept_exactly(tmp_path):
    p = tmp_path / "secrets.yaml"
    p.write_text('A: "0123"\nb: \'yes\'\n')
    p.chmod(0o600)
    assert load_secrets(p) == {"A": "0123", "B": "yes"}


def test_empty_or_missing_secrets_file(tmp_path):
    assert load_secrets(tmp_path / "nope.yaml") == {}
    (tmp_path / "secrets.yaml").write_text("# nothing yet\n")
    assert load_secrets(tmp_path / "secrets.yaml") == {}


def test_secrets_readable_by_others_are_warned_about(tmp_path, caplog):
    p = tmp_path / "secrets.yaml"
    p.write_text('A: "x"\n')
    p.chmod(0o644)
    load_secrets(p)
    assert "chmod 600" in caplog.text


def test_missing_config_is_an_error_and_creates_nothing(tmp_path):
    target = tmp_path / "typo"
    with pytest.raises(ConfigError, match="config.yaml"):
        load_config(target)
    assert not target.exists()


def test_data_dir_key_in_config_is_rejected(data):
    (data / "config.yaml").write_text("data_dir: /elsewhere\n" + MINIMAL)
    with pytest.raises(ConfigError, match="data_dir"):
        load_config(data)


def test_data_dir_is_the_config_folder_and_relative_to_the_current_folder(data, monkeypatch):
    monkeypatch.chdir(data.parent)
    assert load_config("podcast").data_dir == data
    assert resolve_data_dir(None) == DEFAULT_DATA_DIR


def test_cli_reports_config_errors(tmp_path):
    with pytest.raises(SystemExit, match="configuration error"):
        main(["--data-dir", str(tmp_path / "missing"), "screen"])


def test_notebooklm_folder_in_the_data_dir_becomes_the_login_folder(data):
    load_config(data)
    assert "NOTEBOOKLM_HOME" not in os.environ  # no folder: the library's ~/.notebooklm
    (data / "notebooklm").mkdir()
    load_config(data)
    assert os.environ["NOTEBOOKLM_HOME"] == str(data / "notebooklm")


def test_explicit_notebooklm_home_wins_over_the_data_dir_folder(data, monkeypatch):
    (data / "notebooklm").mkdir()
    monkeypatch.setenv("NOTEBOOKLM_HOME", "/explicit")
    load_config(data)
    assert os.environ["NOTEBOOKLM_HOME"] == "/explicit"
