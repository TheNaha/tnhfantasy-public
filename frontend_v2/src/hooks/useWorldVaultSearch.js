import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { reportError } from './useWorldVaultResource';

/**
 * Backend bound, mirrored here: `search_entities` declares
 * `q: str = Query(..., min_length=2)` in
 * backend_v2/api/routes/world_vault/world_hub.py. That argument is a bare
 * FastAPI Query default, not an exported constant, so there is nothing to
 * import. A one-character query is a guaranteed 422, not a zero-result
 * search, so the hook stays disabled until the minimum is met.
 */
export const WORLD_VAULT_SEARCH_MIN_LENGTH = 2;

/**
 * The exact set of deep-link parameter names a story @mention can carry.
 * `StoryEditor` writes `/world-vault?${item._type}=${item.id}` where `_type`
 * comes from `MentionPicker` (character, lorebook), and `StorySandbox`
 * re-parses character|lorebook|location. Nothing else writes these params.
 */
export const WORLD_VAULT_MENTION_TYPES = ['character', 'lorebook', 'location'];

const ENTITY_PATHS = {
    character: '/api/v2/characters',
    lorebook: '/api/v2/lorebooks',
    location: '/api/v2/locations',
};

/**
 * Unified search across all World Vault entities.
 * Returns characters, chats, stories, lorebooks, locations, scenarios, voices,
 * and memories that match the query string.
 */
export const useWorldVaultSearch = (query, type = null) => {
    const q = (query ?? '').trim();
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.SEARCH, q, type),
        queryFn: ({ signal }) => {
            const params = new URLSearchParams({ q });
            if (type) params.set('type', type);
            return api.get(`/api/v2/world-vault/search?${params.toString()}`, { signal });
        },
        enabled: q.length >= WORLD_VAULT_SEARCH_MIN_LENGTH,
        staleTime: 30000,
    });
};

/**
 * Fetch one vault entity by id. Search matches on name/description, so a
 * mention's id cannot be resolved through `useWorldVaultSearch`; this is what
 * turns `/world-vault?character=<id>` into a real, clickable result.
 */
export const useWorldVaultEntity = (type, id) => {
    const base = ENTITY_PATHS[type];
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.ENTITY, type, id),
        queryFn: ({ signal }) => api.get(`${base}/${id}`, { signal }),
        enabled: !!base && !!id,
        staleTime: 60000,
        // A deleted or cross-instance id is a dead link, not a transient
        // failure worth retrying.
        retry: false,
    });
};

/**
 * Get entity counts and recent activity for the World Vault Hub.
 */
export const useWorldVaultDashboard = () => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.DASHBOARD),
        queryFn: ({ signal }) => api.get('/api/v2/world-vault/entities', { signal }),
        staleTime: 60000,
    });
};

/**
 * Get entity relationship graph for the World Vault Hub.
 */
export const useWorldVaultRelationships = () => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.RELATIONSHIPS),
        queryFn: ({ signal }) => api.get('/api/v2/world-vault/relationships', { signal }),
        staleTime: 60000,
    });
};

export const useGraphLayout = (name = 'default') => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.GRAPH_LAYOUT, name),
        queryFn: ({ signal }) => api.get(`/api/v2/world-vault/graph-layout/?name=${encodeURIComponent(name)}`, { signal }),
        enabled: !!name,
        staleTime: 30000,
    });
};

export const useSaveGraphLayout = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ name = 'default', nodes }) =>
            api.put(`/api/v2/world-vault/graph-layout/?name=${encodeURIComponent(name)}`, { nodes }),
        onSuccess: (_, { name = 'default' }) => {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.GRAPH_LAYOUT, name) });
        },
        onError: (error) => reportError('save graph layout', error),
    });
};

/**
 * Discard the saved layout.
 *
 * The route existed (`DELETE /api/v2/world-vault/graph-layout/?name=…`) and
 * nothing in the frontend called it, so "Reset layout" could not be implemented
 * honestly: it reloaded the page, which re-read the saved layout and restored
 * exactly what the user was trying to discard.
 */
export const useDeleteGraphLayout = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ name = 'default' } = {}) =>
            api.delete(`/api/v2/world-vault/graph-layout/?name=${encodeURIComponent(name)}`),
        onSuccess: (_, { name = 'default' }) => {
            queryClient.setQueryData(buildQueryKey(QUERY_KEYS.GRAPH_LAYOUT, name), null);
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.GRAPH_LAYOUT, name) });
        },
        onError: (error) => reportError('reset graph layout', error),
    });
};

/**
 * Stored graph edges — explicit, named relationships between vault entities
 * that complement the derived FK-based edges from `get_relationships`.
 */
export const useGraphEdges = () => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.GRAPH_EDGES),
        queryFn: ({ signal }) => api.get('/api/v2/world-vault/graph-edges', { signal }),
        staleTime: 60000,
    });
};

export const useCreateGraphEdge = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: (edge) =>
            api.post('/api/v2/world-vault/graph-edges', edge),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.GRAPH_EDGES) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.RELATIONSHIPS) });
        },
        onError: (error) => reportError('create relationship link', error),
    });
};

export const useDeleteGraphEdge = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ edgeId }) =>
            api.delete(`/api/v2/world-vault/graph-edges/${encodeURIComponent(edgeId)}`),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.GRAPH_EDGES) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.RELATIONSHIPS) });
        },
        onError: (error) => reportError('delete relationship link', error),
    });
};
