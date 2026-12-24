import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { usePlayDraft } from '../hooks/usePlayDraft';
import { QueryClientProvider, QueryClient } from '@tanstack/react-query';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import WorldArchitect from './WorldArchitect';

const api = vi.hoisted(() => ({ analyze: vi.fn(), save: vi.fn(), review: vi.fn() }));
vi.mock('../store/confirmationStore', () => ({ useConfirmation: () => vi.fn().mockResolvedValue(true) }));
vi.mock('../api/settingsApi', () => ({ settingsApi: { get: async () => ({}) } }));
vi.mock('../hooks/useCharacters', () => ({ useAnalyzeCharacterCard: () => ({}), useCommitCharacterCard: () => ({}) }));
vi.mock('../hooks/useWorldOnboarding', () => ({ useReviewCard: () => ({ mutateAsync: api.review }) }));
vi.mock('../hooks/useWorldVault', () => {
    const idle = () => ({ isPending: false, data: [] });
    return {
        useCharacters: idle, useWorlds: idle, useLocations: idle, useAnalyzeExistingCharacterOnboarding: idle,
        useAnalyzeCardOnboarding: () => ({ mutateAsync: api.analyze }), useCommitWorldBlueprint: () => ({ mutateAsync: api.save }),
        useAnalyzeDocumentOnboarding: idle, useCrossoverPreview: idle, useRunWorldTick: idle, useCreateCrossoverTimeline: idle,
        useCreateCrossover: idle, useExtractScenarios: idle, useExtractVisualTags: idle, useExtractStatekeeper: idle,
        useExtractWorldLore: idle, useEnrichField: idle, useIngestStoryChained: idle,
    };
});

function draft(name) {
    return {
        source_type: 'character_card', source_card: { name: 'Mira', description: 'Pianist' },
        characters: [{ ref: 'cast:0', name: 'Mira', presence_kind: 'person' }],
        persona: { ref: 'persona:0', name: 'Lynn' }, locations: [{ ref: 'place:0', name: 'Apartment' }],
        world: { name, calendar: { hours_per_day: 20, minutes_per_hour: 50, phases: [{ name: 'Early', start_tick: 0 }] } },
        scenarios: ['Strangers', 'At home'].map((title, i) => ({ id: `s${i}`, title, is_primary: i === 0, first_mes: `${title} with Mira`,
            start_day: 2, start_tick: i * 73, start_phase: 'Early', location_ref: 'place:0', persona_ref: 'persona:0', cast_refs: ['cast:0'], initial_state_snapshot: {} })),
        readiness: { ready: name !== '9.json', issues: [] },
    };
}

function Destination() {
    return <p>{useLocation().pathname}</p>;
}

function upload(count) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={['/world-architect?tab=card']}>
        <Routes><Route path="/world-architect" element={<WorldArchitect />} /><Route path="*" element={<Destination />} /></Routes>
    </MemoryRouter></QueryClientProvider>);
    fireEvent.change(screen.getByLabelText('Upload SillyTavern cards'), { target: { files: Array.from({ length: count }, (_, i) => new File(['{}'], `${i}.json`)) } });
}

beforeEach(() => {
    vi.clearAllMocks();
    api.analyze.mockImplementation(async ({ file }) => draft(file.name));
    api.review.mockResolvedValue({ ready: true, issues: [] });
    api.save.mockImplementation(async (bp) => ({ world_id: bp.world.name, chat_id: bp.launch_chat ? 'home' : null }));
});

describe('Reviewed world entry', () => {
    it('previews without saving, checks the chosen alternate and enters exactly once', async () => {
        upload(1);
        fireEvent.click(screen.getByRole('button', { name: 'Build a playable world' }));
        fireEvent.click(await screen.findByRole('button', { name: 'At home' }));
        expect(screen.getByText('At home with Mira')).toBeInTheDocument();
        expect(api.save).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Start here' }));
        fireEvent.blur(screen.getByLabelText('Day'));
        const play = screen.getByRole('button', { name: 'Create & play' });
        await waitFor(() => expect(play).toBeEnabled());
        fireEvent.click(play);
        expect(await screen.findByText('/chat/home')).toBeInTheDocument();
        expect(api.analyze).toHaveBeenCalledTimes(1);
        expect(api.save).toHaveBeenCalledTimes(1);
        expect(api.save.mock.calls[0][0].scenarios[1]).toMatchObject({ is_primary: true, start_tick: 73 });
    });

    it('saves nine ready cards, repairs the tenth, and never analyzes or saves an item twice', async () => {
        upload(10);
        fireEvent.click(screen.getByRole('button', { name: 'Analyze 10 cards' }));
        const bulk = await screen.findByRole('button', { name: 'Create ready worlds (9)' });
        await waitFor(() => expect(bulk).toBeEnabled());
        expect(api.save).not.toHaveBeenCalled();
        fireEvent.click(bulk);
        await waitFor(() => expect(screen.getAllByText('View world')).toHaveLength(9));
        const queue = within(screen.getByRole('region', { name: 'Review queue' }));
        fireEvent.click(queue.getByRole('button', { name: 'Review' }));
        const name = screen.getByLabelText('World name');
        fireEvent.change(name, { target: { value: 'Repaired' } });
        fireEvent.blur(name);
        const back = screen.getByRole('button', { name: 'Return to queue' });
        await waitFor(() => expect(back).toBeEnabled());
        fireEvent.click(back);
        fireEvent.click(screen.getByRole('button', { name: 'Create ready worlds (1)' }));
        await waitFor(() => expect(screen.getAllByText('View world')).toHaveLength(10));
        expect(api.analyze).toHaveBeenCalledTimes(10);
        expect(api.save.mock.calls.map(([bp]) => bp.world.name)).toEqual([...Array.from({ length: 9 }, (_, i) => `${i}.json`), 'Repaired']);
        expect(api.save.mock.calls.every(([bp]) => !bp.interactive_launch)).toBe(true);
    });
});

describe('Per-life draft recovery', () => {
    const renderDraft = () => renderHook(({ chat, branch, mode, version }) => usePlayDraft(chat, branch, mode, version), {
        initialProps: { chat: 'a', branch: 'thread', mode: 'meanwhile', version: 3 },
    });

    it('keeps author text and selections out of other modes, branches and lives and rejects stale sends', () => {
        const a = renderDraft();
        act(() => a.result.current.changeDraft({ text: 'ORCHID-17', castIds: ['ouchi'], locationId: 'pier', elapsedTicks: 12 }));
        const submitted = a.result.current;
        for (const [chat, branch, mode] of [['a', 'thread', 'speak'], ['a', 'other', 'meanwhile'], ['b', 'thread', 'meanwhile']]) {
            a.rerender({ chat, branch, mode, version: 3 });
            expect(a.result.current.draft.text).toBe('');
        }
        act(() => submitted.changeDraft({ error: { field: 'draft', error: 'The wafer is elsewhere.' } }));
        expect(a.result.current.draft.error).toBeFalsy();
        a.unmount();
        const again = renderDraft();
        expect(again.result.current.draft).toMatchObject({ text: 'ORCHID-17', castIds: ['ouchi'], locationId: 'pier', elapsedTicks: 12 });
        again.rerender({ chat: 'a', branch: 'thread', mode: 'meanwhile', version: 7 });
        expect(again.result.current.draftStale).toBe(true);
        act(() => again.result.current.changeDraft({ playVersion: 7 }));
        expect(again.result.current.draftStale).toBe(false);
        act(() => again.result.current.acceptDraft());
        expect(sessionStorage.getItem('tnh.playDraft:a:thread:meanwhile')).toBeNull();
    });

    it('does not clear a revised draft when an older submission completes', () => {
        const { result } = renderDraft();
        act(() => result.current.setMessage('Original'));
        const prior = result.current;
        act(() => result.current.setMessage('New text'));
        act(() => prior.acceptDraft());
        expect(result.current.draft.text).toBe('New text');
        act(() => result.current.acceptDraft());
    });
});
