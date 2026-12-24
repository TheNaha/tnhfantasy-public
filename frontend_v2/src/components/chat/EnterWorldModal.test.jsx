import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import EnterWorldModal from './EnterWorldModal';

// Dedicated harness for the launch flow. The ChatWorkspace harness shares one
// singleton QueryClient across tests, which made this flow's dashboard mock
// destabilize sibling tests (audit P2); a fresh client per test keeps the
// cache honest. Mocks sit at the hook boundary (useWorlds/usePersonas) and
// the raw api.post the modal itself issues.

const mockPost = vi.hoisted(() => vi.fn());

// Stable identities (hoisted consts): fresh literals per render would make
// `scenarios`/`openingScenarios` change identity every render, and the
// modal's auto-select effect (deps on both) would loop forever — the real
// hooks return cached identities. This hung the full FE suite at 100% CPU
// (caught by the 2026-12-14 final gate).
const WORLDS_DATA = [{ id: 'world-1', name: 'Aedros' }];
const DASHBOARD_DATA = {
    world: { id: 'world-1', name: 'Aedros' },
    characters: [{ id: 'char-1', name: 'Lyra' }],
    locations: [{ id: 'loc-1', name: 'The Docks', image_path: null }],
    lorebooks: [],
    personas: [],
    scenarios: [],
};
const WORLDS_RESULT = { data: WORLDS_DATA, isLoading: false };
const DASHBOARD_RESULT = { data: DASHBOARD_DATA, isLoading: false };
const PERSONAS_RESULT = { data: [] };

const mockUseWorldDashboard = vi.hoisted(() => vi.fn(() => ({ data: null, isLoading: false })));

vi.mock('../../hooks/useWorlds', () => ({
    useWorlds: () => WORLDS_RESULT,
    useWorldDashboard: (...args) => mockUseWorldDashboard(...args),
}));

vi.mock('../../hooks/usePersonas', () => ({
    usePersonas: () => PERSONAS_RESULT,
}));

vi.mock('../../api', () => ({
    api: {
        get: vi.fn().mockResolvedValue({}),
        post: mockPost,
    },
}));

vi.mock('react-hot-toast', () => ({
    default: { success: vi.fn(), error: vi.fn(), promise: vi.fn() },
}));

function renderModal() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <EnterWorldModal isOpen onClose={vi.fn()} />
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

describe('EnterWorldModal custom start', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockUseWorldDashboard.mockReturnValue(DASHBOARD_RESULT);
        mockPost.mockResolvedValue({ id: 'chat-2', timeline_id: 'tl-2' });
    });

    it('offers canon rather than inheriting the last played scene', async () => {
        renderModal();
        await screen.findByRole('button', { name: /Aedros/i });
        expect(mockUseWorldDashboard).toHaveBeenCalled();
        for (const call of mockUseWorldDashboard.mock.calls) {
            expect(call[1]).toBe('canon');
        }
    });

    it('double-clicks an alternate without rounding its exact tick or carrying another cast', async () => {
        mockUseWorldDashboard.mockReturnValue({ data: { ...DASHBOARD_DATA, scenarios: [
            { id: 'primary', is_primary: true, name: 'Morning arrival', start_tick: 0, character_ids: ['char-1'] },
            { id: 'alternate', name: 'Evening chess', start_tick: 73, character_ids: [] },
        ] } });
        mockPost.mockResolvedValue({ chat_id: 'c2', timeline_id: 't2' });
        renderModal();
        fireEvent.click(await screen.findByRole('button', { name: /Aedros/i }));
        fireEvent.doubleClick(await screen.findByText('Evening chess'));
        await waitFor(() => expect(mockPost).toHaveBeenCalledWith('/api/v2/scenarios/alternate/launch', { mode: 'chat' }));
    });

    it('creates a chat carrying the location id, not just its name', async () => {
        renderModal();

        // Step 1: pick the world card.
        const worldCard = await screen.findByRole('button', { name: /Aedros/i });
        fireEvent.click(worldCard);

        // No scenarios in the dashboard -> Custom Start; the footer Enter
        // button launches with the default (first) location selected.
        const enter = await screen.findByRole('button', { name: /Enter World/i });
        await waitFor(() => expect(enter).not.toBeDisabled());
        fireEvent.click(enter);

        await waitFor(() => expect(mockPost).toHaveBeenCalled());
        const chatCall = mockPost.mock.calls.find((c) => c[0] === '/api/v2/chats');
        expect(chatCall, 'expected a POST to /api/v2/chats').toBeTruthy();
        expect(chatCall[1]).toEqual(
            expect.objectContaining({
                location_id: 'loc-1',
                // The name still goes in: it is the free-text column the
                // prompt's [Location: …] block reads.
                story_location: 'The Docks',
            }),
        );
    });
});
