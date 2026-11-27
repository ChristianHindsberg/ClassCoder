"""Local text embeddings. Materials never leave the server.

HashingEmbedder needs no download and is used in tests and as a fallback. FastEmbedEmbedder runs a
small sentence model (BAAI/bge-small-en-v1.5, 384 dimensions) on the CPU through ONNX, which keeps
the image far smaller than PyTorch-based sentence-transformers.
"""

import hashlib
import math
import re
from functools import lru_cache
from typing import Protocol

from app.config import get_settings
from app.db_types import EMBEDDING_DIMENSIONS

WORD = re.compile(r"[a-z0-9_]+")


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _normalize(vector: list[float]) -> list[float]:
    length = math.sqrt(sum(x * x for x in vector))
    return [x / length for x in vector] if length else vector


class HashingEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * EMBEDDING_DIMENSIONS
            words = WORD.findall(text.lower())
            features = words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)]
            for feature in features:
                digest = hashlib.sha1(feature.encode()).digest()
                index = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMENSIONS
                vector[index] += 1.0 if digest[4] % 2 == 0 else -1.0
            vectors.append(_normalize(vector))
        return vectors


class FastEmbedEmbedder:
    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5"):
        from fastembed import TextEmbedding

        self.model = TextEmbedding(model_name=model_name)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [_normalize([float(x) for x in vector]) for vector in self.model.embed(texts)]


@lru_cache
def get_embedder() -> Embedder:
    if get_settings().embedder == "fastembed":
        return FastEmbedEmbedder()
    return HashingEmbedder()


def similarity(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))
