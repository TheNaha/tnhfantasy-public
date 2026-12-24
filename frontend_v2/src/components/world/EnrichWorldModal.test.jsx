import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import EnrichWorldModal from './EnrichWorldModal';

const mockApi = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('../../api/client', () => ({ api: mockApi, default: mockApi }));
vi.mock('../../api', () => ({ api: mockApi }));

function makeQueryClient() {
    return new QueryClient({
        defaultOptions: {
            queries: { retry: false },
            mutations: { retry: false },
        },
    });
}

function renderModal(props = {}) {
    const queryClient = makeQueryClient();
    const close = props.onClose || vi.fn();
    const onApplied = props.onApplied || vi.fn();
    const view = render(
        <QueryClientProvider client={queryClient}>
            <EnrichWorldModal
                worldId="world-1"
                characters={[]}
                onClose={close}
                onApplied={onApplied}
                {...props}
            />
        </QueryClientProvider>,
    );
    return { ...view, queryClient, close, onApplied };
}

const pier = {
    ref: 'place:opaque-1',
    op: 'create',
    kind: 'location',
    value: { name: 'North Pier', description: 'A quiet public pier.' },
    requires: [],
    reason: 'The world has no public waterfront meeting place.',
};
const courier = {
    ref: 'character:opaque-2',
    op: 'create',
    kind: 'character',
    value: { name: 'Noor', default_location_name: 'North Pier' },
    requires: ['place:opaque-1'],
    reason: 'A recurring local can connect the new venue to daily life.',
};
const lorebook = {
    ref: 'lorebook:opaque-3',
    op: 'create',
    kind: 'lorebook',
    value: { name: 'Pier customs', entries: [{ keys: ['North Pier'], content: '...' }] },
    requires: [],
    reason: 'A small keyed reference helps keep the new place consistent.',
};

function previewResult(proposals = [pier, courier, lorebook], extra = {}) {
    return {
        world_id: 'world-1',
        base_revision: 4,
        review_id: 'review-opaque',
        proposals,
        warnings: [],
        ...extra,
    };
}

async function previewWorld() {
    fireEvent.click(screen.getByRole('button', { name: 'Preview additions' }));
    await screen.findByRole('heading', { name: 'Review additions' });
}

beforeEach(() => {
    mockApi.post.mockReset();
});

describe('EnrichWorldModal', () => {
    it('waits for an explicit preview and uses the chosen focused card with AI enabled', async () => {
        mockApi.post.mockResolvedValueOnce(previewResult());
        renderModal({
            characters: [
                { id: 'char-1', name: 'Mira', has_card_evidence: true },
                { id: 'char-2', name: 'Tomas', has_card_evidence: true },
                { id: 'local', name: 'The grocer', has_card_evidence: false },
            ],
        });

        expect(mockApi.post).not.toHaveBeenCalled();
        expect(screen.getByText(/Provider charges may apply/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Preview additions' })).toBeDisabled();

        expect(screen.queryByRole('option', { name: 'The grocer' })).not.toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('Focused card'), { target: { value: 'char-2' } });
        fireEvent.click(screen.getByRole('button', { name: 'Preview additions' }));

        await screen.findByRole('heading', { name: 'Review additions' });
        expect(mockApi.post).toHaveBeenCalledWith(
            '/api/v2/worlds/world-1/re-enrich',
            { character_id: 'char-2', use_ai: true },
            { timeout: 300000 },
        );
    });

    it('uses the only source card rather than asking about every local', async () => {
        mockApi.post.mockResolvedValueOnce(previewResult());
        renderModal({ characters: [
            { id: 'local', name: 'The grocer', has_card_evidence: false },
            { id: 'char-2', name: 'Tomas', has_card_evidence: true },
        ] });
        await previewWorld();
        expect(mockApi.post).toHaveBeenCalledWith('/api/v2/worlds/world-1/re-enrich',
            { character_id: 'char-2', use_ai: true }, expect.anything());
    });

    it('previews a world without a card and omits the character id', async () => {
        mockApi.post.mockResolvedValueOnce(previewResult([], { warnings: ['No card source; used world material.'] }));
        renderModal();

        expect(screen.getByText(/world description and its existing members/)).toBeInTheDocument();
        expect(mockApi.post).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Preview additions' }));

        expect(await screen.findByText('No gaps found')).toBeInTheDocument();
        expect(screen.getByText('No card source; used world material.')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Apply selected/ })).not.toBeInTheDocument();
        expect(mockApi.post).toHaveBeenCalledWith(
            '/api/v2/worlds/world-1/re-enrich',
            { use_ai: true },
            { timeout: 300000 },
        );
    });

    it('names the affected opening and proposed place rather than exposing review tokens', async () => {
        const link = {
            op: 'fill', ref: 'repair', kind: 'scenario', id: 'opening', field: 'location_id',
            value: { $proposal_ref: pier.ref, name: pier.value.name }, requires: [pier.ref],
        };
        mockApi.post.mockResolvedValueOnce(previewResult([pier, link]));
        renderModal({ catalog: { scenarios: [{ id: 'opening', name: 'First meeting' }] } });
        await previewWorld();
        const choice = screen.getByRole('checkbox', { name: 'Select Opening: First meeting — Location' });
        expect(within(choice.closest('article')).getByText('North Pier')).toBeInTheDocument();
        expect(screen.queryByText(/place:opaque/)).not.toBeInTheDocument();
    });

    it('selects prerequisites and removes dependent additions when a prerequisite is deselected', async () => {
        const persona = {
            ref: 'persona:opaque-4',
            op: 'create',
            kind: 'persona',
            value: { name: 'Visitor' },
            requires: ['character:opaque-2'],
            reason: 'A playable identity for the added opening.',
        };
        const scenario = {
            ref: 'scenario:opaque-5',
            op: 'create',
            kind: 'scenario',
            value: { name: 'A quiet afternoon' },
            requires: [],
            reason: 'An independent opening proposal.',
        };
        mockApi.post.mockResolvedValueOnce(previewResult([pier, courier, persona, scenario]));
        renderModal();
        await previewWorld();

        const placeCheck = screen.getByRole('checkbox', { name: 'Select Place: North Pier' });
        const characterCheck = screen.getByRole('checkbox', { name: 'Select Character: Noor' });
        const personaCheck = screen.getByRole('checkbox', { name: 'Select Persona: Visitor' });
        const scenarioCheck = screen.getByRole('checkbox', { name: 'Select Opening: A quiet afternoon' });

        fireEvent.click(placeCheck);
        expect(placeCheck).not.toBeChecked();
        expect(characterCheck).not.toBeChecked();
        expect(personaCheck).not.toBeChecked();
        expect(scenarioCheck).toBeChecked();

        fireEvent.click(characterCheck);
        expect(placeCheck).toBeChecked();
        expect(characterCheck).toBeChecked();
        expect(personaCheck).not.toBeChecked();

        fireEvent.click(characterCheck);
        expect(placeCheck).toBeChecked();
        expect(characterCheck).not.toBeChecked();
        expect(personaCheck).not.toBeChecked();
    });

    it('applies only the reviewed subset unchanged and invalidates timeline readers', async () => {
        const result = { world_id: 'world-1', world_revision: 5, review_id: 'review-opaque', created: { location: ['loc-2'] }, filled: [] };
        mockApi.post
            .mockResolvedValueOnce(previewResult())
            .mockResolvedValueOnce(result);
        const onApplied = vi.fn();
        const { queryClient } = renderModal({ onApplied });
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        await previewWorld();

        fireEvent.click(screen.getByRole('checkbox', { name: 'Select Lorebook: Pier customs' }));
        fireEvent.click(screen.getByRole('button', { name: 'Apply selected (2)' }));

        await waitFor(() => expect(onApplied).toHaveBeenCalledWith(result));
        expect(mockApi.post).toHaveBeenNthCalledWith(
            2,
            '/api/v2/worlds/world-1/re-enrich/apply',
            {
                base_revision: 4,
                review_id: 'review-opaque',
                proposals: [pier, courier],
            },
        );
        const accepted = mockApi.post.mock.calls[1][1].proposals;
        expect(accepted[0]).toBe(pier);
        expect(accepted[1]).toBe(courier);
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'messages'] });
    });

    it('closes without applying when the review is cancelled', async () => {
        mockApi.post.mockResolvedValueOnce(previewResult());
        const onClose = vi.fn();
        renderModal({ onClose });
        await previewWorld();

        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

        expect(onClose).toHaveBeenCalledOnce();
        expect(mockApi.post).toHaveBeenCalledTimes(1);
        expect(mockApi.post.mock.calls[0][0]).toBe('/api/v2/worlds/world-1/re-enrich');
    });

    it('refreshes the preview after a stale revision conflict', async () => {
        const refreshed = previewResult([{ ...pier, value: { name: 'Harbor Steps', description: 'A new safe meeting place.' } }], {
            base_revision: 5,
            review_id: 'review-new',
        });
        const conflict = Object.assign(new Error('The world revision changed.'), {
            status: 409,
            data: { error: 'The world revision changed.', code: 'WORLD_CONFLICT', field: 'world_revision' },
        });
        mockApi.post
            .mockResolvedValueOnce(previewResult([pier]))
            .mockRejectedValueOnce(conflict)
            .mockResolvedValueOnce(refreshed);
        renderModal();
        await previewWorld();

        fireEvent.click(screen.getByRole('button', { name: 'Apply selected (1)' }));
        const staleAlert = await screen.findByRole('alert');
        expect(within(staleAlert).getByText('This preview is out of date')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Apply selected (1)' })).toBeDisabled();

        fireEvent.click(within(staleAlert).getByRole('button', { name: 'Refresh preview' }));
        expect(await screen.findByRole('checkbox', { name: 'Select Place: Harbor Steps' })).toBeChecked();
        expect(screen.queryByRole('checkbox', { name: 'Select Place: North Pier' })).not.toBeInTheDocument();
        expect(mockApi.post).toHaveBeenCalledTimes(3);
        expect(mockApi.post.mock.calls[2]).toEqual([
            '/api/v2/worlds/world-1/re-enrich',
            { use_ai: true },
            { timeout: 300000 },
        ]);
        expect(screen.getByRole('button', { name: 'Apply selected (1)' })).toBeEnabled();
    });
});
