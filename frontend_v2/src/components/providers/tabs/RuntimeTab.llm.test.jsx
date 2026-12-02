import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// The page's own imports must all be present in the mock: a missing export is
// `undefined` at import time and breaks the handler, not the assertion.
const testProvider = vi.fn();
vi.mock('../../../hooks/useLLMProviderStatus', () => ({
    useLLMProviderTest: () => ({ mutateAsync: testProvider, isPending: false }),
}));

vi.mock('../../../api', () => ({
    providersApi: {
        getLogs: vi.fn().mockResolvedValue({ jobs: [] }),
        getDiscoveredModels: vi.fn().mockResolvedValue({ models: [] }),
        testProvider: vi.fn(),
        freeVram: vi.fn(),
        refreshVram: vi.fn(),
    },
}));

vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }));
vi.mock('recharts', () => ({
    LineChart: () => null,
    Line: () => null,
    ResponsiveContainer: () => null,
    XAxis: () => null,
    YAxis: () => null,
    Tooltip: () => null,
    CartesianGrid: () => null,
}));

import RuntimeTab from './RuntimeTab';

function renderTab(provider) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <RuntimeTab
                runtime={{ mode: 'in_process', connected: true }}
                runtimeStatus="running"
                provider={provider}
                capabilities={{}}
                loading={false}
                onSetup={vi.fn()}
                onDeploy={vi.fn()}
                jobsAssigned={0}
                providerFailures={0}
            />
        </QueryClientProvider>,
    );
}

const llmProvider = { id: 'llm-1', worker_type: 'llm', type: 'modal_llm' };
const imageProvider = { id: 'img-1', worker_type: 'image', type: 'modal' };

describe('RuntimeTab LLM test panel', () => {
    beforeEach(() => {
        testProvider.mockReset();
    });

    it('renders the LLM test panel for an LLM provider', () => {
        renderTab(llmProvider);
        expect(screen.getByRole('button', { name: /test connection/i })).toBeTruthy();
    });

    it('does not render the LLM panel for an image provider', () => {
        renderTab(imageProvider);
        // The image branch still has the generic ping button, so assert on the
        // LLM panel's own marker instead of the shared label.
        expect(screen.queryByText(/Available Models/i)).toBeNull();
    });

    it('shows the models the worker returned', async () => {
        testProvider.mockResolvedValue({ healthy: true, models: ['rp', 'util'] });
        renderTab(llmProvider);
        fireEvent.click(screen.getByRole('button', { name: /test connection/i }));
        await waitFor(() => expect(screen.getByText('rp')).toBeTruthy());
        expect(screen.getByText('util')).toBeTruthy();
    });

    it('reports an unhealthy answer instead of an empty model list', async () => {
        testProvider.mockResolvedValue({ healthy: false, models: [], error: 'no route' });
        renderTab(llmProvider);
        fireEvent.click(screen.getByRole('button', { name: /test connection/i }));
        await waitFor(() => expect(screen.getAllByText(/no route/).length).toBeGreaterThan(0));
    });
});