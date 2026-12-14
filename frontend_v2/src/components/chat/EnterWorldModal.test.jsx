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

vi.mock('../../hooks/useWorlds', () => ({
    useWorlds: () => ({ data: [{ id: 'world-1', name: 'Aedros' }], isLoading: false }),
    useWorldDashboard: () => ({
        data: {
            world: { id: 'world-1', name: 'Aedros' },
            characters: [{ id: 'char-1', name: 'Lyra' }],
            locations: [{ id: 'loc-1', name: 'The Docks', image_path: null }],
            lorebooks: [],
            personas: [],
            scenarios: [],
        },
        isLoading: false,
    }),
}));

vi.mock('../../hooks/usePersonas', () => ({
    usePersonas: () => ({ data: [] }),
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
        mockPost.mockResolvedValue({ id: 'chat-2', timeline_id: 'tl-2' });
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
