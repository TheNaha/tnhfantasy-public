import { useQuery } from '@tanstack/react-query';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { useCreateResource, useDeleteResource, useUpdateResource, invalidateWorldMembership } from './useWorldVaultResource';

const LOCATIONS_KEY = buildQueryKey(QUERY_KEYS.LOCATIONS);
const LOCATION_DETAIL_KEY = (id) => buildQueryKey(QUERY_KEYS.LOCATIONS, id);

export const useLocations = () => {
    return useQuery({
        queryKey: LOCATIONS_KEY,
        queryFn: ({ signal }) => api.get('/api/v2/locations', { signal }),
    });
};

export const useLocation = (locationId) => {
    return useQuery({
        queryKey: LOCATION_DETAIL_KEY(locationId),
        queryFn: ({ signal }) => api.get(`/api/v2/locations/${locationId}`, { signal }),
        enabled: !!locationId,
    });
};

export const useCreateLocation = () => useCreateResource({ basePath: '/api/v2/locations', listQueryKey: LOCATIONS_KEY });

// A location's description/atmosphere is a section of every chat's prompt
// (`context_builder.py`), and the delete nulls `chat.location_id` and scrubs
// `story.location_ids` (`services/reference_cleanup.py`) — the same reach the
// lorebook delete already accounts for.
export const invalidateLocationReaders = (queryClient) => {
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
    // `Location.world_id` may have changed (or been detached on delete), which a
    // world's dashboard resolves from the member tables.
    invalidateWorldMembership(queryClient);
};

export const useUpdateLocation = () => useUpdateResource({
    basePath: '/api/v2/locations',
    listQueryKey: LOCATIONS_KEY,
    detailQueryKey: LOCATION_DETAIL_KEY,
    onDone: invalidateLocationReaders,
});

export const useDeleteLocation = () => useDeleteResource({
    basePath: '/api/v2/locations',
    listQueryKey: LOCATIONS_KEY,
    onDone: invalidateLocationReaders,
});

export const useSearchLocations = (query) => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.LOCATIONS, 'search', query),
        queryFn: ({ signal }) => api.get('/api/v2/locations/search', { params: { q: query }, signal }),
        enabled: !!query && query.length >= 2,
    });
};


