"""Turns text into vectors with a small model that runs on this machine.

python -m clearance_search.model    downloads it (133 MB) into MODEL_DIR, or models/ if that isn't set
"""

import hashlib
import os
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import onnxruntime
from huggingface_hub import hf_hub_download
from tokenizers import Padding, Tokenizer, Truncation

REPO, REVISION = "BAAI/bge-small-en-v1.5", "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
MODEL, VOCABULARY = "onnx/model.onnx", "tokenizer.json"
SHA256 = {
    MODEL: "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
    VOCABULARY: "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
}
# The model was trained with this in front of questions, and nothing in front of the text being searched.
QUESTION_PREFIX = "Represent this sentence for searching relevant passages: "
MAX_TOKENS = 512
BATCH = 16


class ModelFileError(Exception):
    pass


def default_folder() -> Path:
    return Path(os.environ.get("MODEL_DIR") or "models")


def verified(folder: Path, name: str) -> bytes:
    try:
        data = (folder / name).read_bytes()
    except FileNotFoundError:
        raise ModelFileError(f"{name} is missing; run: python -m clearance_search.model") from None
    if hashlib.sha256(data).hexdigest() != SHA256[name]:
        raise ModelFileError(f"{name} isn't the file this project was tested with; delete it and download it again")
    return data


def download(folder: Path) -> None:
    for name in SHA256:
        if not (folder / name).exists():
            hf_hub_download(REPO, name, revision=REVISION, local_dir=folder)
        verified(folder, name)


class Embedder:
    def __init__(self, folder: Path) -> None:
        tokenizer = Tokenizer.from_str(verified(folder, VOCABULARY).decode())
        tokenizer.truncation = Truncation(MAX_TOKENS)
        tokenizer.padding = Padding()
        self._tokenizer = tokenizer.compile()
        options = onnxruntime.SessionOptions()
        # Otherwise it holds on to the memory of the biggest batch it has seen.
        options.enable_cpu_mem_arena = False
        self._session = onnxruntime.InferenceSession(
            verified(folder, MODEL), options, providers=["CPUExecutionProvider"]
        )

    def passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [vector for n in range(0, len(texts), BATCH) for vector in self._run(texts[n : n + BATCH])]

    def question(self, text: str) -> list[float]:
        return self._run([QUESTION_PREFIX + text])[0]

    def _run(self, texts: Sequence[str]) -> list[list[float]]:
        encoded = self._tokenizer.encode_batch(list(texts))
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        inputs = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        # The first token stands for the whole text in this model.
        first = np.asarray(self._session.run(None, inputs)[0])[:, 0]
        vectors: list[list[float]] = (first / np.linalg.norm(first, axis=1, keepdims=True)).tolist()
        return vectors


def main() -> None:
    folder = default_folder()
    try:
        download(folder)
    except ModelFileError as error:
        raise SystemExit(str(error)) from None
    print(f"model ready in {folder.resolve()}")


if __name__ == "__main__":
    main()
