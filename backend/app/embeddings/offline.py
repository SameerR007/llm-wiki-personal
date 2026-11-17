"""Hashed bag-of-words embeddings: deterministic, local, no key."""
from __future__ import annotations

import hashlib

import numpy as np

from ..llm.heuristics import content_tokens
from .base import EmbeddingProvider, normalise


class HashedEmbeddings(EmbeddingProvider):
    name = "offline"

    def __init__(self, dim: int = 1024):
        self.dim = dim

    def _index(self, token: str) -> tuple[int, float]:
        h = hashlib.md5(token.encode()).digest()
        idx = int.from_bytes(h[:4], "little") % self.dim
        sign = 1.0 if h[4] % 2 == 0 else -1.0
        return idx, sign

    def embed(self, texts):
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            toks = content_tokens(text)
            for t in toks:
                i, s = self._index(t)
                out[row, i] += s
            for a, b in zip(toks, toks[1:]):
                i, s = self._index(a + "_" + b)
                out[row, i] += 0.5 * s
        return normalise(out)
