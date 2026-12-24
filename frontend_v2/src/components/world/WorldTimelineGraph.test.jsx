import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import WorldTimelineGraph from './WorldTimelineGraph';

const mockTimelineGraph = vi.hoisted(() => vi.fn());
vi.mock('../../hooks/useWorlds', () => ({ useWorldTimelineGraph: mockTimelineGraph }));
vi.mock('../../hooks/useTimeline', () => ({ invalidateTimelineReaders: vi.fn() }));
vi.mock('./TimelineMergeModal', () => ({ default: () => null }));

function PathProbe() {
    const { pathname, search } = useLocation();
    return <div data-testid="route">{pathname}{search}</div>;
}

function renderGraph() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter initialEntries={['/worlds/world-1']}>
                <WorldTimelineGraph worldId="world-1" />
                <PathProbe />
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

beforeEach(() => {
    vi.clearAllMocks();
    mockTimelineGraph.mockReturnValue({
        data: {
            calendar: { hours_per_day: 24, minutes_per_hour: 60, phases: [] },
            timelines: [{
                id: 'timeline-1',
                kind: 'story',
                name: 'A Lived Story',
                story_id: 'story-1',
                commits: [{ id: 'commit-1', seq: 0, kind: 'system', is_head: true }],
                commit_count: 1,
                head_commit_id: 'commit-1',
            }],
            edges: [],
        },
        isLoading: false,
        isError: false,
        refetch: vi.fn(),
    });
});

describe('WorldTimelineGraph owner routing', () => {
    it('opens a lane through the Story owner path, not a dashboard selector URL', () => {
        renderGraph();
        fireEvent.click(screen.getByTitle('Open A Lived Story'));
        expect(screen.getByTestId('route')).toHaveTextContent('/story/story-1');
        expect(screen.getByTestId('route')).not.toHaveTextContent('storyId=');
    });
});
