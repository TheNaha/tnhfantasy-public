/**
 * BatchStory — one premise in, N chapter variants out.
 *
 * The route returns a job id, not the prose, and it always did: the page's old
 * `onSuccess` read a `data.variants` field the backend never sent, so a click
 * generated nothing visible. This file pins the two halves that now work —
 * the reply is awaited and split on the `### VARIANT N` delimiter the prompt
 * asks for, and a reply with no delimiter still yields the one variant.
 */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import BatchStory from './BatchStory';

const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock('react-hot-toast', () => ({ default: mockToast }));

// `awaitJobText` polls `['jobs', jobId]` and/or waits for the websocket. Pin it
// to the reply the backend would have produced, so the test is about the split
// rather than about the transport.
const jobResult = vi.hoisted(() => ({ text: '' }));
vi.mock('../hooks/useLLMJobResult', () => ({
    awaitJobText: vi.fn(async () => ({ jobId: 'job-1', text: jobResult.text })),
}));

// The page's own posts go through the client; the job submit is what the page
// needs answered with a job id.
const postMock = vi.hoisted(() => vi.fn());

vi.mock('../api/client', () => ({
    api: { post: postMock },
    default: { post: postMock },
}));

function renderPage() {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <BatchStory />
            </MemoryRouter>
        </QueryClientProvider>
    );
}

async function generate() {
    fireEvent.change(screen.getByLabelText(/Story Premise/i), {
        target: { value: 'A knight meets a dragon that will not fight.' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Generate Variants/i }));
}

const THREE_VARIANTS = [
    '### VARIANT 1',
    'The dragon set down its sword.',
    '',
    '### VARIANT 2',
    'Nobody had told the kingdom the war was over.',
    '',
    '### VARIANT 3',
    'It began, as these things do, with a clerical error.',
].join('\n');

describe('BatchStory page', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        jobResult.text = THREE_VARIANTS;
        postMock.mockResolvedValue({
            data: { job_id: 'job-1', status: 'queued', count: 3 },
        });
    });

    it('awaits the job and renders one card per delimited variant', async () => {
        renderPage();
        await generate();

        await waitFor(() =>
            expect(screen.getByText(/Generated Variants \(3\)/i)).toBeTruthy()
        );
        expect(postMock).toHaveBeenCalledWith(
            '/api/v2/stories/batch-generate',
            expect.objectContaining({ count: 3 })
        );
        // The prose, not the delimiter line, is what the card shows.
        expect(screen.getByText(/The dragon set down its sword/)).toBeTruthy();
        expect(screen.getByText(/clerical error/)).toBeTruthy();
        expect(mockToast.success).toHaveBeenCalledWith(
            'Generated 3 chapter variants',
            expect.anything()
        );
    });

    it('shows one variant when the model ignored the delimiter', async () => {
        jobResult.text = '  The kingdom woke to a dragon on the green.  ';
        renderPage();
        await generate();

        await waitFor(() =>
            expect(screen.getByText(/Generated Variants \(1\)/i)).toBeTruthy()
        );
        expect(screen.getByText(/dragon on the green/)).toBeTruthy();
    });

    it('reports an empty reply instead of rendering an empty grid', async () => {
        jobResult.text = '';
        renderPage();
        await generate();

        await waitFor(() =>
            expect(mockToast.error).toHaveBeenCalledWith(
                'Failed to generate variants: The model returned no variants. Try again.',
                expect.anything()
            )
        );
        expect(screen.queryByText(/Generated Variants/i)).toBeNull();
    });

    it('reports a rejected job rather than silently doing nothing', async () => {
        postMock.mockResolvedValue({ data: { job_id: 'job-1', count: 2 } });
        jobResult.text = '';
        // A job that failed: the shared helper rejects.
        const { awaitJobText } = await import('../hooks/useLLMJobResult');
        awaitJobText.mockRejectedValueOnce(new Error('LLM job failed'));

        renderPage();
        await generate();

        await waitFor(() =>
            expect(mockToast.error).toHaveBeenCalledWith(
                'Failed to generate variants: LLM job failed',
                expect.anything()
            )
        );
    });
});