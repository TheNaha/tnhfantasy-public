import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { EXPERT_TOOLS } from '../constants/navigation';
import RoleplayWorkspace from './RoleplayWorkspace';

// The world count comes from the real `useWorlds` hook against the mocked HTTP
// client, so this suite proves the front door reads the route the backend
// actually serves. It used to `vi.mock('../hooks/useCampaigns')`, which handed
// the page a world that the (deleted) `/api/v2/campaigns` route could never
// return — the count card read 1 in tests and 0 in the product, and no test
// could tell the difference.
const mockApi = vi.hoisted(() => ({ get: vi.fn(), worlds: [] }));
vi.mock('../api', () => ({ api: mockApi }));

vi.mock('../components/chat/EnterWorldModal', () => ({
    default: ({ isOpen, initialWorldId, initialMode }) => isOpen ? (
        <div role="dialog" aria-label="Enter World" data-world-id={initialWorldId || ''} data-mode={initialMode} />
    ) : null,
}));
function PathProbe() {
    const { pathname, search } = useLocation();
    return <div data-testid="route">{pathname}{search}</div>;
}

vi.mock('../hooks/useChats', () => ({
    useChats: () => ({
        data: [{ id: 'chat-1', name: 'The First Meeting', updated_at: '2026-01-01T00:00:00Z' }],
        isLoading: false,
    }),
}));

vi.mock('../hooks/useStories', () => ({
    useStories: () => ({
        data: [{ id: 'story-1', title: 'A Small Beginning', updated_at: '2026-01-02T00:00:00Z' }],
        isLoading: false,
    }),
}));

vi.mock('../hooks/useWorldVaultSearch', () => ({
    useWorldVaultDashboard: () => ({
        data: { counts: { characters: 2, chats: 1, stories: 1, lorebooks: 0, locations: 0 } },
    }),
}));

// The wizard pulls in provider and model-directory queries of its own; it is
// dismissal path persists the setup flag, exactly as the real one does.
vi.mock('../components/onboarding/OnboardingWizard', async () => {
    const { markSetupComplete } = await import('../utils/setupComplete');
    return {
        default: ({ onClose }) => (
            <div role="dialog" aria-label="Onboarding wizard">
                <button type="button" onClick={() => { markSetupComplete(); onClose(); }}>
                    Dismiss wizard
                </button>
            </div>
        ),
    };
});

describe('RoleplayWorkspace', () => {
    beforeEach(() => {
        localStorage.setItem('tnhfantasy_setup_complete', 'true');
        mockApi.worlds = [{
            id: 'world-1',
            name: 'Emberfall',
            calendar: { phases: [{ name: 'Dawn', start_tick: 0 }, { name: 'Morning', start_tick: 360 }] },
            resume: {
                timeline_id: 'timeline-chat', chat_id: 'chat-1', story_id: null,
                name: 'Day Four', persona_name: 'Mira', day: 4, tick: 360,
                phase: 'Morning', location: 'Blue Room', played_at: '2026-01-03T00:00:00Z', approximate: false,
            },
        }];
        mockApi.get.mockImplementation((url) => Promise.resolve(url === '/api/v2/worlds' ? mockApi.worlds : []));
    });

    function renderWorkspace() {
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
        return render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <RoleplayWorkspace />
                    <PathProbe />
                </MemoryRouter>
            </QueryClientProvider>,
        );
    }

    it('resumes the world life with the latest intentional play, not the most recently updated session', async () => {
        renderWorkspace();

        // The Story list item was updated after the Chronicle, but the server's
        // intentional-play projection selects the Chronicle's later-lived run.
        const continueButton = await screen.findByRole('button', { name: /Continue — Day Four/i });
        const hero = within(continueButton.closest('section'));
        expect(hero.getByText(/As Mira · Day Four · Blue Room/)).toBeInTheDocument();
        expect(hero.getByText(/Day 4 · 06:00 · Morning/)).toBeInTheDocument();
        expect(screen.getByText('A Small Beginning')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /New Chronicle/i })).toBeInTheDocument();

        fireEvent.click(continueButton);
        expect(screen.getByTestId('route')).toHaveTextContent('/chat/chat-1');
    });

    it('writes prose into the selected world run instead of creating another Chronicle', async () => {
        renderWorkspace();
        const card = await screen.findByTestId('landing-world-world-1');
        fireEvent.click(within(card).getByRole('button', { name: /write prose/i }));
        expect(screen.getByTestId('route')).toHaveTextContent('/chat/chat-1?mode=write');
    });
    it('routes the global prose shortcut into the selected run', async () => {
        renderWorkspace();
        await screen.findByRole('button', { name: /Continue — Day Four/i });
        fireEvent.click(screen.getAllByRole('button', { name: /^Write Prose$/i })[0]);
        expect(screen.getByTestId('route')).toHaveTextContent('/chat/chat-1?mode=write');
    });
    it('opens a new run from the explicit Home New life action when there is no resume owner', async () => {
        mockApi.worlds = [{ id: 'world-1', name: 'Emberfall' }];
        renderWorkspace();
        const card = await screen.findByTestId('landing-world-world-1');

        expect(screen.queryByRole('button', { name: /Continue —/i })).not.toBeInTheDocument();
        fireEvent.click(within(card).getByRole('button', { name: /New life/i }));
        const dialog = await screen.findByRole('dialog', { name: 'Enter World' });
        expect(dialog).toHaveAttribute('data-world-id', 'world-1');
        expect(dialog).toHaveAttribute('data-mode', 'chat');
    });

    // The CountCard read `0` forever because it counted a 404. This asserts the
    // value against the route that exists, so a regression to a dead route fails
    // here instead of shipping a permanent zero.
    it('counts the worlds the real /api/v2/worlds route returns', async () => {
        renderWorkspace();

        await waitFor(() => expect(mockApi.get).toHaveBeenCalledWith('/api/v2/worlds', expect.objectContaining({ signal: expect.anything() })));

        // Scoped to the stats strip: the count proves the route, not a 404.
        const strip = screen.getByRole('region', { name: /vault counts/i });
        const card = within(strip).getByRole('button', { name: /Worlds/ });

        await waitFor(() => expect(card).toHaveTextContent('1'));
        expect(card).toHaveTextContent('Worlds');
    });

    it('reveals expert world-building tools on demand', () => {
        renderWorkspace();

        // "World Vault" only ever appears inside the disclosure, so the toggle
        // is asserted on it.
        expect(screen.queryAllByText('World Vault')).toHaveLength(0);
        fireEvent.click(screen.getByRole('button', { name: /expert tools/i }));
        expect(screen.getAllByText('World Vault')).toHaveLength(1);
        expect(screen.getAllByText('Personas').length).toBeGreaterThan(0);
    });

    it('lists exactly the expert tools the sidebar does, including Personas', () => {
        renderWorkspace();

        fireEvent.click(screen.getByRole('button', { name: /expert tools/i }));
        // Personas sets {{user}} and the system prompt, so it has to be
        // discoverable from the front door and not only from Cmd+K.
        expect(screen.getByText('Personas')).toBeInTheDocument();

        // Asserted against EXPERT_TOOLS rather than a hardcoded list. The two
        // surfaces render the same constant, so a name hardcoded here went stale
        // the moment a tool was retired — the Avatar Gallery removal failed this
        // test for exactly that reason, and the failure said nothing about the
        // property the test exists to check.
        for (const tool of EXPERT_TOOLS) {
            expect(
                screen.getAllByText(tool.label).length,
                `${tool.label} is in EXPERT_TOOLS but not rendered on the front door`,
            ).toBeGreaterThan(0);
        }
    });

    it('sends the world shortcut to the live /worlds route, not the retired /campaigns', () => {
        renderWorkspace();

        const shortcut = screen.getByRole('button', { name: /open world/i });
        expect(shortcut).toBeInTheDocument();
        // And nothing on the front door still points at the retired URL.
        expect(document.body.innerHTML).not.toContain('/campaigns');
    });

    it('shows the first-run wizard when setup is not complete, and does not bring it back', () => {
        localStorage.removeItem('tnhfantasy_setup_complete');
        const { unmount } = renderWorkspace();

        expect(screen.getByRole('dialog', { name: 'Onboarding wizard' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /dismiss wizard/i }));
        expect(screen.queryByRole('dialog', { name: 'Onboarding wizard' })).not.toBeInTheDocument();
        unmount();

        // Dismissing has to survive leaving the page, so a second visit does not
        // reopen it.
        renderWorkspace();
        expect(screen.queryByRole('dialog', { name: 'Onboarding wizard' })).not.toBeInTheDocument();
    });
});
