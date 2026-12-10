"""Route tests for World Vault worlds: CRUD, and the world dashboard.

Membership is one `world_id` column per member table, written by the member's
own route. It used to be six JSON id arrays accepted by this route on create
and PUT, which is why those tests read `<list>` back off the response: the only
way to see membership was through the world. Now it is read the other way round,
so the tests that matter assert the member, not the world.
"""

from sqlmodel import Session

from core.entities import World, Character, Story, Chat, Location


def _seed_linkables(session: Session):
    char = Character(name="Aria")
    story = Story(title="The Long Road")
    chat = Chat(name="Aria's Chat", character_id=char.id)
    loc = Location(name="Mistvale")
    session.add(char)
    session.add(story)
    session.add(chat)
    session.add(loc)
    session.commit()
    for obj in (char, story, chat, loc):
        session.refresh(obj)
    return char, story, chat, loc


class TestWorldCRUD:
    def test_create_and_get_world(self, client, session):
        resp = client.post("/api/v2/worlds", json={"name": "Crimson Dawn"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["name"] == "Crimson Dawn"
        assert body["id"]
        # No membership fields at all: a world has no roster of its own, and
        # accepting one here is what made the world and its members able to
        # disagree about who is in it.
        assert "character_ids" not in body
        assert "counts" not in body

        got = client.get(f"/api/v2/worlds/{body['id']}")
        assert got.status_code == 200
        assert got.json()["name"] == "Crimson Dawn"

    def test_create_with_entity_linkage(self, client, session):
        """A world is created empty; members are joined from the member side.

        This test used to POST all four id lists and read them straight back.
        That contract is gone on purpose: the arrays were a second description
        of a relationship the member tables own, and `PUT` could rewrite
        `chat_ids`/`story_ids` without touching the `world_id` FKs that own
        them. A roster is now declared by each member's own `world_id`.
        """
        resp = client.post(
            "/api/v2/worlds",
            json={"name": "Linked", "description": "everything in one"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["name"] == "Linked"
        assert "character_ids" not in body

    def test_membership_is_declared_from_the_member_side(self, client, session):
        """Setting `world_id` on a member is what puts it in a world."""
        char, story, chat, loc = _seed_linkables(session)
        world = client.post("/api/v2/worlds", json={"name": "Joined"}).json()

        # Order matters under the grant gate: the chat references the
        # character, so the chat moves first (bucket-entity references pass),
        # then the character (now same-world with its chat).
        resp = client.patch(f"/api/v2/chats/{chat.id}", json={"world_id": world["id"]})
        assert resp.status_code == 200, resp.text
        # Character: the member's own PUT.
        resp = client.put(f"/api/v2/characters/{char.id}", json={"world_id": world["id"]})
        assert resp.status_code == 200, resp.text
        dashboard_characters = client.get(f"/api/v2/worlds/{world['id']}/dashboard").json()["characters"]
        # Dashboard character briefs carry the living-world fields WorldHub
        # renders (presence/summary/schedule); membership is the id+name pair.
        assert [(c["id"], c["name"]) for c in dashboard_characters] == [(char.id, "Aria")]

        listed = client.get("/api/v2/worlds").json()
        mine = next(w for w in listed if w["id"] == world["id"])
        assert mine["counts"]["Character"] == 1

    def test_update_world_partial(self, client, session):
        created = client.post("/api/v2/worlds", json={"name": "Before"}).json()
        resp = client.put(f"/api/v2/worlds/{created['id']}", json={"description": "after", "name": "After"})
        assert resp.status_code == 200
        assert resp.json()["name"] == "After"
        assert resp.json()["description"] == "after"

    def test_delete_world(self, client, session):
        created = client.post("/api/v2/worlds", json={"name": "Gone"}).json()
        resp = client.delete(f"/api/v2/worlds/{created['id']}")
        assert resp.status_code == 200
        assert session.get(World, created["id"]) is None

    def test_missing_world_404(self, client):
        assert client.get("/api/v2/worlds/nope").status_code == 404
        assert client.put("/api/v2/worlds/nope", json={"name": "x"}).status_code == 404
        assert client.delete("/api/v2/worlds/nope").status_code == 404

    def test_create_requires_name(self, client):
        assert client.post("/api/v2/worlds", json={"description": "x"}).status_code == 422


class TestWorldDashboard:
    def test_dashboard_aggregates_linkages(self, client, session):
        """The dashboard resolves membership through the FKs, in both directions.

        The story and chat side is asserted through their own routes (which own
        `world_id`), the location side directly on the session, because the
        point of the test is that the world sees whoever points at it — not how
        each member's route spells the write.

        Chat moves before character: the grant gate refuses to strand a
        chat's reference across worlds without a crossover grant.
        """
        char, story, chat, loc = _seed_linkables(session)
        world = client.post("/api/v2/worlds", json={"name": "Camp"}).json()

        assert client.patch(f"/api/v2/chats/{chat.id}", json={"world_id": world["id"]}).status_code == 200
        assert client.put(f"/api/v2/characters/{char.id}", json={"world_id": world["id"]}).status_code == 200
        story.world_id = world["id"]
        session.add(story)
        session.commit()
        loc.world_id = world["id"]
        session.add(loc)
        session.commit()

        resp = client.get(f"/api/v2/worlds/{world['id']}/dashboard")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["world"]["name"] == "Camp"
        # Briefs carry living-world extras (stories/chats gained timeline_id,
        # characters presence/schedule, locations atmosphere/image/tags);
        # membership is asserted on the identity fields.
        assert [(c["id"], c["name"]) for c in body["characters"]] == [(char.id, "Aria")]
        assert [(s["id"], s["title"]) for s in body["stories"]] == [(story.id, "The Long Road")]
        assert [(c["id"], c["name"]) for c in body["chats"]] == [(chat.id, "Aria's Chat")]
        assert [(l["id"], l["name"]) for l in body["locations"]] == [(loc.id, "Mistvale")]
        assert body["lorebooks"] == []
        assert body["scenarios"] == []
        assert body["voices"] == []

    def test_dashboard_empty_linkages(self, client, session):
        world = client.post("/api/v2/worlds", json={"name": "Solo"}).json()
        resp = client.get(f"/api/v2/worlds/{world['id']}/dashboard")
        assert resp.status_code == 200
        body = resp.json()
        assert body["characters"] == []
        assert body["stories"] == []
        assert body["chats"] == []
        assert body["locations"] == []
        assert body["lorebooks"] == []
        assert body["scenarios"] == []
        assert body["voices"] == []

    def test_dashboard_missing_world_404(self, client):
        assert client.get("/api/v2/worlds/nope/dashboard").status_code == 404


class TestWorldTimelines:
    def test_lists_lanes_with_head_tip_and_character(self, client, session):
        """World lanes carry start/head/tip + the chat's character link.

        The new-chat wizard's "your timelines with X" strip filters by
        character_id, which only the owning Chat row knows — the lane must
        expose it.
        """
        from services import timeline_service

        world = client.post("/api/v2/worlds", json={"name": "LaneWorld"}).json()
        char = Character(name="Aria", world_id=world["id"])
        session.add(char)
        session.commit()
        session.refresh(char)
        chat = Chat(name="Lane chat", character_id=char.id, world_id=world["id"])
        session.add(chat)
        session.commit()
        session.refresh(chat)
        tl = timeline_service.create_timeline(
            session,
            world_id=world["id"],
            kind="chat",
            chat_id=chat.id,
            name="Lane chat",
            start_day=2,
            start_phase="Dawn",
        )
        timeline_service.append_commit(
            session, tl, kind="chat_turn", clock_day=2, clock_phase="Morning", summary="met the ferry"
        )
        session.commit()

        resp = client.get(f"/api/v2/worlds/{world['id']}/timelines")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["world_id"] == world["id"]
        assert len(body["timelines"]) == 1
        lane = body["timelines"][0]
        assert lane["chat_id"] == chat.id
        assert lane["character_id"] == char.id
        assert lane["start_day"] == 2
        assert lane["start_phase"] == "Dawn"
        assert lane["commit_count"] == 2
        assert lane["tip"]["seq"] == 2
        assert lane["tip"]["summary"] == "met the ferry"
        assert lane["head"]["id"] == lane["tip"]["id"]
        assert lane["forked_from_timeline_id"] is None

    def test_empty_world_has_no_lanes(self, client):
        world = client.post("/api/v2/worlds", json={"name": "EmptyLanes"}).json()
        resp = client.get(f"/api/v2/worlds/{world['id']}/timelines")
        assert resp.status_code == 200
        assert resp.json()["timelines"] == []

    def test_missing_world_404(self, client):
        assert client.get("/api/v2/worlds/nope/timelines").status_code == 404
