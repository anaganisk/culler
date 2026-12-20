"""Getting the model from Hugging Face. This is the only module in Culler that connects to
the internet, and only after the user has agreed (the caller asks; this never does).

The file is written to `<final>.part`, checked against the pinned size and sha256, then moved
into place with `os.replace`. A dropped or stopped download keeps its `.part`, and the next
call goes on from there.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import os
import re
import shutil
import socket
import ssl
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

from culler import __version__
from culler.ai.models import (
    CERTIFICATE_MESSAGE,
    CHECKSUM_MESSAGE,
    CHUNK,
    DISK_FULL_MESSAGE,
    DROPPED_MESSAGE,
    HTTP_MESSAGE,
    OFFLINE_MESSAGE,
    STOPPED_MESSAGE,
    ChecksumMismatch,
    DiskFull,
    DownloadError,
    DownloadStopped,
    ModelSpec,
    Offline,
    model_path,
    models_dir,
    part_path,
    remember_verified,
    status,
    writer_lock,
)

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SPARE = 16 * 1024 * 1024
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")


def check_url(url: str) -> None:
    """`https://` only. Plain `http://` is allowed only to this computer (for the tests)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme == "https" and host:
        return
    if parts.scheme == "http" and host in _LOCAL_HOSTS:
        return
    raise DownloadError(f"refused a redirect to {parts.scheme}://{host}")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_part(path: Path, mode: str) -> IO[bytes]:
    return path.open(mode)  # "ab" to go on, "wb" to start again


def _first_line(exc: BaseException) -> str:
    return (str(exc).splitlines() or [type(exc).__name__])[0]


def _size_message(n: int, expected: int) -> str:
    return f"the server sent a file of {n} bytes, Culler expects {expected}"


def _hash_prefix(path: Path, digest: Any) -> None:
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            digest.update(chunk)


def _disk_full(spec: ModelSpec, home: Path, needed: int) -> DiskFull:
    return DiskFull(DISK_FULL_MESSAGE.format(mb=f"{needed / 1e6:.0f}", folder=models_dir(home)))


def download(
    spec: ModelSpec,
    home: Path,
    *,
    stop: threading.Event,
    progress: Callable[[int, int], None],
    opener: Callable[..., Any] | None = None,
    timeout: float = 30.0,
    chunk: int = 256 * 1024,
) -> Path:
    """Download `spec` into `models_dir(home)`, resuming a `.part` if there is one. The caller
    has already got the user's consent."""
    check_url(spec.url)
    final = model_path(home, spec)
    with writer_lock(home):
        models_dir(home).mkdir(parents=True, exist_ok=True)
        if status(home, spec).state == "ready":
            return final
        open_url = opener if opener is not None else _default_opener()
        for attempt in range(2):
            if _fetch(spec, home, open_url, stop, progress, timeout, chunk, attempt == 0):
                return final
        raise DownloadError(HTTP_MESSAGE.format(code=416))  # pragma: no cover


def _default_opener() -> Callable[..., Any]:
    return urllib.request.build_opener(_CheckedRedirects).open


def _fetch(
    spec: ModelSpec,
    home: Path,
    open_url: Callable[..., Any],
    stop: threading.Event,
    progress: Callable[[int, int], None],
    timeout: float,
    chunk: int,
    may_restart: bool,
) -> bool:
    """One attempt. True when the file is in place; False when the `.part` was thrown away
    and the caller should ask again from zero (only if `may_restart`)."""
    part = part_path(home, spec)
    final = model_path(home, spec)
    partial = part.stat().st_size if part.exists() else 0
    if partial > spec.size:
        part.unlink()
        partial = 0
    needed = spec.size - partial + _SPARE
    if shutil.disk_usage(models_dir(home)).free < needed:
        raise _disk_full(spec, home, needed)

    headers = {"User-Agent": f"culler/{__version__}"}
    if partial > 0:
        headers["Range"] = f"bytes={partial}-"
    request = urllib.request.Request(spec.url, headers=headers)
    try:
        response = open_url(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 416 and partial > 0 and may_restart:
            part.unlink()
            return False
        raise DownloadError(HTTP_MESSAGE.format(code=exc.code)) from exc
    except urllib.error.URLError as exc:
        raise _map_connect_error(exc.reason, exc) from exc
    except ssl.SSLCertVerificationError as exc:
        raise DownloadError(CERTIFICATE_MESSAGE) from exc
    except (TimeoutError, ConnectionError, socket.gaierror) as exc:
        raise Offline(OFFLINE_MESSAGE) from exc
    except http.client.HTTPException as exc:  # a garbage reply, or the server hung up
        raise Offline(OFFLINE_MESSAGE) from exc
    except OSError as exc:  # e.g. a non-certificate ssl.SSLError
        raise DownloadError(_first_line(exc)) from exc

    with response:
        code = response.status
        digest = hashlib.sha256()
        if code == 206:
            match = _CONTENT_RANGE.fullmatch(response.headers.get("Content-Range", "").strip())
            if match is None or int(match.group(3)) != spec.size:
                total = int(match.group(3)) if match else -1
                _discard(part)
                raise DownloadError(_size_message(total, spec.size))
            if int(match.group(1)) != partial:
                _discard(part)
                if may_restart:
                    return False
                raise DownloadError(HTTP_MESSAGE.format(code=code))
            _hash_prefix(part, digest)
            mode, done = "ab", partial
        elif code == 200:
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    n = int(length)
                except ValueError:
                    raise DownloadError(HTTP_MESSAGE.format(code=code)) from None
                if n != spec.size:
                    _discard(part)
                    raise DownloadError(_size_message(n, spec.size))
            mode, done = "wb", 0
        else:
            raise DownloadError(HTTP_MESSAGE.format(code=code))

        try:
            with _open_part(part, mode) as fh:
                while done < spec.size:
                    if stop.is_set():
                        raise DownloadStopped(STOPPED_MESSAGE.format(done=done / 1e6))
                    try:
                        data = response.read(min(chunk, spec.size - done))
                    except (
                        http.client.HTTPException,  # incl. IncompleteRead, a bad chunk header
                        ConnectionError,
                        TimeoutError,
                        ssl.SSLError,
                        ValueError,  # a chunk size that isn't a number
                    ):
                        data = b""
                    if not data:
                        raise DownloadError(
                            DROPPED_MESSAGE.format(done=done / 1e6, size=spec.size / 1e6)
                        )
                    fh.write(data)
                    digest.update(data)
                    done += len(data)
                    progress(done, spec.size)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise _disk_full(spec, home, spec.size - done + _SPARE) from exc
            raise DownloadError(_first_line(exc)) from exc

    if digest.hexdigest() != spec.sha256:
        _discard(part)
        raise ChecksumMismatch(CHECKSUM_MESSAGE)
    part.replace(final)  # os.replace; the .part is closed by now (Windows)
    remember_verified(final)
    return True


def _discard(part: Path) -> None:
    with suppress(OSError):
        part.unlink()


def _map_connect_error(reason: object, exc: BaseException) -> DownloadError:
    if isinstance(reason, ssl.SSLCertVerificationError):
        return DownloadError(CERTIFICATE_MESSAGE)
    if isinstance(reason, OSError | TimeoutError):  # incl. gaierror, ConnectionError
        return Offline(OFFLINE_MESSAGE)
    return DownloadError(_first_line(exc))
