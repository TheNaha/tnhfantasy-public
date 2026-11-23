/**
 * ImageToStory — the story is created synchronously; the opening is a job.
 *
 * Two defects used to make this page a no-op: the route 400'd on every call
 * (wrong `build_llm_workflow` kwargs) and never created a Story, so
 * `setStoryId(undefined)` left the "Open Story" panel permanently unreachable.
 * The route is fixed; this pins the page half — that a created story is
 * navigable, and that a failed opening does not lose the story.
 */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import ImageToStory from './ImageToStory';

const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('react-hot-toast', () => ({ default: mockToast }));

const postMock = vi.hoisted(() => vi.fn());
const getMock = vi.hoisted(() => vi.fn());
const putMock = vi.hoisted(() => vi.fn());
vi.mock('../api/client', () => ({
    api: { post: postMock, get: getMock, put: putMock },
    default: { post: postMock, get: getMock, put: putMock },
}));

const jobResult = vi.hoisted(() => ({ text: '' }));
const mockInvalidateAggregates = vi.hoisted(() => vi.fn());
vi.mock('../hooks/useLLMJobResult', () => ({
    awaitJobText: vi.fn(async () => ({ jobId: 'job-1', text: jobResult.text })),
}));
vi.mock('../hooks/useWorldVaultResource', () => ({
    invalidateVaultAggregates: mockInvalidateAggregates,
}));

function renderPage() {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <ImageToStory />
            </MemoryRouter>
        </QueryClientProvider>
    );
}

const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

function uploadAndSubmit() {
    const input = document.querySelector('input[type="file"]');
    fireEvent.change(input, {
        target: { files: [new File([PNG], 'seed.png', { type: 'image/png' })] },
    });
    fireEvent.click(screen.getByRole('button', { name: /Generate Story from Image/i }));
}

describe('ImageToStory page', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        jobResult.text = 'The harbour was empty when the bell rang.';
        postMock.mockResolvedValue({
            data: { job_id: 'job-1', story_id: 'story-1', status: 'queued' },
        });
        getMock.mockResolvedValue({ data: [{ id: 'chapter-1', content: 'Prose from the backend.' }] });
        putMock.mockResolvedValue({ data: {} });
    });

    it('makes the created story reachable', async () => {
        renderPage();
        uploadAndSubmit();

        // The panel only renders when `storyId` is set, which is what the old
        // `onSuccess` never got — so this is the assertion that was missing.
        await waitFor(() =>
            expect(screen.getByRole('button', { name: /Open Story/i })).toBeTruthy()
        );
        // The story and its chapter feed the timeline and the dashboard counts,
        // which only the vault-aggregate invalidation reaches.
        expect(mockInvalidateAggregates).toHaveBeenCalled();
    });

    it('re-reads the chapters through the cache, without writing them', async () => {
        // The backend's completion handler owns the prose. The page used to PUT
        // the job text as `content`, which is an overwrite — it replaced whatever
        // the handler had written, and only worked while both agreed on the text.
        // Now it invalidates the chapter query and lets React Query re-read.
        const queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
        });
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ImageToStory />
                </MemoryRouter>
            </QueryClientProvider>
        );
        uploadAndSubmit();

        await waitFor(() =>
            expect(invalidate).toHaveBeenCalledWith({
                queryKey: ['world_vault', 'stories', 'story-1', 'chapters'],
            })
        );
        expect(putMock).not.toHaveBeenCalled();
        expect(postMock).toHaveBeenCalledTimes(1);
    });

    it('keeps the story when the opening fails', async () => {
        const { awaitJobText } = await import('../hooks/useLLMJobResult');
        awaitJobText.mockRejectedValueOnce(new Error('LLM job failed'));

        renderPage();
        uploadAndSubmit();

        await waitFor(() =>
            expect(mockToast.error).toHaveBeenCalledWith(
                expect.stringContaining('the opening was not written'),
                expect.anything()
            )
        );
        // The story still exists and is still openable.
        await waitFor(() =>
            expect(screen.getByRole('button', { name: /Open Story/i })).toBeTruthy()
        );
    });

    it('does not create a story for an unreadable file', async () => {
        renderPage();
        const input = document.querySelector('input[type="file"]');
        fireEvent.change(input, {
            target: { files: [new File(['not an image'], 'notes.txt', { type: 'text/plain' })] },
        });
        expect(mockToast.error).toHaveBeenCalledWith('Please select an image file');
        expect(postMock).not.toHaveBeenCalled();
    });
});
