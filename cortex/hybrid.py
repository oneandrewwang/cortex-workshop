"""Lesson 5. Add a second way to find evidence without a second database."""

import hashlib
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from . import e5

# These two files come from minishlab/potion-base-2M at the commit in
# docs/hybrid.md. Load verified bytes directly. No hub or model download at runtime.
FILES = {
    "model.safetensors": "f95ffde02ad06f63ae38eb9d400038cd5ccaf8411ec3cb650c6025113f96cbb8",
    "tokenizer.json": "e67e803f624fb4d67dea1c730d06e1067e1b14d830e2c2202569e3ef0f70bb50",
}
MAX_CANDIDATES = 500
MIN_SIMILARITY = 0.25


def minimum_score(key: str) -> float:
    """Different encoders have different cosine baselines. Calibrate with negatives."""
    return 0.80 if key == manifest_key(e5.FILES) else MIN_SIMILARITY


def manifest_key(manifest: dict) -> str:
    key = "|".join(f"{name}:{digest}" for name, digest in manifest.items())
    if manifest is e5.FILES:
        key += "|prefix-mean-512-v1"
    return hashlib.sha256(key.encode()).hexdigest()


def encode_query(folder: Path, query: str):
    model = encoder(folder)
    if isinstance(model, e5.MultilingualE5):
        return model.encode([query], query=True)[0]
    return model.encode([query])[0]


def model_key(folder: Path) -> str:
    return manifest_key(e5.FILES if (folder.expanduser() / "model.onnx").is_file() else FILES)


def encoder(folder: Path):
    return _load(folder, model_key(folder))


@lru_cache(maxsize=1)
def _load(folder: Path, key: str):
    folder = folder.expanduser()
    if key == manifest_key(e5.FILES):
        return e5.MultilingualE5(folder)
    payload = {}
    for filename, expected in FILES.items():
        with (folder / filename).open("rb") as stream:
            data = stream.read(8_000_001)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("unexpected model file")
        payload[filename] = data

    from model2vec import StaticModel
    from safetensors.numpy import load
    from tokenizers import Tokenizer

    return StaticModel(
        vectors=load(payload["model.safetensors"])["embeddings"],
        tokenizer=Tokenizer.from_buffer(payload["tokenizer.json"]),
        normalize=True,
        max_length=None,
    )


def nearest(folder: Path, query: str, candidates: list[dict]) -> list[str]:
    """Use an exact scan for small scopes. Never embed another project's text."""
    model = encoder(folder)
    if not candidates:
        return []
    vectors = model.encode([row["text"] for row in candidates])
    # A dot product between normalized vectors is cosine similarity.
    scores = vectors @ encode_query(folder, query)
    ranked = sorted(zip(scores, candidates), key=lambda pair: (-pair[0], pair[1]["event_id"]))
    threshold = minimum_score(model_key(folder))
    return [row["event_id"] for score, row in ranked if score >= threshold]


def fuse(lexical: list[str], semantic: list[str]) -> list[str]:
    """Reciprocal rank fusion rewards agreement without comparing unlike scores."""
    scores = defaultdict(float)
    for ranking in (lexical, semantic):
        for rank, event_id in enumerate(ranking, start=1):
            scores[event_id] += 1 / (60 + rank)
    # Stable sorting puts the lexical match first on a tie.
    return sorted(scores, key=scores.get, reverse=True)
