import React, { useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { QueryClientContext } from '@tanstack/react-query';
import clsx from 'clsx';
import toast from 'react-hot-toast';
import {
    Clock,
    CloudFog,
    CloudRain,
    CloudSnow,
    Compass,
    ExternalLink,
    Globe2,
    Loader2,
    MapPin,
    Moon,
    Sun,
    Sunrise,
    Sunset,
    Users,
    Wind,
    X,
} from 'lucide-react';
import ClockDial from '../chat/WorldClock';
import { api } from '../../api';
import { formatWorldClock, resolveCalendar, tickOfPhase } from '../../utils/worldClock';
import { hasOpenEscapeDialog } from '../../hooks/useEscapeKey';
import { useWorldDashboard, useWorldPresence } from '../../hooks/useWorlds';
import { QUERY_KEYS, buildQueryKey } from '../../constants/queryKeys';

// I-5: the pill used to preview travel with hand-copied constants (25 for
// edged routes, 30 for direct) while the server charges its own (edge
// metadata travel_ticks for edged routes; flat 45 for unconnected in
// living_world_service pathfinding). Edged previews come from the
// dashboard payload; the direct fallback below must mirror the server's
// flat 45, never a client-side number that disagrees with the charge.
const DEFAULT_TRAVEL_TICKS_PREVIEW = 30;
const DIRECT_TRAVEL_TICKS_PREVIEW = 45;

function PhaseIcon({ phase, size = 12, className = '' }) {
    const low = String(phase || '').toLowerCase();
    if (low.includes('dawn') || low.includes('sunrise')) return <Sunrise size={size} className={clsx('text-amber-300', className)} />;
    if (low.includes('evening') || low.includes('dusk') || low.includes('sunset')) return <Sunset size={size} className={clsx('text-orange-300', className)} />;
    if (low.includes('night') || low.includes('midnight')) return <Moon size={size} className={clsx('text-indigo-300', className)} />;
    return <Sun size={size} className={clsx('text-amber-200', className)} />;
}

function WeatherIcon({ weather, size = 12, className = '' }) {
    const low = String(weather || '').toLowerCase();
    if (!low || low === 'clear') return null;
    if (low.includes('rain') || low.includes('storm') || low.includes('drizzle')) return <CloudRain size={size} className={clsx('text-sky-300', className)} />;
    if (low.includes('snow') || low.includes('blizzard') || low.includes('frost')) return <CloudSnow size={size} className={clsx('text-cyan-200', className)} />;
    if (low.includes('fog') || low.includes('mist') || low.includes('overcast')) return <CloudFog size={size} className={clsx('text-slate-300', className)} />;
    if (low.includes('wind')) return <Wind size={size} className={clsx('text-teal-300', className)} />;
    return null;
}

export default function WorldStagePill({
    worldId = null,
    worlds = [],
    timelineId = null,
    locationId = null,
    locationLabel = '',
    storyTime = '',
    stateSnapshot = null,
    ownerKind = 'chat', // 'chat' | 'story'
    ownerId = null,
    onMentionCharacter,
    className = '',
}) {
    const [open, setOpen] = useState(false);
    const [busyAction, setBusyAction] = useState(null);
    const rootRef = useRef(null);
    const navigate = useNavigate();
    const queryClient = useContext(QueryClientContext);

    const snap = stateSnapshot && typeof stateSnapshot === 'object' ? stateSnapshot : {};
    const wc = snap.world_clock && typeof snap.world_clock === 'object' ? snap.world_clock : {};

    const curDay = Math.max(1, Number(wc.day) || 1);
    const curPhase = wc.time_of_day || storyTime || '';
    const curLocation = locationLabel || wc.location || '';
    const weather = snap.weather && String(snap.weather).toLowerCase() !== 'clear' ? snap.weather : null;

    // I-6: keyed React Query hooks (same keys WorldHub uses) instead of a
    // raw effect fetch. Passing null worldId while closed disables both.
    // `world`/`cal` need the dashboard, and curPhase/curTick derive from
    // the calendar — so resolve the calendar from the dashboard world
    // first, then derive the phase/tick the presence query keys on.
    const { data: dashboard, isError: dashboardError } = useWorldDashboard(open ? worldId : null);
    const world = useMemo(
        () => (worlds || []).find((w) => w?.id === worldId) || dashboard?.world || null,
        [worlds, worldId, dashboard?.world],
    );
    const cal = useMemo(() => resolveCalendar(world), [world]);
    const resolvedPhase = curPhase || cal.phases?.[0]?.name || 'Evening';
    const resolvedTick = typeof wc.tick === 'number' ? wc.tick : tickOfPhase(cal, resolvedPhase);
    // Presence is keyed by the resolved tick, which needs the calendar;
    // until the world is known (props or dashboard) the tick would come
    // from the default calendar and key a wrong-tick fetch (review nit).
    const calendarKnown = Boolean(world || dashboard);
    const { data: presence, isFetching: presenceFetching } = useWorldPresence(
        open && worldId && calendarKnown ? worldId : null,
        resolvedTick,
    );
    // Settle on error too, or a failed dashboard leaves the spinner forever.
    // Gate on worldId (reviewer 2026-12-14): with no world the dashboard
    // query is disabled (data undefined, isError false) and the spinner
    // would never settle for world-less chats/stories.
    const loadingData = open && Boolean(worldId) && !dashboardError && (!dashboard || presenceFetching);
    // Downstream clock math reads the resolved phase/tick.
    const displayPhase = resolvedPhase;
    const displayTick = resolvedTick;

    const formattedClock = useMemo(
        () => formatWorldClock(cal, curDay, displayTick, displayPhase),
        [cal, curDay, displayTick, displayPhase],
    );

    const [dialTick, setDialTick] = useState(displayTick);
    useEffect(() => {
        setDialTick(displayTick);
    }, [displayTick]);

    useEffect(() => {
        if (!open) return;
        const onKey = (e) => {
            if (e.key === 'Escape' && !hasOpenEscapeDialog()) setOpen(false);
        };
        const onClickOutside = (e) => {
            if (rootRef.current && !rootRef.current.contains(e.target)) setOpen(false);
        };
        window.addEventListener('keydown', onKey);
        document.addEventListener('mousedown', onClickOutside);
        return () => {
            window.removeEventListener('keydown', onKey);
            document.removeEventListener('mousedown', onClickOutside);
        };
    }, [open]);

    const invalidateWorldStage = () => {
        if (!queryClient) return;
        if (ownerKind === 'chat') {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
            if (ownerId) {
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, ownerId) });
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, ownerId, 'timeline') });
            }
        } else {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
            if (ownerId) {
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES, ownerId) });
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES, ownerId, 'timeline') });
            }
        }
        if (worldId) {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, worldId) });
        }
    };

    const handleTimeJump = async (targetDay, targetTick, label) => {
        if (!timelineId || busyAction) return;
        setBusyAction('time');
        try {
            await api.post(`/api/v2/timelines/${timelineId}/time-jump`, {
                day: Math.max(1, targetDay),
                tick: targetTick,
                location_id: locationId || undefined,
                location_label: curLocation || undefined,
                summary: label || undefined,
            });
            toast.success(label || `Clock moved to ${formatWorldClock(cal, targetDay, targetTick)}`);
            invalidateWorldStage();
            // Presence refetches via the keyed hook once the snapshot
            // invalidation lands (curTick changes) — no manual fetch (I-6).
        } catch (err) {
            toast.error(err?.message || 'Failed to update world clock');
        } finally {
            setBusyAction(null);
        }
    };

    const handleStepMinutes = (minutes) => {
        const total = displayTick + minutes;
        const wraps = Math.floor(total / cal.ticks_per_day);
        const nextTick = ((total % cal.ticks_per_day) + cal.ticks_per_day) % cal.ticks_per_day;
        const nextDay = Math.max(1, curDay + wraps);
        handleTimeJump(nextDay, nextTick, `Advanced ${minutes >= 60 ? `+${Math.round(minutes / 60)}h` : `+${minutes}m`}`);
    };

    const handleNextPhase = () => {
        const phases = cal.phases || [];
        if (!phases.length) return handleStepMinutes(180);
        const nextBand = phases.find((p) => p.start_tick > displayTick);
        if (nextBand) {
            handleTimeJump(curDay, nextBand.start_tick, `Advanced to ${nextBand.name}`);
        } else {
            handleTimeJump(curDay + 1, phases[0].start_tick, `Advanced to ${cal.day_noun} ${curDay + 1} · ${phases[0].name}`);
        }
    };

    const handleTravel = async (destLoc) => {
        if (!timelineId || !destLoc?.id || busyAction) return;
        setBusyAction(`travel-${destLoc.id}`);
        try {
            const res = await api.post(`/api/v2/timelines/${timelineId}/travel`, {
                destination_location_id: destLoc.id,
            });
            toast.success(`Arrived at ${destLoc.name} (${res?.clock?.formatted || ''})`);
            invalidateWorldStage();
            setOpen(false);
        } catch (err) {
            toast.error(err?.message || `Could not travel to ${destLoc.name}`);
        } finally {
            setBusyAction(null);
        }
    };

    // Resolve active location row & connected destinations
    const locations = useMemo(() => dashboard?.locations || [], [dashboard?.locations]);
    const locationEdges = useMemo(() => dashboard?.location_edges || [], [dashboard?.location_edges]);
    const activeLocRow = useMemo(() => {
        if (locationId) {
            const byId = locations.find((l) => l.id === locationId);
            if (byId) return byId;
        }
        if (curLocation) {
            return locations.find((l) => l.name?.toLowerCase() === curLocation.toLowerCase()) || null;
        }
        return locations[0] || null;
    }, [locations, locationId, curLocation]);

    const connectedRoutes = useMemo(() => {
        if (!activeLocRow) return [];
        const byId = new Map(locations.map((l) => [l.id, l]));
        const routes = [];
        const seen = new Set();
        for (const e of locationEdges) {
            let destId = null;
            if (e.source_location_id === activeLocRow.id) destId = e.target_location_id;
            else if (e.target_location_id === activeLocRow.id) destId = e.source_location_id;
            if (!destId || seen.has(destId)) continue;
            const dest = byId.get(destId);
            if (!dest) continue;
            seen.add(destId);
            routes.push({
                loc: dest,
                // Dashboard payload carries the edge's real cost; only
                // fall back to the backend default constant (I-5).
                travel_ticks: e.travel_ticks || DEFAULT_TRAVEL_TICKS_PREVIEW,
                terrain: e.terrain || 'route',
            });
        }
        // Fallback: list other world locations if no explicit edges exist yet
        if (routes.length === 0) {
            for (const l of locations) {
                if (l.id !== activeLocRow.id) {
                    routes.push({ loc: l, travel_ticks: DIRECT_TRAVEL_TICKS_PREVIEW, terrain: 'direct' });
                }
            }
        }
        return routes.slice(0, 8);
    }, [activeLocRow, locations, locationEdges]);

    const presentHere = useMemo(() => {
        if (!presence?.by_location || !activeLocRow) return [];
        return presence.by_location[activeLocRow.id] || [];
    }, [presence, activeLocRow]);

    if (!curLocation && !storyTime && !worldId) return null;

    return (
        <div ref={rootRef} className={clsx('relative min-w-0', className ? className : 'inline-flex')}>
            <button
                type="button"
                onClick={() => setOpen((v) => !v)}
                aria-expanded={open}
                aria-label="Open World Clock, Travel & Present NPCs"
                data-testid="world-stage-pill"
                className={clsx(
                    'flex items-center gap-1.5 px-2.5 py-1 rounded-xl border text-2xs font-medium transition-all min-w-0 max-w-[290px] sm:max-w-[340px] shadow-sm',
                    open
                        ? 'bg-cyan-500/15 border-cyan-400/45 text-cyan-100'
                        : 'bg-gray-800/70 border-white/10 text-gray-200 hover:bg-gray-800 hover:border-cyan-400/30',
                )}
                title={`${formattedClock}${curLocation ? ` · ${curLocation}` : ''}${weather ? ` · ${weather}` : ''} — Click for Clock & Travel`}
            >
                <span className="inline-flex items-center gap-1 shrink-0">
                    <PhaseIcon phase={displayPhase} size={12} />
                    <span className="truncate max-w-[140px]">
                        {(() => {
                            const m = String(formattedClock || '').match(/(\d{1,2}:\d{2})/);
                            const hhmm = m ? ` · ${m[1]}` : '';
                            return `${cal.day_noun} ${curDay}${hhmm}`;
                        })()}
                    </span>
                </span>
                {curLocation && (
                    <>
                        <span className="text-white/20 shrink-0">·</span>
                        <span className="inline-flex items-center gap-1 min-w-0">
                            <MapPin size={11} className="text-emerald-400 shrink-0" />
                            <span className="truncate">{curLocation}</span>
                        </span>
                    </>
                )}
                {weather && (
                    <span className="hidden xl:inline-flex items-center shrink-0" title={weather}>
                        <WeatherIcon weather={weather} size={12} />
                    </span>
                )}
            </button>

            {open && (
                <div
                    role="dialog"
                    aria-label="Living World Controls"
                    data-testid="world-stage-popover"
                    className="absolute right-0 top-full mt-2 w-[360px] max-w-[94vw] rounded-2xl border border-cyan-500/25 bg-gray-900/95 backdrop-blur-xl shadow-2xl p-4 space-y-4 z-50 text-xs"
                >
                    {/* Header */}
                    <div className="flex items-center justify-between gap-2 border-b border-white/10 pb-2.5">
                        <div className="flex items-center gap-2 min-w-0">
                            <Globe2 size={14} className="text-cyan-400 shrink-0" />
                            <span className="font-bold text-white truncate">{world?.name || 'Living World'}</span>
                            {weather && (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-sky-500/15 border border-sky-400/25 text-2xs text-sky-200 shrink-0">
                                    <WeatherIcon weather={weather} size={10} />
                                    {weather}
                                </span>
                            )}
                        </div>
                        <div className="flex items-center gap-1 shrink-0">
                            {worldId && (
                                <button
                                    type="button"
                                    onClick={() => { setOpen(false); navigate(`/worlds/${worldId}`); }}
                                    className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 text-cyan-200 text-2xs font-semibold"
                                >
                                    Hub <ExternalLink size={10} />
                                </button>
                            )}
                            <button
                                type="button"
                                onClick={() => setOpen(false)}
                                aria-label="Close world popover"
                                className="p-1 text-gray-400 hover:text-white rounded"
                            >
                                <X size={13} />
                            </button>
                        </div>
                    </div>

                    {/* Interactive World Clock Dial + Quick Steps */}
                    <div className="flex items-center gap-3">
                        <ClockDial
                            cal={cal}
                            tick={dialTick}
                            onChange={(next) => setDialTick(next)}
                            size={96}
                        />
                        <div className="flex-1 space-y-2 min-w-0">
                            <div className="text-cyan-200 font-semibold leading-snug">
                                {formatWorldClock(cal, curDay, dialTick)}
                            </div>
                            {timelineId && dialTick !== displayTick && (
                                <button
                                    type="button"
                                    disabled={Boolean(busyAction)}
                                    onClick={() => handleTimeJump(curDay, dialTick)}
                                    className="w-full py-1 px-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-semibold text-2xs transition-colors"
                                >
                                    Apply Clock Time
                                </button>
                            )}
                            {timelineId && (
                                <div className="grid grid-cols-2 gap-1">
                                    <button
                                        type="button"
                                        disabled={Boolean(busyAction)}
                                        onClick={() => handleStepMinutes(15)}
                                        className="py-1 px-2 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-gray-200 text-2xs font-medium"
                                    >
                                        +15m
                                    </button>
                                    <button
                                        type="button"
                                        disabled={Boolean(busyAction)}
                                        onClick={() => handleStepMinutes(60)}
                                        className="py-1 px-2 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-gray-200 text-2xs font-medium"
                                    >
                                        +1 Hour
                                    </button>
                                    <button
                                        type="button"
                                        disabled={Boolean(busyAction)}
                                        onClick={handleNextPhase}
                                        className="py-1 px-2 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 border border-amber-400/25 text-amber-200 text-2xs font-medium"
                                    >
                                        Next Phase
                                    </button>
                                    <button
                                        type="button"
                                        disabled={Boolean(busyAction)}
                                        onClick={() => handleTimeJump(curDay + 1, displayTick, `Skipped to ${cal.day_noun} ${curDay + 1}`)}
                                        className="py-1 px-2 rounded-lg bg-indigo-500/15 hover:bg-indigo-500/25 border border-indigo-400/25 text-indigo-200 text-2xs font-medium"
                                    >
                                        +1 {cal.day_noun}
                                    </button>
                                </div>
                            )}
                        </div>
                    </div>

                    {/* Connected Travel Routes */}
                    {loadingData ? (
                        <div className="flex items-center justify-center py-3 text-gray-400 gap-2">
                            <Loader2 size={13} className="animate-spin" /> Loading locations &amp; schedules…
                        </div>
                    ) : (
                        <>
                            {connectedRoutes.length > 0 && (
                                <div className="space-y-1.5">
                                    <div className="text-2xs font-bold uppercase tracking-wider text-gray-400 flex items-center gap-1.5">
                                        <Compass size={11} className="text-emerald-400" /> Travel From {activeLocRow?.name || curLocation || 'Here'}
                                    </div>
                                    <div className="grid grid-cols-1 gap-1 max-h-36 overflow-y-auto custom-scrollbar">
                                        {connectedRoutes.map(({ loc, travel_ticks, terrain }) => (
                                            <button
                                                key={loc.id}
                                                type="button"
                                                disabled={!timelineId || Boolean(busyAction)}
                                                onClick={() => handleTravel(loc)}
                                                className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-xl bg-white/5 hover:bg-emerald-500/15 border border-white/10 hover:border-emerald-400/35 text-left transition-colors disabled:opacity-50"
                                            >
                                                <span className="flex items-center gap-1.5 min-w-0">
                                                    <MapPin size={11} className="text-emerald-400 shrink-0" />
                                                    <span className="truncate font-medium text-gray-100">{loc.name}</span>
                                                </span>
                                                <span className="inline-flex items-center gap-1 text-2xs font-mono text-cyan-300 bg-cyan-500/10 border border-cyan-400/20 px-1.5 py-0.5 rounded shrink-0">
                                                    <Clock size={9} /> {travel_ticks}m · {terrain}
                                                </span>
                                            </button>
                                        ))}
                                    </div>
                                </div>
                            )}

                            {/* Present NPCs Here */}
                            <div className="space-y-1.5 border-t border-white/10 pt-2.5">
                                <div className="text-2xs font-bold uppercase tracking-wider text-gray-400 flex items-center gap-1.5">
                                    <Users size={11} className="text-purple-400" /> Present Here Now ({presentHere.length})
                                </div>
                                {presentHere.length > 0 ? (
                                    <div className="flex flex-wrap gap-1.5">
                                        {presentHere.map((npc) => (
                                            <button
                                                key={npc.character_id}
                                                type="button"
                                                onClick={() => {
                                                    onMentionCharacter?.(npc);
                                                    setOpen(false);
                                                }}
                                                title={npc.activity || npc.name}
                                                className="inline-flex items-center gap-1.5 px-2 py-1 rounded-full bg-purple-500/15 hover:bg-purple-500/25 border border-purple-400/30 text-2xs text-purple-100 transition-colors"
                                            >
                                                {npc.avatar_path && (
                                                    <img
                                                        src={`/api/v2/characters/${npc.character_id}/avatar`}
                                                        alt=""
                                                        className="w-4 h-4 rounded-full object-cover"
                                                    />
                                                )}
                                                <span className="font-medium">{npc.name}</span>
                                            </button>
                                        ))}
                                    </div>
                                ) : (
                                    <p className="text-2xs text-gray-500">Quiet right now — no scheduled NPCs detected here.</p>
                                )}
                            </div>
                        </>
                    )}
                </div>
            )}
        </div>
    );
}
