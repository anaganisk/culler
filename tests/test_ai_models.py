from __future__ import annotations

import errno
import hashlib
import os
import re
import socket
import threading
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from culler.ai import models
from culler.ai.models import (
    DEFAULT,
    DINOV2_SMALL,
    REGISTRY,
    ChecksumMismatch,
    ModelBusy,
    ModelSpec,
    install_file,
    model_path,
    models_dir,
    part_path,
    remove,
    status,
    writer_lock,
)

DATA = np.random.default_rng(1).bytes(3000)


def small_spec(data: bytes = DATA) -> ModelSpec:
    return replace(DINOV2_SMALL, size=len(data), sha256=hashlib.sha256(data).hexdigest())


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "Culler Höme"


def test_network_guard_refuses_outside_hosts() -> None:
    with pytest.raises(pytest.fail.Exception):
        socket.create_connection(("192.0.2.1", 80))
    with pytest.raises(pytest.fail.Exception):
        socket.getaddrinfo("example.com", 443)
    assert socket.getaddrinfo("localhost", 80)
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        with socket.create_connection(srv.getsockname()):
            pass


def test_registry_pins_dinov2_small() -> None:
    s = DINOV2_SMALL
    assert DEFAULT is s and {"dinov2-small": s} == REGISTRY
    assert (s.id, s.name, s.size) == ("dinov2-small", "DINOv2-small", 88_532_934)
    assert s.sha256 == "f22797eabf810a75e41de68d378541ebea372122b25c4ce3ef25ff618250c20a"
    assert s.file_name == "dinov2-small-f22797ea.onnx"
    assert s.url.startswith("https://huggingface.co/")
    assert "8b1f705a3a7f6f062f6bdd21986c1583d3ef105d" in s.url
    assert s.source == "Hugging Face, onnx-community/dinov2-small"
    assert s.licence == "Apache-2.0"
    assert s.licence_note == "Meta's DINOv2-small (Apache-2.0), converted to ONNX by onnx-community"
    assert models.mb(88_532_934) == "89 MB"


def test_status_states(home: Path) -> None:
    spec = small_spec()
    st = status(home, spec)
    assert (st.state, st.partial, st.size, st.error) == ("not_downloaded", 0, None, None)
    models_dir(home).mkdir(parents=True)
    part_path(home, spec).write_bytes(b"x" * 10)
    assert status(home, spec).partial == 10
    final = model_path(home, spec)
    final.write_bytes(DATA)
    st = status(home, spec)
    assert (st.state, st.error, st.size, st.path) == ("ready", None, len(DATA), final)
    final.write_bytes(DATA[:-1])
    st = status(home, spec)
    assert (st.state, st.error) == ("broken", "the file is the wrong size")
    flipped = bytearray(DATA)
    flipped[5] ^= 1
    final.write_bytes(bytes(flipped))
    st = status(home, spec)
    assert (st.state, st.error) == ("broken", "the file is damaged (checksum doesn't match)")


def test_status_hashes_once(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = small_spec()
    models_dir(home).mkdir(parents=True)
    final = model_path(home, spec)
    final.write_bytes(DATA)
    calls: list[Path] = []
    real = models._sha256_file

    def counting(path: Path) -> str:
        calls.append(path)
        return real(path)

    monkeypatch.setattr(models, "_sha256_file", counting)
    assert status(home, spec).state == "ready"
    assert status(home, spec).state == "ready"
    assert len(calls) == 1
    assert status(home, spec, fresh=True).state == "ready"
    assert len(calls) == 2
    final.write_bytes(DATA)  # same bytes, new mtime
    st = final.stat()
    os.utime(final, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert status(home, spec).state == "ready"
    assert len(calls) == 3


def test_remember_verified_skips_hashing(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = small_spec()
    models_dir(home).mkdir(parents=True)
    final = model_path(home, spec)
    final.write_bytes(DATA)
    models.remember_verified(final)

    def boom(path: Path) -> str:
        raise AssertionError("hashed")

    monkeypatch.setattr(models, "_sha256_file", boom)
    assert status(home, spec).state == "ready"


def test_install_copies_and_verifies(tmp_path: Path, home: Path) -> None:
    spec = small_spec()
    src = tmp_path / "model.onnx"
    src.write_bytes(DATA)
    seen: list[tuple[int, int]] = []
    out = install_file(src, home, spec, progress=lambda d, t: seen.append((d, t)))
    assert out == model_path(home, spec)
    assert out.read_bytes() == DATA
    assert not part_path(home, spec).exists()
    assert seen[-1] == (len(DATA), len(DATA))
    assert status(home, spec).state == "ready"
    # installing the file that is already in place only verifies it
    assert install_file(out, home, spec) == out


def test_install_wrong_file_installs_nothing(tmp_path: Path, home: Path) -> None:
    spec = small_spec()
    short = tmp_path / "short.onnx"
    short.write_bytes(DATA[:-5])
    with pytest.raises(ChecksumMismatch) as exc:
        install_file(short, home, spec)
    assert str(exc.value) == (
        f"short.onnx isn't DINOv2-small: it is {len(DATA) - 5} bytes, "
        f"not {len(DATA)}. Nothing was installed."
    )
    flipped = bytearray(DATA)
    flipped[0] ^= 1
    bad = tmp_path / "bad.onnx"
    bad.write_bytes(bytes(flipped))
    with pytest.raises(ChecksumMismatch) as exc:
        install_file(bad, home, spec)
    assert str(exc.value) == (
        "bad.onnx isn't DINOv2-small: its checksum doesn't match. Nothing was installed."
    )
    assert not model_path(home, spec).exists()
    assert not part_path(home, spec).exists()


def test_install_from_a_unicode_path_leaves_the_file(tmp_path: Path, home: Path) -> None:
    spec = small_spec()
    src = tmp_path / "Modèle ü" / "model copy.onnx"
    src.parent.mkdir()
    src.write_bytes(DATA)
    before = src.stat().st_mtime_ns
    install_file(src, home, spec)
    assert src.read_bytes() == DATA
    assert src.stat().st_mtime_ns == before
    assert model_path(home, spec).read_bytes() == DATA


def test_remove_frees_the_file_part_and_coreml_cache(tmp_path: Path, home: Path) -> None:
    spec = small_spec()
    models_dir(home).mkdir(parents=True)
    model_path(home, spec).write_bytes(DATA)
    part_path(home, spec).write_bytes(b"p" * 7)
    cache = home / "ai" / "coreml-cache" / "deep"
    cache.mkdir(parents=True)
    (cache / "blob").write_bytes(b"c" * 11)
    sibling = home / "ai" / "probe.json"
    sibling.write_text("{}", encoding="utf-8")
    outside = tmp_path / "keep.txt"
    outside.write_text("keep", encoding="utf-8")
    assert remove(home, spec) == len(DATA) + 7 + 11
    assert not model_path(home, spec).exists()
    assert not part_path(home, spec).exists()
    assert not (home / "ai" / "coreml-cache").exists()
    assert sibling.exists() and outside.read_text(encoding="utf-8") == "keep"
    assert remove(home, spec) == 0


def test_second_writer_is_refused(tmp_path: Path, home: Path) -> None:
    spec = small_spec()
    src = tmp_path / "model.onnx"
    src.write_bytes(DATA)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with writer_lock(home):
            held.set()
            release.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    try:
        assert held.wait(10)
        with pytest.raises(ModelBusy):
            install_file(src, home, spec)
        with pytest.raises(ModelBusy):
            remove(home, spec)
    finally:
        release.set()
        t.join()
    assert install_file(src, home, spec) == model_path(home, spec)


def test_models_text_never_says_ai_or_delete() -> None:
    texts = [v for k, v in vars(models).items() if k.isupper() and isinstance(v, str)]
    assert len(texts) >= 8
    texts += [DINOV2_SMALL.name, DINOV2_SMALL.licence_note, DINOV2_SMALL.source]
    for text in texts:
        assert not re.search(r"\bAI\b|delete", text, re.IGNORECASE), text


def test_install_disk_full_message_has_one_unit(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "model.onnx"
    src.write_bytes(DATA)

    def full(_fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(models.DiskFull) as info:
        install_file(src, home, small_spec())
    assert "MB MB" not in str(info.value)
    assert not part_path(home, small_spec()).exists()
