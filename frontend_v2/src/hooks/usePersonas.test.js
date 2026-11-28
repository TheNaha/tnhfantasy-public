import React from 'react';
import { act, cleanup, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiMock = vi.hoisted(() => ({
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
}));

vi.mock('../api', () => ({
    api: apiMock,
}));

import { useDeletePersona, useUpdatePersona } from './usePersonas';

function createWrapper() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return {
        wrapper: ({ children }) =>
            React.createElement(QueryClientProvider, { client: queryClient }, children),
        queryClient,
    };
}

describe('usePersonas invalidation', () => {
    beforeEach(() => {
        cleanup();
        vi.clearAllMocks();
    });

    afterEach(() => cleanup());

    it('a deleted persona refreshes the stories whose persona_id it nulls', async () => {
        // `scrub_entity_references(..., "persona", ...)` nulls BOTH Chat.persona_id
        // and Story.persona_id, and the story context panel binds a select to it.
        apiMock.delete.mockResolvedValue({ message: 'Persona deleted' });
        const { wrapper, queryClient } = createWrapper();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        const { result } = renderHook(() => useDeletePersona(), { wrapper });

        await act(async () => result.current.mutateAsync('p1'));

        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats'] });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'stories'] });
    });

    it('a saved persona refreshes the chats whose prompt it feeds', async () => {
        // Persona.persona_description is injected into every chat prompt, so the
        // cached system-prompt preview and its token count go stale.
        apiMock.put.mockResolvedValue({ id: 'p1' });
        const { wrapper, queryClient } = createWrapper();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        const { result } = renderHook(() => useUpdatePersona(), { wrapper });

        await act(async () => result.current.mutateAsync({ id: 'p1', persona_description: 'new' }));

        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats'] });
    });
});
