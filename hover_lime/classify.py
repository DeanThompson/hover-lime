"""Local object labels for a single JPEG. No face recognition, no disk cache."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image


def data(filename: str, checks: str) -> bytes:
    b = (Path("../models/vision") / filename).read_bytes()
    if hashlib.sha256(b).hexdigest() != checks:
        raise ValueError("model changed")
    return b


def classify(buf: bytes) -> list[str]:
    if not 0 < len(buf) <= 800000:
        raise ValueError("image size")
    with Image.open(io.BytesIO(buf), formats=("JPEG",)) as im:
        if max(im.size) > 2048 or min(im.size) < 32:
            raise ValueError("image dimensions")
        # In-memory tensor preprocessing for MobileNetV2.
        scale = 256 / min(im.size)
        if max(im.size) * scale > 2048:
            raise ValueError("aspect ratio")
        im = im.convert("RGB").resize(
            tuple(round(v * scale) for v in im.size), Image.Resampling.BILINEAR
        )
        left = (im.width - 224) // 2
        top = (im.height - 224) // 2
        x = np.asarray(im, dtype="float32")[top : top + 224, left : left + 224] / 255
    x = (
        ((x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225])
        .transpose(2, 0, 1)[None]
        .astype("float32")
    )
    labels = (
        data(
            "labels.txt",
            "acf75ef0abe89694b19056e0796401068b459c457baa30335f240c7692857355",
        )
        .decode()
        .splitlines()
    )
    model = data("model.onnx", "c1c513582d56afceff8516c73804e484c81c6a830712ab6d682253f4a3cd042f")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(model, opts, providers=["CPUExecutionProvider"])
    logits = sess.run(None, {sess.get_inputs()[0].name: x})[0].flatten()
    if len(logits) != len(labels) or not np.isfinite(logits).all():
        raise ValueError("output")
    prob = np.exp(logits - logits.max())
    prob = prob / prob.sum()
    i = int(prob.argmax())
    if sum(prob[151:269]) > 0.60:
        return ["dog"]
    if sum(prob[281:286]) > 0.60:
        return ["cat"]
    if prob[i] < 0.30:
        return []
    return [labels[i].split(" ", 1)[1].split(",")[0].lower()]


if __name__ == "__main__":
    print(json.dumps(classify(sys.stdin.buffer.read(800001))))
