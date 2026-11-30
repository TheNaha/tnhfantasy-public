"""Both model-file entry points must agree on which directories exist.

Two copies of the same list had drifted: `api/routes/files.py` allowed 14 model
directories for a batch delete while `services/engines/base.MODEL_DIRECTORIES`
named 17, so `models/clip_vision`, `models/ipadapter` and
`models/ultralytics/seg` were downloadable from the model manager and
impossible to delete from it. `POST /providers/models/custom` validated nothing
at all, so its `directory` reached `models/{directory}/...` — the storage path a
worker is asked to write — with no allowlist.
"""

import pytest

from core.exceptions import ValidationError


class TestBatchDeleteDirectoryAllowlist:
    @staticmethod
    def _client():
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api.error_handlers import register_exception_handlers
        from api.routes.files import router

        app = FastAPI()
        app.include_router(router)
        register_exception_handlers(app)
        return TestClient(app)

    def test_every_engine_model_directory_is_deletable(self):
        from services.engines.base import MODEL_DIRECTORIES

        client = self._client()
        for directory in MODEL_DIRECTORIES:
            response = client.post(
                "/api/batch/delete", json={"directory": directory, "files": []}
            )
            # Anything but the "Invalid directory" rejection; an empty batch is
            # its own 4xx and is fine here.
            body = response.text or ""
            assert "Invalid directory" not in body, directory

    def test_an_unknown_directory_is_still_rejected(self):
        client = self._client()
        response = client.post(
            "/api/batch/delete", json={"directory": "models/../../etc", "files": []}
        )
        assert response.status_code >= 400
        assert "Invalid directory" in response.text


class TestCustomModelDirectory:
    def test_accepts_both_spellings_and_returns_the_bare_form(self):
        from api.routes.providers.lifecycle import _validate_custom_model_directory

        assert _validate_custom_model_directory("models/loras") == "loras"
        assert _validate_custom_model_directory("loras") == "loras"
        assert _validate_custom_model_directory("  /models/vae/ ") == "vae"

    def test_accepts_the_llm_weight_directory(self):
        """GGUF weights live under `models/llm`, which is not a ComfyUI dir."""
        from api.routes.providers.lifecycle import _validate_custom_model_directory

        assert _validate_custom_model_directory("models/llm") == "llm"

    @pytest.mark.parametrize(
        "value",
        [
            "../../etc",
            "models/../vae",
            "not-a-model-dir",
            "",
            "models",
            "models/loras/../../../tmp",
        ],
    )
    def test_rejects_everything_else(self, value):
        from api.routes.providers.lifecycle import _validate_custom_model_directory

        with pytest.raises(ValidationError):
            _validate_custom_model_directory(value)
