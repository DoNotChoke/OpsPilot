"""Texts as vectors, with a small model on the CPU. Similar meanings are close together."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from fastembed import TextEmbedding

MODEL = "BAAI/bge-small-en-v1.5"
DIMENSIONS = 384
QUESTION = "Represent this sentence for searching relevant passages: "  # from the model's card
Vector = list[float]


class Embedder(Protocol):
    """Makes vectors."""

    async def passages(self, texts: Sequence[str]) -> list[Vector]:
        """Vectors of texts to be found."""

    async def query(self, text: str) -> Vector:
        """Vector of a question."""


class LocalModel:
    """The model from a directory; it never goes online."""

    def __init__(self, directory: Path, threads: int = 2) -> None:
        """Load the model, which takes less than a second."""
        path = str(directory)
        self._model = TextEmbedding(
            MODEL, cache_dir=path, specific_model_path=path, threads=threads
        )

    async def passages(self, texts: Sequence[str]) -> list[Vector]:
        """Embed texts without blocking other calls."""
        return await asyncio.to_thread(
            lambda: [[float(x) for x in vector] for vector in self._model.embed(texts)]
        )

    async def query(self, text: str) -> Vector:
        """Embed a question."""
        return await asyncio.to_thread(
            lambda: [float(x) for x in next(iter(self._model.embed([QUESTION + text])))]
        )
