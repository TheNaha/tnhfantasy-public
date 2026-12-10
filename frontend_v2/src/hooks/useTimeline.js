import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { invalidateVaultAggregates } from './useWorldVaultResource';

/**
 * Every filter combination's key shares this prefix, so one invalidation of
 * `TIMELINE_KEY` reaches all of them — the Activity page changes its filter set
 * (and therefore its key) on every chip click, and invalidating the exact key of
 * the query that happened to be mounted would leave the other four stale.
 */
export const TIMELINE_KEY = buildQueryKey(QUERY_KEYS.TIMELINE);

/**
 * Callers may pass a filter in camelCase; the route spells it snake_case. Only
 * the ones that differ are listed — everything else is already a valid query
 * parameter and is forwarded verbatim, which is why the `location` filter stays
 * `location` (it takes a location *name*, matching `Chat.story_location`).
 */
const PARAM_NAMES = {
    worldId: 'world_id',
};

export const useTimeline = (filters = {}) => {
    return useQuery({
        queryKey: buildQueryKey(QUERY_KEYS.TIMELINE, filters),
        queryFn: ({ signal }) => {
            const params = new URLSearchParams();
            Object.entries(filters).forEach(([key, value]) => {
                if (value) params.set(PARAM_NAMES[key] || key, value);
            });
            return api.get(`/api/v2/timeline?${params.toString()}`, { signal });
        },
        enabled: true,
    });
};


/**
 * First-class Timeline rows (one lived trajectory per chat/story): spine
 * reads + HEAD movement. Distinct from the Activity feed `useTimeline`
 * above — same filename, different resource (`/timelines/*`, `/chats/:id/timeline`).
 */
export const useChatTimeline = (chatId) => useQuery({
    queryKey: buildQueryKey(QUERY_KEYS.CHATS, chatId, 'timeline'),
    queryFn: ({ signal }) => api.get(`/api/v2/chats/${chatId}/timeline`, { signal }),
    enabled: !!chatId,
});

export const useStoryTimeline = (storyId) => useQuery({
    queryKey: buildQueryKey(QUERY_KEYS.STORIES, storyId, 'timeline'),
    queryFn: ({ signal }) => api.get(`/api/v2/stories/${storyId}/timeline`, { signal }),
    enabled: !!storyId,
});

export const useRewindTimeline = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ timelineId, commitId }) =>
            api.post(`/api/v2/timelines/${timelineId}/rewind`, { commit_id: commitId }),
        onSuccess: () => {
            // Prefix forms (no id segment): `buildQueryKey(CHATS)` reaches
            // every chat/timeline key; an `undefined` segment or a bare
            // `QUERY_KEYS.CHATS` string matches nothing (keys start with
            // 'world_vault'), which is what these used to do — the rewind
            // never refreshed the transcript or the other spine instance.
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MESSAGES) });
            invalidateVaultAggregates(queryClient);
        },
    });
};

export const useTimeJump = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ timelineId, day, tick = null, phase = null, locationLabel = null, summary = null }) =>
            api.post(`/api/v2/timelines/${timelineId}/time-jump`, {
                day,
                tick,
                phase,
                location_label: locationLabel,
                summary,
            }),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MESSAGES) });
            invalidateVaultAggregates(queryClient);
        },
    });
};

export const useForkChat = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, messageId, branchName }) =>
            api.post(`/api/v2/chats/${chatId}/branches`, { message_id: messageId, branch_name: branchName ?? null }),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
            invalidateVaultAggregates(queryClient);
        },
    });
};

export const useForkStory = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ storyId, beatId, branchName }) =>
            api.post(`/api/v2/stories/${storyId}/branches`, { beat_id: beatId, branch_name: branchName ?? null }),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
            invalidateVaultAggregates(queryClient);
        },
    });
};
