import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    BookOpen,
    Clock,
    ExternalLink,
    GitBranch,
    GitCommit,
    GitMerge,
    MapPin,
    MessageSquare,
    RotateCcw,
    Sparkles,
} from 'lucide-react';
import toast from 'react-hot-toast';
import { useQueryClient } from '@tanstack/react-query';
import { useWorldTimelineGraph } from '../../hooks/useWorlds';
import { invalidateTimelineReaders } from '../../hooks/useTimeline';
import { api } from '../../api';
import { formatWorldClock, resolveCalendar } from '../../utils/worldClock';
import { QueryErrorState } from '../common/QueryState';
import TimelineMergeModal from './TimelineMergeModal';

const LANE_HEIGHT = 76;
const NODE_SPACING = 84;
const LEFT_PAD = 210;
const TOP_PAD = 42;

const KIND_STYLES = {
    system: { fill: '#475569', stroke: '#cbd5e1', label: 'Genesis' },
    chat_turn: { fill: '#0891b2', stroke: '#67e8f9', label: 'Live Turn' },
    narrative_beat: { fill: '#7c3aed', stroke: '#c4b5fd', label: 'Narrative Beat' },
    story_beat: { fill: '#4f46e5', stroke: '#a5b4fc', label: 'Story Beat' },
    travel: { fill: '#059669', stroke: '#6ee7b7', label: 'Travel' },
    world_pulse: { fill: '#0d9488', stroke: '#5eead4', label: 'World Pulse' },
    world_tick: { fill: '#d97706', stroke: '#fcd34d', label: 'World Tick' },
    time_jump: { fill: '#db2777', stroke: '#f9a8d4', label: 'Time Jump' },
    merge: { fill: '#9333ea', stroke: '#d8b4fe', label: 'Merge' },
};

export default function WorldTimelineGraph({ worldId, worldName = 'World' }) {
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    // Timeline writes rewrite chat/story readers; local refetch alone left
    // open transcripts/clocks on pre-write data (STATE_MANAGEMENT §5).
    const afterTimelineWrite = () => {
        invalidateTimelineReaders(queryClient);
        refetch();
    };
    const { data, isLoading, isError, error, refetch } = useWorldTimelineGraph(worldId);
    const [selectedCommit, setSelectedCommit] = useState(null);
    const [selectedLane, setSelectedLane] = useState(null);
    const [mergeConfig, setMergeConfig] = useState(null);
    const [promotePreview, setPromotePreview] = useState(null);
    const [activeArc, setActiveArc] = useState('all');
    const scrollRef = useRef(null);

    const scrollToHead = () => {
        if (scrollRef.current) {
            scrollRef.current.scrollTo({ left: scrollRef.current.scrollWidth, behavior: 'smooth' });
        }
    };
    const [busyAction, setBusyAction] = useState(null);

    const timelines = useMemo(() => data?.timelines || [], [data?.timelines]);
    const edges = data?.edges || [];
    const cal = useMemo(() => resolveCalendar({ calendar: data?.calendar }), [data?.calendar]);

    const daysPerYear = cal.days_per_year || 360;
    const totalCommitsCount = useMemo(
        () => timelines.reduce((sum, l) => sum + (l.commits?.length || 0), 0),
        [timelines]
    );
    const arcOptions = useMemo(() => {
        if (totalCommitsCount <= 12) return [];
        const bands = new Map();
        for (const lane of timelines) {
            for (const c of lane.commits || []) {
                const d = Number(c.clock_day || 1);
                const yr = Math.floor((Math.max(1, d) - 1) / daysPerYear) + 1;
                const dInYear = ((Math.max(1, d) - 1) % daysPerYear) + 1;
                const q = Math.floor((dInYear - 1) / 90);
                const startD = q * 90 + 1;
                const endD = Math.min(daysPerYear, (q + 1) * 90);
                const key = `y${yr}-q${q}`;
                if (!bands.has(key)) {
                    const rawNoun = cal.day_noun || 'Day';
                    const pluralNoun = /(?:ch|sh|s|x|z)$/i.test(rawNoun) ? `${rawNoun}es` : `${rawNoun}s`;
                    bands.set(key, {
                        key,
                        label: `Y${yr} · ${pluralNoun} ${startD}–${endD}`,
                        minDay: (yr - 1) * daysPerYear + startD,
                        maxDay: (yr - 1) * daysPerYear + endD,
                        count: 0,
                    });
                }
                bands.get(key).count += 1;
            }
        }
        return Array.from(bands.values()).sort((a, b) => a.minDay - b.minDay);
    }, [timelines, totalCommitsCount, daysPerYear, cal.day_noun]);

    const visibleTimelines = useMemo(() => {
        if (activeArc === 'all' || arcOptions.length === 0) return timelines;
        const band = arcOptions.find((a) => a.key === activeArc);
        if (!band) return timelines;
        return timelines.map((lane) => ({
            ...lane,
            commits: (lane.commits || []).filter((c) => {
                const d = Number(c.clock_day || 1);
                return d >= band.minDay && d <= band.maxDay;
            }),
        }));
    }, [timelines, activeArc, arcOptions]);

    // Compute (x, y) coordinates for every commit in left-to-right Git lanes
    const layout = useMemo(() => {
        const coords = new Map();
        const commitById = new Map();
        const laneById = new Map();
        let maxX = LEFT_PAD + 320;

        visibleTimelines.forEach((lane, laneIdx) => {
            laneById.set(lane.id, lane);
            const y = TOP_PAD + laneIdx * LANE_HEIGHT;
            // Offset forked lanes so they visually start under their fork parent commit
            let startOffset = 0;
            if (lane.forked_from_commit_id && coords.has(lane.forked_from_commit_id)) {
                const parentPt = coords.get(lane.forked_from_commit_id);
                startOffset = Math.max(0, Math.round((parentPt.x - LEFT_PAD) / NODE_SPACING));
            }
            (lane.commits || []).forEach((commit, idx) => {
                const x = LEFT_PAD + (startOffset + idx) * NODE_SPACING;
                coords.set(commit.id, { x, y, lane, commit });
                commitById.set(commit.id, commit);
                if (x + 100 > maxX) maxX = x + 100;
            });
        });

        const height = Math.max(220, TOP_PAD * 2 + visibleTimelines.length * LANE_HEIGHT);
        return { coords, commitById, laneById, width: maxX, height };
    }, [visibleTimelines]);

    useEffect(() => {
        if (scrollRef.current && scrollRef.current.scrollWidth > scrollRef.current.clientWidth) {
            scrollRef.current.scrollLeft = scrollRef.current.scrollWidth;
        }
    }, [layout.width]);

    const handleRewind = async (lane, commit, mode = 'standard') => {
        if (busyAction) return;
        setBusyAction(mode === 'time_loop' ? 'time-loop' : 'rewind');
        try {
            await api.post(`/api/v2/timelines/${lane.id}/rewind`, {
                commit_id: commit.id,
                mode,
                retain_inventory: mode === 'time_loop',
            });
            toast.success(
                mode === 'time_loop'
                    ? `Time Loop triggered on "${lane.name}" back to #${commit.seq} (persona retains memories)`
                    : `Rewound "${lane.name}" to #${commit.seq}`
            );
            afterTimelineWrite();
        } catch (err) {
            toast.error(err?.message || 'Failed to rewind timeline');
        } finally {
            setBusyAction(null);
        }
    };

    const handleSaveTransferCheckpoint = async (lane, commit, launchMode = null) => {
        if (busyAction) return;
        setBusyAction(launchMode ? `transfer-${launchMode}` : 'transfer');
        try {
            const res = await api.post(`/api/v2/timelines/${lane.id}/transfer-scenario`, {
                commit_id: commit.id,
                launch_mode: launchMode,
            });
            toast.success(
                launchMode
                    ? `Transferred timeline into ${launchMode === 'story' ? 'Story' : 'Chat'} mode`
                    : 'Saved Transfer Scenario checkpoint to World Hub'
            );
            afterTimelineWrite();
            if (launchMode === 'story' && res?.launched?.story_id) {
                navigate(`/story/${res.launched.story_id}`);
            } else if (launchMode === 'chat' && res?.launched?.chat_id) {
                navigate(`/chat/${res.launched.chat_id}`);
            }
        } catch (err) {
            toast.error(err?.message || 'Failed to create transfer checkpoint');
        } finally {
            setBusyAction(null);
        }
    };

    const handleOpenPromotePreview = async (lane, commit) => {
        if (busyAction) return;
        setBusyAction('promote-preview');
        try {
            const preview = await api.get(`/api/v2/timelines/${lane.id}/promote-to-canon/preview?commit_id=${encodeURIComponent(commit.id)}`);
            setPromotePreview({ lane, commit, preview });
        } catch (err) {
            toast.error(err?.message || 'Failed to preview canon diff');
        } finally {
            setBusyAction(null);
        }
    };

    const handlePromoteToCanon = async (lane, commit) => {
        if (busyAction) return;
        setBusyAction('promote-canon');
        try {
            const res = await api.post(`/api/v2/timelines/${lane.id}/promote-to-canon`, {
                commit_id: commit.id,
            });
            toast.success(
                `Promoted "${lane.name}" (#${commit.seq}) to World Canon${res?.clock?.label ? ` · ${res.clock.label}` : ''}`
            );
            setPromotePreview(null);
            afterTimelineWrite();
        } catch (err) {
            toast.error(err?.message || 'Failed to promote timeline to canon');
        } finally {
            setBusyAction(null);
        }
    };

    const handleForkChat = async (lane, commit) => {
        if (busyAction) return;
        setBusyAction('fork-chat');
        try {
            const chat = await api.post('/api/v2/chats', {
                name: `${lane.name} (Branch #${commit.seq})`,
                world_id: worldId,
                fork_from_commit_id: commit.id,
            });
            toast.success('Branched new Chat timeline');
            afterTimelineWrite();
            if (chat?.id) navigate(`/chat/${chat.id}`);
        } catch (err) {
            toast.error(err?.message || 'Failed to branch chat timeline');
        } finally {
            setBusyAction(null);
        }
    };

    const handleOpenOwner = (lane) => {
        if (lane.kind === 'chat' && lane.chat_id) {
            navigate(`/chat/${lane.chat_id}`);
        } else if (lane.kind === 'story' && lane.story_id) {
            navigate(`/story/${lane.story_id}`);
        }
    };

    if (isLoading) {
        return <div className="rounded-2xl border border-white/10 bg-gray-900/50 p-8 text-center text-sm text-gray-400">Loading timeline graph…</div>;
    }

    if (isError) {
        return <QueryErrorState noun="timeline graph" error={error} onRetry={refetch} />;
    }

    if (timelines.length === 0) {
        return (
            <div className="rounded-2xl border border-white/10 bg-gray-900/50 p-10 text-center space-y-3">
                <GitBranch size={28} className="mx-auto text-cyan-400/60" />
                <div className="text-sm font-semibold text-white">No timelines in {worldName} yet</div>
                <p className="text-xs text-gray-400 max-w-md mx-auto">
                    Start a new Chat or Story anchored in this world to watch its multiverse timeline branch and grow here.
                </p>
            </div>
        );
    }

    const otherLanes = selectedLane ? timelines.filter((t) => t.id !== selectedLane.id) : [];

    return (
        <div className="space-y-4" data-testid="world-timeline-graph">
            {/* Legend */}
            <div className="flex items-center justify-between gap-3 flex-wrap text-xs">
                <div className="flex items-center gap-3 flex-wrap">
                    {Object.entries(KIND_STYLES).map(([kind, st]) => (
                        <span key={kind} className="inline-flex items-center gap-1.5 text-gray-400">
                            <span className="w-2.5 h-2.5 rounded-full border" style={{ backgroundColor: st.fill, borderColor: st.stroke }} />
                            {st.label}
                        </span>
                    ))}
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-2xs text-gray-500">Click any commit node to inspect, rewind, fork, or merge</span>
                    {layout.width > 900 && (
                        <button
                            type="button"
                            onClick={scrollToHead}
                            className="px-2 py-0.5 rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/30 text-2xs font-medium text-cyan-200 transition-colors"
                        >
                            Jump to HEAD →
                        </button>
                    )}
                </div>
            </div>

            {arcOptions.length > 1 && (
                <div className="flex items-center gap-1.5 flex-wrap">
                    <button
                        type="button"
                        onClick={() => setActiveArc('all')}
                        className={`px-2.5 py-1 rounded-full text-2xs font-medium transition-colors ${
                            activeArc === 'all'
                                ? 'bg-white/15 text-white'
                                : 'bg-white/[0.04] text-gray-400 hover:text-white hover:bg-white/[0.08]'
                        }`}
                    >
                        All ({totalCommitsCount})
                    </button>
                    {arcOptions.map((arc) => (
                        <button
                            key={arc.key}
                            type="button"
                            onClick={() => setActiveArc(arc.key)}
                            style={activeArc === arc.key ? { backgroundColor: 'var(--world-accent-soft, rgba(34,211,238,0.16))', color: 'var(--world-accent, #cffafe)' } : undefined}
                            className={`px-2.5 py-1 rounded-full text-2xs font-medium transition-colors ${
                                activeArc === arc.key
                                    ? ''
                                    : 'bg-white/[0.04] text-gray-400 hover:text-white hover:bg-white/[0.08]'
                            }`}
                        >
                            {arc.label} ({arc.count})
                        </button>
                    ))}
                </div>
            )}

            {/* Pinned lane labels + horizontally scrollable Git lane SVG */}
            <div className="rounded-2xl border border-white/10 bg-gray-950/80 flex overflow-hidden">
                <div
                    className="relative shrink-0 border-r border-white/10 bg-gray-950/95 z-10"
                    style={{ width: `${LEFT_PAD - 16}px`, height: `${layout.height}px` }}
                >
                    {visibleTimelines.map((lane, laneIdx) => {
                        const y = TOP_PAD + laneIdx * LANE_HEIGHT;
                        const isChat = lane.kind === 'chat';
                        return (
                            <button
                                key={lane.id}
                                type="button"
                                onClick={() => handleOpenOwner(lane)}
                                style={{ top: `${y - 22}px`, height: '44px' }}
                                className="absolute left-3 right-3 text-left px-2.5 py-1 rounded-xl bg-gray-900/90 hover:bg-gray-800 border border-white/10 transition-colors flex items-center gap-2 overflow-hidden"
                                title={`Open ${lane.name}`}
                            >
                                {isChat ? (
                                    <MessageSquare size={13} className="text-cyan-400 shrink-0" />
                                ) : (
                                    <BookOpen size={13} className="text-indigo-400 shrink-0" />
                                )}
                                <span className="min-w-0 flex-1">
                                    <span className="block text-xs font-semibold text-gray-100 truncate">{lane.name}</span>
                                    <span className="block text-2xs text-gray-400 truncate">
                                        {activeArc !== 'all'
                                            ? `${(lane.commits || []).length} / ${lane.commit_count} commits`
                                            : `${lane.commit_count} ${lane.commit_count === 1 ? 'commit' : 'commits'}`}
                                        {' · '}{lane.kind}
                                    </span>
                                </span>
                            </button>
                        );
                    })}
                </div>
                <div className="relative flex-1 min-w-0">
                    <div className="pointer-events-none absolute inset-y-0 left-0 w-8 bg-gradient-to-r from-gray-950/90 to-transparent z-[5]" aria-hidden="true" />
                    <div ref={scrollRef} className="overflow-x-auto custom-scrollbar pl-2">
                    <svg
                        width={Math.max(360, layout.width - (LEFT_PAD - 36))}
                        height={layout.height}
                        viewBox={`${LEFT_PAD - 36} 0 ${Math.max(360, layout.width - (LEFT_PAD - 36))} ${layout.height}`}
                        className="block min-w-full"
                    >
                        {/* Horizontal lane rails */}
                        {visibleTimelines.map((lane, laneIdx) => {
                            const y = TOP_PAD + laneIdx * LANE_HEIGHT;
                            const isChat = lane.kind === 'chat';
                            const laneColor = isChat ? '#22d3ee' : '#818cf8';
                            return (
                                <line
                                    key={lane.id}
                                    x1={LEFT_PAD - 36}
                                    y1={y}
                                    x2={layout.width - 24}
                                    y2={y}
                                    stroke={laneColor}
                                    strokeOpacity="0.18"
                                    strokeWidth="2"
                                />
                            );
                        })}

                    {/* Intra-lane commit connectors */}
                    {visibleTimelines.map((lane) =>
                        (lane.commits || []).slice(1).map((commit, idx) => {
                            const prev = lane.commits[idx];
                            const p1 = layout.coords.get(prev.id);
                            const p2 = layout.coords.get(commit.id);
                            if (!p1 || !p2) return null;
                            const faded = commit.is_abandoned_future;
                            return (
                                <line
                                    key={`seg-${prev.id}-${commit.id}`}
                                    x1={p1.x}
                                    y1={p1.y}
                                    x2={p2.x}
                                    y2={p2.y}
                                    stroke={lane.kind === 'chat' ? '#22d3ee' : '#818cf8'}
                                    strokeOpacity={faded ? 0.25 : 0.7}
                                    strokeWidth="2.5"
                                    strokeDasharray={faded ? '4 4' : undefined}
                                />
                            );
                        })
                    )}

                    {/* Cross-lane Bezier fork & merge curves */}
                    {edges.map((edge, idx) => {
                        const fromPt = layout.coords.get(edge.from_commit_id);
                        const toPt = layout.coords.get(edge.to_commit_id);
                        if (!fromPt || !toPt) return null;
                        const midX = (fromPt.x + toPt.x) / 2;
                        const d = `M ${fromPt.x} ${fromPt.y} C ${midX} ${fromPt.y}, ${midX} ${toPt.y}, ${toPt.x} ${toPt.y}`;
                        const isMerge = edge.kind === 'merge';
                        return (
                            <path
                                key={`edge-${idx}`}
                                d={d}
                                fill="none"
                                stroke={isMerge ? '#c084fc' : '#38bdf8'}
                                strokeWidth={isMerge ? 2.5 : 2}
                                strokeDasharray={isMerge ? undefined : '5 3'}
                                strokeOpacity="0.85"
                            />
                        );
                    })}

                    {/* Commit Nodes */}
                    {visibleTimelines.map((lane) =>
                        (lane.commits || []).map((commit) => {
                            const pt = layout.coords.get(commit.id);
                            if (!pt) return null;
                            const st = KIND_STYLES[commit.kind] || KIND_STYLES.chat_turn;
                            const isSelected = selectedCommit?.id === commit.id;
                            const faded = commit.is_abandoned_future;
                            return (
                                <g
                                    key={commit.id}
                                    onClick={() => {
                                        setSelectedCommit(commit);
                                        setSelectedLane(lane);
                                    }}
                                    className="cursor-pointer"
                                    opacity={faded ? 0.42 : 1}
                                >
                                    {commit.is_head && (
                                        <circle
                                            cx={pt.x}
                                            cy={pt.y}
                                            r="17"
                                            fill="none"
                                            stroke="#22d3ee"
                                            strokeWidth="2"
                                            strokeDasharray="3 2"
                                        />
                                    )}
                                    <circle
                                        cx={pt.x}
                                        cy={pt.y}
                                        r={isSelected ? 13 : 10}
                                        fill={st.fill}
                                        stroke={isSelected ? '#ffffff' : st.stroke}
                                        strokeWidth={isSelected ? 3 : 2}
                                    />
                                    <text
                                        x={pt.x}
                                        y={pt.y + 3.5}
                                        textAnchor="middle"
                                        fill="#ffffff"
                                        fontSize="9"
                                        fontWeight="700"
                                    >
                                        {commit.seq}
                                    </text>
                                    {commit.is_head && (
                                        <g>
                                            <rect
                                                x={pt.x - 18}
                                                y={pt.y - 31}
                                                width={36}
                                                height={13}
                                                rx={4}
                                                fill="#090d16"
                                                fillOpacity="0.92"
                                            />
                                            <text
                                                x={pt.x}
                                                y={pt.y - 21}
                                                textAnchor="middle"
                                                fill="#67e8f9"
                                                fontSize="9"
                                                fontWeight="700"
                                            >
                                                HEAD
                                            </text>
                                        </g>
                                    )}
                                    {commit.clock_day != null && (
                                        <text
                                            x={pt.x}
                                            y={pt.y + 25}
                                            textAnchor="middle"
                                            fill="#94a3b8"
                                            fontSize="9"
                                        >
                                            {cal.day_noun[0]}{commit.clock_day}{' '}
                                            {typeof commit.clock_tick === 'number'
                                                ? `${String(Math.floor(commit.clock_tick / (cal.minutes_per_hour || 60))).padStart(2, '0')}:${String(commit.clock_tick % (cal.minutes_per_hour || 60)).padStart(2, '0')}`
                                                : (commit.clock_phase || '')}
                                        </text>
                                    )}
                                </g>
                            );
                        })
                    )}
                </svg>
                    </div>
                </div>
            </div>

            {/* Selected Commit Inspector */}
            {selectedCommit && selectedLane && (
                <div className="rounded-2xl border border-cyan-500/25 bg-gray-900/85 p-5 space-y-4">
                    <div className="flex items-start justify-between gap-3 flex-wrap">
                        <div className="space-y-1">
                            <div className="flex items-center gap-2 text-xs text-cyan-300 font-semibold">
                                <GitCommit size={14} />
                                <span>{selectedLane.name}</span>
                                <span className="text-white/25">·</span>
                                <span>Commit #{selectedCommit.seq}</span>
                                <span className="px-2 py-0.5 rounded-full bg-white/10 text-2xs uppercase text-gray-200">
                                    {selectedCommit.kind}
                                </span>
                                {selectedCommit.is_head && (
                                    <span className="px-2 py-0.5 rounded-full bg-cyan-500/20 text-2xs uppercase text-cyan-200 border border-cyan-400/30">
                                        HEAD
                                    </span>
                                )}
                            </div>
                            <p className="text-sm text-white font-medium">
                                {selectedCommit.summary || 'Timeline checkpoint'}
                            </p>
                            <div className="flex items-center gap-4 text-xs text-gray-400 flex-wrap">
                                {selectedCommit.clock_day != null && (
                                    <span className="inline-flex items-center gap-1">
                                        <Clock size={12} className="text-cyan-400" />
                                        {formatWorldClock(cal, selectedCommit.clock_day, selectedCommit.clock_tick ?? null, selectedCommit.clock_phase)}
                                    </span>
                                )}
                                {selectedCommit.clock_location_label && (
                                    <span className="inline-flex items-center gap-1">
                                        <MapPin size={12} className="text-emerald-400" />
                                        {selectedCommit.clock_location_label}
                                    </span>
                                )}
                                {(selectedCommit.parent_commit_ids || []).length >= 2 && (
                                    <span className="inline-flex items-center gap-1 text-purple-300">
                                        <GitMerge size={12} /> Two-parent merge commit
                                    </span>
                                )}
                            </div>
                        </div>

                        <div className="flex items-center gap-2 flex-wrap">
                            <button
                                type="button"
                                onClick={() => handleOpenOwner(selectedLane)}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white/10 hover:bg-white/15 text-xs font-medium text-white"
                            >
                                <ExternalLink size={12} /> Open {selectedLane.kind === 'story' ? 'Story' : 'Chat'}
                            </button>
                            {!selectedCommit.is_head && (
                                <>
                                    <button
                                        type="button"
                                        disabled={busyAction === 'rewind'}
                                        onClick={() => handleRewind(selectedLane, selectedCommit, 'standard')}
                                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-amber-500/20 hover:bg-amber-500/30 border border-amber-400/30 text-xs font-semibold text-amber-200"
                                    >
                                        <RotateCcw size={12} /> Rewind HEAD
                                    </button>
                                    <button
                                        type="button"
                                        disabled={busyAction === 'time-loop'}
                                        onClick={() => handleRewind(selectedLane, selectedCommit, 'time_loop')}
                                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-pink-500/20 hover:bg-pink-500/30 border border-pink-400/30 text-xs font-semibold text-pink-200"
                                        title="Reset world state back here while your Persona retains future memories, skills, and inventory"
                                    >
                                        <RotateCcw size={12} /> Time Loop Here
                                    </button>
                                </>
                            )}
                            <button
                                type="button"
                                disabled={busyAction === 'transfer'}
                                onClick={() => handleSaveTransferCheckpoint(selectedLane, selectedCommit, null)}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-emerald-500/20 hover:bg-emerald-500/30 border border-emerald-400/30 text-xs font-semibold text-emerald-200"
                                title="Save a reusable Transfer Scenario checkpoint at this commit"
                            >
                                <GitBranch size={12} /> Save Checkpoint
                            </button>
                            <button
                                type="button"
                                disabled={busyAction === 'transfer-story' || busyAction === 'transfer-chat'}
                                onClick={() =>
                                    handleSaveTransferCheckpoint(
                                        selectedLane,
                                        selectedCommit,
                                        selectedLane.kind === 'story' ? 'chat' : 'story'
                                    )
                                }
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-indigo-500/20 hover:bg-indigo-500/30 border border-indigo-400/30 text-xs font-semibold text-indigo-200"
                            >
                                {selectedLane.kind === 'story' ? <MessageSquare size={12} /> : <BookOpen size={12} />}
                                {selectedLane.kind === 'story' ? 'Transfer to Chat' : 'Transfer to Story'}
                            </button>
                            <button
                                type="button"
                                disabled={busyAction === 'promote-canon' || busyAction === 'promote-preview'}
                                onClick={() => handleOpenPromotePreview(selectedLane, selectedCommit)}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-yellow-500/20 hover:bg-yellow-500/30 border border-yellow-400/30 text-xs font-semibold text-yellow-200"
                                title="Preview and promote this commit's lived state (clock, location, cast defaults) into the base World as new canon"
                            >
                                <Sparkles size={12} /> Promote to Canon
                            </button>
                            <button
                                type="button"
                                disabled={busyAction === 'fork-chat'}
                                onClick={() => handleForkChat(selectedLane, selectedCommit)}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/30 text-xs font-semibold text-cyan-200"
                            >
                                <GitBranch size={12} /> Fork Chat
                            </button>
                            {otherLanes.length > 0 && (
                                <button
                                    type="button"
                                    onClick={() => setMergeConfig({ target: otherLanes[0], source: selectedLane, commit: selectedCommit })}
                                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-purple-500/20 hover:bg-purple-500/30 border border-purple-400/30 text-xs font-semibold text-purple-200"
                                >
                                    <GitMerge size={12} /> Merge into “{otherLanes[0].name}”
                                </button>
                            )}
                        </div>
                    </div>
                </div>
            )}

            <TimelineMergeModal
                isOpen={Boolean(mergeConfig)}
                onClose={() => setMergeConfig(null)}
                targetTimeline={mergeConfig?.target}
                sourceTimeline={mergeConfig?.source}
                sourceCommit={mergeConfig?.commit}
                onMerged={() => afterTimelineWrite()}
            />

            {promotePreview && (
                <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
                    <div className="w-full max-w-lg rounded-2xl border border-yellow-400/25 bg-gray-900 p-5 shadow-2xl space-y-4">
                        <div className="flex items-center gap-2 text-yellow-200 font-semibold text-sm">
                            <Sparkles size={15} />
                            <span>Promote to World Canon — {promotePreview.lane.name} (#{promotePreview.commit.seq})</span>
                        </div>
                        <div className="space-y-3 text-xs max-h-72 overflow-y-auto pr-1">
                            <div className="rounded-xl bg-white/[0.03] border border-white/10 p-3 space-y-1">
                                <div className="text-2xs uppercase tracking-wider text-gray-400 font-semibold">World Clock</div>
                                <div className="text-gray-200">
                                    {promotePreview.preview?.scenario ? (
                                        <span>
                                            {cal.day_noun || 'Day'} {promotePreview.preview.scenario.day_before ?? 1} · {promotePreview.preview.scenario.phase_before || '—'}
                                            <span className="text-yellow-300 mx-1.5">→</span>
                                        </span>
                                    ) : null}
                                    <span className="font-semibold text-white">{promotePreview.preview?.clock_after?.label}</span>
                                </div>
                            </div>
                            {(promotePreview.preview?.character_changes || []).length > 0 && (
                                <div className="rounded-xl bg-white/[0.03] border border-white/10 p-3 space-y-1.5">
                                    <div className="text-2xs uppercase tracking-wider text-gray-400 font-semibold">Character Defaults ({promotePreview.preview.character_changes.length})</div>
                                    {promotePreview.preview.character_changes.map((c) => (
                                        <div key={c.id} className="text-gray-300 flex flex-col">
                                            <span className="font-semibold text-white">{c.name}</span>
                                            <span className="text-2xs text-gray-400">
                                                {c.location_before || '—'} ({c.time_before || '—'}) <span className="text-yellow-300">→</span> {c.location_after || '—'} ({c.time_after || '—'})
                                            </span>
                                        </div>
                                    ))}
                                </div>
                            )}
                            {(promotePreview.preview?.location_changes || []).length > 0 && (
                                <div className="rounded-xl bg-white/[0.03] border border-white/10 p-3 space-y-1.5">
                                    <div className="text-2xs uppercase tracking-wider text-gray-400 font-semibold">Location Atmospheres ({promotePreview.preview.location_changes.length})</div>
                                    {promotePreview.preview.location_changes.map((l) => (
                                        <div key={l.id} className="text-gray-300">
                                            <span className="font-semibold text-white">{l.name}</span>
                                            <div className="text-2xs text-gray-400 line-clamp-2">{l.atmosphere_before || '—'} <span className="text-yellow-300">→</span> {l.atmosphere_after}</div>
                                        </div>
                                    ))}
                                </div>
                            )}
                            {(promotePreview.preview?.character_changes || []).length === 0 && (promotePreview.preview?.location_changes || []).length === 0 && (
                                <p className="text-gray-400">Updates the primary scenario start clock/state snapshot with no character or location text diffs.</p>
                            )}
                        </div>
                        <div className="flex items-center justify-end gap-2">
                            <button
                                type="button"
                                onClick={() => setPromotePreview(null)}
                                className="px-3 py-1.5 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-gray-300"
                            >
                                Cancel
                            </button>
                            <button
                                type="button"
                                disabled={busyAction === 'promote-canon'}
                                onClick={() => handlePromoteToCanon(promotePreview.lane, promotePreview.commit)}
                                className="px-3.5 py-1.5 rounded-xl bg-yellow-500/80 hover:bg-yellow-400 text-slate-950 text-xs font-bold disabled:opacity-50"
                            >
                                {busyAction === 'promote-canon' ? 'Promoting...' : 'Confirm Promote'}
                            </button>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}
