import React from 'react';
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiMock = vi.hoisted(() => ({
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
}));

vi.mock('../api', () => ({
    api: apiMock,
}));

import {
    CHAT_LIST_KEY,
    useChats,
    useChat,
    useChatSystemPrompt,
    useChatJobs,
    useRenameChat,
    useGenerateScene,
    useSuggestReply,
    useUpdateChat,
    useSendMessage,
    useIllustrateChat,
    useChatImages,
    useSearchChats,
    useExportChatToStory,
    useDeleteChat,
} from './useChats';

function createWrapper() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return {
        wrapper: ({ children }) =>
            React.createElement(QueryClientProvider, { client: queryClient }, children),
        queryClient,
    };
}

describe('useChats', () => {
    beforeEach(() => {
        cleanup();
        vi.clearAllMocks();
    });

    afterEach(() => cleanup());

    it('queries the chat list with workspace/limit/offset params', async () => {
        apiMock.get.mockResolvedValue({ chats: [{ id: 'c1', name: 'Chat' }] });
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useChats({ limit: 20, offset: 10, workspace: 'chat' }), { wrapper });

        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(apiMock.get).toHaveBeenCalledWith('/api/v2/chats', {
            params: { workspace: 'chat', limit: 20, offset: 10 },
            signal: expect.any(AbortSignal),
        });
        expect(result.current.data).toEqual({ chats: [{ id: 'c1', name: 'Chat' }] });
    });

    it('omits workspace when falsy and passes the default limit', async () => {
        apiMock.get.mockResolvedValue([]);
        const { wrapper } = createWrapper();
        renderHook(() => useChats(), { wrapper });
        await waitFor(() => expect(apiMock.get).toHaveBeenCalled());
        expect(apiMock.get).toHaveBeenCalledWith('/api/v2/chats', { params: { limit: 50 }, signal: expect.any(AbortSignal) });
    });

    it('useChat is disabled without an id and returns undefined data', async () => {
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useChat(null), { wrapper });
        await waitFor(() => expect(result.current.isEnabled).toBe(false));
        expect(result.current.data).toBeUndefined();
        expect(apiMock.get).not.toHaveBeenCalled();
    });

    it('useChat fetches the detail endpoint once enabled', async () => {
        apiMock.get.mockResolvedValue({ id: 'c1' });
        const { wrapper, queryClient } = createWrapper();
        const { result } = renderHook(() => useChat('c1'), { wrapper });
        await waitFor(() => expect(result.current.data).toEqual({ id: 'c1' }));
        expect(apiMock.get).toHaveBeenCalledWith('/api/v2/chats/c1', { signal: expect.any(AbortSignal) });
        expect(queryClient.getQueryState(['world_vault', 'chats', 'c1'])).toBeDefined();
    });

    it('useChatSystemPrompt uses the system-prompt subkey', async () => {
        apiMock.get.mockResolvedValue({ system_prompt: 'You are a bard' });
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useChatSystemPrompt('c1'), { wrapper });
        await waitFor(() => expect(result.current.data).toEqual({ system_prompt: 'You are a bard' }));
        expect(apiMock.get).toHaveBeenCalledWith('/api/v2/chats/c1/system-prompt', { signal: expect.any(AbortSignal) });
    });

    it('useChatJobs polls fast while a job is active and stops when idle', async () => {
        apiMock.get.mockResolvedValue([{ id: 'j1', status: 'generating' }]);
        const { wrapper, queryClient } = createWrapper();
        const { result } = renderHook(() => useChatJobs('c1'), { wrapper });
        await waitFor(() => expect(result.current.data).toHaveLength(1));
        const query = queryClient.getQueryCache().findAll({ queryKey: ['world_vault', 'chats', 'c1', 'jobs'] })[0];
        const intervalFn = query.options.refetchInterval;
        expect(typeof intervalFn).toBe('function');
        expect(intervalFn({ state: { data: [{ id: 'j1', status: 'generating' }] } })).toBe(5000);
        // Idle means no request at all, not a slow one. The previous
        // unconditional 30000 meant every open chat polled forever on top of
        // the jobs watchdog and the per-job 2s poll.
        expect(intervalFn({ state: { data: [{ id: 'j1', status: 'completed' }] } })).toBe(false);
        expect(intervalFn({ state: { data: [] } })).toBe(false);
    });

    it('useRenameChat patches and invalidates list + detail', async () => {
        apiMock.patch.mockResolvedValue({ id: 'c1', name: 'Renamed' });
        const { wrapper, queryClient } = createWrapper();
        queryClient.setQueryData(['world_vault', 'chats', 'c1'], { id: 'c1', name: 'Old' });
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        const { result } = renderHook(() => useRenameChat(), { wrapper });

        await act(async () => result.current.mutateAsync({ chatId: 'c1', name: 'Renamed' }));
        expect(apiMock.patch).toHaveBeenCalledWith('/api/v2/chats/c1', { name: 'Renamed' });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: CHAT_LIST_KEY });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats', 'c1'] });
    });

    it('useDeleteChat invalidates the stories whose chat_id it nulls', async () => {
        // `scrub_entity_references(..., "chat", ...)` sets Story.chat_id = None,
        // and the story header renders an origin-chat link from it.
        apiMock.delete.mockResolvedValue({ message: 'Chat deleted' });
        const { wrapper, queryClient } = createWrapper();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        const { result } = renderHook(() => useDeleteChat(), { wrapper });

        await act(async () => result.current.mutateAsync('c1'));
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'stories'] });
    });

    useUpdateChatTest(useUpdateChat);
});

function useUpdateChatTest(hookFn) {
    it('useUpdateChat optimistically patches the detail and list then rolls back on error', async () => {
        apiMock.patch.mockRejectedValue(new Error('nope'));
        const { wrapper, queryClient } = createWrapper();
        queryClient.setQueryData(['world_vault', 'chats', 'c1'], { id: 'c1', name: 'Old' });
        queryClient.setQueryData(CHAT_LIST_KEY, [{ id: 'c1', name: 'Old' }]);
        const { result } = renderHook(() => hookFn(), { wrapper });

        queryClient.setQueryData(['world_vault', 'chats', 'c1'], { id: 'c1', name: 'Old' });
        await act(async () => {
            try {
                await result.current.mutateAsync({ chatId: 'c1', name: 'New' });
            } catch {
                /* expected */
            }
        });

        const finalDetail = queryClient.getQueryData(['world_vault', 'chats', 'c1']);
        const finalList = queryClient.getQueryData(CHAT_LIST_KEY);
        expect(finalDetail.name).toBe('Old');
        expect(finalList[0].name).toBe('Old');
    });

    it('useUpdateChat persists optimistic updates to both caches on success', async () => {
        apiMock.patch.mockResolvedValue({ id: 'c1', name: 'New' });
        const { wrapper, queryClient } = createWrapper();
        queryClient.setQueryData(['world_vault', 'chats', 'c1'], { id: 'c1', name: 'Old' });
        queryClient.setQueryData(CHAT_LIST_KEY, [{ id: 'c1', name: 'Old' }]);
        const { result } = renderHook(() => hookFn(), { wrapper });

        await act(async () => result.current.mutateAsync({ chatId: 'c1', name: 'New' }));
        expect(queryClient.getQueryData(['world_vault', 'chats', 'c1']).name).toBe('New');
        expect(queryClient.getQueryData(CHAT_LIST_KEY)[0].name).toBe('New');
    });
}

describe('useChats mutations', () => {
    beforeEach(() => {
        cleanup();
        vi.clearAllMocks();
    });

    afterEach(() => cleanup());

    it('useGenerateScene posts to the scene endpoint', async () => {
        apiMock.post.mockResolvedValue({ ok: true });
        const { wrapper, queryClient } = createWrapper();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        const { result } = renderHook(() => useGenerateScene(), { wrapper });
        await act(async () => result.current.mutateAsync({ chatId: 'c1' }));
        expect(apiMock.post).toHaveBeenCalledWith('/api/v2/chats/c1/scene', {});
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats', 'c1'] });
    });

    it('useSuggestReply posts draft with no cache invalidation', async () => {
        apiMock.post.mockResolvedValue({ suggestion: 'hi' });
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useSuggestReply(), { wrapper });
        await act(async () => result.current.mutateAsync({ chatId: 'c1', draft: 'd' }));
        expect(apiMock.post).toHaveBeenCalledWith('/api/v2/chats/c1/suggest', { draft: 'd' });
        await waitFor(() => expect(result.current.data).toEqual({ suggestion: 'hi' }));
    });

    it('useSendMessage appends an optimistic message and rolls back on error', async () => {
        apiMock.post.mockRejectedValue(new Error('fail'));
        const { wrapper, queryClient } = createWrapper();
        const key = ['world_vault', 'messages', 'c1', 100, 0, 'active', '', 'asc', 'play'];
        queryClient.setQueryData(key, [{ id: 'm0', role: 'user', content: 'a' }]);
        const { result } = renderHook(() => useSendMessage(), { wrapper });

        await act(async () => {
            try {
                await result.current.mutateAsync({ chatId: 'c1', view: 'play', message: { role: 'user', content: 'b' } });
            } catch {
                /* expected */
            }
        });

        const messages = queryClient.getQueryData(key);
        expect(messages).toHaveLength(1);
        expect(messages[0].content).toBe('a');
    });

    it('useSendMessage appends the optimistic entry to the real message pages', async () => {
        apiMock.post.mockResolvedValue({ id: 'm-new' });
        const { wrapper, queryClient } = createWrapper();

        // This is the key shape useMessages actually uses, including its view
        // suffix. The optimistic update targets the submitted thread and view.
        const realKey = ['world_vault', 'messages', 'c1', 100, 0, 'active', '', 'asc', 'play'];
        queryClient.setQueryData(realKey, [{ id: 'm1', content: 'earlier' }]);

        const { result } = renderHook(() => useSendMessage(), { wrapper });
        await act(async () => result.current.mutateAsync({ chatId: 'c1', view: 'play', message: { role: 'user', content: 'hi' } }));

        const messages = queryClient.getQueryData(realKey);
        expect(messages).toHaveLength(2);
        expect(messages[1].content).toBe('hi');
        expect(messages[1].optimistic).toBe(true);

        // The 3-element prefix must NOT hold a private copy: nothing renders
        // from it, and on error the rollback branch that read it back could
        // never run.
        expect(queryClient.getQueryData(['world_vault', 'messages', 'c1'])).toBeUndefined();
    });

    it('useSendMessage leaves a search-filtered page alone', async () => {
        apiMock.post.mockResolvedValue({ id: 'm-new' });
        const { wrapper, queryClient } = createWrapper();

        // A search result is a server answer to `?q=`, so an optimistic bubble
        // that does not match the query must not appear in it.
        const searchKey = ['world_vault', 'messages', 'c1', 100, 0, 'active', 'dragon', 'asc', 'play'];
        queryClient.setQueryData(searchKey, [{ id: 'm1', content: 'a dragon appears' }]);

        const { result } = renderHook(() => useSendMessage(), { wrapper });
        await act(async () => result.current.mutateAsync({ chatId: 'c1', message: { role: 'user', content: 'hi' } }));

        expect(queryClient.getQueryData(searchKey)).toHaveLength(1);
    });

    it('scopes optimistic writes and terminal invalidation to the submitted thread and view', async () => {
        apiMock.post.mockResolvedValue({ id: 'm-new' });
        const { wrapper, queryClient } = createWrapper();
        const target = ['world_vault', 'messages', 'c1', 100, 0, 'branch-a', '', 'asc', 'play'];
        const olderPage = ['world_vault', 'messages', 'c1', 100, 100, 'branch-a', '', 'asc', 'play'];
        const searchPage = ['world_vault', 'messages', 'c1', 100, 0, 'branch-a', 'clue', 'asc', 'play'];
        const director = ['world_vault', 'messages', 'c1', 100, 0, 'branch-a', '', 'asc', 'director'];
        const siblingThread = ['world_vault', 'messages', 'c1', 100, 0, 'branch-b', '', 'asc', 'play'];
        const otherOwner = ['world_vault', 'messages', 'c2', 100, 0, 'branch-a', '', 'asc', 'play'];
        for (const key of [target, olderPage, searchPage, director, siblingThread, otherOwner]) {
            queryClient.setQueryData(key, [{ id: `seed-${key[2]}-${key[4]}-${key[5]}-${key[8]}` }]);
        }

        const { result } = renderHook(() => useSendMessage(), { wrapper });
        await act(async () => result.current.mutateAsync({
            chatId: 'c1',
            view: 'play',
            message: { role: 'user', content: 'hi', branch_id: 'branch-a' },
        }));

        expect(queryClient.getQueryData(target)).toHaveLength(2);
        expect(queryClient.getQueryData(target)[1]).toMatchObject({ content: 'hi', branch_id: 'branch-a', optimistic: true });
        expect(queryClient.getQueryData(olderPage)).toHaveLength(1);
        expect(queryClient.getQueryData(searchPage)).toHaveLength(1);
        expect(queryClient.getQueryData(director)).toHaveLength(1);
        expect(queryClient.getQueryData(siblingThread)).toHaveLength(1);
        expect(queryClient.getQueryData(otherOwner)).toHaveLength(1);
        expect(queryClient.getQueryState(target).isInvalidated).toBe(true);
        expect(queryClient.getQueryState(olderPage).isInvalidated).toBe(true);
        expect(queryClient.getQueryState(searchPage).isInvalidated).toBe(true);
        expect(queryClient.getQueryState(director).isInvalidated).toBe(false);
        expect(queryClient.getQueryState(siblingThread).isInvalidated).toBe(false);
        expect(queryClient.getQueryState(otherOwner).isInvalidated).toBe(false);
    });

    it('useIllustrateChat posts with an empty image_prompt fallback', async () => {
        apiMock.post.mockResolvedValue({ ok: true });
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useIllustrateChat(), { wrapper });
        await act(async () => result.current.mutateAsync({ chatId: 'c1', imagePrompt: undefined }));
        expect(apiMock.post).toHaveBeenCalledWith(
            '/api/v2/chats/c1/illustrate',
            { image_prompt: '', branch_id: null },
        );
    });

    it('useIllustrateChat carries the branch so the image lands on that thread', async () => {
        apiMock.post.mockResolvedValue({ ok: true });
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useIllustrateChat(), { wrapper });
        await act(async () =>
            result.current.mutateAsync({ chatId: 'c1', imagePrompt: 'a castle', branchId: 'br1' })
        );
        // A branch's copies share their originals' `chat_id` and `created_at`, so
        // an IMAGE message written without `branch_id` is filed into the original
        // thread and the fork the user is reading never shows it.
        expect(apiMock.post).toHaveBeenCalledWith(
            '/api/v2/chats/c1/illustrate',
            { image_prompt: 'a castle', branch_id: 'br1' },
        );
    });

    it('useChatImages gates on chatId', async () => {
        apiMock.get.mockResolvedValue([{ id: 'i1' }]);
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useChatImages('c1'), { wrapper });
        await waitFor(() => expect(result.current.data).toEqual([{ id: 'i1' }]));
        expect(apiMock.get).toHaveBeenCalledWith('/api/v2/chats/c1/images', { signal: expect.any(AbortSignal) });
    });

    it('useSearchChats is disabled for empty queries and sends q param otherwise', async () => {
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useSearchChats('   '), { wrapper });
        await waitFor(() => expect(result.current.isEnabled).toBe(false));
        expect(result.current.data).toBeUndefined();
        expect(apiMock.get).not.toHaveBeenCalled();

        apiMock.get.mockResolvedValue([]);
        const second = renderHook(() => useSearchChats('bard'), { wrapper });
        await waitFor(() => expect(second.result.current.isSuccess).toBe(true));
        expect(apiMock.get).toHaveBeenCalledWith('/api/v2/chats', { params: { q: 'bard' }, signal: expect.any(AbortSignal) });
    });

    it('useSearchChats stays disabled below the two-character floor', async () => {
        const { wrapper } = createWrapper();
        const { result } = renderHook(() => useSearchChats('b'), { wrapper });
        await waitFor(() => expect(result.current.isEnabled).toBe(false));
        // A single character used to go straight to the server on every
        // keystroke, because the sidebar fired the query undebounced.
        expect(apiMock.get).not.toHaveBeenCalled();
    });

    it('useExportChatToStory posts to export-story endpoint and invalidates stories', async () => {
        apiMock.post.mockResolvedValue({ story_id: 's100', title: 'Story from Chat' });
        const { wrapper, queryClient } = createWrapper();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        const { result } = renderHook(() => useExportChatToStory(), { wrapper });

        let res;
        await act(async () => {
            res = await result.current.mutateAsync('c1');
        });

        expect(apiMock.post).toHaveBeenCalledWith('/api/v2/chats/c1/export-story');
        expect(res).toEqual({ story_id: 's100', title: 'Story from Chat' });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'stories'] });
    });
});