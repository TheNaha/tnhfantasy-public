import { useMutation, useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';

/**
 * The two vault-wide read models that no entity-scoped invalidation reaches.
 *
 * `useTimeline` (the Activity feed) unions messages, chapters, memories and
 * images, and `useWorldVaultDashboard` counts every entity type. Both are
 * derived aggregates, so an entity mutation cannot invalidate them by its own id
 * — and nothing did, at all. The consequence was that sending a message left
 * the Activity feed missing it for the full 5-minute global `staleTime`
 * (`refetchOnWindowFocus` is off globally, so nothing bounded it), and the
 * roleplay front door's count cards read stale numbers.
 *
 * There is no websocket subscription for either: `api/websocket.js`'s
 * `EventTypes` has no timeline or dashboard topic, and no provider pushes one.
 * Invalidation is the only mechanism available, so every mutation that moves one
 * of these aggregates calls this.
 *
 * Both keys come from the shared `QUERY_KEYS` factory, so this module needs no
 * import from `useTimeline`: `useTimeline` builds `TIMELINE_KEY` through the
 * same `buildQueryKey(QUERY_KEYS.TIMELINE)`, and
 * `src/hooks/useVaultAggregateInvalidation.test.js` asserts the two spellings
 * are the same key.
 */
/**
 * Invalidate everything a raw `api.*` vault write can make stale: the
 * aggregates above plus the member-list namespaces chats/stories render
 * from (system-prompt previews, story readers — STATE_MANAGEMENT.md §5,
 * "every write invalidates what reads it"). For panels that write via raw
 * `api.*` instead of the resource hooks. Null-client safe for
 * QueryClient-less test harnesses.
 */
export function notifyVaultChanged(queryClient) {
    if (!queryClient) return;
    invalidateVaultAggregates(queryClient);
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHARACTERS) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.LOREBOOKS) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.LOCATIONS) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.PERSONAS) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.SCENARIOS) });
}

export function invalidateVaultAggregates(queryClient) {
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.TIMELINE) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.DASHBOARD) });
    // Two more read models with readers and, before this, no writer at all:
    // the vault search results and the deep-linked mention card
    // (`hooks/useWorldVaultSearch.js`). Nothing else ever named either key, and
    // their `staleTime` (30s/60s) plus the global `refetchOnWindowFocus: false`
    // meant an edit could leave them stale indefinitely.
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.SEARCH) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.ENTITY) });
}

/**
 * The world dashboards a membership change rewrites.
 *
 * `World.character_ids` / `story_ids` / `chat_ids` / `location_ids` are a
 * denormalised index; `GET /worlds/{id}/dashboard` resolves them against the
 * member tables. So the writers that change what a dashboard shows are the
 * MEMBER mutations (a character/story/chat/location moving into or out of a
 * world), and none of them invalidated `['world_vault','worlds',…]` — only
 * `useDeleteWorld` did. A dashboard reopened inside the 5-minute stale window
 * listed the previous membership.
 *
 * Invalidates the whole `worlds` namespace (list + detail + dashboard) rather
 * than one id, because the mutation does not know which worlds it moved the row
 * between. The worlds list is tiny, and only ACTIVE queries refetch.
 */
export function invalidateWorldMembership(queryClient) {
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS) });
}

/**
 * `onDone` is the caller's extra work after the invalidation this helper
 * already does; it is not the mutation's own `onSuccess` (which is the
 * `onSuccess:` key below). Same name, two different things.
 *
 * Every mutation here surfaces its failure. They did not before: no
 * `onError`, and no optimistic update, so a rejected write produced neither a
 * visible change nor a message. The Story sandbox alone drives roughly twenty
 * of these through its context panel — character/lorebook/location link
 * toggles, the AI model, the agentic-depth slider, the sampling overrides,
 * archive, and the onBlur-saved `genre` / `word_count_goal` / `description` /
 * `memory` fields — and a 4xx on any of them read as "the toggle does nothing".
 */
export function reportError(action, error) {
    // `api` raises `ApiError`, whose message is already extracted from the
    // response body, so the raw message is the useful one. The status is
    // appended because "Failed to save story" alone does not distinguish a 400
    // the user caused from a 500 they did not.
    const detail = error?.message || 'Unknown error';
    const status = error?.status ? ` (${error.status})` : '';
    toast.error(`Failed to ${action}${status}: ${detail}`);
}

export function useCreateResource({ basePath, listQueryKey, onDone, entityName = 'item' }) {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: (data) => api.post(basePath, data),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: listQueryKey });
            invalidateVaultAggregates(queryClient);
            // A create can be born inside a world (`world_id` on the payload),
            // and `GET /worlds/{id}/dashboard` resolves membership from the
            // member tables. Every UPDATE and DELETE hook already does this;
            // no create did, so a world reopened inside the 5-minute stale
            // window listed its previous membership. Unconditional here rather
            // than per call site so a new member resource cannot forget it —
            // for a persona or agent create it costs one list refetch, and only
            // for queries that are actually mounted.
            invalidateWorldMembership(queryClient);
            onDone?.(queryClient);
        },
        onError: (error) => reportError(`create ${entityName}`, error),
    });
}

export function useDeleteResource({ basePath, listQueryKey, onDone, entityName = 'item' }) {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: (id) => api.delete(`${basePath}/${id}`),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: listQueryKey });
            invalidateVaultAggregates(queryClient);
            // Deleting a member removes it from `GET /worlds/{id}/dashboard`,
            // which resolves membership from the member tables. The per-resource
            // `onDone` only sometimes adds this (locations and scenarios do,
            // characters/stories/chats/lorebooks/voices do not), so a member
            // deleted while its world's dashboard was open stayed listed there
            // for the rest of the 5-minute stale window — and clicking it lands
            // on the 404 path. Unconditional, like `useCreateResource`, so a new
            // member resource cannot forget it.
            invalidateWorldMembership(queryClient);
            onDone?.(queryClient);
        },
        onError: (error) => reportError(`delete ${entityName}`, error),
    });
}

/**
 * `detailQueryKey` is OPTIONAL and was load-bearing by accident.
 *
 * It had no default and was called unconditionally in `onSuccess`, and
 * `useUpdatePersona` — the only one of six call sites that omitted it — raised a
 * `TypeError` there. react-query awaits `onSuccess` inside its own `try`, so the
 * TypeError was swallowed and dispatched as an *error*: the PATCH had already
 * succeeded, and the user got two red toasts, an edit form that never closed,
 * and a success callback that never ran. A missing optional argument became a
 * silent data-corruption-shaped failure in every future caller, so the guard
 * lives here rather than at the one call site that happened to trip it.
 *
 * Passing `detailQueryKey` is still correct and worth doing where a detail query
 * really exists (see `useUpdateLocation`), but it is no longer required.
 */
export function useUpdateResource({ basePath, listQueryKey, detailQueryKey, onDone, entityName = 'item' }) {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ id, ...data }) => api.put(`${basePath}/${id}`, data),
        onSuccess: (_, variables) => {
            queryClient.invalidateQueries({ queryKey: listQueryKey });
            if (detailQueryKey) {
                queryClient.invalidateQueries({ queryKey: detailQueryKey(variables.id) });
            }
            invalidateVaultAggregates(queryClient);
            // An update can move a member in or out of a world (`world_id` is an
            // editable field), which changes that world's dashboard membership
            // exactly as a delete does. Same reasoning as `useDeleteResource`.
            invalidateWorldMembership(queryClient);
            onDone?.(queryClient, variables);
        },
        onError: (error) => reportError(`save ${entityName}`, error),
    });
}
