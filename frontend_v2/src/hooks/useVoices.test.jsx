/**
 * Deleting a voice rewrites chats and characters, not just the voice list.
 *
 * `DELETE /api/v2/voices/{id}` runs `scrub_entity_references`, which nulls
 * `Character.voice_model_id` and `Chat.tts_voice_id`. The hook refreshed only
 * the voice list, so the character editor and the chat TTS selector kept a dead
 * id selected for the global 5-minute staleTime — and narrating with it failed
 * against a voice that no longer exists.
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

import { useDeleteVoice } from './useVoices';

function createWrapper() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }) => (
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    return { wrapper, queryClient };
}

describe('useDeleteVoice', () => {
    beforeEach(() => vi.clearAllMocks());
    afterEach(() => cleanup());

    it('invalidates chats and characters as well as the voice list', async () => {
        apiMock.delete.mockResolvedValue({ ok: true });
        const { wrapper, queryClient } = createWrapper();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        const { result } = renderHook(() => useDeleteVoice(), { wrapper });

        await act(async () => result.current.mutateAsync('v1'));

        expect(apiMock.delete).toHaveBeenCalledWith('/api/v2/voices/v1');
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'voices'] });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'characters'] });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats'] });
    });
});
