import { fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import WorldHub from './WorldHub';

const mocks = vi.hoisted(() => ({
    dashboard: vi.fn(),
    scene: vi.fn(),
    api: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
    notifyVaultChanged: vi.fn(),
}));

vi.mock('../api', () => ({ api: mocks.api }));
vi.mock('../hooks/useWorlds', () => ({
    useWorldDashboard: (...args) => mocks.dashboard(...args),
    useWorldPresence: () => ({ data: null }),
    useWorldTimelines: () => ({ data: { timelines: [] } }),
    useWorldCrossovers: () => ({ data: [] }),
    useWorldTimelineGraph: () => ({ data: { timelines: [], edges: [] }, isLoading: false, isError: false, refetch: vi.fn() }),
}));
vi.mock('../hooks/useTimeline', () => ({ useScene: (...args) => mocks.scene(...args) }));
vi.mock('../hooks/useCharacters', () => ({ useUpdateCharacter: () => ({ mutateAsync: vi.fn(), isPending: false }) }));
vi.mock('../hooks/useWorldVault', () => ({ getAvatarUrl: (id) => `/avatar/${id}` }));
vi.mock('../hooks/useWorldVaultResource', () => ({ notifyVaultChanged: mocks.notifyVaultChanged }));
vi.mock('../utils/worldAmbient', () => ({ useWorldAmbientTint: vi.fn() }));
vi.mock('../components/world/WorldArtStudioModal', () => ({ default: () => null }));
vi.mock('../components/world/WorldEntityDrawer', () => ({ default: () => null }));
vi.mock('../components/world/WorldAtlasPanel', () => ({ default: () => <div data-testid="atlas-panel" /> }));
vi.mock('../components/world/WorldGalleryPanel', () => ({ default: () => null, WorldArtLightbox: () => null }));
vi.mock('../components/world/WorldTimelineGraph', () => ({ default: () => <div data-testid="timeline-graph" /> }));
vi.mock('../components/world/WorldHubPanels', () => ({
    WorldScenariosPersonasPanel: () => <div data-testid="studio-overview" />,
    WorldLoreCalendarPanel: () => null,
    WorldRelationshipsPanel: () => null,
}));
vi.mock('../components/world/EnrichWorldModal', () => ({
    default: ({ worldId, characters, catalog, initialCharacterId, onClose }) => (
        <div role="dialog" aria-label="Enrich world modal">
            <span data-testid="enrich-props">{worldId}|{characters.map((character) => character.id).join(',')}|{catalog?.world?.name}|{initialCharacterId}</span>
            <button type="button" onClick={onClose}>Close enrichment</button>
        </div>
    ),
}));
vi.mock('../components/chat/WorldLedgerDrawer', () => ({
    default: ({ scene, initialTab, onClose }) => (
        <div role="dialog" aria-label={`Ledger ${initialTab}`}>
            <span data-testid="ledger-scene-place">{scene.location?.name}</span>
            <button type="button" onClick={onClose}>Close ledger</button>
        </div>
    ),
}));
vi.mock('../components/chat/EnterWorldModal', () => ({
    default: ({ isOpen, initialMode }) => isOpen ? <div role="dialog" aria-label={`Enter world ${initialMode}`} /> : null,
}));

const world = {
    id: 'world-1',
    name: 'Glass Signal',
    description: 'A neighborhood of late-night conversations.',
    calendar: { hours_per_day: 20, minutes_per_hour: 50, phases: [{ name: 'Morning', start_tick: 0 }] },
};
const timelines = [
    { id: 'tl-last', name: 'Day Four', chat_id: 'chat-last', kind: 'chat' },
    { id: 'tl-old', name: 'Day One', chat_id: 'chat-old', kind: 'chat' },
];
const sceneFor = (timelineId, locationName, day) => ({
    timeline_id: timelineId,
    world_id: 'world-1',
    chat_id: timelineId === 'tl-old' ? 'chat-old' : 'chat-last',
    story_id: null,
    head_commit_id: `${timelineId}-head`,
    play_version: 2,
    world_revision: 0,
    latest_world_revision: 0,
    approximate: false,
    persona: { id: 'persona-1', name: 'Mira', role: 'Neighbor' },
    scenario: { id: 'scenario-1', name: 'At home' },
    world_clock: { day, tick: 360, time_of_day: 'Morning', location_id: 'loc-kitchen', location: locationName, sub_location: 'by the window' },
    location: { id: 'loc-kitchen', name: locationName, sub_location: 'by the window', status: 'open' },
    present: [{ id: 'char-1', character_id: 'char-1', name: 'Tessa', role: 'Roommate' }],
    nearby: [{ id: 'loc-cafe', name: 'Corner Café', travel_ticks: 30, available: true, reason: null }],
    objects: [],
    inventory: [],
    relationships: [],
    threads: [{ id: 'thread-1', summary: 'The last train leaves soon.', status: 'open' }],
    recap: null,
    history: [{ commit_id: `${timelineId}-head`, seq: 2, kind: 'action', day, tick: 360, location: locationName, summary: 'Tessa set two cups on the table.', events: [] }],
    has_older: false,
    oldest_seq: 1,
});

function PathProbe() {
    const { pathname, search } = useLocation();
    return <output data-testid="route">{pathname}{search}</output>;
}

function renderHub(entry = '/worlds/world-1') {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter initialEntries={[entry]}>
                <Routes>
                    <Route path="/worlds/:worldId" element={<WorldHub />} />
                    <Route path="*" element={<p>Left the Hub</p>} />
                </Routes>
                <PathProbe />
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

beforeEach(() => {
    vi.clearAllMocks();
    mocks.dashboard.mockImplementation((_worldId, timelineId = 'latest') => {
        if (timelineId === 'missing') return { data: undefined, isLoading: false, isError: true, error: new Error('Missing path'), refetch: vi.fn() };
        const canon = timelineId === 'canon';
        const chosen = timelineId === 'tl-old' ? timelines[1] : timelines[0];
        return {
            data: {
                world,
                active_view: canon
                    ? { mode: 'canon' }
                    : { mode: 'timeline', timeline_id: chosen.id, chat_id: chosen.chat_id, story_id: null, timeline_name: chosen.name, world_clock: { day: 99, tick: 0, location: 'DO NOT SHOW THIS' } },
                available_timelines: timelines,
                world_flags: [{ key: 'secret', summary: 'DO NOT SHOW PRIVATE PRESSURE' }],
                consequence_threads: [{ id: 'secret-thread', status: 'active', summary: 'DO NOT SHOW A RAW THREAD' }],
                characters: [{ id: `char-${canon ? 'canon' : 'view'}`, name: 'Catalog Character' }],
                locations: [{ id: 'loc-cafe', name: 'Corner Café' }],
                personas: [{ id: 'persona-1', name: 'Mira' }],
                scenarios: [{ id: 'scenario-1', name: 'At home', is_primary: true, start_day: 2, start_tick: 73, location_id: 'loc-cafe', suggested_persona_id: 'persona-1', description: 'A quiet start.' }],
                location_edges: [],
                character_edges: [],
                lorebooks: [],
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        };
    });
    mocks.scene.mockImplementation((timelineId) => ({
        data: timelineId === 'tl-old' ? sceneFor('tl-old', 'Old Café', 1) : timelineId ? sceneFor('tl-last', 'Kitchen', 4) : undefined,
        isLoading: false,
        isError: false,
        error: null,
        refetch: vi.fn(),
    }));
});

describe('WorldHub Play and Studio routing', () => {
    it('shows reviewed opening identity, place, and exact start time when no life is selected', () => {
        renderHub('/worlds/world-1?timeline=canon');
        expect(screen.getByRole('heading', { name: 'Begin a life in Glass Signal' })).toBeInTheDocument();
        expect(screen.getByText('At home')).toBeInTheDocument();
        expect(screen.getByText('Corner Café')).toBeInTheDocument();
        expect(screen.getByText('Mira')).toBeInTheDocument();
        expect(screen.getByText(/01:23/)).toBeInTheDocument();
        expect(mocks.api.post).not.toHaveBeenCalled();
    });

    it('renders mutable Play details only from the scene projection and mounts the shared ledger on demand', () => {
        renderHub();

        expect(screen.getByText('Mira')).toBeInTheDocument();
        expect(screen.getByText('Kitchen')).toBeInTheDocument();
        expect(screen.getByText('Tessa')).toBeInTheDocument();
        expect(screen.getByText('Tessa set two cups on the table.')).toBeInTheDocument();
        expect(screen.getByText('The last train leaves soon.')).toBeInTheDocument();
        expect(screen.queryByText('DO NOT SHOW THIS')).not.toBeInTheDocument();
        expect(screen.queryByText('DO NOT SHOW PRIVATE PRESSURE')).not.toBeInTheDocument();
        expect(screen.queryByRole('dialog', { name: 'Ledger map' })).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Map' }));
        expect(screen.getByRole('dialog', { name: 'Ledger map' })).toBeInTheDocument();
        expect(screen.getByTestId('ledger-scene-place')).toHaveTextContent('Kitchen');
        fireEvent.click(screen.getByRole('button', { name: 'Close ledger' }));
        expect(screen.queryByRole('dialog', { name: 'Ledger map' })).not.toBeInTheDocument();
    });

    it('keeps path inspection in the URL, offers explicit play/back actions, and follows the selected owner', () => {
        renderHub('/worlds/world-1?timeline=tl-old');
        expect(screen.getByRole('region', { name: 'Viewing another path' })).toBeInTheDocument();
        expect(screen.getByText('Old Café')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Play this path' }));
        expect(screen.getByTestId('route')).toHaveTextContent('/chat/chat-old');
    });
    it('selects other lives from the dashboard projection and records the inspection in the URL', () => {
        renderHub();
        fireEvent.click(screen.getByRole('button', { name: 'Other lives' }));
        expect(screen.getByRole('region', { name: 'Other lives' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /Day One/ }));
        expect(screen.getByTestId('route')).toHaveTextContent('/worlds/world-1?timeline=tl-old');
        expect(screen.getByText('Old Café')).toBeInTheDocument();
    });

    it('opens the Studio view through the Hub route while keeping the existing editor-state entry point', () => {
        const { unmount } = renderHub();
        fireEvent.click(screen.getByRole('button', { name: 'Open Studio' }));
        expect(screen.getByTestId('route')).toHaveTextContent('/worlds/world-1?view=studio');
        expect(screen.getByTestId('studio-overview')).toBeInTheDocument();
        unmount();

        renderHub({ pathname: '/worlds/world-1', state: { tab: 'atlas' } });
        expect(screen.getByTestId('atlas-panel')).toBeInTheDocument();
        expect(screen.getByRole('combobox', { name: 'World Hub timeline view' })).toBeInTheDocument();
    });

    it('returns from a selected inspection to the last-played path without a background write', () => {
        renderHub('/worlds/world-1?timeline=tl-old');
        fireEvent.click(screen.getByRole('button', { name: 'Back to last played' }));
        expect(screen.getByTestId('route')).toHaveTextContent('/worlds/world-1');
        expect(screen.getByText('Kitchen')).toBeInTheDocument();
        expect(mocks.api.post).not.toHaveBeenCalled();
    });

    it('shows an explicit return action when the selected path no longer exists', () => {
        renderHub('/worlds/world-1?timeline=missing');
        expect(screen.getByRole('heading', { name: 'This path is unavailable' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Return to last played' }));
        expect(screen.getByTestId('route')).toHaveTextContent('/worlds/world-1');
    });

    it('opens enrichment from a deep link with canon characters and without running an analysis', () => {
        renderHub('/worlds/world-1?view=studio&enrich=char-canon');
        expect(screen.getByRole('dialog', { name: 'Enrich world modal' })).toBeInTheDocument();
        expect(screen.getByTestId('enrich-props')).toHaveTextContent('world-1|char-canon|Glass Signal|char-canon');
        expect(mocks.dashboard).toHaveBeenCalledWith('world-1', 'canon');
        expect(mocks.api.post).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole('button', { name: 'Close enrichment' }));
        expect(screen.getByTestId('route')).toHaveTextContent('/worlds/world-1?view=studio');
        expect(screen.queryByRole('dialog', { name: 'Enrich world modal' })).not.toBeInTheDocument();
    });
});
