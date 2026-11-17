"""VectorStore interface and a local NumPy-file implementation.

Vectors are keyed by node IRI (chunk or file), which is the bridge to the graph.
"""
from __future__ import annotations

import json
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable

import numpy as np


class VectorStore(ABC):
    @abstractmethod
    def upsert(self, ids: list[str], vectors: np.ndarray, metas: list[dict]) -> None: ...

    @abstractmethod
    def delete(self, ids: list[str]) -> None: ...

    @abstractmethod
    def search(self, vector: np.ndarray, k: int | None = None, threshold: float | None = None,
               where: Callable[[dict], bool] | None = None) -> list[tuple[str, float, dict]]: ...

    @abstractmethod
    def get(self, id_: str) -> tuple[np.ndarray, dict] | None: ...

    @abstractmethod
    def find(self, where: Callable[[dict], bool]) -> list[str]:
        """Ids whose metadata matches `where`."""

    def save(self) -> None:  # optional for stores that persist on write
        return None


class LocalVectorStore(VectorStore):
    """All vectors in memory, saved as vectors.npy + index.json in one folder (call save())."""

    def __init__(self, folder: Path | None):
        self.folder = Path(folder) if folder else None
        self.lock = threading.RLock()
        self.ids: list[str] = []
        self.metas: list[dict] = []
        self.matrix = np.zeros((0, 0), dtype=np.float32)
        self._pos: dict[str, int] = {}
        self._load()

    # ---- persistence ------------------------------------------------------
    def _load(self) -> None:
        if not self.folder:
            return
        idx, mat = self.folder / "index.json", self.folder / "vectors.npy"
        if idx.exists() and mat.exists():
            data = json.loads(idx.read_text())
            self.ids, self.metas = data["ids"], data["metas"]
            self.matrix = np.load(mat)
            self._pos = {i: n for n, i in enumerate(self.ids)}

    def save(self) -> None:
        if not self.folder:
            return
        with self.lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            np.save(self.folder / "vectors.npy", self.matrix)
            (self.folder / "index.json").write_text(json.dumps({"ids": self.ids, "metas": self.metas}))

    # ---- interface ----------------------------------------------------------
    def upsert(self, ids, vectors, metas):
        vectors = np.asarray(vectors, dtype=np.float32)
        if len(ids) == 0:
            return
        with self.lock:
            if self.matrix.size and self.matrix.shape[1] != vectors.shape[1]:
                raise ValueError(
                    f"Embedding dimension changed ({self.matrix.shape[1]} -> {vectors.shape[1]}). "
                    "Delete the data/ folder (or data/vectors) and sync again after switching embedding providers."
                )
            if not self.matrix.size:
                self.matrix = np.zeros((0, vectors.shape[1]), dtype=np.float32)
            new_rows = []
            for id_, vec, meta in zip(ids, vectors, metas):
                if id_ in self._pos and self._pos[id_] < self.matrix.shape[0]:
                    n = self._pos[id_]
                    self.matrix[n] = vec
                    self.metas[n] = meta
                elif id_ in self._pos:  # duplicate id within this batch
                    new_rows[self._pos[id_] - self.matrix.shape[0]] = vec
                    self.metas[self._pos[id_]] = meta
                else:
                    self._pos[id_] = len(self.ids)
                    new_rows.append(vec)
                    self.ids.append(id_)
                    self.metas.append(meta)
            if new_rows:
                self.matrix = np.vstack([self.matrix, np.array(new_rows, dtype=np.float32)])

    def delete(self, ids):
        drop = {i for i in ids if i in self._pos}
        if not drop:
            return
        with self.lock:
            keep = [n for n, i in enumerate(self.ids) if i not in drop]
            self.ids = [self.ids[n] for n in keep]
            self.metas = [self.metas[n] for n in keep]
            self.matrix = self.matrix[keep] if keep else np.zeros((0, self.matrix.shape[1]), dtype=np.float32)
            self._pos = {i: n for n, i in enumerate(self.ids)}

    def search(self, vector, k=None, threshold=None, where=None):
        with self.lock:
            if not self.ids:
                return []
            scores = self.matrix @ np.asarray(vector, dtype=np.float32)
            order = np.argsort(-scores)
            out = []
            for n in order:
                s = float(scores[n])
                if threshold is not None and s < threshold:
                    break
                meta = self.metas[n]
                if where and not where(meta):
                    continue
                out.append((self.ids[n], s, meta))
                if k is not None and len(out) >= k:
                    break
            return out

    def find(self, where):
        with self.lock:
            return [i for i, m in zip(self.ids, self.metas) if where(m)]

    def get(self, id_):
        n = self._pos.get(id_)
        if n is None:
            return None
        return self.matrix[n], self.metas[n]

    def __len__(self) -> int:
        return len(self.ids)
