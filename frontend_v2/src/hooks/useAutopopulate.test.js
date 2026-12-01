/**
 * A matched model must leave the batch modal's "still unmatched" list.
 *
 * `useAutopopulatePending` reads `['autopopulate','pending']` with the global
 * 5-minute `staleTime`, and only `BatchAutopopulateModal` ever wrote that key
 * (`setQueryData`, optimistically). So matching a model from
 * `ModelDetailsModal`, `AutopopulateSelector` or `ModelMetadataModal` removed it
 * from the server's list and left the modal offering it again — an already
 * matched model, re-run through paid Civitai lookups.
 *
 * This imports the real hook modules: a mutation whose `onSuccess` drops the
 * invalidation fails here.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createElement } from 'react';

const apiMock = vi.hoisted(() => ({
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
}));

vi.mock('../api', () => ({ api: apiMock }));

function makeClient() {
    return new QueryClient({
        defaultOptions: {
            queries: { retry: false, gcTime: Infinity },
            mutations: { retry: false },
        },
    });
}

function wrapperFor(queryClient) {
    return function Wrapper({ children }) {
        return createElement(QueryClientProvider, { client: queryClient }, children);
    };
}

describe('useAutopopulateModel', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        apiMock.post.mockResolvedValue({ data: { applied: true } });
    });

    it('drops the model from the pending list it was on', async () => {
        const { useAutopopulateModel } = await import('./useAutopopulate');
        const { AUTOPOPULATE_PENDING_KEY } = await import('./useCivitaiSearch');

        const queryClient = makeClient();
        queryClient.setQueryData(AUTOPOPULATE_PENDING_KEY, [{ model_id: 'm1' }]);

        const { result } = renderHook(() => useAutopopulateModel(), {
            wrapper: wrapperFor(queryClient),
        });
        await act(async () => {
            await result.current.mutateAsync({ modelId: 'm1', civitaiId: '12345' });
        });

        expect(queryClient.getQueryState(AUTOPOPULATE_PENDING_KEY)?.isInvalidated).toBe(true);
    });

    it('the key it invalidates is the one the query registers', async () => {
        const { AUTOPOPULATE_PENDING_KEY, useAutopopulatePending } = await import('./useCivitaiSearch');
        apiMock.get.mockResolvedValue({ pending: [] });

        const queryClient = makeClient();
        renderHook(() => useAutopopulatePending(), { wrapper: wrapperFor(queryClient) });

        const registered = queryClient.getQueryCache().findAll().map((q) => q.queryKey);
        expect(registered).toContainEqual(AUTOPOPULATE_PENDING_KEY);
    });
});
