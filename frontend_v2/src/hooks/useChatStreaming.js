import { useEffect, useRef, useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { useWebSocket, EventTypes } from '../api/websocket';
import { getStreamingJob, setStreamingJob, clearStreamingJob } from './useStreamingJobs';
import { jobMetadata, JOB_STATUS, isTerminalJobStatus } from '../utils/jobStatus';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { DIRECTOR_TRACES_KEY } from './usePipeline';

export function useChatStreaming({
    activeChatId,
    suggestJobIdRef,
    setMessage,
    setSuggestJobId,
    sceneJobIdRef,
    setSceneJobId,
    setIsGeneratingScene
}) {
    const queryClient = useQueryClient();
    const { subscribe } = useWebSocket();

    // Stall watchdog.
    //
    // The story stream has had one since its first pass; chat never did, so a
    // provider that stopped mid-reply left "X is thinking..." on screen
    // indefinitely with no error and no escape — the user reloads, and the reply
    // that was paid for is gone with the cache. Story's wording ("Your story is
    // saved") deliberately does not carry over: a chat reply is NOT saved until
    // its world-integration consumer writes the Message row, so claiming it is
    // would be a lie at exactly the moment the user relies on it.
    const CHAT_STALL_MS = 300000;
    // One timer PER JOB, not one per hook.
    //
    // This was a single `stallTimerRef` shared by every job the hook saw, while
    // the condition it guards is per-job. Any token from any chat re-armed the
    // one timer, so a genuinely stalled reply in chat A was never detected while
    // chat B kept streaming — and when the timer did fire it cleared EVERY
    // in-flight streaming job, so the healthy chat lost its live bubble and was
    // told "No reply was saved" about a reply that was saved (the completion
    // handler re-invalidates and it reappears).
    const stallTimersRef = useRef(new Map());

    const clearStallTimer = useCallback((jobId) => {
        const timers = stallTimersRef.current;
        if (jobId === undefined) {
            timers.forEach((handle) => window.clearTimeout(handle));
            timers.clear();
            return;
        }
        const handle = timers.get(jobId);
        if (handle !== undefined) {
            window.clearTimeout(handle);
            timers.delete(jobId);
        }
    }, []);

    const armStallTimer = useCallback((jobId) => {
        if (!jobId) return;
        const timers = stallTimersRef.current;
        const previous = timers.get(jobId);
        if (previous !== undefined) window.clearTimeout(previous);
        timers.set(jobId, window.setTimeout(() => {
            timers.delete(jobId);
            // Only this job. The live streaming namespaces are
            // `['streaming', jobId]` and `['streaming', 'active', chatId]`;
            // this used to read `['streaming', 'jobs']` - a key nothing ever
            // writes - so the list was always empty, the stall was never
            // cleared, and the "X is thinking…" bubble stayed until reload.
            clearStreamingJob(queryClient, jobId);
            toast.error(
                'Generation stalled. No reply was saved — sending again will restart it.'
            );
        }, CHAT_STALL_MS));
    }, [queryClient]);

    useEffect(() => () => clearStallTimer(), [clearStallTimer]);

    useEffect(() => {
        const getJob = (event) => event?.data?.job || {};

        const pendingStream = new Map();
        let flushTimer = null;

        const resolveProgress = (j, fallback = null) =>
            j?.progress > 0 ? j.progress : (j?.overall_progress ?? j?.progress ?? fallback);

        const applyStreamUpdate = (job) => {
            const streamText = job.text ?? job.message ?? null;
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;

            const isSuggestion = eventId === suggestJobIdRef.current || !!meta.is_suggestion;
            if (isSuggestion) {
                if (streamText) setMessage(streamText);
                return;
            }

            // A background job must not render as a reply.
            //
            // Memory extraction runs after every reply, carries the same
            // `chat_id` (it is derived from that conversation), and streams
            // tokens — so this reducer produced a second "X is thinking…" bubble
            // under the reply it was extracted from. The backend marks such jobs
            // `background: true` in the workflow, which `job_metadata` copies
            // onto the event payload, and the terminal path drops them too.
            if (meta.background) return;

            const existingJob = getStreamingJob(queryClient, eventId);
            const eventChatId = meta.chat_id || existingJob?.chatId;
            // A cross-provider fallback discards partial output and restarts
            // the turn on the next target. Clear the bubble instead of letting
            // the old provider's tokens sit in front of the new reply.
            if (job.phase === 'stream_reset') {
                setStreamingJob(queryClient, eventId, {
                    text: '',
                    status: job.status || existingJob?.status || JOB_STATUS.CONNECTED,
                    phase: 'evaluating_prompt',
                    providerId: job.provider_id ?? existingJob?.providerId ?? null,
                    model: job.model ?? existingJob?.model ?? null,
                    chatId: eventChatId,
                    type: meta.workspace || existingJob?.type,
                    taskType: job.task_type ?? existingJob?.taskType ?? null,
                });
                armStallTimer(eventId);
                return;
            }
            if (eventChatId && (streamText != null || job.phase || job.status === JOB_STATUS.CONNECTED)) {
                setStreamingJob(queryClient, eventId, {
                    text: streamText ?? existingJob?.text ?? '',
                    // The backend's own status. It used to be a fallback of
                    // 'running', a spelling `JobStatus` does not have, so the
                    // streaming store held a status vocabulary of its own
                    // alongside the backend's.
                    status: job.status || existingJob?.status || JOB_STATUS.CONNECTED,
                    phase: job.phase || (streamText ? 'generating' : 'evaluating_prompt'),
                    speedTps: job.speed_tps ?? meta.speed_tps ?? existingJob?.speedTps ?? null,
                    tokenCount: job.token_count ?? meta.token_count ?? existingJob?.tokenCount ?? 0,
                    elapsedSeconds: job.elapsed_seconds ?? existingJob?.elapsedSeconds ?? null,
                    providerId: job.provider_id ?? meta.provider_id ?? existingJob?.providerId ?? null,
                    model: job.model ?? meta.model ?? existingJob?.model ?? null,
                    chatId: eventChatId,
                    type: meta.workspace || existingJob?.type,
                    taskType: job.task_type ?? existingJob?.taskType ?? null,
                    progress: resolveProgress(job),
                    directorDecision: existingJob?.directorDecision || meta.context_trace?.director_decision || null,
                    contextTrace: existingJob?.contextTrace || meta.context_trace || null,
                    continuationOfJobId: meta.continuation_of_job_id || existingJob?.continuationOfJobId || null,
                });
                // Every token is proof of life. `armStallTimer` clears any
                // previous timer before setting a new one, so this is a reset
                // rather than a start — the watchdog is for a stream that STOPS
                // mid-reply, not for a slow provider.
                armStallTimer(eventId);
            }
        };

        const throttleProgress = (job) => {
            const eventId = job.id ?? null;
            if (!eventId) { applyStreamUpdate(job); return; }
            pendingStream.set(eventId, job);
            if (flushTimer) return;
            flushTimer = setTimeout(() => {
                flushTimer = null;
                for (const [, pendingJob] of pendingStream) applyStreamUpdate(pendingJob);
                pendingStream.clear();
            }, 100);
        };

        const unsubProgress = subscribe(EventTypes.JOB_PROGRESS, (event) => {
            throttleProgress(getJob(event));
        });

        const unsubCreated = subscribe(EventTypes.JOB_CREATED, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;
            if (!eventId) return;
            // Background jobs (state_updater, memory_extraction, episodic_compress)
            // must never enter the visible streaming cache or lock the composer.
            if (meta.background) return;

            // No-op if we are already tracking this job.
            const existing = getStreamingJob(queryClient, eventId);
            if (existing) return;

            const eventChatId = meta.chat_id || null;
            setStreamingJob(queryClient, eventId, {
                // The backend's status, not a spelling of our own. The
                // `job.created` event carries the job's whole representation,
                // and its status is `pending` - which is what "queued" meant,
                // said in the one vocabulary the project has.
                status: job.status ?? JOB_STATUS.PENDING,
                chatId: eventChatId,
                type: meta.workspace,
                taskType: job.task_type ?? null,
                progress: resolveProgress(job),
                continuationOfJobId: meta.continuation_of_job_id || null,
            });

            // Arm the watchdog at CREATION, so a stream that never produces a
            // first token is covered too - the per-token arm below only
            // catches a stream that stalls part-way. The mount-time effect
            // that used to do this read a cache key nothing writes, and its
            // dependencies never changed, so it could not re-arm for a new
            // job either.
            //
            // Only conversation jobs: an image generation can legitimately
            // run for longer than the stall window, and clearing ITS
            // streaming entry would be wrong.
            if (job.task_type === 'llm' || job.task_type === 'chat_reply' || job.task_type === 'narrator') {
                armStallTimer(eventId);
            }
        });

        const unsubUpdated = subscribe(EventTypes.JOB_UPDATED, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;
            if (!eventId) return;

            const existing = getStreamingJob(queryClient, eventId);
            if (!existing) return;

            if (isTerminalJobStatus(job.status)) {
                pendingStream.delete(eventId);
                clearStreamingJob(queryClient, eventId, meta.chat_id || existing.chatId);
                clearStallTimer(eventId);
                return;
            }

            setStreamingJob(queryClient, eventId, {
                status: job.status ?? existing.status,
                chatId: meta.chat_id || existing.chatId,
                type: existing.type ?? meta.workspace,
                taskType: job.task_type ?? existing.taskType,
                progress: existing.progress ?? resolveProgress(job)
            });
        });

        const unsubPostProcessing = subscribe(EventTypes.JOB_POST_PROCESSING, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;
            if (!eventId) return;
            if (meta.background) return;

            const existing = getStreamingJob(queryClient, eventId);
            const eventChatId = meta.chat_id || existing?.chatId;

            // Reflect the post-process phase instead of hanging on "Preparing generation…".
            const phase = job.phase ?? meta.phase ?? null;
            const phaseLabel = phase === 'upload' ? 'Uploading…' : 'Saving…';

            // Do not reset progress on this event.
            const progress = resolveProgress(job, existing?.progress ?? null);

            setStreamingJob(queryClient, eventId, {
                // The backend's status, not a phase label in a vocabulary of
                // this store's own. `status` is only read as "is this job still
                // running" (the terminal filter in ChatWorkspaceContext), and
                // 'Uploading…'/'Saving…' are not statuses — they are the human
                // label for the phase, which lives in `phaseLabel`.
                status: job.status ?? existing?.status ?? JOB_STATUS.POST_PROCESSING,
                phaseLabel,
                chatId: eventChatId,
                type: existing?.type ?? meta.workspace,
                taskType: job.task_type ?? existing?.taskType ?? null,
                progress
            });
        });

        const unsubCompleted = subscribe(EventTypes.JOB_COMPLETED, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;

            if (eventId) pendingStream.delete(eventId);

            const isSuggestion = eventId === suggestJobIdRef.current || !!meta.is_suggestion;
            if (isSuggestion) {
                // A suggestion is armed at `job.created` like any other LLM job,
                // so its watchdog has to be cleared here too — otherwise it
                // fires 300s after a SUCCESSFUL suggestion and toasts "No reply
                // was saved". Masked while the watchdog was one timer per hook;
                // per-job it is a false alarm on every suggestion.
                if (eventId) {
                    clearStreamingJob(queryClient, eventId, meta.chat_id);
                    clearStallTimer(eventId);
                }
                const outputText = job.outputs?.[0]?.content ?? null;
                if (outputText && outputText.trim()) {
                    setMessage(outputText);
                } else {
                    toast.error('Suggestion came back empty — try again');
                }
                setSuggestJobId(null);
                return;
            }

            const existingJob = getStreamingJob(queryClient, eventId);
            const eventChatId = meta.chat_id || existingJob?.chatId;

            if (eventId) {
                clearStreamingJob(queryClient, eventId, eventChatId);
                clearStallTimer(eventId);
            }

            // A background job completing must not refetch the transcript.
            //
            // Memory extraction carries the chat's own `chat_id`, so without
            // this its completion invalidated the whole message list a second
            // time per turn — a full refetch of the conversation after every
            // reply, for a job that added no message at all.
            if (meta.background) return;

            if (eventChatId) {
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MESSAGES, eventChatId) });
                // `exact: true` is load-bearing. The 3-element chat key is a
                // *prefix* of the sub-queries
                // (['world_vault','chats',id,'system-prompt' | 'jobs' |
                // 'images' | 'branches']), so a plain invalidation refetched
                // the full system-prompt assembly — character + lorebook +
                // world state, plus the last MAX_CONTEXT_MESSAGES messages —
                // after every completed chat job, for a payload the completion
                // event cannot change. The jobs and images lists are named
                // explicitly below because they are the sub-queries that do
                // move when a job finishes.
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, eventChatId), exact: true });
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, eventChatId, 'jobs'), exact: true });
                // The Director writes a trace per audited turn, and the
                // `['llm','director-traces',id]` key was invalidated by nothing
                // — not here, not by the evaluate mutation — so an open
                // Decision Traces tab showed the traces from mount time until
                // the manual Refresh button. `refetchOnWindowFocus` is off.
                queryClient.invalidateQueries({ queryKey: DIRECTOR_TRACES_KEY(eventChatId) });
                if (job.task_type === 'image') {
                    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, eventChatId, 'images'), exact: true });
                }
                // A chat completion is also where memory extraction runs: the
                // backend scans the new exchange and writes character memories
                // after the reply is stored. The memories list was not
                // invalidated here, so a memory panel stayed stale until
                // navigation — the panel did not show what the turn had just
                // learned.
                //
                // Keyed on the CHARACTER, not the chat: the memories query is
                // `['world_vault','memories',characterId]`
                // (useMemories.js), so a chat id would prefix-match nothing
                // and "fix" it with a no-op.
                const memoryCharacterId = meta.character_id || existingJob?.characterId;
                if (memoryCharacterId) {
                    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MEMORIES, memoryCharacterId), exact: true });
                }
            }

            if (eventChatId === activeChatId) {
                const jobType = meta.workspace || job.task_type;
                // The event's job dict has no top-level `type` (it carries
                // `metadata`); reading `job.type` made both chat-TTS toasts
                // unreachable.
                if (meta.type === 'chat_tts') {
                    toast.success('Speech generated!', { icon: '🎤' });
                } else if (jobType === 'image' || meta.image_context) {
                    toast.success('Image generated!', { icon: '🖼️' });
                }
            }

            if (eventId === sceneJobIdRef.current) {
                sceneJobIdRef.current = null;
                setSceneJobId(null);
                setIsGeneratingScene(false);
            }

            // A suggest-reply completes with nothing persisted, so its only
            // client-visible end is this event — and until now there was no
            // branch here. `suggestJobId` was cleared on JOB_FAILED and nothing
            // else, so a SUCCESSFUL suggestion left the Suggest button disabled
            // until the 120s safety timer fired, even though the suggestion was
            // already sitting in the input box.
            if (eventId === suggestJobIdRef.current) {
                suggestJobIdRef.current = null;
                setSuggestJobId(null);
            }
        });

        const unsubError = subscribe(EventTypes.JOB_FAILED, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;
            if (eventId) pendingStream.delete(eventId);
            const existingJob = getStreamingJob(queryClient, eventId);
            const eventChatId = meta.chat_id || existingJob?.chatId;

            if (eventId === suggestJobIdRef.current) setSuggestJobId(null);
            if (eventId) {
                clearStreamingJob(queryClient, eventId, eventChatId);
                clearStallTimer(eventId);
            }

            if (eventChatId) {
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MESSAGES, eventChatId) });
            }
            if (eventChatId === activeChatId) {
                // A failed TTS job is not a failed reply: the assistant text is
                // already in the thread. Telling the user "AI response failed"
                // sent them to regenerate a reply that exists, and the reason the
                // audio is missing was dropped.
                if (meta.type === 'chat_tts') {
                    toast.error(`Speech generation failed: ${job.error || 'unknown error'}`);
                } else {
                    toast.error('AI response failed. Please try again.');
                }
            }

            if (eventId === sceneJobIdRef.current) {
                sceneJobIdRef.current = null;
                setSceneJobId(null);
                setIsGeneratingScene(false);
            }
        });

        const unsubCancelled = subscribe(EventTypes.JOB_CANCELLED, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;
            if (eventId) pendingStream.delete(eventId);
            const existingJob = getStreamingJob(queryClient, eventId);
            const eventChatId = meta.chat_id || existingJob?.chatId;

            if (eventId === suggestJobIdRef.current) setSuggestJobId(null);
            if (eventId) {
                clearStreamingJob(queryClient, eventId, eventChatId);
                clearStallTimer(eventId);
            }

            if (eventChatId === activeChatId) {
                toast('AI response cancelled', { icon: '🛑' });
            }
        });

        return () => {
            if (flushTimer) clearTimeout(flushTimer);
            pendingStream.clear();
            unsubProgress(); unsubCompleted(); unsubError(); unsubCancelled();
            unsubCreated(); unsubUpdated(); unsubPostProcessing();
        };
    }, [subscribe, activeChatId, queryClient, setMessage, setSuggestJobId, setSceneJobId, setIsGeneratingScene, suggestJobIdRef, sceneJobIdRef, armStallTimer, clearStallTimer]);

    return { armStallTimer, clearStallTimer };
}
