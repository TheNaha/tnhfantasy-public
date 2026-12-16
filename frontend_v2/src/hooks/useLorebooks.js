import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { reportError, useCreateResource, useDeleteResource, useUpdateResource, invalidateVaultAggregates, invalidateWorldMembership } from './useWorldVaultResource';

const LOREBOOKS_KEY = buildQueryKey(QUERY_KEYS.LOREBOOKS);
// There is no lorebook *detail* query. This key is nevertheless not a no-op:
// `LOREBOOK_ENTRIES_KEY` is `['world_vault','lorebooks',id,'entries']`, and
// `invalidateQueries` prefix-matches, so invalidating
// `['world_vault','lorebooks',id]` reaches the entries list. That is the only
// query it has ever reached, and it is left in place under this name rather
// than removed, but a reader should not take it for a detail query.
const LOREBOOK_DETAIL_KEY = (id) => buildQueryKey(QUERY_KEYS.LOREBOOKS, id);
// This was `(lorebookId) => LOREBOOK_ENTRIES_KEY(lorebookId)` — the factory
// called itself, so every consumer raised `RangeError: Maximum call stack size
// exceeded` during render. That is the Lorebooks page as soon as a lorebook is
// selected, `EntityContextInspector`, and all six entry mutations' `onSuccess`
// (the write landed server-side and then the invalidation threw, so the list
// never refreshed). Both test files `vi.mock` this module, which is why the
// suite stayed green. The regression test is
// `useLorebooks.test.js`, which imports the real module.
const LOREBOOK_ENTRIES_KEY = (lorebookId) => buildQueryKey(QUERY_KEYS.LOREBOOKS, lorebookId, 'entries');

// Entry content is the "World information" section of every chat's prompt
// (`services/context_builder.py`), so a write to an entry leaves the
// `['world_vault','chats',id,'system-prompt']` preview (and its token count)
// stale exactly like a lorebook delete does. The container delete already
// invalidated CHATS; the five entry mutations did not.
export function invalidateEntryReaders(queryClient, lorebookId) {
    queryClient.invalidateQueries({ queryKey: LOREBOOK_ENTRIES_KEY(lorebookId) });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
    invalidateVaultAggregates(queryClient);
}

export const useLorebooks = () => {
    return useQuery({
        queryKey: LOREBOOKS_KEY,
        queryFn: ({ signal }) => api.get('/api/v2/lorebooks', { signal })
    });
};

export const useCreateLorebook = () => useCreateResource({ basePath: '/api/v2/lorebooks', listQueryKey: LOREBOOKS_KEY });

export const useUpdateLorebook = () => useUpdateResource({
    basePath: '/api/v2/lorebooks',
    listQueryKey: LOREBOOKS_KEY,
    detailQueryKey: LOREBOOK_DETAIL_KEY,
    onDone: (queryClient) => {
        // `Lorebook.world_id` may have changed.
        invalidateWorldMembership(queryClient);
    },
});

export const useDeleteLorebook = () => useDeleteResource({
    basePath: '/api/v2/lorebooks',
    listQueryKey: LOREBOOKS_KEY,
    onDone: (queryClient) => {
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
        // Every chat's system-prompt assembly embeds the active lorebook, and a
        // delete can change which one is active — so this one keeps the
        // whole-chat invalidation on purpose.
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
    },
});

export const useLorebookEntries = (lorebookId) => {
    return useQuery({
        queryKey: LOREBOOK_ENTRIES_KEY(lorebookId),
        queryFn: ({ signal }) => api.get(`/api/v2/lorebooks/${lorebookId}/entries`, { signal }),
        enabled: !!lorebookId,
    });
};

export const useCreateEntry = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ lorebookId, ...data }) => api.post(`/api/v2/lorebooks/${lorebookId}/entries`, data),
        onSuccess: (_, variables) => {
            invalidateEntryReaders(queryClient, variables.lorebookId);
        }
    });
};

export const useUpdateEntry = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ lorebookId, id, ...data }) => api.put(`/api/v2/lorebooks/${lorebookId}/entries/${id}`, data),
        onSuccess: (_, variables) => {
            invalidateEntryReaders(queryClient, variables.lorebookId);
        }
    });
};

export const useDeleteEntry = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ lorebookId, id }) => api.delete(`/api/v2/lorebooks/${lorebookId}/entries/${id}`),
        onSuccess: (_, variables) => {
            invalidateEntryReaders(queryClient, variables.lorebookId);
        }
    });
};

/**
 * Server-side entry search, fired by the Lorebooks page's explicit Search
 * button — a mutation is the right shape for that, a query would fire on every
 * keystroke. It used to `setQueryData` under a key nothing ever read, so the
 * page only ever saw `mutate.data`.
 */
export const useSearchEntries = () => {
    return useMutation({
        mutationFn: ({ lorebookId, q, limit }) => api.get(`/api/v2/lorebooks/${lorebookId}/search`, { params: { q, limit } }),
        onError: (err) => reportError('search lorebook entries', err),
    });
};

export const useReindexLorebook = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: (lorebookId) => api.post(`/api/v2/lorebooks/${lorebookId}/reindex`),
        onSuccess: (_, lorebookId) => {
            // The embeddings the reindex rewrites are what the chat prompt's
            // "World information" section selects on (`context_builder.py` runs
            // a similarity search), so the entries list is not the only reader:
            // `invalidateEntryReaders` also moves CHATS and the aggregates, and
            // every other entry mutation already goes through it.
            invalidateEntryReaders(queryClient, lorebookId);
        }
    });
};

export const useImportLorebookEntries = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ lorebookId, payload }) => api.post(`/api/v2/lorebooks/${lorebookId}/import`, payload),
        onSuccess: (_, variables) => {
            invalidateEntryReaders(queryClient, variables.lorebookId);
            queryClient.invalidateQueries({ queryKey: LOREBOOKS_KEY });
        }
    });
};

export const useBulkDeleteEntries = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ lorebookId, entryIds }) => api.post(`/api/v2/lorebooks/${lorebookId}/entries/bulk-delete`, { entry_ids: entryIds }),
        onSuccess: (_, variables) => {
            invalidateEntryReaders(queryClient, variables.lorebookId);
        }
    });
};
