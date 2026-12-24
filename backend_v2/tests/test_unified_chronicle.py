"""Tests for the Unified Chronicle (interleaved Dialogue + Prose + Cutaways + Chapters + Book View)."""

import json
import uuid

from core.entities import (
    Character,
    Chat,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Story,
    StoryBeat,
    StoryChapter,
    World,
)
from services.context_builder import llm_turn_for
from services.updater_service import apply_updater_result


def _seed_world_and_chat(session):
    world = World(id=str(uuid.uuid4()), name="Test Chronicle World", description="A rainy harbor realm.")
    session.add(world)
    session.flush()

    tavern = Location(id=str(uuid.uuid4()), world_id=world.id, name="Lantern Tavern", description="Warm hearth.")
    citadel = Location(id=str(uuid.uuid4()), world_id=world.id, name="Black Citadel", description="High fortress.")
    session.add(tavern)
    session.add(citadel)

    char = Character(
        id=str(uuid.uuid4()),
        world_id=world.id,
        name="Elena",
        description="A sharp-eyed navigator.",
        personality="Cautious and dryly humorous.",
    )
    rival = Character(
        id=str(uuid.uuid4()),
        world_id=world.id,
        name="Lord Vane",
        description="Harbor magistrate.",
        personality="Calculating.",
    )
    session.add(char)
    session.add(rival)
    session.flush()

    chat = Chat(
        id=str(uuid.uuid4()),
        world_id=world.id,
        character_id=char.id,
        additional_character_ids=[rival.id],
        name="Harbor Run",
        persona_name="Rowan",
        story_location="Lantern Tavern",
        location_id=tavern.id,
        story_time="Evening",
        state_snapshot={
            "world_clock": {"day": 1, "tick": 1080, "time_of_day": "Evening", "location": "Lantern Tavern"},
            "character_outfit": "Oilskin cloak",
            "inventory": ["Brass compass"],
            "consequence_threads": [],
        },
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return world, tavern, citadel, char, rival, chat


def test_context_builder_dramatic_irony_and_divider_skip():
    divider = Message(
        chat_id="c1",
        role=MessageRole.SYSTEM,
        kind=MessageKind.CHAPTER_DIVIDER,
        content="Chapter I — Fog",
    )
    assert llm_turn_for(divider) is None

    on_scene = Message(
        chat_id="c1",
        role=MessageRole.STORY,
        kind=MessageKind.PROSE,
        content="Rain drummed against the shutters while Rowan studied the harbor chart.",
        message_metadata={"entry_mode": "prose", "is_cutaway": False, "visibility": "on_scene"},
    )
    fmt_on = llm_turn_for(on_scene)
    assert fmt_on is not None
    assert fmt_on["role"] == "assistant"
    assert fmt_on["content"].startswith("[NARRATIVE SCENE]")

    cutaway = Message(
        chat_id="c1",
        role=MessageRole.STORY,
        kind=MessageKind.PROSE,
        content="Lord Vane sealed the arrest warrant and handed it to his captain.",
        message_metadata={
            "entry_mode": "prose",
            "is_cutaway": True,
            "visibility": "offscreen_cutaway",
            "cutaway_location_label": "Black Citadel",
            "cutaway_character_names": ["Lord Vane"],
        },
    )
    fmt_cut = llm_turn_for(cutaway)
    assert fmt_cut is not None
    assert "DRAMATIC IRONY" in fmt_cut["content"]
    assert "Black Citadel" in fmt_cut["content"]
    assert "Lord Vane" in fmt_cut["content"]
    assert "Neither {{user}}" in fmt_cut["content"]


def test_cutaway_statekeeper_locks_user_location_and_inventory(session):
    _world, _tavern, _citadel, char, _rival, chat = _seed_world_and_chat(session)

    raw_deltas = json.dumps(
        {
            "story_location": "Black Citadel",
            "character_outfit": "Velvet magistrate robes",
            "inventory_add": ["Signet ring"],
            "weather": "Heavy coastal gale",
            "consequence_threads": [
                {"summary": "Lord Vane signed a secret warrant for Rowan", "status": "active", "urgency": "high"}
            ],
        }
    )

    res = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=char.id,
        raw_text=raw_deltas,
        triggered_gates=None,
        cutaway_mode=True,
    )
    assert res["applied"] is True
    session.refresh(chat)
    # User's personal state is strictly untouched during an off-screen Cutaway:
    assert chat.story_location == "Lantern Tavern"
    assert chat.state_snapshot.get("character_outfit") == "Oilskin cloak"
    assert chat.state_snapshot.get("inventory") == ["Brass compass"]
    # The weather at a cutaway cannot overwrite the foreground weather.
    assert chat.state_snapshot.get("weather") is None
    threads = chat.state_snapshot.get("consequence_threads") or []
    assert any("warrant" in str(t.get("summary", "")).lower() for t in threads)


def test_chronicle_prose_revisions_chapters_book_and_publish(client, session):
    _world, _tavern, citadel, char, rival, chat = _seed_world_and_chat(session)

    # 1. Drop a Chapter Divider
    r_ch = client.post(
        f"/api/v2/chats/{chat.id}/chapters",
        json={"chapter_title": "Chapter I — Harbor Fog", "chapter_subtitle": "Before the warrant"},
    )
    assert r_ch.status_code == 200, r_ch.text
    divider_id = r_ch.json()["id"]
    assert r_ch.json()["kind"] == "chapter_divider"

    # 2. Seed a Dialogue turn directly
    m_user = Message(
        chat_id=chat.id, role=MessageRole.USER, kind=MessageKind.USER, content="Do you trust the magistrate?"
    )
    m_char = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.CHAR,
        character_id=char.id,
        content='*Elena shakes her head.* "Not as far as I can throw an anchor."',
    )
    session.add(m_user)
    session.add(m_char)
    session.commit()

    # 3. Author an on-scene Prose passage
    r_prose = client.post(
        f"/api/v2/chats/{chat.id}/prose",
        json={
            "mode": "author",
            "content": "The tide rose against the pilings as Rowan folded the salt-stained map.",
            "prose_pov": "third_person",
            "is_cutaway": False,
            "skip_state_update": True,
        },
    )
    assert r_prose.status_code == 200, r_prose.text
    prose_msg_id = r_prose.json()["message"]["id"]
    assert r_prose.json()["message"]["kind"] == "prose"

    # 4. Edit prose -> revision saved -> restore revision
    r_edit = client.put(
        f"/api/v2/chats/{chat.id}/messages/{prose_msg_id}/prose",
        json={"content": "The tide surged over the lower pilings while Rowan folded the chart.", "note": "polish"},
    )
    assert r_edit.status_code == 200, r_edit.text
    assert len(r_edit.json()["message_metadata"]["revisions"]) == 1

    r_restore = client.post(
        f"/api/v2/chats/{chat.id}/messages/{prose_msg_id}/restore-revision",
        json={"revision_index": 0},
    )
    assert r_restore.status_code == 200, r_restore.text
    assert "salt-stained map" in r_restore.json()["content"]

    # 5. Author an off-screen Cutaway passage
    r_cut = client.post(
        f"/api/v2/chats/{chat.id}/prose",
        json={
            "mode": "author",
            "content": "High in the Citadel, Lord Vane tapped the wax seal onto a fresh warrant.",
            "is_cutaway": True,
            "cutaway_location_id": citadel.id,
            "cutaway_character_ids": [rival.id],
            "skip_state_update": True,
        },
    )
    assert r_cut.status_code == 200, r_cut.text
    assert r_cut.json()["message"]["message_metadata"]["visibility"] == "offscreen_cutaway"
    assert r_cut.json()["message"]["message_metadata"]["cutaway_location_label"] == "Black Citadel"

    # 6. Persist a novelized edition onto the Chapter Divider
    r_patch = client.patch(
        f"/api/v2/chats/{chat.id}/chapters/{divider_id}",
        json={"novelized_prose": "Harbor fog curled over the Lantern Tavern as Rowan and Elena weighed their odds."},
    )
    assert r_patch.status_code == 200, r_patch.text

    # 7. Fetch Instant Book View
    r_book = client.get(f"/api/v2/chats/{chat.id}/book")
    assert r_book.status_code == 200, r_book.text
    book = r_book.json()
    assert book["chapter_count"] == 1
    ch = book["chapters"][0]
    assert ch["title"] == "Chapter I — Harbor Fog"
    assert ch["dialogue_count"] == 2
    assert ch["prose_count"] == 2
    assert ch["cutaway_count"] == 1
    assert ch["has_novelized"] is True
    assert "Meanwhile — Black Citadel" in book["markdown"]

    # 8. Publish, read publicly, and unpublish
    r_pub = client.post(f"/api/v2/chats/{chat.id}/publish")
    assert r_pub.status_code == 200, r_pub.text
    token = r_pub.json()["share_token"]
    assert token

    r_read = client.get(f"/api/v2/public/chronicles/{token}")
    assert r_read.status_code == 200, r_read.text
    assert r_read.json()["title"] == "Harbor Run"
    assert "chat_id" not in r_read.json()

    r_unpub = client.delete(f"/api/v2/chats/{chat.id}/publish")
    assert r_unpub.status_code == 200
    assert client.get(f"/api/v2/public/chronicles/{token}").status_code == 404


def test_upgrade_legacy_story_to_unified_chronicle(client, session):
    world, tavern, _citadel, char, _rival, _chat = _seed_world_and_chat(session)
    story = Story(
        id=str(uuid.uuid4()),
        world_id=world.id,
        title="The Salt Chronicle",
        character_ids=[char.id],
        location_ids=[tavern.id],
        memory="Elena keeps a secret chart.",
        state_snapshot={"inventory": ["Telescope"]},
        persona_name="Cora",
    )
    session.add(story)
    session.flush()

    ch1 = StoryChapter(
        id=str(uuid.uuid4()),
        story_id=story.id,
        chapter_number=1,
        title="Arrival at Fog Pier",
        content="The schooner bumped softly against the wet timber pier.",
        image_paths=["outputs/fog_pier.png"],
    )
    session.add(ch1)
    session.flush()
    b1 = StoryBeat(
        id=str(uuid.uuid4()),
        chapter_id=ch1.id,
        position=0,
        role="narrator",
        content="The schooner bumped softly against the wet timber pier.",
    )
    session.add(b1)
    session.commit()

    r = client.post(f"/api/v2/stories/{story.id}/upgrade-to-chronicle")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["chapter_count"] == 1
    assert data["prose_count"] == 1
    assert data["image_count"] == 1

    # Original legacy Story remains intact
    assert session.get(Story, story.id) is not None

    scene = client.get(f"/api/v2/timelines/{data['timeline_id']}/scene").json()
    assert scene["location"]["id"] == tavern.id
    assert scene["persona"]["name"] == "Cora"
    assert "Telescope" in str(scene["inventory"])
    assert "secret chart" not in str(scene)

    # New Unified Chronicle renders cleanly via Book View
    r_book = client.get(f"/api/v2/chats/{data['chat_id']}/book")
    assert r_book.status_code == 200
    book = r_book.json()
    assert book["title"] == "The Salt Chronicle"
    assert book["chapters"][0]["title"] == "Arrival at Fog Pier"
    assert book["chapters"][0]["prose_count"] == 1


def test_strip_reasoning_leak_handles_orphan_closing_think_tag():
    from services.chat_utils import strip_reasoning_leak

    raw = (
        "Okay, let me think about the scene.\n"
        "She should answer dryly and stay at the anvil.\n"
        "</think>\n\n"
        "Pyrene set the tongs aside and studied the blackened iron."
    )
    assert strip_reasoning_leak(raw) == "Pyrene set the tongs aside and studied the blackened iron."


def test_chronicle_action_and_compile_jobs_do_not_leak_into_chat_timeline():
    import inspect

    from services import job_processing
    from services.world_integration_service import _EVENT_DISPATCH, _handle_suggest_reply

    class _Job:
        def __init__(self, workflow, metadata):
            self.workflow = workflow
            self.metadata_ = metadata

    compile_job = _Job({"type": "story_compile"}, {"source": "chronicle_novelize", "chat_id": "c1"})
    action_job = _Job({"type": "story_action"}, {"source": "chronicle_expand", "chat_id": "c1"})
    legacy_action_job = _Job({"type": "story_action"}, {"story_id": "s1"})

    assert job_processing._classify_llm_job_type(compile_job, {}) == "story_compile"
    assert job_processing._classify_llm_job_type(action_job, {}) == "story_action"
    assert job_processing._classify_llm_job_type(legacy_action_job, {}) == "story_action"

    for kind in ("story_action", "story_compile"):
        assert kind in job_processing._LLM_JOB_TYPES_WITH_EVENT
        assert _EVENT_DISPATCH.get(kind) is _handle_suggest_reply

    # Ensure `_finalize_llm_job` has an explicit branch assigning `event_extra`
    src = inspect.getsource(job_processing._finalize_llm_job)
    assert 'job_type in ("story_action", "story_compile")' in src


def test_on_scene_updater_excludes_dividers_and_offscreen_cutaways(session):
    from services.updater_service import _updater_read_phase

    _world, _tavern, _citadel, char, _rival, chat = _seed_world_and_chat(session)

    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.SYSTEM,
            kind=MessageKind.CHAPTER_DIVIDER,
            content="Chapter I — Harbor Fog",
        )
    )
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.USER,
            kind=MessageKind.USER,
            content="I inspect the brass compass by the fire.",
        )
    )
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.STORY,
            kind=MessageKind.PROSE,
            content="High in the citadel, Lord Vane stamped a secret warrant.",
            message_metadata={
                "entry_mode": "prose",
                "is_cutaway": True,
                "visibility": "offscreen_cutaway",
                "cutaway_location_label": "Black Citadel",
            },
        )
    )
    session.commit()

    read_res = _updater_read_phase(session, chat.id, char.id, None)
    assert read_res is not None
    _chat, _character, _char_name, _user_name, recent_lines = read_res
    joined = "\n".join(recent_lines)
    assert "Chapter I — Harbor Fog" not in joined
    assert "secret warrant" not in joined and "Black Citadel" not in joined
    assert "Rowan: I inspect the brass compass by the fire." in joined


def test_implicit_opening_chapter_uses_prologue_title(client, session):
    _world, _tavern, _citadel, char, _rival, chat = _seed_world_and_chat(session)
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.CHAR,
            kind=MessageKind.CHAR,
            character_id=char.id,
            content="Rain tapped the tavern shutters.",
        )
    )
    session.commit()

    r = client.get(f"/api/v2/chats/{chat.id}/book")
    assert r.status_code == 200
    book = r.json()
    assert book["title"] == "Harbor Run"
    assert book["chapters"][0]["title"] == "Prologue"
    assert book["chapters"][0]["divider_id"] is None


def test_build_prose_instruction_includes_anti_repetition(session):
    from services.chronicle_service import build_prose_instruction

    world, _tavern, _citadel, _char, _rival, chat = _seed_world_and_chat(session)
    inst = build_prose_instruction(chat=chat, world=world)
    assert "CONTINUITY & ANTI-REPETITION" in inst
    assert "STRICTLY AFTER" in inst


def test_cutaway_epistemic_known_by_and_memory_isolation(session, monkeypatch):
    import services.updater_service as upd_mod
    from services.timeline_state import normalize_consequence_threads

    mem_calls = []
    monkeypatch.setattr(
        upd_mod,
        "create_memories_from_extraction",
        lambda s, cid, mems, **_kw: mem_calls.append((cid, mems)) or len(mems),
    )

    _world, _tavern, _citadel, char, rival, chat = _seed_world_and_chat(session)

    raw_deltas = json.dumps(
        {
            "story_location": "Black Citadel",
            "new_memories": ["Lord Vane plotted against Rowan."],
            "consequence_threads": [
                {
                    "id": "vane_warrant",
                    "summary": "Lord Vane stamped a secret arrest warrant.",
                    "scope": "local",
                    "status": "active",
                }
            ],
        }
    )

    res = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=char.id,
        raw_text=raw_deltas,
        triggered_gates=None,
        cutaway_mode=True,
        cutaway_character_names=[rival.name],
        cutaway_location_label="Black Citadel",
    )
    assert res["applied"] is True
    # Absent primary on-scene character (Elena) must NOT receive cutaway memories.
    assert mem_calls == []
    assert res["memories_created"] == 0

    session.refresh(chat)
    threads = normalize_consequence_threads(chat.state_snapshot)
    assert len(threads) == 1
    t = threads[0]
    assert t["visibility"] == "offscreen_cutaway"
    assert t["location"] == "Black Citadel"
    assert rival.name in t["known_by"]
    assert char.name not in t["known_by"]


def test_chronicle_epub_export_recap_and_cover_plate(client, session):
    import io
    import zipfile

    _world, _tavern, citadel, char, rival, chat = _seed_world_and_chat(session)

    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.CHAR,
            kind=MessageKind.CHAR,
            character_id=char.id,
            content="The lantern flickered as footsteps neared the wharf.",
        )
    )
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.SYSTEM,
            kind=MessageKind.IMAGE,
            content="Rainy lantern wharf",
            image_path="outputs/wharf_plate.png",
        )
    )
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.STORY,
            kind=MessageKind.PROSE,
            content="Lord Vane sealed a silent decree.",
            message_metadata={
                "entry_mode": "prose",
                "is_cutaway": True,
                "visibility": "offscreen_cutaway",
                "cutaway_location_label": "Black Citadel",
                "cutaway_character_names": [rival.name],
            },
        )
    )
    session.commit()

    # Book view surfaces chapter cover_image_path
    r_book = client.get(f"/api/v2/chats/{chat.id}/book")
    assert r_book.status_code == 200
    assert r_book.json()["chapters"][0]["cover_image_path"] == "outputs/wharf_plate.png"

    # Recap endpoint returns zero-LLM re-entry summary
    play = client.get(f"/api/v2/chats/{chat.id}/recap").json()
    assert play["beat_count"] == 2 and play["cutaway_count"] == 0
    assert "silent decree" not in str(play)
    r_recap = client.get(f"/api/v2/chats/{chat.id}/recap?view=director")
    assert r_recap.status_code == 200
    recap = r_recap.json()
    assert recap["beat_count"] == 3
    assert recap["cutaway_count"] == 1
    assert recap["location"] == "Lantern Tavern"

    # EPUB 3 export returns valid zip with uncompressed mimetype first
    r_epub = client.get(f"/api/v2/chats/{chat.id}/book/epub")
    assert r_epub.status_code == 200
    assert "application/epub+zip" in r_epub.headers.get("content-type", "")
    with zipfile.ZipFile(io.BytesIO(r_epub.content), "r") as zf:
        names = zf.namelist()
        assert names[0] == "mimetype"
        assert zf.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"
        assert "META-INF/container.xml" in names
        assert "OEBPS/content.opf" in names
        assert "OEBPS/nav.xhtml" in names
        assert "OEBPS/ch1.xhtml" in names
        ch_html = zf.read("OEBPS/ch1.xhtml").decode("utf-8")
        assert "Black Citadel" in ch_html
        assert "Lord Vane sealed a silent decree." in ch_html

    # Public EPUB route works when published
    r_pub = client.post(f"/api/v2/chats/{chat.id}/publish")
    assert r_pub.status_code == 200
    token = r_pub.json()["share_token"]
    r_pub_epub = client.get(f"/api/v2/public/chronicles/{token}/epub")
    assert r_pub_epub.status_code == 200
    assert "application/epub+zip" in r_pub_epub.headers.get("content-type", "")


def test_branch_fork_does_not_copy_share_token(client, session):
    _world, _tavern, _citadel, char, _rival, chat = _seed_world_and_chat(session)
    m1 = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.CHAR,
        character_id=char.id,
        content="Lantern light trembled on the wet pier.",
    )
    session.add(m1)
    session.commit()
    session.refresh(m1)

    r_pub = client.post(f"/api/v2/chats/{chat.id}/publish")
    assert r_pub.status_code == 200
    token = r_pub.json()["share_token"]

    r_br = client.post(
        f"/api/v2/chats/{chat.id}/branches",
        json={"message_id": m1.id, "branch_name": "Alt Fork"},
    )
    assert r_br.status_code == 200, r_br.text
    fork_chat_id = r_br.json()["chat_id"]
    fork_chat = session.get(Chat, fork_chat_id)
    assert fork_chat is not None
    assert fork_chat.share_token is None

    # Public reader still resolves strictly to the original published Chronicle.
    r_read = client.get(f"/api/v2/public/chronicles/{token}")
    assert r_read.status_code == 200
    assert r_read.json()["title"] == chat.name


def test_clock_explicit_tick_rollback_does_not_jump_day():
    from services.timeline_service import resolve_calendar
    from services.updater_service import _resolve_monotonic_clock

    cal = resolve_calendar(None)
    # Late concurrent Statekeeper sending 12:52 (772) when clock is at 13:02 (782)
    # must NOT jump Day 1 -> Day 2.
    day, tick, phase = _resolve_monotonic_clock(cal, prior_day=1, prior_tick=782, new_day=1, explicit_tick=772)
    assert day == 1
    assert tick == 782
    assert phase

    # Genuine midnight wrap (23:30 -> 00:15) MUST still advance Day 1 -> Day 2.
    day2, tick2, _phase2 = _resolve_monotonic_clock(cal, prior_day=1, prior_tick=1410, new_day=1, explicit_tick=15)
    assert day2 == 2
    assert tick2 == 15


def test_updater_skips_auto_create_for_prose_location_descriptions(session):
    world, _tavern, _citadel, char, _rival, chat = _seed_world_and_chat(session)
    from sqlmodel import select

    before_count = len(session.exec(select(Location).where(Location.world_id == world.id)).all())
    prose_loc = (
        "Off-registry maintenance sublevel beneath Kanda Myojin — a low arched concrete passage "
        "lit by a bare pull-chain utility lamp, dusty festival gear stacked along one wall"
    )
    res = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=char.id,
        raw_text=json.dumps({"story_location": prose_loc}),
        triggered_gates=["gate_location_or_scene"],
    )
    assert res["applied"] is True
    session.refresh(chat)
    assert chat.story_location == prose_loc
    after_count = len(session.exec(select(Location).where(Location.world_id == world.id)).all())
    assert after_count == before_count


def test_recap_trims_at_word_boundary_and_detects_world_pulse(client, session):
    _world, _tavern, _citadel, char, _rival, chat = _seed_world_and_chat(session)
    long_summary = ("alpha beta gamma delta epsilon zeta eta theta " * 10).strip()
    chat.state_snapshot = {
        **(chat.state_snapshot or {}),
        "scene_summary": long_summary,
        "scene_summary_audience": ["persona"],
    }
    session.add(chat)
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.CHAR,
            kind=MessageKind.CHAR,
            character_id=char.id,
            content="Opening beat.",
        )
    )
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.SYSTEM,
            kind=MessageKind.NARRATOR,
            content="A gray van unloaded four men near the subway grate.",
            message_metadata={"entry_mode": "world_pulse"},
        )
    )
    session.commit()

    r = client.get(f"/api/v2/chats/{chat.id}/recap")
    assert r.status_code == 200
    recap = r.json()
    assert recap["latest_pulse"] == "A gray van unloaded four men near the subway grate."
    assert recap["scene_summary"].endswith("…")
    assert len(recap["scene_summary"]) <= 325
    # Verify trim landed cleanly on a full word boundary (not mid-"epsilon" etc.)
    stem = recap["scene_summary"][:-1]
    assert stem.split()[-1] in {"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"}


def test_updater_snaps_short_near_duplicate_location_to_canonical(session):
    from sqlmodel import select

    world, _tavern, _citadel, char, _rival, chat = _seed_world_and_chat(session)
    guild = Location(
        id=str(uuid.uuid4()),
        world_id=world.id,
        name="The Adventurer's Guild",
        description="Guild hall.",
    )
    session.add(guild)
    session.commit()
    before_count = len(session.exec(select(Location).where(Location.world_id == world.id)).all())

    res = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=char.id,
        raw_text=json.dumps({"story_location": "Adventurer's Guildhall, Bellmarket Plaza"}),
        triggered_gates=["gate_location_or_scene"],
    )
    assert res["applied"] is True
    session.refresh(chat)
    assert chat.location_id == guild.id
    assert chat.story_location == "The Adventurer's Guild"
    after_count = len(session.exec(select(Location).where(Location.world_id == world.id)).all())
    assert after_count == before_count


async def test_pipeline_update_stage_forwards_cutaway_metadata(session, monkeypatch):
    from services import pipeline_stages, updater_service

    _world, _tavern, _citadel, char, rival, chat = _seed_world_and_chat(session)
    captured = {}

    async def _fake_enqueue(_s, **kwargs):
        captured.update(kwargs)
        return "fake-updater-job"

    monkeypatch.setattr(updater_service, "enqueue_state_updater_if_needed", _fake_enqueue)

    ctx = {
        "session": session,
        "chat": chat,
        "chat_id": chat.id,
        "character_id": char.id,
        "job_service": object(),
        "job_meta": {
            "is_cutaway": True,
            "cutaway_character_names": [rival.name],
            "cutaway_location_label": "Black Citadel",
        },
    }
    jid = await pipeline_stages.update_stage(ctx)
    assert jid == "fake-updater-job"
    assert captured["cutaway_mode"] is True
    assert captured["cutaway_character_names"] == [rival.name]
    assert captured["cutaway_location_label"] == "Black Citadel"


def test_fate_roll_thread_excludes_absent_offscreen_characters(client, session):
    _world, _tavern, _citadel, char, rival, chat = _seed_world_and_chat(session)
    chat.state_snapshot = {
        **(chat.state_snapshot or {}),
        "npc_whereabouts": {
            rival.name: {
                "location": "Black Citadel",
                "activity": "Drafting secret warrants",
                "day": 1,
                "phase": "Evening",
            }
        },
    }
    session.add(chat)
    session.commit()

    r = client.post(
        f"/api/v2/chats/{chat.id}/messages",
        json={
            "role": "user",
            "content": "I fumble the brass compass and drop it on the floorboards.",
            "generate_reply": False,
            "fate_roll": {"skill": "Perception", "roll": 3, "dc": 14, "outcome": "Failure"},
        },
    )
    assert r.status_code == 200, r.text
    session.refresh(chat)
    threads = (chat.state_snapshot or {}).get("consequence_threads") or []
    fate_threads = [t for t in threads if str(t.get("id", "")).startswith("fate_perception_")]
    assert len(fate_threads) == 1
    assert "character:" + char.id in fate_threads[0]["witnesses"]
    assert "character:" + rival.id not in fate_threads[0]["witnesses"]


def test_public_chronicle_hides_private_audience_messages(client, session):
    _world, _tavern, _citadel, char, rival, chat = _seed_world_and_chat(session)
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.CHAR,
            kind=MessageKind.CHAR,
            character_id=char.id,
            content="The harbour was quiet.",
            message_metadata={"audience": ["persona", f"character:{char.id}"]},
        )
    )
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.CHAR,
            kind=MessageKind.CHAR,
            character_id=rival.id,
            content="ORCHID-17 stays private.",
            message_metadata={"audience": [f"character:{rival.id}"]},
        )
    )
    session.commit()
    published = client.post(f"/api/v2/chats/{chat.id}/publish")
    assert published.status_code == 200, published.text
    token = published.json()["share_token"]
    public = client.get(f"/api/v2/public/chronicles/{token}")
    assert public.status_code == 200, public.text
    assert "harbour was quiet" in public.text
    assert "ORCHID-17" not in public.text
    owner = client.get(f"/api/v2/chats/{chat.id}/book")
    assert owner.status_code == 200, owner.text
    assert "ORCHID-17" in owner.text
