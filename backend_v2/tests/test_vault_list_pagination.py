"""The World Vault list endpoints must stay whole-table by default, and page on request.

Nine of the eleven collection lists read the whole table on every request
(`character_repo.list()` → `select(Character).all()`, and the same shape in the
persona / location / scenario / world / lorebook / voice / collection / agent
repos). A vault with a few thousand rows re-reads and re-serialises every one of
them for every page load. That is invisible at twenty rows and is a multi-second
response at three thousand.

These tests pin the *additive* contract, because "additive" is easy to break in
both directions:

* default (no `limit`) → the whole list, byte-identical to before, and **no**
  pagination headers (an `X-Has-More: false` on an unpaginated response would be
  a lie about a page that does not exist);
* `limit` → at most that many rows, `X-Total-Count` = the true total,
  `X-Has-More` derived from it, and a second page that continues rather than
  repeats;
* `limit` above the cap → 422, not a silently larger page.

The one route that already paginated (`stories`, `chats`) is included: it gained
headers but kept its default page size.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

PAGE_HEADER = "x-total-count"
MORE_HEADER = "x-has-more"

# The routes that take the shared `page_params`: omitting `limit` returns the
# whole table, which is the historical behaviour.
BARE_ARRAY_ROUTES = [
    "/api/v2/characters",
    "/api/v2/personas",
    "/api/v2/locations",
    "/api/v2/scenarios",
    "/api/v2/lorebooks",
    "/api/v2/voices",
    "/api/v2/worlds",
    "/api/v2/agents",
]

# These two already paginated before this change (stories at 100, chats at 50)
# and kept their default page size, so "no limit" is one full default page — not
# the whole table. They gained the headers, not the default.
ALREADY_PAGINATED = ["/api/v2/stories", "/api/v2/chats"]
ALL_LIST_ROUTES = BARE_ARRAY_ROUTES + ALREADY_PAGINATED

# Each route's entity, seeded so a page has something to slice. The count is
# well above MAX_PAGE_SIZE only for the seed loop, which stays small: the point
# is the slicing and the headers, not volume.
SEED = 7


def _seed(client: TestClient, route: str) -> int:
    """Create SEED rows through the API and return the list length."""
    created = []
    for index in range(SEED):
        if route.endswith("characters"):
            resp = client.post(route, json={"name": f"Char {index}", "world_id": None})
        elif route.endswith("personas"):
            resp = client.post(route, json={"name": f"Persona {index}"})
        elif route.endswith("locations"):
            resp = client.post(route, json={"name": f"Location {index}"})
        elif route.endswith("scenarios"):
            resp = client.post(route, json={
                "name": f"Scenario {index}",
                "prompt_template": "A test scenario.",
            })
        elif route.endswith("lorebooks"):
            resp = client.post(route, json={"name": f"Lorebook {index}"})
        elif route.endswith("voices"):
            resp = client.post(route, json={
                "name": f"Voice {index}", "type": "preset",
            })
        elif route.endswith("worlds"):
            resp = client.post(route, json={"name": f"World {index}"})
        elif route.endswith("agents"):
            resp = client.post(route, json={
                "name": f"Agent {index}", "slug": f"agent-{index}",
                "description": f"An agent for test {index}",
                "system_prompt_template": "You are a helpful test agent.",
            })
        elif route.endswith("stories"):
            resp = client.post(route, json={"title": f"Story {index}"})
        else:  # chats
            resp = client.post(route, json={"name": f"Chat {index}"})
        assert resp.status_code == 200, f"{route}: {resp.status_code} {resp.text[:300]}"
        created.append(resp.json())
    return len(created)


@pytest.mark.parametrize("route", BARE_ARRAY_ROUTES)
def test_default_returns_everything_and_sets_no_headers(client: TestClient, route: str):
    _seed(client, route)

    resp = client.get(route)

    assert resp.status_code == 200, resp.text
    assert isinstance(resp.json(), list), "the response shape is a bare array"
    assert len(resp.json()) >= SEED, "omitting limit must not truncate"
    assert PAGE_HEADER not in resp.headers, (
        "a caller that asked for everything must not be told it was truncated"
    )
    assert MORE_HEADER not in resp.headers


@pytest.mark.parametrize("route", ALL_LIST_ROUTES)
def test_limit_pages_and_reports_the_total(client: TestClient, route: str):
    _seed(client, route)

    first = client.get(route, params={"limit": 3, "offset": 0})
    assert first.status_code == 200, first.text
    body = first.json()
    assert len(body) == 3
    total = int(first.headers[PAGE_HEADER])
    assert total >= SEED
    assert first.headers["x-limit"] == "3"
    assert first.headers["x-offset"] == "0"
    assert first.headers[MORE_HEADER] == ("true" if 3 < total else "false")

    # Page two continues rather than repeating page one.
    second = client.get(route, params={"limit": 3, "offset": 3})
    assert second.status_code == 200, second.text
    assert second.json() != body, "offset=3 returned the same rows as offset=0"
    assert int(second.headers[PAGE_HEADER]) == total


@pytest.mark.parametrize("route", ALL_LIST_ROUTES)
def test_limit_above_the_cap_is_rejected(client: TestClient, route: str):
    resp = client.get(route, params={"limit": 100000})

    # 422, not a silently larger page. The old stories/chats routes already did
    # this with their own `le=`; the new ones share `MAX_PAGE_SIZE`.
    assert resp.status_code == 422, (
        f"{route} accepted limit=100000; the cap must reject, not clamp"
    )


@pytest.mark.parametrize("route", ALREADY_PAGINATED)
def test_a_previously_paginated_route_now_advertises_its_total(
    client: TestClient, route: str
):
    """`stories` and `chats` had a page size but no `X-Total-Count`.

    A client could not tell a full first page from the whole list, which is the
    difference between "142 chats" and "50 chats" in a sidebar.
    """
    _seed(client, route)

    resp = client.get(route)
    assert resp.status_code == 200, resp.text
    assert int(resp.headers[PAGE_HEADER]) >= SEED
    assert resp.headers["x-limit"]  # the effective page size is named
    assert MORE_HEADER in resp.headers


def test_collections_envelope_pages_too(client: TestClient):
    """`/collections` returns an envelope, so it opts in explicitly."""
    created = []
    for index in range(SEED):
        resp = client.post("/api/v2/collections", json={"name": f"Coll {index}"})
        assert resp.status_code == 200, resp.text
        created.append(resp.json())

    whole = client.get("/api/v2/collections")
    assert whole.status_code == 200, whole.text
    assert PAGE_HEADER not in whole.headers
    assert len(whole.json()["collections"]) >= SEED

    paged = client.get("/api/v2/collections", params={"limit": 2})
    assert paged.status_code == 200, paged.text
    assert len(paged.json()["collections"]) == 2
    assert int(paged.headers[PAGE_HEADER]) >= SEED
    assert paged.headers["x-limit"] == "2"


def test_voice_filter_and_page_agree(client: TestClient):
    """A scoped list must count only the scope, not the whole table."""
    char = client.post("/api/v2/characters", json={"name": "Owner"}).json()
    other = client.post("/api/v2/characters", json={"name": "Other"}).json()

    for index in range(4):
        client.post("/api/v2/voices", json={
            "name": f"V{index}", "type": "preset",
            "character_id": char["id"],
        })
    client.post("/api/v2/voices", json={
        "name": "Elsewhere", "type": "preset",
        "character_id": other["id"],
    })

    resp = client.get("/api/v2/voices", params={"character_id": char["id"], "limit": 10})
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) == 4, "the filter must apply before the page"
    assert int(resp.headers[PAGE_HEADER]) == 4, "the count must honour the filter too"


def test_worlds_page_carries_the_same_roster_counts(client: TestClient):
    """A page of worlds still reports each world's roster size."""
    world = client.post("/api/v2/worlds", json={"name": "Paged World"}).json()
    client.post("/api/v2/characters", json={
        "name": "Member", "world_id": world["id"],
    })

    resp = client.get("/api/v2/worlds", params={"limit": 50})
    assert resp.status_code == 200, resp.text
    row = next(w for w in resp.json() if w["id"] == world["id"])
    # The roster labels are the MEMBER_TABLES names, not the route segments.
    assert row["counts"]["Character"] >= 1