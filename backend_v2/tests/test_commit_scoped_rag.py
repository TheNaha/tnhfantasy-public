"""Tests for Living World v3 Phase 1: commit-scoped RAG, rewind isolation,
branch lineage isolation, story location resolution, and system lens defaults.
"""

from __future__ import annotations

from sqlmodel import Session

from core.entities import (
    Character,
    CharacterMemory,
    Chat,
    Location,
    Lorebook,
    LorebookEntry,
    Story,
    TimelineEpisode,
    World,
)
from services import timeline_service
from services.chat_utils import infer_world_simulation_lenses
from services.context_builder import (
    build_context,
    build_system_prompt_sections,
    story_context_kwargs,
)
from services.rag_pipeline import search_lorebook_entries, search_memories
from services.rag_spaces_service import hybrid_rerank_episodes


def _seed_world_with_timeline(session: Session):
    w = World(name="Rewind Test World", description="A medieval city with guilds.")
    session.add(w)
    session.flush()

    loc_a = Location(name="Market Square", world_id=w.id)
    loc_b = Location(name="North Tower", world_id=w.id)
    session.add(loc_a)
    session.add(loc_b)
    session.flush()

    char = Character(
        name="Lyra",
        world_id=w.id,
        presence_kind="person",
        cast_tier="main",
        default_location="North Tower",
        schedule=[{"phase": "Midday", "location_id": loc_b.id, "activity": "Guarding the beacon"}],
    )
    lb = Lorebook(name="World Canon", world_id=w.id)
    session.add(char)
    session.add(lb)
    session.flush()

    chat = Chat(
        name="Lyra Run",
        world_id=w.id,
        character_id=char.id,
        location_id=loc_a.id,
        active_lorebook_ids=[lb.id],
    )
    session.add(chat)
    session.flush()

    tl = timeline_service.create_timeline(session, world_id=w.id, kind="chat", chat_id=chat.id, name="Main Run")
    chat.timeline_id = tl.id
    session.add(chat)
    session.commit()
    return w, loc_a, loc_b, char, lb, chat, tl


class TestCommitScopedRagAndRewind:
    def test_standard_rewind_hides_future_memories_lore_and_episodes(self, session: Session):
        w, loc_a, loc_b, char, lb, chat, tl = _seed_world_with_timeline(session)

        c1 = timeline_service.append_commit(session, tl, kind="chat_turn", summary="Turn 1")
        c2 = timeline_service.append_commit(session, tl, kind="chat_turn", summary="Turn 2")
        c3 = timeline_service.append_commit(session, tl, kind="chat_turn", summary="Turn 3")

        canon_mem = CharacterMemory(
            character_id=char.id, content="Lyra was born in the silver valley.", timeline_id=None
        )
        early_mem = CharacterMemory(
            character_id=char.id,
            content="Lyra gave the player a brass key at dawn.",
            timeline_id=tl.id,
            commit_seq=c1.seq,
            source_kind="turn",
        )
        future_mem = CharacterMemory(
            character_id=char.id,
            content="Lyra betrayed the player at midnight on the bridge.",
            timeline_id=tl.id,
            commit_seq=c3.seq,
            source_kind="turn",
        )
        loop_mem = CharacterMemory(
            character_id=char.id,
            content="SECRET_LOOP_MEMORY persona only",
            timeline_id=tl.id,
            commit_seq=c1.seq,
            source_kind="time_loop",
        )
        session.add_all([canon_mem, early_mem, future_mem, loop_mem])

        canon_lore = LorebookEntry(
            lorebook_id=lb.id, keys=["guild"], content="The guild oversees contracts.", always_on=True
        )
        early_lore = LorebookEntry(
            lorebook_id=lb.id,
            keys=["brass"],
            content="The brass key unlocks the cellar.",
            timeline_id=tl.id,
            commit_seq=c1.seq,
        )
        future_lore = LorebookEntry(
            lorebook_id=lb.id,
            keys=["bridge"],
            content="The bridge collapsed on Day 3.",
            timeline_id=tl.id,
            commit_seq=c3.seq,
        )
        session.add_all([canon_lore, early_lore, future_lore])

        early_ep = TimelineEpisode(
            timeline_id=tl.id,
            chat_id=chat.id,
            world_id=w.id,
            commit_seq=c1.seq,
            turn_start=1,
            turn_end=4,
            summary="Met Lyra in the market and received a brass key.",
        )
        future_ep = TimelineEpisode(
            timeline_id=tl.id,
            chat_id=chat.id,
            world_id=w.id,
            commit_seq=c3.seq,
            turn_start=5,
            turn_end=8,
            summary="Betrayal happened on the bridge on Day 3.",
        )
        session.add_all([early_ep, future_ep])
        session.commit()

        # At HEAD (c3): canon + early + future visible; time_loop memory excluded from NPC memories
        mems_at_c3 = search_memories(session, char.id, "", limit=10, timeline_id=tl.id)
        mem_texts_c3 = {m.content for m in mems_at_c3}
        assert canon_mem.content in mem_texts_c3
        assert early_mem.content in mem_texts_c3
        assert future_mem.content in mem_texts_c3
        assert loop_mem.content not in mem_texts_c3

        # Rewind HEAD to c2
        tl.head_commit_id = c2.id
        session.add(tl)
        session.commit()

        mems_at_c2 = search_memories(session, char.id, "", limit=10, timeline_id=tl.id)
        mem_texts_c2 = {m.content for m in mems_at_c2}
        assert canon_mem.content in mem_texts_c2
        assert early_mem.content in mem_texts_c2
        assert future_mem.content not in mem_texts_c2
        assert loop_mem.content not in mem_texts_c2

        lore_at_c2 = search_lorebook_entries(session, [lb.id], "brass bridge guild", limit=10, timeline_id=tl.id)
        lore_texts_c2 = {e.content for e in lore_at_c2}
        assert canon_lore.content in lore_texts_c2
        assert early_lore.content in lore_texts_c2
        assert future_lore.content not in lore_texts_c2

        eps_at_c2 = hybrid_rerank_episodes(session, timeline_id=tl.id, query="bridge key", limit=5)
        ep_texts_c2 = {e.summary for e in eps_at_c2}
        assert early_ep.summary in ep_texts_c2
        assert future_ep.summary not in ep_texts_c2

    def test_forked_branch_inherits_up_to_fork_and_isolates_siblings(self, session: Session):
        w, loc_a, loc_b, char, lb, chat, tl_a = _seed_world_with_timeline(session)
        a1 = timeline_service.append_commit(session, tl_a, kind="chat_turn", summary="A1")
        a2 = timeline_service.append_commit(session, tl_a, kind="chat_turn", summary="A2")

        chat_b = Chat(
            name="Lyra Branch B",
            world_id=w.id,
            character_id=char.id,
            location_id=loc_a.id,
            active_lorebook_ids=[lb.id],
        )
        session.add(chat_b)
        session.flush()
        fork_b = timeline_service.fork_timeline(session, tl_a, at_commit=a1, new_name="Branch B", chat_id=chat_b.id)
        b1 = timeline_service.append_commit(session, fork_b, kind="chat_turn", summary="B1")

        mem_a1 = CharacterMemory(
            character_id=char.id, content="Shared past before fork.", timeline_id=tl_a.id, commit_seq=a1.seq
        )
        mem_a2 = CharacterMemory(
            character_id=char.id, content="Only happened on Branch A.", timeline_id=tl_a.id, commit_seq=a2.seq
        )
        mem_b1 = CharacterMemory(
            character_id=char.id, content="Only happened on Branch B.", timeline_id=fork_b.id, commit_seq=b1.seq
        )
        session.add_all([mem_a1, mem_a2, mem_b1])
        session.commit()

        seen_b = {m.content for m in search_memories(session, char.id, "", limit=10, timeline_id=fork_b.id)}
        assert "Shared past before fork." in seen_b
        assert "Only happened on Branch B." in seen_b
        assert "Only happened on Branch A." not in seen_b

        seen_a = {m.content for m in search_memories(session, char.id, "", limit=10, timeline_id=tl_a.id)}
        assert "Shared past before fork." in seen_a
        assert "Only happened on Branch A." in seen_a
        assert "Only happened on Branch B." not in seen_a


class TestContextCohesionAndLenses:
    def test_story_resolves_location_from_world_clock_not_first_location(self, session: Session):
        w, loc_a, loc_b, char, lb, chat, tl = _seed_world_with_timeline(session)
        story = Story(
            title="Tower Watch",
            world_id=w.id,
            timeline_id=tl.id,
            location_ids=[loc_a.id, loc_b.id],
            character_ids=[char.id],
            state_snapshot={
                "world_clock": {"day": 1, "time_of_day": "Midday", "location": "North Tower"},
            },
        )
        session.add(story)
        session.flush()
        tl.story_id = story.id
        # This is a shared life: confirm presence at the actual moment, not
        # from a schedule or a Story-only cache.
        timeline_service.append_commit(
            session,
            tl,
            kind="travel",
            sealed=True,
            snapshot_after={
                "world_clock": {"day": 1, "tick": 720, "location_id": loc_b.id, "location": loc_b.name},
                "scene_character_ids": [char.id],
            },
        )
        story.location_ids = [loc_a.id, loc_b.id]
        story.state_snapshot = {"world_clock": {"location_id": loc_a.id, "location": loc_a.name}}
        session.commit()

        kwargs = story_context_kwargs(story, session=session)
        sections = build_system_prompt_sections(session, **kwargs)
        pres = next((s for s in sections if s["key"] == "world_presence"), None)
        assert pres is not None
        assert "Present at North Tower" in pres["content"]
        assert "Market Square" not in pres["content"]

    def test_story_with_timeline_injects_commit_scoped_episodes(self, session: Session):
        w, loc_a, loc_b, char, lb, chat, tl = _seed_world_with_timeline(session)
        c1 = timeline_service.append_commit(session, tl, kind="chat_turn", summary="Turn 1")
        ep = TimelineEpisode(
            timeline_id=tl.id,
            chat_id=chat.id,
            world_id=w.id,
            commit_seq=c1.seq,
            turn_start=1,
            turn_end=6,
            summary="Secured the northern watchtower lantern.",
            audience=["persona"],
        )
        session.add(ep)
        story = Story(
            title="Aftermath",
            world_id=w.id,
            timeline_id=tl.id,
            location_ids=[loc_b.id],
            character_ids=[char.id],
        )
        session.add(story)
        session.commit()

        _sys, _msgs, sections = build_context(
            session,
            "story",
            story,
            messages=[{"role": "user", "content": "Check the watchtower lantern."}],
        )
        ep_sec = next((s for s in sections if s["key"] == "timeline_episodes"), None)
        assert ep_sec is not None
        assert "northern watchtower lantern" in ep_sec["content"]

    def test_solo_system_world_enables_interface_sandbox_and_skips_dating_default(self, session: Session):
        w = World(
            name="Aedros (2)",
            description="A mechanical, non-sentient System reads Levels, Classes and Skills.",
        )
        sys_char = Character(
            name="Aedric Voss",
            presence_kind="entity",
            binding_scope="user",
            role_function="Non-sentient Appraisal System interface.",
        )
        clerk = Character(
            name="Guild Clerk",
            presence_kind="person",
            cast_tier="role",
            binding_scope="location",
            role_function="Processes guild registrations.",
        )
        lenses = infer_world_simulation_lenses(w, [sys_char, clerk])
        assert "interface_sandbox" in lenses
        assert "ttrpg_mechanics" in lenses
        assert "dating_affinity" not in lenses
