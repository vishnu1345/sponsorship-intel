"""Embedding providers. The interface is deliberately small so another local (or, later, a paid)
model can be swapped in. Vectors are always L2-normalized, so cosine similarity = dot product, and
pgvector's `<=>` (cosine distance) gives `1 - similarity`.

Vectors are tagged with (model_name, model_revision) and are only ever compared with vectors that
carry the same tag."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

# Separator between title and summary in the embedding input.
_SEP = "\n"
# Head-room for tokenizer differences between counting parts and the joined string.
_TOKEN_MARGIN = 2


@dataclass(frozen=True)
class EmbeddingInput:
    text: str
    truncated: bool
    input_hash: str


class EmbeddingProvider(Protocol):
    model_name: str
    model_revision: str
    dimensions: int
    max_input_tokens: int  # content tokens, excluding special tokens

    def count_tokens(self, text: str) -> int: ...

    def truncate_to_tokens(self, text: str, max_tokens: int) -> str: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def input_hash(model_name: str, model_revision: str, text: str) -> str:
    return hashlib.sha256(f"{model_name}\x1f{model_revision}\x1f{text}".encode()).hexdigest()


def build_input(provider: EmbeddingProvider, title: str, summary: str | None) -> EmbeddingInput:
    """`title + "\\n" + summary`, limited to the model's input length.

    The title is always kept whole (it is <= 500 chars, far below the budget; a pathological title
    is truncated and the summary dropped). The summary is cut at a token boundary to fit the
    remaining budget, so what is embedded is exactly what is hashed, instead of relying on the
    model's silent truncation."""
    budget = max(provider.max_input_tokens - _TOKEN_MARGIN, 1)
    title = title.strip()
    summary = (summary or "").strip()
    title_tokens = provider.count_tokens(title)
    truncated = False
    if title_tokens >= budget:
        text = provider.truncate_to_tokens(title, budget)
        truncated = text != title or bool(summary)
    elif summary:
        remaining = budget - title_tokens
        cut = provider.truncate_to_tokens(summary, remaining)
        truncated = cut != summary
        text = f"{title}{_SEP}{cut}" if cut else title
    else:
        text = title
    return EmbeddingInput(text=text, truncated=truncated,
                          input_hash=input_hash(provider.model_name, provider.model_revision, text))


def validate_vector(vector: Sequence[float], dimensions: int) -> list[float]:
    values = [float(x) for x in vector]
    if len(values) != dimensions:
        raise ValueError(f"embedding has {len(values)} dimensions, expected {dimensions}")
    if not all(math.isfinite(x) for x in values):
        raise ValueError("embedding contains non-finite values")
    norm = math.sqrt(sum(x * x for x in values))
    if norm == 0:
        raise ValueError("embedding is the zero vector")
    return [x / norm for x in values]


class SentenceTransformerProvider:
    """sentence-transformers model, loaded once, CPU by default. Weights come from the Hugging
    Face cache (HF_HOME); the first load downloads them for the pinned revision only."""

    def __init__(self, model_name: str, revision: str, *, device: str = "cpu", batch_size: int = 32) -> None:
        from sentence_transformers import SentenceTransformer  # optional dependency (processor image)
        from transformers.utils import logging as hf_logging

        # count_tokens() deliberately tokenizes whole summaries before truncating them; silence the
        # "sequence length is longer than the maximum" warning that this triggers.
        hf_logging.set_verbosity_error()

        self.model_name = model_name
        self.model_revision = revision
        self._batch_size = batch_size
        self._model = SentenceTransformer(model_name, revision=revision, device=device)
        get_dim = getattr(self._model, "get_embedding_dimension", None) or self._model.get_sentence_embedding_dimension
        self.dimensions = int(get_dim())
        self._tokenizer = self._model.tokenizer
        self.max_input_tokens = int(self._model.max_seq_length) - self._tokenizer.num_special_tokens_to_add(pair=False)

    def count_tokens(self, text: str) -> int:
        return len(self._tokenizer(text, add_special_tokens=False)["input_ids"])

    def truncate_to_tokens(self, text: str, max_tokens: int) -> str:
        if max_tokens <= 0:
            return ""
        enc = self._tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)
        offsets = enc["offset_mapping"]
        if len(offsets) <= max_tokens:
            return text
        return text[: offsets[max_tokens - 1][1]].rstrip()

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        matrix = self._model.encode(list(texts), batch_size=self._batch_size, normalize_embeddings=True,
                                    convert_to_numpy=True, show_progress_bar=False)
        return [validate_vector(row.tolist(), self.dimensions) for row in matrix]


def vector_literal(vector: Sequence[float]) -> str:
    """pgvector text format for bound parameters (`CAST(:v AS vector)`)."""
    return "[" + ",".join(f"{x:.8g}" for x in vector) + "]"
