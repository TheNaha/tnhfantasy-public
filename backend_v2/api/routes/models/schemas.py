from typing import Any

from pydantic import BaseModel

# ============================================================================
# REQUEST MODELS
# ============================================================================

class AddModelRequest(BaseModel):
    """Request to add a model with selected versions."""
    civitai_data: dict[str, Any]  # Full CivitAI API response
    selected_versions: list[dict[str, Any]]  # [{version_id: str, is_default: bool}]


class SetDefaultVersionRequest(BaseModel):
    """Request to set default version."""
    version_id: str


class CheckInstalledBatchRequest(BaseModel):
    """Batch request for checking installed CivitAI models."""
    civitai_model_ids: list[int]


