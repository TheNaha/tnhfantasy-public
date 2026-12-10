#!/usr/bin/env python3
"""Safe Roleplay-Only Data Reset for TNHFantasy.

Wipes all World Vault / Roleplay data (worlds, characters, chats, messages,
stories, chapters, beats, timelines, commits, locations, lorebooks, scenarios,
personas, memories, voices, world edges, graph layouts, director traces) while
STRICTLY preserving every Gallery, Image Generation, Model, Provider, Job,
Prompt, and Engine/Agent configuration table — plus every file in OUTPUT_DIR.

Usage (inside tnhfantasy-backend container):
    python scripts/reset_roleplay_data.py --dry-run
    python scripts/reset_roleplay_data.py --confirm
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Any

# Ensure backend_v2 root is importable when invoked as a script.
_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from sqlalchemy import inspect, text
from sqlmodel import Session

# Tables that MUST NOT lose a single row. Checked before and after wipe.
PROTECTED_TABLES: tuple[str, ...] = (
    "assets",
    "sessions",
    "session_assets",
    "collections",
    "collection_images",
    "asset_loras",
    "asset_tags",
    "jobs",
    "providers",
    "load_balancing_config",
    "load_balancer_state",
    "models_v2",
    "model_versions",
    "model_files",
    "model_images",
    "provider_version_status",
    "model_tags",
    "prompts",
    "deleted_file_tombstones",
)

# Engine/Director config tables preserved when keep_agents=True (default).
ENGINE_CONFIG_TABLES: tuple[str, ...] = (
    "agent_profiles",
    "agent_prompt_variants",
    "laya_question_overrides",
    "llm_model_capabilities",
)

# Roleplay tables deleted in FK-safe order (children before parents).
ROLEPLAY_DELETE_ORDER: tuple[str, ...] = (
    "director_traces",
    "world_edges",
    "graph_layouts",
    "timeline_commits",
    "timelines",
    "messages",
    "story_beats",
    "story_chapter_revisions",
    "story_chapters",
    "chats",
    "stories",
    "character_memories",
    "scenarios",
    "lorebook_entries",
    "lorebooks",
    "locations",
    "personas",
    "characters",
    "voice_models",
    "worlds",
)

# Nullable FK columns cleared first to break cyclic references cleanly.
_BREAK_CYCLES: tuple[tuple[str, str], ...] = (
    ("collections", "character_id"),
    ("chats", "timeline_id"),
    ("chats", "story_id"),
    ("stories", "timeline_id"),
    ("stories", "chat_id"),
    ("timelines", "head_commit_id"),
    ("timelines", "forked_from_commit_id"),
    ("timelines", "forked_from_timeline_id"),
    ("characters", "voice_model_id"),
    ("characters", "embedded_lorebook_id"),
    ("voice_models", "character_id"),
    ("messages", "parent_id"),
)


def _existing_tables(session: Session) -> set[str]:
    return set(inspect(session.connection()).get_table_names())


def _table_columns(session: Session, table: str) -> set[str]:
    return {col["name"] for col in inspect(session.connection()).get_columns(table)}


def _count_tables(session: Session, tables: tuple[str, ...], existing: set[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in tables:
        if table in existing:
            counts[table] = int(session.exec(text(f'SELECT COUNT(*) FROM "{table}"')).scalar() or 0)
    return counts


def _is_safe_avatar_dir(avatar_dir: str | None, output_dir: str | None) -> bool:
    if not avatar_dir:
        return False
    av = Path(avatar_dir).resolve()
    if not av.exists() or not av.is_dir():
        return False
    if output_dir:
        out = Path(output_dir).resolve()
        if av == out or out in av.parents or av in out.parents:
            return False
    return av.name in ("character_avatars", "avatars", "characters") or "avatar" in av.name.lower()


def _unlink_character_collections(session: Session, existing: set[str]) -> int:
    """Set `collections.character_id = NULL` without violating `uq_collections_global_name`.

    Multiple imports of the same character can produce several character-scoped
    collections with identical names (e.g. "Akari's Gallery"). Unlinking them
    into global scope would collide on the partial unique index
    `uq_collections_global_name (name) WHERE character_id IS NULL`, so we
    disambiguate colliding names before nulling `character_id` — preserving
    every collection and every `collection_images` row intact.
    """
    if "collections" not in existing or "character_id" not in _table_columns(session, "collections"):
        return 0

    global_names: set[str] = {
        str(row[0])
        for row in session.exec(
            text('SELECT name FROM "collections" WHERE character_id IS NULL')
        ).all()
        if row[0] is not None
    }
    linked_rows = session.exec(
        text('SELECT id, name FROM "collections" WHERE character_id IS NOT NULL ORDER BY created_at ASC, id ASC')
    ).all()

    unlinked = 0
    for col_id, col_name in linked_rows:
        base = str(col_name or "Collection")
        candidate = base
        suffix = 2
        while candidate in global_names:
            candidate = f"{base} ({suffix})"
            suffix += 1
        global_names.add(candidate)
        if candidate != base:
            session.exec(
                text('UPDATE "collections" SET name = :name, character_id = NULL WHERE id = :cid'),
                params={"name": candidate, "cid": col_id},
            )
        else:
            session.exec(
                text('UPDATE "collections" SET character_id = NULL WHERE id = :cid'),
                params={"cid": col_id},
            )
        unlinked += 1
    return unlinked


def reset_roleplay_data(
    session: Session,
    *,
    dry_run: bool = True,
    keep_agents: bool = True,
    avatar_dir: str | None = None,
    output_dir: str | None = None,
) -> dict[str, Any]:
    """Wipe all Roleplay / World Vault data while strictly preserving Gallery & Engine data.

    When `dry_run=True` (default), reports row counts without modifying anything.
    """
    existing = _existing_tables(session)
    protected_list = PROTECTED_TABLES + (ENGINE_CONFIG_TABLES if keep_agents else ())
    protected_before = _count_tables(session, protected_list, existing)
    roleplay_before = _count_tables(session, ROLEPLAY_DELETE_ORDER, existing)
    linked_collections = 0
    if "collections" in existing and "character_id" in _table_columns(session, "collections"):
        linked_collections = int(
            session.exec(text('SELECT COUNT(*) FROM "collections" WHERE character_id IS NOT NULL')).scalar() or 0
        )

    summary: dict[str, Any] = {
        "dry_run": dry_run,
        "keep_agents": keep_agents,
        "protected_before": protected_before,
        "roleplay_before": roleplay_before,
        "collections_unlinked": linked_collections,
        "deleted": {},
        "avatars_removed": 0,
        "shared_bucket_id": None,
    }

    if dry_run:
        return summary

    # 1. Break cyclic & gallery->character FK references (never deleting collections).
    _unlink_character_collections(session, existing)
    for table, col in _BREAK_CYCLES:
        if table == "collections" and col == "character_id":
            continue
        if table in existing and col in _table_columns(session, table):
            session.exec(text(f'UPDATE "{table}" SET "{col}" = NULL WHERE "{col}" IS NOT NULL'))

    # 2. Delete roleplay rows in FK-safe order.
    delete_order = list(ROLEPLAY_DELETE_ORDER)
    if not keep_agents:
        delete_order = ["agent_prompt_variants", "agent_profiles", "laya_question_overrides", *delete_order]

    deleted: dict[str, int] = {}
    for table in delete_order:
        if table not in existing:
            continue
        res = session.exec(text(f'DELETE FROM "{table}"'))
        deleted[table] = int(res.rowcount or 0)

    # 3. Verify zero protected tables lost any rows before committing.
    protected_after = _count_tables(session, protected_list, existing)
    if protected_after != protected_before:
        session.rollback()
        raise RuntimeError(
            f"Protected table counts changed during reset! before={protected_before} after={protected_after}"
        )

    # 4. Re-seed the mandatory shared/freeform bucket world so World Vault stays valid.
    from services.world_ownership import shared_bucket

    bucket = shared_bucket(session)
    session.commit()

    # 5. Remove cached character avatar subdirectories (never touching OUTPUT_DIR).
    avatars_removed = 0
    if _is_safe_avatar_dir(avatar_dir, output_dir):
        av_root = Path(avatar_dir).resolve()
        for child in list(av_root.iterdir()):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
                avatars_removed += 1
            elif child.is_file():
                child.unlink(missing_ok=True)
                avatars_removed += 1

    summary["deleted"] = deleted
    summary["protected_after"] = protected_after
    summary["avatars_removed"] = avatars_removed
    summary["shared_bucket_id"] = bucket.id
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset Roleplay / World Vault data while preserving all Gallery data.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Preview counts without deleting anything (default).")
    group.add_argument("--confirm", action="store_true", help="Actually execute the roleplay-only reset.")
    parser.add_argument(
        "--reset-agents",
        action="store_true",
        help="Also delete agent_profiles, agent_prompt_variants, and laya_question_overrides (default: keep intact).",
    )
    args = parser.parse_args()

    dry_run = not args.confirm

    import config as app_config
    from infrastructure.database import engine

    with Session(engine) as session:
        result = reset_roleplay_data(
            session,
            dry_run=dry_run,
            keep_agents=not args.reset_agents,
            avatar_dir=getattr(app_config.settings, "character_avatar_dir", None),
            output_dir=getattr(app_config.settings, "output_dir", os.environ.get("COMFY_OUTPUT_DIR")),
        )

    mode = "DRY RUN (no changes made)" if dry_run else "EXECUTED"
    print(f"=== Roleplay-Only Data Reset [{mode}] ===")
    print(f"Collections unlinked from characters (preserved): {result['collections_unlinked']}")
    print("Roleplay rows before:")
    for tbl, cnt in result["roleplay_before"].items():
        if cnt:
            print(f"  - {tbl}: {cnt}")
    if not dry_run:
        print(f"Avatar entries removed: {result['avatars_removed']}")
        print(f"Shared bucket world ready: {result['shared_bucket_id']}")
    print("Protected Gallery/System tables (verified untouched):")
    for tbl, cnt in result["protected_before"].items():
        if cnt:
            print(f"  - {tbl}: {cnt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
