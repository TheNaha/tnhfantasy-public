"""Resolve draft references once, then validate edits without guessing their intent."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from pydantic import ValidationError as SchemaError

from core.entities import Character
from services import timeline_service as clock
from services.timeline_state import NpcPlan, SceneObject


def _key(value):
    return value.strip().casefold() if isinstance(value, str) else ""


def _unique(rows, label):
    matches = [ref for ref, row in rows.items() if _key(row.get("name")) == _key(label)]
    return matches[0] if len(matches) == 1 else None


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _time(day, tick, delay, cal):
    wraps, minute = divmod(tick + delay, cal["ticks_per_day"])
    return {"due_day": day + wraps, "due_tick": minute}


def anchor_plans(snapshot, cal):
    """Materialize a relative opening/introduced obligation against the actual launch instant."""
    wc = snapshot["world_clock"]
    for plan in [*(snapshot.get("npc_plans") or []), *(snapshot.get("consequence_threads") or [])]:
        if isinstance(plan, dict) and type(plan.get("due_in_ticks")) is int:
            plan.update(_time(wc["day"], wc["tick"], plan.pop("due_in_ticks"), cal))


def _link_items(seed, actors, places):
    def ref(rows, name):
        return _unique(rows, name) or name

    for index, obj in enumerate(seed.get("objects") or []):
        if not isinstance(obj, dict):
            continue
        obj.setdefault("id", f"object:{index}")
        obj.setdefault("condition", "intact")
        obj.setdefault("portable", True)
        holder = str(obj.get("holder") or "")
        kind, _, name = holder.partition(":")
        if kind in ("location", "character"):
            obj["holder"] = f"{kind}:{ref(places if kind == 'location' else actors, name)}"
        if obj.get("character_id"):
            obj["character_id"] = ref(actors, obj["character_id"])
    for index, plan in enumerate(seed.get("npc_plans") or []):
        if not isinstance(plan, dict):
            continue
        plan.setdefault("id", f"plan:{index}")
        plan["status"] = "pending"
        for key in ("actor_id", "target_id", "location_id"):
            if plan.get(key):
                plan[key] = ref(places if key == "location_id" else actors, plan[key])
        if plan.get("due_in_ticks") is None:
            plan.pop("due_in_ticks", None)
        else:
            plan.pop("due_day", None)
            plan.pop("due_tick", None)


def _prepare_opening(sc, bp, actors, places, personas, cal):
    own = sc.get("initial_state_snapshot") or {}
    base = bp.get("initial_state_snapshot") or {}
    # Never inherit the first greeting's location, possessions or relationships.
    shared = (
        "character_skills",
        "user_skills",
        "lens_state",
        "locked_fields",
        "fate_check_enabled",
        "fate_difficulty",
        "fate_outcome_override",
        "rules",
    )
    seed = {**{k: deepcopy(base[k]) for k in shared if k in base}, **own}
    wc = seed.get("world_clock") or {}
    label = sc.get("location_name") or wc.get("location")
    place = _unique(places, label)
    if not place and not label and len(places) == 1:
        place = next(iter(places))
    sc["location_ref"] = place
    sc["location_name"] = places[place]["name"] if place else label
    sc["persona_ref"] = _unique(personas, sc["persona_name"]) if sc.get("persona_name") else "persona:0"
    if sc.get("cast_names") is not None:
        sc["cast_refs"] = [_unique(actors, name) or name for name in sc["cast_names"]]
    else:
        sc["cast_refs"] = [
            ref for ref, c in actors.items() if ref.startswith("cast:") and c.get("presence_kind") == "person"
        ]
    phase = sc.get("start_phase") or wc.get("time_of_day") or sc.get("story_time") or cal["phases"][0]["name"]
    tick = sc.get("start_tick")
    if tick is None:
        tick = wc.get("tick")
    if tick is None:
        tick = clock.tick_of_phase(cal, phase)
    day = sc.get("start_day") if sc.get("start_day") is not None else wc.get("day", 1)
    if _integer(tick, 0, cal["ticks_per_day"] - 1):
        phase = clock.phase_at_tick(cal, tick)
    sc.update(start_day=day, start_tick=tick, start_phase=phase, story_time=phase)
    seed["world_clock"] = {
        "day": day,
        "tick": tick,
        "time_of_day": phase,
        "location": sc["location_name"],
        "chronology_log": [],
    }
    opening = sc.get("opening_context") or seed.get("opening_context")
    seed["opening_context"] = {**(opening if isinstance(opening, dict) else {}), "greeting": sc.get("first_mes") or ""}
    seed.setdefault("objects", [])
    seed.setdefault("npc_plans", [])
    seed.setdefault("inventory", [])
    seed.setdefault("consequence_threads", [])
    for i, thread in enumerate(seed["consequence_threads"]):
        if isinstance(thread, dict):
            thread.setdefault("id", f"hook:{i}")
    # The Overseer may deselect a conflicting row. Its suggestion metadata
    # isn't part of the persisted simulation model.
    for key in ("objects", "npc_plans", "consequence_threads", "relationships"):
        if not isinstance(seed.get(key), list):
            continue
        excluded = {
            _key(row.get("name")) for row in seed[key] if isinstance(row, dict) and row.get("selected") is False
        }
        if key == "objects" and excluded:
            seed["inventory"] = [s for s in seed.get("inventory", []) if _key(s) not in excluded]
        seed[key] = [
            {k: v for k, v in row.items() if k not in ("origin", "field_origins", "selected", "locked_fields")}
            for row in seed[key]
            if isinstance(row, dict) and row.get("selected", True)
        ]
    sc.pop("objects", None)
    sc.pop("npc_plans", None)
    _link_items(seed, actors, places)
    sc["initial_state_snapshot"] = seed


def _check_seed(sc, actors, places, cal, error):
    seed = sc.get("initial_state_snapshot")
    if not isinstance(seed, dict):
        error("initial_state_snapshot", "Choose initial conditions for this opening.")
        return
    if not isinstance(seed.get("inventory", []), list):
        error("inventory", "Supply a list of possessions.")
        return
    for key in ("objects", "npc_plans", "consequence_threads"):
        rows = seed.get(key, [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) and _key(row.get("id")) for row in rows):
            error(key, "Each entry needs an identifier.")
            return
        if len({_key(row["id"]) for row in rows}) != len(rows):
            error(key, "Duplicate identifier in this opening.")
    items = {obj["id"]: obj for obj in seed.get("objects", [])}
    threads = {thread["id"]: thread for thread in seed.get("consequence_threads", [])}
    linked_objects = set()
    for index, row in enumerate(items.values()):
        path = f"objects.{index}"
        try:
            obj = SceneObject.model_validate(row)
        except SchemaError as exc:
            error(path, exc.errors()[0]["msg"])
            continue
        kind, _, ref = obj.holder.partition(":")
        if (kind == "location" and ref not in places) or (kind == "character" and ref not in actors):
            error(path, f"Unknown holder: {obj.holder}.")
        if not obj.portable and kind != "location":
            error(path, "A fixed object needs a location.")
        if obj.character_id:
            if actors.get(obj.character_id, {}).get("presence_kind") != "object" or obj.character_id in linked_objects:
                error(path, "Link each object card to a single physical item.")
            linked_objects.add(obj.character_id)
        if kind != "persona" and any(_key(item) == _key(obj.name) for item in seed.get("inventory") or []):
            error(path, f"{obj.name} is also in the persona’s inventory.")
    for i, plan in enumerate(seed.get("npc_plans", [])):
        path = f"npc_plans.{i}"
        record = plan.copy()
        if "due_in_ticks" in record:
            delay = record.pop("due_in_ticks")
            if not _integer(delay, 1, 2_147_483_647):
                error(path, "The plan needs a positive delay.")
                continue
            record.update(_time(sc["start_day"], sc["start_tick"], delay, cal))
        try:
            p = NpcPlan.model_validate(record)
        except SchemaError as exc:
            error(path, exc.errors()[0]["msg"])
            continue
        actor = actors.get(p.actor_id, {})
        if actor.get("presence_kind") != "person" and not (
            actor.get("presence_kind") == "entity" and actor.get("agentive")
        ):
            error(path, "Select an active person or independent entity.")
        if p.location_id not in places or (p.target_id and p.target_id not in actors):
            error(path, "Choose an included place and target.")
        if p.object_id and p.object_id not in items or p.thread_id and p.thread_id not in threads:
            error(path, "Choose an object or obligation in this opening.")
        if (
            p.status != "pending"
            or p.in_transit
            or p.cause_event_id
            or p.due_tick >= cal["ticks_per_day"]
            or (p.due_day, p.due_tick) <= (sc["start_day"], sc["start_tick"])
        ):
            error(path, "An opening plan must be pending, with a future deadline.")
        if p.action == "give" and items.get(p.object_id, {}).get("holder") != f"character:{p.actor_id}":
            error(path, "Only the holder can plan to give an item.")
        if p.action == "tell":
            th = threads.get(p.thread_id, {})
            knowers = th.get("known_by") or th.get("witnesses") or []
            if th.get("visibility") != "public" and not any(
                _key(v) in (_key(actor.get("name")), _key(p.actor_id)) for v in knowers
            ):
                error(path, "The speaker has not learned this fact.")


def prepare_card_preview(blueprint: dict, *, initialize: bool) -> dict:
    """Assign stable draft refs during analysis. On review an invalid selection stays invalid."""
    from services.world_onboarding_service import _normalize_blueprint_calendar

    bp = deepcopy(blueprint)
    issues = []
    # Edit requests carry free-form nested dictionaries. Never use a client
    # supplied list/dict as a hash key or silently fix malformed selections.
    for group in (
        "characters",
        "secondary_npcs",
        "scenarios",
        "locations",
        "location_connections",
        "persona_archetypes",
    ):
        for index, row in enumerate(bp.get(group, [])):
            if not isinstance(row, dict):
                issues.append({"path": f"{group}.{index}", "level": "error", "message": "Expected a row object."})
                continue
            for field, value in row.items():
                if field.endswith("_ref") and value is not None and not isinstance(value, str):
                    issues.append(
                        {"path": f"{group}.{index}.{field}", "level": "error", "message": "Choose an included row."}
                    )
            if group in ("characters", "secondary_npcs"):
                slots = row.get("schedule") or []
                if not isinstance(slots, list) or any(
                    isinstance(s, dict) and not isinstance(s.get("location_ref", ""), str) for s in slots
                ):
                    issues.append(
                        {
                            "path": f"{group}.{index}.schedule",
                            "level": "error",
                            "message": "Choose valid routine places.",
                        }
                    )
    if issues:
        bp["readiness"] = {"ready": False, "issues": issues}
        return bp

    def issue(path, message, level="error"):
        issues.append({"path": path, "level": level, "message": message})

    world = bp.get("world") or {}
    if initialize:
        for row in bp.get("characters", []):
            row.setdefault("origin", "card")
        if (bp.get("source_card") or {}).get("name"):
            bp["source_card"].setdefault("origin", "card")
    if not _key(world.get("name")):
        issue("world.name", "Name the world.")
    if not _key(world.get("description")):
        issue("world.description", "Add a description for a richer setting.", "warning")
    if not world.get("art_prompts"):
        issue("world.art_prompts", "No artwork yet. Play does not need art.", "warning")
    cfg = world.get("calendar")
    if initialize and (cfg is None or isinstance(cfg, dict)):
        normalized = _normalize_blueprint_calendar(cfg, world_name=world.get("name", ""))
        world["calendar"] = cfg = {**(cfg or {}), **normalized}
    cal = clock.resolve_calendar(SimpleNamespace(calendar=cfg))
    bands = cal["phases"]
    if (
        not isinstance(cfg, dict)
        or not cfg.get("phases")
        or cfg.get("phases") != bands
        or not all(_integer(cfg.get(k), 1, upper) for k, upper in (("hours_per_day", 72), ("minutes_per_hour", 240)))
        or len({p["start_tick"] for p in bands}) != len(bands)
    ):
        issue("world.calendar", "Use valid day dimensions and ordered, distinct phase bands within the day.")
    if bp.get("source_type") == "character_card" and (
        world.get("auto_merge_by_name")
        or world.get("mode") == "merge"
        or any(c.get("existing_character_id") for c in bp.get("characters", []))
    ):
        issue("world", "Use Enrich world to review changes to an existing world, or create an independent copy.")
    report = (bp.get("analysis_meta") or {}).get("enrichment_report") or {}
    if isinstance(report, dict):
        for warning in report.get("warnings") or []:
            issue("analysis", str(warning), "warning")
        for conflict in report.get("conflicts") or []:
            if isinstance(conflict, dict):
                issue(
                    str(conflict.get("path") or "analysis"),
                    str(conflict.get("reason") or "Check against source."),
                    "warning",
                )
    if (bp.get("analysis_meta") or {}).get("engine_used") in ("heuristic", "error", "timeout"):
        issue("analysis", "AI analysis was unavailable; check the proposed defaults.", "warning")

    refs = set()
    places, personas, actors = {}, {}, {}
    for key, prefix, target in (
        ("characters", "cast", actors),
        ("secondary_npcs", "npc", actors),
        ("locations", "place", places),
        ("persona", "persona", personas),
        ("persona_archetypes", "persona", personas),
    ):
        rows = [bp.get("persona") or {}] if key == "persona" else bp.get(key, [])
        for idx, row in enumerate(rows):
            path = f"{key}.{idx}"
            if initialize:
                row.setdefault("ref", f"{prefix}:{idx + int(key == 'persona_archetypes')}")
            ref = row.get("ref")
            if not _key(ref) or ref in refs:
                issue(path, "Expected a unique draft reference.")
                continue
            refs.add(ref)
            if (
                not row.get("selected", True)
                or not row.get("create", True)
                or (key == "secondary_npcs" and not row.get("create_character"))
            ):
                continue
            if not _key(row.get("name")):
                issue(f"{path}.name", "Enter a name.")
            if target is actors:
                if initialize:
                    row.setdefault("presence_kind", "person")
                    row.setdefault("cast_tier", "main")
                    row.setdefault("binding_scope", "location" if row["cast_tier"] == "role" else "world")
                if (
                    row.get("presence_kind") not in Character.PRESENCE_KINDS
                    or row.get("cast_tier") not in Character.CAST_TIERS
                    or row.get("binding_scope") not in Character.BINDING_SCOPES
                ):
                    issue(path, "Choose a valid kind, cast tier and binding.")
            if any(_key(other.get("name")) == _key(row.get("name")) for other in target.values()):
                issue(f"{path}.name", "Another included row has the same name. Use distinct names to remove ambiguity.")
            target[ref] = row
    if not any(row.get("selected", True) for row in bp.get("characters", [])):
        issue("characters", "Keep a focal card, even for a setting.")
    if not personas:
        issue("persona", "Choose at least one playable persona.")
    if not places:
        issue("locations", "Name at least one place.")
    for ref, actor in actors.items():
        if initialize and actor.get("default_location"):
            actor["default_location_ref"] = _unique(places, actor["default_location"])
        if actor.get("binding_scope") == "location" and actor.get("default_location_ref") not in places:
            issue(ref, "Choose a base place for this role.")
        if actor.get("presence_kind") == "person" and not actor.get("schedule"):
            issue(ref, "No routine yet.", "warning")
        for slot in actor.get("schedule") or []:
            if not isinstance(slot, dict):
                issue(ref, "Invalid routine.")
                continue
            if initialize:
                slot["location_ref"] = _unique(places, slot.get("location_name") or slot.get("location"))
            if slot.get("location_ref") not in places or slot.get("phase") not in clock.phase_names(cal):
                issue(ref, "Choose a valid place and phase for each routine.")
    connected = set()
    for idx, edge in enumerate(bp.get("location_connections", [])):
        if not isinstance(edge, dict):
            issue(f"location_connections.{idx}", "Expected a connection object.")
            continue
        if not edge.get("selected", True):
            continue
        if initialize:
            edge["from_ref"] = _unique(places, edge.get("from") or edge.get("source"))
            edge["to_ref"] = _unique(places, edge.get("to") or edge.get("target"))
        a, b = edge.get("from_ref"), edge.get("to_ref")
        if a not in places or b not in places or a == b or not _integer(edge.get("travel_ticks"), 1, 2_147_483_647):
            issue(f"location_connections.{idx}", "Connect two included places with a positive travel cost.")
        else:
            connected.update([a, b])
    if len(places) > 1 and set(places) - connected:
        issue("location_connections", "Some places have no routes yet.", "warning")
    book = bp.get("lorebook") or {}
    if not isinstance(book, dict):
        issue("lorebook", "Expected a lorebook object.")
        book = {}
    for i, row in enumerate(book.get("entries") or []):
        if not isinstance(row, dict):
            issue(f"lorebook.entries.{i}", "Expected a lore entry.")
            continue
        if initialize:
            row.setdefault("origin", "generated")
        if (
            row.get("origin") == "generated"
            and row.get("selected", True)
            and not any(_key(k) for k in row.get("keys") or [])
        ):
            issue(f"lorebook.entries.{i}", "Choose a trigger for generated lore or exclude the suggestion.")
    openings = bp.get("scenarios", [])
    if initialize and not openings:
        source = bp.get("source_card") or {}
        openings = bp["scenarios"] = [
            {
                "id": "scenario_0",
                "title": "A beginning",
                "is_primary": True,
                "selected": True,
                "first_mes": source.get("scenario") or "",
                "origin": "generated",
            }
        ]
    selected = [sc for sc in openings if sc.get("selected", True)]
    if initialize and selected and not any(sc.get("is_primary") for sc in selected):
        selected[0]["is_primary"] = True
    if not selected or sum(bool(sc.get("is_primary")) for sc in selected) != 1:
        issue("scenarios", "Select one primary opening.")
    for idx, sc in enumerate(openings):
        path = f"scenarios.{idx}"
        if not isinstance(sc, dict):
            issue(path, "Expected an opening object.")
            continue
        if not _key(sc.get("id")) or sc["id"] in refs:
            issue(path, "Expected a unique opening reference.")
        else:
            refs.add(sc["id"])
        if initialize:
            _prepare_opening(sc, bp, actors, places, personas, cal)
        if not sc.get("selected", True):
            continue
        if not _key(sc.get("first_mes")) or not _key(sc.get("title")):
            issue(path, "Enter the opening and its title.")
        if sc.get("location_ref") not in places:
            issue(path + ".location_ref", "Choose a named starting place.")
        if sc.get("persona_ref") not in personas:
            issue(path + ".persona_ref", "Choose an included persona.")
        cast = sc.get("cast_refs")
        if (
            not isinstance(cast, list)
            or any(
                not isinstance(ref, str)
                or ref not in actors
                or actors[ref].get("presence_kind") in ("setting", "place", "interface", "object")
                for ref in cast
            )
            or len(set(cast)) != len(cast)
        ):
            issue(path + ".cast_refs", "Choose only distinct, physically present actors.")
        if not _integer(sc.get("start_day"), 1, 2_147_483_647) or not _integer(
            sc.get("start_tick"), 0, cal["ticks_per_day"] - 1
        ):
            issue(path + ".start_tick", "Choose an exact instant inside this world’s day.")
            continue
        if sc.get("start_phase") != clock.phase_at_tick(cal, sc["start_tick"]):
            issue(path + ".start_phase", "The phase does not match the start time.")
        _check_seed(sc, actors, places, cal, lambda field, message: issue(f"{path}.{field}", message))
        seed = sc.get("initial_state_snapshot")
        if isinstance(seed, dict) and not (seed.get("consequence_threads") or seed.get("npc_plans")):
            issue(path, "No outstanding obligation or plan.", "warning")
    bp["readiness"] = {"ready": not any(i["level"] == "error" for i in issues), "issues": issues}
    return bp
