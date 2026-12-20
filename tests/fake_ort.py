"""A stand-in for onnxruntime in tests, and the tiny model the real one can open."""

from __future__ import annotations

from pathlib import Path

TINY_MODEL: Path = Path(__file__).parent / "data" / "tiny_embedder.onnx"
