from __future__ import annotations

from pathlib import Path, PureWindowsPath

from culler.paths import catalog_path, data_dir


def test_culler_home_wins() -> None:
    env = {"CULLER_HOME": "/tmp/x", "HOME": "/home/me"}
    assert data_dir(env, "linux") == Path("/tmp/x")
    assert catalog_path(env, "darwin") == Path("/tmp/x/catalog.sqlite")


def test_macos() -> None:
    assert data_dir({"HOME": "/Users/me"}, "darwin") == Path(
        "/Users/me/Library/Application Support/Culler"
    )


def test_linux_default_and_xdg() -> None:
    assert data_dir({"HOME": "/home/me"}, "linux") == Path("/home/me/.local/share/culler")
    env = {"HOME": "/home/me", "XDG_DATA_HOME": "/data"}
    assert data_dir(env, "linux") == Path("/data/culler")


def test_windows_localappdata() -> None:
    env = {"LOCALAPPDATA": r"C:\Users\Me\AppData\Local", "USERPROFILE": r"C:\Users\Me"}
    got = data_dir(env, "win32")
    assert PureWindowsPath(str(got)).parts[-1] == "Culler"
    assert "AppData" in str(got)


def test_tests_use_temp_home() -> None:
    """The autouse fixture points CULLER_HOME at a temp folder."""
    import tempfile

    assert data_dir().resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
