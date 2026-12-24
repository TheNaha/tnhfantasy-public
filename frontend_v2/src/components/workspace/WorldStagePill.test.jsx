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

const SCENE = {
    timeline_id: 'tl-1',
    world_id: 'world-1',
    chat_id: 'chat-1',
    play_version: 12,
    calendar: {
        day_noun: 'Day',
        hours_per_day: 20,
        minutes_per_hour: 50,
        phases: [{ name: 'Dawn', start_tick: 0 }, { name: 'Evening', start_tick: 500 }],
    },
    world_clock: { day: 2, tick: 500, time_of_day: 'Evening', location_id: 'loc-1' },
    location: { id: 'loc-1', name: 'Harbor Square' },
    weather: 'Light rain',
    present: [{ id: 'char-1', character_id: 'char-1', name: 'Lyra', role: 'Watching the tide', can_accompany: true }],
    nearby: [{ id: 'loc-2', name: 'Old Lighthouse', travel_ticks: 20, available: true }],
};

function renderPill(props = {}) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <WorldStagePill
                    worldId="world-1"
                    worlds={[{ id: 'world-1', name: 'Aedros' }]}
                    timelineId="tl-1"
                    ownerKind="chat"
                    ownerId="chat-1"
                    scene={SCENE}
                    {...props}
                />
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

describe('WorldStagePill', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockGet.mockImplementation((url) => {
            if (url.includes('/scene')) return Promise.resolve(SCENE);
            if (url.includes('/dashboard')) return Promise.resolve({ world: { id: 'world-1', name: 'Aedros', calendar: SCENE.calendar } });
            return Promise.resolve({});
        });
        mockPost.mockResolvedValue({ ok: true, chat_id: 'chat-1', timeline_id: 'tl-1' });
    });

    it('uses the scene calendar and owner, and advances one hour through pulse', async () => {
        const onMentionCharacter = vi.fn();
        const onOwnerChange = vi.fn();
        renderPill({ onMentionCharacter, onOwnerChange });

        const trigger = screen.getByTestId('world-stage-pill');
        expect(trigger).toHaveTextContent('Day 2');
        expect(trigger).toHaveTextContent('10:00');
        expect(trigger).toHaveTextContent('Harbor Square');
        expect(trigger).toHaveAttribute('data-owner-id', 'chat-1');
        fireEvent.click(trigger);

        expect(await screen.findByText('Aedros')).toBeInTheDocument();
        expect(screen.getByText('Lyra')).toBeInTheDocument();
        expect(screen.getByText('Old Lighthouse')).toBeInTheDocument();
        expect(screen.queryByTestId('clock-dial')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /apply clock time/i })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /jump one day/i })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Bring Lyra' })).toHaveAttribute('aria-pressed', 'true');
        fireEvent.click(screen.getByRole('button', { name: /Old Lighthouse/i }));
        await waitFor(() => expect(mockPost).toHaveBeenCalledWith(
            '/api/v2/timelines/tl-1/travel',
            expect.objectContaining({ destination_location_id: 'loc-2', accompany_character_ids: ['char-1'], play_version: 12 }),
            expect.any(Object),
        ));
        await waitFor(() => expect(screen.queryByTestId('world-stage-popover')).not.toBeInTheDocument());

        fireEvent.click(trigger);
        fireEvent.click(screen.getByRole('button', { name: 'Lyra' }));
        expect(onMentionCharacter).toHaveBeenCalledWith(expect.objectContaining({ character_id: 'char-1', name: 'Lyra' }));

        fireEvent.click(trigger);
        fireEvent.click(screen.getByRole('button', { name: /\+1 hour/i }));
        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledWith(
                '/api/v2/timelines/tl-1/pulse',
                expect.objectContaining({ minutes_elapsed: 60, play_version: 12, reason: 'Waited one hour' }),
                expect.any(Object),
            );
            expect(onOwnerChange).toHaveBeenCalledWith({ ok: true, chat_id: 'chat-1', timeline_id: 'tl-1' });
        });
    });

    it('uses the scene reachable routes as its sole movement list unless the parent opens the Map', async () => {
        const onOpenMap = vi.fn();
        renderPill({ onOpenMap });
        fireEvent.click(screen.getByTestId('world-stage-pill'));
        expect(await screen.findByRole('button', { name: 'Open map' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Old Lighthouse/i })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Open map' }));
        expect(onOpenMap).toHaveBeenCalledTimes(1);
    });

    it('keeps absolute time jumps in Director and uses the actual timeline version', async () => {
        renderPill({ view: 'director' });
        fireEvent.click(screen.getByTestId('world-stage-pill'));
        expect(await screen.findByTestId('clock-dial')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /jump one day/i })).toBeEnabled();
        fireEvent.click(screen.getByRole('button', { name: /jump one day/i }));
        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledWith(
                '/api/v2/timelines/tl-1/time-jump',
                expect.objectContaining({
                    day: 3,
                    tick: 500,
                    play_version: 12,
                    phase: null,
                    location_label: 'Harbor Square',
                    summary: 'Director time jump to Day 3',
                }),
            );
        });
    });
});
