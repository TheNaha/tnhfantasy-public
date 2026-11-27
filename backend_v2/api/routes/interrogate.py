"""Image interrogation and reverse prompt extraction endpoint.

Extracts prompt metadata, Danbooru tags, and descriptions from images.
Prioritizes embedded PNG chunk metadata (ComfyUI / A1111 / Civitai), falling
back to heuristics or vision model interrogation when available.
"""

import asyncio
import io
import json
import re
from typing import Any

from fastapi import APIRouter, File, Form, UploadFile
from PIL import Image
from pydantic import BaseModel

from core.exceptions import ValidationError
from core.upload_validation import (
    MAX_INPUT_SIZE_MB,
    MB,
    decode_base64_bounded,
    read_regular_file_bounded,
    read_upload_bounded,
    resolve_path_within,
)
from infrastructure.logging import api_logger
logger = api_logger()

router = APIRouter(prefix="/api/generate", tags=["generation"])


class InterrogateResponse(BaseModel):
    prompt: str
    negative_prompt: str = ""
    tags: list[str] = []
    source: str = "metadata"
    metadata: dict[str, Any] = {}


def _extract_embedded_png_info(img: Image.Image) -> dict[str, Any]:
    """Extract embedded prompt, workflow, and generation parameters from PNG info chunks."""
    result = {
        "prompt": "",
        "negative_prompt": "",
        "tags": [],
        "metadata": {},
    }

    info = getattr(img, "info", {}) or {}

    # 1. Automatic1111 / WebUI 'parameters' chunk
    if "parameters" in info and isinstance(info["parameters"], str):
        raw = info["parameters"]
        parts = raw.split("Negative prompt:")
        prompt = parts[0].strip()
        negative_prompt = ""

        if len(parts) > 1:
            rest = parts[1]
            steps_split = re.split(r"\n\s*(?:Steps:|CFG scale:)", rest, maxsplit=1)
            negative_prompt = steps_split[0].strip()

        result["prompt"] = prompt
        result["negative_prompt"] = negative_prompt
        result["metadata"]["format"] = "automatic1111"

    # 2. ComfyUI 'prompt' or 'workflow' chunk
    elif "prompt" in info:
        try:
            prompt_data = json.loads(info["prompt"]) if isinstance(info["prompt"], str) else info["prompt"]
            if isinstance(prompt_data, dict):
                # Look for CLIPTextEncode nodes
                pos_texts = []
                neg_texts = []
                for _, node in prompt_data.items():
                    class_type = node.get("class_type", "")
                    inputs = node.get("inputs", {})
                    text = inputs.get("text", "")
                    if class_type in ("CLIPTextEncode", "CLIPTextEncodeSDXL", "BNK_CLIPTextEncodeAdvanced") and text:
                        text_str = str(text).strip()
                        # Simple heuristic for negative prompt
                        if any(k in text_str.lower() for k in ("worst quality", "low quality", "bad anatomy", "blurry")):
                            neg_texts.append(text_str)
                        else:
                            pos_texts.append(text_str)

                result["prompt"] = ", ".join(pos_texts)
                result["negative_prompt"] = ", ".join(neg_texts)
                result["metadata"]["format"] = "comfyui"
        except (json.JSONDecodeError, TypeError):
            pass

    # Extract tags from positive prompt
    if result["prompt"]:
        tag_candidates = [
            t.strip()
            for t in result["prompt"].split(",")
            if t.strip() and not t.strip().startswith("(") and not t.strip().startswith("embedding:")
        ]
        result["tags"] = tag_candidates

    return result


@router.post("/interrogate", response_model=InterrogateResponse)
async def interrogate_image(
    file: UploadFile | None = File(None),
    image_path: str | None = Form(None),
    image_data: str | None = Form(None),
):
    """Interrogate an image to extract its prompt, negative prompt, and tags.

    Input is form-encoded. It used to declare a Pydantic body model beside the
    `File`/`Form` parameters, and FastAPI did not populate it: `image_data` and
    `mode` were unreachable on every request, and a JSON client got "No image
    provided" while its body was silently ignored. `image_data` is now a real
    form field, and the dead `mode` field is gone (nothing read it).
    """
    img_bytes = None

    if file is not None:
        img_bytes = await read_upload_bounded(
            file, max_bytes=MAX_INPUT_SIZE_MB * MB, field="file"
        )
    elif image_data:
        img_bytes = decode_base64_bounded(
            image_data,
            max_bytes=MAX_INPUT_SIZE_MB * MB,
            field="image_data",
        )
    elif image_path:
        path = image_path
        # A path from the body used to be read verbatim: `{"image_path":
        # "/dev/zero"}` pinned a worker thread and RAM forever (no size cap, no
        # regular-file check), and any PNG on the host was readable through the
        # endpoint's embedded-prompt extraction. Both are bounded here, and the
        # path must resolve inside OUTPUT_DIR like the gallery images it is for.
        from config import settings as _settings

        candidate = resolve_path_within(_settings.output_dir, path, field="image")
        img_bytes = await asyncio.to_thread(
            read_regular_file_bounded,
            candidate,
            max_bytes=MAX_INPUT_SIZE_MB * MB,
            field="image",
        )

    if not img_bytes:
        raise ValidationError("No image provided. Provide a file upload, image_path, or image_data.")

    def _parse_and_extract(raw_bytes: bytes) -> tuple[dict[str, Any], tuple[int, int], str | None]:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                pil_img.load()
                info = _extract_embedded_png_info(pil_img)
                return info, pil_img.size, pil_img.format
        except Exception as exc:
            raise ValidationError(f"Could not parse image: {exc}")

    info_extracted, (width, height), img_format = await asyncio.to_thread(
        _parse_and_extract, img_bytes
    )
    if info_extracted["prompt"]:
        return InterrogateResponse(
            prompt=info_extracted["prompt"],
            negative_prompt=info_extracted["negative_prompt"],
            tags=info_extracted["tags"],
            source="embedded_metadata",
            metadata=info_extracted["metadata"],
        )

    # Fallback heuristic when no embedded metadata is present
    aspect = "landscape" if width > height else ("portrait" if height > width else "square")
    fallback_prompt = f"high quality illustration, {aspect} composition, {img_format.lower() if img_format else 'image'}"

    return InterrogateResponse(
        prompt=fallback_prompt,
        negative_prompt="low quality, blurry",
        tags=["high quality", "illustration", aspect],
        source="heuristics",
        metadata={"width": width, "height": height, "format": img_format},
    )
