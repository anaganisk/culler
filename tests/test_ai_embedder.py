"""The embedder: migration 9, preprocessing, vectors from the model's output, the session."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pytest
from PIL import Image

from culler.ai.device import CRASHED, avoid
from culler.ai.embedder import (
    EMBEDDER_VERSION,
    EmbedSession,
    ThumbError,
    ThumbMissing,
    model_tag,
    prepare,
    start_session,
    to_pixels,
    vectors,
)
from culler.ai.models import DINOV2_SMALL
from culler.ai.probe import open_chosen
from culler.ai.runtime import CPU, ModelUnusable
from culler.catalog.db import Catalog
from culler.catalog.migrations import LATEST
from tests.fake_ort import TINY_MODEL, FakeOrt, FakeSession, tiny_features

COREML = "CoreMLExecutionProvider"
_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


@pytest.fixture
def model(tmp_path: Path) -> Path:
    path = tmp_path / "models" / "dummy.onnx"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a real model")
    return path


def _noise_image(w: int, h: int, mode: str = "RGB", seed: int = 0) -> Image.Image:
    rng = np.random.default_rng(seed)
    img = Image.fromarray(rng.integers(0, 256, (h, w, 3), dtype=np.uint8), "RGB")
    return img if mode == "RGB" else img.convert(mode)


def test_constants() -> None:
    assert EMBEDDER_VERSION == 1
    assert model_tag(DINOV2_SMALL) == "dinov2-small-f22797ea"
    assert model_tag(DINOV2_SMALL) == Path(DINOV2_SMALL.file_name).stem
    assert issubclass(ThumbMissing, ThumbError)


def test_migration_9_embeddings(tmp_path: Path) -> None:
    cat = Catalog(tmp_path / "c.sqlite")
    assert cat.version == LATEST == 9
    info = {r[1]: (r[2], r[3], r[5]) for r in cat.conn.execute("PRAGMA table_info(embeddings)")}
    assert info == {
        "file_id": ("INTEGER", 0, 1),
        "model": ("TEXT", 1, 0),
        "version": ("INTEGER", 1, 0),
        "thumb": ("TEXT", 1, 0),
        "vector": ("BLOB", 0, 0),
        "error": ("TEXT", 0, 0),
        "made_at": ("REAL", 1, 0),
    }
    with cat.write() as conn:
        conn.execute("INSERT INTO libraries (id, root, added_at) VALUES (1, '/x', 1.0)")
        conn.execute(
            "INSERT INTO files (id, library_id, rel_path, role, size, mtime_ns) "
            "VALUES (1, 1, 'a.jpg', 'jpeg', 5, 6)"
        )
    row = "INSERT INTO embeddings VALUES (1, 'm', 1, 't.jpg', ?, ?, 1.0)"
    for vector, error in ((None, None), (b"\0\0", "The thumbnail is missing")):
        with pytest.raises(sqlite3.IntegrityError), cat.write() as conn:
            conn.execute(row, (vector, error))
    with cat.write() as conn:
        conn.execute(row, (b"\0\0", None))
    assert cat.conn.execute("SELECT count(*) FROM embeddings").fetchone()[0] == 1
    with cat.write() as conn:
        conn.execute("DELETE FROM files WHERE id = 1")
    assert cat.conn.execute("SELECT count(*) FROM embeddings").fetchone()[0] == 0
    cat.close()


def test_prepare_matches_the_reference(tmp_path: Path) -> None:
    img = _noise_image(480, 320)
    path = tmp_path / "t.png"
    img.save(path)
    want = np.asarray(img.resize((384, 256), Image.Resampling.BICUBIC).crop((80, 16, 304, 240)))
    got = prepare(path)
    assert got.dtype == np.uint8
    assert got.shape == (224, 224, 3)
    assert np.array_equal(got, want)


@pytest.mark.parametrize(
    ("w", "h", "mode", "ext"),
    [
        (320, 480, "RGB", "png"),
        (480, 100, "RGB", "png"),
        (480, 320, "L", "png"),
        (480, 320, "RGBA", "png"),
        (480, 320, "CMYK", "jpg"),
        (480, 320, "P", "png"),
    ],
)
def test_prepare_odd_thumbnails(tmp_path: Path, w: int, h: int, mode: str, ext: str) -> None:
    path = tmp_path / f"t ö.{ext}"
    _noise_image(w, h, mode).save(path)
    got = prepare(path)
    assert got.shape == (224, 224, 3)
    assert got.dtype == np.uint8


def test_prepare_panorama_is_scaled_up(tmp_path: Path) -> None:
    img = _noise_image(480, 100)
    path = tmp_path / "pano.png"
    img.save(path)
    left = (1228 - 224) // 2
    want = np.asarray(
        img.resize((1228, 256), Image.Resampling.BICUBIC).crop((left, 16, left + 224, 240))
    )
    assert np.array_equal(prepare(path), want)


def test_prepare_broken_and_missing(tmp_path: Path) -> None:
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"this is not a picture at all")
    with pytest.raises(ThumbError) as info:
        prepare(broken)
    assert not isinstance(info.value, ThumbMissing)
    assert str(info.value).startswith("Couldn't read the thumbnail: ")
    assert "\n" not in str(info.value)

    with pytest.raises(ThumbMissing) as missing:
        prepare(tmp_path / "gone.jpg")
    assert str(missing.value) == "The thumbnail is missing"


def test_to_pixels_normalises() -> None:
    batch = np.full((16, 224, 224, 3), 128, dtype=np.uint8)
    out = to_pixels(batch)
    assert out.shape == (16, 3, 224, 224)
    assert out.dtype == np.float32
    want = (np.float32(128 / 255) - _MEAN) / _STD
    for c in range(3):
        assert np.allclose(out[:, c], want[c], atol=1e-6)


def test_to_pixels_keeps_channels_in_place() -> None:
    batch = np.zeros((16, 224, 224, 3), dtype=np.uint8)
    batch[2, 5, 7] = (255, 0, 128)
    out = to_pixels(batch)
    assert np.allclose(out[2, :, 5, 7], (np.array([1.0, 0.0, 128 / 255]) - _MEAN) / _STD)


def _norms(v: npt.NDArray[Any]) -> npt.NDArray[np.float64]:
    return np.asarray(np.linalg.norm(v.astype(np.float64), axis=1))


def test_vectors_cls_row() -> None:
    rng = np.random.default_rng(1)
    out = rng.standard_normal((16, 257, 384)).astype(np.float32) * 3
    vecs, bad = vectors(out)
    assert bad == []
    assert vecs.dtype == np.dtype("<f2")
    assert vecs.shape == (16, 384)
    cls = out[:, 0] / np.linalg.norm(out[:, 0], axis=1, keepdims=True)
    assert np.allclose(vecs.astype(np.float32), cls, atol=1e-3)
    assert np.all(np.abs(_norms(vecs) - 1) < 1e-3)


def test_vectors_2d_and_wrong_rank() -> None:
    out = np.random.default_rng(2).standard_normal((16, 384)).astype(np.float32)
    vecs, bad = vectors(out)
    assert bad == []
    assert np.allclose(
        vecs.astype(np.float32), out / np.linalg.norm(out, axis=1, keepdims=True), atol=1e-3
    )
    for shape in ((16,), (16, 2, 3, 4)):
        with pytest.raises(ModelUnusable, match="isn't one vector per photo"):
            vectors(np.zeros(shape, dtype=np.float32))


def test_vectors_not_numbers() -> None:
    with pytest.raises(ModelUnusable):
        vectors(np.full((16, 384), "x"))


def test_vectors_bad_rows() -> None:
    out = np.random.default_rng(3).standard_normal((16, 384)).astype(np.float32)
    out[3, 10] = np.nan
    out[7] = 0
    vecs, bad = vectors(out)
    assert bad == [3, 7]
    good = [i for i in range(16) if i not in bad]
    assert np.isfinite(vecs.astype(np.float32)).all()
    assert np.all(np.abs(_norms(vecs[good]) - 1) < 1e-3)


def test_float16_moves_cosine_little() -> None:
    rng = np.random.default_rng(4)
    a = rng.standard_normal((1000, 384))
    # Pairs from far apart to nearly the same, so the thresholds' range is covered.
    b = a + rng.uniform(0.05, 3, (1000, 1)) * rng.standard_normal((1000, 384))
    exact = (a * b).sum(axis=1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))
    va, _ = vectors(a.astype(np.float32))
    vb, _ = vectors(b.astype(np.float32))
    rounded = (va.astype(np.float64) * vb.astype(np.float64)).sum(axis=1)
    assert np.abs(rounded - exact).max() < 0.002


def test_open_chosen_pins_fixed_dims(model: Path, tmp_path: Path) -> None:
    ort = FakeOrt([COREML, CPU], input_shape=["batch", 3, 224, 224])
    session, provider, why = open_chosen(ort, model, COREML, home=tmp_path)
    assert provider == COREML
    assert why is None
    assert session.get_providers()[0] == COREML
    asked, options = ort.calls[-1]
    assert asked[0][0] == COREML
    assert options["free_dims"] == {"batch": 16}


def test_open_chosen_cpu_opens_once(model: Path, tmp_path: Path) -> None:
    ort = FakeOrt([COREML, CPU])
    session, provider, why = open_chosen(ort, model, CPU, home=tmp_path)
    assert provider == CPU
    assert why is None
    assert session.get_providers() == [CPU]
    assert len(ort.calls) == 1


def test_open_chosen_falls_back_to_cpu(model: Path, tmp_path: Path) -> None:
    ort = FakeOrt([COREML, CPU], {COREML: "fails_to_start"})
    session, provider, why = open_chosen(ort, model, COREML, home=tmp_path)
    assert provider == CPU
    assert session.get_providers() == [CPU]
    assert why == "CoreML wouldn't start: fake CoreMLExecutionProvider could not start"


def test_open_chosen_cpu_fails_is_unusable(model: Path, tmp_path: Path) -> None:
    ort = FakeOrt([CPU], {CPU: "fails_to_start"})
    with pytest.raises(ModelUnusable):
        open_chosen(ort, model, CPU, home=tmp_path)


def _pixels(seed: int = 5) -> npt.NDArray[np.uint8]:
    return np.random.default_rng(seed).integers(0, 256, (16, 224, 224, 3), dtype=np.uint8)


def test_session_runs_first_n(model: Path, tmp_path: Path) -> None:
    ort = FakeOrt([COREML, CPU])
    session, provider, _ = open_chosen(ort, model, COREML, home=tmp_path)
    emb = EmbedSession(ort, model, session, provider, home=tmp_path)
    x = _pixels()
    vecs, bad = emb.run(x, 10)
    assert vecs.shape == (10, 384)
    assert bad == []
    want = tiny_features(to_pixels(x))[:10]
    want /= np.linalg.norm(want, axis=1, keepdims=True)
    assert np.allclose(vecs.astype(np.float32), want, atol=1e-3)
    assert emb.provider == COREML
    assert emb.fell_back is None
    assert emb.fell_back_from is None


def test_session_falls_back_when_a_run_fails(model: Path, tmp_path: Path) -> None:
    ort = FakeOrt([COREML, CPU], {COREML: "run_fails"})
    session, provider, _ = open_chosen(ort, model, COREML, home=tmp_path)
    assert provider == COREML
    emb = EmbedSession(ort, model, session, provider, home=tmp_path)
    vecs, bad = emb.run(_pixels(), 16)
    assert vecs.shape == (16, 384)
    assert bad == []
    assert emb.provider == CPU
    assert emb.fell_back is not None
    assert emb.fell_back.startswith("CoreML failed: fake run failed")
    assert emb.fell_back_from == COREML
    calls = len(ort.calls)
    emb.run(_pixels(6), 16)  # for good: no new session on the next run
    assert len(ort.calls) == calls

    both = FakeOrt([COREML, CPU], {COREML: "run_fails", CPU: "run_fails"})
    session, provider, _ = open_chosen(both, model, COREML, home=tmp_path)
    emb = EmbedSession(both, model, session, provider, home=tmp_path)
    with pytest.raises(ModelUnusable):
        emb.run(_pixels(), 16)


def test_session_on_cpu_run_fails_is_unusable(model: Path, tmp_path: Path) -> None:
    ort = FakeOrt([CPU], {CPU: "run_fails"})
    session, provider, _ = open_chosen(ort, model, CPU, home=tmp_path)
    emb = EmbedSession(ort, model, session, provider, home=tmp_path)
    with pytest.raises(ModelUnusable):
        emb.run(_pixels(), 16)


def test_start_session_uses_the_probe(model: Path, tmp_path: Path) -> None:
    ort = FakeOrt([COREML, CPU])
    emb = start_session(ort, model, home=tmp_path)
    assert emb.provider == COREML
    assert (tmp_path / "ai" / "probe.json").is_file()


def test_on_try_sees_every_run(model: Path, tmp_path: Path) -> None:
    seen: list[str] = []
    start_session(FakeOrt([COREML, CPU]), model, home=tmp_path, on_try=seen.append)
    # reference, warm-up, then open_chosen's CPU session and the chosen one
    assert seen == [CPU, COREML, CPU, COREML]
    seen.clear()
    start_session(FakeOrt([COREML, CPU]), model, home=tmp_path, on_try=seen.append)
    assert seen == [CPU, COREML]


def test_on_try_names_cpu_when_cpu_is_chosen(model: Path, tmp_path: Path) -> None:
    seen: list[str] = []
    start_session(FakeOrt([CPU]), model, home=tmp_path, on_try=seen.append)
    assert seen == [CPU, CPU]  # the probe's reference, then opening the CPU session
    seen.clear()
    start_session(FakeOrt([CPU]), model, home=tmp_path, on_try=seen.append)
    assert seen == [CPU]


class _WatchingOrt(FakeOrt):
    """Notes, as each session opens, which provider it asks for and which one was last named
    by on_try (so a native crash right there would be blamed on that one)."""

    def __init__(self, available: list[str], **kwargs: Any) -> None:
        super().__init__(available, **kwargs)
        self.tried: list[str] = []
        self.opened: list[tuple[str, str | None]] = []

    def InferenceSession(self, path: str, *args: Any, **kwargs: Any) -> FakeSession:
        providers = kwargs.get("providers") or (args[1] if len(args) > 1 else [CPU])
        first = providers[0] if isinstance(providers[0], str) else providers[0][0]
        self.opened.append((first, self.tried[-1] if self.tried else None))
        return super().InferenceSession(path, *args, **kwargs)


@pytest.mark.parametrize("available", [[COREML, CPU], [CPU]])
def test_each_session_opens_under_its_own_name(
    model: Path, tmp_path: Path, available: list[str]
) -> None:
    """A crash while a session opens is blamed on the provider it opens on: the CPU session
    open_chosen opens first is never blamed on the accelerator the probe tried last."""
    for _ in ("fresh", "cached"):
        ort = _WatchingOrt(available)
        start_session(ort, model, home=tmp_path, on_try=ort.tried.append)
        assert ort.opened
        assert all(asked == named for asked, named in ort.opened), ort.opened


def test_a_fresh_probe_that_ends_on_cpu_names_cpu(model: Path, tmp_path: Path) -> None:
    """Every accelerator failed in the probe: the CPU session isn't opened under its name."""
    ort = _WatchingOrt([COREML, CPU], behaviour={COREML: "run_fails"})
    emb = start_session(ort, model, home=tmp_path, on_try=ort.tried.append)
    assert emb.provider == CPU
    assert ort.tried[-1] == CPU
    assert ort.opened[-1] == (CPU, CPU)


def test_start_session_reads_the_device_file(model: Path, tmp_path: Path) -> None:
    assert avoid(tmp_path, model, COREML, CRASHED) is None
    ort = FakeOrt([COREML, CPU])
    emb = start_session(ort, model, home=tmp_path)
    assert emb.provider == CPU
    assert emb.fell_back is None
    assert emb.fell_back_from is None
    asked = [first if isinstance(first, str) else first[0] for (first, *_), _ in ort.calls]
    assert COREML not in asked


class _BoomOrt(FakeOrt):
    """CoreML sessions raise "boom" when they are opened."""

    def InferenceSession(self, path: str, *args: Any, **kwargs: Any) -> FakeSession:
        session = super().InferenceSession(path, *args, **kwargs)
        if session.get_providers()[0] == COREML:
            raise RuntimeError("boom\nsecond line")
        return session


def test_open_chosen_says_why_it_used_cpu(model: Path, tmp_path: Path) -> None:
    session, provider, why = open_chosen(_BoomOrt([COREML, CPU]), model, COREML, home=tmp_path)
    assert (session.get_providers(), provider, why) == ([CPU], CPU, "CoreML wouldn't start: boom")
    start_session(FakeOrt([COREML, CPU]), model, home=tmp_path)  # the probe picks CoreML
    emb = start_session(_BoomOrt([COREML, CPU]), model, home=tmp_path)
    assert emb.provider == CPU
    assert emb.fell_back == "CoreML wouldn't start: boom"
    assert emb.fell_back_from == COREML


def test_tiny_model_vectors(tmp_path: Path) -> None:
    ort: Any = pytest.importorskip("onnxruntime")
    home = tmp_path / "home with spaces ö"
    emb = start_session(ort, TINY_MODEL, home=home)
    x = _pixels(8)
    x[12:] = 0  # padding
    vecs, bad = emb.run(x, 12)
    assert vecs.shape == (12, 384)
    assert bad == []
    want = tiny_features(to_pixels(x))[:12].astype(np.float64)
    want /= np.linalg.norm(want, axis=1, keepdims=True)
    cos = (vecs.astype(np.float64) * want).sum(axis=1)
    assert cos.min() >= 0.999
