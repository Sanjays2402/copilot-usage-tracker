import platformdirs
import pytest


@pytest.fixture(autouse=True)
def isolated_app_dirs(monkeypatch, tmp_path):
    """Keep every test away from the user's real settings, on every system.

    Setting XDG_* variables isn't enough: Windows ignores them.
    """
    monkeypatch.setattr(platformdirs, "user_config_dir", lambda *_: str(tmp_path / "config"))
    monkeypatch.setattr(platformdirs, "user_data_dir", lambda *_: str(tmp_path / "data"))
