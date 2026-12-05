import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ProviderCostDashboard from './ProviderCostDashboard';

const mockApi = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('../api/client', () => ({ api: mockApi }));

describe('ProviderCostDashboard', () => {
    let queryClient;

    beforeEach(() => {
        vi.clearAllMocks();
        queryClient = new QueryClient({
            defaultOptions: {
                queries: { retry: false },
            },
        });
    });

    it('renders the server-side per-provider aggregation from /stats/costs', async () => {
        mockApi.get.mockResolvedValueOnce({
            providers: [
                {
                    provider_id: 'fal-ai',
                    jobs: 1,
                    completed: 1,
                    failed: 0,
                    cost_cents: 150,
                    avg_duration_seconds: 10,
                },
            ],
            totals: { jobs: 1, completed: 1, failed: 0, cost_cents: 150 },
        });

        render(
            <MemoryRouter>
                <QueryClientProvider client={queryClient}>
                    <ProviderCostDashboard />
                </QueryClientProvider>
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByText('Provider Cost Dashboard')).toBeInTheDocument();
        });

        expect(screen.getAllByText('fal-ai').length).toBeGreaterThan(0);
        expect(screen.getAllByText('$1.50').length).toBeGreaterThan(0);
    });

    it('renders the aggregation for another provider shape', async () => {
        mockApi.get.mockResolvedValueOnce({
            providers: [
                {
                    provider_id: 'runware',
                    jobs: 1,
                    completed: 1,
                    failed: 0,
                    cost_cents: 200,
                    avg_duration_seconds: 5,
                },
            ],
            totals: { jobs: 1, completed: 1, failed: 0, cost_cents: 200 },
        });

        render(
            <MemoryRouter>
                <QueryClientProvider client={queryClient}>
                    <ProviderCostDashboard />
                </QueryClientProvider>
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByText('Provider Cost Dashboard')).toBeInTheDocument();
        });

        expect(screen.getAllByText('runware').length).toBeGreaterThan(0);
        expect(screen.getAllByText('$2.00').length).toBeGreaterThan(0);
    });

    it('renders empty state when there are no jobs', async () => {
        mockApi.get.mockResolvedValueOnce({ providers: [], totals: { jobs: 0, completed: 0, failed: 0, cost_cents: 0 } });

        render(
            <MemoryRouter>
                <QueryClientProvider client={queryClient}>
                    <ProviderCostDashboard />
                </QueryClientProvider>
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByText('No cost data yet')).toBeInTheDocument();
        });
    });
});
