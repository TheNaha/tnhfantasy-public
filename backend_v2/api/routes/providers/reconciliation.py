# Provider routes - Complete implementation with feature parity to backend_v1
#
# KEY ENDPOINTS:
#   GET    /api/v2/providers              – List all configured providers
#   POST   /api/v2/providers              – Register a new provider
#   GET    /api/v2/providers/{id}         – Get provider details
#   PATCH  /api/v2/providers/{id}         – Update provider config/credentials
#   DELETE /api/v2/providers/{id}         – Remove provider + cascade status records
#   GET    /api/v2/providers/load-balancing – Current LB strategy
#   PUT    /api/v2/providers/load-balancing – Update LB strategy
#   POST   /api/v2/providers/{id}/reconcile – Trigger model sync
import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlmodel import Session

from api.deps import (
    get_provider_lifecycle_service,
    get_session,
)
from core.exceptions import ProviderError, ValidationError
from infrastructure.logging import api_logger

logger = api_logger()


router = APIRouter()


# `GET /api/v2/providers/model-cache` and
# `GET /api/v2/providers/model-cache/{directory}` are GONE (2026-10-21).
#
# They were two of the four implementations of the same 1.53 MB model dump
# (`/api/v2/models/` and `/api/v2/providers/model-cache` were byte-identical),
# and all four had zero callers.


# ============================================================================
# MODEL RECONCILIATION ENDPOINTS
# ============================================================================


@router.post("/{provider_id}/reconcile")
async def reconcile_provider(
    provider_id: str, force: bool = False, quick_sync: bool = False, lifecycle=Depends(get_provider_lifecycle_service)
):
    """Trigger model reconciliation for a provider."""
    try:
        result = await lifecycle.trigger_reconciliation(provider_id, force=force, quick_sync=quick_sync)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 409:
            raise ValidationError("Reconciliation already running in worker") from exc
        raise ProviderError(provider_id, f"Worker error: {exc!s}") from exc
    except httpx.HTTPError as exc:
        # A worker that is down or unreachable is a 502, not a 500: re-wrapping
        # ProviderError as ComfyError used to downgrade it to "server bug" and
        # drop the code the client retries on.
        raise ProviderError(provider_id, f"Failed to reach worker: {exc!s}") from exc

    if result.get("status") == "already_running":
        raise ValidationError(result.get("message", "Reconciliation already in progress"))
    return result


@router.get("/{provider_id}/reconciliation-status")
async def get_reconciliation_status(provider_id: str, lifecycle=Depends(get_provider_lifecycle_service)):
    """Get current reconciliation status for a provider."""
    try:
        return await lifecycle.get_reconciliation_status(provider_id)
    except httpx.HTTPStatusError as exc:
        raise ProviderError(provider_id, "Failed to get reconciliation status") from exc


class DownloadProviderModelsRequest(BaseModel):
    file_ids: list[str] = []
    model_ids: list[str] = []


@router.post("/{provider_id}/models/download")
async def download_provider_models(
    provider_id: str,
    request: DownloadProviderModelsRequest,
    lifecycle=Depends(get_provider_lifecycle_service),
    session: Session = Depends(get_session),
):
    """Trigger targeted download of specific model files to a provider."""
    # Both lists feed an `IN (...)` and a per-file download request, so they are
    # capped at the boundary like every other batch route.
    from core.upload_validation import require_batch_size

    require_batch_size(request.file_ids, field="file_ids")
    require_batch_size(request.model_ids, field="model_ids")
    file_ids = list(request.file_ids)
    if request.model_ids:
        from core.entities import ModelFile, ModelVersion
        from sqlmodel import select

        stmt = (
            select(ModelFile.id)
            .join(ModelVersion, ModelFile.version_id == ModelVersion.id)
            .where(
                ModelVersion.model_id.in_(request.model_ids),  # type: ignore
                ModelVersion.is_enabled == True,
                ModelFile.download_url != None,
                ModelFile.download_url != "",
            )
        )
        resolved_file_ids = [fid for fid in session.exec(stmt).all() if fid]
        file_ids.extend([f for f in resolved_file_ids if f not in file_ids])

    if not file_ids:
        raise ValidationError("At least one valid file_id or model_id is required")

    try:
        result = await lifecycle.trigger_model_downloads(provider_id, file_ids)
    except ProviderError:
        # `trigger_model_downloads` raises ProviderError for ordinary conditions
        # ("only providers with a reachable in-process engine support
        # downloads"). Re-wrapping it as ComfyError — which is what the sibling
        # `/{id}/reconcile` route above was already fixed for — downgraded that
        # to a 500 with no `code`, so clicking "Download to provider" on a
        # direct/remote provider read as a server bug.
        raise
    return result
