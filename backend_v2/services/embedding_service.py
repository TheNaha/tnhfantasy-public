import os
import threading

import structlog

logger = structlog.get_logger(__name__)

class EmbeddingService:
    """
    Service for generating embeddings using local models.
    Lazy-loads sentence-transformers to save memory on startup.
    """
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._model = None
                cls._instance._model_name = os.environ.get("COMFY_EMBEDDING_MODEL", "all-MiniLM-L6-v2")
                cls._instance._dimension = None
                cls._instance._model_lock = threading.Lock()
        return cls._instance

    def _get_model(self):
        """Lazy load the sentence transformer model."""
        if self._model is None:
            with self._model_lock:
                if self._model is None:
                    logger.info("loading_embedding_model", model=self._model_name)
                    try:
                        from sentence_transformers import SentenceTransformer
                        # Device usually defaults to CPU if no GPU is available, which is perfect for Ryzen 5300U
                        self._model = SentenceTransformer(self._model_name, device="cpu")
                        logger.info("embedding_model_loaded", model=self._model_name)
                        # Derive the dimension from the loaded model instead of a
                        # hardcoded constant — swapping the model (via
                        # COMFY_EMBEDDING_MODEL) used to leave the dimension stale,
                        # so similarity scores silently mismatched the DB column.
                        self._dimension = self._model.get_sentence_embedding_dimension()
                    except Exception as e:
                        logger.error("embedding_model_load_failed", error=str(e))
                        raise RuntimeError(f"Failed to load embedding model: {e}")
        return self._model

    def generate_embedding(self, text: str) -> list[float]:
        """
        Generate an embedding for the given text.
        """
        if not text or not text.strip():
            # `_dimension` is None until the model has been loaded once, so an
            # empty text asked-for first would fall back to a hardcoded 384 —
            # and 384 is wrong the moment `COMFY_EMBEDDING_MODEL` selects a
            # 768-dimensional model. Force the real dimension instead; the
            # zero vector it returns is meant to be a same-shaped no-op, not a
            # 384-long no-op.
            dim = self._dimension or self._get_model().get_sentence_embedding_dimension()
            return [0.0] * dim  # Return zero vector for empty text
            
        model = self._get_model()
        try:
            # Generate embedding
            embedding = model.encode(text, convert_to_numpy=True)
            return embedding.tolist()
        except Exception as e:
            logger.error("embedding_generation_failed", error=str(e))
            raise RuntimeError(f"Failed to generate embedding: {e}")

    @staticmethod
    def _is_blank(text: str) -> bool:
        return not text or not str(text).strip()

    def generate_embeddings(self, texts: list[str]) -> list[list[float]]:
        """Generate embeddings for a list of texts in batch.

        Blank entries must produce the same zero vector `generate_embedding`
        returns for one blank string. Encoding them as real text produced a
        non-zero "no-op" vector, so a caller that mixed the single and batch
        paths stored a bogus vector for the blank entry.
        """
        if not texts:
            return []

        keep = [i for i, text in enumerate(texts) if not self._is_blank(text)]
        if not keep:
            dim = self._dimension or self._get_model().get_sentence_embedding_dimension()
            self._dimension = dim
            return [[0.0] * dim for _ in texts]

        model = self._get_model()
        try:
            encoded = model.encode([texts[i] for i in keep], convert_to_numpy=True)
        except Exception as e:
            logger.error("batch_embedding_generation_failed", error=str(e))
            raise RuntimeError(f"Failed to generate batch embeddings: {e}")

        vectors = [[float(v) for v in row] for row in encoded]
        out = [[0.0] * len(vectors[0]) for _ in texts]
        for slot, vector in zip(keep, vectors, strict=True):
            out[slot] = vector
        return out

def get_embedding_service() -> EmbeddingService:
    """Dependency injection helper."""
    return EmbeddingService()
