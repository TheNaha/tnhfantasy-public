import React from 'react';
import { act, cleanup, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiMock = vi.hoisted(() => ({
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
}));

vi.mock('../api', () => ({
    api: apiMock,
}));

import { useDeleteLocation, useUpdateLocation } from './useLocations';

function createWrapper() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return {
        wrapper: ({ children }) =>
            React.createElement(QueryClientProvider, { client: queryClient }, children),
        queryClient,
    };
}

describe('useLocations invalidation', () => {
    beforeEach(() => {
        cleanup();
        vi.clearAllMocks();
    });

    afterEach(() => cleanup());

    it('update and delete refresh the chats and stories that read the location', async () => {
        // A location's description/atmosphere is a section of every chat's
        // prompt, and the delete nulls `chat.location_id` and scrubs
        // `story.location_ids` (services/reference_cleanup.py).
        apiMock.put.mockResolvedValue({ id: 'loc1' });
        apiMock.delete.mockResolvedValue({ ok: true });
        const { wrapper, queryClient } = createWrapper();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

        const update = renderHook(() => useUpdateLocation(), { wrapper });
        await act(async () =>
            update.result.current.mutateAsync({ id: 'loc1', description: 'Colder now' })
        );
        expect(apiMock.put).toHaveBeenCalledWith('/api/v2/locations/loc1', {
            description: 'Colder now',
        });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats'] });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'stories'] });
        // `Location.world_id` may have changed: a world's dashboard resolves its
        // membership from the member tables.
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'worlds'] });

        const del = renderHook(() => useDeleteLocation(), { wrapper });
        await act(async () => del.result.current.mutateAsync('loc1'));
        expect(apiMock.delete).toHaveBeenCalledWith('/api/v2/locations/loc1');
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats'] });
    });
});
