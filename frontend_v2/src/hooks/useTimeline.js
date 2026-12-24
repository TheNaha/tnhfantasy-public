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

/**
 * Every timeline write (rewind, time-jump, transfer, promote, fork, merge)
 * rewrites what chats and stories render — transcripts, clocks, system
 * prompts. Prefix forms (no id segment): `buildQueryKey(CHATS)` reaches every
 * chat/timeline key; a bare `QUERY_KEYS.CHATS` string matches nothing (keys
 * start with 'world_vault'). Raw `api.post` callers (the timeline graph,
 * merge modal) must call this after a successful write or open readers stay
 * on pre-write data for the full staleTime.
 */
export const invalidateTimelineReaders = (queryClient) => {
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MESSAGES) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS) });
    queryClient.invalidateQueries({ queryKey: ['chronicle-recap'] });
    queryClient.invalidateQueries({ queryKey: ['chronicle-book'] });
    invalidateVaultAggregates(queryClient);
};

export const useScene = (timelineId, view = 'play', beforeSeq = null) => useQuery({
    queryKey: buildQueryKey(QUERY_KEYS.WORLDS, 'scene', timelineId, view, beforeSeq),
    queryFn: ({ signal }) => {
        const params = new URLSearchParams({ view });
        if (beforeSeq != null) params.set('before_seq', beforeSeq);
        return api.get(`/api/v2/timelines/${timelineId}/scene?${params}`, { signal });
    },
    enabled: Boolean(timelineId),
    placeholderData: undefined,
});

// One key per logical submission. A retry may explicitly reuse the same key.
function usePlayMutation(operation) {
    const queryClient = useQueryClient();
    return useMutation({
        retry: false,
        mutationFn: ({ timelineId, playVersion, idempotencyKey = crypto.randomUUID(), ...body }) =>
            api.post(`/api/v2/timelines/${timelineId}/${operation}`, { ...body, play_version: playVersion }, { idempotencyKey }),
        onSuccess: result => { if (result?.changed !== false) invalidateTimelineReaders(queryClient); },
    });
}

export const useAct = () => usePlayMutation('act');
export const usePulse = () => usePlayMutation('pulse');
export const useTravel = () => usePlayMutation('travel');
export const useIntroduce = () => usePlayMutation('introduce');
export const useCorrect = () => usePlayMutation('correct');
export const useForkHere = () => usePlayMutation('fork-here');
export const useOpenStory = () => usePlayMutation('open-story');

export const useRewindTimeline = () => {
    const queryClient = useQueryClient();
    return useMutation({
        retry: false,
        mutationFn: ({ timelineId, commitId, playVersion, mode, retainInventory = false, loopNote = null }) =>
            api.post(`/api/v2/timelines/${timelineId}/rewind`, {
                commit_id: commitId,
                ...(playVersion != null ? { play_version: playVersion } : {}),
                ...(mode === 'time_loop' ? { mode, retain_inventory: retainInventory, loop_note: loopNote } : {}),
            }),
        onSuccess: () => invalidateTimelineReaders(queryClient),
    });
};

export const useTimeJump = () => {
    const queryClient = useQueryClient();
    return useMutation({
        retry: false,
        mutationFn: ({ timelineId, playVersion, day, tick = null, phase = null, locationLabel = null, summary = null }) =>
            api.post(`/api/v2/timelines/${timelineId}/time-jump`, {
                ...(playVersion != null ? { play_version: playVersion } : {}),
                day,
                tick,
                phase,
                location_label: locationLabel,
                summary,
            }),
        onSuccess: () => invalidateTimelineReaders(queryClient),
    });
};

export const useForkChat = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, messageId, branchName }) =>
            api.post(`/api/v2/chats/${chatId}/branches`, { message_id: messageId, branch_name: branchName ?? null }),
        onSuccess: () => invalidateTimelineReaders(queryClient),
    });
};

export const useForkStory = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ storyId, beatId, branchName }) =>
            api.post(`/api/v2/stories/${storyId}/branches`, { beat_id: beatId, branch_name: branchName ?? null }),
        onSuccess: () => invalidateTimelineReaders(queryClient),
    });
};
