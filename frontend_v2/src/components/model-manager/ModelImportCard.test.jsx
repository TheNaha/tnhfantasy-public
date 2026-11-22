import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ModelImportCard from './ModelImportCard';
import { api } from '../../api';

vi.mock('../../api', () => ({
    api: {
        post: vi.fn(),
    },
}));

vi.mock('../../hooks/useCivitaiSearch', () => ({
    useCheckInstalledVersions: () => ({ data: [1001] }), // 1001 is installed, 1002 & 1003 are not
    installedVersionsKey: (civitaiModelId) => ['model', 'installed', civitaiModelId],
}));

// The card invalidates model caches through React Query, so it needs a client.
function renderCard(props) {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const utils = render(
        <QueryClientProvider client={queryClient}>
            <ModelImportCard {...props} />
        </QueryClientProvider>
    );
    return { ...utils, queryClient };
}

describe('ModelImportCard multi-version import', () => {
    const mockModel = {
        id: 9999,
        name: 'Lazy Embeddings Pack',
        type: 'TextualInversion',
        modelVersions: [
            {
                id: 1001,
                name: 'lazypos',
                baseModel: 'Illustrious',
                files: [{ primary: true, sizeKB: 200 }],
                images: [],
            },
            {
                id: 1002,
                name: 'lazyneg',
                baseModel: 'Illustrious',
                files: [{ primary: true, sizeKB: 200 }],
                images: [],
            },
            {
                id: 1003,
                name: 'lazyhand',
                baseModel: 'Illustrious',
                files: [{ primary: true, sizeKB: 200 }],
                images: [],
            },
        ],
    };

    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders version selector chips and highlights installed status', () => {
        renderCard({ model: mockModel, onCancel: vi.fn() });

        expect(screen.getByText('Lazy Embeddings Pack')).toBeInTheDocument();
        // Check chips
        expect(screen.getByText('lazypos')).toBeInTheDocument();
        expect(screen.getByText('lazyneg')).toBeInTheDocument();
        expect(screen.getByText('lazyhand')).toBeInTheDocument();
        // Since 1001 is installed and selected by default, main button shows installed
        expect(screen.getByText('lazypos Installed')).toBeInTheDocument();
        // Shows Install All button with 2 uninstalled versions
        expect(screen.getByText('Install All (2 new)')).toBeInTheDocument();
    });

    it('installs all uninstalled versions when clicking Install All', async () => {
        api.post.mockResolvedValueOnce({ success: true });
        const onCancel = vi.fn();
        renderCard({ model: mockModel, onCancel });

        const installAllBtn = screen.getByText('Install All (2 new)');
        fireEvent.click(installAllBtn);

        expect(api.post).toHaveBeenCalledWith('/api/v2/models/', {
            civitai_data: mockModel,
            selected_versions: [
                { version_id: 1002, is_default: false },
                { version_id: 1003, is_default: false },
            ],
        });
    });

    it('invalidates the model caches after a successful install', async () => {
        api.post.mockResolvedValueOnce({ success: true });
        const { queryClient } = renderCard({ model: mockModel, onCancel: vi.fn() });
        const invalidate = vi.fn();
        queryClient.invalidateQueries = invalidate;

        fireEvent.click(screen.getByText('Install All (2 new)'));

        // The card used to close with nothing invalidated, leaving the installed
        // list and the generator pickers on the pre-install catalogue.
        await waitFor(() => expect(invalidate).toHaveBeenCalled());
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['models'] });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['model-directory'] });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['model', 'installed', mockModel.id] });
    });
});
