import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import WorldMap from './WorldMap';
import { api } from '../api/client';

const mockMutateAsync = vi.fn();
const mockRefetch = vi.fn();
const mockInvalidateAggregates = vi.hoisted(() => vi.fn());
const mockInvalidateLocationReaders = vi.hoisted(() => vi.fn());

vi.mock('../hooks/useWorldVaultResource', () => ({
    invalidateVaultAggregates: mockInvalidateAggregates,
}));

vi.mock('../hooks/useLocations', () => ({
    useLocations: () => ({
        data: [
            {
                id: 'loc-1',
                name: 'The Citadel',
                description: 'Ancient fortress',
                map_x: 0.5,
                map_y: 0.5,
                world_id: 'world-1',
            },
        ],
        isLoading: false,
        isError: false,
        refetch: mockRefetch,
    }),
    useUpdateLocation: () => ({
        mutateAsync: mockMutateAsync,
    }),
    // The map's raw create/delete share this with the `useLocations` hooks: a
    // location delete nulls `chat.location_id` and scrubs `story.location_ids`,
    // so the chat and story readers move too.
    invalidateLocationReaders: mockInvalidateLocationReaders,
}));

vi.mock('../hooks/useWorlds', () => ({
    useWorlds: () => ({
        data: [{ id: 'world-1', name: 'Fantasy Realm' }],
        isLoading: false,
        isError: false,
    }),
}));

vi.mock('../api/client', () => ({
    api: { post: vi.fn(), delete: vi.fn() },
}));

// WorldMap invalidates vault aggregates through React Query, so it needs a client.
function renderMap() {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <WorldMap worldId="world-1" />
        </QueryClientProvider>
    );
}

describe('WorldMap', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders the map and existing location pins', () => {
        renderMap();
        expect(screen.getByText('The Citadel')).toBeInTheDocument();
    });

    it('opens location editor on svg click with normalized coordinates', () => {
        const { container } = renderMap();
        const mapSvg = container.querySelector('svg[width="1200"]');

        vi.spyOn(mapSvg, 'getBoundingClientRect').mockReturnValue({
            left: 100,
            top: 50,
            width: 1200,
            height: 800,
        });

        // Click in the middle of the SVG: clientX = 700 (left 100 + 600px = halfway across 1200)
        // clientY = 450 (top 50 + 400px = halfway down 800)
        fireEvent.click(mapSvg, {
            clientX: 700,
            clientY: 450,
        });

        expect(screen.getByText('New Location')).toBeInTheDocument();
        const inputs = screen.getAllByRole('spinbutton');
        // map_x should be 0.5 and map_y should be 0.5
        expect(Number(inputs[0].value)).toBeCloseTo(0.5);
        expect(Number(inputs[1].value)).toBeCloseTo(0.5);
    });

    it('updates position correctly on pin drag end without double-untransform', async () => {
        const { container } = renderMap();
        const mapSvg = container.querySelector('svg[width="1200"]');
        vi.spyOn(mapSvg, 'getBoundingClientRect').mockReturnValue({
            left: 0,
            top: 0,
            width: 1200,
            height: 800,
        });

        const pinGroup = screen.getByText('The Citadel').closest('g');

        // Start drag
        fireEvent.mouseDown(pinGroup);

        // End drag at 900px, 600px -> normalized: 900/1200 = 0.75, 600/800 = 0.75
        fireEvent.mouseUp(pinGroup, {
            clientX: 900,
            clientY: 600,
        });

        expect(mockMutateAsync).toHaveBeenCalledWith(
            expect.objectContaining({
                id: 'loc-1',
                map_x: 0.75,
                map_y: 0.75,
            })
        );
    });

    it('invalidates the vault aggregates after creating a location', async () => {
        api.post.mockResolvedValueOnce({ id: 'loc-2' });
        const { container } = renderMap();

        const mapSvg = container.querySelector('svg[width="1200"]');
        vi.spyOn(mapSvg, 'getBoundingClientRect').mockReturnValue({
            left: 0, top: 0, width: 1200, height: 800,
        });
        fireEvent.click(mapSvg, { clientX: 300, clientY: 300 });

        const nameInput = screen.getByPlaceholderText('e.g. The Arcanium');
        fireEvent.change(nameInput, { target: { value: 'The Docks' } });
        fireEvent.click(screen.getByText('Add to Map'));

        await waitFor(() => expect(api.post).toHaveBeenCalledWith(
            '/api/v2/locations',
            expect.objectContaining({ name: 'The Docks' }),
        ));
        // The raw client call skipped the aggregate invalidation the
        // useLocations hooks perform; the World Vault counts stayed stale.
        expect(mockInvalidateAggregates).toHaveBeenCalled();
        expect(mockInvalidateLocationReaders).toHaveBeenCalled();
    });
});
