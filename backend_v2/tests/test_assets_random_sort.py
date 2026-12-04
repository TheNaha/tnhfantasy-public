"""B5: the gallery `sort=random` listing must work on the SQLite host-only config.

`_list_assets_sync` built `func.md5(func.concat(cast(Asset.id, String), seed))`.
SQLite has no `md5` and no `concat`, so `GET /api/v2/assets?sort=random` raised
`OperationalError: no such function: md5` and 500'd on the host-only (SQLite)
configuration; production Postgres was unaffected. The query now concatenates
with `||` (both dialects) and hashes with md5 (built-in on Postgres, registered
per-connection for SQLite in conftest and infrastructure/database).
"""
from core.entities import Asset


def _seed_assets(session, n: int = 4) -> None:
    for i in range(n):
        session.add(
            Asset(filename=f"r{i}.png", relative_path=f"default_user/main/r{i}.png")
        )
    session.commit()


def test_random_sort_returns_200_on_sqlite(client, session):
    _seed_assets(session)
    response = client.get("/api/v2/assets?sort=random")
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == 4


def test_random_sort_is_deterministic_per_seed(client, session):
    _seed_assets(session)
    first = client.get("/api/v2/assets?sort=random:seed42").json()
    second = client.get("/api/v2/assets?sort=random:seed42").json()
    assert first == second, "the same seed must produce the same stable order"
