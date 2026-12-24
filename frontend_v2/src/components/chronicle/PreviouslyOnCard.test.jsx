import React from 'react';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const chronicleApiMock = vi.hoisted(() => ({ getRecap: vi.fn() }));

vi.mock('../../api/chronicleApi', () => ({ chronicleApi: chronicleApiMock }));

import { chronicleApi } from '../../api/chronicleApi';
import PreviouslyOnCard from './PreviouslyOnCard';

function makeQueryClient() {
    return new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
}

function renderCard(queryClient, props) {
    return render(
        <QueryClientProvider client={queryClient}>
            <PreviouslyOnCard chatId="chat-1" {...props} />
        </QueryClientProvider>
    );
}

describe('PreviouslyOnCard recap views', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    afterEach(cleanup);

    it('requests the Play projection by default', async () => {
        chronicleApi.getRecap.mockResolvedValue({ beat_count: 2, cutaway_count: 3, scene_summary: 'A public scene' });
        const queryClient = makeQueryClient();

        renderCard(queryClient);

        await waitFor(() => expect(chronicleApi.getRecap).toHaveBeenCalledWith('chat-1', {
            params: { view: 'play' },
            signal: expect.any(AbortSignal),
        }));
        expect(await screen.findByText('A public scene')).toBeTruthy();
        expect(screen.queryByText(/off-screen cutaways?/i)).toBeNull();
        expect(queryClient.getQueryData(['chronicle-recap', 'chat-1', 'play']).scene_summary).toBe('A public scene');
    });

    it('keeps author recaps separate from Play recaps for the same owner', async () => {
        chronicleApi.getRecap.mockImplementation((_chatId, { params }) => Promise.resolve({
            beat_count: 2,
            cutaway_count: params.view === 'director' ? 1 : 4,
            scene_summary: params.view === 'director' ? 'Director-only account' : 'Public account',
        }));
        const queryClient = makeQueryClient();

        render(
            <QueryClientProvider client={queryClient}>
                <PreviouslyOnCard chatId="chat-1" view="play" />
                <PreviouslyOnCard chatId="chat-1" view="director" />
            </QueryClientProvider>
        );

        await waitFor(() => expect(chronicleApi.getRecap).toHaveBeenCalledTimes(2));
        expect(await screen.findByText('Public account')).toBeTruthy();
        expect(await screen.findByText('Director-only account')).toBeTruthy();
        expect(screen.getByText(/1 off-screen cutaway/)).toBeTruthy();
        expect(screen.queryByText(/4 off-screen cutaways/)).toBeNull();
        expect(queryClient.getQueryData(['chronicle-recap', 'chat-1', 'play']).scene_summary).toBe('Public account');
        expect(queryClient.getQueryData(['chronicle-recap', 'chat-1', 'director']).scene_summary).toBe('Director-only account');
    });
});
