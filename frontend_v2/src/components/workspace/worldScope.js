/**
 * World-scope partitioning for entity pickers.
 *
 * Every narrative entity belongs to a world (the shared bucket when it has
 * none of its own). Inside a world-scoped picker — a chat or story that lives
 * in world W — items fall into three honest buckets:
 *
 *   mine    — `item.world_id === W`: no badge, no friction.
 *   shared  — the bucket world: compatible with every scope, labelled Shared.
 *   foreign — another real world: usable here only behind an explicit
 *             crossover grant (backend enforces this; the UI labels it).
 *
 * Pure functions, no hooks — the wizard and the context panels partition the
 * same way so "where does this belong?" reads the same everywhere.
 */

export function bucketWorldId(worlds = []) {
    return worlds.find((w) => w?.is_shared_bucket)?.id || null;
}

/**
 * Partition items by their world relative to the scope's world.
 * Items with no `world_id` count as shared (pre-backfill rows).
 */
export function partitionByWorld(items = [], worldId, bucketId) {
    const mine = [];
    const shared = [];
    const foreign = [];
    for (const item of items || []) {
        const wid = item?.world_id || null;
        if (!wid || (bucketId && wid === bucketId)) {
            shared.push(item);
        } else if (worldId && wid === worldId) {
            mine.push(item);
        } else {
            foreign.push(item);
        }
    }
    return { mine, shared, foreign };
}

/**
 * Display label for an item's owning world in a foreign section/badge.
 * Returns '' for mine/shared handled by the caller, the world name otherwise,
 * and 'Another world' when the owning world row is not in the loaded list.
 */
export function worldBadge(item, worlds = [], bucketId) {
    const wid = item?.world_id || null;
    if (!wid) return 'Shared';
    if (bucketId && wid === bucketId) return 'Shared';
    const world = (worlds || []).find((w) => w?.id === wid);
    return world?.name || 'Another world';
}

/** Display name for a scenario group (row 0's name) or a singleton. */
export function scenarioGroupLabel(scenario, groupRows) {
    if (!scenario) return '';
    if (scenario.group_id && groupRows?.length > 1) {
        return scenario.name;
    }
    return scenario.name;
}

/**
 * Collapse scenario rows by `group_id` for pickers/graph display.
 * Returns entries: `{ key, label, variants, groupId }` where `variants` are
 * the original rows (variant 0 first). Singletons (null group or one row)
 * pass through as one-variant entries. Rows are never merged or dropped.
 */
export function groupScenarios(scenarios = []) {
    const byGroup = new Map();
    const entries = [];
    for (const scenario of scenarios || []) {
        const groupId = scenario?.group_id || null;
        if (!groupId) {
            entries.push({ key: scenario.id, label: scenario.name, variants: [scenario], groupId: null });
            continue;
        }
        let entry = byGroup.get(groupId);
        if (!entry) {
            entry = { key: `group:${groupId}`, label: scenario.name, variants: [], groupId };
            byGroup.set(groupId, entry);
            entries.push(entry);
        }
        entry.variants.push(scenario);
        if ((scenario.variant_index ?? 0) === 0) entry.label = scenario.name;
    }
    for (const entry of entries) {
        entry.variants.sort((a, b) => (a.variant_index ?? 0) - (b.variant_index ?? 0));
        if (entry.variants.length > 1 && entry.label === entry.variants[0].name) {
            entry.label = entry.variants[0].name;
        }
    }
    return entries;
}
