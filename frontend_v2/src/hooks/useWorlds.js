import { useContext } from 'react';
import { QueryClientContext, useMutation, useQuery } from '@tanstack/react-query';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { reportError, useCreateResource, useDeleteResource, useUpdateResource } from './useWorldVaultResource';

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
export const useWorldDashboard = (worldId, timelineId = 'latest') => {
    const tlParam = timelineId || 'latest';
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId, 'dashboard', tlParam),
        queryFn: ({ signal }) => {
            const q = tlParam && tlParam !== 'latest' ? `?timeline_id=${encodeURIComponent(tlParam)}` : '';
            return api.get(`/api/v2/worlds/${worldId}/dashboard${q}`, { signal });
        },
        enabled: !!worldId,
    });
};
/**
 * Crossover grants touching one world (both directions): a foreign entity is
 * usable inside this world only behind one of these labelled WorldEdge rows.
 */
export const useWorldCrossovers = (worldId) => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId, 'crossovers'),
        queryFn: ({ signal }) => api.get(`/api/v2/worlds/${worldId}/crossovers`, { signal }),
        enabled: !!worldId,
    });
};

/**
 * Every timeline lived in this world, as lanes (start clock, HEAD/tip
 * commits, fork lineage, commit counts) for the dashboard's timeline view.
 */
export const useWorldTimelines = (worldId) => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId, 'timelines'),
        queryFn: ({ signal }) => api.get(`/api/v2/worlds/${worldId}/timelines`, { signal }),
        enabled: !!worldId,
    });
};

export const useWorldTimelineGraph = (worldId) => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId, 'timeline-graph'),
        queryFn: ({ signal }) => api.get(`/api/v2/worlds/${worldId}/timeline-graph`, { signal }),
        enabled: !!worldId,
    });
};

export const useWorldPresence = (worldId, tick, timelineId = null) => {
    const params = new URLSearchParams();
    if (tick != null) params.set('tick', String(tick));
    if (timelineId) params.set('timeline_id', String(timelineId));
    const qs = params.toString();
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId, 'presence', timelineId || 'canon', tick ?? 'default'),
        queryFn: ({ signal }) =>
            api.get(`/api/v2/worlds/${worldId}/presence${qs ? `?${qs}` : ''}`, { signal }),
        enabled: !!worldId,
    });
};

export const useGenerateWorldArt = () => {
    const queryClient = useContext(QueryClientContext);
    return useMutation({
        mutationFn: ({ worldId, art_kind = 'cover', prompt }) =>
            api.post(`/api/v2/worlds/${worldId}/generate-art`, { art_kind, ...(prompt ? { prompt } : {}) }),
        onSuccess: (_data, vars) => {
            if (!queryClient) return;
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, vars.worldId, 'dashboard') });
            queryClient.invalidateQueries({ queryKey: WORLDS_KEY });
        },
        onError: (error) => reportError('generate world art', error),
    });
};

/**
 * Grant a crossover without a hook: panels also render in QueryClient-less
 * harnesses (focused unit tests), where `useMutation` throws. Pass the
 * ambient client (via `useContext(QueryClientContext)`) to invalidate.
 */
export async function grantCrossover({ source_world_id, target_world_id, note }, queryClient) {
    const created = await api.post(`/api/v2/worlds/${source_world_id}/crossovers`, { target_world_id, note });
    if (queryClient) {
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, source_world_id, 'crossovers') });
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, target_world_id, 'crossovers') });
        queryClient.invalidateQueries({ queryKey: WORLDS_KEY });
    }
    return created;
}

export const useCreateCrossover = () => {
    const queryClient = useContext(QueryClientContext);
    return useMutation({
        mutationFn: (vars) => grantCrossover(vars, queryClient),
        onError: (error) => reportError('grant crossover', error),
    });
};

export const useDeleteCrossover = () => {
    const queryClient = useContext(QueryClientContext);
    return useMutation({
        mutationFn: ({ world_id, edge_id }) => api.delete(`/api/v2/worlds/${world_id}/crossovers/${edge_id}`),
        onSuccess: (_data, vars) => {
            if (!queryClient) return;
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, vars.world_id, 'crossovers') });
            queryClient.invalidateQueries({ queryKey: WORLDS_KEY });
        },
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
