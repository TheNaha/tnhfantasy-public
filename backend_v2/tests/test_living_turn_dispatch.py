"""Synthetic delivery through the real pre-completion hook and client handoffs."""

from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest
from sqlmodel import select

from core.entities import Chat, Character, Job, JobStatus, Location, Message, Timeline, TimelineCommit, World
from services import job_processing, timeline_service as ts
from services.job_service import JobService
from services.play_guard import capture_origin


@pytest.fixture
def run(session, monkeypatch):
    from api.routes.world_vault import chats
    from services import world_onboarding_service

    world = World(name="At home")
    session.add(world)
    session.flush()
    room = Location(world_id=world.id, name="Study")
    mira = Character(world_id=world.id, name="Mira", default_location="Study")
    session.add_all([room, mira])
    session.flush()
    chat = Chat(world_id=world.id, character_id=mira.id, name="A", persona_name="Lynn", director_enabled=False)
    session.add(chat)
    session.flush()
    tl = ts.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        start_tick=100,
        start_location_id=room.id,
        initial_snapshot={
            "scene_character_ids": [mira.id],
            "world_clock": {"day": 1, "tick": 100, "location": room.name, "location_id": room.id},
            "inventory": ["Diary"],
            "user_skills": ["Chess"],
        },
    )
    genesis = tl.head_commit_id
    session.commit()
    no_enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("services.job_queue.queue_manager.enqueue", no_enqueue)
    monkeypatch.setattr(chats, "_model_for_kind", lambda *args, **kwargs: "synthetic")
    judge = AsyncMock(
        return_value=(
            {"operations": [], "plan_results": [], "risk": 0.0, "difficulty": 1, "conflicts": []},
            "synthetic",
        )
    )
    monkeypatch.setattr(world_onboarding_service, "_run_llm_json", judge)
    return SimpleNamespace(
        tl=tl.id,
        chat=chat.id,
        actor=mira.id,
        genesis=genesis,
        judge=judge,
        queue=no_enqueue,
        url=f"/api/v2/timelines/{tl.id}",
        chat_url=f"/api/v2/chats/{chat.id}",
    )


def _job(session, run, **kwargs):
    chat = session.get(Chat, run.chat)
    meta = {
        "type": "chat_reply",
        "source": "chat_reply",
        "chat_id": run.chat,
        "character_id": run.actor,
        "play_origin": capture_origin(session, chat),
        "audience": ["persona", "character:" + run.actor],
        **kwargs,
    }
    job = Job(
        task_type="llm", workflow={"type": meta["type"], "messages": []}, status=JobStatus.GENERATING, metadata_=meta
    )
    session.add(job)
    session.commit()
    return job.id


async def _deliver(session, job_id, content):
    job = session.get(Job, job_id)
    out = [{"type": "text", "role": "assistant", "content": content}]
    await job_processing._finalize_llm_job(
        job=job,
        job_id=job_id,
        job_service=JobService(session),
        provider_id=None,
        load_balancer=None,
        final_result={"outputs": out, "status": "success"},
        outputs=out,
    )
    session.expire_all()


@pytest.mark.asyncio
async def test_precompletion_spends_once_and_supersedes_after_return_to_same_head(session, client, run):
    from core.entities import MessageRole

    question = Message(chat_id=run.chat, role=MessageRole.USER, content="Who goes first?")
    session.add(question)
    session.flush()
    first_id = _job(session, run, user_message_id=question.id)
    await _deliver(session, first_id, "Your move.")
    tl = session.get(Timeline, run.tl)
    current = ts.head_commit(session, tl)
    assert current.clock_tick == 100 + ts.CHAT_TURN_BASELINE_TICKS
    assert current.sealed_at and current.message_id
    assert session.get(Message, current.message_id).message_metadata["source_job_id"] == first_id
    assert session.get(Message, current.message_id).parent_id == question.id
    assert session.get(Job, first_id).status == JobStatus.COMPLETED
    captured = current.id
    paid_id = _job(session, run)
    state_id = _job(
        session,
        run,
        type="state_updater",
        source="state_updater",
        commit_id=captured,
        triggered_gates=["gate_durable_memory"],
        pending_chain={"turn": 1},
    )
    assert (
        client.post(run.url + "/rewind", json={"commit_id": run.genesis, "play_version": tl.play_version}).status_code
        == 200
    )
    assert client.post(run.url + "/rewind", json={"commit_id": captured}).status_code == 200
    session.expire_all()
    before = session.get(Timeline, run.tl).play_version
    for job_id, content in [(paid_id, "Abandoned output"), (state_id, '{"new_memories":["Abandoned memory"]}')]:
        for _ in range(2):
            await _deliver(session, job_id, content)
        released = session.get(Job, job_id)
        assert released.status == JobStatus.COMPLETED and released.metadata_["world_disposition"] == "superseded"
        assert content in str(released.outputs)
    assert session.get(Timeline, run.tl).play_version == before
    assert len(ts.commits_of(session, session.get(Timeline, run.tl))) == 2
    assert not session.exec(select(Message).where(Message.content == "Abandoned output")).first()
    assert "Abandoned memory" not in str(session.get(Chat, run.chat).state_snapshot)
    run.queue.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("child", [{"autonomous_turn_count": 2}, {"scene_transition_narrator": True}])
async def test_pipeline_children_share_the_player_interval(session, run, child):
    first = _job(session, run)
    await _deliver(session, first, "Stay and watch.")
    before = ts.head_commit(session, session.get(Timeline, run.tl))
    followup = _job(session, run, commit_id=before.id, elapsed_ticks=ts.CHAT_TURN_BASELINE_TICKS, **child)
    await _deliver(session, followup, "The lights flicker.")
    after = ts.head_commit(session, session.get(Timeline, run.tl))
    assert session.get(Message, after.message_id).content == "The lights flicker."
    assert after.id != before.id and after.clock_tick == before.clock_tick


@pytest.mark.parametrize("mode", ["speak", "write", "continue", "meanwhile", "narrative"])
def test_each_accepted_command_after_rewind_belongs_to_exactly_one_fork(client, session, run, mode, monkeypatch):
    from api.routes.world_vault import chats

    submitted = []
    prompts = []

    async def submit(session, workflow, metadata):
        submitted.append(metadata)
        prompts.append(workflow)
        return SimpleNamespace(id="generated")

    monkeypatch.setattr(chats, "submit_llm_job", submit)
    assert client.post(run.url + "/pulse", json={"minutes_elapsed": 30, "play_version": 0}).status_code == 200
    assert client.post(run.url + "/rewind", json={"commit_id": run.genesis, "play_version": 1}).status_code == 200
    if mode == "speak":
        resp = client.post(
            run.chat_url + "/messages", json={"role": "user", "content": "Play a game?", "play_version": 2}
        )
    elif mode == "narrative":
        resp = client.post(
            run.chat_url + "/narrative-beat", json={"prompt": "A quiet hour.", "minutes_advance": 50, "play_version": 2}
        )
    else:
        resp = client.post(
            run.chat_url + "/prose",
            json={
                "mode": "continue" if mode == "continue" else "author",
                "content": "" if mode == "continue" else "The rain stops.",
                "is_cutaway": mode == "meanwhile",
                "play_version": 2,
            },
        )
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["chat_id"] != run.chat and result["timeline_id"] != run.tl
    session.expire_all()
    fork = session.get(Chat, result["chat_id"])
    child = session.get(Timeline, result["timeline_id"])
    assert child.chat_id == fork.id and child.forked_from_commit_id == run.genesis
    assert session.get(Timeline, run.tl).head_commit_id == run.genesis
    assert len(session.exec(select(Timeline)).all()) == 2
    rows = session.exec(select(Message).where(Message.chat_id == fork.id)).all()
    assert all(m.branch_id == fork.active_branch_id for m in rows)
    if mode in ("speak", "continue", "narrative"):
        assert len(submitted) == 1 and submitted[0]["play_origin"] == capture_origin(session, fork)
        assert submitted[0]["chat_id"] == fork.id
    if mode == "speak":
        assert str(prompts[0]["messages"]).count("Play a game?") == 1
    if mode == "narrative":
        assert submitted[0]["elapsed_ticks"] == 0
        assert ts.head_commit(session, child).clock_tick == 150
    if mode in ("write", "meanwhile"):
        assert not submitted and run.judge.await_count == 1
        assert ts.head_commit(session, child).clock_tick == (100 if mode == "meanwhile" else 115)


def test_author_and_continue_charges_one_interval_even_if_enqueue_fails(client, session, run, monkeypatch):
    from api.routes.world_vault import chats

    queued = AsyncMock(side_effect=RuntimeError("unavailable"))
    monkeypatch.setattr(chats, "submit_llm_job", queued)
    res = client.post(
        run.chat_url + "/prose", json={"mode": "author_and_continue", "content": "The rain stops.", "play_version": 0}
    )
    assert res.status_code == 200, res.text
    assert res.json()["continuation_error"] and res.json()["authored_message_id"]
    assert queued.await_args.args[2]["elapsed_ticks"] == 0
    assert (
        session.exec(select(Message).where(Message.content == "The rain stops.")).one().id
        == res.json()["authored_message_id"]
    )
    assert session.get(TimelineCommit, res.json()["commit_id"]).clock_tick == 115


def test_delayed_manual_director_cannot_annotate_the_next_turn(client, session, run, monkeypatch):
    from services.decision_schema import DirectorDecisionResult

    async def evaluate(self, **evidence):
        assert evidence["state_snapshot"]["world_clock"]["tick"] == 100
        tl = session.get(Timeline, run.tl)
        ts.claim_moment(session, tl, play_version=0, head_commit_id=run.genesis)
        session.commit()
        return DirectorDecisionResult()

    monkeypatch.setattr("services.decision_service.DecisionService.evaluate_scene", evaluate)
    response = client.post(run.chat_url + "/director/evaluate", json={"force_updater": True})
    assert response.status_code == 409 and response.json()["field"] == "play_version"
    assert "last_director_decision" not in session.get(Chat, run.chat).state_snapshot
    run.queue.assert_not_awaited()


def test_delayed_judgment_cannot_apply_after_another_action(client, session, run, monkeypatch):
    from services import world_onboarding_service
    from services.turn_store import advance_bound, stage_moment

    async def delayed(*args, **kwargs):
        tl = session.get(Timeline, run.tl)
        moment = ts.resolve_moment(session, tl)
        ts.claim_moment(session, tl, play_version=0, head_commit_id=moment["head_commit_id"])
        snap, events = advance_bound(session, tl, moment["snapshot"], elapsed_ticks=10)
        stage_moment(session, tl, snap, events, kind="world_pulse", summary="The minute hand moves.")
        session.commit()
        return {"operations": [], "plan_results": [], "risk": 0.0, "difficulty": 1, "conflicts": []}, "synthetic"

    monkeypatch.setattr(world_onboarding_service, "_run_llm_json", delayed)
    res = client.post(
        run.chat_url + "/prose", json={"mode": "author", "content": "A different minute.", "play_version": 0}
    )
    assert res.status_code == 409 and res.json()["field"] == "play_version"
    assert not session.exec(select(Message)).all()
    assert client.get(run.url + "/scene").json()["world_clock"]["tick"] == 110
