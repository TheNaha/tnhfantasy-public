import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { useCreateResource, useDeleteResource, useUpdateResource, invalidateWorldMembership } from './useWorldVaultResource';

const SCENARIOS_KEY = buildQueryKey(QUERY_KEYS.SCENARIOS);

export const useScenarios = () => {
    return useQuery({
        queryKey: SCENARIOS_KEY,
        queryFn: ({ signal }) => api.get('/api/v2/scenarios', { signal })
    });
};

export const useCreateScenario = () => useCreateResource({ basePath: '/api/v2/scenarios', listQueryKey: SCENARIOS_KEY });

// The delete nulls `chat.scenario_id` and `story.scenario_id` and the update
// rewrites the scenario text a chat's prompt is assembled from
// (`services/reference_cleanup.py`, `context_builder.py`), so both readers have
// to be refreshed.
const invalidateScenarioReaders = (queryClient) => {
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
    // `Scenario.world_id` may have changed (or been detached on delete).
    invalidateWorldMembership(queryClient);
};

// No `detailQueryKey`: `useScenarios` declares only the list, so a key of
// `['world_vault','scenarios',id]` prefix-matched nothing.
export const useUpdateScenario = () => useUpdateResource({
    basePath: '/api/v2/scenarios',
    listQueryKey: SCENARIOS_KEY,
    onDone: invalidateScenarioReaders,
});

export const useDeleteScenario = () => useDeleteResource({
    basePath: '/api/v2/scenarios',
    listQueryKey: SCENARIOS_KEY,
    onDone: invalidateScenarioReaders,
});

export const useApplyScenario = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ scenarioId, targetType, targetId }) => api.post(
            `/api/v2/scenarios/${scenarioId}/apply`,
            { target_type: targetType, target_id: targetId }
        ),
        onSuccess: (_, variables) => {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.SCENARIOS) });
            if (variables?.targetType === 'chat') {
                // Applying rewrites one chat's system-prompt override. No
                // `exact: true`: that matched only the 2-element detail key and
                // never the `…,'system-prompt'` key the Preview tab reads, so
                // the panel looked applied while the preview disagreed.
                // `useUpdateChat` drops `exact` for the same reason.
                queryClient.invalidateQueries({
                    queryKey: buildQueryKey(QUERY_KEYS.CHATS, variables.targetId),
                });
            }
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
        }
    });
};
