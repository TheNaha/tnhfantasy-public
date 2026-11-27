/**
 * Deleting a world detaches every member entity's `world_id`.
 *
 * `detach_world` iterates Character, Lorebook, Location, Scenario, VoiceModel,
 * Story and Chat. The hook refreshed only the world list, leaving a deleted
 * world id selected in each entity's picker and a chat's cached prompt preview
 * built from a world that no longer exists.
 */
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

vi.mock('../api', () => ({ api: apiMock }));

import { useDeleteWorld } from './useWorlds';

function createWrapper() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }) => (
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    return { wrapper, queryClient };
}

describe('useDeleteWorld', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => cleanup());

    it('invalidates every list whose world_id was nulled', async () => {
        apiMock.delete.mockResolvedValue({ ok: true });
        const { wrapper, queryClient } = createWrapper();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        const { result } = renderHook(() => useDeleteWorld(), { wrapper });

        await act(async () => result.current.mutateAsync('w1'));

        const keys = invalidate.mock.calls.map(([arg]) => arg?.queryKey).filter(Boolean);
        for (const member of [
            'characters',
            'chats',
            'stories',
            'locations',
            'lorebooks',
            'scenarios',
            'voices',
        ]) {
            expect(keys).toContainEqual(['world_vault', member]);
        }
    });
});
