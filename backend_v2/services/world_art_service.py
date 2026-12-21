"""Missing-art audit and opt-in batch generation for a World.

Extracted from `api/routes/world_vault/worlds.py` so world art orchestration
stays cohesive and testable without expanding the route module.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

from sqlmodel import Session, select

from core.entities import Character, Location, World

_NON_LIVING_KINDS = frozenset({"entity", "interface", "object", "place", "setting"})
_TAG_BASED_CHECKPOINT_TOKENS = (
    "animagine",
    "pony",
    "illustrious",
    "noobai",
    "autismmix",
    "hassaku",
    "counterfeit",
)
_MALE_CUE_RE = re.compile(r"\b(?:he|him|his|man|male|boy|gentleman|lord|king|prince|master|monk|brother|father|uncle|grandfather)\b", re.I)
_FEMALE_CUE_RE = re.compile(r"\b(?:she|her|hers|woman|female|girl|lady|queen|princess|mistress|madam|sister|mother|aunt|grandmother)\b", re.I)


def _fresh_seed() -> int:
    return secrets.randbelow(2**31 - 1) + 1


def _is_tag_based_checkpoint(checkpoint: str | None) -> bool:
    name = (checkpoint or "").lower()
    return any(tok in name for tok in _TAG_BASED_CHECKPOINT_TOKENS)


def _solo_subject_tag(text: str) -> str:
    """Best-effort danbooru subject tag without misgendering ambiguous cards."""
    male = bool(_MALE_CUE_RE.search(text))
    female = bool(_FEMALE_CUE_RE.search(text))
    if male and not female:
        return "1boy, solo"
    if female and not male:
        return "1girl, solo"
    return "solo"


def compute_missing_art(session: Session, world: World) -> dict[str, Any]:
    """Return a zero-cost preview of art assets missing for `world`."""
    locations = list(session.exec(select(Location).where(Location.world_id == world.id)).all())
    characters = list(session.exec(select(Character).where(Character.world_id == world.id)).all())

    missing_locations = [
        {"id": loc.id, "name": loc.name}
        for loc in locations
        if not (loc.image_path or "").strip()
    ]
    missing_characters = [
        {"id": ch.id, "name": ch.name}
        for ch in characters
        if not (getattr(ch, "avatar_path", None) or "").strip()
        and (getattr(ch, "presence_kind", None) or "").strip().lower() not in _NON_LIVING_KINDS
    ]
    cover_missing = not bool((getattr(world, "cover_image_path", None) or "").strip())
    map_missing = not bool((getattr(world, "map_image_path", None) or "").strip())
    return {
        "world_id": world.id,
        "world_name": world.name,
        "cover_missing": cover_missing,
        "map_missing": map_missing,
        "missing_locations": missing_locations,
        "missing_characters": missing_characters,
        "counts": {
            "cover": 1 if cover_missing else 0,
            "map": 1 if map_missing else 0,
            "locations": len(missing_locations),
            "characters": len(missing_characters),
            "total": (
                (1 if cover_missing else 0)
                + (1 if map_missing else 0)
                + len(missing_locations)
                + len(missing_characters)
            ),
        },
    }


async def queue_missing_art(
    session: Session,
    world: World,
    *,
    include_cover: bool = True,
    include_map: bool = False,
    include_locations: bool = True,
    include_characters: bool = True,
    max_jobs: int = 12,
) -> dict[str, Any]:
    """Queue image-generation jobs for missing art assets, capped by `max_jobs`."""
    from config import resolve_default_checkpoint
    from services.image_submission import submit_image_job
    from services.model_availability_service import ModelAvailabilityService

    preview = compute_missing_art(session, world)
    default_ckpt = resolve_default_checkpoint()
    try:
        checkpoint = ModelAvailabilityService(session).get_available_checkpoint(default_ckpt) or default_ckpt
    except Exception:
        checkpoint = default_ckpt
    use_tag_style = _is_tag_based_checkpoint(checkpoint)
    cap = max(1, min(int(max_jobs or 12), 25))
    queued: list[dict[str, str]] = []

    async def _enqueue(
        prompt: str,
        prefix: str,
        art_kind: str,
        extra: dict[str, Any],
        negative_prompt: str | None = None,
        *,
        width: int | None = None,
        height: int | None = None,
        steps: int | None = None,
        cfg: float | None = None,
        sampler_name: str | None = None,
        scheduler: str | None = None,
    ) -> None:
        if len(queued) >= cap:
            return
        job = await submit_image_job(
            session,
            prompt=prompt,
            negative_prompt=negative_prompt,
            checkpoint=checkpoint,
            filename_prefix=prefix,
            source="world_art",
            workspace="world",
            width=width,
            height=height,
            steps=steps,
            cfg=cfg,
            seed=_fresh_seed(),
            sampler_name=sampler_name,
            scheduler=scheduler,
            extra_metadata={"world_id": world.id, "art_kind": art_kind, **extra},
        )
        queued.append({"job_id": job.id, "art_kind": art_kind, **extra})

    _scene_neg = "text, watermark, logo, ui frame, border, signature, low quality, blurry"
    _portrait_neg = (
        "multi-panel, split screen, comic, 4koma, grid, collage, character sheet, turnaround, "
        "expression sheet, spritesheet, multiple views, multiple characters, 2girls, 2boys, 3girls, "
        "3boys, crowd, chibi, text, watermark, signature, deformed, extra limbs, cropped face, "
        "low quality, worst quality, blurry"
    )
    world_desc = (world.description or world.name or "").strip()[:260]
    if include_cover and preview["cover_missing"]:
        await _enqueue(
            f"Wide establishing landscape of {world.name}, {world_desc}, atmospheric lighting, painterly detail",
            "WorldCover",
            "cover",
            {"label": f"{world.name} (cover)"},
            negative_prompt=_scene_neg,
        )
    if include_map and preview["map_missing"]:
        await _enqueue(
            f"Illustrated fantasy cartography map of {world.name}, {world_desc}, crisp landmarks, parchment texture",
            "WorldMap",
            "map",
            {"label": f"{world.name} (map)"},
            negative_prompt="modern text, photo, ui, watermark, blurry",
        )
    if include_locations:
        for loc_info in preview["missing_locations"]:
            if len(queued) >= cap:
                break
            loc = session.get(Location, loc_info["id"])
            if loc is None:
                continue
            desc = (loc.description or loc.atmosphere or world_desc).strip()[:240]
            await _enqueue(
                f"Atmospheric environment illustration of {loc.name} in {world.name}, {desc}, cinematic lighting",
                "LocationScene",
                "location",
                {"location_id": loc.id, "label": loc.name},
                negative_prompt=_scene_neg,
            )
    if include_characters:
        for ch_info in preview["missing_characters"]:
            if len(queued) >= cap:
                break
            ch = session.get(Character, ch_info["id"])
            if ch is None:
                continue
            tags = ", ".join(list(ch.visual_tags or [])[:12])
            raw_desc = (ch.description or ch.name or "").strip()
            # Keep tag prompts compact (first sentence avoids backstory tokens biasing grids).
            short_desc = raw_desc.split(". ", 1)[0][:200]
            desc = (tags or short_desc or ch.name).strip()
            if use_tag_style:
                subject = _solo_subject_tag(f"{tags} {raw_desc}")
                prompt = (
                    f"masterpiece, high score, great score, absurdres, {subject}, "
                    f"character portrait, upper body, head and shoulders, centered, "
                    f"{desc}, expressive lighting, clean dark background, painterly illustration"
                )
                portrait_opts: dict[str, Any] = {
                    "width": 832,
                    "height": 1216,
                    "steps": 25,
                    "cfg": 5.5,
                    "sampler_name": "euler_ancestral",
                    "scheduler": "normal",
                }
            else:
                prompt = (
                    f"Single solo character portrait of {ch.name}, {desc}, centered head and shoulders, "
                    f"expressive lighting, clean dark background, painterly illustration"
                )
                portrait_opts = {"width": 832, "height": 1216}
            await _enqueue(
                prompt,
                "CharacterPortrait",
                "character",
                {"character_id": ch.id, "label": ch.name},
                negative_prompt=_portrait_neg,
                **portrait_opts,
            )

    return {
        **preview,
        "dry_run": False,
        "queued_count": len(queued),
        "capped_at": cap,
        "jobs": queued,
    }
