"""OpenAI-compatible embeddings endpoint."""
from __future__ import annotations

import time

import numpy as np

from .. import tracing
from ..llm.base import LLMError, NotConfiguredError
from .base import EmbeddingProvider, normalise


class OpenAIEmbeddings(EmbeddingProvider):
    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, batch: int = 96):
        self.base_url, self.api_key, self.model, self.batch = base_url, api_key, model, batch
        self._client = None

    def client(self):
        if not self.api_key or not self.model:
            raise NotConfiguredError(
                "EMBEDDING_PROVIDER=openai is selected but EMBEDDING_API_KEY or EMBEDDING_MODEL is empty. "
                "Fill these in backend/.env (or set EMBEDDING_PROVIDER=offline) and restart."
            )
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(base_url=self.base_url, api_key=self.api_key)
        return self._client

    def embed(self, texts):
        if not texts:
            return np.zeros((0, self.dim or 1), dtype=np.float32)
        client = self.client()
        vectors = []
        for i in range(0, len(texts), self.batch):
            batch = [t[:8000] or " " for t in texts[i : i + self.batch]]
            # one Langfuse embedding observation per call: a single text (a question) is shown in full,
            # a batch (Sync) only by size and the first text, so file text is not duplicated in the trace
            shown = batch[0] if len(batch) == 1 else {"texts": len(batch), "first": tracing.preview(batch[0], 200)}
            with tracing.observation("embed", as_type="embedding", model=self.model, input=shown,
                                     metadata={"texts": len(batch)}) as obs:
                t = time.time()
                try:
                    resp = client.embeddings.create(model=self.model, input=batch)
                except Exception as e:
                    raise LLMError(f"Embedding call failed: {e}") from e
                obs.update(usage_details=tracing.usage_of(resp), output={"vectors": len(resp.data)},
                           metadata={"texts": len(batch), "secs": round(time.time() - t, 2)})
            vectors.extend(d.embedding for d in resp.data)
        m = normalise(np.array(vectors, dtype=np.float32))
        self.dim = m.shape[1]
        return m
