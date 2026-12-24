import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import clsx from 'clsx';
import toast from 'react-hot-toast';
import {
    Clock,
    CloudFog,
    CloudRain,
    CloudSnow,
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
import { formatWorldClock, resolveCalendar, tickOfPhase } from '../../utils/worldClock';
import { hasOpenEscapeDialog } from '../../hooks/useEscapeKey';
import { useWorldDashboard } from '../../hooks/useWorlds';
import { useForkHere, usePulse, useScene, useTimeJump, useTravel } from '../../hooks/useTimeline';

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

function formatScenePlace(scene, fallbackLabel = '') {
    if (scene?.location?.name) return [scene.location.name, scene.location.sub_location].filter(Boolean).join(' · ');
    if (scene?.needs_link) return 'Place needs linking';
    return fallbackLabel || '';
}

function formatTravelCost(ticks, calendar) {
    if (!Number.isFinite(ticks)) return null;
    const hours = Math.floor(ticks / calendar.minutes_per_hour);
    const minutes = ticks % calendar.minutes_per_hour;
    if (hours && minutes) return `${hours}h ${minutes}m`;
    if (hours) return `${hours}h`;
    return `${minutes}m`;
}

function isPresentPerson(person) {
    if (!person?.character_id) return false;
    const kind = String(person.presence_kind || '').trim().toLowerCase();
    return !kind || kind === 'person' || (kind === 'entity' && person.can_accompany === true);
}

export default function WorldStagePill({
    worldId: worldIdProp = null,
    worlds = [],
    timelineId: timelineIdProp = null,
    locationId: locationIdProp = null,
    locationLabel = '',
    storyTime = '',
    stateSnapshot = null,
    ownerKind = 'chat', // 'chat' | 'story'
    ownerId = null,
    onMentionCharacter,
    scene: providedScene = null,
    view = 'play',
    onOwnerChange,
    onOpenMap,
    className = '',
}) {
    const [open, setOpen] = useState(false);
    const [busyAction, setBusyAction] = useState(null);
    const actionLock = useRef(false);
    const [dialTick, setDialTick] = useState(null);
    const [excludedCompanions, setExcludedCompanions] = useState(() => new Set());
    const rootRef = useRef(null);
    const triggerRef = useRef(null);
    const navigate = useNavigate();
    const timelineId = providedScene?.timeline_id || timelineIdProp || null;
    const sceneQuery = useScene(timelineId, view);
    const scene = providedScene || sceneQuery.data || null;
    const sceneTimelineId = scene?.timeline_id || timelineId;
    const sceneWorldId = scene?.world_id || worldIdProp;
    const ownerKey = `${sceneTimelineId || ''}:${ownerKind}:${ownerId || ''}:${view}`;
    const ownerKeyRef = useRef(ownerKey);
    const ownerMountedRef = useRef(true);
    ownerKeyRef.current = ownerKey;
    const isCurrentRequest = (requestOwnerKey) => ownerMountedRef.current && ownerKeyRef.current === requestOwnerKey;
    const { data: dashboard, isError: dashboardError } = useWorldDashboard(open ? sceneWorldId : null, sceneTimelineId || 'latest');
    const world = useMemo(
        () => (worlds || []).find((entry) => entry?.id === sceneWorldId) || dashboard?.world || null,
        [worlds, sceneWorldId, dashboard?.world],
    );
    const calendar = useMemo(() => resolveCalendar(scene?.calendar || world), [scene?.calendar, world]);
    const hasTimeline = Boolean(sceneTimelineId);
    const hasScene = Boolean(scene);
    const legacySnapshot = !hasTimeline && !hasScene && stateSnapshot && typeof stateSnapshot === 'object' ? stateSnapshot : {};
    const clock = scene?.world_clock || legacySnapshot.world_clock || {};
    const curDay = Number.isFinite(clock.day) ? Math.max(1, clock.day) : (!hasTimeline && !hasScene ? 1 : null);
    const curPhase = clock.time_of_day || (!hasTimeline && !hasScene ? storyTime : '') || '';
    const hasCanonicalClock = Number.isFinite(clock.day) && Number.isFinite(clock.tick);
    const curLocation = formatScenePlace(scene, !hasTimeline && !hasScene
        ? (locationLabel || clock.location || '')
        : '');
    const weather = scene?.weather || (!hasTimeline && !hasScene ? legacySnapshot.weather : null) || null;
    const playVersion = scene?.play_version;
    const displayTick = Number.isFinite(clock.tick) ? clock.tick : (curPhase ? tickOfPhase(calendar, curPhase) : 0);
    const hasClockDetail = Number.isFinite(clock.tick) || Boolean(curPhase);
    const formattedClock = Number.isFinite(curDay)
        ? hasClockDetail
            ? formatWorldClock(calendar, curDay, Number.isFinite(clock.tick) ? clock.tick : null, curPhase || null)
            : `${calendar.day_noun} ${curDay}`
        : 'Loading this moment…';
    const present = (Array.isArray(scene?.present) ? scene.present : []).filter(isPresentPerson);
    const nearby = Array.isArray(scene?.nearby) ? scene.nearby : [];
    const companions = present.filter((person) => person?.character_id && person.can_accompany === true);
    const accompanyCharacterIds = companions
        .filter((person) => !excludedCompanions.has(person.character_id))
        .map((person) => person.character_id);
    const sceneLocationId = scene?.location?.id || (!hasTimeline ? locationIdProp : null);
    const pulse = usePulse();
    const travel = useTravel();
    const timeJump = useTimeJump();
    const forkHere = useForkHere();

    useEffect(() => {
        setDialTick(displayTick);
    }, [displayTick, sceneTimelineId]);

    useEffect(() => {
        if (!open) setDialTick(displayTick);
    }, [open, displayTick]);

    useEffect(() => {
        setExcludedCompanions(new Set());
    }, [sceneTimelineId, sceneLocationId]);

    useEffect(() => {
        ownerMountedRef.current = true;
        ownerKeyRef.current = ownerKey;
        setOpen(false);
        setBusyAction(null);
        return () => {
            ownerMountedRef.current = false;
            if (ownerKeyRef.current === ownerKey) ownerKeyRef.current = null;
        };
    }, [ownerKey]);

    useEffect(() => {
        if (!open) return undefined;
        const onKey = (event) => {
            if (event.key === 'Escape' && !hasOpenEscapeDialog()) {
                setOpen(false);
                triggerRef.current?.focus();
            }
        };
        const onClickOutside = (event) => {
            if (hasOpenEscapeDialog()) return;
            if (rootRef.current && !rootRef.current.contains(event.target)) setOpen(false);
        };
        window.addEventListener('keydown', onKey);
        document.addEventListener('mousedown', onClickOutside);
        return () => {
            window.removeEventListener('keydown', onKey);
            document.removeEventListener('mousedown', onClickOutside);
        };
    }, [open]);

    const requireLiveMoment = () => {
        if (!sceneTimelineId || !Number.isInteger(playVersion)) {
            toast.error('The current scene is still loading. Try again in a moment.');
            return false;
        }
        return true;
    };

    const handlePulse = async (minutes, label) => {
        if (!requireLiveMoment() || busyAction || actionLock.current || scene?.rewound) return;
        actionLock.current = true;
        const requestOwnerKey = ownerKey;
        setBusyAction('pulse');
        try {
            const result = await pulse.mutateAsync({
                timelineId: sceneTimelineId,
                playVersion,
                minutes_elapsed: minutes,
                reason: label,
            });
            if (!isCurrentRequest(requestOwnerKey)) return;
            toast.success(result?.clock?.formatted || label);
            onOwnerChange?.(result);
        } catch (error) {
            if (isCurrentRequest(requestOwnerKey)) toast.error(error?.message || 'Could not wait in this scene');
        } finally {
            actionLock.current = false;
            if (isCurrentRequest(requestOwnerKey)) setBusyAction(null);
        }
    };

    const handleTimeJump = async (targetDay, targetTick, label) => {
        if (view !== 'director' || !requireLiveMoment() || busyAction || actionLock.current) return;
        actionLock.current = true;
        const requestOwnerKey = ownerKey;
        setBusyAction('time');
        try {
            const result = await timeJump.mutateAsync({
                timelineId: sceneTimelineId,
                playVersion,
                day: Math.max(1, targetDay),
                tick: targetTick,
                locationLabel: curLocation || null,
                summary: label || null,
            });
            if (!isCurrentRequest(requestOwnerKey)) return;
            toast.success(label || `Clock moved to ${formatWorldClock(calendar, targetDay, targetTick)}`);
            onOwnerChange?.(result);
        } catch (error) {
            if (isCurrentRequest(requestOwnerKey)) toast.error(error?.message || 'Could not update the scene clock');
        } finally {
            actionLock.current = false;
            if (isCurrentRequest(requestOwnerKey)) setBusyAction(null);
        }
    };

    const handleNextPhase = () => {
        if (!hasCanonicalClock) return;
        const phases = calendar.phases || [];
        const nextBand = phases.find((phase) => phase.start_tick > displayTick);
        const elapsed = nextBand
            ? nextBand.start_tick - displayTick
            : (calendar.ticks_per_day - displayTick) + (phases[0]?.start_tick || 0);
        const label = nextBand ? `Waited until ${nextBand.name}` : `Waited until ${calendar.day_noun} ${curDay + 1}`;
        handlePulse(Math.max(1, elapsed), label);
    };

    const handleTravel = async (destination) => {
        if (!requireLiveMoment() || busyAction || actionLock.current || scene?.rewound || scene?.needs_link || destination?.available === false || !destination?.id) return;
        actionLock.current = true;
        const requestOwnerKey = ownerKey;
        setBusyAction(`travel-${destination.id}`);
        try {
            const result = await travel.mutateAsync({
                timelineId: sceneTimelineId,
                playVersion,
                destination_location_id: destination.id,
                accompany_character_ids: accompanyCharacterIds,
            });
            if (!isCurrentRequest(requestOwnerKey)) return;
            toast.success(`Arrived at ${destination.name}`);
            onOwnerChange?.(result);
            setOpen(false);
        } catch (error) {
            if (isCurrentRequest(requestOwnerKey)) toast.error(error?.message || `Could not travel to ${destination.name}`);
        } finally {
            actionLock.current = false;
            if (isCurrentRequest(requestOwnerKey)) setBusyAction(null);
        }
    };

    const handleNewPath = async () => {
        if (!requireLiveMoment() || busyAction || actionLock.current) return;
        actionLock.current = true;
        const requestOwnerKey = ownerKey;
        setBusyAction('fork-here');
        try {
            const result = await forkHere.mutateAsync({ timelineId: sceneTimelineId, playVersion });
            if (!isCurrentRequest(requestOwnerKey)) return;
            onOwnerChange?.(result);
            setOpen(false);
        } catch (error) {
            if (isCurrentRequest(requestOwnerKey)) toast.error(error?.message || 'Could not continue on a new path');
        } finally {
            actionLock.current = false;
            if (isCurrentRequest(requestOwnerKey)) setBusyAction(null);
        }
    };

    const loadingScene = hasTimeline && !scene && !sceneQuery.isError;
    const resolvedPhase = curPhase || calendar.phases?.[0]?.name || 'Evening';
    const triggerClock = Number.isFinite(curDay)
        ? `${calendar.day_noun} ${curDay}${formattedClock.match(/\d{1,2}:\d{2}/)?.[0] ? ` · ${formattedClock.match(/\d{1,2}:\d{2}/)[0]}` : ''}`
        : loadingScene ? 'Loading scene…' : 'Time unavailable';
    const triggerLabel = [triggerClock, curLocation].filter(Boolean).join(' · ');
    const directJumpAllowed = view === 'director' && hasTimeline && Number.isInteger(playVersion) && hasCanonicalClock && !scene?.rewound;

    if (!curLocation && !storyTime && !sceneWorldId && !hasTimeline) return null;

    return (
        <div ref={rootRef} className={clsx('relative min-w-0', className ? className : 'inline-flex')}>
            <button
                ref={triggerRef}
                type="button"
                onClick={() => setOpen((value) => !value)}
                aria-expanded={open}
                aria-label="Open world clock, map and people here"
                data-testid="world-stage-pill"
                data-owner-kind={ownerKind}
                data-owner-id={ownerId || (ownerKind === 'story' ? scene?.story_id : scene?.chat_id) || undefined}
                data-location-id={scene?.location?.id || locationIdProp || undefined}
                className={clsx(
                    'flex min-h-[44px] items-center gap-1.5 rounded-xl border px-2.5 py-1 text-2xs font-medium shadow-sm transition-all',
                    'min-w-0 max-w-[290px] sm:max-w-[340px]',
                    open
                        ? 'border-cyan-400/45 bg-cyan-500/15 text-cyan-100'
                        : 'border-white/10 bg-gray-800/70 text-gray-200 hover:border-cyan-400/30 hover:bg-gray-800',
                )}
                title={`${triggerLabel}${weather ? ` · ${weather}` : ''} — Open world scene controls`}
            >
                <span className="inline-flex min-w-0 shrink-0 items-center gap-1">
                    {curPhase && <PhaseIcon phase={resolvedPhase} size={12} />}
                    <span className="truncate max-w-[140px]">{triggerClock}</span>
                </span>
                {curLocation && (
                    <>
                        <span aria-hidden="true" className="shrink-0 text-white/20">·</span>
                        <span className="inline-flex min-w-0 items-center gap-1">
                            <MapPin size={11} className="shrink-0 text-emerald-400" />
                            <span className="truncate">{curLocation}</span>
                        </span>
                    </>
                )}
                {weather && <WeatherIcon weather={weather} size={12} className="hidden shrink-0 xl:inline-flex" />}
            </button>

            {open && (
                <div
                    role="dialog"
                    aria-label="Living world controls"
                    data-testid="world-stage-popover"
                    className="absolute right-0 top-full z-50 mt-2 w-[360px] max-w-[94vw] space-y-4 rounded-2xl border border-cyan-500/25 bg-gray-900/95 p-4 text-xs shadow-2xl backdrop-blur-xl"
                >
                    <div className="flex items-start justify-between gap-3 border-b border-white/10 pb-3">
                        <div className="min-w-0">
                            <div className="flex items-center gap-2">
                                <Globe2 size={14} className="shrink-0 text-cyan-400" />
                                <span className="truncate font-bold text-white">{scene?.world_name || world?.name || 'Living World'}</span>
                                {weather && <span className="hidden items-center gap-1 rounded-full border border-sky-400/25 bg-sky-500/15 px-2 py-0.5 text-2xs text-sky-200 sm:inline-flex"><WeatherIcon weather={weather} size={10} />{weather}</span>}
                            </div>
                            <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-300">
                                <span>{formattedClock}</span>
                                {curLocation && <span className="inline-flex items-center gap-1"><MapPin size={11} className="text-emerald-300" />{curLocation}</span>}
                            </p>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                            {sceneWorldId && <button type="button" onClick={() => { setOpen(false); navigate(`/worlds/${sceneWorldId}${sceneTimelineId ? `?timeline=${encodeURIComponent(sceneTimelineId)}` : ''}`); }} className="inline-flex min-h-[44px] items-center gap-1 rounded-lg bg-cyan-500/15 px-2 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25">Hub <ExternalLink size={11} /></button>}
                            <button type="button" onClick={() => { setOpen(false); triggerRef.current?.focus(); }} aria-label="Close world controls" className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-lg text-gray-400 hover:bg-white/5 hover:text-white"><X size={14} /></button>
                        </div>
                    </div>

                    {scene?.rewound && scene.chat_id && (
                        <div className="space-y-2 rounded-xl border border-amber-300/20 bg-amber-950/20 p-3">
                            <p className="text-sm leading-relaxed text-amber-100">The original future remains untouched. Continue on a new path to move or wait from here.</p>
                            <button type="button" onClick={handleNewPath} disabled={Boolean(busyAction) || !Number.isInteger(playVersion)} className="min-h-[44px] w-full rounded-lg border border-amber-300/25 bg-amber-300/10 px-3 text-sm font-semibold text-amber-100 hover:bg-amber-300/20 disabled:opacity-50">
                                {busyAction === 'fork-here' ? 'Opening a new path…' : 'Continue on a new path'}
                            </button>
                        </div>
                    )}

                    {view === 'director' ? (
                        <section aria-label="Director clock controls" className="space-y-3 rounded-xl border border-violet-300/15 bg-violet-950/10 p-3">
                            <h3 className="text-2xs font-semibold uppercase tracking-wider text-violet-200">Director clock</h3>
                            <div className="flex items-center gap-3">
                                {hasCanonicalClock ? (
                                    <ClockDial
                                        cal={calendar}
                                        tick={dialTick ?? displayTick}
                                        onChange={setDialTick}
                                        size={92}
                                    />
                                ) : (
                                    <p role="status" className="rounded-lg border border-white/10 p-3 text-xs text-gray-400">Clock unavailable</p>
                                )}
                                <div className="min-w-0 flex-1 space-y-2">
                                    <p className="font-semibold leading-snug text-violet-100">{hasCanonicalClock ? formatWorldClock(calendar, curDay, dialTick ?? displayTick) : formattedClock}</p>
                                    {directJumpAllowed && dialTick !== displayTick && (
                                        <button type="button" disabled={Boolean(busyAction)} onClick={() => handleTimeJump(curDay, dialTick, 'Director clock correction')} className="min-h-[44px] w-full rounded-lg bg-violet-400/20 px-2 text-xs font-semibold text-violet-100 hover:bg-violet-400/30 disabled:opacity-50">Apply clock time</button>
                                    )}
                                    {directJumpAllowed && <button type="button" disabled={Boolean(busyAction)} onClick={() => handleTimeJump(curDay + 1, displayTick, `Director time jump to ${calendar.day_noun} ${curDay + 1}`)} className="min-h-[44px] w-full rounded-lg border border-violet-300/20 bg-white/[0.04] px-2 text-xs text-violet-100 hover:bg-white/[0.08] disabled:opacity-50">Jump one {calendar.day_noun.toLowerCase()}</button>}
                                </div>
                            </div>
                        </section>
                    ) : (
                        <section aria-label="Wait in this scene" className="space-y-2 rounded-xl border border-white/10 bg-white/[0.025] p-3">
                            <h3 className="text-2xs font-semibold uppercase tracking-wider text-gray-400">Wait</h3>
                            <p className="text-xs text-gray-400">Time advances only when you choose it.</p>
                            <div className="grid grid-cols-2 gap-2">
                                <button type="button" disabled={Boolean(busyAction) || !Number.isInteger(playVersion) || !hasCanonicalClock || scene?.rewound} onClick={() => handlePulse(15, 'Waited 15 minutes')} className="min-h-[44px] rounded-lg border border-white/10 bg-white/[0.04] px-2 text-sm font-medium text-gray-200 hover:bg-white/[0.09] disabled:opacity-50">15 minutes</button>
                                <button type="button" disabled={Boolean(busyAction) || !Number.isInteger(playVersion) || !hasCanonicalClock || scene?.rewound} onClick={() => handlePulse(60, 'Waited one hour')} className="min-h-[44px] rounded-lg border border-cyan-300/20 bg-cyan-400/10 px-2 text-sm font-semibold text-cyan-100 hover:bg-cyan-400/20 disabled:opacity-50">+1 hour</button>
                                {(calendar.phases || []).length > 1 && <button type="button" disabled={Boolean(busyAction) || !Number.isInteger(playVersion) || !hasCanonicalClock || scene?.rewound} onClick={handleNextPhase} className="col-span-2 min-h-[44px] rounded-lg border border-amber-300/20 bg-amber-400/10 px-2 text-sm font-medium text-amber-100 hover:bg-amber-400/20 disabled:opacity-50">Wait until next phase</button>}
                            </div>
                        </section>
                    )}

                    {loadingScene ? (
                        <div role="status" className="flex items-center justify-center gap-2 py-3 text-sm text-gray-400"><Loader2 size={14} className="animate-spin" /> Loading this scene…</div>
                    ) : sceneQuery.isError && !providedScene ? (
                        <div role="alert" className="rounded-xl border border-rose-300/20 bg-rose-950/15 p-3 text-sm text-rose-100">
                            Could not load this scene. {sceneQuery.error?.message || ''}
                        </div>
                    ) : null}
                    {dashboardError && !scene?.calendar && <p role="status" className="text-xs text-amber-200">World calendar details are unavailable; using the standard clock.</p>}

                    <section aria-labelledby="stage-places-title" className="space-y-2 border-t border-white/10 pt-3">
                        <div className="flex items-center justify-between gap-2">
                            <h3 id="stage-places-title" className="text-2xs font-semibold uppercase tracking-wider text-emerald-200">{onOpenMap ? 'Map & travel' : `Reachable from ${curLocation || 'here'}`}</h3>
                            {onOpenMap && <button type="button" onClick={onOpenMap} className="min-h-[44px] rounded-lg border border-emerald-300/20 bg-emerald-400/10 px-3 text-sm font-semibold text-emerald-100 hover:bg-emerald-400/20">Open map</button>}
                        </div>
                        {onOpenMap ? (
                            <p className="text-xs text-gray-400">Open the map to see confirmed routes and their travel costs.</p>
                        ) : nearby.length ? (
                            <>
                                {companions.length > 0 && (
                                    <fieldset className="mb-2 space-y-1.5 rounded-xl border border-purple-300/15 bg-purple-950/10 p-3">
                                        <legend className="px-1 text-2xs font-semibold uppercase tracking-wider text-purple-200">Bring along</legend>
                                        <div className="flex flex-wrap gap-1.5">
                                            {companions.map((person) => {
                                                const included = !excludedCompanions.has(person.character_id);
                                                return (
                                                    <button
                                                        key={person.character_id}
                                                        type="button"
                                                        aria-pressed={included}
                                                        onClick={() => setExcludedCompanions((previous) => {
                                                            const next = new Set(previous);
                                                            if (next.has(person.character_id)) next.delete(person.character_id);
                                                            else next.add(person.character_id);
                                                            return next;
                                                        })}
                                                        className={clsx(
                                                            'min-h-[44px] rounded-full border px-3 text-sm font-medium',
                                                            included ? 'border-emerald-300/25 bg-emerald-400/10 text-emerald-100' : 'border-white/10 bg-white/[0.03] text-gray-400',
                                                        )}
                                                    >
                                                        {included ? `Bring ${person.name || 'companion'}` : `Leave ${person.name || 'companion'} here`}
                                                    </button>
                                                );
                                            })}
                                        </div>
                                    </fieldset>
                                )}
                            <ul className="space-y-1.5">
                                {nearby.map((destination) => {
                                    const cost = formatTravelCost(destination.travel_ticks, calendar);
                                    const available = destination.available !== false;
                                    const reasonId = `world-stage-reason-${destination.id}`;
                                    return (
                                        <li key={destination.id}>
                                            <button
                                                type="button"
                                                disabled={!available || Boolean(busyAction) || !Number.isInteger(playVersion) || scene?.rewound || scene?.needs_link}
                                                onClick={() => handleTravel(destination)}
                                                aria-describedby={destination.reason ? reasonId : undefined}
                                                className="flex min-h-[48px] w-full items-center justify-between gap-2 rounded-xl border border-white/10 bg-white/[0.035] px-3 text-left text-sm text-gray-200 hover:border-emerald-300/25 hover:bg-emerald-400/10 disabled:cursor-not-allowed disabled:opacity-50"
                                            >
                                                <span className="min-w-0">
                                                    <span className="block truncate font-medium">{destination.name}</span>
                                                    {destination.reason && <span id={reasonId} className="block text-xs text-gray-400">{destination.reason}</span>}
                                                </span>
                                                <span className="inline-flex shrink-0 items-center gap-1 text-xs text-cyan-200"><Clock size={12} />{cost || 'Route'}</span>
                                            </button>
                                        </li>
                                    );
                                })}
                            </ul>
                            </>
                        ) : (
                            <p className="rounded-lg border border-white/10 bg-white/[0.025] p-3 text-sm text-gray-400">No reachable destinations are known from this place.</p>
                        )}
                        {scene?.needs_link && <p className="text-xs text-amber-200">This place needs linking before travel can be confirmed.</p>}
                    </section>

                    <section aria-labelledby="stage-present-title" className="space-y-2 border-t border-white/10 pt-3">
                        <h3 id="stage-present-title" className="flex items-center gap-1.5 text-2xs font-semibold uppercase tracking-wider text-purple-200"><Users size={12} /> Present here ({present.length})</h3>
                        {present.length ? (
                            <div className="flex flex-wrap gap-2">
                                {present.map((person) => (
                                    <button
                                        key={person.character_id || person.id}
                                        type="button"
                                        onClick={() => {
                                            if (person.character_id || person.id) onMentionCharacter?.(person);
                                            setOpen(false);
                                        }}
                                        title={person.role || person.name || 'Present here'}
                                        className="inline-flex min-h-[44px] items-center gap-2 rounded-full border border-purple-300/25 bg-purple-400/10 px-3 text-sm text-purple-100 transition-colors hover:bg-purple-400/20"
                                    >
                                        {person.avatar_path && (person.character_id || person.id) && <img src={`/api/v2/characters/${person.character_id || person.id}/avatar`} alt="" className="h-6 w-6 rounded-full object-cover" />}
                                        <span>{person.name || 'Present here'}</span>
                                    </button>
                                ))}
                            </div>
                        ) : (
                            <p className="text-sm text-gray-500">No one else is confirmed present.</p>
                        )}
                    </section>
                </div>
            )}
        </div>
    );
}
