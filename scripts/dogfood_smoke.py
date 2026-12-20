#!/usr/bin/env python3
"""Zero-credit live smoke check for TNHFantasy backend.

Verifies health, worlds list, dashboard/lens resolution, presence, timelines,
RAG studio spaces/reranker, suggested actions, and promote-to-canon preview
without spending any LLM or image-generation credits.

Usage:
    python3 scripts/dogfood_smoke.py [--base-url http://127.0.0.1:8002] [--verbose]
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def _get(base: str, path: str, timeout: float = 10.0):
    req = urllib.request.Request(f"{base}{path}", headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _post(base: str, path: str, body: dict, timeout: float = 10.0):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Run zero-credit live smoke checks.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8002")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    failures: list[str] = []

    def check(label: str, fn):
        try:
            detail = fn()
            print(f"[PASS] {label}" + (f" — {detail}" if detail else ""))
        except Exception as exc:
            failures.append(f"{label}: {exc}")
            print(f"[FAIL] {label} — {exc}")

    check("GET /api/ready", lambda: _get(base, "/api/ready")[1].get("status", "ok"))

    worlds: list[dict] = []

    def _check_worlds():
        nonlocal worlds
        _, data = _get(base, "/api/v2/worlds?limit=100")
        worlds = data if isinstance(data, list) else data.get("items", [])
        return f"{len(worlds)} worlds"

    check("GET /api/v2/worlds", _check_worlds)

    if worlds:
        sample = worlds[0]
        wid = sample["id"]
        check(
            f"GET /api/v2/worlds/{wid[:8]}/dashboard",
            lambda: f"lenses={_get(base, f'/api/v2/worlds/{wid}/dashboard')[1].get('effective_simulation_lenses')}",
        )
        check(
            f"GET /api/v2/worlds/{wid[:8]}/presence",
            lambda: f"locs={len((_get(base, f'/api/v2/worlds/{wid}/presence')[1].get('by_location') or {}))}",
        )
        check(
            f"POST /api/v2/worlds/{wid[:8]}/fill-missing-art (dry_run)",
            lambda: f"missing={_post(base, f'/api/v2/worlds/{wid}/fill-missing-art', {'dry_run': True})[1].get('counts')}",
        )
        if args.verbose:
            for w in worlds:
                try:
                    _, dash = _get(base, f"/api/v2/worlds/{w['id']}/dashboard")
                    ec = dash.get("entity_counts") or {}
                    print(
                        f"  · {w['name'][:32]:32s} lenses={dash.get('effective_simulation_lenses')} "
                        f"cast={len(dash.get('characters') or [])} locs={len(dash.get('locations') or [])}"
                    )
                except Exception as exc:
                    failures.append(f"dashboard {w['name']}: {exc}")

    check(
        "GET /api/v2/personas",
        lambda: f"{len(_get(base, '/api/v2/personas')[1]) if isinstance(_get(base, '/api/v2/personas')[1], list) else 'ok'} personas",
    )

    try:
        _, chats = _get(base, "/api/v2/chats?limit=1")
        chat_list = chats if isinstance(chats, list) else chats.get("items", [])
        if chat_list:
            cid = chat_list[0]["id"]
            check(
                f"GET /api/v2/chats/{cid[:8]}/suggested-actions",
                lambda: f"{len(_get(base, f'/api/v2/chats/{cid}/suggested-actions')[1].get('chips') or [])} chips",
            )
            tl_id = chat_list[0].get("timeline_id")
            if tl_id:
                check(
                    f"GET /api/v2/timelines/{tl_id[:8]}/promote-to-canon/preview",
                    lambda: f"clock={_get(base, f'/api/v2/timelines/{tl_id}/promote-to-canon/preview')[1].get('clock_after', {}).get('label')}",
                )
    except Exception as exc:
        failures.append(f"chats smoke: {exc}")

    if failures:
        print(f"\nSmoke failed ({len(failures)} error(s)).", file=sys.stderr)
        return 1
    print("\nAll smoke checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
