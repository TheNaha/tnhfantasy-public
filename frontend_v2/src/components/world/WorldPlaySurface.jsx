import React, { useMemo } from 'react';
import { BookOpen, Clock, Compass, GitBranch, Heart, MapPin, Sparkles, User, Users } from 'lucide-react';
import { QueryErrorState } from '../common/QueryState';
import { formatWorldClock, resolveCalendar } from '../../utils/worldClock';

const openingOrder = (a, b) => {
    if (Boolean(a?.is_primary) !== Boolean(b?.is_primary)) return a?.is_primary ? -1 : 1;
    const variantA = typeof a?.variant_index === 'number' ? a.variant_index : Number.MAX_SAFE_INTEGER;
    const variantB = typeof b?.variant_index === 'number' ? b.variant_index : Number.MAX_SAFE_INTEGER;
    return variantA - variantB || (a?.name || '').localeCompare(b?.name || '');
};

function formatTravelTicks(ticks, minutesPerHour) {
    const totalMinutes = Math.max(0, Number(ticks) || 0);
    const hours = Math.floor(totalMinutes / Math.max(1, minutesPerHour || 60));
    const minutes = totalMinutes % Math.max(1, minutesPerHour || 60);
    if (hours && minutes) return `about ${hours}h ${minutes}m`;
    if (hours) return `about ${hours}h`;
    return `about ${minutes}m`;
}

function SceneActions({ scene, showOtherLives, onToggleOtherLives, onOpenLedger, availableTimelines }) {
    const hasScene = Boolean(scene);
    return (
        <nav aria-label="World journal and views" className="mt-6 grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
            <button type="button" disabled={!hasScene} onClick={() => onOpenLedger('map')} className="inline-flex min-h-11 items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.04] px-4 py-2 text-sm font-medium text-gray-200 transition hover:border-cyan-300/40 hover:bg-cyan-500/10 disabled:cursor-not-allowed disabled:opacity-45">
                <Compass size={15} aria-hidden="true" /> Map
            </button>
            <button type="button" disabled={!hasScene} onClick={() => onOpenLedger('journal')} className="inline-flex min-h-11 items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.04] px-4 py-2 text-sm font-medium text-gray-200 transition hover:border-cyan-300/40 hover:bg-cyan-500/10 disabled:cursor-not-allowed disabled:opacity-45">
                <BookOpen size={15} aria-hidden="true" /> Journal
            </button>
            <button type="button" disabled={!hasScene} onClick={() => onOpenLedger('relationships')} className="inline-flex min-h-11 items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.04] px-4 py-2 text-sm font-medium text-gray-200 transition hover:border-pink-300/40 hover:bg-pink-500/10 disabled:cursor-not-allowed disabled:opacity-45">
                <Heart size={15} aria-hidden="true" /> Relationships
            </button>
            <button type="button" disabled={availableTimelines.length === 0} onClick={onToggleOtherLives} aria-expanded={showOtherLives} className="inline-flex min-h-11 items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.04] px-4 py-2 text-sm font-medium text-gray-200 transition hover:border-violet-300/40 hover:bg-violet-500/10 disabled:cursor-not-allowed disabled:opacity-45">
                <GitBranch size={15} aria-hidden="true" /> Other lives
            </button>
        </nav>
    );
}

export default function WorldPlaySurface({
    world,
    dashboard,
    scene,
    sceneLoading,
    sceneError,
    onRetryScene,
    timelineId,
    selectedRunTimelineId,
    viewingAnotherPath,
    lastPlayedTimelineId,
    availableTimelines = [],
    showOtherLives,
    onToggleOtherLives,
    onSelectTimeline,
    onReturnToLastPlayed,
    onPlayThisPath,
    onOpenLedger,
    onNewLife,
}) {
    const cal = useMemo(() => resolveCalendar(world), [world]);
    const openings = useMemo(() => (dashboard?.scenarios || [])
        .filter((scenario) => (scenario.scenario_kind || 'opening') === 'opening')
        .slice()
        .sort(openingOrder)
        .slice(0, 3), [dashboard?.scenarios]);
    const locationsById = useMemo(
        () => Object.fromEntries((dashboard?.locations || []).map((location) => [location.id, location])),
        [dashboard?.locations],
    );
    const personasById = useMemo(
        () => Object.fromEntries((dashboard?.personas || []).map((persona) => [persona.id, persona])),
        [dashboard?.personas],
    );
    const clock = scene?.world_clock || null;
    const clockLabel = clock
        ? formatWorldClock(cal, clock.day ?? 1, clock.tick ?? null, clock.phase ?? clock.time_of_day)
        : null;
    const present = Array.isArray(scene?.present) ? scene.present : [];
    const nearby = Array.isArray(scene?.nearby) ? scene.nearby : [];
    const event = (Array.isArray(scene?.history) ? scene.history : []).find((item) => item?.summary);
    const pressure = (Array.isArray(scene?.threads) ? scene.threads : []).find((thread) => thread?.status !== 'resolved' && thread?.summary);
    const sceneLocation = scene?.location?.name || clock?.location || null;
    const selectedId = scene?.timeline_id || selectedRunTimelineId || timelineId;

    return (
        <main className="mx-auto max-w-7xl space-y-5 px-4 pb-10 pt-5 sm:px-6" aria-label={`${world?.name || 'World'} Play`}>
            {viewingAnotherPath && (
                <section aria-label="Viewing another path" className="flex flex-col gap-3 rounded-2xl border border-amber-300/25 bg-amber-950/20 p-4 sm:flex-row sm:items-center sm:justify-between sm:p-5">
                    <div className="min-w-0">
                        <div className="text-xs font-semibold uppercase tracking-[0.16em] text-amber-200">Viewing another path</div>
                        <p className="mt-1 text-sm text-amber-100/70">This inspection does not change which life you last played.</p>
                    </div>
                    <div className="flex shrink-0 flex-wrap gap-2">
                        <button type="button" onClick={onPlayThisPath} className="inline-flex min-h-11 items-center justify-center rounded-xl bg-amber-300 px-4 py-2 text-sm font-semibold text-gray-950 hover:bg-amber-200">
                            Play this path
                        </button>
                        <button type="button" onClick={onReturnToLastPlayed} className="inline-flex min-h-11 items-center justify-center rounded-xl border border-amber-200/25 bg-black/15 px-4 py-2 text-sm font-medium text-amber-100 hover:bg-black/25">
                            Back to last played
                        </button>
                    </div>
                </section>
            )}

            <SceneActions
                scene={scene}
                showOtherLives={showOtherLives}
                onToggleOtherLives={onToggleOtherLives}
                onOpenLedger={onOpenLedger}
                availableTimelines={availableTimelines}
            />

            {showOtherLives && (
                <section aria-label="Other lives" className="rounded-2xl border border-violet-300/20 bg-violet-950/15 p-4 sm:p-5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                            <h2 className="text-sm font-semibold text-violet-100">Other lives</h2>
                            <p className="mt-1 text-xs text-violet-100/60">Choose a life to inspect; returning to Play is always explicit.</p>
                        </div>
                        <button type="button" onClick={onToggleOtherLives} className="min-h-11 rounded-lg px-3 text-xs font-medium text-violet-100/75 hover:bg-white/5">Close</button>
                    </div>
                    <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                        {availableTimelines.map((timeline) => {
                            const selected = timeline.id === selectedId;
                            const isLastPlayed = timeline.id === lastPlayedTimelineId;
                            return (
                                <button
                                    key={timeline.id}
                                    type="button"
                                    aria-current={selected ? 'true' : undefined}
                                    onClick={() => onSelectTimeline(timeline.id)}
                                    className={`min-h-12 rounded-xl border px-3 py-2 text-left transition ${selected ? 'border-violet-300/45 bg-violet-400/15 text-violet-50' : 'border-white/10 bg-black/15 text-gray-200 hover:border-violet-300/30 hover:bg-violet-400/10'}`}
                                >
                                    <span className="block truncate text-sm font-medium">{timeline.name || `Life ${timeline.id.slice(0, 8)}`}</span>
                                    <span className="mt-0.5 block text-2xs text-gray-400">
                                        {selected ? 'Viewing now' : isLastPlayed ? 'Last played' : timeline.kind === 'story' ? 'Story path' : 'Chronicle path'}
                                    </span>
                                </button>
                            );
                        })}
                    </div>
                </section>
            )}

            {sceneLoading ? (
                <section aria-label="Loading scene" className="animate-pulse space-y-4 rounded-3xl border border-white/10 bg-gray-900/50 p-5 sm:p-8">
                    <div className="h-5 w-32 rounded bg-white/10" />
                    <div className="h-12 w-2/3 rounded bg-white/5" />
                    <div className="grid gap-3 sm:grid-cols-2"><div className="h-24 rounded-xl bg-white/5" /><div className="h-24 rounded-xl bg-white/5" /></div>
                </section>
            ) : sceneError ? (
                <section aria-label="Scene error" className="space-y-3">
                    <QueryErrorState noun="scene" error={sceneError} onRetry={onRetryScene} />
                    {viewingAnotherPath && <button type="button" onClick={onReturnToLastPlayed} className="min-h-11 rounded-xl border border-white/10 px-4 py-2 text-sm text-gray-200 hover:bg-white/5">Back to last played</button>}
                </section>
            ) : timelineId && !scene ? (
                <section role="alert" className="rounded-2xl border border-amber-300/25 bg-amber-950/15 p-5">
                    <h2 className="font-semibold text-amber-100">Scene unavailable</h2>
                    <p className="mt-1 text-sm text-amber-100/65">The selected life has no readable scene projection. No current scene is inferred from another view.</p>
                    <div className="mt-3 flex flex-wrap gap-2">
                        <button type="button" onClick={onRetryScene} className="min-h-11 rounded-xl border border-amber-200/20 px-4 py-2 text-sm text-amber-100 hover:bg-white/5">Retry scene</button>
                        {viewingAnotherPath && <button type="button" onClick={onReturnToLastPlayed} className="min-h-11 rounded-xl bg-amber-300 px-4 py-2 text-sm font-semibold text-gray-950">Back to last played</button>}
                    </div>
                </section>
            ) : scene ? (
                <div className="space-y-5">
                    {scene.approximate && (
                        <p role="status" className="rounded-xl border border-amber-300/25 bg-amber-950/20 px-4 py-3 text-sm text-amber-100">
                            Approximate scene — some earlier state could not be reconstructed exactly.
                        </p>
                    )}
                    <section className="grid gap-3 lg:grid-cols-2">
                        <article className="rounded-2xl border border-white/10 bg-gray-900/55 p-4 sm:p-5">
                            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-cyan-200"><User size={14} aria-hidden="true" /> You are</div>
                            <div className="mt-3 font-display text-xl font-semibold text-white">{scene.persona?.name || 'Traveler'}</div>
                            {scene.persona?.role && <p className="mt-1 text-sm text-gray-400">{scene.persona.role}</p>}
                        </article>
                        <article className="rounded-2xl border border-white/10 bg-gray-900/55 p-4 sm:p-5">
                            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-cyan-200"><MapPin size={14} aria-hidden="true" /> Where &amp; when</div>
                            <div className="mt-3 font-display text-xl font-semibold text-white">{sceneLocation || (scene.needs_link ? 'Place needs linking' : 'Location unknown')}</div>
                            {scene.location?.sub_location && <p className="mt-1 text-sm text-gray-300">{scene.location.sub_location}</p>}
                            {clockLabel && <p className="mt-1 flex items-center gap-1.5 text-sm text-gray-400"><Clock size={13} aria-hidden="true" />{clockLabel}</p>}
                            {scene.location?.status && scene.location.status !== 'open' && <p className="mt-1 text-xs text-amber-200">{scene.location.status}</p>}
                        </article>
                    </section>

                    {present.length > 0 && (
                        <section aria-labelledby="scene-present-heading" className="rounded-2xl border border-white/10 bg-gray-900/45 p-4 sm:p-5">
                            <h2 id="scene-present-heading" className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-gray-300"><Users size={14} aria-hidden="true" /> With you</h2>
                            <div className="mt-3 flex flex-wrap gap-2">
                                {present.map((person) => (
                                    <span key={person.id || person.character_id || person.name} className="inline-flex min-h-9 items-center gap-2 rounded-full border border-cyan-200/15 bg-cyan-950/25 px-3 py-1.5 text-sm text-cyan-50">
                                        {person.name || 'Unnamed companion'}
                                        {person.role && <span className="text-xs text-cyan-100/55">· {person.role}</span>}
                                    </span>
                                ))}
                            </div>
                        </section>
                    )}

                    {event && (
                        <section aria-label="Last observable event" className="rounded-2xl border border-white/10 bg-white/[0.035] p-4 sm:p-5">
                            <h2 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-gray-400"><Sparkles size={14} aria-hidden="true" /> Last observable event</h2>
                            <p className="mt-2 text-sm leading-6 text-gray-100">{event.summary}</p>
                        </section>
                    )}
                    {!event && scene.recap && (
                        <section aria-label="Previously in this life" className="rounded-2xl border border-white/10 bg-white/[0.035] p-4 sm:p-5">
                            <h2 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-gray-400"><BookOpen size={14} aria-hidden="true" /> Previously in this life</h2>
                            <p className="mt-2 text-sm leading-6 text-gray-100">{scene.recap}</p>
                        </section>
                    )}

                    {pressure && (
                        <section aria-label="Open pressure" className="rounded-2xl border border-amber-300/20 bg-amber-950/15 p-4 sm:p-5">
                            <h2 className="text-xs font-semibold uppercase tracking-[0.16em] text-amber-200">Open pressure</h2>
                            <p className="mt-2 text-sm leading-6 text-amber-50">{pressure.summary}</p>
                        </section>
                    )}

                    {nearby.length > 0 && (
                        <section aria-labelledby="nearby-heading" className="rounded-2xl border border-white/10 bg-gray-900/45 p-4 sm:p-5">
                            <h2 id="nearby-heading" className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-gray-300"><Compass size={14} aria-hidden="true" /> Connected places</h2>
                            <div className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                                {nearby.map((place) => {
                                    const available = place.available !== false;
                                    return (
                                        <button key={place.id} type="button" disabled={!available} onClick={() => onOpenLedger('map')} title={place.reason || undefined} className="flex min-h-12 items-center justify-between gap-3 rounded-xl border border-white/10 bg-black/15 px-3 py-2 text-left transition hover:border-cyan-300/35 hover:bg-cyan-500/10 disabled:cursor-not-allowed disabled:opacity-55">
                                            <span className="min-w-0">
                                                <span className="block truncate text-sm font-medium text-gray-100">{place.name}</span>
                                                {place.reason && !available && <span className="mt-0.5 block truncate text-2xs text-amber-200/70">{place.reason}</span>}
                                            </span>
                                            <span className="shrink-0 text-xs text-cyan-200">{formatTravelTicks(place.travel_ticks, cal.minutes_per_hour)}</span>
                                        </button>
                                    );
                                })}
                            </div>
                        </section>
                    )}
                </div>
            ) : (
                <section className="rounded-3xl border border-white/10 bg-gray-900/45 p-5 sm:p-7">
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                        <div>
                            <h2 className="font-display text-xl font-semibold text-white">Begin a life in {world?.name || 'this world'}</h2>
                            <p className="mt-1 max-w-2xl text-sm text-gray-400">Choose an opening, persona, place, and time when you enter. Nothing starts until you choose New life.</p>
                        </div>
                        <button type="button" onClick={onNewLife} className="inline-flex min-h-11 shrink-0 items-center justify-center rounded-xl bg-cyan-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-cyan-400">New life</button>
                    </div>
                    {openings.length > 0 && (
                        <div className="mt-5 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                            {openings.map((scenario) => {
                                const place = locationsById[scenario.location_id];
                                const persona = personasById[scenario.suggested_persona_id];
                                const time = formatWorldClock(cal, scenario.start_day ?? 1, scenario.start_tick ?? null, scenario.start_phase);
                                return (
                                    <article key={scenario.id} className="rounded-2xl border border-white/10 bg-black/20 p-4">
                                        <div className="flex items-center gap-2 text-2xs font-semibold uppercase tracking-wider text-cyan-200">
                                            {scenario.is_primary ? <Sparkles size={12} aria-hidden="true" /> : <Clock size={12} aria-hidden="true" />}
                                            {scenario.is_primary ? 'Recommended opening' : 'Opening'}
                                        </div>
                                        <h3 className="mt-2 text-sm font-semibold text-white">{scenario.name || 'Starting scene'}</h3>
                                        {(scenario.description || scenario.handoff_summary) && <p className="mt-1 line-clamp-2 text-xs leading-5 text-gray-400">{scenario.description || scenario.handoff_summary}</p>}
                                        <div className="mt-3 flex flex-wrap gap-1.5 text-2xs text-gray-300">
                                            <span className="inline-flex items-center gap-1 rounded-md border border-white/10 bg-white/[0.04] px-2 py-1"><Clock size={10} aria-hidden="true" />{time}</span>
                                            {place?.name && <span className="inline-flex items-center gap-1 rounded-md border border-white/10 bg-white/[0.04] px-2 py-1"><MapPin size={10} aria-hidden="true" />{place.name}</span>}
                                            {persona?.name && <span className="inline-flex items-center gap-1 rounded-md border border-white/10 bg-white/[0.04] px-2 py-1"><User size={10} aria-hidden="true" />{persona.name}</span>}
                                        </div>
                                    </article>
                                );
                            })}
                        </div>
                    )}
                </section>
            )}
        </main>
    );
}
