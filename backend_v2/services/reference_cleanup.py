"""Scrub cross-entity references when a World Vault entity is deleted.

Most associations are id arrays on the referencing row (`Story.character_ids`,
`Chat.active_lorebook_ids`) or bare id columns, not join tables. When an entity
is deleted, every referencing row must drop the dangling id or the vault leaks
stale references — ghost characters in stories, broken dashboard links.

World membership is the exception, and it is the one that used to leak: it was
six JSON id arrays on the `worlds` row, and only two of them (`chat_ids`,
`story_ids`) had a scrub branch here. Deleting a Character, Lorebook, Location,
Scenario or VoiceModel left its id in the array forever, and deleting a world
left every member pointing at a row that no longer existed. Membership is now
`<member>.world_id` on the member side, so the two directions need nothing in
common here: deleting a member removes its own FK with the row, and deleting a
world goes through `detach_world` (`services.world_ownership.py`). Nothing here
reaches into `worlds` at all.
"""

import json
import os
from collections.abc import Iterable

from sqlalchemy import Text, cast, or_
from sqlmodel import Session, delete, select, update

from core.entities import (
    Asset,
    Character,
    Chat,
    Collection,
    CollectionImage,
    GraphLayout,
    Lorebook,
    Location,
    Message,
    Scenario,
    SessionAsset,
    Story,
    StoryBeat,
    StoryChapter,
    StoryChapterRevision,
    VoiceModel,
    WorldEdge,
)
from core.sql_search import LIKE_ESCAPE_CHAR, like_contains


def _without(ids, entity_id):
    if not ids:
        return ids
    return [i for i in ids if i != entity_id]


def _scrub_json_array(session, model, field, entity_id):
    """Remove entity_id from JSON arrays using SQL-level filtering.

    Uses LIKE to find only rows that may contain the id, avoiding
    full-table scans on every delete. The pattern goes through the shared
    escaping helper: a raw `%`/`_` in the id would otherwise match unrelated
    JSON and strip the *wrong* id out of a Story's `character_ids`. Same
    helper `asset_metadata_index` and `tag_service` already use.
    """
    pattern = like_contains(f'"{entity_id}"')
    rows = session.exec(
        select(model).where(cast(getattr(model, field), Text).like(pattern, escape=LIKE_ESCAPE_CHAR))
    ).all()
    for row in rows:
        setattr(row, field, _without(getattr(row, field), entity_id))


def _scrub_stories(session, field, entity_id):
    _scrub_json_array(session, Story, field, entity_id)


def _scrub_chats(session, field, entity_id):
    _scrub_json_array(session, Chat, field, entity_id)


def _detach_from_world(session, model, entity_id):
    """No-op before a member row is deleted.

    The reference lives on the row being deleted, so it disappears with the
    row — there is nothing to scrub. This used to null `world_id` first;
    membership is NOT NULL now (migration 122), so the null write itself
    violates the constraint. Kept as the named step so call sites and the
    AST audit (`test_audit_2026_09_29b_p0`, one writer of `world_id`) hold.
    """
    return None


def _drop_graph_node(session: Session, entity_id: str) -> None:
    """Remove a world-graph node for a deleted entity.

    Matched on `entity_id` alone, not `entity_id` + `entity_type`. The column
    exists and the API accepts it, but the only consumer keys on the id
    (`RelationshipGraph` builds its map with `map.set(n.entity_id, ...)`), so
    the type half of the row's unique constraint is write-only: two rows can
    share one entity under different types and the read picks arbitrarily.
    Matching on both would leave whichever spelling disagreed behind.
    """
    for layout in session.exec(select(GraphLayout).where(GraphLayout.entity_id == entity_id)).all():
        session.delete(layout)


def _drop_edges_for_entity(session: Session, entity_id: str) -> None:
    """Remove stored graph edges where `entity_id` is either endpoint.

    An entity delete must not leave edges pointing at a row that no longer
    exists. Matches on either endpoint because the relationship is directed in
    storage but the scrub is symmetric.
    """
    for edge in session.exec(
        select(WorldEdge).where((WorldEdge.source_entity_id == entity_id) | (WorldEdge.target_entity_id == entity_id))
    ).all():
        session.delete(edge)


def scrub_entity_references(session: Session, kind: str, entity_id: str) -> None:
    """Remove `entity_id` from every reference to a deleted entity of `kind`.

    An unknown `kind` is a silent no-op, which is itself a trap: both delete
    routes below pass `"chat"` and `"story"`, and before those branches existed
    the whole `if/elif` chain fell through for them. Nothing raised, nothing
    logged, and the vault quietly accumulated dangling rows — so this asserts
    on the unknown case instead of ignoring it.
    """
    if kind == "character":
        _scrub_stories(session, "character_ids", entity_id)
        _scrub_chats(session, "additional_character_ids", entity_id)
        for chat in session.exec(select(Chat).where(Chat.character_id == entity_id)).all():
            chat.character_id = None
        for msg in session.exec(select(Message).where(Message.character_id == entity_id)).all():
            msg.character_id = None
        # Generated images are attributed to a character in the gallery, the
        # statistics rollups and the scoped file listings. `Asset.character_id`
        # is a bare column with no FK, so nothing rejects the delete — the id
        # just survived and kept counting for a character that no longer exists.
        # The story branch already does this for `Asset.story_id`.
        for asset in session.exec(select(Asset).where(Asset.character_id == entity_id)).all():
            asset.character_id = None
        # `Character.collections` used to carry `cascade="all, delete-orphan"`,
        # so the ORM hard-deleted every album scoped to the character (and its
        # CollectionImage rows) while the images survived — the same data-loss
        # shape the `chats` relationship was explicitly fixed for. The album is
        # kept as an unscoped one.
        for collection in session.exec(select(Collection).where(Collection.character_id == entity_id)).all():
            collection.character_id = None
        # voice_models.character_id is a NOT-NULL-blocking FK with no ON DELETE
        # clause, so leaving it set made delete_character fail with an
        # IntegrityError.  Detach the voice models instead of deleting them.
        for voice in session.exec(select(VoiceModel).where(VoiceModel.character_id == entity_id)).all():
            voice.character_id = None
        _detach_from_world(session, Character, entity_id)
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
        # Scenario.character_id (the card's greeting group owner) is an FK:
        # deleting the character must detach its group rows first or the
        # delete dies on the constraint. The rows stay as world scenarios:
        # they are the world's openings, not the character's private rows.
        for scen in session.exec(select(Scenario).where(Scenario.character_id == entity_id)).all():
            scen.character_id = None
    elif kind == "lorebook":
        _scrub_stories(session, "lorebook_ids", entity_id)
        _scrub_chats(session, "active_lorebook_ids", entity_id)
        for character in session.exec(select(Character).where(Character.embedded_lorebook_id == entity_id)).all():
            character.embedded_lorebook_id = None
        # `Character.lorebook_ids` is the character's own link to the vault's
        # library, distinct from `embedded_lorebook_id` — the SillyTavern
        # `character_book` that arrived inside an imported card and is
        # round-tripped on export. Only the explicit link is scrubbed. It is
        # read on every prompt build, so a dangling id would be a per-turn
        # lookup that silently finds nothing rather than a visible error.
        #
        # `_scrub_json_array` rather than `select(Character)`: this loop loaded
        # every character row in the vault to test one JSON array, on the delete
        # path, three lines below the helper that already does this correctly.
        _scrub_json_array(session, Character, "lorebook_ids", entity_id)
        _detach_from_world(session, Lorebook, entity_id)
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
    elif kind == "voice":
        for character in session.exec(select(Character).where(Character.voice_model_id == entity_id)).all():
            character.voice_model_id = None
        for chat in session.exec(select(Chat).where(Chat.tts_voice_id == entity_id)).all():
            chat.tts_voice_id = None
        _detach_from_world(session, VoiceModel, entity_id)
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
    elif kind == "scenario":
        for story in session.exec(select(Story).where(Story.scenario_id == entity_id)).all():
            story.scenario_id = None
        for chat in session.exec(select(Chat).where(Chat.scenario_id == entity_id)).all():
            chat.scenario_id = None
        _detach_from_world(session, Scenario, entity_id)
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
    elif kind == "persona":
        for chat in session.exec(select(Chat).where(Chat.persona_id == entity_id)).all():
            chat.persona_id = None
        for story in session.exec(select(Story).where(Story.persona_id == entity_id)).all():
            story.persona_id = None
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
    elif kind == "world":
        # Delegates rather than repeating. Covers all seven member tables —
        # deleting a world used to leave Character, Lorebook, Location,
        # Scenario and VoiceModel rows pointing at a world that no longer
        # existed, because the arrays on the `worlds` row died with it and
        # nothing on the member side moved.
        from services.world_ownership import detach_world

        detach_world(session, entity_id)
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
    elif kind == "location":
        _scrub_stories(session, "location_ids", entity_id)
        for chat in session.exec(select(Chat).where(Chat.location_id == entity_id)).all():
            chat.location_id = None
        _detach_from_world(session, Location, entity_id)
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
    elif kind == "chat":
        # Direct SQL DELETE and a flush, ahead of the route's `session.delete(chat)`.
        # The ORM unit of work is free to issue the chat DELETE before the
        # message DELETEs, and then `messages_chat_id_fkey` rejects the whole
        # transaction. It has to happen here rather than in the route because
        # this is the only place that knows the whole reference set, and the
        # route's hand-rolled copy of it had already drifted — it could not see
        # the graph layout node below.
        # The chat's timeline FIRST: its commits reference messages (the FK
        # rejects the message DELETE below on Postgres while commits exist)
        # and the timeline row itself references the chat. Forks of this
        # timeline survive with severed lineage pointers.
        from core.entities import Timeline as _Timeline
        from core.entities import TimelineCommit as _TimelineCommit

        _tl_ids = list(session.exec(select(_Timeline.id).where(_Timeline.chat_id == entity_id)).all())
        if _tl_ids:
            for _child in session.exec(select(_Timeline).where(_Timeline.forked_from_timeline_id.in_(_tl_ids))).all():
                _child.forked_from_timeline_id = None
                _child.forked_from_commit_id = None
                session.add(_child)
            session.exec(update(Chat).where(Chat.id == entity_id).values(timeline_id=None))
            session.exec(
                update(_Timeline)
                .where(_Timeline.id.in_(_tl_ids))
                .values(head_commit_id=None, forked_from_commit_id=None)
            )
            from core.entities import (
                CharacterMemory as _CharMem,
                LorebookEntry as _LoreEntry,
                TimelineEpisode as _TimelineEpisode,
            )

            session.exec(delete(_TimelineCommit).where(_TimelineCommit.timeline_id.in_(_tl_ids)))
            session.exec(delete(_TimelineEpisode).where(_TimelineEpisode.timeline_id.in_(_tl_ids)))
            session.exec(delete(_CharMem).where(_CharMem.timeline_id.in_(_tl_ids)))
            session.exec(delete(_LoreEntry).where(_LoreEntry.timeline_id.in_(_tl_ids)))
            session.exec(delete(_Timeline).where(_Timeline.id.in_(_tl_ids)))
            session.flush()
        from core.entities import TimelineEpisode as _ChatEp

        session.exec(delete(_ChatEp).where(_ChatEp.chat_id == entity_id))
        session.exec(delete(Message).where(Message.chat_id == entity_id))
        session.flush()
        # Provenance: a story exported FROM this chat points at it. The link
        # is dropped rather than the story, because the story is the surviving
        # work — it has chapters the chat never had.
        for story in session.exec(select(Story).where(Story.chat_id == entity_id)).all():
            story.chat_id = None
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
    elif kind == "story":
        # Everything here cascades by hand because the schema cannot be relied
        # on: `story_beats.chapter_id` has a foreign key only where
        # `create_all` built the table (migration 092 wrote a bare column), and
        # neither table has an ON DELETE rule; revisions carry CASCADE only where
        # migration 059 added it. Deleting the rows explicitly makes a fresh and
        # a migrated volume behave the same, and stops a legacy volume from
        # orphaning beats under a chapter id that can be reused.
        # The story's timeline FIRST (commits reference beats; the timeline
        # row references the story). Forks survive, lineage severed.
        from core.entities import Timeline as _Timeline2
        from core.entities import TimelineCommit as _TimelineCommit2

        _stl_ids = list(session.exec(select(_Timeline2.id).where(_Timeline2.story_id == entity_id)).all())
        if _stl_ids:
            for _child in session.exec(
                select(_Timeline2).where(_Timeline2.forked_from_timeline_id.in_(_stl_ids))
            ).all():
                _child.forked_from_timeline_id = None
                _child.forked_from_commit_id = None
                session.add(_child)
            session.exec(update(Story).where(Story.id == entity_id).values(timeline_id=None))
            session.exec(
                update(_Timeline2)
                .where(_Timeline2.id.in_(_stl_ids))
                .values(head_commit_id=None, forked_from_commit_id=None)
            )
            from core.entities import (
                CharacterMemory as _CharMem2,
                LorebookEntry as _LoreEntry2,
                TimelineEpisode as _TimelineEpisode2,
            )

            session.exec(delete(_TimelineCommit2).where(_TimelineCommit2.timeline_id.in_(_stl_ids)))
            session.exec(delete(_TimelineEpisode2).where(_TimelineEpisode2.timeline_id.in_(_stl_ids)))
            session.exec(delete(_CharMem2).where(_CharMem2.timeline_id.in_(_stl_ids)))
            session.exec(delete(_LoreEntry2).where(_LoreEntry2.timeline_id.in_(_stl_ids)))
            session.exec(delete(_Timeline2).where(_Timeline2.id.in_(_stl_ids)))
            session.flush()
        chapter_ids = list(session.exec(select(StoryChapter.id).where(StoryChapter.story_id == entity_id)).all())
        if chapter_ids:
            session.exec(delete(StoryBeat).where(StoryBeat.chapter_id.in_(chapter_ids)))
            session.exec(delete(StoryChapterRevision).where(StoryChapterRevision.chapter_id.in_(chapter_ids)))
        session.flush()
        # The images themselves stay. `Asset.story_id` is a bare column with no
        # FK, and an orphaned gallery entry is worse than an untagged one, so
        # the tag is dropped and the picture survives.
        for asset in session.exec(select(Asset).where(Asset.story_id == entity_id)).all():
            asset.story_id = None
        # Provenance: a chat started FROM this story points at it. The chat
        # survives — it is the live play-session — so only the link is dropped.
        for chat in session.exec(select(Chat).where(Chat.story_id == entity_id)).all():
            chat.story_id = None
        _drop_graph_node(session, entity_id)
        _drop_edges_for_entity(session, entity_id)
    else:
        raise ValueError(f"scrub_entity_references: unknown entity kind {kind!r}")


def asset_reference_spellings(rel_path: str, assets: Iterable[Asset]) -> tuple[set[str], set[str]]:
    """Every string form that may name a deleted output file.

    Returns `(paths, filenames)`. `paths` are the complete-key spellings a
    stored reference can use (the index's `relative_path`, and the same with a
    leading separator); `filenames` are bare names, which is the collection
    table may also use.

    The matched `Asset` rows are included because the gallery deletes by
    basename: the request says `foo.png` while `Message.image_path` and
    `StoryChapter.image_paths` hold `story/<id>/foo.png`. Scrubbing only the
    string the client sent would leave every real reference dangling, which is
    the bug this exists to fix.

    `assets` must be only the rows whose file is **actually gone**. The basename
    fallback in `_soft_delete_assets` also matches a copy of the same file under
    another workspace (the dashboard's "Copy Asset" writes a second row with the
    same `filename`), and scrubbing that row's references would destroy a
    reference to a file that still exists.
    """
    paths: set[str] = set()
    filenames: set[str] = set()

    def _add(value: str | None) -> None:
        if not value:
            return
        cleaned = str(value).lstrip("/\\")
        if not cleaned:
            return
        paths.add(cleaned)
        paths.add("/" + cleaned)
        basename = os.path.basename(cleaned)
        if basename:
            filenames.add(basename)

    _add(rel_path)
    for asset in assets:
        _add(asset.relative_path)
        _add(asset.filename)
    return paths, filenames


def _json_text_spellings(value: str) -> tuple[str, str]:
    """The two textual forms a string can take inside a stored JSON document.

    SQLAlchemy binds a JSON value through `json.dumps`, whose default
    `ensure_ascii=True` escapes every non-ASCII codepoint: `café.png` is stored
    as `caf\\u00e9.png`. A LIKE prefilter built from the literal text therefore
    never matches a chapter holding a non-ASCII filename, and the reference is
    silently kept. Both spellings are searched.
    """
    escaped = json.dumps(value)[1:-1]
    return value, escaped


def scrub_deleted_asset_paths(
    session: Session,
    paths: Iterable[str],
    filenames: Iterable[str] = (),
    asset_ids: Iterable[str] = (),
) -> dict[str, int]:
    """Drop references to output files that are no longer on disk.

    Deleting a gallery file soft-deletes the `Asset` row, but four other places
    name the same file and nothing touched them, so a deleted image kept a
    broken `<img>` in the chat thread, a panel in the chapter's illustration tab,
    a tile in every collection that contained it and a wrong count on the
    dashboard's session strip — for as long as the row survived, which is
    forever.

    Matching is exact on the stored string (see `asset_reference_spellings`);
    it deliberately does not use `endswith`, which is how an earlier version of
    `_soft_delete_assets` matched `abc.png` against `notabc.png`.

    `asset_ids` additionally refreshes the generation sessions those rows were
    members of. `SessionRepository` denormalises `image_count`, `start_at`,
    `end_at` and `thumbnail` onto the session row and recomputes them on every
    membership change, which is a deliberate design — but an *asset* deletion is
    not a membership change, so the dashboard's session strips kept counting the
    deleted image and kept using it as the cover until the next detect run.

    Called by `api/routes/files._soft_delete_assets`, which is the single choke
    point for "this output file is gone" — the single-file route, the batch
    route, the move that found its source missing. The caller must have flushed
    the `deleted_at` stamps, since the session recompute filters on them.
    """
    path_set = {str(p).lstrip("/\\") for p in paths if p} | {f"/{str(p).lstrip('/\\')}" for p in paths if p}
    path_set.discard("")
    path_set.discard("/")
    name_set = {str(f) for f in filenames if f}
    # A collection entry may hold either the bare filename or the indexed
    # relative path: `world_integration_service` writes the relative path for
    # every chat image, so matching the bare name alone missed those rows.
    album_keys = path_set | name_set
    id_set = {str(a) for a in asset_ids if a}
    if not path_set and not album_keys and not id_set:
        return {"chapters": 0, "messages": 0, "collection_images": 0, "sessions": 0, "worlds": 0, "locations": 0}

    chapters = 0
    if path_set:
        # Narrow with SQL first: `image_paths` is a JSON column, so the LIKE
        # prefilters rows that may contain one of the paths and the exact
        # membership test below decides. Same shape `_scrub_json_array` uses,
        # with the same escaping helper, plus the ASCII-escaped spelling the
        # JSON serialiser actually stores.
        patterns = sorted({spelling for path in path_set for spelling in _json_text_spellings(path)})
        matches = session.exec(
            select(StoryChapter).where(
                or_(
                    *[
                        cast(StoryChapter.image_paths, Text).like(
                            like_contains(f'"{pattern}"'), escape=LIKE_ESCAPE_CHAR
                        )
                        for pattern in patterns
                    ]
                )
            )
        ).all()
        for chapter in matches:
            current = list(chapter.image_paths or [])
            kept = [path for path in current if str(path) not in path_set]
            if len(kept) != len(current):
                # Reassign rather than mutate: an in-place change inside a
                # `MutableList` column does not persist.
                chapter.image_paths = kept
                session.add(chapter)
                chapters += 1

    messages = 0
    if path_set:
        for message in session.exec(select(Message).where(Message.image_path.in_(sorted(path_set)))).all():
            message.image_path = None
            session.add(message)
            messages += 1

    # Also scrub Location.image_path and World cover/map artwork when an output
    # image is deleted, so cards never render broken <img> references.
    worlds = 0
    locations = 0
    if path_set:
        from core.entities import Location, World

        sorted_paths = sorted(path_set)
        for loc in session.exec(select(Location).where(Location.image_path.in_(sorted_paths))).all():
            loc.image_path = None
            session.add(loc)
            locations += 1
        for world in session.exec(
            select(World).where(
                or_(World.cover_image_path.in_(sorted_paths), World.map_image_path.in_(sorted_paths))
            )
        ).all():
            changed = False
            if world.cover_image_path in path_set:
                world.cover_image_path = None
                changed = True
            if world.map_image_path in path_set:
                world.map_image_path = None
                changed = True
            if changed:
                session.add(world)
                worlds += 1

    collection_images = 0
    if album_keys:
        result = session.execute(delete(CollectionImage).where(CollectionImage.image_filename.in_(sorted(album_keys))))
        collection_images = int(getattr(result, "rowcount", 0) or 0)

    sessions = 0
    if id_set:
        # The member rows are kept (a soft-deleted asset stays a member on
        # purpose — see `SessionRepository`), so only the denormalised columns
        # need to catch up.
        affected = {
            row
            for row in session.exec(
                select(SessionAsset.session_id).where(SessionAsset.asset_id.in_(sorted(id_set)))
            ).all()
            if row
        }
        if affected:
            from infrastructure.repositories.session_repo import SessionRepository
            from core.entities import Session as GenerationSession

            repo = SessionRepository(session)
            for session_id in sorted(affected):
                row = session.get(GenerationSession, session_id)
                if row is None or row.deleted_at is not None:
                    continue
                session.add(repo.recompute_bounds(row))
                sessions += 1

    return {
        "chapters": chapters,
        "messages": messages,
        "collection_images": collection_images,
        "sessions": sessions,
        "worlds": worlds,
        "locations": locations,
    }
