import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import WorldStagePill from './WorldStagePill';

const mockGet = vi.hoisted(() => vi.fn());
const mockPost = vi.hoisted(() => vi.fn());

vi.mock('../../api', () => ({
    api: {
        get: (...args) => mockGet(...args),
        post: (...args) => mockPost(...args),
    },
}));

vi.mock('react-hot-toast', () => {
    const fn = vi.fn();
    fn.success = vi.fn();
    fn.error = vi.fn();
    return { default: fn };
});

describe('WorldStagePill', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockGet.mockImplementation((url) => {
            if (url.includes('/dashboard')) {
                return Promise.resolve({
                    world: { id: 'world-1', name: 'Aedros' },
                    locations: [
                        { id: 'loc-1', name: 'Harbor Square' },
                        { id: 'loc-2', name: 'Old Lighthouse' },
                    ],
                    location_edges: [
                        { source_location_id: 'loc-1', target_location_id: 'loc-2', travel_ticks: 20, terrain: 'road' },
                    ],
                });
            }
            if (url.includes('/presence')) {
                return Promise.resolve({
                    by_location: {
                        'loc-1': [
                            { character_id: 'char-1', name: 'Lyra', activity: 'Watching the tide', avatar_path: '/a.png' },
                        ],
                    },
                });
            }
            return Promise.resolve({});
        });
        mockPost.mockResolvedValue({ ok: true });
    });

    it('renders formatted clock & location and opens live travel/time/NPC popover', async () => {
        const onMentionCharacter = vi.fn();

        // The pill reads dashboard/presence through keyed RQ hooks (restored
        // 2026-12-14 audit F-2); without a provider useQuery throws.
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        render(
            <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <WorldStagePill
                    worldId="world-1"
                    worlds={[{ id: 'world-1', name: 'Aedros' }]}
                    timelineId="tl-1"
                    locationId="loc-1"
                    locationLabel="Harbor Square"
                    stateSnapshot={{
                        weather: 'Light rain',
                        world_clock: { day: 2, tick: 1080, time_of_day: 'Evening' },
                    }}
                    onMentionCharacter={onMentionCharacter}
                />
            </MemoryRouter>
            </QueryClientProvider>
        );

        const trigger = screen.getByTestId('world-stage-pill');
        expect(trigger).toHaveTextContent('Harbor Square');
        fireEvent.click(trigger);

        await waitFor(() => {
            expect(screen.getByText('Lyra')).toBeInTheDocument();
        });
        expect(screen.getByText('Old Lighthouse')).toBeInTheDocument();

        // Click NPC chip to mention
        fireEvent.click(screen.getByRole('button', { name: /lyra/i }));
        expect(onMentionCharacter).toHaveBeenCalledWith(expect.objectContaining({ name: 'Lyra' }));

        // Reopen and trigger +1 Hour time jump
        fireEvent.click(trigger);
        await waitFor(() => {
            expect(screen.getByRole('button', { name: /\+1 hour/i })).toBeInTheDocument();
        });
        fireEvent.click(screen.getByRole('button', { name: /\+1 hour/i }));
        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledWith(
                '/api/v2/timelines/tl-1/time-jump',
                expect.objectContaining({ day: 2, tick: 1140 })
            );
        });
    });
});
