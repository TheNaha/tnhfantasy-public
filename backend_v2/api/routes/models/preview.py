from fastapi import APIRouter, Response

from infrastructure.logging import model_logger
from core.exceptions import NotFoundError, ServiceUnavailableError, ValidationError
from services.model_preview_service import get_preview_deduplicated

logger = model_logger()

router = APIRouter()


@router.get("/preview/{model_id}")
async def get_model_preview_image(model_id: str, version_id: str = None, image_index: int = 0, width: int = None):
    if image_index < 0:
        raise ValidationError("image_index must be >= 0")

    image_data, content_type, cache_hit, upstream_failed = await get_preview_deduplicated(
        model_id, version_id, image_index, width
    )

    if not image_data:
        # A Civitai 5xx or timeout used to answer 404 here — the same response as
        # a model that genuinely has no preview — and the failure marker cached it
        # for PREVIEW_FAILURE_TTL_SECONDS. Only a confirmed 404 is a 404.
        if upstream_failed:
            raise ServiceUnavailableError(
                "The preview provider is unavailable", service="civitai_preview"
            )
        raise NotFoundError("Resource", "Preview image not found")

    return Response(
        content=image_data,
        media_type=content_type,
        headers={
            "Cache-Control": "public, max-age=604800, stale-while-revalidate=86400",
            "X-Cache-Source": "civitai-proxy",
            "X-Cache-Status": "hit" if cache_hit else "miss",
        }
    )
