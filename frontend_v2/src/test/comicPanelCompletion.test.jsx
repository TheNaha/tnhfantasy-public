/**
 * A comic panel is gallery art, not a user-facing generation.
 *
 * `submit_image_job`-style panel jobs ride `task_type: "image"`, so the
 * realtime handler treated each one as a job the user started: the gallery
 * refresh is right (the panels are real assets) but "Image generated!" fired
 * once per panel — eight toasts for one export, whose own completion is
 * announced by its own job.
 *
 * The export itself (`source: "comic_export"`) already skipped both the refresh
 * and the toast; the panel kind is the one that was missed.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, act } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const handlers = new Map();

vi.mock('../api/websocket', () => ({
    EventTypes: {
        JOB_CREATED: 'job.created',
        JOB_PROGRESS: 'job.progress',
        JOB_UPDATED: 'job.updated',
        JOB_POST_PROCESSING: 'job.post_processing',
        JOB_COMPLETED: 'job.completed',
        JOB_FAILED: 'job.failed',
        JOB_CANCELLED: 'job.cancelled',
    },
    connect: vi.fn(() => Promise.resolve()),
    subscribe: vi.fn(() => Promise.resolve()),
    unsubscribe: vi.fn(),
    on: vi.fn((event, cb) => {
        handlers.set(event, cb);
        return () => handlers.delete(event);
    }),
    getConnectionStatus: () => true,
    requestReplay: vi.fn(async () => []),
    dispatchReplayEvents: vi.fn(),
}));

vi.mock('react-hot-toast', () => ({
    default: { success: vi.fn(), error: vi.fn(), dismiss: vi.fn() },
}));

const settingsState = vi.hoisted(() => ({
    settings: { gallery: { autoRefreshOnJobComplete: true } },
}));

vi.mock('../store/settingsStore', () => {
    const store = (selector) => selector(settingsState);
    store.getState = () => settingsState;
    return { default: store };
});

const refetchNewestGalleryPage = vi.fn();
const invalidateGalleryAggregates = vi.fn();
vi.mock('../hooks/useGallery', () => ({
    refetchNewestGalleryPage: (...args) => refetchNewestGalleryPage(...args),
    invalidateGalleryAggregates: (...args) => invalidateGalleryAggregates(...args),
}));

const { default: toast } = await import('react-hot-toast');
const { useJobsRealtime } = await import('../hooks/useJobsRealtime');
const { useQuery } = await import('@tanstack/react-query');

let queryClient;

function wrapper({ children }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}

function mountWithGallery() {
    renderHook(() => useJobsRealtime(), { wrapper });
    // The gallery refresh is gated on a mounted `['gallery']` observer.
    renderHook(
        () =>
            useQuery({
                queryKey: ['gallery'],
                queryFn: async () => ({ items: [] }),
                enabled: false,
            }),
        { wrapper }
    );
}

async function completeImageJob(metadata) {
    // Awaited (2026-12-10 F-35): the termination handler is async since it
    // awaits cancelQueries before patching — assertions must run after it.
    await act(async () => {
        await handlers.get('job.completed')({
            data: { job: { id: 'job-1', task_type: 'image', metadata } },
            sequence_number: 1,
        });
    });
}

beforeEach(() => {
    settingsState.settings.gallery.autoRefreshOnJobComplete = true;
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    handlers.clear();
    refetchNewestGalleryPage.mockClear();
    invalidateGalleryAggregates.mockClear();
    toast.success.mockClear();
});

describe('comic panel completion', () => {
    it('refreshes the gallery but does not announce the image', async () => {
        mountWithGallery();

        await completeImageJob({ source: 'comic_panel' });

        expect(refetchNewestGalleryPage).toHaveBeenCalled();
        expect(toast.success).not.toHaveBeenCalled();
    });

    it('still announces an ordinary image job', async () => {
        mountWithGallery();

        await completeImageJob({ prompt: 'a knight' });

        expect(toast.success).toHaveBeenCalled();
    });

    it('still announces the completion when the gallery auto-refresh is off', async () => {
        settingsState.settings.gallery.autoRefreshOnJobComplete = false;
        mountWithGallery();

        await completeImageJob({ prompt: 'a knight' });

        expect(refetchNewestGalleryPage).not.toHaveBeenCalled();
        // The setting governs the grid, not the notification. The handler used
        // to `return` here, so the job disappeared with no toast anywhere.
        expect(toast.success).toHaveBeenCalled();
    });

    it('does not refresh for the export job itself', async () => {
        mountWithGallery();

        await completeImageJob({ source: 'comic_export' });

        expect(refetchNewestGalleryPage).not.toHaveBeenCalled();
        expect(toast.success).not.toHaveBeenCalled();
    });
});


describe('expression generation completion', () => {
    it('invalidates the character readers so the new expression appears', async () => {
        mountWithGallery();
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

        await act(async () => {
            await handlers.get('job.completed')({
                data: {
                    job: {
                        id: 'expr-1',
                        task_type: 'image',
                        metadata: {
                            source: 'character_expression_generate',
                            character_id: 'char-1',
                            emotion: 'happy',
                        },
                    },
                },
                sequence_number: 2,
            });
        });

        const keys = invalidate.mock.calls
            .map(([arg]) => arg?.queryKey)
            .filter(Boolean);
        expect(keys).toContainEqual(['world_vault', 'characters']);
        // The modal already toasted on enqueue; one job per emotion must not
        // add an "Image generated!" toast each.
        expect(toast.success).not.toHaveBeenCalled();
    });
});
