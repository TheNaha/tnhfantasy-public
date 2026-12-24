import React from 'react';
import { act, cleanup, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const wsMock = vi.hoisted(() => {
    const handlers = new Map();
    return {
        handlers,
        subscribe: vi.fn((event, callback) => {
            if (!handlers.has(event)) handlers.set(event, new Set());
            handlers.get(event).add(callback);
            return () => handlers.get(event)?.delete(callback);
        }),
        emit(event, payload) {
            for (const cb of handlers.get(event) || []) cb(payload);
        },
    };
});

const toastMock = vi.hoisted(() => {
    const fn = vi.fn(() => undefined);
    fn.success = vi.fn();
    fn.error = vi.fn();
    fn.loading = vi.fn();
    return fn;
});

vi.mock('../api/websocket', () => ({
    useWebSocket: () => ({ subscribe: wsMock.subscribe }),
    EventTypes: {
        JOB_PROGRESS: 'job.progress',
        JOB_COMPLETED: 'job.completed',
        JOB_FAILED: 'job.failed',
        JOB_CANCELLED: 'job.cancelled',
        JOB_CREATED: 'job.created',
        JOB_UPDATED: 'job.updated',
        JOB_POST_PROCESSING: 'job.post_processing',
    },
}));

vi.mock('react-hot-toast', () => ({ default: toastMock }));

import toast from 'react-hot-toast';
import { useChatStreaming } from './useChatStreaming';
import { setStreamingJob } from './useStreamingJobs';

function createQueryClient() {
    // `gcTime: Infinity`: the watchdog tests advance a fake clock by 300s, which
    // is exactly the default gcTime — an untouched streaming entry would be
    // collected and read as "cleared by the watchdog".
    return new QueryClient({
        defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
}

function createWrapper(qc) {
    return ({ children }) =>
        React.createElement(QueryClientProvider, { client: qc }, children);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function renderChatStreaming(qc, overrides = {}) {
    const setMessage = vi.fn();
    const setSuggestJobId = vi.fn();
    const setSceneJobId = vi.fn();
    const setIsGeneratingScene = vi.fn();
    const suggestJobIdRef = { current: null };
    const sceneJobIdRef = { current: null };
    const options = { ...overrides };

    const hook = renderHook(
        () =>
            useChatStreaming({
                activeChatId: 'chat-1',
                suggestJobIdRef,
                setMessage,
                setSuggestJobId,
                sceneJobIdRef,
                setSceneJobId,
                setIsGeneratingScene,
                ...options,
            }),
        { wrapper: createWrapper(qc) }
    );

    return {
        hook,
        rerender: (nextOptions) => {
            Object.assign(options, nextOptions);
            hook.rerender();
        },
        setMessage,
        setSuggestJobId,
        setSceneJobId,
        setIsGeneratingScene,
        suggestJobIdRef,
        sceneJobIdRef,
    };
}

describe('useChatStreaming', () => {
    beforeEach(() => {
        cleanup();
        vi.clearAllMocks();
        wsMock.handlers.clear();
    });

    afterEach(() => cleanup());

    it('streams progress text into the streaming-job cache for chat jobs', async () => {
        const qc = createQueryClient();
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.progress', {
                data: {
                    job: {
                        id: 'job-1',
                        task_type: 'llm',
                        // The backend's own status. The LLM path used to
                        // hand-build this payload with a status of
                        // "evaluating_prompt"/"generating" - spellings
                        // `JobStatus` does not have - and the streaming store
                        // invented a third one ("running") for when the
                        // payload had none. There is one vocabulary now.
                        status: 'connected',
                        text: 'Once upon',
                        metadata_: { chat_id: 'chat-1', workspace: 'chat' },
                    },
                },
            });
            await sleep(150); // flush the 100ms throttle
        });

        expect(qc.getQueryData(['streaming', 'job-1'])).toEqual({
            text: 'Once upon',
            status: 'connected',
            chatId: 'chat-1',
            type: 'chat',
            taskType: 'llm',
            progress: null,
            phase: 'generating',
            tokenCount: 0,
            speedTps: null,
            elapsedSeconds: null,
            model: null,
            providerId: null,
            contextTrace: null,
            directorDecision: null,
            continuationOfJobId: null,
        });
    });

    it('clears partial text when a fallback restarts the turn', async () => {
        const qc = createQueryClient();
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.progress', {
                data: {
                    job: {
                        id: 'job-fb',
                        task_type: 'llm',
                        status: 'connected',
                        text: 'partial from provider A',
                        metadata_: { chat_id: 'chat-1', workspace: 'chat' },
                    },
                },
            });
            await sleep(150);
        });
        expect(qc.getQueryData(['streaming', 'job-fb']).text).toBe('partial from provider A');

        await act(async () => {
            wsMock.emit('job.progress', {
                data: {
                    job: {
                        id: 'job-fb',
                        task_type: 'llm',
                        status: 'connected',
                        phase: 'stream_reset',
                        text: '',
                        provider_id: 'provider-b',
                        model: 'backup-model',
                        metadata_: { chat_id: 'chat-1', workspace: 'chat' },
                    },
                },
            });
            await sleep(150);
        });

        const state = qc.getQueryData(['streaming', 'job-fb']);
        expect(state.text).toBe('');
        expect(state.phase).toBe('evaluating_prompt');
        expect(state.providerId).toBe('provider-b');
        expect(state.model).toBe('backup-model');
    });

    it('carries the continuation parent job id into the streaming payload', async () => {
        const qc = createQueryClient();
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.progress', {
                data: {
                    job: {
                        id: 'job-cont',
                        task_type: 'llm',
                        text: 'and then the door opened',
                        metadata_: {
                            chat_id: 'chat-1',
                            workspace: 'chat',
                            continuation_of_job_id: 'job-parent',
                        },
                    },
                },
            });
            await sleep(150); // flush the 100ms throttle
        });

        expect(qc.getQueryData(['streaming', 'job-cont']).continuationOfJobId).toBe('job-parent');
    });

    it('routes suggestion job progress straight to setMessage', async () => {
        const qc = createQueryClient();
        const { suggestJobIdRef, setMessage } = renderChatStreaming(qc);
        suggestJobIdRef.current = 'job-sug';

        await act(async () => {
            wsMock.emit('job.progress', {
                data: { job: { id: 'job-sug', text: 'suggested reply' } },
            });
            await sleep(150); // flush the 100ms throttle
        });

        expect(setMessage).toHaveBeenCalledWith('suggested reply');
        expect(qc.getQueryData(['streaming', 'job-sug'])).toBeUndefined();
    });

    it('clears a completed image stream and invalidates only its owner image readers', async () => {
        const qc = createQueryClient();
        const invalidate = vi.spyOn(qc, 'invalidateQueries');
        const playMessagesKey = ['world_vault', 'messages', 'chat-1', 100, 0, 'active', '', 'asc', 'play'];
        qc.setQueryData(playMessagesKey, [{ id: 'message-1' }]);
        setStreamingJob(qc, 'job-img', { text: 'x', chatId: 'chat-1' });
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.completed', {
                data: {
                    job: {
                        id: 'job-img',
                        task_type: 'image',
                        outputs: [{ content: 'out.png' }],
                        metadata_: { chat_id: 'chat-1', image_context: true },
                    },
                },
            });
        });

        expect(qc.getQueryData(['streaming', 'job-img'])).toBeUndefined();
        expect(qc.getQueryData(['streaming', 'active', 'chat-1'])).toEqual([]);
        expect(qc.getQueryState(playMessagesKey).isInvalidated).toBe(false);
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats', 'chat-1'], exact: true });
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['world_vault', 'chats', 'chat-1', 'images'], exact: true });
        expect(toast.success).toHaveBeenCalledWith('Image generated!', { icon: '🖼️' });
    });

    it('clears a seeded stream when JOB_UPDATED reports a terminal status', async () => {
        const qc = createQueryClient();
        const { hook } = renderChatStreaming(qc);
        const { armStallTimer } = hook.result.current;

        setStreamingJob(qc, 'job-updated', { text: '', status: 'sent-to-provider', chatId: 'chat-1' });
        armStallTimer('job-updated');

        await act(async () => {
            wsMock.emit('job.updated', {
                data: { job: { id: 'job-updated', status: 'failed', metadata_: { chat_id: 'chat-1' } } },
            });
        });

        expect(qc.getQueryData(['streaming', 'job-updated'])).toBeUndefined();
        expect(qc.getQueryData(['streaming', 'active', 'chat-1'])).toEqual([]);
    });

    it('resolves chatId from the cached stream and invalidates only its Play thread', async () => {
        const qc = createQueryClient();
        const playKey = ['world_vault', 'messages', 'chat-1', 100, 0, 'active', '', 'asc', 'play'];
        const directorKey = ['world_vault', 'messages', 'chat-1', 100, 0, 'active', '', 'asc', 'director'];
        qc.setQueryData(playKey, [{ id: 'play-message' }]);
        qc.setQueryData(directorKey, [{ id: 'director-message' }]);
        setStreamingJob(qc, 'job-1', { text: 'x', chatId: 'chat-1' });
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.completed', {
                data: { job: { id: 'job-1', task_type: 'llm', outputs: [] } },
            });
        });

        expect(qc.getQueryState(playKey).isInvalidated).toBe(true);
        expect(qc.getQueryState(directorKey).isInvalidated).toBe(false);
    });

    it('hides a running cutaway when returning from Director to Play without hiding visible work', async () => {
        const qc = createQueryClient();
        const { rerender, setMessage } = renderChatStreaming(qc, { view: 'director', timelineId: 'timeline-1', worldId: 'world-1' });
        const origin = { timeline_id: 'timeline-1', branch_id: 'main', play_version: 3 };
        const playMessagesKey = ['world_vault', 'messages', 'chat-1', 100, 0, 'main', '', 'asc', 'play'];
        const directorMessagesKey = ['world_vault', 'messages', 'chat-1', 100, 0, 'main', '', 'asc', 'director'];
        const chatDetailKey = ['world_vault', 'chats', 'chat-1'];
        const bookKey = ['chronicle-book', 'chat-1'];
        qc.setQueryData(playMessagesKey, [{ id: 'public' }]);
        qc.setQueryData(directorMessagesKey, [{ id: 'private' }]);
        qc.setQueryData(chatDetailKey, { id: 'chat-1' });
        qc.setQueryData(bookKey, { title: 'Book' });

        await act(async () => {
            wsMock.emit('job.created', {
                data: { job: { id: 'visible-job', task_type: 'llm', status: 'pending', metadata_: { chat_id: 'chat-1', workspace: 'chat', play_origin: origin } } },
            });
            wsMock.emit('job.created', {
                data: { job: { id: 'cutaway-job', task_type: 'llm', status: 'pending', metadata_: { chat_id: 'chat-1', workspace: 'chat', is_cutaway: true, visibility: 'offscreen_cutaway', play_origin: origin } } },
            });
        });
        expect(qc.getQueryData(['streaming', 'active', 'chat-1']).map((entry) => entry._jobId).sort()).toEqual(['cutaway-job', 'visible-job']);

        await act(async () => rerender({ view: 'play' }));
        expect(qc.getQueryData(['streaming', 'active', 'chat-1']).map((entry) => entry._jobId)).toEqual(['visible-job']);

        await act(async () => {
            wsMock.emit('job.progress', {
                data: { job: { id: 'visible-job', task_type: 'llm', status: 'connected', text: 'public continuation', metadata_: { chat_id: 'chat-1', workspace: 'chat', play_origin: origin } } },
            });
            wsMock.emit('job.progress', {
                data: { job: { id: 'cutaway-job', task_type: 'llm', status: 'connected', text: 'private passage', metadata_: { chat_id: 'chat-1', workspace: 'chat', is_cutaway: true, visibility: 'offscreen_cutaway', play_origin: origin } } },
            });
            await sleep(150);
        });

        const activeJobs = qc.getQueryData(['streaming', 'active', 'chat-1']);
        expect(activeJobs.map((entry) => entry._jobId)).toEqual(['visible-job']);
        expect(activeJobs[0].text).toBe('public continuation');
        expect(setMessage).not.toHaveBeenCalled();

        await act(async () => {
            wsMock.emit('job.completed', {
                data: { job: { id: 'cutaway-job', task_type: 'llm', status: 'completed', metadata_: { chat_id: 'chat-1', workspace: 'chat', is_cutaway: true, visibility: 'offscreen_cutaway', play_origin: origin } } },
            });
        });
        expect(toast.success).not.toHaveBeenCalled();
        expect(toast.error).not.toHaveBeenCalled();
        expect(toast).not.toHaveBeenCalled();
        expect(qc.getQueryState(playMessagesKey).isInvalidated).toBe(false);
        expect(qc.getQueryState(directorMessagesKey).isInvalidated).toBe(true);
        expect(qc.getQueryState(chatDetailKey).isInvalidated).toBe(false);
        expect(qc.getQueryState(bookKey).isInvalidated).toBe(true);
    });

    it('skips superseded, author-only, needs-review, unrelated and rerouted jobs in Play', async () => {
        const qc = createQueryClient();
        renderChatStreaming(qc, { view: 'play', timelineId: 'timeline-1', worldId: 'world-1' });
        const jobs = [
            { id: 'superseded', metadata_: { chat_id: 'chat-1', world_disposition: 'superseded' } },
            { id: 'book-only', metadata_: { chat_id: 'chat-1', book_only: true } },
            { id: 'needs-review', metadata_: { chat_id: 'chat-1', needs_review: true } },
            { id: 'author-only', metadata_: { chat_id: 'chat-1', author_only: true } },
            { id: 'background', metadata_: { chat_id: 'chat-1', background: true, source: 'memory_extraction' } },
            { id: 'rerouted', metadata_: { chat_id: 'chat-1', play_origin: { timeline_id: 'timeline-other' } } },
            { id: 'wrong-world', metadata_: { chat_id: 'chat-1', world_id: 'world-other', play_origin: { timeline_id: 'timeline-1' } } },
            { id: 'unrelated', metadata_: { chat_id: 'chat-other' } },
        ];

        await act(async () => {
            for (const { id, metadata_ } of jobs) {
                wsMock.emit('job.progress', {
                    data: { job: { id, task_type: 'llm', status: 'connected', text: 'must stay hidden', metadata_ } },
                });
            }
            await sleep(150);
        });

        expect(qc.getQueryData(['streaming', 'active', 'chat-1'])).toBeUndefined();
        expect(jobs.every(({ id }) => qc.getQueryData(['streaming', id]) === undefined)).toBe(true);
        expect(toast.success).not.toHaveBeenCalled();
        expect(toast.error).not.toHaveBeenCalled();
    });

    it('refreshes the active life readers when Statekeeper completes', async () => {
        const qc = createQueryClient();
        const chatTimeline = ['world_vault', 'chats', 'chat-1', 'timeline'];
        const playScene = ['world_vault', 'worlds', 'scene', 'timeline-1', 'play', null];
        const directorScene = ['world_vault', 'worlds', 'scene', 'timeline-1', 'director', null];
        const otherScene = ['world_vault', 'worlds', 'scene', 'timeline-2', 'play', null];
        const worldList = ['world_vault', 'worlds'];
        const dashboard = ['world_vault', 'worlds', 'world-1', 'dashboard', 'timeline-1'];
        const otherDashboard = ['world_vault', 'worlds', 'world-1', 'dashboard', 'timeline-2'];
        const presence = ['world_vault', 'worlds', 'world-1', 'presence', 'timeline-1', 30];
        const playRecap = ['chronicle-recap', 'chat-1', 'play'];
        const directorRecap = ['chronicle-recap', 'chat-1', 'director'];
        const book = ['chronicle-book', 'chat-1'];
        for (const key of [chatTimeline, playScene, directorScene, otherScene, worldList, dashboard, otherDashboard, presence, playRecap, directorRecap, book]) {
            qc.setQueryData(key, {});
        }
        const messageKey = ['world_vault', 'messages', 'chat-1', 100, 0, 'active', '', 'asc', 'play'];
        qc.setQueryData(messageKey, [{ id: 'visible' }]);
        renderChatStreaming(qc, { view: 'play', timelineId: 'timeline-1', worldId: 'world-1' });

        await act(async () => {
            wsMock.emit('job.completed', {
                data: {
                    job: {
                        id: 'statekeeper-1',
                        task_type: 'llm',
                        status: 'completed',
                        metadata_: {
                            chat_id: 'chat-1',
                            world_id: 'world-1',
                            background: true,
                            source: 'state_updater',
                            type: 'state_updater',
                            play_origin: { timeline_id: 'timeline-1', branch_id: 'main', play_version: 4 },
                        },
                    },
                },
            });
        });

        expect(qc.getQueryState(chatTimeline).isInvalidated).toBe(true);
        expect(qc.getQueryState(playScene).isInvalidated).toBe(true);
        expect(qc.getQueryState(directorScene).isInvalidated).toBe(false);
        expect(qc.getQueryState(otherScene).isInvalidated).toBe(false);
        expect(qc.getQueryState(worldList).isInvalidated).toBe(true);
        expect(qc.getQueryState(dashboard).isInvalidated).toBe(true);
        expect(qc.getQueryState(otherDashboard).isInvalidated).toBe(false);
        expect(qc.getQueryState(presence).isInvalidated).toBe(true);
        expect(qc.getQueryState(playRecap).isInvalidated).toBe(true);
        expect(qc.getQueryState(directorRecap).isInvalidated).toBe(false);
        expect(qc.getQueryState(book).isInvalidated).toBe(true);
        expect(qc.getQueryState(messageKey).isInvalidated).toBe(false);
    });

    it('finishes suggestion jobs with the output text and resets the suggestion id', async () => {
        const qc = createQueryClient();
        const { suggestJobIdRef, setMessage, setSuggestJobId } = renderChatStreaming(qc);
        suggestJobIdRef.current = 'job-sug';

        await act(async () => {
            wsMock.emit('job.completed', {
                data: {
                    job: {
                        id: 'job-sug',
                        task_type: 'llm',
                        outputs: [{ content: 'final suggestion' }],
                        metadata_: { is_suggestion: true },
                    },
                },
            });
        });

        expect(setMessage).toHaveBeenCalledWith('final suggestion');
        expect(setSuggestJobId).toHaveBeenCalledWith(null);
    });

    it('resets scene state when the scene job completes', async () => {
        const qc = createQueryClient();
        const { sceneJobIdRef, setSceneJobId, setIsGeneratingScene } = renderChatStreaming(qc);
        sceneJobIdRef.current = 'job-scene';

        await act(async () => {
            wsMock.emit('job.completed', {
                data: {
                    job: {
                        id: 'job-scene',
                        task_type: 'image',
                        outputs: [],
                        metadata_: { image_context: true },
                    },
                },
            });
        });

        expect(sceneJobIdRef.current).toBeNull();
        expect(setSceneJobId).toHaveBeenCalledWith(null);
        expect(setIsGeneratingScene).toHaveBeenCalledWith(false);
    });

    it('shows an error toast for failed jobs in the active chat', async () => {
        const qc = createQueryClient();
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.failed', {
                data: { job: { id: 'job-1', metadata_: { chat_id: 'chat-1' } } },
            });
        });

        expect(toast.error).toHaveBeenCalledWith('AI response failed. Please try again.');
    });

    it('names a failed chat TTS instead of blaming the reply', async () => {
        const qc = createQueryClient();
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.failed', {
                data: {
                    job: {
                        id: 'job-2',
                        task_type: 'tts',
                        error: 'Speech generation finished on tts-x, but none of its 1 audio file(s) could be retrieved.',
                        // The event's job dict has no top-level `type`; the kind
                        // lives in metadata, which is why reading `job.type` made
                        // this branch unreachable.
                        metadata_: { chat_id: 'chat-1', type: 'chat_tts' },
                    },
                },
            });
        });

        expect(toast.error).toHaveBeenCalledWith(
            'Speech generation failed: Speech generation finished on tts-x, but none of its 1 audio file(s) could be retrieved.'
        );
    });

    it('shows a cancel toast for cancelled jobs in the active chat', async () => {
        const qc = createQueryClient();
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.cancelled', {
                data: { job: { id: 'job-1', metadata_: { chat_id: 'chat-1' } } },
            });
        });

        expect(toast).toHaveBeenCalledWith('AI response cancelled', { icon: '🛑' });
    });

    it('does not toast failures from other chats', async () => {
        const qc = createQueryClient();
        renderChatStreaming(qc);

        await act(async () => {
            wsMock.emit('job.failed', {
                data: { job: { id: 'job-1', metadata_: { chat_id: 'chat-other' } } },
            });
        });

        expect(toast.error).not.toHaveBeenCalled();
    });

    it('unsubscribes from all four event channels on unmount', async () => {
        const qc = createQueryClient();
        const { hook } = renderChatStreaming(qc);
        const events = ['job.progress', 'job.completed', 'job.failed', 'job.cancelled'];
        expect(events.every((e) => wsMock.handlers.get(e)?.size === 1)).toBe(true);

        hook.unmount();
        expect(events.every((e) => (wsMock.handlers.get(e)?.size ?? 0) === 0)).toBe(true);
    });

    /* The watchdog is per JOB, not per hook.

       It used to be one `stallTimerRef` shared by every job the hook saw, so any
       chat's tokens re-armed the one timer: a stalled reply in one chat was never
       detected while another kept streaming, and when the timer fired it cleared
       EVERY in-flight streaming job and reported the healthy chat's (saved) reply
       as lost. */
    describe('the stall watchdog is keyed by job', () => {
        beforeEach(() => vi.useFakeTimers());
        afterEach(() => vi.useRealTimers());

        const progress = (id, text) => ({
            data: {
                job: {
                    id,
                    task_type: 'llm',
                    status: 'connected',
                    text,
                    metadata_: { chat_id: 'chat-1', workspace: 'chat' },
                },
            },
        });

        // React defers passive effects through a task; with a fake clock the
        // subscription is not in place until the queue is flushed.
        const flushEffects = () => act(async () => { vi.advanceTimersByTime(0); });

        it('clearing one job leaves the other job streaming', async () => {
            const qc = createQueryClient();
            renderChatStreaming(qc);
            await flushEffects();

            // A token arms the watchdog for THAT job only.
            await act(async () => {
                wsMock.emit('job.progress', progress('stall-a', 'a'));
                vi.advanceTimersByTime(400);
            });
            expect(qc.getQueryData(['streaming', 'stall-a'])).toBeDefined();

            /* stall-a now goes quiet for its whole 300s window while stall-b
               keeps producing tokens. stall-b must survive; stall-a must not. */
            await act(async () => {
                for (let i = 0; i < 30; i++) {
                    wsMock.emit('job.progress', progress('stall-b', `b${i}`));
                    vi.advanceTimersByTime(10_000);
                }
            });

            expect(qc.getQueryData(['streaming', 'stall-a'])).toBeUndefined();
            expect(qc.getQueryData(['streaming', 'stall-b'])).toBeDefined();
            expect(toast.error).toHaveBeenCalledWith(
                'Generation stalled. No reply was saved — sending again will restart it.'
            );
            // Exactly one stall reported, not one per in-flight job.
            expect(toast.error).toHaveBeenCalledTimes(1);
        });

        it('a completing job clears its own watchdog and does not clear another', async () => {
            const qc = createQueryClient();
            renderChatStreaming(qc);
            await flushEffects();

            await act(async () => {
                wsMock.emit('job.progress', progress('done-a', 'a'));
                wsMock.emit('job.progress', progress('done-b', 'b'));
                vi.advanceTimersByTime(400);
            });
            expect(qc.getQueryData(['streaming', 'done-b'])).toBeDefined();

            await act(async () => {
                wsMock.emit('job.completed', {
                    data: {
                        job: {
                            id: 'done-a',
                            task_type: 'llm',
                            status: 'completed',
                            metadata_: { chat_id: 'chat-1', workspace: 'chat' },
                        },
                    },
                });
            });
            // The completed job's entry is gone; the other one is not.
            expect(qc.getQueryData(['streaming', 'done-a'])).toBeUndefined();
            expect(qc.getQueryData(['streaming', 'done-b'])).toBeDefined();

            /* done-b keeps streaming for the whole window, so the only thing
               that could produce a stall toast is done-a's cancelled watchdog
               firing after its completion. */
            await act(async () => {
                for (let i = 0; i < 30; i++) {
                    wsMock.emit('job.progress', progress('done-b', `b${i}`));
                    vi.advanceTimersByTime(10_000);
                }
            });

            expect(qc.getQueryData(['streaming', 'done-b'])).toBeDefined();
            expect(toast.error).not.toHaveBeenCalledWith(
                'Generation stalled. No reply was saved — sending again will restart it.'
            );
        });
    });
});
