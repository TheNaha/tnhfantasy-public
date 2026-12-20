"""Resumable Batch Card Onboarding Queue with disk-backed checkpoints & Overseer scorecard."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.exceptions import NotFoundError
from infrastructure.logging import get_logger

logger = get_logger("onboarding_batch_service")

_BATCH_TASKS: dict[str, asyncio.Task] = {}


def _batch_dir() -> Path:
    base = Path(os.environ.get("COMFY_DATA_DIR", "/data"))
    if not base.exists():
        base = Path("data")
    d = base / "onboarding_batches"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _batch_path(batch_id: str) -> Path:
    safe = "".join(ch for ch in batch_id if ch.isalnum() or ch in "-_")
    return _batch_dir() / f"{safe}.json"


def _save_state(state: dict[str, Any]) -> None:
    path = _batch_path(state["batch_id"])
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def get_batch_status(batch_id: str) -> dict[str, Any]:
    path = _batch_path(batch_id)
    if not path.exists():
        raise NotFoundError("OnboardingBatch", batch_id)
    return json.loads(path.read_text(encoding="utf-8"))


def _commit_in_own_session(blueprint: dict[str, Any]) -> dict[str, Any]:
    from infrastructure.database import get_session_sync
    from services.world_onboarding_service import commit_world_blueprint

    with get_session_sync() as commit_session:
        return commit_world_blueprint(commit_session, blueprint)


async def _run_batch_job(batch_id: str, card_paths: list[str], use_vision: bool) -> None:
    from infrastructure.database import get_session_sync
    from services.world_onboarding_service import analyze_card_for_onboarding

    state = get_batch_status(batch_id)
    state["status"] = "running"
    _save_state(state)

    for idx, cpath in enumerate(card_paths):
        item = state["items"][idx]
        if item.get("status") == "completed":
            continue
        item["status"] = "analyzing"
        item["started_at"] = datetime.now(timezone.utc).isoformat()
        _save_state(state)

        try:
            file_bytes = Path(cpath).read_bytes()
            filename = Path(cpath).name
            with get_session_sync() as session:
                bp = await analyze_card_for_onboarding(
                    session,
                    file_bytes=file_bytes,
                    filename=filename,
                    use_vision=use_vision,
                )
                item["status"] = "committing"
                meta = bp.get("analysis_meta") or {}
                item["overseer_audit"] = meta.get("overseer_audit")
                item["enrichment_report"] = meta.get("enrichment_report")
                _save_state(state)

                bp["launch_chat"] = True
                bp_world = bp.setdefault("world", {})
                if isinstance(bp_world, dict):
                    bp_world["mode"] = "create"
                    bp_world["existing_world_id"] = None
                    bp_world["auto_merge_by_name"] = False
                commit_res = await asyncio.to_thread(_commit_in_own_session, bp)

            item["status"] = "completed"
            item["world_id"] = commit_res.get("world_id")
            item["world_name"] = commit_res.get("world_name")
            item["chat_id"] = commit_res.get("chat_id")
            item["lorebook_id"] = commit_res.get("lorebook_id")
            item["completed_at"] = datetime.now(timezone.utc).isoformat()
        except Exception as exc:
            logger.warning("batch_onboarding_card_failed", batch_id=batch_id, card=cpath, error=str(exc))
            item["status"] = "failed"
            item["error"] = str(exc)[:400]
            item["completed_at"] = datetime.now(timezone.utc).isoformat()
        _save_state(state)

    failed = sum(1 for i in state["items"] if i.get("status") == "failed")
    completed = sum(1 for i in state["items"] if i.get("status") == "completed")
    state["status"] = "completed" if failed == 0 else ("partial" if completed > 0 else "failed")
    state["summary"] = {"total": len(state["items"]), "completed": completed, "failed": failed}
    _save_state(state)
    _BATCH_TASKS.pop(batch_id, None)


def start_batch_onboarding(card_paths: list[str], *, use_vision: bool = True, batch_id: str | None = None) -> dict[str, Any]:
    """Start (or resume) a background batch onboarding job over local card paths."""
    bid = batch_id or str(uuid.uuid4())
    existing = None
    if batch_id and _batch_path(batch_id).exists():
        existing = get_batch_status(batch_id)
    if existing is None:
        existing = {
            "batch_id": bid,
            "status": "queued",
            "use_vision": use_vision,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "items": [
                {"card_path": p, "filename": Path(p).name, "status": "queued"}
                for p in card_paths
            ],
        }
        _save_state(existing)

    if bid not in _BATCH_TASKS or _BATCH_TASKS[bid].done():
        task = asyncio.create_task(_run_batch_job(bid, [i["card_path"] for i in existing["items"]], use_vision))
        _BATCH_TASKS[bid] = task
    return existing
