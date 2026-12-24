"""World Architect & Onboarding API routes (`/api/v2/world-vault/onboarding/*`)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlmodel import Session

from api.deps import get_session
from core.entities import Chat, Character, Location, Message, MessageKind, MessageRole, Scenario, World
from core.exceptions import NotFoundError, ValidationError
from core.upload_validation import (
    MAX_CARD_SIZE_MB,
    inspect_image,
    read_upload_bounded,
    require_declared_size,
    resolve_path_within,
)
from services.chat_utils import resolve_scenario_defaults, substitute_tavern_vars
from services.world_onboarding_service import (
    CROSSOVER_ARCHETYPES,
    analyze_card_for_onboarding,
    analyze_document_for_world,
    analyze_existing_character_for_onboarding,
    analyze_image_to_state,
    commit_chat_to_world_canon,
    commit_world_blueprint,
    compile_chat_to_story,
    enrich_blueprint_stage,
    enrich_individual_field,
    extract_scenarios_from_card_data,
    extract_statekeeper_turn0_section,
    extract_visual_tags_section,
    extract_world_lore_section,
    fast_travel_chat,
    generate_world_crossover,
    ingest_long_document_chained,
    run_world_tick,
)
from services.world_ownership import link_to_world

router = APIRouter()

MAX_ONBOARDING_FILE_BYTES = MAX_CARD_SIZE_MB * 1024 * 1024


class AnalyzeExistingCharacterRequest(BaseModel):
    use_vision: bool = True


class AnalyzeTextStoryRequest(BaseModel):
    # JSON routes have no body-size cap; a multi-MB paste would also stall
    # the loop in the sync chunk/word processing downstream. 2M chars is far
    # above any real story text and matches the document-upload budget class.
    raw_text: str = Field(max_length=2_000_000)
    title: Optional[str] = None


class ExtractScenariosRequest(BaseModel):
    char_name: str
    scenario_text: Optional[str] = ""
    first_mes: Optional[str] = ""
    alternate_greetings: List[str] = Field(default_factory=list)
    default_location: Optional[str] = "Starting Area"
    default_time: Optional[str] = "Evening"
    use_llm: bool = True


class ExtractVisualTagsRequest(BaseModel):
    char_name: str
    description: Optional[str] = ""
    personality: Optional[str] = ""
    avatar_base64: Optional[str] = None
    existing_tags: List[str] = Field(default_factory=list)
    use_vision: bool = True


class ExtractStatekeeperRequest(BaseModel):
    char_name: str
    description: Optional[str] = ""
    personality: Optional[str] = ""
    scenario_text: Optional[str] = ""
    first_mes: Optional[str] = ""
    default_location: Optional[str] = None
    default_time: Optional[str] = None
    locked_fields: List[str] = Field(default_factory=list)
    current_state: Dict[str, Any] = Field(default_factory=dict)


class ExtractWorldLoreRequest(BaseModel):
    char_name: str
    description: Optional[str] = ""
    scenario_text: Optional[str] = ""
    first_mes: Optional[str] = ""
    character_book: Optional[Dict[str, Any]] = None
    existing_locations: List[Dict[str, Any]] = Field(default_factory=list)
    locked_fields: List[str] = Field(default_factory=list)


class EnrichFieldRequest(BaseModel):
    field_name: str
    current_value: str
    char_name: Optional[str] = ""
    context: Optional[str] = ""
    instruction: Optional[str] = "Enrich and expand while maintaining core tone and voice."


class EnrichStageRequest(BaseModel):
    stage: str
    blueprint: Dict[str, Any] = Field(default_factory=dict)


class IngestStoryChainedRequest(BaseModel):
    raw_text: str = Field(max_length=2_000_000)
    title: Optional[str] = None
    chunk_size_words: int = Field(default=3500, ge=100, le=50_000)
    overlap_words: int = Field(default=200, ge=0, le=10_000)


class CrossoverPreviewRequest(BaseModel):
    traveler_character_ids: List[str] = Field(default_factory=list)
    target_world_id: str
    archetype: str = "rift_portal"
    target_location_id: Optional[str] = None
    resident_character_ids: List[str] = Field(default_factory=list)
    custom_premise: Optional[str] = None
    commit_immediately: bool = False


class CommitBlueprintRequest(BaseModel):
    source_type: str | None = None
    persona_archetypes: list[dict] = Field(default_factory=list)
    analysis_meta: dict = Field(default_factory=dict)
    interactive_launch: bool = False
    world: Dict[str, Any] = Field(default_factory=dict)
    characters: List[Dict[str, Any]] = Field(default_factory=list)
    secondary_npcs: List[Dict[str, Any]] = Field(default_factory=list)
    locations: List[Dict[str, Any]] = Field(default_factory=list)
    location_connections: List[Dict[str, Any]] = Field(default_factory=list)
    scenarios: List[Dict[str, Any]] = Field(default_factory=list)
    persona: Dict[str, Any] = Field(default_factory=dict)
    lorebook: Dict[str, Any] = Field(default_factory=dict)
    relationships: List[Dict[str, Any]] = Field(default_factory=list)
    initial_state_snapshot: Dict[str, Any] = Field(default_factory=dict)
    story_seed_content: Optional[str] = None
    launch_chat: bool = True
    launch_story: bool = False


class CompileStoryRequest(BaseModel):
    title: Optional[str] = None


class WorldTickRequest(BaseModel):
    time_advance_label: str = "+1 Day"
    active_chat_id: Optional[str] = None
    timeline_id: Optional[str] = None


class ReverseVisionRequest(BaseModel):
    image_path: Optional[str] = None
    image_base64: Optional[str] = None


class FastTravelRequest(BaseModel):
    location_id: Optional[str] = None
    location_name: Optional[str] = None
    time_of_day: Optional[str] = None


class VisualizeItemRequest(BaseModel):
    item_name: str
    branch_id: Optional[str] = None


@router.get("/archetypes")
def list_crossover_archetypes():
    """Return available World Crossover / Transmigration archetypes."""
    return {
        "archetypes": [
            {"id": key, "label": val["label"], "summary": val["summary"]} for key, val in CROSSOVER_ARCHETYPES.items()
        ]
    }


@router.get("/templates")
def list_world_templates():
    """Return available world starter-pack templates.

    Each template includes world, characters, locations, lorebooks,
    scenarios, and stories pre-populated for a genre.
    """
    # NOTE: `api/templates_data/`, not `api/data/templates/` — the repo-wide
    # `data/` gitignore would keep the starter packs out of version control
    # (which is how they stayed missing and always returned []).
    template_dir = Path(__file__).resolve().parent.parent.parent / "templates_data"
    templates = []
    if template_dir.is_dir():
        for path in sorted(template_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text())
                templates.append(
                    {
                        "id": data.get("id", path.stem),
                        "name": data.get("name", path.stem),
                        "description": data.get("description", ""),
                        "genre": data.get("genre", ""),
                        "tags": data.get("tags", []),
                    }
                )
            except (json.JSONDecodeError, OSError):
                continue
    return {"templates": templates}


@router.post("/analyze-card")
async def analyze_card_endpoint(
    file: UploadFile = File(...),
    use_vision: bool = Form(True),
    session: Session = Depends(get_session),
):
    """Upload a SillyTavern card (.png, .json, .charx) and return a full WorldOnboardingBlueprint."""
    filename = file.filename or "card.png"
    if not filename.lower().endswith((".png", ".json", ".charx")):
        raise ValidationError("Only .png, .json, and .charx character cards are supported")

    require_declared_size(file, MAX_ONBOARDING_FILE_BYTES)
    payload = await read_upload_bounded(file, MAX_ONBOARDING_FILE_BYTES)
    if not payload:
        raise ValidationError("Uploaded card file is empty")

    if payload[:8] == b"\x89PNG\r\n\x1a\n":
        inspect_image(payload, field="file", label="Character card")

    return await analyze_card_for_onboarding(
        session,
        file_bytes=payload,
        filename=filename,
        use_vision=use_vision,
    )


@router.post("/analyze-character/{character_id}")
async def analyze_existing_character_endpoint(
    character_id: str,
    request: Optional[AnalyzeExistingCharacterRequest] = None,
    session: Session = Depends(get_session),
):
    """Analyze an already-imported Character and build an editable WorldOnboardingBlueprint."""
    req = request or AnalyzeExistingCharacterRequest()
    return await analyze_existing_character_for_onboarding(
        session,
        character_id=character_id,
        use_vision=req.use_vision,
    )


@router.post("/analyze-document")
async def analyze_document_endpoint(
    file: Optional[UploadFile] = File(None),
    raw_text: Optional[str] = Form(None, max_length=2_000_000),
    title: Optional[str] = Form(None),
    session: Session = Depends(get_session),
):
    """Upload a story file (.pdf, .txt, .md) or paste raw text to extract a multi-character WorldOnboardingBlueprint."""
    file_bytes: Optional[bytes] = None
    filename: Optional[str] = None
    if file is not None and file.filename:
        filename = file.filename
        if not filename.lower().endswith((".pdf", ".txt", ".md", ".markdown")):
            raise ValidationError("Only .pdf, .txt, and .md story documents are supported")
        require_declared_size(file, MAX_ONBOARDING_FILE_BYTES)
        file_bytes = await read_upload_bounded(file, MAX_ONBOARDING_FILE_BYTES)

    return await analyze_document_for_world(
        session,
        file_bytes=file_bytes,
        filename=filename,
        raw_text=raw_text,
        title=title,
    )


@router.post("/analyze-story-text")
async def analyze_story_text_json_endpoint(
    request: AnalyzeTextStoryRequest,
    session: Session = Depends(get_session),
):
    """JSON body alternative for analyzing pasted story prose into a WorldOnboardingBlueprint."""
    return await analyze_document_for_world(
        session,
        raw_text=request.raw_text,
        title=request.title,
    )


@router.post("/extract-scenarios")
async def extract_scenarios_endpoint(
    request: ExtractScenariosRequest,
    session: Session = Depends(get_session),
):
    """Extract and refine Scenarios from card greetings."""
    return await extract_scenarios_from_card_data(
        session,
        char_name=request.char_name,
        scenario_text=request.scenario_text or "",
        first_mes=request.first_mes or "",
        alternate_greetings=request.alternate_greetings,
        default_location=request.default_location or "Starting Area",
        default_time=request.default_time or "Evening",
        use_llm=request.use_llm,
    )


@router.post("/extract-visual-tags")
async def extract_visual_tags_endpoint(
    request: ExtractVisualTagsRequest,
    session: Session = Depends(get_session),
):
    """Generate image generation tags and wardrobe presets from avatar/description."""
    return await extract_visual_tags_section(
        session,
        char_name=request.char_name,
        description=request.description or "",
        personality=request.personality or "",
        avatar_base64=request.avatar_base64,
        existing_tags=request.existing_tags,
        use_vision=request.use_vision,
    )


@router.post("/extract-statekeeper")
async def extract_statekeeper_endpoint(
    request: ExtractStatekeeperRequest,
    session: Session = Depends(get_session),
):
    """Synthesize Turn-0 Statekeeper fields, preserving locked fields."""
    return await extract_statekeeper_turn0_section(
        session,
        char_name=request.char_name,
        description=request.description or "",
        personality=request.personality or "",
        scenario_text=request.scenario_text or "",
        first_mes=request.first_mes or "",
        default_location=request.default_location,
        default_time=request.default_time,
        locked_fields=request.locked_fields,
        current_state=request.current_state,
    )


@router.post("/extract-world-lore")
async def extract_world_lore_endpoint(
    request: ExtractWorldLoreRequest,
    session: Session = Depends(get_session),
):
    """Generate World setting, locations, and lorebook codex entries."""
    return await extract_world_lore_section(
        session,
        char_name=request.char_name,
        description=request.description or "",
        scenario_text=request.scenario_text or "",
        first_mes=request.first_mes or "",
        character_book=request.character_book,
        existing_locations=request.existing_locations,
        locked_fields=request.locked_fields,
    )


@router.post("/enrich-field")
async def enrich_field_endpoint(
    request: EnrichFieldRequest,
    session: Session = Depends(get_session),
):
    """Enrich an individual text field using LLM with heuristic fallback."""
    return await enrich_individual_field(
        session,
        field_name=request.field_name,
        current_value=request.current_value,
        char_name=request.char_name or "",
        context=request.context or "",
        instruction=request.instruction or "Enrich and expand while maintaining core tone and voice.",
    )


@router.post("/ingest-story-chained")
async def ingest_story_chained_endpoint(
    request: IngestStoryChainedRequest,
    session: Session = Depends(get_session),
):
    """Sliding-window Map-Reduce story ingestion for long texts (up to 50k+ words)."""
    return await ingest_long_document_chained(
        session,
        raw_text=request.raw_text,
        title=request.title,
        chunk_size_words=request.chunk_size_words,
        overlap_words=request.overlap_words,
    )


@router.post("/crossover-preview")
async def crossover_preview_endpoint(
    request: CrossoverPreviewRequest,
    session: Session = Depends(get_session),
):
    """Generate a World Crossover / Transmigration preview (and optionally launch the Crossover Chat)."""
    preview = await generate_world_crossover(
        session,
        traveler_character_ids=request.traveler_character_ids,
        target_world_id=request.target_world_id,
        archetype=request.archetype,
        target_location_id=request.target_location_id,
        resident_character_ids=request.resident_character_ids,
        custom_premise=request.custom_premise,
    )

    if request.commit_immediately:
        # Own session in the thread: the request session stays on the loop.
        launched = await asyncio.to_thread(_commit_crossover_chat_sync, request, preview)
        preview["launched_chat_id"] = launched["chat_id"]
        preview["launched_scenario_id"] = launched["scenario_id"]

    return preview


def _commit_crossover_chat_sync(
    request: CrossoverPreviewRequest,
    preview: Dict[str, Any],
) -> Dict[str, str]:
    """Own-session entry point (runs in a worker thread)."""
    from infrastructure.database import get_session_sync

    with get_session_sync() as session:
        return _commit_crossover_chat_inner(session, request, preview)


def _commit_crossover_chat_inner(
    session: Session,
    request: CrossoverPreviewRequest,
    preview: Dict[str, Any],
) -> Dict[str, str]:
    now = datetime.now(timezone.utc)
    target_world = session.get(World, request.target_world_id)
    if not target_world:
        raise NotFoundError("World", request.target_world_id)

    primary_cid = request.traveler_character_ids[0]
    primary_char = session.get(Character, primary_cid)
    if not primary_char:
        raise NotFoundError("Character", primary_cid)

    additional_cids = list(request.traveler_character_ids[1:])
    for rcid in request.resident_character_ids or []:
        if rcid not in additional_cids and rcid != primary_cid:
            additional_cids.append(rcid)

    scen_data = preview.get("scenario") or {}
    loc_data = preview.get("target_location") or {}

    # Consent at the border: every traveler (and the target location) is
    # foreign content entering the target world. Mint the directional grant
    # (idempotent) and then run the shared gate, exactly like a manual
    # attach — this path used to build the chat with no check at all.
    from services.world_ownership import assert_world_compatible, ensure_crossover_grant

    for _cid in [primary_cid, *additional_cids]:
        _char = session.get(Character, _cid)
        if _char is None:
            raise NotFoundError("Character", _cid)
        if _char.world_id and _char.world_id != target_world.id:
            ensure_crossover_grant(session, _char.world_id, target_world.id, note="Crossover timeline genesis")
        assert_world_compatible(session, _char, target_world.id, kind="Character")
    _loc_id = loc_data.get("id")
    if _loc_id:
        _loc = session.get(Location, _loc_id)
        if _loc is not None:
            if _loc.world_id and _loc.world_id != target_world.id:
                ensure_crossover_grant(session, _loc.world_id, target_world.id, note="Crossover timeline genesis")
            assert_world_compatible(session, _loc, target_world.id, kind="Location")
    session.commit()

    scen_name = str(scen_data.get("title") or f"Crossover: {primary_char.name} in {target_world.name}")[:120]
    scen_desc = str(scen_data.get("description") or "")
    scenario = Scenario(
        name=scen_name,
        description=scen_desc or None,
        prompt_template=str(scen_data.get("first_mes") or scen_desc or scen_name),
        world_id=target_world.id,
        created_at=now,
        updated_at=now,
    )
    session.add(scenario)
    session.commit()
    session.refresh(scenario)

    chat = Chat(
        name=scenario.name,
        world_id=target_world.id,
        character_id=primary_cid,
        additional_character_ids=additional_cids,
        scenario_id=scenario.id,
        location_id=loc_data.get("id"),
        story_location=scen_data.get("location_name") or loc_data.get("name"),
        story_time=scen_data.get("story_time") or loc_data.get("time") or "Dusk",
        director_enabled=True,
        state_snapshot=preview.get("initial_state_snapshot") or {},
        created_at=now,
        updated_at=now,
    )
    link_to_world(session, chat, target_world.id)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    from services import timeline_service as _ts

    _ts.create_timeline(
        session,
        world_id=target_world.id,
        kind="chat",
        chat_id=chat.id,
        name=chat.name,
        start_phase=chat.story_time,
        start_location_id=chat.location_id,
        start_location_label=chat.story_location,
    )
    session.commit()
    session.refresh(chat)

    raw_first_mes = str(scen_data.get("first_mes") or primary_char.first_mes or "").strip()
    if raw_first_mes:
        rendered = substitute_tavern_vars(
            raw_first_mes,
            char=primary_char.name or "",
            user=chat.persona_name or "User",
            persona_description=chat.persona_description or "",
            original=primary_char.description or "",
        )
        session.add(
            Message(
                chat_id=chat.id,
                role=MessageRole.CHAR,
                kind=MessageKind.CHAR,
                character_id=primary_char.id,
                content=rendered,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()

    return {"chat_id": chat.id, "scenario_id": scenario.id}


def _with_own_session(fn, /, *args, **kwargs):
    """Run a session-taking sync service fn with a fresh off-loop session.

    The request `Session` must never enter a worker thread (it is not
    thread-safe and the loop keeps using it); the service fn runs wholly
    inside `fn`'s own session and returns plain data.
    """
    from infrastructure.database import get_session_sync

    with get_session_sync() as _s:
        return fn(_s, *args, **kwargs)


@router.post("/review-card")
def review_card(request: CommitBlueprintRequest):
    """Recheck an edited draft without persisting it or invoking generation."""
    from services.world_architect.playable import prepare_card_preview

    return prepare_card_preview(request.model_dump(), initialize=False)["readiness"]


@router.post("/commit")
async def commit_blueprint_endpoint(
    request: CommitBlueprintRequest,
):
    """Commit an edited WorldOnboardingBlueprint into the World Vault."""
    payload = request.model_dump()
    return await asyncio.to_thread(_with_own_session, commit_world_blueprint, payload)


@router.post("/commit-canon/{chat_id}")
async def commit_canon_endpoint(
    chat_id: str,
):
    """Promote a Chat's Statekeeper chronology, locations, and relationships to World Vault Canon."""
    return await asyncio.to_thread(
        _with_own_session,
        commit_chat_to_world_canon,
        chat_id=chat_id,
    )


@router.post("/compile-story/{chat_id}")
async def compile_story_endpoint(
    chat_id: str,
    request: Optional[CompileStoryRequest] = None,
    session: Session = Depends(get_session),
):
    """Compile a roleplay chat into a Story Sandbox chapter."""
    req = request or CompileStoryRequest()
    return await compile_chat_to_story(
        session,
        chat_id=chat_id,
        title=req.title,
    )


@router.post("/world-tick/{world_id}")
async def world_tick_endpoint(
    world_id: str,
    request: Optional[WorldTickRequest] = None,
    session: Session = Depends(get_session),
):
    """Advance the Living World Clock and simulate off-screen NPC autonomy."""
    req = request or WorldTickRequest()
    return await run_world_tick(
        session,
        world_id=world_id,
        time_advance_label=req.time_advance_label,
        active_chat_id=req.active_chat_id,
        timeline_id=req.timeline_id,
    )


@router.post("/reverse-vision/{chat_id}")
async def reverse_vision_endpoint(
    chat_id: str,
    request: Optional[ReverseVisionRequest] = None,
    session: Session = Depends(get_session),
):
    """Sync a Chat's Statekeeper outfit, mood, and location from a generated or uploaded image."""
    req = request or ReverseVisionRequest()
    image_path = req.image_path
    if image_path:
        # A path from the body is a read-any-file primitive unless it is pinned
        # to the trees the feature is for: generated images live under
        # OUTPUT_DIR, character avatars under the avatar dir. Everything else
        # (`/proc/...`, a device node, another user's tree) is refused.
        #
        # The UI never sends this field — it asks the backend to use the chat's
        # latest image or the character's avatar — so the guard cannot break a
        # live caller.
        from config import settings as _settings

        image_path = None
        for root in (_settings.output_dir, _settings.character_avatar_dir):
            try:
                image_path = resolve_path_within(root, req.image_path, field="image")
                break
            except ValidationError:
                continue
        if not image_path:
            raise ValidationError("Image path is outside the allowed directories")
    return await analyze_image_to_state(
        session,
        chat_id=chat_id,
        image_path=image_path,
        image_base64=req.image_base64,
    )


@router.post("/fast-travel/{chat_id}")
async def fast_travel_endpoint(
    chat_id: str,
    request: FastTravelRequest,
):
    """Move a Chat to a selected World Vault Location and update the World Clock."""
    return await asyncio.to_thread(
        _with_own_session,
        fast_travel_chat,
        chat_id=chat_id,
        location_id=request.location_id,
        location_name=request.location_name,
        time_of_day=request.time_of_day,
    )


@router.post("/visualize-item/{chat_id}")
async def visualize_item_endpoint(
    chat_id: str,
    request: VisualizeItemRequest,
    session: Session = Depends(get_session),
):
    """1-Click Inventory Item Visualizer: enqueue a ComfyUI concept art illustration for an item."""
    from infrastructure.db_executor import run_db
    from services.image_submission import submit_image_job
    from services.model_availability_service import ModelAvailabilityService

    item_name = (request.item_name or "").strip()
    if not item_name:
        raise ValidationError("Item name is required")

    # The DB reads (chat/character/checkpoint resolution) run on the
    # offload pool: three sync queries inline on the event loop stalled
    # every other request for their duration. `run_db` returns plain data
    # here — no ORM object crosses the thread boundary.
    def _resolve() -> tuple[str | None, str | None, str | None, str | None]:
        # Own session: `run_db` executes on the offload pool, and the request
        # session must not enter a worker thread.
        from infrastructure.database import get_session_sync

        with get_session_sync() as db_session:
            chat = db_session.get(Chat, chat_id)
            if not chat:
                raise NotFoundError("Chat", chat_id)
            if not chat.allow_image_generation:
                raise ValidationError("Image generation is disabled for this chat")

            character = db_session.get(Character, chat.character_id) if chat.character_id else None
            checkpoint = character.checkpoint if character and character.checkpoint else None
            if not checkpoint:
                scenario_ckpt, _ = resolve_scenario_defaults(db_session, chat)
                checkpoint = scenario_ckpt
            if not checkpoint:
                checkpoint = ModelAvailabilityService(db_session).resolve_checkpoint()

            return (
                chat.story_location,
                chat.character_id,
                character.lora if character and character.lora else None,
                checkpoint,
            )

    story_location, character_id, lora, checkpoint = await run_db(_resolve)

    loc_tag = f"in {story_location}" if story_location else "dramatic dark fantasy background"
    prompt = (
        f"detailed close-up concept art of {item_name}, intricate craftsmanship, "
        f"glowing details, {loc_tag}, cinematic lighting, masterpiece, best quality, no humans"
    )

    job = await submit_image_job(
        session,
        prompt=prompt,
        checkpoint=checkpoint,
        lora=lora,
        filename_prefix="ItemVisualize",
        source="chat_image",
        workspace="chat",
        chat_id=chat_id,
        character_id=character_id,
        branch_id=request.branch_id,
        extra_metadata={"image_context": f"Inventory Item: {item_name}"},
    )
    return {
        "job_id": job.id,
        "status": "queued",
        "item_name": item_name,
        "prompt": prompt,
    }


@router.post("/enrich-stage")
async def enrich_stage_endpoint(
    request: EnrichStageRequest,
    session: Session = Depends(get_session),
):
    """Re-run one World Architect enrichment stage (`calendar`, `schedules`, `visual_prompts`, `locations`, `lore`)."""
    return await enrich_blueprint_stage(session, stage=request.stage, blueprint=request.blueprint)


class BatchOnboardingStartRequest(BaseModel):
    card_paths: list[str]
    use_vision: bool = True
    batch_id: Optional[str] = None


@router.post("/batch-start")
async def batch_onboarding_start_endpoint(request: BatchOnboardingStartRequest):
    """Start or resume a background batch card enrichment queue with disk checkpoints."""
    from pathlib import Path
    from core.upload_validation import resolve_path_within
    from services.onboarding_batch_service import start_batch_onboarding

    allowed_roots = [Path("/comfyui/Tavern-Cards"), Path("Tavern-Cards"), Path("/data/cards")]
    resolved_paths: list[str] = []
    for raw in request.card_paths or []:
        cand = Path(raw)
        ok = False
        if cand.is_absolute():
            for root in allowed_roots:
                try:
                    rp = Path(resolve_path_within(root, str(cand.relative_to(root))))
                    if rp.exists() and rp.suffix.lower() in (".png", ".json", ".charx"):
                        resolved_paths.append(str(rp))
                        ok = True
                        break
                except (ValueError, Exception):
                    continue
        else:
            for root in allowed_roots:
                try:
                    rp = Path(resolve_path_within(root, raw))
                    if rp.exists() and rp.suffix.lower() in (".png", ".json", ".charx"):
                        resolved_paths.append(str(rp))
                        ok = True
                        break
                except (ValueError, Exception):
                    continue
        if not ok:
            raise ValidationError(f"Card path not found inside allowed card directory: {raw}")
    if not resolved_paths:
        raise ValidationError("Provide at least one valid card path")
    return start_batch_onboarding(resolved_paths, use_vision=request.use_vision, batch_id=request.batch_id)


@router.get("/batch/{batch_id}")
def batch_onboarding_status_endpoint(batch_id: str):
    """Return live progress, Overseer audit scores, and per-card results for a batch job."""
    from services.onboarding_batch_service import get_batch_status

    return get_batch_status(batch_id)
