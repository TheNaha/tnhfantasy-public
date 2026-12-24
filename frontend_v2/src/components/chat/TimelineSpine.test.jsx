import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const timelineData = {
    timeline: {
        id: 'tl-1', kind: 'chat', chat_id: 'c1', story_id: null, name: 'Market run', day_noun: 'Bell',
        start_day: 1, start_phase: 'Evening', start_location_label: 'Market',
    },
    commits: [
        { id: 'k1', seq: 1, kind: 'system', message_id: null, beat_id: null, clock_day: 1, clock_phase: 'Evening', clock_location_label: 'Market', summary: 'Timeline begins', sealed: true },
        { id: 'k2', seq: 2, kind: 'chat_turn', message_id: 'm2', beat_id: null, clock_day: 1, clock_phase: 'Night', clock_location_label: 'Market', summary: 'turn one', sealed: true },
        { id: 'k3', seq: 3, kind: 'chat_turn', message_id: 'm4', beat_id: null, clock_day: 2, clock_phase: 'Dawn', clock_location_label: 'Harbor', summary: 'turn two', sealed: true },
    ],
    forks: [{ timeline_id: 'tl-2', chat_id: 'c2', story_id: null, kind: 'chat', name: 'Market run — alt', forked_from_commit_id: 'k2', branch_id: 'b-fork' }],
    head_commit_id: 'k3',
    tip_commit_id: 'k3',
};

const mocks = vi.hoisted(() => ({
    rewindMutate: vi.fn(),
    forkChatMutate: vi.fn(),
    forkStoryMutate: vi.fn(),
    forkHereMutate: vi.fn(),
    timeJumpMutate: vi.fn(),
    confirm: vi.fn(async () => true),
}));

vi.mock('../../hooks/useTimeline', () => ({
    useChatTimeline: (id) => ({ data: id === 'c2' ? { ...timelineData, timeline: { ...timelineData.timeline, id: 'tl-2', chat_id: 'c2', name: 'Other chat' }, forks: [] } : id === 'rewound' ? { ...timelineData, head_commit_id: 'k2', tip_commit_id: 'k3', timeline: { ...timelineData.timeline, chat_id: 'rewound' } } : timelineData, isLoading: false, isError: false, refetch: vi.fn() }),
    useStoryTimeline: () => ({ data: timelineData, isLoading: false, isError: false, refetch: vi.fn() }),
    useRewindTimeline: () => ({ mutate: mocks.rewindMutate, isPending: false }),
    useForkChat: () => ({ mutate: mocks.forkChatMutate }),
    useForkStory: () => ({ mutate: mocks.forkStoryMutate }),
    useForkHere: () => ({ mutate: mocks.forkHereMutate, isPending: false }),
    useScene: () => ({ data: { timeline_id: 'tl-1', play_version: 9 }, isLoading: false, isError: false, refetch: vi.fn() }),
    useTimeJump: () => ({ mutate: mocks.timeJumpMutate, isPending: false }),
}));

vi.mock('../../api', () => ({ api: { get: vi.fn(async () => ({ commits: [], has_older: false })) } }));

vi.mock('../../store/confirmationStore', () => ({
    useConfirmation: () => ({ confirm: mocks.confirm }),
}));

import TimelineSpine from './TimelineSpine';

function renderSpine(props = {}) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <TimelineSpine kind="chat" ownerId="c1" {...props} />
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

describe('TimelineSpine', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mocks.confirm.mockResolvedValue(true);
    });

    it('renders commits with HEAD marked and clock labels', () => {
        renderSpine();
        expect(screen.getByTestId('timeline-commit-1')).toBeTruthy();
        expect(screen.getByTestId('timeline-commit-2')).toBeTruthy();
        const head = screen.getByTestId('timeline-commit-3');
        expect(head.getAttribute('data-head')).toBe('true');
        expect(screen.getByText(/Bell 2 · 05:00 · Dawn · Harbor/)).toBeTruthy();
        expect(screen.getByText(/Begins Bell 1 · 18:00 · Evening · Market/)).toBeTruthy();
    });

    it('lists forks as links to their chats', () => {
        renderSpine();
        const link = screen.getByRole('link', { name: /Market run — alt/ });
        expect(link.getAttribute('href')).toBe('/chat/c2?branch=b-fork');
    });

    it('forks from a selected commit using its message anchor', async () => {
        renderSpine();
        fireEvent.click(screen.getByTestId('timeline-commit-2'));
        const forkBtn = await screen.findByText(/Fork from here/);
        fireEvent.click(forkBtn);
        expect(mocks.forkChatMutate).toHaveBeenCalledWith(
            expect.objectContaining({ chatId: 'c1', messageId: 'm2' }),
            expect.anything(),
        );
    });

    it('rewinds after confirmation with the current play version and exact target context', async () => {
        renderSpine();
        fireEvent.click(screen.getByTestId('timeline-commit-2'));
        const rewindBtn = await screen.findByRole('button', { name: /Rewind here/ });
        fireEvent.click(rewindBtn);
        await waitFor(() => expect(mocks.rewindMutate).toHaveBeenCalled());
        expect(mocks.confirm).toHaveBeenCalled();
        expect(mocks.confirm.mock.calls[0][0].message).toContain('Bell 1 · 21:00 · Night · Market');
        expect(mocks.confirm.mock.calls[0][0].message).toContain('later path stays preserved');
        expect(mocks.confirm.mock.calls[0][0].confirmText).toMatch(/Rewind/);
        expect(mocks.rewindMutate.mock.calls[0][0]).toEqual({ timelineId: 'tl-1', commitId: 'k2', playVersion: 9 });
    });

    it('does not rewind when confirmation is declined', async () => {
        mocks.confirm.mockResolvedValue(false);
        renderSpine();
        fireEvent.click(screen.getByTestId('timeline-commit-2'));
        const rewindBtn = await screen.findByRole('button', { name: /Rewind here/ });
        fireEvent.click(rewindBtn);
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalled());
        expect(mocks.rewindMutate).not.toHaveBeenCalled();
    });

    it('resets selection when the owner changes (FK-8: no cross-owner leak)', async () => {
        const { rerender } = renderSpine();
        fireEvent.click(screen.getByTestId('timeline-commit-2'));
        expect(await screen.findByText(/Fork from here/)).toBeTruthy();
        // Same component instance, different owner (callers pass no key=).
        rerender(
            <QueryClientProvider client={new QueryClient()}>
                <MemoryRouter>
                    <TimelineSpine kind="chat" ownerId="c2" />
                </MemoryRouter>
            </QueryClientProvider>,
        );
        expect(screen.queryByText(/Fork from here/)).toBeNull();
        expect(screen.getByText(/Other chat/)).toBeTruthy();
    });

    it('offers a separate time loop with explicit Persona-retained options', async () => {
        renderSpine();
        fireEvent.click(screen.getByTestId('timeline-commit-2'));
        fireEvent.click(await screen.findByRole('button', { name: /time loop/i }));
        expect(screen.getByTestId('timeline-time-loop-options')).toBeInTheDocument();
        fireEvent.click(screen.getByLabelText('Retain my inventory'));
        fireEvent.change(screen.getByLabelText('Loop note'), { target: { value: 'Keep the clue about the ferry.' } });
        fireEvent.click(screen.getByRole('button', { name: 'Start time loop' }));
        await waitFor(() => expect(mocks.rewindMutate).toHaveBeenCalled());
        expect(mocks.rewindMutate.mock.calls[0][0]).toEqual({
            timelineId: 'tl-1',
            commitId: 'k2',
            playVersion: 9,
            mode: 'time_loop',
            retainInventory: true,
            loopNote: 'Keep the clue about the ferry.',
        });
    });

    it('continues a rewound Chat on a new path while preserving the original future', async () => {
        const onForkCreated = vi.fn();
        renderSpine({ ownerId: 'rewound', onForkCreated });
        expect(screen.getByText(/original future remains preserved/i)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Continue on a new path' }));
        await waitFor(() => expect(mocks.forkHereMutate).toHaveBeenCalled());
        expect(mocks.forkHereMutate.mock.calls[0][0]).toEqual({ timelineId: 'tl-1', playVersion: 9 });
    });

    it('records a time jump with day, phase and note', async () => {
        renderSpine();
        fireEvent.click(screen.getByRole('button', { name: /Time jump/i }));
        fireEvent.change(screen.getByLabelText('Jump day'), { target: { value: '12' } });
        fireEvent.change(screen.getByLabelText('Jump phase'), { target: { value: 'Night' } });
        fireEvent.change(screen.getByLabelText('Jump note'), { target: { value: 'Three winters later' } });
        fireEvent.click(screen.getByRole('button', { name: 'Jump' }));
        await waitFor(() => expect(mocks.timeJumpMutate).toHaveBeenCalled());
        const [args] = mocks.timeJumpMutate.mock.calls[0];
        expect(args.day).toBe(12);
        expect(args.phase).toBe('Night');
        expect(args.summary).toBe('Three winters later');
        expect(args.playVersion).toBe(9);
    });
});
