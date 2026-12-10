import { useEffect, useRef, useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import * as ws from '../api/websocket';
import { invalidateGalleryAggregates, refetchNewestGalleryPage } from './useGallery';
import { PROVIDERS_PAGE_QUERY_KEYS } from './useProvidersPageData';
import { jobMetadata } from '../utils/jobStatus';
import { isJobToastClaimed } from '../utils/jobToastOwnership';
import toast from 'react-hot-toast';
import useSettingsStore from '../store/settingsStore';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';

export function useJobsRealtime() {
    const queryClient = useQueryClient();

    const lastEventTimeRef = useRef(0);
    const connectionToastIdRef = useRef(null);
    const lastSequenceNumberRef = useRef(0);
    const connectedRef = useRef(false);

    const markEventReceived = useCallback(() => {
        lastEventTimeRef.current = Date.now();
    }, []);

    // Drop frames older than the newest one already applied. Sequence
    // numbers are server-monotonic, so a frame at or below the watermark
    // is by definition stale — a replayed miss that lands after a newer
    // live frame used to overwrite fresher state (progress could move
    // backwards, a terminated job could reappear in `active`). Frames
    // without a sequence number pass through (older server, tests).
    const acceptSequence = useCallback((sequenceNumber) => {
        if (typeof sequenceNumber !== 'number') return true;
        if (sequenceNumber <= lastSequenceNumberRef.current) return false;
        lastSequenceNumberRef.current = sequenceNumber;
        return true;
    }, []);

    const dismissConnectionToast = useCallback(async () => {
        toast.dismiss('mobile-connection-error');
        if (connectionToastIdRef.current) toast.dismiss(connectionToastIdRef.current);
        connectionToastIdRef.current = null;
    }, []);

    // Invalidate only what some component is actually showing. These run on
    // every tab focus and every reconnect from every route, including the ones
    // with no job UI at all, and an unobserved cache refetch buys nothing: the
    // query is stale either way, so the next mount of its consumer refetches
    // it (these keys have staleTime 0).
    const isMounted = useCallback((queryKey) => queryClient.getQueryCache()
        .findAll({ queryKey })
        .some((query) => query.getObserversCount() > 0), [queryClient]);

    const invalidateIfMounted = useCallback((queryKey) => {
        if (isMounted(queryKey)) queryClient.invalidateQueries({ queryKey });
    }, [isMounted, queryClient]);

    /*
     * The gallery listing is a `useInfiniteQuery`, so invalidating `['gallery']`
     * refetches every loaded page — one request per page, for a question that
     * only page 0 can answer. `refetchNewestGalleryPage` fetches that one page
     * and writes it back.
     *
     * This replaces `{ queryKey: ['gallery'], refetchPage: (page, all) => page ===
     * all[0] }`, which was passed to `invalidateQueries` in two places here and
     * in `useGalleryAutoRefresh`. `refetchPage` is not a react-query v5 option —
     * `InvalidateQueryFilters` carries no such member in
     * `@tanstack/query-core@5.90.11` — so all three sites were doing the full
     * refetch while appearing to scope it. See `useGallery.js`.
     */
    const refreshNewestGalleryPageIfMounted = useCallback(() => {
        if (isMounted(['gallery'])) return refetchNewestGalleryPage(queryClient, { mountedOnly: true });
        return undefined;
    }, [isMounted, queryClient]);

    // Full refresh of the server-backed state after reconnect / refocus. The
    // per-job/per-active caches are already updated incrementally via
    // setQueryData on live events; this covers anything that raced a gap.
    const refreshServerState = useCallback(() => {
        invalidateIfMounted(['jobs', 'active']);
        invalidateIfMounted(['jobs', 'failed']);
        void refreshNewestGalleryPageIfMounted();
        invalidateIfMounted(['statistics']);
        invalidateIfMounted(PROVIDERS_PAGE_QUERY_KEYS.providers);
        invalidateIfMounted(PROVIDERS_PAGE_QUERY_KEYS.loadBalancer);
        invalidateIfMounted(['llm', 'runtime-defaults']);
        invalidateIfMounted(['llm', 'routing']);
    }, [invalidateIfMounted, refreshNewestGalleryPageIfMounted]);

    // Replay events missed during a disconnect. lastSequenceNumberRef is the
    // highest sequence number already applied, so the server only replays
    // what the client actually missed — safe to call on every reconnect.
    const replayMissedEvents = useCallback(async () => {
        if (lastSequenceNumberRef.current <= 0) return;
        try {
            const missedEvents = await ws.requestReplay(lastSequenceNumberRef.current);
            if (missedEvents.length > 0) {
                ws.dispatchReplayEvents(missedEvents);
            }
        } catch (error) {
            console.warn('[useJobsRealtime] Replay request failed:', error);
        }
        // After replay, invalidate to ensure consistency regardless.
        invalidateIfMounted(['jobs', 'active']);
        invalidateIfMounted(['jobs', 'failed']);
    }, [invalidateIfMounted]);

    useEffect(() => {
        // Initial setup — subscribe exactly once. websocket.js re-subscribes
        // topics automatically after Socket.IO reconnects, so calling
        // subscribe() on every visibility change only leaks refcounts.
        lastEventTimeRef.current = Date.now();
        ws.connect().catch((error) => {
            console.warn('[useJobsRealtime] Initial connect failed:', error?.message || error);
        });
        void ws.subscribe('job').catch((error) => {
            console.warn('[useJobsRealtime] Initial subscription failed:', error?.message || error);
        });

        const unsubs = [];

        // 1. Job Created -> Prepend to active jobs list
        unsubs.push(ws.on(ws.EventTypes.JOB_CREATED, async (event) => {
            const job = event.data?.job || event;
            if (!acceptSequence(event.sequence_number)) return;
            markEventReceived();
            // Cancel in-flight fetches for the patch target first (F-25
            // pattern, 2026-12-10 F-35): an interval refetch resolving after
            // the patch would overwrite fresher realtime state with its
            // older snapshot.
            await queryClient.cancelQueries({ queryKey: ['jobs', 'active'] });
            queryClient.setQueryData(['jobs', 'active'], (old = []) => {
                if (old.some(j => j.id === job.id)) return old;
                return [job, ...old];
            });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'queue'] });
        }));

        // 2. Job Progress/Updated -> Update in React Query
        const handleUpdate = async (event) => {
            const job = event.data?.job || event;
            if (!acceptSequence(event.sequence_number)) return;
            markEventReceived();

            // A partial payload cannot be merged into the cached job: it
            // drops `task_type` and `provider_id`, and it can move the status
            // backwards. So a payload without a `task_type` is not a job
            // event and is dropped.
            //
            // This used to be a duck-type check - "no task_type AND no
            // progress AND no overall_progress" - because the LLM path
            // hand-built its progress payloads and they carried none of the
            // three. The LLM path now goes through `update_job` like every
            // other job event, so its frames carry the job's own
            // representation and the check can be a type check.
            if (!job.task_type) return;

            // Cancel in-flight fetches before patching (F-35, same as above).
            await queryClient.cancelQueries({ queryKey: ['jobs', job.id] });
            await queryClient.cancelQueries({ queryKey: ['jobs', 'active'] });

            // Update the single source of truth
            queryClient.setQueryData(['jobs', job.id], (old) => old ? { ...old, ...job } : job);

            queryClient.setQueryData(['jobs', 'active'], (old = []) => {
                if (!Array.isArray(old)) return [job];
                return old.map(j => j.id === job.id ? { ...j, ...job } : j);
            });
        };

        unsubs.push(ws.on(ws.EventTypes.JOB_PROGRESS, handleUpdate));
        unsubs.push(ws.on(ws.EventTypes.JOB_UPDATED, handleUpdate));
        unsubs.push(ws.on(ws.EventTypes.JOB_POST_PROCESSING, handleUpdate));

        // 3. Job Terminated -> Remove from active, update detail, invalidate gallery, show toast
        const handleTermination = async (event, type) => {
            const job = event.data?.job || event;
            if (!acceptSequence(event.sequence_number)) return;
            markEventReceived();

            const isImageJob = job.task_type === 'image';

            // A job just failed/cancelled: the failed-job diagnostics view is
            // driven by ['jobs','failed'] and must not show a stale list.
            if (type === 'failed' || type === 'cancelled') {
                queryClient.invalidateQueries({ queryKey: ['jobs', 'failed'] });
            }
            // Same for the active/detail patches below: cancel in-flight
            // fetches first (F-35) so a poll landing after the patch can't
            // resurrect the just-terminated job in the list.
            await queryClient.cancelQueries({ queryKey: ['jobs', 'active'] });

            queryClient.setQueryData(['jobs', 'active'], (old = []) => {
                if (!Array.isArray(old)) return [];
                const remaining = old.filter(j => j.id !== job.id);
                if (isImageJob && old.length > 0 && remaining.length === 0) {
                    toast.success('All jobs completed! Queue is empty.', { icon: '🎉' });
                }
                return remaining;
            });

            const rawTimings = job.timings || job.diagnostics?.timings;
            let enrichedTimings = rawTimings ? { ...rawTimings } : null;
            if (type === 'completed' && enrichedTimings) {
                const meta = jobMetadata(job);
                if (meta.client_submitted_at) {
                    const e2eSec = Math.max(0, (Date.now() - meta.client_submitted_at) / 1000);
                    enrichedTimings.total_e2e_seconds = Number(e2eSec.toFixed(2));
                }
                if (typeof console !== 'undefined' && console.table) {
                    const durLabel = enrichedTimings.total_e2e_seconds
                        ? `${enrichedTimings.total_e2e_seconds}s (E2E)`
                        : `${enrichedTimings.total_backend_seconds || enrichedTimings.total_seconds || 0}s (Backend)`;
                    try {
                        console.groupCollapsed(`⏱️ Job ${job.id ? job.id.slice(0, 8) : ''} Generation Telemetry — ${durLabel}`);
                        console.table({
                            'Client Upload': { duration: enrichedTimings.client_upload_seconds !== undefined ? `${(enrichedTimings.client_upload_seconds * 1000).toFixed(0)} ms` : 'N/A' },
                            'Queue Wait': { duration: enrichedTimings.queue_seconds !== undefined ? `${enrichedTimings.queue_seconds.toFixed(2)} s` : 'N/A' },
                            'Prompt Dispatch': { duration: enrichedTimings.dispatch_ack_seconds !== undefined ? `${(enrichedTimings.dispatch_ack_seconds * 1000).toFixed(0)} ms` : 'N/A' },
                            'Model / LoRA Load': { duration: enrichedTimings.model_load_seconds !== undefined ? `${enrichedTimings.model_load_seconds.toFixed(2)} s` : 'N/A' },
                            'KSampler (Sampling)': { duration: enrichedTimings.sampling_seconds !== undefined ? `${enrichedTimings.sampling_seconds.toFixed(2)} s` : 'N/A' },
                            'Image Transfer': { duration: enrichedTimings.transfer_seconds !== undefined ? `${enrichedTimings.transfer_seconds.toFixed(2)} s` : 'N/A' },
                            'Post-Processing': { duration: enrichedTimings.processing_seconds !== undefined ? `${enrichedTimings.processing_seconds.toFixed(2)} s` : 'N/A' },
                            'Total Backend': { duration: enrichedTimings.total_backend_seconds !== undefined ? `${enrichedTimings.total_backend_seconds.toFixed(2)} s` : 'N/A' },
                            'Total End-to-End': { duration: enrichedTimings.total_e2e_seconds !== undefined ? `${enrichedTimings.total_e2e_seconds.toFixed(2)} s` : 'N/A' },
                        });
                        console.groupEnd();
                    } catch (e) {
                        void e;
                    }
                }
            }

            const updatedJob = enrichedTimings ? { ...job, timings: enrichedTimings } : job;

            // The early cancel above covers ['jobs','active']; this one
            // covers the detail patch.
            await queryClient.cancelQueries({ queryKey: ['jobs', job.id] });

            queryClient.setQueryData(['jobs', job.id], (old) =>
                old ? { ...old, ...updatedJob, preview: null } : { ...updatedJob, preview: null }
            );
            queryClient.invalidateQueries({ queryKey: ['jobs', 'queue'] });

            // A comic export rides task_type `image` (for progress plumbing) but
            // produces NO gallery image — its artifact is a CBZ/HTML download
            // that arrives on the job's metadata. Toasting "Image generated!"
            // for it was a lie, and the gallery refetch bought nothing.
            // Failures still announce: those are real.
            const jobSource = jobMetadata(job).source;
            const isComicExport = jobSource === 'comic_export';

            // Expression Studio writes the finished image into the character's
            // expression map (`Character.expressions`). Nothing refreshed the
            // character readers, so the avatar strip and the expression picker
            // kept rendering the old set for the global 5-minute staleTime.
            if (jobSource === 'character_expression_generate') {
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHARACTERS) });
            }

            // Avatar animation writes `Character.avatar_path` on COMPLETION, but
            // the mutation invalidates at ENQUEUE — before anything changed — and
            // this handler only knew about the expression source. The header and
            // the context panel kept rendering the old avatar for the 5-minute
            // stale window.
            if (jobSource === 'character_avatar_animate') {
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHARACTERS) });
            }

            // Voice *design* creates the `VoiceModel` rows in the completion
            // handler, and a preview writes `preview_path` onto an existing row.
            // The mutations invalidate at enqueue, so a designed voice was
            // absent from the Voices page until a manual reload.
            //
            // These two carry the kind in `metadata.type`, NOT `metadata.source`
            // (`voices.py` / `tts_workflow_builder.py`), which is also the key
            // the backend dispatch table matches on. Testing only `source` made
            // the branch fire for no real job.
            const jobKind = jobSource || jobMetadata(job).type;
            if (jobKind === 'voice_design' || jobKind === 'voice_preview') {
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.VOICES) });
            }
            if (jobKind === 'voice_design') {
                // Designing a voice for a character also attaches it
                // (`Character.voice_model_id` / `tts_voice_profile`) and links it
                // into its world, so the character and world readers move too.
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHARACTERS) });
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS) });
            }

            // A comic panel IS a gallery image (the export's own art), so the
            // grid refresh below is wanted — but each panel is internal work of
            // an export the user started once, so "Image generated!" eight times
            // is noise. The export's completion is announced by its own job.
            const isComicPanel = jobSource === 'comic_panel';
            // Expression Studio enqueues one job per emotion from a single
            // click, and the modal already toasted "Enqueued N expression
            // generations". Eight more "Image generated!" toasts for that one
            // action is the same noise removed for comic panels above.
            const isExpressionJob = jobSource === 'character_expression_generate';

            if (type === 'completed' && isImageJob && !isComicExport) {
                // The asset list is what the user is looking at when a job
                // finishes, and nothing was refreshing it: the job caches were
                // updated, the queue was invalidated, a toast fired — and the
                // grid stayed exactly as it was. The new image only appeared on
                // a tab refocus or a websocket reconnect, because
                // `refreshServerState` is the only other thing that touches
                // `['gallery']`.
                //
                // That is also why the gallery *feels* un-live even though the
                // job card genuinely is live: you watch the card say completed
                // and the grid does not change. It is a missing invalidation,
                // not polling.
                //
                // `gallery.autoRefreshOnJobComplete` is the user's switch for
                // exactly this refresh, and the Dashboard's own handler honours
                // it (Dashboard.jsx:116). This handler did not, so with the
                // setting off a finished job still reloaded the newest page —
                // one request to show something the user had just turned off.
                // `refetchNewestGalleryPage` coalesces the two callers itself,
                // so gating here costs nothing when it is on.
                const autoRefreshEnabled = useSettingsStore.getState().settings.gallery.autoRefreshOnJobComplete;

                /* Refetch ONLY the newest page, and only when the user asked for
                   that refresh.

                   `useGallery` is a `useInfiniteQuery`, so a bare
                   `invalidateQueries({ queryKey: ['gallery'] })` refetches
                   *every page already loaded, sequentially*. With five pages
                   loaded that is five requests for one finished job, and the list
                   height changes as each one lands — which moves the sentinel,
                   which is what made a job update appear to drive the infinite
                   scroll.

                   The new image is on page 0 (the cursor runs newest-first), so
                   refetching only that page keeps the original fix — the grid
                   shows the new image — without the tail churn. Guarded by
                   `invalidateIfMounted` so a route with no gallery mounted buys
                   no refetch at all.

                   This used to `return` when the setting was off, which skipped
                   the completion toast below too: the job vanished from the
                   queue with no notification anywhere (the generator's own toast
                   is mounted-only). The setting only governs the grid. */
                if (autoRefreshEnabled) {
                    void refreshNewestGalleryPageIfMounted();
                }
                // The date rail, collection counts and session membership are
                // aggregates over the new asset. None of them read the listing,
                // so the page refresh above does not reach them — and the rail's
                // staleTime is an hour. These change even with the grid refresh
                // switched off.
                invalidateGalleryAggregates(queryClient, { mountedOnly: true });

                // A page that submitted this job (useGeneratorJob) claims the toast while
                // mounted — the invalidation above already happened, so skip only the
                // notification to avoid two toasts for one completion.
                if (!isComicPanel && !isExpressionJob && !isJobToastClaimed(job.id)) {
                    toast.success('Image generated!', { icon: '✨' });
                }
            } else if (type === 'failed' && isImageJob) {
                if (!isJobToastClaimed(job.id)) {
                    toast.error(
                        <div>
                            <strong>Job failed</strong>
                            <br />
                            <span className="text-sm opacity-80">{job.error || 'Unknown error'}</span>
                        </div>
                    );
                }
            } else if (type === 'cancelled' && isImageJob) {
                if (!isJobToastClaimed(job.id)) {
                    toast('Job cancelled', { icon: '🛑' });
                }
            }
        };

        // The termination handler is async (cancelQueries guards); catch at
        // dispatch so a rejection can't surface as an unhandled rejection
        // and silently skip the toasts/invalidations (2026-12-10 review).
        // The promise is RETURNED (not just caught) so awaiters — tests —
        // actually wait for completion.
        const dispatchTermination = (type) => (e) =>
            handleTermination(e, type).catch((err) => {
                console.warn(`[useJobsRealtime] ${type} handler failed:`, err?.message || err);
            });
        unsubs.push(ws.on(ws.EventTypes.JOB_COMPLETED, dispatchTermination('completed')));
        unsubs.push(ws.on(ws.EventTypes.JOB_FAILED, dispatchTermination('failed')));
        unsubs.push(ws.on(ws.EventTypes.JOB_CANCELLED, dispatchTermination('cancelled')));
        // Connection events
        unsubs.push(ws.on('connection', (data) => {
            if (data.connected) {
                const wasConnected = connectedRef.current;
                connectedRef.current = true;
                dismissConnectionToast();
                refreshServerState();
                // Real (re)connection: catch up on events missed during the gap.
                if (wasConnected || lastSequenceNumberRef.current > 0) {
                    void replayMissedEvents().then(() => {
                        // The replay is done; anything arriving now is live.
                        // Resetting the watermark HERE (not before) is what
                        // makes replay-after-restart work: if the backend
                        // restarted, its counter reset to 0, so replayed (and
                        // subsequent live) frames carry numbers BELOW our
                        // old watermark and `acceptSequence` would drop
                        // every one until the new counter climbs past it.
                        // `refreshServerState` already re-synced the lists.
                        lastSequenceNumberRef.current = 0;
                    });
                }
            } else {
                connectedRef.current = false;
                if (document.visibilityState === 'visible') {
                    if (!connectionToastIdRef.current) {
                        connectionToastIdRef.current = toast.error(
                            'Disconnected from server. Trying to reconnect...',
                            { id: 'mobile-connection-error', duration: Infinity }
                        );
                    }
                }
            }
        }));

        // Watchdog: if the socket claims to be connected but events stopped
        // arriving (silently dropped), refetch the active queue so desktop
        // stays fresh even with refetchOnWindowFocus disabled.
        const watchdog = setInterval(() => {
            // Nothing to refresh on a route with no active-jobs view mounted
            // (`/settings`, `/characters`, `/chat`).
            if (!queryClient.getQueryCache().findAll({ queryKey: ['jobs', 'active'] })
                .some((query) => query.getObserversCount() > 0)) {
                return;
            }
            if (ws.getConnectionStatus() && Date.now() - lastEventTimeRef.current > 15000) {
                queryClient.invalidateQueries({ queryKey: ['jobs', 'active'] });
                lastEventTimeRef.current = Date.now();
            }
        }, 20000);

        // Document visibility and network listeners
        const onVisibilityChange = () => {
            if (document.visibilityState === 'visible') {
                dismissConnectionToast();

                if (!ws.getConnectionStatus()) {
                    ws.connect().catch((error) => {
                        console.warn('[useJobsRealtime] Reconnect failed:', error?.message || error);
                    });
                }

                refreshServerState();
            }
        };

        const onOnline = () => {
            dismissConnectionToast();
            // Only reconnect if actually disconnected — don't destroy a working socket
            if (!ws.getConnectionStatus()) {
                ws.connect().catch((error) => {
                    console.warn('[useJobsRealtime] Reconnect failed:', error?.message || error);
                });
            }
            refreshServerState();
        };

        document.addEventListener('visibilitychange', onVisibilityChange);
        window.addEventListener('online', onOnline);

        return () => {
            unsubs.forEach(unsub => unsub?.());
            clearInterval(watchdog);
            ws.unsubscribe('job');
            // Do NOT call ws.disconnect() — the socket is a module-level singleton
            // that should persist for the lifetime of the page. Destroying it here
            // causes events to be lost during the reconnection window.
            dismissConnectionToast();
            document.removeEventListener('visibilitychange', onVisibilityChange);
            window.removeEventListener('online', onOnline);
        };
    }, [queryClient, invalidateIfMounted, replayMissedEvents, dismissConnectionToast, markEventReceived, refreshServerState, refreshNewestGalleryPageIfMounted, acceptSequence]);
}

export default useJobsRealtime;
