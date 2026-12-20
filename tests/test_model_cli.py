"""`culler model`: status, download, install and remove."""

from __future__ import annotations

import hashlib
import io
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from culler import instance
from culler.ai import models
from culler.ai.models import (
    DINOV2_SMALL,
    ChecksumMismatch,
    DiskFull,
    DownloadError,
    DownloadStopped,
    ModelBusy,
    ModelSpec,
    Offline,
    model_path,
    part_path,
)
from culler.cli import main
from tests.model_server import serve_bytes
from tests.test_instance import _hold, _stop

PAYLOAD = np.random.default_rng(5).bytes(300_000)
ASK = [
    "DINOv2-small, 89 MB, from Hugging Face, onnx-community/dinov2-small (Apache-2.0).",
    "Culler connects to the internet only for this download.",
]
PROMPT = "Download it? [y/N] "


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "Culler Höme"
    monkeypatch.setenv("CULLER_HOME", str(folder))
    return folder


def small_spec(**changes: Any) -> ModelSpec:
    fields: dict[str, Any] = {
        "size": len(PAYLOAD),
        "sha256": hashlib.sha256(PAYLOAD).hexdigest(),
    }
    fields.update(changes)
    return replace(DINOV2_SMALL, **fields)


class Calls:
    def __init__(self, action: Callable[..., Path] | None = None) -> None:
        self.n = 0
        self.action = action

    def __call__(self, spec: ModelSpec, home: Path, **kwargs: Any) -> Path:
        self.n += 1
        if self.action is not None:
            return self.action(spec, home, **kwargs)
        return model_path(home, spec)


def run_download(
    monkeypatch: pytest.MonkeyPatch,
    stdin: io.StringIO,
    downloader: Callable[..., Path],
    *flags: str,
) -> int:
    import argparse

    from culler.cli import build_parser
    from culler.model_cli import run

    ns: argparse.Namespace = build_parser().parse_args(["model", "download", *flags])
    return run(ns, stdin=stdin, downloader=downloader)


def test_model_download_asks_first(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = Calls()
    assert run_download(monkeypatch, Tty("n\n"), calls) == 1
    out = capsys.readouterr().out
    assert calls.n == 0
    assert out.splitlines()[:2] == ASK
    assert out.endswith(PROMPT)
    assert "89 MB" in out and "Apache-2.0" in out


@pytest.mark.parametrize(("answer", "flags"), [("y\n", ()), ("YES\n", ()), ("", ("--yes",))])
def test_model_download_yes_and_y(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str,
    flags: tuple[str, ...],
) -> None:
    calls = Calls()
    assert run_download(monkeypatch, Tty(answer), calls, *flags) == 0
    assert calls.n == 1
    assert "Downloaded DINOv2-small, checksum ok." in capsys.readouterr().out


class Interrupted(Tty):
    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self.error = error

    def readline(self, size: int | None = -1) -> str:  # type: ignore[override]
        raise self.error


@pytest.mark.parametrize("error", [KeyboardInterrupt(), EOFError()])
def test_model_download_ctrl_c_or_eof_at_the_prompt(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
) -> None:
    calls = Calls()
    assert run_download(monkeypatch, Interrupted(error), calls) == 1
    assert calls.n == 0
    assert "Traceback" not in capsys.readouterr().err


def test_model_download_reads_stdin_at_call_time(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from culler.cli import build_parser
    from culler.model_cli import run

    monkeypatch.setattr("sys.stdin", Tty("y\n"))
    calls = Calls()
    ns: argparse.Namespace = build_parser().parse_args(["model", "download"])
    assert run(ns, downloader=calls) == 0
    assert calls.n == 1


def test_model_download_blank_answer_is_no(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = Calls()
    assert run_download(monkeypatch, Tty("\n"), calls) == 1
    assert calls.n == 0


def test_model_download_without_a_terminal_needs_yes(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = Calls()
    assert run_download(monkeypatch, io.StringIO("y\n"), calls) == 2
    captured = capsys.readouterr()
    assert calls.n == 0
    assert "Add --yes to download without asking." in captured.out + captured.err


def test_model_download_when_already_there(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = small_spec()
    monkeypatch.setattr(models, "DEFAULT", spec)
    path = model_path(home, spec)
    path.parent.mkdir(parents=True)
    path.write_bytes(PAYLOAD)
    calls = Calls()
    assert run_download(monkeypatch, io.StringIO(""), calls) == 0
    assert calls.n == 0
    assert "DINOv2-small is already downloaded, checksum ok." in capsys.readouterr().out


def test_model_download_end_to_end(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with serve_bytes(PAYLOAD) as server:
        spec = small_spec(url=server.url)
        monkeypatch.setattr(models, "DEFAULT", spec)
        assert main(["model", "download", "--yes"]) == 0
        captured = capsys.readouterr()
        assert "Downloaded DINOv2-small, checksum ok." in captured.out
        assert "Downloading… " in captured.err
        assert model_path(home, spec).read_bytes() == PAYLOAD
        assert main(["model", "status"]) == 0
        assert f"DINOv2-small, {models.mb(spec.size)}, checksum ok" in capsys.readouterr().out


def test_model_download_ctrl_c_keeps_the_part(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(spec: ModelSpec, home: Path, **kwargs: Any) -> Path:
        part = part_path(home, spec)
        part.parent.mkdir(parents=True)
        part.write_bytes(b"x" * 1_500_000)
        kwargs["progress"](1_500_000, spec.size)
        raise KeyboardInterrupt

    assert run_download(monkeypatch, Tty("y\n"), Calls(interrupt)) == 1
    assert "Stopped. Download again to go on from 1.5 MB." in capsys.readouterr().err
    assert part_path(home, models.DEFAULT).read_bytes() == b"x" * 1_500_000


@pytest.mark.parametrize(
    "error",
    [
        Offline(models.OFFLINE_MESSAGE),
        DiskFull("Not enough space for the model. Free up 90 MB in x and try again."),
        ChecksumMismatch(models.CHECKSUM_MESSAGE),
        DownloadStopped("Stopped. Download again to go on from 2.0 MB."),
        ModelBusy(models.BUSY_MESSAGE),
        DownloadError("Hugging Face answered 503. Try again later."),
    ],
)
def test_model_errors_exit_1(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: DownloadError,
) -> None:
    def fail(spec: ModelSpec, home: Path, **kwargs: Any) -> Path:
        raise error

    assert run_download(monkeypatch, io.StringIO(""), Calls(fail), "--yes") == 1
    captured = capsys.readouterr()
    assert str(error) in captured.err
    assert "Traceback" not in captured.err


def test_model_download_sets_stop_for_the_downloader(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[threading.Event] = []

    def take(spec: ModelSpec, home: Path, **kwargs: Any) -> Path:
        seen.append(kwargs["stop"])
        return model_path(home, spec)

    assert run_download(monkeypatch, io.StringIO(""), Calls(take), "--yes") == 0
    assert len(seen) == 1 and not seen[0].is_set()


def test_model_status_lines(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = small_spec()
    monkeypatch.setattr(models, "DEFAULT", spec)
    path = model_path(home, spec)
    tail = [
        f"File         {path}",
        "Source       Hugging Face, onnx-community/dinov2-small",
        "Licence      Apache-2.0 (Meta's DINOv2-small, converted to ONNX by onnx-community)",
    ]
    size = models.mb(spec.size)

    assert main(["model", "status"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"Model        DINOv2-small, {size}, not downloaded",
        *tail,
    ]

    part_path(home, spec).parent.mkdir(parents=True)
    part_path(home, spec).write_bytes(b"x" * 45_100)
    assert main(["model", "status"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == (
        f"Model        DINOv2-small, {size}, not downloaded (0.0 MB downloaded so far)"
    )

    path.write_bytes(PAYLOAD)
    assert main(["model", "status"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == (
        f"Model        DINOv2-small, {size}, checksum ok"
    )

    path.write_bytes(PAYLOAD[:-1] + b"?")
    assert main(["model", "status"]) == 1
    assert capsys.readouterr().out.splitlines()[0] == (
        f"Model        DINOv2-small, {size}, damaged: the file is damaged (checksum doesn't match)"
    )


def test_model_status_shows_the_part_size_in_mb(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    part_path(home).parent.mkdir(parents=True)
    part_path(home).write_bytes(b"x" * 45_100_000)
    assert main(["model", "status"]) == 0
    assert (
        "Model        DINOv2-small, 89 MB, not downloaded (45.1 MB downloaded so far)"
        in capsys.readouterr().out
    )


def test_model_install_and_remove(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = small_spec()
    monkeypatch.setattr(models, "DEFAULT", spec)
    src = tmp_path / "Modèle ü" / "model copy.onnx"
    src.parent.mkdir()
    src.write_bytes(PAYLOAD)

    assert main(["model", "install", str(src)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"Installed DINOv2-small from {src}, checksum ok."
    ]
    assert src.read_bytes() == PAYLOAD and model_path(home, spec).read_bytes() == PAYLOAD

    assert main(["model", "remove"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"Removed DINOv2-small ({models.mb(spec.size)})."
    ]
    assert not model_path(home, spec).exists()
    assert main(["model", "remove"]) == 0
    assert capsys.readouterr().out.splitlines() == ["DINOv2-small isn't downloaded."]


def test_model_install_wrong_file_exits_1(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "other.onnx"
    src.write_bytes(b"not the model")
    assert main(["model", "install", str(src)]) == 1
    err = capsys.readouterr().err
    assert "Nothing was installed." in err and "Traceback" not in err
    assert main(["model", "install", str(tmp_path / "missing.onnx")]) == 1
    assert "Traceback" not in capsys.readouterr().err


def test_model_bare_oserror_prints_one_line(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object, **_kwargs: object) -> int:
        raise PermissionError("[WinError 5] Access is denied\nsecond line")

    monkeypatch.setattr(models, "remove", boom)
    assert main(["model", "remove"]) == 1
    err = capsys.readouterr().err
    assert err.strip() == "[WinError 5] Access is denied"

    def boom_install(*_args: object, **_kwargs: object) -> Path:
        raise OSError("disk went away")

    monkeypatch.setattr(models, "install_file", boom_install)
    assert main(["model", "install", "x.onnx"]) == 1
    assert capsys.readouterr().err.strip() == "disk went away"


def test_model_commands_need_no_lock_or_catalog(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.mkdir(parents=True)
    real_acquire = instance.acquire

    def guard(folder: Path) -> instance.Handle:
        if folder == home:
            pytest.fail("culler model took the instance lock")
        return real_acquire(folder)

    def refuse(*_args: object, **_kwargs: object) -> None:
        pytest.fail("culler model opened the catalog")

    proc = _hold(home)
    try:
        monkeypatch.setattr("culler.instance.acquire", guard)
        monkeypatch.setattr("culler.catalog.db.Catalog.__init__", refuse)
        assert main(["model", "status"]) == 0
        assert main(["model", "remove"]) == 0
    finally:
        _stop(proc)


def test_model_status_creates_nothing(home: Path) -> None:
    assert main(["model", "status"]) == 0
    assert not home.exists()


def test_model_needs_an_action() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["model"])
    assert exc.value.code == 2
