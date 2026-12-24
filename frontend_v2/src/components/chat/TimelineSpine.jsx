import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { GitBranch, Rewind, CircleDot, History, TimerReset } from 'lucide-react';
import toast from 'react-hot-toast';
import { useChatTimeline, useStoryTimeline, useRewindTimeline, useForkChat, useForkStory, useForkHere, useScene, useTimeJump } from '../../hooks/useTimeline';
import { QueryErrorState } from '../common/QueryState';
import { useConfirmation } from '../../store/confirmationStore';
import { calendarFromTimeline, formatWorldClock } from '../../utils/worldClock';
import { api } from '../../api';

/**
 * TimelineSpine — one lived trajectory, left to right.
 *
 * Dots are commits; HEAD is ringed. Each dot carries the day/phase/location
 * the turn ended at. Actions per commit: Fork (mints a new chat/story at
 * that point) and Rewind (moves HEAD + restores that point's state; the old
 * future survives and sending from it auto-forks). Forks of this timeline
 * are listed beneath as links to their chats/stories.
 *
 * Props: { kind: 'chat' | 'story', ownerId, onForkCreated? }
 * onForkCreated(result) — called after a fork mints; the chat workspace uses
 * it to navigate to the new chat.
 */
export default function TimelineSpine({ kind, ownerId, onForkCreated, view = 'director' }) {
    const isChat = kind === 'chat';
    const [loadingEarlier, setLoadingEarlier] = useState(false);
    const query = isChat ? useChatTimeline(ownerId) : useStoryTimeline(ownerId); // eslint-disable-line react-hooks/rules-of-hooks
    const timelineId = query.data?.timeline?.id || null;
    const sceneQuery = useScene(timelineId, view);
    const scene = sceneQuery.data;
    const playVersion = Number.isInteger(scene?.play_version)
        ? scene.play_version
        : query.data?.timeline?.play_version;
    const hasPlayVersion = Number.isInteger(playVersion);
    const { confirm } = useConfirmation();
    const rewind = useRewindTimeline();
    const forkChat = useForkChat();
    const forkStory = useForkStory();
    const forkHere = useForkHere();
    const timeJump = useTimeJump();
    const [selected, setSelected] = useState(null);
    const [earlier, setEarlier] = useState([]);
    const [jumpOpen, setJumpOpen] = useState(false);
    const [jumpDay, setJumpDay] = useState('');
    const [jumpPhase, setJumpPhase] = useState('');
    const [jumpSummary, setJumpSummary] = useState('');
    const [timeLoopOpen, setTimeLoopOpen] = useState(false);
    const [retainInventory, setRetainInventory] = useState(false);
    const [loopNote, setLoopNote] = useState('');
    const [hasOlderMore, setHasOlderMore] = useState(true);

    // Owner-scoped local state: callers reuse this component across chats/
    // stories (no key=), so "earlier" pages/selection from the previous owner
    // must not leak into the next owner's spine (FK-8).
    const [prevOwner, setPrevOwner] = useState(`${kind}:${ownerId ?? ''}:${timelineId ?? ''}`);
    const ownerKey = `${kind}:${ownerId ?? ''}:${timelineId ?? ''}`;
    const ownerKeyRef = useRef(ownerKey);
    const ownerMountedRef = useRef(true);
    ownerKeyRef.current = ownerKey;
    const isOwnerCurrent = (requestOwnerKey) => ownerMountedRef.current && ownerKeyRef.current === requestOwnerKey;
    useEffect(() => {
        ownerMountedRef.current = true;
        return () => { ownerMountedRef.current = false; };
    }, []);
    if (prevOwner !== ownerKey) {
        setPrevOwner(ownerKey);
        setSelected(null);
        setEarlier([]);
        setJumpOpen(false);
        setJumpDay('');
        setJumpPhase('');
        setJumpSummary('');
        setTimeLoopOpen(false);
        setRetainInventory(false);
        setLoopNote('');
        setHasOlderMore(true);
        setLoadingEarlier(false);
    }

    if (!ownerId) return null;
    if (query.isLoading) {
        return (
            <div className="glass-panel p-4 rounded-xl border border-white/5" data-testid="timeline-spine">
                <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest mb-2">Timeline</h4>
                <p className="text-xs text-gray-500">Loading timeline…</p>
            </div>
        );
    }
    if (query.isError) {
        return (
            <div className="glass-panel p-4 rounded-xl border border-white/5" data-testid="timeline-spine">
                <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest mb-2">Timeline</h4>
                <QueryErrorState noun="timeline" error={query.error} onRetry={query.refetch} className="!p-3" />
            </div>
        );
    }
    if (!query.data?.timeline) {
        return (
            <div className="glass-panel p-4 rounded-xl border border-white/5" data-testid="timeline-spine">
                <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest mb-2">Timeline</h4>
                <p className="text-xs text-gray-500">No timeline yet for this {isChat ? 'chat' : 'story'}.</p>
            </div>
        );
    }

    const { timeline, commits: windowCommits = [], forks = [], head_commit_id: headId, head_seq: payloadHeadSeq, tip_commit_id: tipId, has_older: hasOlder = false, total_commits: totalCommits, truncated } = query.data;
    // Older pages fetched via "Load earlier commits" stick to the left of
    // the newest window; dedupe by id in case a refetch overlaps.
    const commits = [...earlier, ...windowCommits].filter((c, i, arr) => arr.findIndex((x) => x.id === c.id) === i);
    // `head_seq` from the payload covers a head rewound outside the capped
    // commits window (previously rendered literally "#undefined").
    const headSeq = commits.find((c) => c.id === headId)?.seq ?? payloadHeadSeq;
    const isRewound = headId && tipId && headId !== tipId;

    const handleRewind = async (commit, timeLoop = false) => {
        const requestOwnerKey = ownerKey;
        const moment = clockLabel(commit) || commit.clock_location_label || '';
        const ok = await confirm({
            title: timeLoop ? 'Start a time loop?' : 'Rewind timeline?',
            message: timeLoop
                ? `Return to ${moment || `commit #${commit.seq}`}? The abandoned future stays preserved. This loop will preserve the selected Persona continuity${retainInventory ? ' and your inventory' : ', without retaining your inventory'}${loopNote.trim() ? ` with the note “${loopNote.trim()}”` : ''}.`
                : `Return to ${moment || `commit #${commit.seq}`}? The later path stays preserved; continuing from here requires a new path.`,
            confirmText: timeLoop ? 'Start time loop' : 'Rewind',
        });
        if (!ok || !isOwnerCurrent(requestOwnerKey)) return;
        rewind.mutate(
            {
                timelineId: timeline.id,
                commitId: commit.id,
                playVersion,
                ...(timeLoop ? { mode: 'time_loop', retainInventory, loopNote: loopNote.trim() || null } : {}),
            },
            {
                onSuccess: (data) => {
                    if (!isOwnerCurrent(requestOwnerKey)) return;
                    toast.success(timeLoop ? 'Time loop started' : data?.snapshot_approximate ? 'Rewound (state approximate)' : 'Rewound');
                    setTimeLoopOpen(false);
                    setRetainInventory(false);
                    setLoopNote('');
                    query.refetch();
                },
                onError: (e) => { if (isOwnerCurrent(requestOwnerKey)) toast.error(`Rewind failed: ${e.message}`); },
            }
        );
    };

    const handleFork = (commit) => {
        const requestOwnerKey = ownerKey;
        const anchor = isChat
            ? (commit.message_id ? { chatId: ownerId, messageId: commit.message_id } : null)
            : (commit.beat_id ? { storyId: ownerId, beatId: commit.beat_id } : null);
        if (!anchor) {
            toast.error('This commit has nothing to fork from.');
            return;
        }
        const mutation = isChat ? forkChat : forkStory;
        mutation.mutate(anchor, {
            onSuccess: (data) => {
                if (!isOwnerCurrent(requestOwnerKey)) return;
                toast.success('Fork created — a parallel timeline');
                if (onForkCreated) onForkCreated(data);
                query.refetch();
            },
            onError: (e) => { if (isOwnerCurrent(requestOwnerKey)) toast.error(`Fork failed: ${e.message}`); },
        });
    };

    // "Load earlier commits": fetch the window strictly older than the
    // oldest commit shown and prepend it to the local page list. Direct
    // fetch (not the query hook) so the newest window stays mounted.
    const handleLoadEarlier = async () => {
        const oldest = commits[0];
        if (!oldest || loadingEarlier) return;
        const fetchOwnerKey = ownerKey;
        setLoadingEarlier(true);
        try {
            const path = isChat ? `/api/v2/chats/${ownerId}/timeline` : `/api/v2/stories/${ownerId}/timeline`;
            const page = await api.get(`${path}?before_seq=${oldest.seq}`);
            // Owner switched mid-fetch (ref tracks the latest render): the
            // reset already cleared state; applying this page would prepend
            // the PREVIOUS owner's commits into the new owner's spine.
            if (!isOwnerCurrent(fetchOwnerKey)) return;
            setEarlier((prev) => [...(page?.commits || []), ...prev]);
            if (!page?.has_older) setHasOlderMore(false);
        } catch (e) {
            if (isOwnerCurrent(fetchOwnerKey)) toast.error(`Could not load earlier commits: ${e.message}`);
        } finally {
            if (isOwnerCurrent(fetchOwnerKey)) setLoadingEarlier(false);
        }
    };

    const handleForkHere = () => {
        if (!hasPlayVersion || forkHere.isPending) return;
        const requestOwnerKey = ownerKey;
        forkHere.mutate(
            { timelineId: timeline.id, playVersion },
            {
                onSuccess: (data) => {
                    if (!isOwnerCurrent(requestOwnerKey)) return;
                    toast.success('New path started — the original future is preserved');
                    onForkCreated?.(data);
                    query.refetch();
                },
                onError: (error) => { if (isOwnerCurrent(requestOwnerKey)) toast.error(`Could not continue on a new path: ${error.message}`); },
            },
        );
    };

    const handleTimeJump = () => {
        const requestOwnerKey = ownerKey;
        const day = Number(jumpDay);
        if (!Number.isInteger(day) || day < 1) {
            toast.error('Jump day must be a whole day (1 or later).');
            return;
        }
        timeJump.mutate(
            { timelineId: timeline.id, playVersion, day, phase: jumpPhase || null, summary: jumpSummary.trim() || null },
            {
                onSuccess: () => {
                    if (!isOwnerCurrent(requestOwnerKey)) return;
                    toast.success('Time jump recorded');
                    setJumpOpen(false);
                    setJumpSummary('');
                    query.refetch();
                },
                onError: (e) => { if (isOwnerCurrent(requestOwnerKey)) toast.error(`Time jump failed: ${e.message}`); },
            }
        );
    };

    const cal = calendarFromTimeline(timeline);

    const clockLabel = (c) => {
        const hasDay = c.clock_day != null;
        const hasTime = c.clock_tick != null || c.clock_phase;
        if (!hasDay && !hasTime) return c.clock_location_label || '';
        const label = hasTime
            ? formatWorldClock(cal, c.clock_day ?? timeline.start_day ?? 1, c.clock_tick, c.clock_phase)
            : `${cal.day_noun} ${c.clock_day}`;
        return c.clock_location_label ? `${label} · ${c.clock_location_label}` : label;
    };

    return (
        <div className="glass-panel p-4 rounded-xl border border-white/5" data-testid="timeline-spine">
            <div className="flex items-center justify-between gap-2 mb-1">
                <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest flex items-center gap-1.5">
                    <CircleDot size={12} className="text-cyan-400" /> Timeline
                </h4>
                <span className="text-xs text-gray-500">
                    {timeline.name || (isChat ? 'Chat' : 'Story')}
                    {isRewound ? ` · rewound to #${headSeq}` : ''}
                </span>
            </div>
            <p className="text-xs text-gray-500 mb-3">
                Begins {formatWorldClock(cal, timeline.start_day ?? 1, timeline.start_tick, timeline.start_phase)} · {timeline.start_location_label}
            </p>
            {(hasOlder || (hasOlderMore && earlier.length > 0)) && (
                <button
                    type="button"
                    onClick={handleLoadEarlier}
                    disabled={loadingEarlier}
                    data-testid="timeline-load-earlier"
                    className="mb-2 flex min-h-[44px] items-center gap-1.5 text-xs text-cyan-300 hover:text-cyan-200 bg-cyan-500/10 hover:bg-cyan-500/20 border border-cyan-500/20 rounded-lg px-3 py-1.5 disabled:opacity-40"
                >
                    <History size={12} /> {loadingEarlier ? 'Loading earlier commits…' : 'Load earlier commits'}
                </button>
            )}
            {truncated && earlier.length === 0 && (
                <p className="text-xs text-gray-500 mb-3" data-testid="timeline-spine-truncated">
                    Showing the newest {commits.length} of {totalCommits} commits — earlier turns exist; use Load earlier commits to page back.
                </p>
            )}

            <div className="overflow-x-auto pb-1 custom-scrollbar" data-testid="timeline-spine-track">
                <div className="flex items-start min-w-full w-max">
                    {commits.map((commit, idx) => {
                        const isHead = commit.id === headId;
                        const isTip = commit.id === tipId;
                        const isSelected = selected === commit.id;
                        return (
                            <React.Fragment key={commit.id}>
                                {idx > 0 && <div className={`flex-1 min-w-[14px] h-px mt-[7px] ${isTip && !isHead && commit.seq > headSeq ? 'bg-white/25' : 'bg-white/10'}`} />}
                                <button
                                    type="button"
                                    data-testid={`timeline-commit-${commit.seq}`}
                                    data-head={isHead ? 'true' : undefined}
                                    onClick={() => {
                                        setSelected(isSelected ? null : commit.id);
                                        setTimeLoopOpen(false);
                                        setRetainInventory(false);
                                        setLoopNote('');
                                    }}
                                    aria-label={`Commit #${commit.seq}${isHead ? ', current HEAD' : ''}${clockLabel(commit) ? `, ${clockLabel(commit)}` : ''}`}
                                    aria-pressed={isSelected}
                                    title={[clockLabel(commit), commit.summary].filter(Boolean).join(' — ')}
                                    className="flex min-h-[44px] min-w-[44px] flex-col items-center justify-center gap-1 shrink-0 group"
                                >
                                    <span className={`block w-3.5 h-3.5 rounded-full border-2 transition-colors ${
                                        commit.kind === 'time_jump'
                                            ? 'border-violet-300 bg-violet-400 shadow-[0_0_0_3px_rgba(167,139,250,0.25)]'
                                            : isHead ? 'border-cyan-300 bg-cyan-400 shadow-[0_0_0_3px_rgba(34,211,238,0.25)]'
                                            : commit.seq > (headSeq ?? 0) ? 'border-white/30 bg-white/20'
                                            : 'border-white/40 bg-gray-600 group-hover:bg-gray-500'
                                    } ${isSelected ? 'ring-2 ring-white/40' : ''}`} />
                                    <span className={`text-xs leading-tight whitespace-nowrap ${isHead ? 'text-cyan-300 font-semibold' : 'text-gray-500'}`}>
                                        #{commit.seq}
                                    </span>
                                    <span className="text-xs leading-tight text-gray-500 whitespace-nowrap max-w-[110px] truncate">
                                        {clockLabel(commit)}
                                    </span>
                                </button>
                            </React.Fragment>
                        );
                    })}
                </div>
                {selected && (() => {
                    const commitIdx = commits.findIndex((c) => c.id === selected);
                    const commit = commitIdx >= 0 ? commits[commitIdx] : null;
                    if (!commit) return null;
                    const prev = commitIdx > 0 ? commits[commitIdx - 1] : null;
                    const canFork = isChat ? !!commit.message_id : !!commit.beat_id;
                    const diffPills = [];
                    if (prev) {
                        if (commit.clock_location_label && commit.clock_location_label !== prev.clock_location_label) {
                            diffPills.push({ label: `Moved → ${commit.clock_location_label}`, cls: 'text-emerald-200 bg-emerald-500/15 border-emerald-400/30' });
                        }
                        if (commit.clock_phase && commit.clock_phase !== prev.clock_phase) {
                            diffPills.push({ label: `Phase → ${commit.clock_phase}`, cls: 'text-cyan-200 bg-cyan-500/15 border-cyan-400/30' });
                        }
                    }
                    if (commit.kind === 'time_jump') {
                        diffPills.push({ label: 'Time jump', cls: 'text-violet-200 bg-violet-500/15 border-violet-400/30' });
                    }
                    return (
                        <div className="mt-3 space-y-2" data-testid="timeline-commit-actions">
                            <div className="flex items-center gap-1.5 flex-wrap">
                                <span className="text-xs text-gray-300 font-medium">
                                    #{commit.seq} · {clockLabel(commit) || commit.kind}
                                </span>
                                {diffPills.map((p, i) => (
                                    <span key={i} className={`text-3xs px-1.5 py-0.5 rounded border font-semibold ${p.cls}`}>
                                        {p.label}
                                    </span>
                                ))}
                            </div>
                            {commit.summary && (
                                <p className="text-2xs text-gray-400 leading-snug">{commit.summary}</p>
                            )}
                            <div className="flex items-center gap-2 flex-wrap">
                                <button
                                    type="button"
                                    disabled={!canFork || forkChat.isPending || forkStory.isPending}
                                    onClick={() => handleFork(commit)}
                                    className="inline-flex min-h-[44px] items-center gap-1 text-xs text-cyan-300 hover:text-cyan-200 bg-cyan-500/10 hover:bg-cyan-500/20 border border-cyan-500/20 rounded-lg px-3 disabled:opacity-40"
                                >
                                    <GitBranch size={12} /> Fork from here
                                </button>
                                <button
                                    type="button"
                                    disabled={commit.id === headId || !hasPlayVersion || rewind.isPending}
                                    onClick={() => handleRewind(commit)}
                                    className="inline-flex min-h-[44px] items-center gap-1 text-xs text-amber-300 hover:text-amber-200 bg-amber-500/10 hover:bg-amber-500/20 border border-amber-500/20 rounded-lg px-3 disabled:opacity-40"
                                >
                                    <Rewind size={12} /> Rewind here
                                </button>
                                <button
                                    type="button"
                                    disabled={commit.id === headId || !hasPlayVersion || rewind.isPending}
                                    onClick={() => setTimeLoopOpen((open) => !open)}
                                    aria-expanded={timeLoopOpen}
                                    className="inline-flex min-h-[44px] items-center gap-1 rounded-lg border border-cyan-400/20 bg-cyan-500/10 px-3 text-xs text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-40"
                                >
                                    <TimerReset size={12} /> Time loop…
                                </button>
                            </div>
                            {timeLoopOpen && commit.id !== headId && (
                                <div className="space-y-2 rounded-xl border border-cyan-400/20 bg-cyan-950/15 p-3" data-testid="timeline-time-loop-options">
                                    <label className="flex min-h-[44px] items-center gap-2 text-xs text-gray-200">
                                        <input type="checkbox" checked={retainInventory} onChange={(event) => setRetainInventory(event.target.checked)} />
                                        Retain my inventory
                                    </label>
                                    <label className="block text-xs text-gray-400">
                                        Loop note
                                        <input type="text" aria-label="Loop note" value={loopNote} onChange={(event) => setLoopNote(event.target.value)} placeholder="What will you remember?" className="mt-1 min-h-[44px] w-full rounded-lg border border-white/10 bg-gray-800/60 px-3 text-sm text-gray-100 placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50" />
                                    </label>
                                    <div className="flex flex-wrap gap-2">
                                        <button type="button" onClick={() => handleRewind(commit, true)} disabled={!hasPlayVersion || rewind.isPending} className="min-h-[44px] rounded-lg border border-cyan-300/25 bg-cyan-400/15 px-3 text-sm font-semibold text-cyan-100 hover:bg-cyan-400/25 disabled:opacity-40">Start time loop</button>
                                        <button type="button" onClick={() => setTimeLoopOpen(false)} className="min-h-[44px] rounded-lg px-3 text-sm text-gray-400 hover:text-white">Cancel</button>
                                    </div>
                                </div>
                            )}
                        </div>
                    );
                })()}
            </div>

            {isRewound && (
                <div className="mt-2 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-400/20 bg-amber-500/5 px-3 py-2.5">
                    <p className="text-xs text-amber-200/90">HEAD is behind the tip. The original future remains preserved.</p>
                    {isChat && timeline.chat_id && (
                        <button type="button" onClick={handleForkHere} disabled={!hasPlayVersion || forkHere.isPending} className="min-h-[44px] rounded-lg border border-amber-300/25 bg-amber-400/10 px-3 text-xs font-semibold text-amber-100 hover:bg-amber-400/20 disabled:opacity-50">
                            {forkHere.isPending ? 'Opening path…' : 'Continue on a new path'}
                        </button>
                    )}
                </div>
            )}

            {!isRewound && (
                <div className="mt-3" data-testid="timeline-time-jump">
                    {!jumpOpen ? (
                            <button type="button" onClick={() => setJumpOpen(true)} disabled={!hasPlayVersion} className="flex min-h-[44px] items-center gap-1.5 text-xs text-violet-300 hover:text-violet-200 bg-violet-500/10 hover:bg-violet-500/20 border border-violet-500/20 rounded-lg px-3 py-1.5 disabled:opacity-40">
                            <TimerReset size={12} /> Time jump…
                        </button>
                    ) : (
                        <div className="flex items-end gap-2 flex-wrap rounded-xl border border-violet-500/20 bg-violet-500/5 px-3 py-2">
                            <label className="text-xs text-gray-400">{cal.day_noun || 'Day'}<input type="number" min="1" aria-label="Jump day" value={jumpDay} onChange={(e) => setJumpDay(e.target.value)} className="ml-2 w-20 bg-gray-800/60 border border-white/10 rounded-lg px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:ring-2 focus:ring-violet-500/50" /></label>
                            <label className="text-xs text-gray-400">Phase<select aria-label="Jump phase" value={jumpPhase} onChange={(e) => setJumpPhase(e.target.value)} className="ml-2 bg-gray-800/60 border border-white/10 rounded-lg px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:ring-2 focus:ring-violet-500/50"><option value="">Keep time of day</option>{(cal.phases || []).map((p) => (<option key={p.name} value={p.name}>{p.name}</option>))}</select></label>
                            <label className="flex-1 min-w-[160px] text-xs text-gray-400">Note<input type="text" aria-label="Jump note" value={jumpSummary} onChange={(e) => setJumpSummary(e.target.value)} placeholder="Three winters later…" className="ml-2 w-full bg-gray-800/60 border border-white/10 rounded-lg px-2 py-1.5 text-sm text-gray-100 placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-violet-500/50" /></label>
                            <button type="button" onClick={handleTimeJump} disabled={timeJump.isPending || !hasPlayVersion} className="min-h-[44px] text-xs font-medium text-violet-200 hover:text-white bg-violet-500/20 hover:bg-violet-500/30 border border-violet-500/30 rounded-lg px-3 py-1.5 disabled:opacity-40">{timeJump.isPending ? 'Jumping…' : 'Jump'}</button>
                            <button type="button" onClick={() => setJumpOpen(false)} className="min-h-[44px] px-3 text-sm text-gray-400 hover:text-white">Cancel</button>
                        </div>
                    )}
                </div>
            )}

            {forks.length > 0 && (
                <div className="mt-3 pt-3 border-t border-white/5" data-testid="timeline-forks">
                    <h5 className="text-xs font-semibold text-gray-500 uppercase tracking-widest mb-1.5 flex items-center gap-1.5">
                        <GitBranch size={11} /> Forks
                    </h5>
                    <ul className="space-y-1">
                        {forks.map((fork) => (
                            <li key={fork.timeline_id} className="text-xs">
                                {fork.chat_id ? (
                                    <Link to={`/chat/${fork.chat_id}${fork.branch_id ? `?branch=${fork.branch_id}` : ''}`} className="text-cyan-300 hover:text-cyan-200">{fork.name}</Link>
                                ) : fork.story_id ? (
                                    <Link to={`/story/${fork.story_id}`} className="text-cyan-300 hover:text-cyan-200">{fork.name}</Link>
                                ) : (
                                    <span className="text-gray-300">{fork.name}</span>
                                )}
                                <span className="text-gray-600"> · {fork.kind} fork</span>
                            </li>
                        ))}
                    </ul>
                </div>
            )}
        </div>
    );
}
