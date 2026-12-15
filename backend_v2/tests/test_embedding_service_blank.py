"""Blank-text handling must be identical in the single and batch embed paths.

The autouse `_stub_embeddings` fixture replaces both methods for the rest of the
suite, so the real implementation is captured at import time here.
"""
import services.embedding_service as embedding_module

_REAL_BATCH = embedding_module.EmbeddingService.generate_embeddings


class _FakeModel:
    def encode(self, texts, **kwargs):  # noqa: ARG002 — accept normalize_embeddings etc.
        return [[1.0, 2.0, 3.0] for _ in texts]

    def get_sentence_embedding_dimension(self) -> int:
        return 3


def _with_fake_model(call):
    service = embedding_module.EmbeddingService()
    original_model, original_dimension = service._model, service._dimension
    service._model = _FakeModel()
    service._dimension = 3
    try:
        return call(service)
    finally:
        service._model = original_model
        service._dimension = original_dimension


def test_blank_entries_get_a_zero_vector_not_an_encoding():
    out = _with_fake_model(lambda svc: _REAL_BATCH(svc, ["", "hello", "   "]))

    assert out[0] == [0.0, 0.0, 0.0]
    assert out[1] == [1.0, 2.0, 3.0]
    assert out[2] == [0.0, 0.0, 0.0]
    assert len(out) == 3


def test_all_blank_batch_still_returns_one_vector_per_item():
    out = _with_fake_model(lambda svc: _REAL_BATCH(svc, ["", ""]))

    assert out == [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
