import { useQuery } from '@tanstack/react-query';
import { api } from '../api';
import { useCreateResource, useDeleteResource, useUpdateResource } from './useWorldVaultResource';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';

export const PERSONAS_KEY = buildQueryKey(QUERY_KEYS.PERSONAS);

export const usePersonas = () => {
    return useQuery({
        queryKey: PERSONAS_KEY,
        queryFn: ({ signal }) => api.get('/api/v2/personas', { signal })
    });
};

export const useCreatePersona = () => useCreateResource({ basePath: '/api/v2/personas', listQueryKey: PERSONAS_KEY });

export const useUpdatePersona = () => useUpdateResource({
    basePath: '/api/v2/personas',
    listQueryKey: PERSONAS_KEY,
    onDone: (queryClient) => {
        // `Persona.persona_description` is injected into every chat's prompt as
        // the user-persona section (context_builder), so a saved description
        // makes the cached system-prompt preview and its token count stale — the
        // same rule the lorebook-entry writes follow. Stories render the
        // persona's name in their context panel.
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
    },
});

export const useDeletePersona = () => useDeleteResource({
    basePath: '/api/v2/personas',
    listQueryKey: PERSONAS_KEY,
    onDone: (queryClient) => {
        // A deleted persona can be the one an open chat is speaking as, and that
        // is only knowable server-side, so all chats are rebuilt.
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
        // `scrub_entity_references(..., "persona", ...)` also nulls
        // `Story.persona_id`, and the story context panel binds a select to it.
        // Only chats were invalidated, so the story kept a dead id selected (and
        // re-sent it on the next edit).
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
    },
});
