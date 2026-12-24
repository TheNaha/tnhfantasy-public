import React, { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
    ArrowLeft,
    BookOpen,
    ChevronDown,
    ChevronUp,
    Clock,
    Compass,
    GitBranch,
    Globe2,
    MapPin,
    MessageSquare,
    Plus,
    Search,
    SlidersHorizontal,
    Sparkles,
    User,
    Users,
    X,
} from 'lucide-react';
import toast from 'react-hot-toast';
import ModalOverlay from '../common/ModalOverlay';
import { useWorlds, useWorldDashboard } from '../../hooks/useWorlds';
import { buildQueryKey, QUERY_KEYS } from '../../constants/queryKeys';
import { invalidateVaultAggregates } from '../../hooks/useWorldVaultResource';
import { usePersonas } from '../../hooks/usePersonas';
import { api } from '../../api';
import { assetUrl, resolveScenarioArt as resolveScenarioArtShared } from '../../utils/assetUrl';
import { formatWorldClock, resolveCalendar, tickOfPhase } from '../../utils/worldClock';

/**
 * Visual 2-Step "Enter World" Launcher shared by Play (Chat), Stories, Worlds,
 * and World Hub:
 *   Step 1: Illustrated World cards (skipped when `initialWorldId` is provided)
 *   Step 2: Illustrated Scenario cards (`First Scenarios` + `Timeline Checkpoints`
 *           + `Custom Start`) with Chat/Story mode switch and collapsed Customize bar.
 */
export default function EnterWorldModal({
    isOpen = true,
    onClose,
    initialWorldId = null,
    initialMode = 'chat',
    onLaunched = null,
}) {
    const navigate = useNavigate();
    const queryClient = useQueryClient();

    const [selectedWorldId, setSelectedWorldId] = useState(initialWorldId || null);
    const [worldSearch, setWorldSearch] = useState('');
    const [scenarioSearch, setScenarioSearch] = useState('');
    // Opening mode for the Unified Chronicle: 'speak' (live dialogue) or 'write' (prose).
    // Both launch a unified Chat/Chronicle row; legacy 'story' initialMode maps cleanly to 'write'.
    const [mode, setMode] = useState(
        initialMode === 'story' || initialMode === 'prose' || initialMode === 'write'
            ? 'write'
            : 'speak'
    );
    const [selectedScenarioId, setSelectedScenarioId] = useState(null);
    const [isCustomStart, setIsCustomStart] = useState(false);
    const [showCustomize, setShowCustomize] = useState(false);
    const [launching, setLaunching] = useState(false);

    // Optional overrides inside the collapsed Customize drawer
    const [customTitle, setCustomTitle] = useState('');
    const [overridePersonaId, setOverridePersonaId] = useState('');
    const [overrideLocationId, setOverrideLocationId] = useState('');
    const [overrideDay, setOverrideDay] = useState(1);
    const [overridePhase, setOverridePhase] = useState('');
    const [overrideCharIds, setOverrideCharIds] = useState([]);
    const [edited, setEdited] = useState({});
    const customize = (field, set, value) => {
        setEdited((flags) => ({ ...flags, [field]: true }));
        set(value);
    };

    // These hooks take no options object (the {enabled} passed here before
    // was silently ignored; the lists are shared cache keys the host pages
    // already fetch, so no extra traffic).
    const { data: allWorlds = [], isLoading: worldsLoading } = useWorlds();
    const { data: personasData = [] } = usePersonas();
    // Normalize once: a non-array payload (error envelope served from cache)
    // is truthy, so `data || []` does not protect downstream .filter/for..of
    // (audit P2 crash). allWorlds already goes through Array.isArray below.
    const allPersonas = useMemo(
        () => (Array.isArray(personasData) ? personasData : []),
        [personasData],
    );
    // Second arg is a timeline id ('latest' default), NOT an options object —
    // the object stringified to "[object Object]" and silently selected the
    // canon overlay. Gate on open by nulling the world id when closed.
    const { data: dashboard, isLoading: dashLoading } = useWorldDashboard(
        isOpen ? selectedWorldId : null,
        'canon',
    );

    useEffect(() => {
        if (initialWorldId) {
            setSelectedWorldId(initialWorldId);
        }
    }, [initialWorldId]);

    useEffect(() => {
        setMode(
            initialMode === 'story' || initialMode === 'prose' || initialMode === 'write'
                ? 'write'
                : 'speak'
        );
    }, [initialMode]);

    const visibleWorlds = useMemo(() => {
        const list = (Array.isArray(allWorlds) ? allWorlds : []).filter(
            (w) => !w.is_bucket && !(w.name || '').toLowerCase().startsWith('freeform')
        );
        const q = worldSearch.trim().toLowerCase();
        if (!q) return list;
        return list.filter(
            (w) =>
                (w.name || '').toLowerCase().includes(q) ||
                (w.description || '').toLowerCase().includes(q)
        );
    }, [allWorlds, worldSearch]);

    const world = dashboard?.world || null;
    const cal = useMemo(() => resolveCalendar(world), [world]);
    const characters = useMemo(() => dashboard?.characters || [], [dashboard?.characters]);
    const locations = useMemo(() => dashboard?.locations || [], [dashboard?.locations]);
    const lorebooks = useMemo(() => dashboard?.lorebooks || [], [dashboard?.lorebooks]);
    const worldPersonas = useMemo(() => dashboard?.personas || [], [dashboard?.personas]);
    const scenarios = useMemo(() => dashboard?.scenarios || [], [dashboard?.scenarios]);

    const openingScenarios = useMemo(() => {
        const list = scenarios.filter((s) => (s.scenario_kind || 'opening') === 'opening');
        return [...list].sort((a, b) => {
            if (Boolean(a.is_primary) !== Boolean(b.is_primary)) return a.is_primary ? -1 : 1;
            const va = typeof a.variant_index === 'number' ? a.variant_index : 9999;
            const vb = typeof b.variant_index === 'number' ? b.variant_index : 9999;
            if (va !== vb) return va - vb;
            return (a.name || '').localeCompare(b.name || '');
        });
    }, [scenarios]);
    const transferScenarios = useMemo(
        () => scenarios.filter((s) => s.scenario_kind === 'transfer'),
        [scenarios]
    );
    const filteredOpeningScenarios = useMemo(() => {
        const q = scenarioSearch.trim().toLowerCase();
        if (!q) return openingScenarios;
        return openingScenarios.filter((s) =>
            (s.name || '').toLowerCase().includes(q) ||
            (s.description || '').toLowerCase().includes(q) ||
            (s.opening_message || '').toLowerCase().includes(q)
        );
    }, [openingScenarios, scenarioSearch]);

    const charById = useMemo(() => Object.fromEntries(characters.map((c) => [c.id, c])), [characters]);
    const locById = useMemo(() => Object.fromEntries(locations.map((l) => [l.id, l])), [locations]);
    const personaById = useMemo(() => {
        const map = {};
        // Array.isArray, not `|| []`: a non-array payload (error envelope in
        // cache) is truthy and `for..of` over it throws, crashing the modal
        // (audit P2: surfaced by ChatWorkspace full-file test pollution).
        for (const p of allPersonas) map[p.id] = p;
        for (const p of worldPersonas || []) map[p.id] = p;
        return map;
    }, [allPersonas, worldPersonas]);

    // Auto-select primary opening scenario when entering Step 2
    useEffect(() => {
        if (!selectedWorldId || dashLoading) return;
        if (scenarios.length > 0) {
            const primary = openingScenarios.find((s) => s.is_primary) || openingScenarios[0] || scenarios[0];
            setSelectedScenarioId(primary.id);
            setIsCustomStart(false);
        } else {
            setSelectedScenarioId(null);
            setIsCustomStart(true);
            setShowCustomize(true);
        }
    }, [selectedWorldId, dashLoading, scenarios, openingScenarios]);

    const activeScenario = useMemo(
        () => scenarios.find((s) => s.id === selectedScenarioId) || null,
        [scenarios, selectedScenarioId]
    );

    // Sync Customize defaults whenever selected scenario changes
    useEffect(() => {
        setEdited({});
        if (activeScenario) {
            setCustomTitle('');
            setOverridePersonaId(activeScenario.suggested_persona_id || worldPersonas[0]?.id || '');
            setOverrideLocationId(activeScenario.location_id || locations[0]?.id || '');
            setOverrideDay(activeScenario.start_day || 1);
            setOverridePhase(activeScenario.start_phase || cal.phases?.[0]?.name || 'Evening');
            const cids = (activeScenario.character_ids || []).length
                ? activeScenario.character_ids
                : activeScenario.character_id
                  ? [activeScenario.character_id]
                  : characters.slice(0, 1).map((c) => c.id);
            setOverrideCharIds(cids);
        } else if (isCustomStart) {
            setOverridePersonaId(worldPersonas[0]?.id || '');
            setOverrideLocationId(locations[0]?.id || '');
            setOverrideDay(1);
            setOverridePhase(cal.phases?.[0]?.name || 'Evening');
            setOverrideCharIds(characters.slice(0, 1).map((c) => c.id));
        }
    }, [activeScenario, isCustomStart, worldPersonas, locations, characters, cal]);


    const handleLaunch = async (scenarioOverride = null) => {
        if (!selectedWorldId || launching) return;
        setLaunching(true);
        try {
            const targetScen = scenarioOverride || (!isCustomStart ? activeScenario : null);
            // F-3 (audit): a double-click on a non-selected card passes that
            // scenario as `scenarioOverride`, but the Customize override state
            // only syncs to the *selected* scenario in a post-render effect —
            // so the launch sent that scenario's id with the PREVIOUS
            // scenario's persona/location/day/cast. When the override differs
            // from the active scenario, derive its defaults directly here.
            const launchOverrides =
                scenarioOverride && scenarioOverride.id !== activeScenario?.id
                    ? {
                          personaId: scenarioOverride.suggested_persona_id || worldPersonas[0]?.id || '',
                          locationId: scenarioOverride.location_id || locations[0]?.id || '',
                          day: scenarioOverride.start_day || 1,
                          phase: scenarioOverride.start_phase || cal.phases?.[0]?.name || 'Evening',
                          charIds: (scenarioOverride.character_ids || []).length
                              ? scenarioOverride.character_ids
                              : scenarioOverride.character_id
                                ? [scenarioOverride.character_id]
                                : characters.slice(0, 1).map((c) => c.id),
                      }
                    : null;
            const effPersonaId = launchOverrides ? launchOverrides.personaId : overridePersonaId;
            const effLocationId = launchOverrides ? launchOverrides.locationId : overrideLocationId;
            const effDay = launchOverrides ? launchOverrides.day : overrideDay;
            const effPhase = launchOverrides ? launchOverrides.phase : overridePhase;
            const effCharIds = launchOverrides ? launchOverrides.charIds : overrideCharIds;
            let result;
            const wantsProse = mode === 'write';
            if (targetScen) {
                const payload = {
                    // Always launch into the Unified Chronicle (chat row); opening composer
                    // mode is carried via play_mode + ?mode=write query param.
                    mode: 'chat',
                    ...(!launchOverrides && customTitle.trim() ? { name: customTitle.trim() } : {}),
                    ...(!launchOverrides && edited.persona ? { persona_id: effPersonaId } : {}),
                    ...(!launchOverrides && edited.location ? { location_id: effLocationId } : {}),
                    ...(!launchOverrides && edited.day ? { start_day: Number(effDay) } : {}),
                    ...(!launchOverrides && edited.phase ? { start_phase: effPhase } : {}),
                    ...(!launchOverrides && edited.cast ? { character_ids: effCharIds } : {}),
                };
                result = await api.post(`/api/v2/scenarios/${targetScen.id}/launch`, payload);
            } else {
                // Custom start without an existing scenario — always creates a Unified Chronicle
                const phase = effPhase || cal.phases?.[0]?.name || 'Evening';
                const tick = tickOfPhase(cal, phase);
                const loc = locById[effLocationId] || locations[0] || null;
                const chat = await api.post('/api/v2/chats', {
                    name: customTitle.trim() || `${world?.name || 'World'} — ${wantsProse ? 'Chronicle' : 'New Session'}`,
                    world_id: selectedWorldId,
                    character_id: effCharIds[0] || null,
                    additional_character_ids: effCharIds.slice(1),
                    state_snapshot: { scene_character_ids: effCharIds.filter(id => ['person', 'entity'].includes(charById[id]?.presence_kind || 'person')) },
                    persona_id: effPersonaId || null,
                    location_id: loc?.id || null,
                    story_location: loc?.name || 'Starting Scene',
                    start_day: Number(effDay) || 1,
                    start_phase: phase,
                    start_tick: tick,
                    play_mode: wantsProse ? 'narrative' : 'live',
                    active_lorebook_ids: lorebooks.map((lb) => lb.id),
                });
                result = { mode: 'chat', chat_id: chat.id, story_id: null, timeline_id: chat.timeline_id };
            }

            if (wantsProse && result?.chat_id) {
                try {
                    await api.patch(`/api/v2/chats/${result.chat_id}`, { play_mode: 'narrative' });
                } catch {
                    /* non-fatal: URL ?mode=write still switches the composer */
                }
            }
            const enrichedResult = { ...result, opening_mode: wantsProse ? 'write' : 'speak' };

            // Real keys hang off ['world_vault', …] (buildQueryKey); the bare
            // ['chats']/['stories']/['worlds'] spellings matched nothing and
            // the lists stayed stale for the full 5-min staleTime (audit F-1).
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS) });
            if (selectedWorldId) {
                queryClient.invalidateQueries({
                    queryKey: buildQueryKey(QUERY_KEYS.WORLDS, selectedWorldId),
                });
                queryClient.invalidateQueries({
                    queryKey: buildQueryKey(QUERY_KEYS.WORLDS, selectedWorldId, 'dashboard'),
                });
            }
            invalidateVaultAggregates(queryClient);

            toast.success(wantsProse ? 'Chronicle opened in Prose mode' : 'Entered World');
            if (onLaunched) {
                onLaunched(enrichedResult);
                onClose?.();
            } else if (result.chat_id) {
                onClose?.();
                navigate(wantsProse ? `/chat/${result.chat_id}?mode=write` : `/chat/${result.chat_id}`);
            } else {
                onClose?.();
            }
        } catch (err) {
            toast.error(err?.message || 'Failed to enter world');
        } finally {
            setLaunching(false);
        }
    };

    if (!isOpen) return null;

    const globalPersonas = allPersonas.filter((p) => p.world_id !== selectedWorldId);

    const renderScenarioCard = (scen) => {
        const isSelected = !isCustomStart && selectedScenarioId === scen.id;
        const art = resolveScenarioArtShared(scen, { locById, charById, worldCover: dashboard?.resolved_cover_image_path });
        const castList = ((scen.character_ids || []).length ? scen.character_ids : scen.character_id ? [scen.character_id] : [])
            .map((id) => charById[id])
            .filter(Boolean);
        const loc = scen.location_id ? locById[scen.location_id] : null;
        const persona = scen.suggested_persona_id ? personaById[scen.suggested_persona_id] : null;
        const isTransfer = scen.scenario_kind === 'transfer';
        const clockText =
            scen.start_day || scen.start_phase || scen.start_tick != null
                ? formatWorldClock(cal, scen.start_day || 1, scen.start_tick ?? tickOfPhase(cal, scen.start_phase || undefined))
                : `${cal.day_noun} 1 · ${cal.phases?.[0]?.name || 'Evening'}`;

        return (
            <div
                key={scen.id}
                role="button"
                tabIndex={0}
                onClick={() => {
                    setSelectedScenarioId(scen.id);
                    setIsCustomStart(false);
                }}
                onDoubleClick={() => handleLaunch(scen)}
                onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        setSelectedScenarioId(scen.id);
                        setIsCustomStart(false);
                    }
                }}
                className={`group relative rounded-2xl border overflow-hidden text-left transition-all cursor-pointer ${
                    isSelected
                        ? 'border-cyan-400/80 bg-cyan-950/25 ring-2 ring-cyan-400/30 shadow-lg shadow-cyan-950/40'
                        : 'border-white/10 bg-gray-900/70 hover:border-white/25 hover:bg-gray-900'
                }`}
            >
                <div className="relative h-28 w-full overflow-hidden bg-gradient-to-br from-slate-800 via-indigo-950/70 to-cyan-950/60">
                    {art.src ? (
                        <img
                            src={art.src}
                            alt={scen.name}
                            className={`w-full h-full object-cover ${art.isPortrait ? 'object-top' : 'object-center'} group-hover:scale-105 transition-transform duration-300`}
                        />
                    ) : (
                        <div className="absolute inset-0 bg-[radial-gradient(circle_at_30%_20%,rgba(34,211,238,0.22),transparent_60%),radial-gradient(circle_at_80%_75%,rgba(168,85,247,0.22),transparent_55%)]" />
                    )}
                    <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/45 to-transparent" />
                    <div className="absolute top-2 left-2 flex items-center gap-1.5">
                        <span
                            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-2xs font-semibold uppercase tracking-wider backdrop-blur-md border ${
                                isTransfer
                                    ? 'bg-purple-500/25 border-purple-400/40 text-purple-200'
                                    : scen.is_primary
                                      ? 'bg-cyan-500/25 border-cyan-400/40 text-cyan-100'
                                      : 'bg-gray-900/70 border-white/15 text-gray-200'
                            }`}
                        >
                            {isTransfer ? <GitBranch size={10} /> : <Sparkles size={10} />}
                            {isTransfer ? 'Timeline Checkpoint' : scen.is_primary ? 'Recommended Start' : 'Alternate Start'}
                        </span>
                    </div>
                    {castList.length > 0 && (
                        <div className="absolute bottom-2 right-2 flex -space-x-2">
                            {castList.slice(0, 3).map((ch) => (
                                <div
                                    key={ch.id}
                                    title={ch.name}
                                    className="w-7 h-7 rounded-full border-2 border-gray-950 overflow-hidden bg-gray-800 flex items-center justify-center text-2xs font-bold text-cyan-200"
                                >
                                    {ch.avatar_path ? (
                                        <img src={`/api/v2/characters/${ch.id}/avatar`} alt={ch.name} className="w-full h-full object-cover object-top" />
                                    ) : (
                                        (ch.name || '?')[0]
                                    )}
                                </div>
                            ))}
                        </div>
                    )}
                </div>

                <div className="p-3.5 space-y-2.5">
                    <div>
                        <h4 className="font-semibold text-sm text-white line-clamp-1">{scen.name}</h4>
                        <p className="text-xs text-gray-400 line-clamp-2 mt-0.5">
                            {(scen.handoff_summary || scen.description || scen.opening_message || 'Enter this scene directly.')
                                .replace(/\{\{\s*user\s*\}\}/gi, persona?.name || 'you')
                                .replace(/\{\{\s*char\s*\}\}/gi, castList[0]?.name || world?.name || 'them')}
                        </p>
                    </div>

                    <div className="flex flex-wrap gap-1.5 text-2xs">
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white/5 text-cyan-200 border border-white/10">
                            <Clock size={11} /> {clockText}
                        </span>
                        {loc && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white/5 text-emerald-200 border border-white/10">
                                <MapPin size={11} /> {loc.name}
                            </span>
                        )}
                        {persona && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white/5 text-amber-200 border border-white/10">
                                <User size={11} /> {persona.name}
                            </span>
                        )}
                        {(scen.lorebook_ids || []).length > 0 && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white/5 text-gray-300 border border-white/10">
                                <BookOpen size={11} /> {scen.lorebook_ids.length} lore
                            </span>
                        )}
                    </div>
                </div>
            </div>
        );
    };

    return (
        <ModalOverlay isOpen={isOpen} onClose={onClose} className="z-50 bg-black/75 backdrop-blur-sm">
            <div
                role="dialog"
                aria-modal="true"
                aria-label={selectedWorldId ? (world?.name || 'Enter World') : 'Enter a World'}
                onClick={(e) => e.stopPropagation()}
                className="w-full max-w-5xl flex flex-col max-h-[88vh] bg-gray-950 border border-white/10 rounded-2xl overflow-hidden shadow-2xl"
            >
                {/* Header */}
                <div className="flex items-center justify-between px-5 py-4 border-b border-white/10 bg-gray-900/70">
                    <div className="flex items-center gap-3">
                        {selectedWorldId && !initialWorldId && (
                            <button
                                type="button"
                                onClick={() => {
                                    setSelectedWorldId(null);
                                    setSelectedScenarioId(null);
                                    setIsCustomStart(false);
                                    setShowCustomize(false);
                                }}
                                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium text-gray-300 hover:text-white bg-white/5 hover:bg-white/10 transition-colors"
                            >
                                <ArrowLeft size={14} /> Worlds
                            </button>
                        )}
                        <div>
                            <div className="flex items-center gap-2">
                                <Globe2 size={18} className="text-cyan-400" />
                                <h2 className="text-base font-bold text-white">
                                    {selectedWorldId ? (world?.name || 'Loading World...') : 'Enter a World'}
                                </h2>
                            </div>
                            <p className="text-xs text-gray-400">
                                {selectedWorldId
                                    ? 'Step 2 of 2 — Choose a Scenario to autopopulate cast, time, location & persona'
                                    : 'Step 1 of 2 — Pick a living world to inhabit'}
                            </p>
                        </div>
                    </div>

                    <div className="flex items-center gap-3">
                        {selectedWorldId && (
                            <div
                                className="inline-flex rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-0.5"
                                role="group"
                                aria-label="Opening Chronicle mode"
                            >
                                <button
                                    type="button"
                                    onClick={() => setMode('speak')}
                                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                                        mode === 'speak'
                                            ? 'bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] shadow'
                                            : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                                    }`}
                                >
                                    <MessageSquare size={13} /> Dialogue
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setMode('write')}
                                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                                        mode === 'write'
                                            ? 'bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] shadow'
                                            : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                                    }`}
                                >
                                    <BookOpen size={13} /> Prose
                                </button>
                            </div>
                        )}
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label="Close"
                            className="p-1.5 rounded-lg text-gray-400 hover:text-white hover:bg-white/10 transition-colors"
                        >
                            <X size={18} />
                        </button>
                    </div>
                </div>

                {/* Body */}
                <div className="flex-1 overflow-y-auto p-5 custom-scrollbar">
                    {!selectedWorldId ? (
                        <div className="space-y-4">
                            <div className="relative">
                                <Search size={15} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-500" />
                                <input
                                    type="text"
                                    value={worldSearch}
                                    onChange={(e) => setWorldSearch(e.target.value)}
                                    placeholder="Search your worlds..."
                                    className="w-full pl-10 pr-4 py-2.5 rounded-xl bg-gray-900 border border-white/10 text-sm text-white placeholder-gray-500 focus:outline-none focus:border-cyan-500/60"
                                />
                            </div>

                            {worldsLoading ? (
                                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                                    {[1, 2, 3, 4, 5, 6].map((i) => (
                                        <div key={i} className="h-52 rounded-2xl bg-gray-900/70 animate-pulse" />
                                    ))}
                                </div>
                            ) : visibleWorlds.length === 0 ? (
                                <div className="text-center py-12 space-y-3">
                                    <Globe2 size={36} className="mx-auto text-gray-600" />
                                    <p className="text-sm text-gray-400">No worlds found yet. Import a SillyTavern card to create your first living world.</p>
                                    <button
                                        type="button"
                                        onClick={() => {
                                            onClose?.();
                                            navigate('/world-architect');
                                        }}
                                        className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-cyan-500 hover:bg-cyan-400 text-gray-950 font-semibold text-sm"
                                    >
                                        <Sparkles size={15} /> Import SillyTavern Card
                                    </button>
                                </div>
                            ) : (
                                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                                    {visibleWorlds.map((w) => {
                                        const cover = w.resolved_cover_image_path ? assetUrl(w.resolved_cover_image_path) : null;
                                        const avatars = w.preview_avatars || [];
                                        const counts = w.counts || {};
                                        const wCal = resolveCalendar(w);
                                        return (
                                            <button
                                                key={w.id}
                                                type="button"
                                                onClick={() => setSelectedWorldId(w.id)}
                                                className="group relative rounded-2xl border border-white/10 bg-gray-900/70 hover:border-cyan-400/60 overflow-hidden text-left transition-all hover:-translate-y-0.5 hover:shadow-xl hover:shadow-cyan-950/30"
                                            >
                                                <div className="relative h-32 w-full overflow-hidden bg-gradient-to-br from-slate-800 via-indigo-950/80 to-cyan-950/70">
                                                    {cover ? (
                                                        <img
                                                            src={cover}
                                                            alt={w.name}
                                                            className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                                                        />
                                                    ) : (
                                                        <div className="absolute inset-0 bg-[radial-gradient(circle_at_25%_25%,rgba(34,211,238,0.28),transparent_55%),radial-gradient(circle_at_80%_70%,rgba(168,85,247,0.24),transparent_55%)]" />
                                                    )}
                                                    <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/40 to-transparent" />
                                                    {avatars.length > 0 && (
                                                        <div className="absolute bottom-2.5 right-2.5 flex -space-x-2">
                                                            {avatars.slice(0, 4).map((a) => (
                                                                <div
                                                                    key={a.id}
                                                                    title={a.name}
                                                                    className="w-8 h-8 rounded-full border-2 border-gray-950 overflow-hidden bg-gray-800 flex items-center justify-center text-xs font-bold text-cyan-200"
                                                                >
                                                                    {a.avatar_path ? (
                                                                        <img src={`/api/v2/characters/${a.id}/avatar`} alt={a.name} className="w-full h-full object-cover object-top" />
                                                                    ) : (
                                                                        (a.name || '?')[0]
                                                                    )}
                                                                </div>
                                                            ))}
                                                        </div>
                                                    )}
                                                </div>
                                                <div className="p-3.5 space-y-2">
                                                    <h3 className="font-bold text-sm text-white group-hover:text-cyan-300 transition-colors line-clamp-1">
                                                        {w.name}
                                                    </h3>
                                                    <p className="text-xs text-gray-400 line-clamp-2 min-h-[2rem]">
                                                        {w.description || 'Explore this living world.'}
                                                    </p>
                                                    <div className="flex items-center justify-between pt-1 text-2xs text-gray-400 border-t border-white/5">
                                                        <span className="inline-flex items-center gap-2">
                                                            <span className="inline-flex items-center gap-1"><Users size={11} className="text-cyan-400" /> {counts.Character ?? counts.characters ?? 0}</span>
                                                            <span className="inline-flex items-center gap-1"><MapPin size={11} className="text-emerald-400" /> {counts.Location ?? counts.locations ?? 0}</span>
                                                            <span className="inline-flex items-center gap-1"><Compass size={11} className="text-purple-400" /> {counts.Scenario ?? counts.scenarios ?? 0}</span>
                                                        </span>
                                                        <span className="text-cyan-300/80 truncate max-w-[120px]">
                                                            {wCal.era_name || `${wCal.phases?.length || 6} phases`}
                                                        </span>
                                                    </div>
                                                </div>
                                            </button>
                                        );
                                    })}
                                </div>
                            )}
                        </div>
                    ) : dashLoading ? (
                        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                            {[1, 2, 3].map((i) => (
                                <div key={i} className="h-48 rounded-2xl bg-gray-900/70 animate-pulse" />
                            ))}
                        </div>
                    ) : (
                        <div className="space-y-6">
                            {/* Starting Scenarios */}
                            <div>
                                <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                                    <h3 className="text-xs font-semibold uppercase tracking-wider text-cyan-300 flex items-center gap-1.5">
                                        <Sparkles size={13} /> First Scenarios ({openingScenarios.length})
                                    </h3>
                                    <div className="flex items-center gap-3">
                                        {openingScenarios.length > 6 && (
                                            <div className="relative">
                                                <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-500" />
                                                <input
                                                    type="text"
                                                    value={scenarioSearch}
                                                    onChange={(e) => setScenarioSearch(e.target.value)}
                                                    placeholder="Filter scenarios..."
                                                    className="pl-8 pr-3 py-1 rounded-lg bg-gray-900 border border-white/10 text-xs text-white placeholder-gray-500 focus:outline-none focus:border-cyan-500/60 w-44"
                                                />
                                            </div>
                                        )}
                                        <span className="text-2xs text-gray-500 hidden sm:inline">Click to select · Double-click to enter immediately</span>
                                    </div>
                                </div>
                                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                                    {filteredOpeningScenarios.map(renderScenarioCard)}
                                    {/* Custom Start tile */}
                                    <button
                                        type="button"
                                        onClick={() => {
                                            setIsCustomStart(true);
                                            setSelectedScenarioId(null);
                                            setShowCustomize(true);
                                        }}
                                        className={`rounded-2xl border-2 border-dashed p-5 flex flex-col items-center justify-center text-center gap-2 min-h-[180px] transition-all ${
                                            isCustomStart
                                                ? 'border-cyan-400 bg-cyan-950/20 text-cyan-200'
                                                : 'border-white/15 bg-gray-900/40 text-gray-400 hover:border-white/30 hover:text-white'
                                        }`}
                                    >
                                        <div className="w-10 h-10 rounded-full bg-white/5 flex items-center justify-center">
                                            <Plus size={20} />
                                        </div>
                                        <div className="font-semibold text-sm">Custom Start</div>
                                        <div className="text-xs text-gray-500">Pick your own cast, time & location</div>
                                    </button>
                                </div>
                            </div>

                            {showCustomize && <fieldset className="flex flex-wrap gap-4 text-xs">
                                <legend className="text-slate-400">People present</legend>
                                {characters.filter((actor) => ['person', 'entity'].includes(actor.presence_kind || 'person')).map((actor) => (
                                    <label key={actor.id} className="inline-flex min-h-11 items-center gap-2">
                                        <input type="checkbox" checked={overrideCharIds.includes(actor.id)} onChange={(e) => customize('cast', setOverrideCharIds,
                                            e.target.checked ? [...overrideCharIds, actor.id] : overrideCharIds.filter((id) => id !== actor.id))} />{actor.name}
                                    </label>
                                ))}
                            </fieldset>}

                            {/* Transfer / Timeline Checkpoints */}
                            {transferScenarios.length > 0 && (
                                <div>
                                    <h3 className="text-xs font-semibold uppercase tracking-wider text-purple-300 flex items-center gap-1.5 mb-3">
                                        <GitBranch size={13} /> Timeline Checkpoints / Transfers ({transferScenarios.length})
                                    </h3>
                                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                                        {transferScenarios.map(renderScenarioCard)}
                                    </div>
                                </div>
                            )}

                            {/* Collapsible Customize Drawer */}
                            <div className="rounded-xl border border-white/10 bg-gray-900/60 overflow-hidden">
                                <button
                                    type="button"
                                    onClick={() => setShowCustomize((v) => !v)}
                                    className="w-full flex items-center justify-between px-4 py-2.5 text-xs font-medium text-gray-300 hover:text-white hover:bg-white/5 transition-colors"
                                >
                                    <span className="inline-flex items-center gap-2">
                                        <SlidersHorizontal size={13} className="text-cyan-400" />
                                        Customize Persona, Time, Location or Cast (optional)
                                    </span>
                                    {showCustomize ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                                </button>
                                {showCustomize && (
                                    <div className="p-4 pt-2 border-t border-white/10 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                                        <div>
                                            <label className="block text-2xs text-gray-400 mb-1">Session Title</label>
                                            <input
                                                type="text"
                                                value={customTitle}
                                                onChange={(e) => setCustomTitle(e.target.value)}
                                                placeholder={activeScenario?.name || `${world?.name || 'World'} Session`}
                                                className="w-full px-3 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                            />
                                        </div>
                                        <div>
                                            <label className="block text-2xs text-gray-400 mb-1">Persona</label>
                                            <select
                                                value={overridePersonaId}
                                                onChange={(e) => customize('persona', setOverridePersonaId, e.target.value)}
                                                className="w-full px-3 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                            >
                                                <option value="">Default Persona</option>
                                                {worldPersonas.length > 0 && (
                                                    <optgroup label="World Personas">
                                                        {worldPersonas.map((p) => (
                                                            <option key={p.id} value={p.id}>{p.name}</option>
                                                        ))}
                                                    </optgroup>
                                                )}
                                                {globalPersonas.length > 0 && (
                                                    <optgroup label="Global Personas">
                                                        {globalPersonas.map((p) => (
                                                            <option key={p.id} value={p.id}>{p.name}</option>
                                                        ))}
                                                    </optgroup>
                                                )}
                                            </select>
                                        </div>
                                        <div>
                                            <label className="block text-2xs text-gray-400 mb-1">Starting Location</label>
                                            <select
                                                value={overrideLocationId}
                                                onChange={(e) => customize('location', setOverrideLocationId, e.target.value)}
                                                className="w-full px-3 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                            >
                                                {locations.map((l) => (
                                                    <option key={l.id} value={l.id}>{l.name}</option>
                                                ))}
                                            </select>
                                        </div>
                                        <div className="flex gap-2">
                                            <div className="w-20">
                                                <label className="block text-2xs text-gray-400 mb-1">{cal.day_noun}</label>
                                                <input
                                                    type="number"
                                                    min={1}
                                                    value={overrideDay}
                                                    onChange={(e) => customize('day', setOverrideDay, Math.max(1, Number(e.target.value) || 1))}
                                                    className="w-full px-2.5 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                                />
                                            </div>
                                            <div className="flex-1">
                                                <label className="block text-2xs text-gray-400 mb-1">Phase</label>
                                                <select
                                                    value={overridePhase}
                                                    onChange={(e) => customize('phase', setOverridePhase, e.target.value)}
                                                    className="w-full px-2.5 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                                >
                                                    {(cal.phases || []).map((p) => (
                                                        <option key={p.name} value={p.name}>{p.name}</option>
                                                    ))}
                                                </select>
                                            </div>
                                        </div>
                                    </div>
                                )}
                            </div>
                        </div>
                    )}
                </div>

                {/* Footer */}
                <div className="flex items-center justify-between px-5 py-3.5 border-t border-white/10 bg-gray-900/70">
                    <div className="text-xs text-gray-400">
                        {selectedWorldId
                            ? isCustomStart
                                ? `New Chronicle in ${world?.name || 'World'} (${mode === 'write' ? 'Prose' : 'Dialogue'})`
                                : activeScenario
                                  ? `Ready: "${activeScenario.name}" (${mode === 'write' ? 'Prose' : 'Dialogue'})`
                                  : 'Select a scenario to continue'
                            : `${visibleWorlds.length} living worlds available`}
                    </div>
                    <div className="flex items-center gap-2.5">
                        <button
                            type="button"
                            onClick={onClose}
                            className="px-4 py-2 rounded-xl text-xs font-medium text-gray-300 hover:text-white bg-white/5 hover:bg-white/10 transition-colors"
                        >
                            Cancel
                        </button>
                        {selectedWorldId && (
                            <button
                                type="button"
                                disabled={launching || (!isCustomStart && !activeScenario)}
                                onClick={() => handleLaunch()}
                                className="inline-flex items-center gap-2 px-5 py-2 rounded-xl text-xs font-bold bg-[var(--atelier-accent-solid)] hover:brightness-110 text-[var(--atelier-accent-text)] shadow-lg disabled:opacity-50 transition-all cursor-pointer"
                            >
                                <Sparkles size={14} />
                                {launching ? 'Entering...' : mode === 'write' ? 'Enter Chronicle (Prose)' : 'Enter World'}
                            </button>
                        )}
                    </div>
                </div>
            </div>
        </ModalOverlay>
    );
}
