"""Tests for safe Roleplay-Only Data Reset (preserving Gallery & Engine configs)."""

from __future__ import annotations

from sqlmodel import select

from core.entities import (
    AgentProfile,
    Asset,
    Character,
    CharacterMemory,
    Chat,
    Collection,
    CollectionImage,
    Location,
    Lorebook,
    LorebookEntry,
    Message,
    MessageRole,
    Persona,
    Prompt,
    Scenario,
    Story,
    StoryBeat,
    StoryChapter,
    World,
    WorldEdge,
)
from scripts.reset_roleplay_data import reset_roleplay_data
from services import timeline_service
from services.world_ownership import shared_bucket


def _seed_mixed_data(session):
    world = World(name="Aedros", description="Fantasy realm")
    session.add(world)
    session.flush()

    loc = Location(name="Market Square", world_id=world.id)
    session.add(loc)
    session.flush()

    book = Lorebook(name="Codex", world_id=world.id)
    session.add(book)
    session.flush()
    session.add(LorebookEntry(lorebook_id=book.id, keys=["guild"], content="Guild rules"))

    char = Character(name="Akari", world_id=world.id, embedded_lorebook_id=book.id)
    session.add(char)
    session.flush()
    session.add(CharacterMemory(character_id=char.id, content="Met in the rain"))

    persona = Persona(name="Traveler", world_id=world.id)
    session.add(persona)
    scen = Scenario(name="Rainy Alley", prompt_template="Rain falls", world_id=world.id, character_id=char.id)
    session.add(scen)
    session.flush()

    chat = Chat(name="Akari Chat", character_id=char.id, world_id=world.id, location_id=loc.id, persona_id=persona.id)
    session.add(chat)
    session.flush()
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Akari Chat")
    msg = Message(chat_id=chat.id, role=MessageRole.USER, content="Hello")
    session.add(msg)
    session.flush()
    timeline_service.append_commit(session, tl, kind="chat_turn", message_id=msg.id, summary="Hello")

    story = Story(title="Side Story", world_id=world.id, chat_id=chat.id)
    session.add(story)
    session.flush()
    chap = StoryChapter(story_id=story.id, chapter_number=1, title="Ch 1")
    session.add(chap)
    session.flush()
    session.add(StoryBeat(chapter_id=chap.id, position=0, content="Once upon a time"))
    session.add(
        WorldEdge(
            source_entity_type="world",
            source_entity_id=world.id,
            target_entity_type="location",
            target_entity_id=loc.id,
            relation_type="contains",
        )
    )

    # Gallery & Engine data that MUST survive untouched
    asset = Asset(filename="img1.png", relative_path="default/2026/img1.png", size_bytes=1234)
    session.add(asset)
    col = Collection(name="My Curated Album", character_id=char.id)
    session.add(col)
    session.flush()
    session.add(CollectionImage(collection_id=col.id, image_filename="default/2026/img1.png"))
    session.add(Prompt(name="Saved Prompt", text="masterpiece landscape"))
    session.add(
        AgentProfile(
            slug="custom_agent",
            name="Custom Agent",
            description="Test agent",
            system_prompt_template="You are a test agent.",
        )
    )
    session.commit()
    return {"world": world, "char": char, "col": col, "asset": asset}


def test_dry_run_does_not_delete_anything(session):
    _seed_mixed_data(session)
    res = reset_roleplay_data(session, dry_run=True)
    assert res["dry_run"] is True
    assert res["roleplay_before"]["characters"] == 1
    assert res["collections_unlinked"] == 1
    assert len(session.exec(select(Character)).all()) == 1
    assert len(session.exec(select(Asset)).all()) == 1


def test_confirm_wipes_roleplay_but_preserves_gallery_and_agents(session, tmp_path):
    seeded = _seed_mixed_data(session)
    avatar_dir = tmp_path / "character_avatars"
    (avatar_dir / seeded["char"].id).mkdir(parents=True)
    (avatar_dir / seeded["char"].id / "avatar.png").write_bytes(b"png")

    output_dir = tmp_path / "output"
    output_dir.mkdir()
    gallery_img = output_dir / "img1.png"
    gallery_img.write_bytes(b"gallery-image")

    # Add a second character with the exact same collection name to ensure
    # global-name disambiguation works without dropping any collection.
    char2 = Character(name="Akari Duplicate", world_id=seeded["world"].id)
    session.add(char2)
    session.flush()
    session.add(Collection(name="My Curated Album", character_id=char2.id))
    session.commit()

    res = reset_roleplay_data(
        session,
        dry_run=False,
        keep_agents=True,
        avatar_dir=str(avatar_dir),
        output_dir=str(output_dir),
    )

    assert res["dry_run"] is False
    assert res["avatars_removed"] == 1
    assert gallery_img.exists()

    # Roleplay tables empty (except the re-seeded shared bucket world)
    assert session.exec(select(Character)).all() == []
    assert session.exec(select(Chat)).all() == []
    assert session.exec(select(Message)).all() == []
    assert session.exec(select(Story)).all() == []
    assert session.exec(select(Location)).all() == []
    assert session.exec(select(Lorebook)).all() == []
    assert session.exec(select(WorldEdge)).all() == []

    worlds = session.exec(select(World)).all()
    assert len(worlds) == 1
    assert worlds[0].is_shared_bucket is True
    assert worlds[0].id == shared_bucket(session).id

    # Gallery & Engine configs 100% preserved, collections unlinked cleanly
    assets = session.exec(select(Asset)).all()
    assert len(assets) == 1
    cols = session.exec(select(Collection)).all()
    assert len(cols) == 2
    assert all(c.character_id is None for c in cols)
    assert len({c.name for c in cols}) == 2
    assert len(session.exec(select(CollectionImage)).all()) == 1
    assert len(session.exec(select(Prompt)).all()) == 1
    assert len(session.exec(select(AgentProfile)).all()) == 1
