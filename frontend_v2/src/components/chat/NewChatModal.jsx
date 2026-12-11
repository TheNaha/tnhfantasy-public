import { useState, useEffect, useMemo } from 'react';
import { motion } from 'framer-motion';
import { X, Check, Globe, Users, User, BookOpen, MapPin } from 'lucide-react';
import ModalOverlay from '../common/ModalOverlay';
import { QueryErrorState } from '../common/QueryState';
import ClockDial from './WorldClock';
import { bucketWorldId, partitionByWorld, worldBadge } from '../workspace/worldScope';
import { formatWorldClock, resolveCalendar, tickOfPhase } from '../../utils/worldClock';

const CUSTOM_PERSONA = '__custom__';
const CUSTOM_LOCATION = '__custom__';

// `locations` is a prop, like every other input here, rather than a
// `useLocations()` call inside the wizard. The wizard is presentational and its
// caller already has to supply characters, lorebooks, personas and worlds; a
// data hook here meant every renderer of this modal needed a QueryClient it
// otherwise had no reason to have.
//
// `lorebooksError` / `onRetryLorebooks` are the same deal for the failure: the
// wizard cannot see the query that produced `lorebooks`, so it cannot report
// that the fetch failed. Without them, step 3's "No lorebooks yet" was
// rendered by a 503 on GET /api/v2/lorebooks, next to a wizard that claims you
// can add one later from the World page.
//
// `existingTimelines` (optional) is this character+world's already-lived
// timelines for the Step-1 spine strip: [{chat_id, name, start_day,
// start_tick, start_phase, head_summary?, commits?}]. `onResumeChat`
// (optional) navigates instead of creating when a strip entry is picked.
// Both default off — callers without chat data render the plain flow.
function NewChatModal({
    characters,
    lorebooks,
    locations = [],
    personas = [],
    worlds = [],
    onCreate,
    onClose,
    lorebooksError = null,
    onRetryLorebooks,
    initialWorldId = null,
    initialCharacterId = null,
    existingTimelines = [],
    onResumeChat = null,
}) {
    const [selectedCharacter, setSelectedCharacter] = useState(null);
    const [selectedLorebooks, setSelectedLorebooks] = useState([]);
    const [chatName, setChatName] = useState('New Chat');
    const [personaChoice, setPersonaChoice] = useState('');
    const [personaName, setPersonaName] = useState('');
    const [worldId, setWorldId] = useState('');
    const [storyTime, setStoryTime] = useState('');
    const [locationChoice, setLocationChoice] = useState('');
    const [customLocation, setCustomLocation] = useState('');
    const [isCreating, setIsCreating] = useState(false);
    const [step, setStep] = useState(0);
    const [startDay, setStartDay] = useState(1);
    const [startPhase, setStartPhase] = useState('');
    const [startTick, setStartTick] = useState(null);
    const [timelineChoice, setTimelineChoice] = useState('__new__');
    const [forkFromCommitId, setForkFromCommitId] = useState(null);
    // "Living world" entry rule: a new timeline cannot begin on a silent
    // default. Confirmations are VALUE-tracked, not booleans: confirming
    // records the exact {day, tick} (clock) or place name (location)
    // agreed to. Picking a character later prefills suggestions — when a
    // suggestion differs from the confirmed value the confirmation lapses
    // (and a "Begin here" affordance on that step re-confirms); when it
    // matches, the confirmation stands and no Back-trip is needed.
    // Resuming an existing timeline is exempt — its start was confirmed
    // when it was created.
    const [confirmedClock, setConfirmedClock] = useState(null);
    const [confirmedLocation, setConfirmedLocation] = useState(null);
    const selectedWorld = worlds.find(w => w.id === worldId) || null;
    const worldCal = useMemo(() => resolveCalendar(selectedWorld), [selectedWorld]);
    const worldDayNoun = worldCal.day_noun;
    const effectiveTick = startTick != null ? startTick : tickOfPhase(worldCal, startPhase || undefined);

    const selectedLocation = locations.find(l => l.id === locationChoice) || null;

    const bucketId = bucketWorldId(worlds);
    // World first (step 0): preselect the bucket (or the caller's entry-point
    // world) so every later step's pickers can scope to it. The backend
    // buckets anything still unset at create.
    useEffect(() => {
        if (worldId) return;
        if (initialWorldId) {
            setWorldId(initialWorldId);
        } else if (bucketId) {
            setWorldId(bucketId);
        } else if (worlds.length > 0) {
            setWorldId(worlds[0].id);
        }
    }, [initialWorldId, bucketId, worlds, worldId]);
    useEffect(() => {
        if (initialCharacterId && !selectedCharacter) {
            const found = characters.find(c => c.id === initialCharacterId);
            if (found) setSelectedCharacter(found);
        }
    }, [initialCharacterId, characters, selectedCharacter]);
    // Scoped pickers: every option is labelled by its world relationship to
    // the chosen world. Foreign options are disabled in the wizard — a
    // crossover is an explicit grant made from the World page, not a pick.
    const scopeWorldId = worldId || bucketId || null;
    const charParts = partitionByWorld(characters, scopeWorldId, bucketId);
    const locParts = partitionByWorld(locations, scopeWorldId, bucketId);
    const bookParts = partitionByWorld(lorebooks, scopeWorldId, bucketId);
    useEffect(() => {
        if (!scopeWorldId) return;
        if (selectedCharacter && partitionByWorld([selectedCharacter], scopeWorldId, bucketId).foreign.length) {
            setSelectedCharacter(null);
        }
        if (locationChoice && locationChoice !== CUSTOM_LOCATION && partitionByWorld(locations.filter(l => l.id === locationChoice), scopeWorldId, bucketId).foreign.length) {
            setLocationChoice('');
        }
        setSelectedLorebooks(prev => prev.filter(id => !partitionByWorld(lorebooks.filter(l => l.id === id), scopeWorldId, bucketId).foreign.length));
        // A foreign library persona can never be saved to this world without
        // a crossover grant (backend 400s), so clear a stale pick on re-scope
        // instead of letting Create fail after the wizard has closed.
        if (personaChoice && personaChoice !== CUSTOM_PERSONA) {
            const picked = personas.find(p => p.id === personaChoice);
            if (picked && picked.world_id && bucketId && picked.world_id !== bucketId && picked.world_id !== scopeWorldId) {
                setPersonaChoice('');
            }
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [scopeWorldId]);

    useEffect(() => {
        if (selectedCharacter) {
            setChatName(`Chat with ${selectedCharacter.name}`);

            // Basic heuristic to suggest time/location (kept from the text
            // wizard; the dial now renders whatever it suggests).
            const scenario = selectedCharacter.scenario || '';

            if (selectedCharacter.default_time) {
                setStoryTime(selectedCharacter.default_time);
                setStartPhase('');
                setStartTick(null);
            } else if (scenario.toLowerCase().includes('night') || scenario.toLowerCase().includes('evening')) {
                setStoryTime('Night');
                setStartPhase('');
                setStartTick(tickOfPhase(worldCal, 'Night'));
            } else if (scenario.toLowerCase().includes('morning') || scenario.toLowerCase().includes('day')) {
                setStoryTime('Morning');
                setStartPhase('');
                setStartTick(tickOfPhase(worldCal, 'Morning'));
            } else {
                setStoryTime('');
                setStartPhase('');
                setStartTick(null);
            }

            if (selectedCharacter.default_location) {
                setLocationChoice(CUSTOM_LOCATION);
                setCustomLocation(selectedCharacter.default_location);
            } else if (scenario.toLowerCase().includes('tavern')) {
                setLocationChoice(CUSTOM_LOCATION);
                setCustomLocation('Tavern');
            } else if (scenario.toLowerCase().includes('castle')) {
                setLocationChoice(CUSTOM_LOCATION);
                setCustomLocation('Castle');
            } else if (scenario.toLowerCase().includes('forest')) {
                setLocationChoice(CUSTOM_LOCATION);
                setCustomLocation('Forest');
            } else if (scenario.toLowerCase().includes('city')) {
                setLocationChoice(CUSTOM_LOCATION);
                setCustomLocation('City');
            } else {
                setLocationChoice('');
                setCustomLocation('');
            }
        } else {
            setChatName('New Chat');
            setStoryTime('');
            setStartPhase('');
            setStartTick(null);
            setLocationChoice('');
            setCustomLocation('');
        }
        // Prefill is a suggestion, never a confirmation: the card's own
        // default_time/default_location render on the dial/location field,
        // but the user still confirms "begin here" (or scrubs/picks) before
        // the wizard advances. Changing character also clears any earlier
        // confirmation tied to the previous card's suggestion.
        // No confirmation reset here: confirmations are value-tracked, so a
        // prefill that lands on the confirmed clock/place keeps it, and one
        // that differs lapses visibly with a reconfirm affordance in place.
        // worldCal is read for its bands; re-running on calendar change would
        // clobber a dial the user already scrubbed.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [selectedCharacter]);

    const toggleLorebook = (id) => {
        if (selectedLorebooks.includes(id)) {
            setSelectedLorebooks(selectedLorebooks.filter(l => l !== id));
        } else {
            setSelectedLorebooks([...selectedLorebooks, id]);
        }
    };

    // The server resolves `persona_name = persona_name or persona.name`, so a
    // typed name silently wins while the library persona's description is still
    // inherited. The two controls were side by side on this step with nothing
    // saying so. They are one control now: picking a library persona sets
    // `persona_id` and clears the name; picking "custom" does the reverse.
    const effectivePersonaId = personaChoice === CUSTOM_PERSONA ? '' : personaChoice;
    const effectivePersonaName = personaChoice === CUSTOM_PERSONA ? personaName.trim() : '';

    // One location, two columns. `location_id` is what injects the location's
    // description, atmosphere and tags; `story_location` is the free text that
    // becomes the prompt's `Current Location:` line and the only value the
    // Activity page's location filter can match. Picking a library location
    // writes both, so the two stop disagreeing.
    const effectiveLocationId = locationChoice === CUSTOM_LOCATION ? '' : locationChoice;
    const effectiveStoryLocation = locationChoice === CUSTOM_LOCATION
        ? customLocation.trim()
        : (selectedLocation?.name || '');

    // Derived confirmations: true while the current clock/location still
    // equals what was confirmed. The character effect may rewrite the
    // dial/location fields, but if it lands on the confirmed values the
    // derived flags stay true — no step-0 reconfirmation trip.
    const isForkingExisting = Boolean(forkFromCommitId);
    const clockConfirmed = timelineChoice !== '__new__' || isForkingExisting
        || (confirmedClock !== null && confirmedClock.day === (startDay || 1) && confirmedClock.tick === effectiveTick);
    const locationConfirmed = timelineChoice !== '__new__' || isForkingExisting
        || (confirmedLocation !== null && confirmedLocation === effectiveStoryLocation);
    const startConfirmed = clockConfirmed && locationConfirmed;
    const canAdvance = timelineChoice !== '__new__' || isForkingExisting
        || (step === 0 ? clockConfirmed : step === 1 ? locationConfirmed : startConfirmed);
    const confirmClockHere = () => setConfirmedClock({ day: startDay || 1, tick: effectiveTick });

    const handleCreate = async () => {
        if (isCreating) return;
        if (timelineChoice !== '__new__' && !isForkingExisting && onResumeChat) {
            onResumeChat(timelineChoice);
            return;
        }
        setIsCreating(true);
        try {
            await onCreate({
                chatName: chatName.trim() || 'New Chat',
                characterId: selectedCharacter?.id || null,
                personaName: effectivePersonaName || null,
                personaId: effectivePersonaId || null,
                worldId: worldId || null,
                storyTime,
                locationId: effectiveLocationId || null,
                storyLocation: effectiveStoryLocation || null,
                selectedLorebooks,
                startDay: startDay || 1,
                startPhase: startPhase.trim() || null,
                startTick: startTick != null ? startTick : null,
                effectiveTick,
                forkFromCommitId: forkFromCommitId || null,
                requireAnchor: !isForkingExisting,
            });
        } finally {
            setIsCreating(false);
        }
    };

    const accentFor = (name) => {
        let hash = 0;
        for (let i = 0; i < (name || '').length; i += 1) hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
        return ['#22d3ee', '#f59e0b', '#34d399', '#f472b6', '#a78bfa', '#fb923c'][hash % 6];
    };

    const steps = [
        { label: 'World', icon: Globe },
        { label: 'Cast & scene', icon: Users },
        { label: 'Persona', icon: User },
        { label: 'Context', icon: BookOpen },
    ];

    const visibleTimelines = (existingTimelines || []).filter(
        (t) => t && t.chat_id
            && (!selectedCharacter || !t.character_id || t.character_id === selectedCharacter.id)
            && (!t.world_id || !scopeWorldId || t.world_id === scopeWorldId),
    );

    return (
        // The backdrop never closed the wizard, so keep
        // closeOnBackdrop={false} — dismissing a half-filled chat by a stray
        // click was never possible. Escape now does.
        <ModalOverlay onClose={onClose} closeOnBackdrop={false} className="z-50 bg-black/70 backdrop-blur-sm">
            <motion.div
                role="dialog"
                aria-modal="true"
                aria-labelledby="new-chat-title"
                initial={{ scale: 0.95, opacity: 0 }}
                animate={{ scale: 1, opacity: 1 }}
                exit={{ scale: 0.95, opacity: 0 }}
                className="w-full max-w-2xl bg-gray-900 border border-white/10 rounded-3xl shadow-2xl overflow-hidden flex flex-col max-h-[88vh]"
            >
                <div className="flex items-center justify-between px-6 py-4 border-b border-white/5 shrink-0">
                    <h3 id="new-chat-title" className="font-bold text-gray-100">Create New Chat</h3>
                    <button onClick={onClose} aria-label="Close new chat" className="p-2 text-gray-500 hover:text-white rounded-xl hover:bg-white/5 transition-colors">
                        <X size={18} />
                    </button>
                </div>

                <div className="flex items-center gap-2 border-b border-white/5 px-6 py-3 text-xs font-semibold uppercase tracking-[0.18em] text-slate-500">
                    {steps.map(({ label, icon: Icon }, index) => (
                        <div key={label} className="flex flex-1 items-center gap-2 last:flex-none">
                            <span className={`flex h-6 w-6 items-center justify-center rounded-full text-xs ${index <= step ? 'bg-cyan-500 text-slate-950' : 'bg-white/10 text-slate-500'}`}>
                                <Icon size={13} />
                            </span>
                            <span className={index === step ? 'text-cyan-300' : 'hidden sm:inline'}>{label}</span>
                            {index < steps.length - 1 && <span className="h-px flex-1 bg-white/10" />}
                        </div>
                    ))}
                </div>

                <div className="p-6 space-y-6 overflow-y-auto custom-scrollbar">
                    {step === 0 && (
                        <>
                            <div className="space-y-2">
                                <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">World</label>
                                {worlds.length > 0 ? (
                                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2" role="radiogroup" aria-label="World" data-testid="new-chat-world-select">
                                        {worlds.map((w) => {
                                            const cal = resolveCalendar(w);
                                            const active = w.id === worldId;
                                            return (
                                                <button
                                                    key={w.id}
                                                    type="button"
                                                    role="radio"
                                                    aria-checked={active}
                                                    onClick={() => { setWorldId(w.id); setStartTick(null); setStartPhase(''); setConfirmedClock(null); setConfirmedLocation(null); }}
                                                    className={`text-left rounded-xl border p-3 transition-colors ${active ? 'border-cyan-400/60 bg-cyan-500/10 ring-1 ring-cyan-400/40' : 'border-white/10 bg-gray-800/40 hover:bg-gray-800/70'}`}
                                                >
                                                    <div className="flex items-center gap-2">
                                                        <span className="inline-block w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: accentFor(w.name) }} />
                                                        <span className="text-sm font-semibold text-gray-100 truncate">{w.name}</span>
                                                        {active && <Check size={14} className="ml-auto text-cyan-300 shrink-0" />}
                                                    </div>
                                                    <div className="mt-1 text-2xs text-gray-400">
                                                        {w.is_shared_bucket ? 'Freeform / shared — no world of its own' : (cal.era_name ? `${cal.era_name} · ${cal.hours_per_day}h days` : `${cal.hours_per_day}h days · ${cal.phases.length} phases`)}
                                                    </div>
                                                </button>
                                            );
                                        })}
                                    </div>
                                ) : (
                                    <div className="rounded-xl border border-white/10 bg-gray-800/40 px-4 py-3 text-sm text-gray-300" data-testid="new-chat-world-select">Freeform / shared</div>
                                )}
                                <p className="text-xs text-slate-500">
                                    Every chat lives in a world. Picking one scopes the cast, scene and context you
                                    choose next to that world (plus shared content). <span className="text-slate-400">Freeform / shared</span> is
                                    for one-off chats with no world of their own. You can move the chat later from
                                    its <span className="text-cyan-300">Context &rarr; World</span> panel.
                                </p>
                            </div>
                            <div className="space-y-2">
                                <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Begins</label>
                                <div className="flex items-start gap-4">
                                    <ClockDial
                                        cal={worldCal}
                                        tick={effectiveTick}
                                        onChange={(next) => { setStartTick(next); setStartPhase(''); setConfirmedClock({ day: startDay || 1, tick: next }); }}
                                        size={132}
                                    />
                                    <div className="flex-1 space-y-3 pt-1">
                                        <div className="flex items-center gap-3">
                                            <span className="text-sm text-slate-400">{worldDayNoun}</span>
                                            <input type="number" min="1" aria-label="Start day" value={startDay} onChange={(e) => { const d = Math.max(1, Number(e.target.value) || 1); setStartDay(d); setConfirmedClock({ day: d, tick: effectiveTick }); }} className="w-20 bg-gray-800/50 border border-white/10 rounded-xl px-3 py-3 text-sm text-gray-200 focus:outline-none focus:ring-2 focus:ring-cyan-500/50" />
                                        </div>
                                        <div className="text-xs text-slate-400" data-testid="new-chat-clock-preview">
                                            {formatWorldClock(worldCal, startDay || 1, effectiveTick, startPhase || undefined)}
                                        </div>
                                        <p className="text-xs text-slate-500">When this life in the world begins. Scrub the dial — the phase words are this world's own, and the clock ticks from exactly here.</p>
                                        {!clockConfirmed && timelineChoice === '__new__' && (
                                            <button
                                                type="button"
                                                data-testid="new-chat-confirm-clock"
                                                onClick={confirmClockHere}
                                                className="text-xs font-medium text-cyan-300 hover:text-cyan-200 bg-cyan-500/10 hover:bg-cyan-500/20 border border-cyan-500/20 rounded-lg px-2.5 py-1.5"
                                            >
                                                Begin here — {formatWorldClock(worldCal, startDay || 1, effectiveTick, startPhase || undefined)}
                                            </button>
                                        )}
                                        {!clockConfirmed && timelineChoice === '__new__' && (
                                            <p className="text-xs text-amber-300/90" data-testid="new-chat-start-gate">
                                                Confirm the start time — scrub the dial, set the day, or tap "Begin here" — to continue. The place comes on the next step.
                                            </p>
                                        )}
                                    </div>
                                </div>
                            </div>
                        </>
                    )}

                    {step === 1 && (
                        <>
                            <div className="space-y-2">
                                <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Chat Name</label>
                                <input type="text" value={chatName} onChange={(e) => setChatName(e.target.value)} className="w-full bg-gray-800/50 border border-white/10 rounded-xl px-4 py-3 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50" placeholder="e.g. Tavern Encounter" />
                            </div>
                            <div className="space-y-2">
                                <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Character (Optional)</label>
                                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2" role="radiogroup" aria-label="Character" data-testid="new-chat-character-select">
                                    <button
                                        type="button"
                                        role="radio"
                                        aria-checked={!selectedCharacter}
                                        onClick={() => setSelectedCharacter(null)}
                                        className={`rounded-xl border p-2.5 text-left text-sm transition-colors ${!selectedCharacter ? 'border-cyan-400/60 bg-cyan-500/10 text-cyan-100' : 'border-white/10 bg-gray-800/40 text-gray-300 hover:bg-gray-800/70'}`}
                                    >
                                        No character
                                    </button>
                                    {[...charParts.mine, ...charParts.shared].map((c) => {
                                        const active = selectedCharacter?.id === c.id;
                                        return (
                                            <button
                                                key={c.id}
                                                type="button"
                                                role="radio"
                                                aria-checked={active}
                                                onClick={() => setSelectedCharacter(c)}
                                                className={`rounded-xl border p-2.5 text-left transition-colors ${active ? 'border-cyan-400/60 bg-cyan-500/10 ring-1 ring-cyan-400/40' : 'border-white/10 bg-gray-800/40 hover:bg-gray-800/70'}`}
                                            >
                                                <span className="flex items-center gap-2">
                                                    <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white/10 text-xs font-bold text-gray-200" style={{ boxShadow: `inset 0 0 0 2px ${accentFor(c.name)}` }}>
                                                        {(c.name || '?').slice(0, 1).toUpperCase()}
                                                    </span>
                                                    <span className="min-w-0">
                                                        <span className="block truncate text-sm font-medium text-gray-100">{c.name}</span>
                                                        <span className="block truncate text-2xs text-gray-400">{c.default_location || c.default_time || 'No default scene'}</span>
                                                    </span>
                                                </span>
                                            </button>
                                        );
                                    })}
                                    {charParts.foreign.map((c) => (
                                        <div key={c.id} className="rounded-xl border border-white/5 bg-gray-800/10 p-2.5 text-sm text-gray-600 cursor-not-allowed">
                                            <span className="block truncate">{c.name}</span>
                                            <span className="block text-2xs">{worldBadge(c, worlds, bucketId)} · crossover needed</span>
                                        </div>
                                    ))}
                                </div>
                            </div>
                            {selectedCharacter && visibleTimelines.length > 0 && (
                                <div className="space-y-2" data-testid="new-chat-timeline-strip">
                                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Your timelines with {selectedCharacter.name}</label>
                                    <div className="space-y-1.5" role="radiogroup" aria-label="Timeline">
                                        <button
                                            type="button"
                                            role="radio"
                                            aria-checked={timelineChoice === '__new__' && !forkFromCommitId}
                                            onClick={() => { setTimelineChoice('__new__'); setForkFromCommitId(null); }}
                                            className={`w-full text-left rounded-xl border px-3 py-2 text-sm transition-colors ${timelineChoice === '__new__' && !forkFromCommitId ? 'border-cyan-400/60 bg-cyan-500/10 text-cyan-100' : 'border-white/10 bg-gray-800/40 text-gray-300 hover:bg-gray-800/70'}`}
                                        >
                                            Begin a new timeline
                                        </button>
                                        {visibleTimelines.map((t) => {
                                            const tCal = resolveCalendar(worlds.find((w) => w.id === (t.world_id || scopeWorldId)) || null);
                                            const active = timelineChoice === t.chat_id && !forkFromCommitId;
                                            const forkActive = Boolean(t.head_commit_id && forkFromCommitId === t.head_commit_id);
                                            const dots = Math.max(1, Math.min(12, t.commit_count || 3));
                                            return (
                                                <div key={t.chat_id} className="space-y-1">
                                                    <button
                                                        type="button"
                                                        role="radio"
                                                        aria-checked={active}
                                                        onClick={() => { setTimelineChoice(t.chat_id); setForkFromCommitId(null); }}
                                                        className={`w-full text-left rounded-xl border px-3 py-2 transition-colors ${active ? 'border-cyan-400/60 bg-cyan-500/10' : 'border-white/10 bg-gray-800/40 hover:bg-gray-800/70'}`}
                                                    >
                                                        <span className="flex items-center gap-2">
                                                            <span className="flex items-center gap-1 shrink-0" aria-hidden="true">
                                                                {Array.from({ length: dots }, (_, i) => (
                                                                    <span key={i} className={`block w-2 h-2 rounded-full ${i === dots - 1 ? 'bg-cyan-300' : 'bg-gray-500'}`} />
                                                                ))}
                                                            </span>
                                                            <span className="min-w-0">
                                                                <span className="block truncate text-sm font-medium text-gray-100">{t.name || 'Untitled timeline'}</span>
                                                                <span className="block truncate text-2xs text-gray-400">
                                                                    {formatWorldClock(tCal, t.start_day || 1, t.start_tick ?? null, t.start_phase)} · {t.head_summary || 'continue this timeline'}
                                                                </span>
                                                            </span>
                                                            {active && <Check size={14} className="ml-auto text-cyan-300 shrink-0" />}
                                                        </span>
                                                    </button>
                                                    {t.head_commit_id && (
                                                        <button
                                                            type="button"
                                                            onClick={() => { setTimelineChoice('__new__'); setForkFromCommitId(t.head_commit_id); }}
                                                            className={`w-full text-left rounded-lg border px-3 py-1.5 text-xs transition-colors ${forkActive ? 'border-purple-400/60 bg-purple-500/15 text-purple-100' : 'border-white/5 bg-gray-900/40 text-gray-400 hover:text-purple-200 hover:border-purple-500/30'}`}
                                                        >
                                                            Branch new parallel timeline from “{t.name || 'Untitled'}” HEAD
                                                        </button>
                                                    )}
                                                </div>
                                            );
                                        })}
                                    </div>
                                    <p className="text-xs text-slate-500">Continuing jumps straight into that chat — no new timeline is minted.</p>
                                </div>
                            )}
                            <div className="space-y-2">
                                <label htmlFor="new-chat-location" className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Location {startConfirmed ? '' : '(required — where this life begins)'}</label>
                                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2" role="radiogroup" aria-label="Location" data-testid="new-chat-location-select">
                                    <button
                                        type="button"
                                        role="radio"
                                        aria-checked={locationChoice === ''}
                                        onClick={() => { setLocationChoice(''); setConfirmedLocation(null); }}
                                        className={`rounded-xl border p-2.5 text-left text-sm transition-colors ${locationChoice === '' ? 'border-cyan-400/60 bg-cyan-500/10 text-cyan-100' : 'border-white/10 bg-gray-800/40 text-gray-300 hover:bg-gray-800/70'}`}
                                    >
                                        No location
                                    </button>
                                    {[...locParts.mine, ...locParts.shared].map((l) => {
                                        const active = locationChoice === l.id;
                                        return (
                                            <button
                                                key={l.id}
                                                type="button"
                                                role="radio"
                                                aria-checked={active}
                                                onClick={() => { setLocationChoice(l.id); setConfirmedLocation(l.name); }}
                                                className={`rounded-xl border p-2.5 text-left transition-colors ${active ? 'border-cyan-400/60 bg-cyan-500/10 ring-1 ring-cyan-400/40' : 'border-white/10 bg-gray-800/40 hover:bg-gray-800/70'}`}
                                            >
                                                <span className="flex items-center gap-2 text-sm font-medium text-gray-100">
                                                    <MapPin size={13} className="text-cyan-300 shrink-0" />
                                                    <span className="truncate">{l.name}</span>
                                                </span>
                                                {(l.description || l.atmosphere) && (
                                                    <span className="block truncate text-2xs text-gray-400 mt-0.5">{l.description || l.atmosphere}</span>
                                                )}
                                            </button>
                                        );
                                    })}
                                    <button
                                        type="button"
                                        role="radio"
                                        aria-checked={locationChoice === CUSTOM_LOCATION}
                                        onClick={() => { setLocationChoice(CUSTOM_LOCATION); if (customLocation.trim()) setConfirmedLocation(customLocation.trim()); }}
                                        className={`rounded-xl border p-2.5 text-left text-sm transition-colors ${locationChoice === CUSTOM_LOCATION ? 'border-cyan-400/60 bg-cyan-500/10 text-cyan-100' : 'border-white/10 bg-gray-800/40 text-gray-300 hover:bg-gray-800/70'}`}
                                    >
                                        Custom / free text…
                                    </button>
                                    {locParts.foreign.map((l) => (
                                        <div key={l.id} className="rounded-xl border border-white/5 bg-gray-800/10 p-2.5 text-sm text-gray-600 cursor-not-allowed">
                                            <span className="block truncate">{l.name}</span>
                                            <span className="block text-2xs">{worldBadge(l, worlds, bucketId)} · crossover needed</span>
                                        </div>
                                    ))}
                                </div>
                                {locationChoice === CUSTOM_LOCATION && (
                                    <input
                                        type="text"
                                        data-testid="new-chat-location-name"
                                        value={customLocation}
                                        onChange={(e) => { setCustomLocation(e.target.value); setConfirmedLocation(e.target.value.trim() || null); }}
                                        className="w-full bg-gray-800/50 border border-white/10 rounded-xl px-4 py-3 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50"
                                        placeholder="e.g. Tavern"
                                    />
                                )}
                                <p className="text-xs text-slate-500">
                                    A library location contributes its description, atmosphere and tags to every reply.
                                    Free text only contributes a name, so the two are not interchangeable.
                                </p>
                                {!locationConfirmed && timelineChoice === '__new__' ? (
                                    <p className="text-xs text-amber-300/90" data-testid="new-chat-start-gate-location">
                                        {!clockConfirmed
                                            ? 'Confirm the start time on the World step (scrub the dial or tap "Begin here"), then pick where this life begins.'
                                            : 'Pick a starting location — a library place or free text — to begin this timeline.'}
                                    </p>
                                ) : null}
                                {!clockConfirmed && timelineChoice === '__new__' && (
                                    <div className="flex items-center gap-2 flex-wrap" data-testid="new-chat-clock-reconfirm">
                                        <p className="text-xs text-amber-300/90">
                                            {selectedCharacter?.name || 'This card'} suggests {formatWorldClock(worldCal, startDay || 1, effectiveTick, startPhase || undefined)} — different from the start you confirmed.
                                        </p>
                                        <button
                                            type="button"
                                            data-testid="new-chat-confirm-clock-step1"
                                            onClick={confirmClockHere}
                                            className="text-xs font-medium text-cyan-300 hover:text-cyan-200 bg-cyan-500/10 hover:bg-cyan-500/20 border border-cyan-500/20 rounded-lg px-2.5 py-1.5"
                                        >
                                            Begin here instead
                                        </button>
                                    </div>
                                )}
                            </div>
                        </>
                    )}

                    {step === 2 && (
                        <>
                            <div className="space-y-2">
                                <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Your Persona (Optional)</label>
                                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2" role="radiogroup" aria-label="Persona" data-testid="new-chat-persona-select">
                                    <button
                                        type="button"
                                        role="radio"
                                        aria-checked={personaChoice === ''}
                                        onClick={() => setPersonaChoice('')}
                                        className={`rounded-xl border p-2.5 text-left text-sm transition-colors ${personaChoice === '' ? 'border-cyan-400/60 bg-cyan-500/10 text-cyan-100' : 'border-white/10 bg-gray-800/40 text-gray-300 hover:bg-gray-800/70'}`}
                                    >
                                        No persona — you are the default user
                                    </button>
                                    {personas.map((p) => {
                                        const active = personaChoice === p.id;
                                        const foreign = p.world_id && bucketId && p.world_id !== bucketId && p.world_id !== scopeWorldId;
                                        if (foreign) {
                                            return (
                                                <div
                                                    key={p.id}
                                                    aria-disabled="true"
                                                    data-testid="new-chat-persona-foreign"
                                                    className="rounded-xl border border-white/5 bg-gray-800/10 p-2.5 text-left text-sm text-gray-600 cursor-not-allowed"
                                                >
                                                    <span className="flex items-center gap-2">
                                                        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white/10 text-xs font-bold text-gray-500">
                                                            {(p.name || '?').slice(0, 1).toUpperCase()}
                                                        </span>
                                                        <span className="min-w-0">
                                                            <span className="block truncate">{p.name} — {worldBadge(p, worlds, bucketId)} · crossover needed</span>
                                                        </span>
                                                    </span>
                                                </div>
                                            );
                                        }
                                        return (
                                            <button
                                                key={p.id}
                                                type="button"
                                                role="radio"
                                                aria-checked={active}
                                                onClick={() => setPersonaChoice(p.id)}
                                                className={`rounded-xl border p-2.5 text-left transition-colors ${active ? 'border-cyan-400/60 bg-cyan-500/10 ring-1 ring-cyan-400/40' : 'border-white/10 bg-gray-800/40 hover:bg-gray-800/70'}`}
                                            >
                                                <span className="flex items-center gap-2">
                                                    <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white/10 text-xs font-bold text-gray-200">
                                                        {(p.name || '?').slice(0, 1).toUpperCase()}
                                                    </span>
                                                    <span className="min-w-0">
                                                        <span className="block truncate text-sm font-medium text-gray-100">{p.name}</span>
                                                        {Array.isArray(p.skills) && p.skills.length > 0 && (
                                                            <span className="block truncate text-2xs text-gray-400">{p.skills.slice(0, 3).join(' · ')}</span>
                                                        )}
                                                    </span>
                                                </span>
                                            </button>
                                        );
                                    })}
                                    <button
                                        type="button"
                                        role="radio"
                                        aria-checked={personaChoice === CUSTOM_PERSONA}
                                        onClick={() => setPersonaChoice(CUSTOM_PERSONA)}
                                        className={`rounded-xl border p-2.5 text-left text-sm transition-colors ${personaChoice === CUSTOM_PERSONA ? 'border-cyan-400/60 bg-cyan-500/10 text-cyan-100' : 'border-white/10 bg-gray-800/40 text-gray-300 hover:bg-gray-800/70'}`}
                                    >
                                        Custom name…
                                    </button>
                                </div>
                                {personaChoice === CUSTOM_PERSONA && (
                                    <input
                                        type="text"
                                        data-testid="new-chat-persona-name"
                                        value={personaName}
                                        onChange={(e) => setPersonaName(e.target.value)}
                                        className="w-full bg-gray-800/50 border border-white/10 rounded-xl px-4 py-3 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50"
                                        placeholder="e.g. Wanderer"
                                    />
                                )}
                                <p className="text-xs text-slate-500">
                                    A library persona supplies your name and description.
                                    Choosing <span className="text-slate-400">Custom name</span> clears the library link: your typed name wins,
                                    and the library persona&rsquo;s description still fills in if you have not written one of your own.
                                    Manage the library in <span className="text-cyan-300">Personas</span>, and edit either of them later from the chat&rsquo;s Context panel.
                                </p>
                            </div>
                        </>
                    )}

                    {step === 3 && (
                        <>
                            {lorebooksError ? (
                                <QueryErrorState
                                    noun="lorebooks"
                                    error={lorebooksError}
                                    onRetry={onRetryLorebooks}
                                    className="!p-4"
                                />
                            ) : lorebooks.length > 0 ? (
                                <div className="space-y-2">
                                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Context Lorebooks (Optional)</label>
                                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                                        {[...bookParts.mine, ...bookParts.shared].map(lb => { const isActive = selectedLorebooks.includes(lb.id); return (
                                            <button
                                                key={lb.id}
                                                type="button"
                                                aria-pressed={isActive}
                                                onClick={() => toggleLorebook(lb.id)}
                                                className={`text-left rounded-xl border p-2.5 transition-colors ${isActive ? 'border-cyan-400/60 bg-cyan-500/10 ring-1 ring-cyan-400/40' : 'border-white/10 bg-gray-800/40 hover:bg-gray-800/70'}`}
                                            >
                                                <span className="flex items-center gap-2">
                                                    {isActive ? <Check size={14} className="text-cyan-400 shrink-0" /> : <div className="w-3.5 h-3.5 rounded border border-gray-600 shrink-0" />}
                                                    <span className="truncate text-sm font-medium text-gray-100">{lb.name}</span>
                                                    {typeof lb.entry_count === 'number' && (
                                                        <span className="ml-auto shrink-0 rounded-full bg-white/10 px-1.5 py-0.5 text-2xs text-gray-300">{lb.entry_count} entries</span>
                                                    )}
                                                </span>
                                                {lb.description && <span className="block truncate text-2xs text-gray-400 mt-0.5">{lb.description}</span>}
                                            </button>
                                        ); })}
                                        {bookParts.foreign.map(lb => <div key={lb.id} className="rounded-xl border border-white/5 bg-gray-800/10 p-2.5 text-sm text-gray-600 cursor-not-allowed"><span className="block truncate">{lb.name} — {worldBadge(lb, worlds, bucketId)} · crossover needed</span></div>)}
                                    </div>
                                </div>
                            ) : <p className="text-sm text-slate-400">No lorebooks yet. You can add one later from the World page.</p>}
                            <div className="rounded-xl border border-white/10 bg-white/5 p-4 text-sm text-slate-300"><p className="font-medium text-white">{chatName || 'New Chat'}</p><p className="mt-1 text-xs text-slate-400">{timelineChoice !== '__new__' ? 'Continuing an existing timeline' : selectedCharacter ? `Playing with ${selectedCharacter.name}` : 'No character selected'}{effectiveStoryLocation ? ` · ${effectiveStoryLocation}` : ''} · {formatWorldClock(worldCal, startDay || 1, effectiveTick, startPhase || undefined)}</p>
                            {(!selectedCharacter || !effectiveStoryLocation) && timelineChoice === '__new__' && (
                                <p className="mt-2 text-xs text-amber-300/90" data-testid="new-chat-ingredient-advisory">
                                    Still missing: {[!selectedCharacter && 'cast', !effectiveStoryLocation && 'location'].filter(Boolean).join(', ')} — you can add them anytime from Context.
                                </p>
                            )}
                            </div>
                        </>
                    )}
                </div>

                <div className="p-4 border-t border-white/5 bg-gray-900/60 shrink-0 flex items-center justify-between gap-3">
                    <button type="button" onClick={step === 0 ? onClose : () => setStep((value) => value - 1)} className="px-4 py-2 text-sm font-medium text-gray-400 hover:text-white transition-colors">{step === 0 ? 'Cancel' : 'Back'}</button>
                    {step < 3 ? <button type="button" onClick={() => setStep((value) => value + 1)} disabled={!canAdvance} title={canAdvance ? undefined : 'Confirm where and when this life begins first'} className="px-5 py-2 text-sm font-medium bg-cyan-500 hover:bg-cyan-400 text-slate-950 rounded-xl transition-all shadow-lg disabled:opacity-40 disabled:cursor-not-allowed">Continue</button> : <button type="button" onClick={handleCreate} disabled={isCreating || !startConfirmed} title={startConfirmed ? undefined : 'Confirm where and when this life begins first'} className="px-5 py-2 text-sm font-medium bg-cyan-500 hover:bg-cyan-400 text-slate-950 rounded-xl transition-all shadow-lg disabled:opacity-50">{isCreating ? 'Creating…' : timelineChoice !== '__new__' ? 'Continue timeline' : 'Create chat'}</button>}
                </div>
            </motion.div>
        </ModalOverlay>
    );
}

export default NewChatModal;
