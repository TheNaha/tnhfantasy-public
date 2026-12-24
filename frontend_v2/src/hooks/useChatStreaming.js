import { useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { useWebSocket, EventTypes } from '../api/websocket';
import { getStreamingJob, setStreamingJob, clearStreamingJob } from './useStreamingJobs';
import { jobMetadata, JOB_STATUS, isTerminalJobStatus } from '../utils/jobStatus';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { DIRECTOR_TRACES_KEY } from './usePipeline';
import { matchesMessageQueryScope } from './useMessages';

const streamActiveKey = (chatId) => ['streaming', 'active', chatId];

function resolveJobScope(job, existing) {
    const meta = jobMetadata(job);
    const origin = meta.play_origin ?? existing?.playOrigin ?? null;
    const disposition = meta.world_disposition ?? existing?.worldDisposition ?? null;
    const source = meta.source ?? existing?.jobSource ?? null;
    const kind = meta.type ?? meta.workflow_type ?? job?.task_type ?? existing?.jobKind ?? null;
    return {
        chatId: meta.chat_id ?? existing?.chatId ?? null,
        timelineId: origin?.timeline_id ?? meta.timeline_id ?? existing?.timelineId ?? null,
        worldId: meta.world_id ?? origin?.world_id ?? existing?.worldId ?? null,
        branchId: origin?.branch_id ?? meta.branch_id ?? existing?.branchId ?? null,
        playOrigin: origin,
        worldDisposition: disposition,
        isCutaway: Boolean(meta.is_cutaway || meta.visibility === 'offscreen_cutaway' || meta.cutaway_mode || existing?.isCutaway),
        isBookOnly: Boolean(meta.book_only || meta.skip_state_update || existing?.isBookOnly),
        needsReview: Boolean(meta.needs_review || meta.rejected || disposition === 'needs_review' || existing?.needsReview),
        authorOnly: Boolean(meta.author_only || meta.author_view_only || meta.mode === 'author' || existing?.authorOnly),
        visibility: meta.visibility ?? existing?.visibility ?? null,
        background: meta.background ?? existing?.background ?? false,
        jobSource: source,
        jobKind: kind,
        isStateUpdater: ['state_updater', 'story_state_updater'].includes(source)
            || ['state_updater', 'story_state_updater'].includes(kind),
    };
}

function streamScopeData(scope) {
    return {
        ...(scope.timelineId ? { timelineId: scope.timelineId } : {}),
        ...(scope.worldId ? { worldId: scope.worldId } : {}),
        ...(scope.branchId ? { branchId: scope.branchId } : {}),
        ...(scope.playOrigin ? { playOrigin: scope.playOrigin } : {}),
        ...(scope.worldDisposition ? { worldDisposition: scope.worldDisposition } : {}),
        ...(scope.isCutaway ? { isCutaway: true } : {}),
        ...(scope.isBookOnly ? { isBookOnly: true } : {}),
        ...(scope.needsReview ? { needsReview: true } : {}),
        ...(scope.authorOnly ? { authorOnly: true } : {}),
        ...(scope.visibility ? { visibility: scope.visibility } : {}),
        ...(scope.background ? { background: true } : {}),
        ...(scope.jobSource ? { jobSource: scope.jobSource } : {}),
        ...(scope.isStateUpdater ? { isStateUpdater: true } : {}),
    };
}

function isSuperseded(scope) {
    return scope.worldDisposition === 'superseded';
}

function isPrivateToDirector(scope) {
    return scope.isCutaway || scope.isBookOnly || scope.needsReview || scope.authorOnly;
}

function isInCurrentOwner(scope, current) {
    if (!scope.chatId) return false;
    if (scope.chatId !== current.activeChatId) return false;
    if (current.timelineId && scope.timelineId && scope.timelineId !== current.timelineId) return false;
    if (current.worldId && scope.worldId && scope.worldId !== current.worldId) return false;
    return true;
}

function canStreamJob(scope, current) {
    return !isSuperseded(scope)
        && isInCurrentOwner(scope, current)
        && (current.view !== 'play' || !isPrivateToDirector(scope));
}

function removeVisibleStream(queryClient, jobId, ...chatIds) {
    if (!jobId) return;
    queryClient.removeQueries({ queryKey: ['streaming', jobId], exact: true });
    for (const chatId of new Set(chatIds.filter(Boolean))) {
        const key = streamActiveKey(chatId);
        const active = queryClient.getQueryData(key);
        if (Array.isArray(active) && active.some((entry) => entry._jobId === jobId)) {
            queryClient.setQueryData(key, active.filter((entry) => entry._jobId !== jobId));
        }
    }
}

function invalidateWorldList(queryClient, worldId) {
    if (worldId) queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS), exact: true });
}

function invalidateWorldReaders(queryClient, worldId, timelineId) {
    if (!worldId) return;
    invalidateWorldList(queryClient, worldId);
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId, 'dashboard', timelineId || 'latest') });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId, 'presence', timelineId || 'canon') });
}

function invalidateOwnerReaders(queryClient, { chatId, timelineId, worldId, view }) {
    if (chatId) {
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, chatId), exact: true });
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, chatId, 'timeline'), exact: true });
        queryClient.invalidateQueries({ queryKey: ['chronicle-recap', chatId, view], exact: true });
        queryClient.invalidateQueries({ queryKey: ['chronicle-book', chatId], exact: true });
    }
    if (timelineId) {
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, 'scene', timelineId, view) });
    }
    invalidateWorldReaders(queryClient, worldId, timelineId);
}

function invalidateMessageReader(queryClient, { chatId, branchId, view }) {
    if (!chatId) return;
    queryClient.invalidateQueries({
        queryKey: buildQueryKey(QUERY_KEYS.MESSAGES, chatId),
        predicate: ({ queryKey }) => matchesMessageQueryScope(queryKey, { chatId, branchId, view }),
    });
}

function invalidateAuthorReaders(queryClient, { chatId, branchId }) {
    invalidateMessageReader(queryClient, { chatId, branchId, view: 'director' });
    queryClient.invalidateQueries({ queryKey: ['chronicle-recap', chatId, 'director'], exact: true });
    queryClient.invalidateQueries({ queryKey: ['chronicle-book', chatId], exact: true });
}

export function useChatStreaming({
    activeChatId,
    view = 'play',
    timelineId = null,
    worldId = null,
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
    const currentScopeRef = useRef(null);
    currentScopeRef.current = { activeChatId, view, timelineId, worldId };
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
            const tracked = getStreamingJob(queryClient, jobId);
            const visible = tracked && canStreamJob(resolveJobScope({}, tracked), currentScopeRef.current);
            clearStreamingJob(queryClient, jobId, tracked?.chatId);
            if (visible) {
                toast.error(
                    'Generation stalled. No reply was saved — sending again will restart it.'
                );
            }
        }, CHAT_STALL_MS));
    }, [queryClient]);

    useEffect(() => () => clearStallTimer(), [clearStallTimer]);

    useLayoutEffect(() => {
        if (!activeChatId) return;
        const active = queryClient.getQueryData(streamActiveKey(activeChatId)) || [];
        for (const entry of active) {
            if (canStreamJob(resolveJobScope({}, entry), currentScopeRef.current)) continue;
            clearStallTimer(entry._jobId);
            removeVisibleStream(queryClient, entry._jobId, activeChatId);
        }
    }, [activeChatId, view, timelineId, worldId, queryClient, clearStallTimer]);

    useEffect(() => {
        const getJob = (event) => event?.data?.job || {};

        const pendingStream = new Map();
        let flushTimer = null;

        const resolveProgress = (j, fallback = null) =>
            j?.progress > 0 ? j.progress : (j?.overall_progress ?? j?.progress ?? fallback);

        const refreshedStatekeepers = new Set();
        const refreshStatekeeper = (job, scope) => {
            if (!scope.isStateUpdater || !job.id || refreshedStatekeepers.has(job.id)) return;
            if (isSuperseded(scope) || scope.needsReview) return;
            const current = currentScopeRef.current;
            if (scope.chatId === current.activeChatId && !isInCurrentOwner(scope, current)) return;
            refreshedStatekeepers.add(job.id);
            const timelineId = scope.timelineId || (scope.chatId === current.activeChatId ? current.timelineId : null);
            const worldId = scope.worldId || (scope.chatId === current.activeChatId ? current.worldId : null);
            const view = scope.chatId === current.activeChatId ? current.view : 'play';
            if (isPrivateToDirector(scope) && view === 'play') {
                invalidateAuthorReaders(queryClient, { chatId: scope.chatId, branchId: scope.branchId });
                invalidateWorldList(queryClient, worldId);
                if (timelineId) {
                    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, 'scene', timelineId, 'play') });
                }
                return;
            }
            invalidateOwnerReaders(queryClient, {
                chatId: scope.chatId,
                timelineId,
                worldId,
                view,
            });
        };

        const applyStreamUpdate = (job) => {
            const streamText = job.text ?? job.message ?? null;
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;
            const existingJob = getStreamingJob(queryClient, eventId);
            const scope = resolveJobScope(job, existingJob);
            const eventChatId = scope.chatId;

            const isSuggestion = eventId === suggestJobIdRef.current || !!meta.is_suggestion;
            if (isSuggestion) {
                const current = currentScopeRef.current;
                const belongsToSuggestion = eventId === suggestJobIdRef.current
                    && !isSuperseded(scope)
                    && (!scope.chatId || isInCurrentOwner(scope, current))
                    && (current.view !== 'play' || !isPrivateToDirector(scope));
                if (!belongsToSuggestion && !canStreamJob(scope, current)) {
                    if (eventId) clearStallTimer(eventId);
                    removeVisibleStream(queryClient, eventId, eventChatId, existingJob?.chatId);
                    return;
                }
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
            if (scope.background || scope.isStateUpdater) return;
            if (!canStreamJob(scope, currentScopeRef.current)) {
                if (eventId) clearStallTimer(eventId);
                removeVisibleStream(queryClient, eventId, eventChatId, existingJob?.chatId);
                return;
            }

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
                    ...streamScopeData(scope),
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
                    ...streamScopeData(scope),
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

            const existing = getStreamingJob(queryClient, eventId);
            const scope = resolveJobScope(job, existing);
            const eventChatId = scope.chatId;
            if (scope.background || scope.isStateUpdater) return;
            if (!canStreamJob(scope, currentScopeRef.current)) {
                clearStallTimer(eventId);
                removeVisibleStream(queryClient, eventId, eventChatId, existing?.chatId);
                return;
            }

            setStreamingJob(queryClient, eventId, {
                ...existing,
                // The backend's status and metadata are authoritative; preserve
                // an already-started local bubble when JOB_CREATED arrives late.
                status: job.status ?? existing?.status ?? JOB_STATUS.PENDING,
                chatId: eventChatId,
                type: meta.workspace || existing?.type,
                taskType: job.task_type ?? existing?.taskType ?? null,
                progress: resolveProgress(job, existing?.progress ?? null),
                continuationOfJobId: meta.continuation_of_job_id || existing?.continuationOfJobId || null,
                ...streamScopeData(scope),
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
            const scope = resolveJobScope(job, existing);
            if (isTerminalJobStatus(job.status)) {
                pendingStream.delete(eventId);
                clearStreamingJob(queryClient, eventId, scope.chatId);
                clearStallTimer(eventId);
                if (job.status === JOB_STATUS.COMPLETED) refreshStatekeeper(job, scope);
                return;
            }
            if (scope.background || scope.isStateUpdater) {
                removeVisibleStream(queryClient, eventId, scope.chatId, existing?.chatId);
                return;
            }
            if (!existing) return;
            if (!canStreamJob(scope, currentScopeRef.current)) {
                clearStallTimer(eventId);
                removeVisibleStream(queryClient, eventId, scope.chatId, existing.chatId);
                return;
            }

            setStreamingJob(queryClient, eventId, {
                status: job.status ?? existing.status,
                chatId: scope.chatId,
                type: existing.type ?? meta.workspace,
                taskType: job.task_type ?? existing.taskType,
                progress: existing.progress ?? resolveProgress(job),
                ...streamScopeData(scope),
            });
        });

        const unsubPostProcessing = subscribe(EventTypes.JOB_POST_PROCESSING, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;
            if (!eventId) return;
            if (meta.background) return;

            const existing = getStreamingJob(queryClient, eventId);
            const scope = resolveJobScope(job, existing);
            const eventChatId = scope.chatId;
            if (scope.background || scope.isStateUpdater) return;
            if (!canStreamJob(scope, currentScopeRef.current)) {
                clearStallTimer(eventId);
                removeVisibleStream(queryClient, eventId, eventChatId, existing?.chatId);
                return;
            }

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
                progress,
                ...streamScopeData(scope)
            });
        });

        const unsubCompleted = subscribe(EventTypes.JOB_COMPLETED, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;

            if (eventId) pendingStream.delete(eventId);

            const existingJob = getStreamingJob(queryClient, eventId);
            const scope = resolveJobScope(job, existingJob);
            const eventChatId = scope.chatId;
            const current = currentScopeRef.current;
            const isSuggestion = eventId === suggestJobIdRef.current || !!meta.is_suggestion;
            if (isSuggestion) {
                if (eventId) {
                    clearStreamingJob(queryClient, eventId, eventChatId || existingJob?.chatId);
                    if (existingJob?.chatId && existingJob.chatId !== eventChatId) {
                        removeVisibleStream(queryClient, eventId, existingJob.chatId);
                    }
                    clearStallTimer(eventId);
                }
                const belongsToSuggestion = eventId === suggestJobIdRef.current
                    && !isSuperseded(scope)
                    && (!scope.chatId || isInCurrentOwner(scope, current))
                    && (current.view !== 'play' || !isPrivateToDirector(scope));
                if (!belongsToSuggestion) return;

                const outputText = job.outputs?.[0]?.content ?? null;
                if (outputText && outputText.trim()) {
                    setMessage(outputText);
                } else {
                    toast.error('Suggestion came back empty — try again');
                }
                suggestJobIdRef.current = null;
                setSuggestJobId(null);
                return;
            }

            if (eventId) {
                clearStreamingJob(queryClient, eventId, eventChatId || existingJob?.chatId);
                if (existingJob?.chatId && existingJob.chatId !== eventChatId) {
                    removeVisibleStream(queryClient, eventId, existingJob.chatId);
                }
                clearStallTimer(eventId);
            }

            if (scope.isStateUpdater) {
                refreshStatekeeper(job, scope);
            } else if (meta.background || scope.background) {
                const memoryCharacterId = meta.character_id || existingJob?.characterId;
                if (scope.jobSource === 'memory_extraction' && memoryCharacterId) {
                    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MEMORIES, memoryCharacterId), exact: true });
                }
                return;
            } else if (!isSuperseded(scope) && eventChatId) {
                const activeOwner = eventChatId === current.activeChatId;
                const currentOwnerMatches = !activeOwner || isInCurrentOwner(scope, current);
                if (currentOwnerMatches) {
                    const authorOnly = isPrivateToDirector(scope);
                    const ownerView = authorOnly ? 'director' : (activeOwner ? current.view : 'play');
                    const isImage = job.task_type === 'image' || !!meta.image_context;
                    const isText = ['llm', 'chat_reply', 'narrator'].includes(job.task_type)
                        || ['chat_reply', 'narrator', 'prose'].includes(scope.jobKind);

                    if (isText || meta.type === 'chat_tts') {
                        const authorHiddenFromPlay = authorOnly && current.view === 'play';
                        if (authorHiddenFromPlay) {
                            invalidateAuthorReaders(queryClient, { chatId: eventChatId, branchId: scope.branchId });
                            if (Number(meta.elapsed_ticks) > 0) {
                                const timelineId = scope.timelineId || (activeOwner ? current.timelineId : null);
                                const worldId = scope.worldId || (activeOwner ? current.worldId : null);
                                if (timelineId) {
                                    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, 'scene', timelineId, 'play') });
                                }
                                queryClient.invalidateQueries({ queryKey: ['chronicle-recap', eventChatId, 'play'], exact: true });
                                invalidateWorldList(queryClient, worldId);
                            }
                        } else {
                            invalidateMessageReader(queryClient, {
                                chatId: eventChatId,
                                branchId: scope.branchId,
                                view: ownerView,
                            });
                            if (isText) {
                                invalidateOwnerReaders(queryClient, {
                                    chatId: eventChatId,
                                    timelineId: scope.timelineId || (activeOwner ? current.timelineId : null),
                                    worldId: scope.worldId || (activeOwner ? current.worldId : null),
                                    view: ownerView,
                                });
                            }
                        }
                        if (isText && !authorHiddenFromPlay) {
                            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, eventChatId, 'jobs'), exact: true });
                            queryClient.invalidateQueries({ queryKey: DIRECTOR_TRACES_KEY(eventChatId) });
                            const memoryCharacterId = meta.character_id || existingJob?.characterId;
                            if (memoryCharacterId) {
                                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MEMORIES, memoryCharacterId), exact: true });
                            }
                        }
                    }

                    if (isImage && (!authorOnly || current.view === 'director')) {
                        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, eventChatId), exact: true });
                        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, eventChatId, 'images'), exact: true });
                    }

                    if (activeOwner && canStreamJob(scope, current)) {
                        if (meta.type === 'chat_tts') {
                            toast.success('Speech generated!', { icon: '🎤' });
                        } else if (isImage) {
                            toast.success('Image generated!', { icon: '🖼️' });
                        }
                    }
                }
            }

            if (eventId === sceneJobIdRef.current) {
                sceneJobIdRef.current = null;
                setSceneJobId(null);
                setIsGeneratingScene(false);
            }

        });

        const unsubError = subscribe(EventTypes.JOB_FAILED, (event) => {
            const job = getJob(event);
            const meta = jobMetadata(job);
            const eventId = job.id ?? null;
            if (eventId) pendingStream.delete(eventId);
            const existingJob = getStreamingJob(queryClient, eventId);
            const scope = resolveJobScope(job, existingJob);
            const eventChatId = scope.chatId;
            const visible = canStreamJob(scope, currentScopeRef.current);

            if (eventId === suggestJobIdRef.current) {
                suggestJobIdRef.current = null;
                setSuggestJobId(null);
            }
            if (eventId) {
                clearStreamingJob(queryClient, eventId, eventChatId || existingJob?.chatId);
                if (existingJob?.chatId && existingJob.chatId !== eventChatId) {
                    removeVisibleStream(queryClient, eventId, existingJob.chatId);
                }
                clearStallTimer(eventId);
            }

            if (eventChatId && visible && !scope.background) {
                invalidateMessageReader(queryClient, {
                    chatId: eventChatId,
                    branchId: scope.branchId,
                    view: isPrivateToDirector(scope) ? 'director' : currentScopeRef.current.view,
                });
            }
            if (eventChatId === activeChatId && visible && !scope.background) {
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
            const eventId = job.id ?? null;
            if (eventId) pendingStream.delete(eventId);
            const existingJob = getStreamingJob(queryClient, eventId);
            const scope = resolveJobScope(job, existingJob);
            const eventChatId = scope.chatId;
            const visible = canStreamJob(scope, currentScopeRef.current);

            if (eventId === suggestJobIdRef.current) {
                suggestJobIdRef.current = null;
                setSuggestJobId(null);
            }
            if (eventId) {
                clearStreamingJob(queryClient, eventId, eventChatId || existingJob?.chatId);
                if (existingJob?.chatId && existingJob.chatId !== eventChatId) {
                    removeVisibleStream(queryClient, eventId, existingJob.chatId);
                }
                clearStallTimer(eventId);
            }

            if (eventChatId === activeChatId && visible && !scope.background) {
                toast('AI response cancelled', { icon: '🛑' });
            }
        });

        return () => {
            if (flushTimer) clearTimeout(flushTimer);
            pendingStream.clear();
            unsubProgress(); unsubCompleted(); unsubError(); unsubCancelled();
            unsubCreated(); unsubUpdated(); unsubPostProcessing();
        };
    }, [subscribe, activeChatId, view, timelineId, worldId, queryClient, setMessage, setSuggestJobId, setSceneJobId, setIsGeneratingScene, suggestJobIdRef, sceneJobIdRef, armStallTimer, clearStallTimer]);

    return { armStallTimer, clearStallTimer };
}
