import pytest


@pytest.fixture(autouse=True)
def _no_real_user_data(monkeypatch, tmp_path):
    """Backends built from the default config must not read or overwrite the
    user's live memory or agent logs."""
    monkeypatch.setenv("LOOKOUT_LIVE_MEMORY", "0")
    monkeypatch.setenv("LOOKOUT_AGENT_LOGS", "0")
    import lookout.live.memory as memory
    monkeypatch.setattr(memory, "MEMORY_FILE", tmp_path / "live-memory.json")
    import lookout.live.prefs as prefs
    monkeypatch.setattr(prefs, "FILE", tmp_path / "about-me.txt")


@pytest.fixture(autouse=True)
def _wake_word_off(monkeypatch, tmp_path):
    """The wake word is off unless a test turns it on; never read the user's switch."""
    import lookout.live.wake as wake
    (tmp_path / "wake-off").touch()
    monkeypatch.setattr(wake, "WAKE_OFF", tmp_path / "wake-off")
    monkeypatch.setattr(wake, "WAKE_IDLE", tmp_path / "wake-idle-seconds")
    monkeypatch.setattr(wake, "WAKE_WORD", tmp_path / "wake-word")


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    """Never the settings of whoever runs the tests: someone who speaks English and Chinese, with notes and a second Mac."""
    import lookout.config as config
    monkeypatch.setattr(config, "CONFIG_PATHS", [])
    monkeypatch.setattr(config, "_current", config.Config(
        languages=["English", "Chinese"], machines={"studio": "studio"}, notes_command=["notes", "--"]).fill_in())
