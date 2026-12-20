"""Write tests/data/tiny_embedder.onnx, the small fixed-shape model the runtime tests use.

    uv run --no-project --with onnx --with numpy python scripts/make_tiny_model.py

Graph: pixel_values float32 [16, 3, 224, 224] -> AveragePool(56) -> Flatten -> MatMul(W)
-> embedding [16, 384]. W is seeded, so the same run gives the same bytes. `onnx` is needed
only here; it is not a project dependency. Prints the file's sha256.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

OUT = Path(__file__).resolve().parent.parent / "tests" / "data" / "tiny_embedder.onnx"


def main() -> None:
    rng = np.random.default_rng(7)
    weights = (rng.standard_normal((48, 384)) / np.sqrt(48)).astype(np.float32)
    graph = helper.make_graph(
        [
            helper.make_node(
                "AveragePool",
                ["pixel_values"],
                ["pooled"],
                kernel_shape=[56, 56],
                strides=[56, 56],
                pads=[0, 0, 0, 0],  # Core ML refuses the node without explicit pads
            ),
            helper.make_node("Flatten", ["pooled"], ["flat"], axis=1),
            helper.make_node("MatMul", ["flat", "W"], ["embedding"]),
        ],
        "tiny_embedder",
        [helper.make_tensor_value_info("pixel_values", TensorProto.FLOAT, [16, 3, 224, 224])],
        [helper.make_tensor_value_info("embedding", TensorProto.FLOAT, [16, 384])],
        initializer=[numpy_helper.from_array(weights, "W")],
    )
    model = helper.make_model(
        graph,
        opset_imports=[helper.make_opsetid("", 17)],
        producer_name="culler tests",
    )
    model.ir_version = 9
    onnx.checker.check_model(model)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(model.SerializeToString())
    print(f"{OUT} {OUT.stat().st_size} bytes sha256 {hashlib.sha256(OUT.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
