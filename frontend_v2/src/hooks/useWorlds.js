import { useQuery } from '@tanstack/react-query';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { useCreateResource, useDeleteResource, useUpdateResource } from './useWorldVaultResource';

const WORLDS_KEY = buildQueryKey(QUERY_KEYS.WORLDS);
const WORLD_DETAIL_KEY = (id) => buildQueryKey(QUERY_KEYS.WORLDS, id);

/**
 * The World Vault's grouping entity.
 *
 * `a338abc0` renamed the server-side `Campaign` resource to `World` and deleted
 * `campaigns.py`, but left the frontend pointing at `/api/v2/campaigns` on all
 * five verbs. The old page had no `isError` branch, so the 404 rendered as
 * "No campaigns yet" with a working-looking button, and the failure reached the
 * sidebar, the ⌘K palette, the roleplay front door and the count card (which read
 * 0 forever) without a single visible error. The route is `/api/v2/worlds` and
 * the request models are `WorldCreate` / `WorldUpdate`.
 */
export const useWorlds = () => {
    return useQuery({
        queryKey: WORLDS_KEY,
        queryFn: ({ signal }) => api.get('/api/v2/worlds', { signal }),
    });
};

/**
 * The world's membership index, resolved to real rows.
 *
 * `character_ids` / `story_ids` / `chat_ids` / `location_ids` on a `World` are a
 * denormalised index, not ownership of record — a Chat's or Story's `world_id`
 * column is. This route joins the index against the tables, which is why it
 * exists separately from the list.
 */
export const useWorldDashboard = (worldId) => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId, 'dashboard'),
        queryFn: ({ signal }) => api.get(`/api/v2/worlds/${worldId}/dashboard`, { signal }),
        enabled: !!worldId,
    });
};

export const useCreateWorld = () => useCreateResource({ basePath: '/api/v2/worlds', listQueryKey: WORLDS_KEY });

export const useUpdateWorld = () => useUpdateResource({
    basePath: '/api/v2/worlds',
    listQueryKey: WORLDS_KEY,
    detailQueryKey: WORLD_DETAIL_KEY,
});

export const useDeleteWorld = () => useDeleteResource({
    basePath: '/api/v2/worlds',
    listQueryKey: WORLDS_KEY,
    // `detach_world` nulls `world_id` on every member table — Character,
    // Lorebook, Location, Scenario, VoiceModel, Story and Chat — so deleting a
    // world rewrites seven lists. Only the world list was refreshed, leaving a
    // deleted world id selected in each entity's world picker and a chat's
    // cached prompt preview built from a world that no longer exists.
    onDone: (queryClient) => {
        for (const key of [
            QUERY_KEYS.CHARACTERS,
            QUERY_KEYS.CHATS,
            QUERY_KEYS.STORIES,
            QUERY_KEYS.LOCATIONS,
            QUERY_KEYS.LOREBOOKS,
            QUERY_KEYS.SCENARIOS,
            QUERY_KEYS.VOICES,
        ]) {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(key) });
        }
    },
});
