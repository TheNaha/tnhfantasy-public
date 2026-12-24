import React, { useEffect, useMemo, useRef, useState } from 'react';
import clsx from 'clsx';
import {
    BookOpen,
    Clock,
    Compass,
    Heart,
    Loader2,
    MapPin,
    Package,
    UserRound,
    X,
} from 'lucide-react';
import toast from 'react-hot-toast';
import ModalOverlay from '../common/ModalOverlay';
import { useAct, useForkHere, useIntroduce, useRewindTimeline, useScene, useTravel } from '../../hooks/useTimeline';
import { useConfirmation } from '../../store/confirmationStore';
import { formatWorldClock, resolveCalendar } from '../../utils/worldClock';

const TABS = [
    { id: 'journal', label: 'Journal', icon: BookOpen },
    { id: 'map', label: 'Map', icon: Compass },
    { id: 'relationships', label: 'Relationships', icon: Heart },
    { id: 'you', label: 'You', icon: UserRound },
];
const TAB_IDS = new Set(TABS.map((tab) => tab.id));

function validTab(tab) {
    return TAB_IDS.has(tab) ? tab : 'journal';
}

function isPresentPerson(person) {
    if (!person?.character_id) return false;
    const kind = String(person.presence_kind || '').trim().toLowerCase();
    return !kind || kind === 'person' || (kind === 'entity' && person.can_accompany === true);
}

function scenePlace(scene) {
    const location = scene?.location;
    if (!location?.name) return scene?.needs_link ? 'Place needs linking' : 'Place unknown';
    return [location.name, location.sub_location].filter(Boolean).join(' · ');
}

function eventDomId(id) {
    return `world-event-${encodeURIComponent(String(id))}`;
}

function historyEvents(history) {
    return (Array.isArray(history) ? history : []).flatMap((entry, entryIndex) => {
        const events = Array.isArray(entry?.events) ? entry.events : [];
        if (events.length) {
            return events.map((event, eventIndex) => ({
                ...event,
                _key: event?.id || `${entry?.commit_id || entryIndex}-${eventIndex}`,
                // Rewind is to the end of a turn, not a partially applied effect.
                _moment: eventIndex === events.length - 1 ? entry : null,
                _day: event?.day ?? entry?.day,
                _tick: event?.tick ?? entry?.tick,
                _location: event?.location || entry?.location,
            }));
        }
        if (!entry?.summary) return [];
        return [{
            id: null,
            _key: entry.commit_id || `${entryIndex}`,
            _moment: entry,
            _day: entry.day,
            _tick: entry.tick,
            _location: entry.location,
            summary: entry.summary,
        }];
    });
}

function formatTravelCost(ticks, calendar) {
    if (!Number.isFinite(ticks)) return null;
    const hours = Math.floor(ticks / calendar.minutes_per_hour);
    const minutes = ticks % calendar.minutes_per_hour;
    if (hours && minutes) return `${hours}h ${minutes}m`;
    if (hours) return `${hours}h`;
    return `${minutes}m`;
}

function actionMessage(result, action, name) {
    const summaries = Array.isArray(result?.events)
        ? result.events.map((event) => event?.summary).filter(Boolean)
        : [];
    const verbs = { inspect: 'Inspected', take: 'Took', drop: 'Dropped', give: 'Gave' };
    return summaries[0] || `${verbs[action] || 'Updated'} ${name}.`;
}

function SceneHistory({ scene, timelineId, view, onRestore, busy }) {
    const [beforeSeq, setBeforeSeq] = useState(null);
    const [olderEvents, setOlderEvents] = useState([]);
    const [olderHasMore, setOlderHasMore] = useState(null);
    const [olderOldestSeq, setOlderOldestSeq] = useState(null);
    const query = useScene(timelineId, view, beforeSeq);
    const requestRef = useRef(null);
    const calendar = useMemo(() => resolveCalendar(scene?.calendar), [scene?.calendar]);
    const currentEvents = useMemo(() => historyEvents(scene?.history), [scene?.history]);
    const events = useMemo(() => {
        const seen = new Set();
        return [...currentEvents, ...olderEvents].filter((event) => {
            if (seen.has(event._key)) return false;
            seen.add(event._key);
            return true;
        });
    }, [currentEvents, olderEvents]);
    const eventById = useMemo(
        () => new Map(events.filter((event) => event.id).map((event) => [event.id, event])),
        [events],
    );

    useEffect(() => {
        setBeforeSeq(null);
        setOlderEvents([]);
        setOlderHasMore(null);
        setOlderOldestSeq(null);
        requestRef.current = null;
    }, [timelineId, view, scene.head_commit_id]);

    useEffect(() => {
        const requestedSeq = requestRef.current;
        if (requestedSeq == null || beforeSeq == null || query.isFetching || !query.data) return;
        if (requestedSeq !== beforeSeq) return;
        const pageEvents = historyEvents(query.data.history);
        setOlderEvents((previous) => {
            const seen = new Set(previous.map((event) => event._key));
            return [...previous, ...pageEvents.filter((event) => !seen.has(event._key))];
        });
        setOlderHasMore(Boolean(query.data.has_older));
        setOlderOldestSeq(query.data.oldest_seq ?? null);
        requestRef.current = null;
        setBeforeSeq(null);
    }, [beforeSeq, query.data, query.isFetching]);

    useEffect(() => {
        if (!query.isError || beforeSeq == null) return;
        requestRef.current = null;
        setBeforeSeq(null);
    }, [query.isError, beforeSeq]);

    const canLoadOlder = olderHasMore == null ? Boolean(scene?.has_older) : olderHasMore;
    const nextBeforeSeq = olderOldestSeq ?? scene?.oldest_seq ?? null;
    const loadOlder = () => {
        if (nextBeforeSeq == null || query.isFetching || requestRef.current != null) return;
        requestRef.current = nextBeforeSeq;
        setBeforeSeq(nextBeforeSeq);
    };

    if (!events.length && !canLoadOlder) {
        return (
            <div className="rounded-xl border border-white/10 bg-white/[0.025] p-4">
                <p className="text-sm text-gray-300">No visible history yet.</p>
                <p className="mt-1 text-xs text-gray-500">New developments will appear here as this life continues.</p>
            </div>
        );
    }

    return (
        <div className="space-y-3">
            <ol aria-label="Recent history, newest first" className="space-y-2">
                {events.map((event, index) => {
                    const moment = event._moment;
                    const current = moment?.commit_id === scene.head_commit_id;
                    const day = event._day;
                    const tick = event._tick;
                    const when = Number.isFinite(day)
                        ? Number.isFinite(tick) || event.clock_phase
                            ? formatWorldClock(calendar, day, tick, event.clock_phase || null)
                            : `${calendar.day_noun} ${day}`
                        : null;
                    const source = event.cause_event_id ? eventById.get(event.cause_event_id) : null;
                    const sourceId = source?.id ? eventDomId(source.id) : null;
                    return (
                        <li
                            key={event._key}
                            id={event.id ? eventDomId(event.id) : undefined}
                            tabIndex={event.id ? -1 : undefined}
                            className="rounded-xl border border-white/10 bg-white/[0.025] px-3.5 py-3 focus:outline-none focus:ring-2 focus:ring-cyan-400/60"
                        >
                            {Number.isFinite(day) && events[index - 1]?._day !== day && (
                                <h4 className="mb-2 text-xs font-semibold text-amber-200">{calendar.day_noun} {day}</h4>
                            )}
                            <div className="mb-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-400">
                                {current && moment?.commit_id && <strong className="text-cyan-200">Now</strong>}
                                {when && <span>{when}</span>}
                                {event._location && (
                                    <span className="inline-flex items-center gap-1 min-w-0">
                                        <MapPin size={11} className="shrink-0 text-emerald-300" />
                                        <span className="truncate">{event._location}</span>
                                    </span>
                                )}
                            </div>
                            <p className="text-sm leading-relaxed text-gray-200">{event.summary}</p>
                            {sourceId && (
                                <a
                                    href={`#${sourceId}`}
                                    onClick={(click) => {
                                        click.preventDefault();
                                        const target = document.getElementById(sourceId);
                                        target?.scrollIntoView?.({ block: 'center' });
                                        target?.focus?.();
                                    }}
                                    className="mt-2 inline-flex min-h-[44px] items-center text-sm font-medium text-cyan-300 underline decoration-cyan-400/40 underline-offset-2 hover:text-cyan-100"
                                    aria-label={`Why? ${source.summary || 'View the visible cause'}`}
                                >
                                    Why?
                                </a>
                            )}
                            {moment?.commit_id && !current && (
                                <div className="mt-1 flex flex-wrap items-center gap-x-4 text-xs font-medium text-cyan-200">
                                    <button type="button" className="min-h-11 hover:underline" disabled={busy}
                                        onClick={() => onRestore(moment, 'rewind')}>Rewind here</button>
                                    {scene.chat_id && <button type="button" className="min-h-11 hover:underline" disabled={busy}
                                        onClick={() => onRestore(moment, 'fork')}>Alternative path</button>}
                                    <button type="button" className="min-h-11 text-amber-200 hover:underline" disabled={busy}
                                        onClick={() => onRestore(moment, 'time_loop')}>Time loop</button>
                                </div>
                            )}
                        </li>
                    );
                })}
            </ol>
            {query.isError && beforeSeq != null && (
                <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-400/25 bg-rose-950/20 p-3 text-xs text-rose-200">
                    <span>Earlier history could not be loaded.</span>
                    <button type="button" onClick={() => query.refetch()} className="min-h-[44px] rounded-lg border border-rose-300/30 px-3 font-semibold hover:bg-rose-400/10">Retry</button>
                </div>
            )}
            {canLoadOlder && (
                <button
                    type="button"
                    onClick={loadOlder}
                    disabled={query.isFetching || nextBeforeSeq == null}
                    className="inline-flex min-h-[44px] w-full items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.04] px-3 text-sm font-medium text-gray-200 hover:bg-white/[0.08] disabled:opacity-50"
                >
                    {query.isFetching ? <Loader2 size={14} className="animate-spin" /> : <BookOpen size={14} />}
                    {query.isFetching ? 'Loading earlier history…' : 'Load earlier history'}
                </button>
            )}
        </div>
    );
}

function PlayerJournal({ scene, timelineId, view, onIntroduce, introducing, onRestore, busy }) {
    const history = Array.isArray(scene?.history) ? scene.history : [];
    const events = historyEvents(history);
    const visibleEventIds = new Set(events.filter((event) => event.id).map((event) => event.id));
    const threads = Array.isArray(scene?.threads) ? scene.threads : [];
    const activeThreads = threads.filter((thread) => thread?.status !== 'resolved');
    const recap = typeof scene?.recap === 'string' ? scene.recap.trim() : '';
    const hasPendingRevision = view === 'director'
        && Number.isFinite(scene?.latest_world_revision)
        && Number.isFinite(scene?.world_revision)
        && scene.latest_world_revision > scene.world_revision;
    const revisionSummary = scene?.revision_summary || {};
    const createdSummary = Object.entries(revisionSummary.created || {})
        .filter(([, count]) => Number(count) > 0)
        .map(([kind, count]) => `${count} ${kind}${Number(count) === 1 ? '' : 's'}`)
        .join(', ');

    return (
        <div className="space-y-4">
            {scene?.approximate && (
                <p role="status" className="rounded-xl border border-amber-300/25 bg-amber-950/20 px-3.5 py-3 text-sm text-amber-100">
                    Approximate scene — some details from this moment are unavailable.
                </p>
            )}
            {scene?.rewound && (
                <p role="status" className="rounded-xl border border-amber-300/25 bg-amber-950/20 px-3.5 py-3 text-sm text-amber-100">
                    You are viewing a rewound moment. The original future remains untouched.
                </p>
            )}
            {recap && (
                <section aria-labelledby="world-ledger-recap" className="rounded-2xl border border-cyan-300/20 bg-cyan-950/15 p-4">
                    <h3 id="world-ledger-recap" className="mb-2 text-xs font-semibold uppercase tracking-[0.14em] text-cyan-200">Previously here</h3>
                    <p className="whitespace-pre-wrap text-sm leading-relaxed text-gray-200">{recap}</p>
                </section>
            )}
            {hasPendingRevision && (
                <section className="rounded-2xl border border-violet-300/25 bg-violet-950/15 p-4" aria-label="World additions available to introduce">
                    <h3 className="text-sm font-semibold text-violet-100">New world details are ready</h3>
                    <p className="mt-1 text-xs leading-relaxed text-violet-100/75">
                        {createdSummary || `${revisionSummary.filled || 0} existing details updated`} can be introduced here without changing earlier moments.
                    </p>
                    <button
                        type="button"
                        disabled={introducing || !timelineId || !Number.isInteger(scene?.play_version)}
                        onClick={onIntroduce}
                        className="mt-3 inline-flex min-h-[44px] items-center justify-center gap-2 rounded-xl border border-violet-300/30 bg-violet-400/15 px-4 text-sm font-semibold text-violet-100 hover:bg-violet-400/25 disabled:opacity-50"
                    >
                        {introducing && <Loader2 size={14} className="animate-spin" />}
                        Introduce here
                    </button>
                </section>
            )}
            {activeThreads.length > 0 && (
                <section aria-labelledby="world-ledger-threads" className="space-y-2">
                    <h3 id="world-ledger-threads" className="text-xs font-semibold uppercase tracking-[0.14em] text-gray-400">Open threads</h3>
                    <ul className="space-y-2">
                        {activeThreads.map((thread, index) => {
                            const causeVisible = thread?.cause_event_id && visibleEventIds.has(thread.cause_event_id);
                            const causeId = causeVisible ? eventDomId(thread.cause_event_id) : null;
                            return (
                                <li key={thread.id || `${thread.summary || 'thread'}-${index}`} className="rounded-xl border border-orange-300/15 bg-orange-950/10 px-3.5 py-3">
                                    <div className="flex flex-wrap items-center gap-2">
                                        <span className="rounded-full border border-orange-300/20 bg-orange-400/10 px-2 py-0.5 text-xs font-semibold capitalize text-orange-100">{thread.status || 'active'}</span>
                                        {thread.location && <span className="text-xs text-gray-500">{thread.location}</span>}
                                    </div>
                                    <p className="mt-2 text-sm leading-relaxed text-gray-200">{thread.summary}</p>
                                    {causeId && (
                                        <a
                                            href={`#${causeId}`}
                                            onClick={(click) => {
                                                click.preventDefault();
                                                const target = document.getElementById(causeId);
                                                target?.scrollIntoView?.({ block: 'center' });
                                                target?.focus?.();
                                            }}
                                            className="mt-1 inline-flex min-h-[44px] items-center text-sm font-medium text-cyan-300 underline underline-offset-2 hover:text-cyan-100"
                                        >
                                            Why?
                                        </a>
                                    )}
                                </li>
                            );
                        })}
                    </ul>
                </section>
            )}
            <section aria-labelledby="world-ledger-history" className="space-y-2">
                <div className="flex items-baseline justify-between gap-3">
                    <h3 id="world-ledger-history" className="text-xs font-semibold uppercase tracking-[0.14em] text-gray-400">Recent history</h3>
                    {history.length > 0 && <span className="text-xs text-gray-600">Newest first</span>}
                </div>
                <SceneHistory scene={scene} timelineId={timelineId} view={view} onRestore={onRestore} busy={busy} />
            </section>
        </div>
    );
}

function PlayerMap({ scene, timelineId, ownerKey, isCurrentOwner, playVersion, travel, busyAction, onOwnerChange, calendar }) {
    const location = scene?.location;
    const currentName = scenePlace(scene);
    const destinations = Array.isArray(scene?.nearby) ? scene.nearby : [];
    const present = (Array.isArray(scene?.present) ? scene.present : []).filter(isPresentPerson);
    const companions = present.filter((person) => person.can_accompany === true);
    const [excludedCompanions, setExcludedCompanions] = useState(() => new Set());
    const [error, setError] = useState('');
    const [travelingTo, setTravelingTo] = useState(null);
    const travelLock = useRef(false);

    useEffect(() => {
        setExcludedCompanions(new Set());
        setTravelingTo(null);
        setError('');
    }, [timelineId, location?.id]);

    const accompanyCharacterIds = companions
        .filter((person) => !excludedCompanions.has(person.character_id))
        .map((person) => person.character_id);

    const handleTravel = async (destination) => {
        if (!timelineId || !Number.isInteger(playVersion) || !destination?.id || destination.available === false || scene?.needs_link || scene?.rewound || busyAction || travelingTo || travelLock.current) return;
        travelLock.current = true;
        const requestOwnerKey = ownerKey;
        setError('');
        setTravelingTo(destination.id);
        try {
            const result = await travel.mutateAsync({
                timelineId,
                playVersion,
                destination_location_id: destination.id,
                accompany_character_ids: accompanyCharacterIds,
            });
            if (!isCurrentOwner(requestOwnerKey)) return;
            toast.success(`Traveled to ${destination.name}`);
            setExcludedCompanions(new Set());
            onOwnerChange?.(result);
        } catch (err) {
            if (isCurrentOwner(requestOwnerKey)) setError(err?.message || `Could not travel to ${destination.name}`);
        } finally {
            travelLock.current = false;
            if (isCurrentOwner(requestOwnerKey)) setTravelingTo(null);
        }
    };

    return (
        <div className="space-y-4">
            <section aria-labelledby="ledger-map-current" className="rounded-2xl border border-emerald-300/20 bg-emerald-950/10 p-4">
                <h3 id="ledger-map-current" className="text-xs font-semibold uppercase tracking-[0.14em] text-emerald-200">You are here</h3>
                <p className="mt-2 flex items-start gap-2 text-base font-semibold text-white">
                    <MapPin size={17} className="mt-0.5 shrink-0 text-emerald-300" />
                    <span>{currentName}</span>
                </p>
                {location?.status && <p className="mt-1 text-xs capitalize text-gray-400">{location.status}</p>}
                {scene?.needs_link && <p className="mt-2 text-xs text-amber-200">This place needs linking before travel can be confirmed.</p>}
            </section>
            {companions.length > 0 && (
                <fieldset className="space-y-2 rounded-xl border border-purple-300/15 bg-purple-950/10 p-3.5">
                    <legend className="px-1 text-xs font-semibold uppercase tracking-[0.14em] text-purple-200">Bring along</legend>
                    <div className="flex flex-wrap gap-2">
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
                                        'min-h-[44px] rounded-full border px-3 text-sm font-medium transition-colors',
                                        included
                                            ? 'border-emerald-300/25 bg-emerald-400/10 text-emerald-100'
                                            : 'border-white/10 bg-white/[0.03] text-gray-400',
                                    )}
                                >
                                    {included ? `Bring ${person.name || 'companion'}` : `Leave ${person.name || 'companion'} here`}
                                </button>
                            );
                        })}
                    </div>
                </fieldset>
            )}

            <section aria-labelledby="ledger-map-routes" className="space-y-2">
                <div className="flex items-baseline justify-between gap-2">
                    <h3 id="ledger-map-routes" className="text-xs font-semibold uppercase tracking-[0.14em] text-gray-400">Reachable from here</h3>
                    <span className="text-xs text-gray-500">Travel cost uses this world&apos;s clock</span>
                </div>
                {destinations.length ? (
                    <ul className="space-y-2">
                        {destinations.map((destination) => {
                            const available = destination.available !== false;
                            const cost = formatTravelCost(destination.travel_ticks, calendar);
                            const reason = scene?.rewound ? 'Continue on a new path before traveling.' : destination.reason;
                            const reasonId = `route-reason-${destination.id}`;
                            return (
                                <li key={destination.id}>
                                    <button
                                        type="button"
                                        disabled={!available || Boolean(busyAction) || Boolean(travelingTo) || travel.isPending || !Number.isInteger(playVersion) || scene?.needs_link || scene?.rewound}
                                        onClick={() => handleTravel(destination)}
                                        aria-describedby={reason ? reasonId : undefined}
                                        className="flex min-h-[52px] w-full items-center justify-between gap-3 rounded-xl border border-white/10 bg-white/[0.035] px-3.5 py-2.5 text-left text-sm transition-colors hover:border-emerald-300/30 hover:bg-emerald-400/10 disabled:cursor-not-allowed disabled:opacity-55"
                                    >
                                        <span className="min-w-0">
                                            <span className="block truncate font-semibold text-gray-100">{destination.name}</span>
                                            {reason && <span id={reasonId} className="mt-0.5 block text-xs text-gray-400">{reason}</span>}
                                        </span>
                                        <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-cyan-200">
                                            <Clock size={12} />
                                            {cost || 'Route'}
                                        </span>
                                    </button>
                                </li>
                            );
                        })}
                    </ul>
                ) : (
                    <p className="rounded-xl border border-white/10 bg-white/[0.025] p-3.5 text-sm text-gray-400">No connected destinations are known from this place.</p>
                )}
                {error && <p role="alert" className="rounded-lg bg-rose-950/20 px-3 py-2 text-sm text-rose-200">{error}</p>}
            </section>
            <section aria-labelledby="ledger-map-present" className="space-y-2">
                <h3 id="ledger-map-present" className="text-xs font-semibold uppercase tracking-[0.14em] text-gray-400">With you</h3>
                {present.length ? (
                    <ul className="flex flex-wrap gap-2" aria-label="People confirmed present">
                        {present.map((person) => (
                            <li key={person.character_id || person.id} className="inline-flex min-h-[40px] items-center gap-2 rounded-full border border-purple-300/20 bg-purple-400/10 px-3 text-sm text-purple-100">
                                {person.avatar_path && <img src={`/api/v2/characters/${person.character_id || person.id}/avatar`} alt="" className="h-6 w-6 rounded-full object-cover" />}
                                <span>{person.name || 'Someone present'}</span>
                            </li>
                        ))}
                    </ul>
                ) : (
                    <p className="text-sm text-gray-500">You are here alone.</p>
                )}
            </section>
        </div>
    );
}

function PlayerYou({ scene, timelineId, ownerKey, isCurrentOwner, playVersion, act, busyAction, setBusyAction, onOwnerChange }) {
    const [recipientByObject, setRecipientByObject] = useState({});
    const [notice, setNotice] = useState('');
    const locationId = scene?.location?.id || scene?.world_clock?.location_id || null;
    const present = (Array.isArray(scene?.present) ? scene.present : []).filter(isPresentPerson);
    const objects = (Array.isArray(scene?.objects) ? scene.objects : []).filter((object) => {
        if (!object?.id) return false;
        if (object.holder === 'persona') return true;
        return Boolean(locationId && object.holder === `location:${locationId}`);
    });
    const inventory = Array.isArray(scene?.inventory) ? scene.inventory : [];
    const knownObjectNames = new Set(objects.map((object) => String(object.name || '').trim().toLocaleLowerCase()));
    const untrackedInventory = inventory.filter((item) => {
        const name = typeof item === 'string' ? item : item?.name;
        return name && !knownObjectNames.has(String(name).trim().toLocaleLowerCase());
    });
    const timeLoop = scene?.time_loop && typeof scene.time_loop === 'object' ? scene.time_loop : null;

    const actionLock = useRef(false);
    const performAction = async (action, object, targetId = null) => {
        if (!timelineId || !Number.isInteger(playVersion) || !object?.id || busyAction || actionLock.current) return;
        actionLock.current = true;
        const requestOwnerKey = ownerKey;
        setNotice('');
        setBusyAction(object.id);
        try {
            const result = await act.mutateAsync({
                timelineId,
                playVersion,
                action,
                object_id: object.id,
                ...(targetId ? { target_id: targetId } : {}),
            });
            if (!isCurrentOwner(requestOwnerKey)) return;
            setNotice(actionMessage(result, action, object.name));
            onOwnerChange?.(result);
        } catch (err) {
            if (isCurrentOwner(requestOwnerKey)) setNotice(err?.message || `Could not ${action} ${object.name}.`);
        } finally {
            actionLock.current = false;
            if (isCurrentOwner(requestOwnerKey)) setBusyAction(null);
        }
    };

    return (
        <div className="space-y-4">
            <section className="rounded-2xl border border-sky-300/20 bg-sky-950/10 p-4" aria-labelledby="ledger-you-title">
                <h3 id="ledger-you-title" className="text-xs font-semibold uppercase tracking-[0.14em] text-sky-200">You are</h3>
                <p className="mt-2 text-lg font-semibold text-white">{scene?.persona?.name || 'Traveler'}</p>
                {scene?.persona?.role && <p className="mt-1 text-sm text-gray-300">{scene.persona.role}</p>}
            </section>

            {timeLoop && (
                <section className="rounded-2xl border border-cyan-300/25 bg-cyan-950/15 p-4" aria-labelledby="ledger-time-loop">
                    <h3 id="ledger-time-loop" className="flex items-center gap-2 text-sm font-semibold text-cyan-100">
                        <Clock size={14} /> Time loop {timeLoop.loop_count ? `#${timeLoop.loop_count}` : 'in effect'}
                    </h3>
                    <p className="mt-2 text-sm leading-relaxed text-gray-300">The world returned to an earlier moment. Only the continuity shown here remains with you.</p>
                    {Array.isArray(timeLoop.retained_memories) && timeLoop.retained_memories.length > 0 && (
                        <ul className="mt-2 space-y-1 text-sm text-cyan-100/90">
                            {timeLoop.retained_memories.map((memory, index) => <li key={`${memory}-${index}`} className="border-l border-cyan-300/35 pl-2">{memory}</li>)}
                        </ul>
                    )}
                </section>
            )}

            <section aria-labelledby="ledger-inventory-title" className="space-y-2">
                <div className="flex items-baseline justify-between gap-2">
                    <h3 id="ledger-inventory-title" className="text-xs font-semibold uppercase tracking-[0.14em] text-gray-400">Inventory</h3>
                    <span className="text-xs text-gray-500">{objects.filter((object) => object.holder === 'persona').length} carried</span>
                </div>
                {objects.length || untrackedInventory.length ? (
                    <ul className="space-y-2">
                        {objects.map((object) => {
                            const held = object.holder === 'persona';
                            const here = !held && object.holder === `location:${locationId}`;
                            const portable = object.portable === true;
                            const recipientId = recipientByObject[object.id] || '';
                            const pending = busyAction === object.id;
                            return (
                                <li key={object.id} className="rounded-xl border border-white/10 bg-white/[0.035] p-3.5">
                                    <div className="flex items-start justify-between gap-3">
                                        <div className="min-w-0">
                                            <p className="truncate text-sm font-semibold text-gray-100">{object.name || 'Unlabelled item'}</p>
                                            <p className="mt-1 text-xs text-gray-400">
                                                {held ? 'With you' : here ? 'Here' : 'Nearby'}
                                                <span aria-hidden="true"> · </span>
                                                Condition: {object.condition || 'not recorded'}
                                            </p>
                                        </div>
                                        <Package size={15} className="mt-0.5 shrink-0 text-amber-200" aria-hidden="true" />
                                    </div>
                                    <div className="mt-3 flex flex-wrap gap-2">
                                        <button type="button" onClick={() => performAction('inspect', object)} disabled={pending || Boolean(busyAction) || !Number.isInteger(playVersion)} className="min-h-[44px] rounded-lg border border-white/10 bg-white/[0.04] px-3 text-sm font-medium text-gray-200 hover:bg-white/[0.08] disabled:opacity-50">Inspect</button>
                                        {here && portable && (
                                            <button type="button" onClick={() => performAction('take', object)} disabled={pending || Boolean(busyAction) || !Number.isInteger(playVersion)} className="min-h-[44px] rounded-lg border border-emerald-300/20 bg-emerald-400/10 px-3 text-sm font-medium text-emerald-100 hover:bg-emerald-400/20 disabled:opacity-50">Take</button>
                                        )}
                                        {held && (
                                            <button type="button" onClick={() => performAction('drop', object)} disabled={pending || Boolean(busyAction) || !Number.isInteger(playVersion)} className="min-h-[44px] rounded-lg border border-amber-300/20 bg-amber-400/10 px-3 text-sm font-medium text-amber-100 hover:bg-amber-400/20 disabled:opacity-50">Drop</button>
                                        )}
                                        {held && present.length > 0 && (
                                            <div className="flex min-w-full flex-wrap items-center gap-2 sm:min-w-0">
                                                <label className="sr-only" htmlFor={`give-to-${object.id}`}>Give {object.name} to</label>
                                                <select
                                                    id={`give-to-${object.id}`}
                                                    value={recipientId}
                                                    onChange={(event) => setRecipientByObject((previous) => ({ ...previous, [object.id]: event.target.value }))}
                                                    disabled={pending || Boolean(busyAction)}
                                                    className="min-h-[44px] min-w-[150px] flex-1 rounded-lg border border-white/10 bg-gray-900 px-3 text-sm text-gray-100 focus:outline-none focus:ring-2 focus:ring-cyan-400/50"
                                                >
                                                    <option value="">Choose someone present</option>
                                                    {present.map((person) => <option key={person.character_id} value={person.character_id}>{person.name || 'Someone present'}</option>)}
                                                </select>
                                                <button
                                                    type="button"
                                                    onClick={() => performAction('give', object, recipientId)}
                                                    disabled={!recipientId || pending || Boolean(busyAction) || !Number.isInteger(playVersion)}
                                                    className="min-h-[44px] rounded-lg border border-purple-300/20 bg-purple-400/10 px-3 text-sm font-medium text-purple-100 hover:bg-purple-400/20 disabled:opacity-50"
                                                >
                                                    Give
                                                </button>
                                            </div>
                                        )}
                                    </div>
                                    {pending && <p role="status" className="mt-2 text-xs text-gray-400">Updating {object.name}…</p>}
                                </li>
                            );
                        })}
                        {untrackedInventory.map((item, index) => {
                            const name = typeof item === 'string' ? item : item?.name;
                            return (
                                <li key={`untracked-${name}-${index}`} className="rounded-xl border border-white/10 bg-white/[0.025] px-3.5 py-3">
                                    <p className="text-sm font-medium text-gray-200">{name}</p>
                                    <p className="mt-1 text-xs text-gray-500">Condition not recorded · actions unavailable until this item is linked to an object.</p>
                                </li>
                            );
                        })}
                    </ul>
                ) : (
                    <p className="rounded-xl border border-white/10 bg-white/[0.025] p-3.5 text-sm text-gray-400">Nothing is currently carried or within reach.</p>
                )}
                {notice && <p role="status" aria-live="polite" className="rounded-lg border border-cyan-300/15 bg-cyan-400/5 px-3 py-2 text-sm text-cyan-100">{notice}</p>}
            </section>
        </div>
    );
}

export default function WorldLedgerDrawer({
    open = true,
    scene: providedScene = null,
    view = 'play',
    initialTab = 'journal',
    onClose,
    onOwnerChange,
    onOpenBookView,
    onSwitchToWriteMode,
    activeChat = null,
    activeWorld = null,
}) {
    const timelineId = providedScene?.timeline_id || activeChat?.timeline_id || null;
    const sceneQuery = useScene(open ? timelineId : null, view);
    const scene = providedScene || sceneQuery.data || null;
    const sceneTimelineId = scene?.timeline_id || timelineId;
    const ownerKey = `${sceneTimelineId || ''}:${view}`;
    const ownerKeyRef = useRef(ownerKey);
    const mountedRef = useRef(true);
    ownerKeyRef.current = ownerKey;
    const isCurrentOwner = (requestOwnerKey) => mountedRef.current && ownerKeyRef.current === requestOwnerKey;
    const playVersion = scene?.play_version;
    const [activeTab, setActiveTab] = useState(() => validTab(initialTab));
    const [busyAction, setBusyAction] = useState(null);
    const actionLock = useRef(false);
    const [dialogError, setDialogError] = useState('');
    const panelRef = useRef(null);
    const closeButtonRef = useRef(null);
    const previousFocusRef = useRef(null);
    const act = useAct();
    const travel = useTravel();
    const forkHere = useForkHere();
    const introduce = useIntroduce();
    const rewind = useRewindTimeline();
    const { confirm } = useConfirmation();

    useEffect(() => {
        setActiveTab(validTab(initialTab));
        setBusyAction(null);
        setDialogError('');
    }, [initialTab, ownerKey]);

    useEffect(() => {
        mountedRef.current = true;
        ownerKeyRef.current = ownerKey;
        return () => {
            mountedRef.current = false;
            if (ownerKeyRef.current === ownerKey) ownerKeyRef.current = null;
        };
    }, [ownerKey]);

    useEffect(() => {
        if (!open) return undefined;
        previousFocusRef.current = document.activeElement;
        closeButtonRef.current?.focus();
        return () => {
            const previous = previousFocusRef.current;
            if (previous?.isConnected) previous.focus?.();
            previousFocusRef.current = null;
        };
    }, [open]);

    const calendar = useMemo(
        () => resolveCalendar(scene?.calendar || (view === 'director' ? activeWorld : null)),
        [scene?.calendar, activeWorld, view],
    );
    const day = scene?.world_clock?.day;
    const tick = scene?.world_clock?.tick;
    const clockHasTime = Number.isFinite(tick) || Boolean(scene?.world_clock?.time_of_day);
    const clockLabel = Number.isFinite(day)
        ? clockHasTime
            ? formatWorldClock(calendar, day, tick, scene?.world_clock?.time_of_day)
            : `${calendar.day_noun} ${day}`
        : 'Time unavailable';
    const placeLabel = scenePlace(scene);
    const sceneMissing = Boolean(sceneQuery.isLoading && !providedScene);

    const restoreMoment = async (moment, action) => {
        if (busyAction || actionLock.current || !Number.isInteger(playVersion)) return;
        const loop = action === 'time_loop';
        const branch = action === 'fork';
        const place = moment.location || 'an unlinked place';
        const when = Number.isFinite(moment.day)
            ? formatWorldClock(calendar, moment.day, moment.tick ?? null, null) : 'this earlier moment';
        const ok = await confirm({
            title: loop ? 'Start a time loop?' : branch ? 'Take an alternative path?' : 'Rewind here?',
            message: `Return to ${place} at ${when}? The original future stays preserved. ` + (loop
                ? 'Carry your skills and retained memories, but not your current inventory.'
                : branch ? 'A new Chronicle will open at that moment.' : 'Playing from here will start a new path.'),
            confirmText: loop ? 'Start time loop' : branch ? 'Open path' : 'Rewind',
        });
        if (!ok || !isCurrentOwner(ownerKey)) return;
        actionLock.current = true;
        setDialogError('');
        setBusyAction('rewind');
        let restored;
        try {
            restored = await rewind.mutateAsync({
                timelineId: sceneTimelineId, commitId: moment.commit_id, playVersion,
                ...(loop ? { mode: 'time_loop' } : {}),
            });
            if (!isCurrentOwner(ownerKey)) return;
            const result = branch
                ? await forkHere.mutateAsync({ timelineId: sceneTimelineId, playVersion: restored.play_version })
                : restored;
            if (isCurrentOwner(ownerKey)) onOwnerChange?.(result);
        } catch (error) {
            if (isCurrentOwner(ownerKey)) setDialogError(
                (restored ? 'Rewound, but the new path did not open. ' : '') +
                (error?.data?.error || error.message || 'Could not change paths.'),
            );
        } finally {
            actionLock.current = false;
            if (isCurrentOwner(ownerKey)) setBusyAction(null);
        }
    };

    const runForkHere = async () => {
        if (!sceneTimelineId || !Number.isInteger(playVersion) || busyAction || actionLock.current) return;
        actionLock.current = true;
        const requestOwnerKey = ownerKey;
        setDialogError('');
        setBusyAction('fork-here');
        try {
            const result = await forkHere.mutateAsync({ timelineId: sceneTimelineId, playVersion });
            if (!isCurrentOwner(requestOwnerKey)) return;
            onOwnerChange?.(result);
        } catch (error) {
            if (isCurrentOwner(requestOwnerKey)) setDialogError(error?.message || 'Could not continue on a new path.');
        } finally {
            actionLock.current = false;
            if (isCurrentOwner(requestOwnerKey)) setBusyAction(null);
        }
    };

    const runIntroduce = async () => {
        if (!sceneTimelineId || !Number.isInteger(playVersion) || busyAction || actionLock.current) return;
        actionLock.current = true;
        const requestOwnerKey = ownerKey;
        setDialogError('');
        setBusyAction('introduce');
        try {
            const result = await introduce.mutateAsync({
                timelineId: sceneTimelineId,
                playVersion,
                world_revision: scene.latest_world_revision,
            });
            if (!isCurrentOwner(requestOwnerKey)) return;
            onOwnerChange?.(result);
            toast.success('New details introduced at this moment');
        } catch (error) {
            if (isCurrentOwner(requestOwnerKey)) setDialogError(error?.message || 'Could not introduce these world details.');
        } finally {
            actionLock.current = false;
            if (isCurrentOwner(requestOwnerKey)) setBusyAction(null);
        }
    };

    const handlePanelKeyDown = (event) => {
        if (!panelRef.current) return;
        const tabTarget = event.target.closest?.('[role="tab"]');
        if (tabTarget && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
            const tabs = [...panelRef.current.querySelectorAll('[role="tab"]')];
            const currentIndex = tabs.indexOf(tabTarget);
            const nextIndex = event.key === 'Home'
                ? 0
                : event.key === 'End'
                    ? tabs.length - 1
                    : (currentIndex + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
            event.preventDefault();
            setActiveTab(tabs[nextIndex]?.id.replace('world-ledger-tab-', '') || 'journal');
            tabs[nextIndex]?.focus();
            return;
        }
        if (event.key !== 'Tab') return;
        const focusable = [...panelRef.current.querySelectorAll(
            'button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
        )].filter((element) => !element.closest('[hidden]') && element.tabIndex !== -1);
        if (!focusable.length) return;
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    };

    if (!open) return null;

    return (
        <ModalOverlay
            isOpen={open}
            onClose={onClose}
            closeOnBackdrop={Boolean(onClose)}
            centered={false}
            className="z-50 flex justify-end bg-black/60 backdrop-blur-sm"
        >
            <section
                ref={panelRef}
                role="dialog"
                aria-modal="true"
                aria-labelledby="world-ledger-title"
                data-testid="world-ledger-drawer"
                onClick={(event) => event.stopPropagation()}
                onKeyDown={handlePanelKeyDown}
                className="flex h-full w-full max-w-2xl flex-col overflow-hidden border-l border-[var(--atelier-border)] bg-[var(--atelier-surface)] text-[var(--atelier-text)] shadow-2xl"
            >
                <header className="shrink-0 border-b border-[var(--atelier-border)] bg-[var(--atelier-surface)] px-4 pb-3 pt-4 sm:px-6">
                    <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0">
                            <h2 id="world-ledger-title" className="truncate font-serif text-xl font-semibold text-[var(--atelier-text)]">
                                {scene?.world_name || activeWorld?.name || 'Journal'}
                            </h2>
                            <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-[var(--atelier-text-secondary)]">
                                <span>{clockLabel}</span>
                                <span aria-hidden="true" className="text-white/25">·</span>
                                <span className="inline-flex items-center gap-1.5"><MapPin size={13} className="text-emerald-300" />{placeLabel}</span>
                            </p>
                        </div>
                        <button
                            ref={closeButtonRef}
                            type="button"
                            onClick={onClose}
                            aria-label="Close Journal"
                            className="inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl border border-white/10 text-[var(--atelier-text-muted)] hover:bg-white/[0.06] hover:text-white focus:outline-none focus:ring-2 focus:ring-[var(--atelier-accent)]"
                        >
                            <X size={18} />
                        </button>
                    </div>
                    {scene?.persona && <p className="mt-2 text-xs text-[var(--atelier-text-muted)]">You are {scene.persona.name || 'Traveler'}</p>}
                    <div role="tablist" aria-label="Life journal" aria-orientation="horizontal" className="mt-4 grid grid-cols-4 gap-1 rounded-xl border border-[var(--atelier-border)] bg-[var(--atelier-sunken)] p-1">
                        {TABS.map(({ id, label, icon: Icon }) => (
                            <button
                                key={id}
                                id={`world-ledger-tab-${id}`}
                                type="button"
                                role="tab"
                                aria-label={label}
                                aria-selected={activeTab === id}
                                aria-controls={`world-ledger-panel-${id}`}
                                tabIndex={activeTab === id ? 0 : -1}
                                onClick={() => setActiveTab(id)}
                                className={clsx(
                                    'inline-flex min-h-[44px] items-center justify-center gap-1.5 rounded-lg px-2 text-xs font-semibold transition-colors focus:outline-none focus:ring-2 focus:ring-[var(--atelier-accent)]',
                                    activeTab === id
                                        ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-text)] shadow-sm'
                                        : 'text-[var(--atelier-text-muted)] hover:bg-white/[0.04] hover:text-[var(--atelier-text)]',
                                )}
                            >
                                <Icon size={14} aria-hidden="true" />
                                <span className="hidden sm:inline">{label}</span>
                                <span className="sm:hidden">{label === 'Relationships' ? 'Relations' : label}</span>
                            </button>
                        ))}
                    </div>
                </header>

                {scene?.rewound && scene?.chat_id && (
                    <div className="shrink-0 border-b border-amber-300/20 bg-amber-950/20 px-4 py-3 sm:px-6">
                        <div className="flex flex-wrap items-center justify-between gap-3">
                            <p className="min-w-0 flex-1 text-sm text-amber-100">The original future is preserved. Continue on a new path from here.</p>
                            <button
                                type="button"
                                onClick={runForkHere}
                                disabled={busyAction === 'fork-here' || !Number.isInteger(playVersion)}
                                className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-xl border border-amber-200/25 bg-amber-300/10 px-3.5 text-sm font-semibold text-amber-100 hover:bg-amber-300/20 disabled:opacity-50"
                            >
                                {busyAction === 'fork-here' && <Loader2 size={14} className="animate-spin" />}
                                Continue on a new path
                            </button>
                        </div>
                    </div>
                )}

                {dialogError && <p role="alert" className="mx-4 mt-3 rounded-xl border border-rose-300/20 bg-rose-950/20 px-3.5 py-2.5 text-sm text-rose-100 sm:mx-6">{dialogError}</p>}

                <div
                    id={`world-ledger-panel-${activeTab}`}
                    role="tabpanel"
                    aria-labelledby={`world-ledger-tab-${activeTab}`}
                    tabIndex={0}
                    className="min-h-0 flex-1 overflow-y-auto px-4 py-4 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--atelier-accent)] sm:px-6"
                >
                    {sceneMissing ? (
                        <div role="status" className="flex min-h-32 items-center justify-center gap-2 text-sm text-[var(--atelier-text-muted)]">
                            <Loader2 size={16} className="animate-spin" /> Loading this moment…
                        </div>
                    ) : !scene ? (
                        <div role="status" className="rounded-xl border border-amber-300/20 bg-amber-950/15 p-4 text-sm text-amber-100">
                            This life has no readable scene yet.
                        </div>
                    ) : activeTab === 'journal' ? (
                        <PlayerJournal
                            scene={scene}
                            timelineId={sceneTimelineId}
                            view={view}
                            onIntroduce={runIntroduce}
                            introducing={busyAction === 'introduce'}
                            onRestore={restoreMoment}
                            busy={Boolean(busyAction) || !Number.isInteger(playVersion)}
                        />
                    ) : activeTab === 'map' ? (
                        <PlayerMap
                            key={ownerKey}
                            scene={scene}
                            timelineId={sceneTimelineId}
                            ownerKey={ownerKey}
                            isCurrentOwner={isCurrentOwner}
                            playVersion={playVersion}
                            travel={travel}
                            busyAction={busyAction}
                            onOwnerChange={onOwnerChange}
                            calendar={calendar}
                        />
                    ) : activeTab === 'relationships' ? (
                        <section aria-labelledby="world-ledger-relationships" className="space-y-3">
                            <h3 id="world-ledger-relationships" className="text-xs font-semibold uppercase tracking-[0.14em] text-gray-400">Known relationships</h3>
                            {Array.isArray(scene.relationships) && scene.relationships.length ? (
                                <ul className="space-y-2">
                                    {scene.relationships.map((relationship, index) => (
                                        <li key={relationship.id || relationship.character_id || `${relationship.target_name || relationship.name || 'relationship'}-${index}`} className="rounded-xl border border-pink-300/15 bg-pink-950/10 px-3.5 py-3">
                                            <div className="flex flex-wrap items-center justify-between gap-2">
                                                <span className="font-semibold text-pink-100">{relationship.target_name || relationship.name || 'Someone known'}</span>
                                                {Number.isFinite(relationship.affinity) && <span className="rounded-full border border-pink-300/20 bg-pink-400/10 px-2 py-0.5 text-xs text-pink-100">{relationship.affinity}%</span>}
                                            </div>
                                            {relationship.status && <p className="mt-1 text-sm text-gray-300">{relationship.status}</p>}
                                            {relationship.last_shift_reason && <p className="mt-1 text-xs text-gray-500">{relationship.last_shift_reason}</p>}
                                        </li>
                                    ))}
                                </ul>
                            ) : (
                                <p className="rounded-xl border border-white/10 bg-white/[0.025] p-3.5 text-sm text-gray-400">No relationship details are known yet.</p>
                            )}
                        </section>
                    ) : (
                        <PlayerYou
                            key={ownerKey}
                            scene={scene}
                            timelineId={sceneTimelineId}
                            ownerKey={ownerKey}
                            isCurrentOwner={isCurrentOwner}
                            playVersion={playVersion}
                            act={act}
                            busyAction={busyAction}
                            setBusyAction={setBusyAction}
                            onOwnerChange={onOwnerChange}
                        />
                    )}
                </div>
                {TABS.filter((tab) => tab.id !== activeTab).map((tab) => (
                    <div
                        key={tab.id}
                        id={`world-ledger-panel-${tab.id}`}
                        role="tabpanel"
                        aria-labelledby={`world-ledger-tab-${tab.id}`}
                        hidden
                    />
                ))}

                {(onOpenBookView || onSwitchToWriteMode) && (
                    <footer className="shrink-0 border-t border-[var(--atelier-border)] bg-[var(--atelier-surface)] px-4 py-3 sm:px-6">
                        <div className="flex flex-wrap gap-2">
                            {onSwitchToWriteMode && <button type="button" onClick={onSwitchToWriteMode} className="inline-flex min-h-[44px] flex-1 items-center justify-center gap-2 rounded-xl border border-[var(--atelier-accent)]/30 bg-[var(--atelier-accent-soft)] px-3 text-sm font-semibold text-[var(--atelier-accent)]">Write</button>}
                            {onOpenBookView && <button type="button" onClick={onOpenBookView} className="inline-flex min-h-[44px] flex-1 items-center justify-center gap-2 rounded-xl border border-[var(--atelier-border)] bg-[var(--atelier-sunken)] px-3 text-sm font-semibold text-[var(--atelier-text)]"><BookOpen size={14} /> Book</button>}
                        </div>
                    </footer>
                )}
            </section>
        </ModalOverlay>
    );
}
