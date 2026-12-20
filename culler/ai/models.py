"""The model that finds lookalikes: a pinned registry entry, what is on disk, and the offline
install and remove. Downloading lives in `culler/ai/download.py`; this module never touches the
network, so the CLI and the server can import it freely.

Files go only under `models_dir(home)`. The final file is `{id}-{sha256[:8]}.onnx`, and while
it is being written `<final>.part`.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from culler import instance

CHUNK: Final = 1024 * 1024

# What the user reads. Plain words: never "AI" or "delete".
BUSY_MESSAGE: Final = "Culler is already getting or removing the model. Wait for it to finish."
OFFLINE_MESSAGE: Final = "Culler couldn't reach Hugging Face. Check the connection and try again."
CERTIFICATE_MESSAGE: Final = (
    "Culler couldn't check Hugging Face's certificate, so it stopped. "
    "Check the computer's date and network."
)
HTTP_MESSAGE: Final = "Hugging Face answered {code}. Try again later."
DISK_FULL_MESSAGE: Final = (
    "Not enough space for the model. Free up {mb} MB in {folder} and try again."
)
CHECKSUM_MESSAGE: Final = (
    "The download was damaged (checksum doesn't match), so Culler threw it away. Try again."
)
STOPPED_MESSAGE: Final = "Stopped. Download again to go on from {done:.1f} MB."
DROPPED_MESSAGE: Final = (
    "the connection dropped at {done:.1f} of {size:.1f} MB. Try again to go on from there."
)
WRONG_SIZE_MESSAGE: Final = (
    "{name} isn't {model}: it is {n} bytes, not {size}. Nothing was installed."
)
WRONG_SUM_MESSAGE: Final = (
    "{name} isn't {model}: its checksum doesn't match. Nothing was installed."
)
STATUS_WRONG_SIZE: Final = "the file is the wrong size"
STATUS_DAMAGED: Final = "the file is damaged (checksum doesn't match)"


class DownloadError(Exception):
    """Something went wrong getting the model. The message is plain words for the user."""


class Offline(DownloadError):
    pass


class DiskFull(DownloadError):
    pass


class ChecksumMismatch(DownloadError):
    pass


class DownloadStopped(DownloadError):
    pass


class ModelBusy(DownloadError):
    pass


@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    url: str
    size: int
    sha256: str
    source: str
    licence: str
    licence_note: str

    @property
    def file_name(self) -> str:
        return f"{self.id}-{self.sha256[:8]}.onnx"


_COMMIT: Final = "8b1f705a3a7f6f062f6bdd21986c1583d3ef105d"

DINOV2_SMALL: Final = ModelSpec(
    id="dinov2-small",
    name="DINOv2-small",
    url=f"https://huggingface.co/onnx-community/dinov2-small/resolve/{_COMMIT}/onnx/model.onnx",
    size=88_532_934,
    sha256="f22797eabf810a75e41de68d378541ebea372122b25c4ce3ef25ff618250c20a",
    source="Hugging Face, onnx-community/dinov2-small",
    licence="Apache-2.0",
    licence_note="Meta's DINOv2-small (Apache-2.0), converted to ONNX by onnx-community",
)
DEFAULT: Final = DINOV2_SMALL
REGISTRY: Final[dict[str, ModelSpec]] = {DINOV2_SMALL.id: DINOV2_SMALL}

ModelState = Literal["not_downloaded", "ready", "broken"]


@dataclass(frozen=True)
class ModelStatus:
    state: ModelState
    path: Path
    size: int | None
    partial: int
    error: str | None


def mb(n: int) -> str:
    return f"{n / 1e6:.0f} MB"


def models_dir(home: Path) -> Path:
    return home / "models"


def model_path(home: Path, spec: ModelSpec = DEFAULT) -> Path:
    return models_dir(home) / spec.file_name


def part_path(home: Path, spec: ModelSpec = DEFAULT) -> Path:
    final = model_path(home, spec)
    return final.with_name(final.name + ".part")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


# Files already checked, so a status poll doesn't hash 88 MB each time.
_verified: set[tuple[Path, int, int]] = set()
_verified_lock = threading.Lock()


def remember_verified(path: Path) -> None:
    """Record `path` (as it is now) as checked, so `status` doesn't hash it again."""
    st = path.stat()
    with _verified_lock:
        _verified.add((path, st.st_size, st.st_mtime_ns))


def status(home: Path, spec: ModelSpec = DEFAULT, *, fresh: bool = False) -> ModelStatus:
    path = model_path(home, spec)
    try:
        partial = part_path(home, spec).stat().st_size
    except OSError:
        partial = 0
    try:
        st = path.stat()
    except FileNotFoundError:
        return ModelStatus("not_downloaded", path, None, partial, None)
    except OSError as exc:
        return ModelStatus("broken", path, None, partial, _first_line(exc))
    if st.st_size != spec.size:
        return ModelStatus("broken", path, st.st_size, partial, STATUS_WRONG_SIZE)
    key = (path, st.st_size, st.st_mtime_ns)
    with _verified_lock:
        known = key in _verified and not fresh
    if not known:
        try:
            ok = _sha256_file(path) == spec.sha256
        except OSError as exc:
            return ModelStatus("broken", path, st.st_size, partial, _first_line(exc))
        if not ok:
            with _verified_lock:
                _verified.discard(key)
            return ModelStatus("broken", path, st.st_size, partial, STATUS_DAMAGED)
        with _verified_lock:
            _verified.add(key)
    return ModelStatus("ready", path, st.st_size, partial, None)


def _first_line(exc: BaseException) -> str:
    return (str(exc).splitlines() or [type(exc).__name__])[0]


_active: set[Path] = set()
_active_lock = threading.Lock()


def writer_lock(home: Path) -> AbstractContextManager[None]:
    """Only one of download, install and remove at a time, across threads and processes."""
    return _writer_lock(home)


@contextmanager
def _writer_lock(home: Path) -> Iterator[None]:
    folder = models_dir(home)
    key = folder.absolute()
    with _active_lock:  # the file lock is re-entrant inside one process
        if key in _active:
            raise ModelBusy(BUSY_MESSAGE)
        _active.add(key)
    try:
        try:
            handle = instance.acquire(folder / ".lock")
        except instance.AlreadyRunning as exc:
            raise ModelBusy(BUSY_MESSAGE) from exc
        try:
            yield
        finally:
            instance.release(handle)
    finally:
        with _active_lock:
            _active.discard(key)


def _mismatch(src: Path, spec: ModelSpec, size: int | None) -> ChecksumMismatch:
    if size is not None:
        text = WRONG_SIZE_MESSAGE.format(name=src.name, model=spec.name, n=size, size=spec.size)
    else:
        text = WRONG_SUM_MESSAGE.format(name=src.name, model=spec.name)
    return ChecksumMismatch(text)


def install_file(
    src: Path,
    home: Path,
    spec: ModelSpec = DEFAULT,
    *,
    progress: Callable[[int, int], None] | None = None,
    stop: threading.Event | None = None,
) -> Path:
    """Copy a model file the user already has into place, after checking its size and checksum.
    `src` is only read."""
    try:
        size = src.stat().st_size
    except OSError as exc:
        raise DownloadError(_first_line(exc)) from exc
    if size != spec.size:
        raise _mismatch(src, spec, size)
    final = model_path(home, spec)
    part = part_path(home, spec)
    with _writer_lock(home):
        models_dir(home).mkdir(parents=True, exist_ok=True)
        if src.resolve() == final.resolve():
            try:
                ok = _sha256_file(src) == spec.sha256
            except OSError as exc:
                raise DownloadError(_first_line(exc)) from exc
            if not ok:
                raise _mismatch(src, spec, None)
            remember_verified(final)
            return final
        digest = hashlib.sha256()
        done = 0
        try:
            with src.open("rb") as fin, part.open("wb") as fout:
                while chunk := fin.read(CHUNK):
                    if stop is not None and stop.is_set():
                        raise DownloadStopped("Stopped. Nothing was installed.")
                    fout.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, spec.size)
                fout.flush()
                os.fsync(fout.fileno())
            if digest.hexdigest() != spec.sha256:
                raise _mismatch(src, spec, None)
            part.replace(final)
        except BaseException as exc:
            with suppress(OSError):
                part.unlink()
            if isinstance(exc, OSError):
                if exc.errno == errno.ENOSPC:
                    raise DiskFull(
                        DISK_FULL_MESSAGE.format(
                            mb=f"{spec.size / 1e6:.0f}", folder=models_dir(home)
                        )
                    ) from exc
                raise DownloadError(_first_line(exc)) from exc
            raise
        remember_verified(final)
        return final


def _size(path: Path) -> int:
    total = 0
    if path.is_symlink() or path.is_file():
        with suppress(OSError):
            return path.lstat().st_size
        return 0
    for sub in path.rglob("*"):
        with suppress(OSError):
            if not sub.is_symlink() and sub.is_file():
                total += sub.stat().st_size
    return total


def remove(home: Path, spec: ModelSpec = DEFAULT) -> int:
    """Remove the model, its partial download and the Core ML cache. Returns bytes freed."""
    freed = 0
    with _writer_lock(home):
        for path in (model_path(home, spec), part_path(home, spec)):
            if path.is_file() or path.is_symlink():
                freed += _size(path)
                path.unlink()
        cache = home / "ai" / "coreml-cache"
        if cache.is_symlink():
            cache.unlink()
        elif cache.is_dir():
            freed += _size(cache)
            shutil.rmtree(cache, ignore_errors=True)
    return freed
