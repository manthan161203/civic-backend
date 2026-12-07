"""Similarity of embeddings: the one cosine similarity."""

import math
from collections.abc import Sequence


def cosine_similarity(first: Sequence[float], second: Sequence[float]) -> float:
    """1 for the same direction, 0 for unrelated; 0 for vectors of different lengths or zero."""
    if len(first) != len(second) or not first:
        return 0.0
    dot = sum(a * b for a, b in zip(first, second, strict=True))
    norms = math.sqrt(sum(a * a for a in first)) * math.sqrt(sum(b * b for b in second))
    return dot / norms if norms else 0.0
