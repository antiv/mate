"""
Embedding helpers for semantic search over memory blocks, and the call the knowledge
store makes (knowledge_store.py).

Memory blocks' model is the EMBEDDING_MODEL env var (any litellm-supported embedding
model). It is off by default (2.4): nothing is embedded and memory search is by
keyword. Vectors are stored as JSON text on memory_blocks and ranked with pure-Python
cosine similarity — portable across sqlite/postgresql/mysql.
"""

import hashlib
import logging
import math
import os
from typing import List, Optional

logger = logging.getLogger(__name__)

# Before 2.4 it was gemini/gemini-embedding-001
DEFAULT_EMBEDDING_MODEL = "off"

# Values of a model setting that mean no model
_OFF = {"", "off", "none", "false", "0"}

# Keep the embedded text bounded; embedding APIs have input limits and
# block values can hold whole crawled pages.
MAX_EMBED_CHARS = 8000


def named_model(value: Optional[str]) -> Optional[str]:
    """A model setting's value, or None when it is off (`off`, `none`, empty, ...)."""
    value = (value or "").strip()
    return None if value.lower() in _OFF else value


def get_embedding_model() -> Optional[str]:
    """Memory blocks' embedding model, EMBEDDING_MODEL; None when it is off (the default)."""
    return named_model(os.getenv("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL))


def embedding_text_for_block(label: str, description: Optional[str], value: str) -> str:
    """Canonical text embedded for a memory block."""
    return f"{label}\n{description or ''}\n{(value or '')[:MAX_EMBED_CHARS]}"


def embedding_hash_for_text(text: str) -> str:
    """Stable hash used to detect stale embeddings after value changes."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Models that make vectors of a size the caller asks for (litellm's `dimensions`)
_ASKS_DIMENSIONS = ("gemini-embedding", "text-embedding-3", "text-embedding-004", "text-embedding-005")


def embed_texts(texts: List[str], context: Optional["ModelContext"] = None,
                model: Optional[str] = None, dimensions: Optional[int] = None) -> Optional[List[List[float]]]:
    """Embed texts via litellm, on the key of the context's workspace (the project the
    blocks belong to). Returns None on any failure, a missing key included (caller
    falls back).

    model defaults to EMBEDDING_MODEL; with neither, nothing is called and the result
    is None. dimensions is asked for only of a model that
    lets the caller choose (_ASKS_DIMENSIONS); another keeps its own size."""
    if not texts:
        return []
    model = model or get_embedding_model()
    if not model:
        return None
    try:
        import litellm
        from .provider_keys import guarded, litellm_credentials, redacting
        from .utils import ModelContext

        from .model_groups import aside_refusal
        refusal = aside_refusal(model, context or ModelContext())
        if refusal:
            # Keyword search instead, and blocks without embeddings
            logger.info(f"Embedding skipped: {refusal}")
            return None
        credentials, guard = litellm_credentials(context or ModelContext(), model)
        # litellm's Gemini provider reads GEMINI_API_KEY; MATE configures GOOGLE_API_KEY.
        if not credentials and not os.getenv("GEMINI_API_KEY") and os.getenv("GOOGLE_API_KEY"):
            os.environ["GEMINI_API_KEY"] = os.environ["GOOGLE_API_KEY"]

        with guarded(guard), redacting(credentials.get("api_key")):
            extra = {"dimensions": dimensions} if dimensions and any(m in model for m in _ASKS_DIMENSIONS) else {}
            response = litellm.embedding(model=model, input=texts, **extra, **credentials)
        vectors: List[Optional[List[float]]] = [None] * len(texts)
        for item in response.data:
            index = item["index"] if isinstance(item, dict) else item.index
            vector = item["embedding"] if isinstance(item, dict) else item.embedding
            vectors[index] = list(vector)
        if any(v is None for v in vectors):
            logger.warning("Embedding response missing vectors for some inputs")
            return None
        return vectors  # type: ignore[return-value]
    except Exception as e:
        logger.warning(f"Embedding failed (model={model}): {e}")
        return None


def cosine_similarity(a: List[float], b: List[float]) -> float:
    """Cosine similarity in pure Python; 0.0 for mismatched or zero vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)
