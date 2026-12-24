import React, { useEffect, useMemo, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import {
    ArrowLeft,
    BookOpen,
    Clock,
    Compass,
    GitBranch,
    Globe2,
    Image as ImageIcon,
    MapPin,
    MessageSquare,
    Palette,
    Pencil,
    Plus,
    RefreshCw,
    Save,
    Sparkles,
    Trash2,
    Users,
    X,
} from 'lucide-react';
import toast from 'react-hot-toast';
import {
    useWorldDashboard,
    useWorldPresence,
    useWorldTimelines,
    useWorldCrossovers,
} from '../hooks/useWorlds';
import { useScene } from '../hooks/useTimeline';
import { useUpdateCharacter } from '../hooks/useCharacters';
import { getAvatarUrl } from '../hooks/useWorldVault';
import { useQueryClient } from '@tanstack/react-query';
import { notifyVaultChanged } from '../hooks/useWorldVaultResource';
import { api } from '../api';
import { assetUrl } from '../utils/assetUrl';
import { resolveCalendar, tickOfPhase } from '../utils/worldClock';
import { ownerPath } from '../utils/chronicleRoute';
import { resolveWorldMood } from '../utils/worldMood';
import { useWorldAmbientTint } from '../utils/worldAmbient';
import { QueryErrorState } from '../components/common/QueryState';
import MacroText from '../components/common/MacroText';
import { buildMacroCtx } from '../utils/macroTokens';
import WorldTimelineGraph from '../components/world/WorldTimelineGraph';
import WorldPlaySurface from '../components/world/WorldPlaySurface';
import WorldArtStudioModal from '../components/world/WorldArtStudioModal';
import EnrichWorldModal from '../components/world/EnrichWorldModal';
import WorldLedgerDrawer from '../components/chat/WorldLedgerDrawer';
import WorldEntityDrawer from '../components/world/WorldEntityDrawer';
import WorldAtlasPanel from '../components/world/WorldAtlasPanel';
import WorldGalleryPanel, { WorldArtLightbox } from '../components/world/WorldGalleryPanel';
import EnterWorldModal from '../components/chat/EnterWorldModal';
import {
    WorldScenariosPersonasPanel,
    WorldLoreCalendarPanel,
    WorldRelationshipsPanel,
} from '../components/world/WorldHubPanels';

const TABS = [
    { id: 'overview', label: 'Overview & Scenarios', icon: Sparkles },
    { id: 'timelines', label: 'Timelines', icon: GitBranch },
    { id: 'cast', label: 'Cast & Relationships', icon: Users },
    { id: 'atlas', label: 'Atlas & Locations', icon: Compass },
    { id: 'gallery', label: 'Art & Gallery', icon: ImageIcon },
    { id: 'lore', label: 'Lore & Calendar', icon: BookOpen },
];

export default function WorldHub() {
    const { worldId } = useParams();
    const navigate = useNavigate();
    const location = useLocation();
    const routeParams = new URLSearchParams(location.search);
    const routeTimelineId = routeParams.get('timeline');
    const viewTimelineId = routeTimelineId || 'latest';
    const enrichCharacterId = routeParams.get('enrich');
    const legacyStudioTab = TABS.some((t) => t.id === location.state?.tab) ? location.state.tab : null;
    const isStudio = routeParams.get('view') === 'studio' || Boolean(legacyStudioTab || enrichCharacterId);
    const [activeTab, setActiveTab] = useState(legacyStudioTab || 'overview');
    const [enterMode, setEnterMode] = useState(null); // null | 'chat' | 'story'
    const [showEnrichModal, setShowEnrichModal] = useState(false);
    const [sceneDrawerTab, setSceneDrawerTab] = useState(null);
    const [showOtherLives, setShowOtherLives] = useState(false);
    const [failedAvatars, setFailedAvatars] = useState({});
    const [togglingLens, setTogglingLens] = useState(null);
    const [showArtStudio, setShowArtStudio] = useState(false);
    const [artStudioFocusKey, setArtStudioFocusKey] = useState(null);
    const [lightbox, setLightbox] = useState({ items: [], index: null });
    const [rerolling, setRerolling] = useState(false);
    const [showRerollConfirm, setShowRerollConfirm] = useState(false);
    const [runningOverseer, setRunningOverseer] = useState(false);
    const [overseerReport, setOverseerReport] = useState(null);
    const [activeEditor, setActiveEditor] = useState(null);
    const [loreRefreshKey, setLoreRefreshKey] = useState(0);
    const [scrubTick, setScrubTick] = useState(null);
    const [selectedLocId, setSelectedLocId] = useState(null);
    const [editingScheduleChar, setEditingScheduleChar] = useState(null);
    const [scheduleDraft, setScheduleDraft] = useState([]);
    const [generatingLocId, setGeneratingLocId] = useState(null);
    const [fillArtPreview, setFillArtPreview] = useState(null);
    const [fillingArt, setFillingArt] = useState(false);

    const handleOpenFillMissingArt = async () => {
        try {
            const preview = await api.post(`/api/v2/worlds/${worldId}/fill-missing-art`, { dry_run: true });
            setFillArtPreview(preview);
        } catch (err) {
            toast.error(err?.message || 'Failed to inspect missing art');
        }
    };

    const handleConfirmFillMissingArt = async () => {
        if (!fillArtPreview || fillingArt) return;
        setFillingArt(true);
        try {
            const res = await api.post(`/api/v2/worlds/${worldId}/fill-missing-art`, {
                dry_run: false,
                include_cover: true,
                include_map: false,
                include_locations: true,
                include_characters: true,
                max_jobs: 12,
            });
            toast.success(`Queued ${res?.queued_count ?? 0} art job(s) for ${world?.name || 'world'}`);
            setFillArtPreview(null);
            refetch();
        } catch (err) {
            toast.error(err?.message || 'Failed to queue missing art');
        } finally {
            setFillingArt(false);
        }
    };

    const queryClient = useQueryClient();
    const {
        data: selectedDashboard,
        isLoading: selectedLoading,
        isError: selectedError,
        error: selectedErrorDetail,
        refetch: refetchSelected,
    } = useWorldDashboard(worldId, viewTimelineId);
    const { data: resumeDashboard } = useWorldDashboard(worldId, routeTimelineId ? 'latest' : viewTimelineId);
    const isEnrichModalOpen = Boolean(enrichCharacterId || showEnrichModal);
    const needsCanonCatalog = isStudio || isEnrichModalOpen;
    const {
        data: canonCatalog,
        isLoading: canonLoading,
        isError: canonError,
        error: canonErrorDetail,
        refetch: refetchCanon,
    } = useWorldDashboard(needsCanonCatalog ? worldId : null, 'canon');
    const dashboard = isStudio && canonCatalog ? canonCatalog : selectedDashboard;
    const isLoading = selectedLoading || (needsCanonCatalog && canonLoading);
    const isError = selectedError || (needsCanonCatalog && canonError);
    const error = needsCanonCatalog && canonError ? canonErrorDetail : selectedErrorDetail;
    const refetch = () => {
        refetchSelected();
        if (needsCanonCatalog) refetchCanon();
    };
    const activeView = selectedDashboard?.active_view || { mode: 'canon' };
    const availableTimelines = Array.isArray(selectedDashboard?.available_timelines) ? selectedDashboard.available_timelines : [];
    const worldFlags = selectedDashboard?.world_flags || [];
    const world = dashboard?.world || resumeDashboard?.world || selectedDashboard?.world || null;
    const lastPlayedTimelineId = resumeDashboard?.active_view?.timeline_id
        || resumeDashboard?.resume?.timeline_id
        || world?.resume?.timeline_id
        || null;
    const selectedRunTimelineId = routeTimelineId && !['latest', 'canon'].includes(routeTimelineId)
        ? routeTimelineId
        : null;
    const selectedRunExists = Boolean(selectedRunTimelineId && (
        activeView?.timeline_id === selectedRunTimelineId
        || availableTimelines.some((timeline) => timeline.id === selectedRunTimelineId)
    ));
    const selectedRunMissing = Boolean(selectedRunTimelineId && !isLoading && (isError || !selectedRunExists));
    const viewingAnotherPath = Boolean(selectedRunTimelineId && selectedRunTimelineId !== lastPlayedTimelineId);
    const sceneTimelineId = !isStudio && activeView.mode === 'timeline'
        ? (activeView.timeline_id || selectedRunTimelineId)
        : null;
    const sceneQuery = useScene(sceneTimelineId, 'play');
    const scene = sceneQuery.data;
    const ambientCover = world?.resolved_cover_image_path || world?.cover_image_path || null;
    useWorldAmbientTint(ambientCover ? assetUrl(ambientCover) : null, world?.name || '');
    const cal = useMemo(() => resolveCalendar(world), [world]);
    const activeTimelineTick = useMemo(() => {
        if (!isStudio) return null;
        const clk = activeView?.world_clock || activeView?.clock;
        if (!clk) return null;
        if (clk.phase) return tickOfPhase(cal, clk.phase);
        if (typeof clk.tick === 'number' && Number.isFinite(clk.tick)) return clk.tick;
        return null;
    }, [isStudio, activeView?.world_clock, activeView?.clock, cal]);
    const effectiveTick = isStudio && scrubTick != null
        ? scrubTick
        : (activeTimelineTick != null ? activeTimelineTick : (cal.phases?.[0]?.start_tick ?? 480));

    const { data: presence } = useWorldPresence(
        isStudio ? worldId : null,
        effectiveTick,
        null,
    );
    const { data: timelinesData } = useWorldTimelines(isStudio ? worldId : null);
    const { data: crossovers = [] } = useWorldCrossovers(isStudio ? worldId : null);
    const updateCharacter = useUpdateCharacter();

    const locations = useMemo(() => dashboard?.locations || [], [dashboard?.locations]);
    useEffect(() => {
        if (legacyStudioTab) setActiveTab(legacyStudioTab);
    }, [legacyStudioTab]);

    const updateHubRoute = (changes, options = {}) => {
        const params = new URLSearchParams(location.search);
        for (const key of ['view', 'timeline', 'enrich']) {
            if (!Object.prototype.hasOwnProperty.call(changes, key)) continue;
            const value = changes[key];
            if (value) params.set(key, value);
            else params.delete(key);
        }
        const search = params.toString();
        const nextState = Object.prototype.hasOwnProperty.call(options, 'state') ? options.state : location.state;
        navigate(
            { pathname: location.pathname, search: search ? `?${search}` : '' },
            { replace: Boolean(options.replace), state: nextState },
        );
    };

    const clearLegacyTab = () => {
        if (!location.state || typeof location.state !== 'object') return null;
        const nextState = { ...location.state };
        delete nextState.tab;
        return Object.keys(nextState).length ? nextState : null;
    };

    const showStudio = () => {
        setActiveTab(legacyStudioTab || 'overview');
        setSceneDrawerTab(null);
        setShowOtherLives(false);
        updateHubRoute({ view: 'studio' }, { state: clearLegacyTab() });
    };

    const showPlay = () => {
        setActiveEditor(null);
        setActiveTab('overview');
        setShowEnrichModal(false);
        setSceneDrawerTab(null);
        setShowOtherLives(false);
        setShowArtStudio(false);
        setShowRerollConfirm(false);
        setFillArtPreview(null);
        updateHubRoute({ view: null, enrich: null }, { state: clearLegacyTab() });
    };

    const selectTimeline = (timelineId) => {
        setSceneDrawerTab(null);
        setShowOtherLives(false);
        updateHubRoute({ timeline: timelineId === 'latest' ? null : timelineId });
    };

    const returnToLastPlayed = () => {
        setShowOtherLives(false);
        updateHubRoute({ timeline: null });
    };

    const openEnrichModal = () => {
        setShowEnrichModal(true);
        updateHubRoute({ view: 'studio' }, { state: clearLegacyTab() });
    };

    const closeEnrichModal = () => {
        setShowEnrichModal(false);
        if (enrichCharacterId) updateHubRoute({ enrich: null }, { replace: true });
    };

    const handleEnrichApplied = () => {
        notifyVaultChanged(queryClient);
        refetch();
        closeEnrichModal();
    };

    const locationEdges = dashboard?.location_edges || [];
    const characterEdges = dashboard?.character_edges || [];
    const characters = dashboard?.characters || [];
    const lorebooks = dashboard?.lorebooks || [];
    const effectiveLenses = dashboard?.effective_simulation_lenses || world?.simulation_lenses || ['dating_affinity'];
    const mainCast = characters.filter(
        (c) => !['place', 'setting', 'entity', 'interface', 'object'].includes(c.presence_kind) && c.cast_tier !== 'role'
    );
    const roleFixtures = characters.filter(
        (c) => !['place', 'setting', 'entity', 'interface', 'object'].includes(c.presence_kind) && c.cast_tier === 'role'
    );
    const worldInterfaces = characters.filter(
        (c) => ['entity', 'interface', 'object', 'place', 'setting'].includes(c.presence_kind)
    );

    const handleToggleLens = async (lensId) => {
        if (!worldId || togglingLens) return;
        setTogglingLens(lensId);
        try {
            const next = new Set(effectiveLenses);
            if (next.has(lensId)) {
                if (next.size <= 1) {
                    toast('Keep at least one active lens');
                    setTogglingLens(null);
                    return;
                }
                next.delete(lensId);
            } else {
                next.add(lensId);
            }
            await api.put(`/api/v2/worlds/${worldId}`, { simulation_lenses: Array.from(next) });
            toast.success('Updated world simulation lenses');
            refetch();
        } catch (err) {
            toast.error(err?.message || 'Failed to update lenses');
        } finally {
            setTogglingLens(null);
        }
    };

    const handleFullRerollWorld = async () => {
        if (!worldId || rerolling) return;
        setShowRerollConfirm(false);
        setRerolling(true);
        const toastId = toast.loading('Full Reroll in progress — regenerating cast, locations, scenarios & 30–45 encyclopedia lore entries...');
        try {
            const res = await api.post(`/api/v2/worlds/${worldId}/reroll`, {});
            toast.success(
                `World rerolled: ${res.cast_fixed || 0} cast fixed, ${res.locations_expanded || 0} locations expanded, ${res.scenarios_upgraded || 0} scenarios, ${res.lorebook_entries_created || 0} lore entries embedded`,
                { id: toastId, duration: 6000 }
            );
            setLoreRefreshKey((k) => k + 1);
            // Reroll rewrites cast/locations/scenarios/lore: chat previews,
            // story readers and vault aggregates must not stay stale (§5).
            notifyVaultChanged(queryClient);
            refetch();
        } catch (err) {
            toast.error(err?.message || 'Failed to reroll world', { id: toastId });
        } finally {
            setRerolling(false);
        }
    };

    const handleRunLoreOverseer = async () => {
        if (!worldId || runningOverseer) return;
        setRunningOverseer(true);
        const toastId = toast.loading('Running Lore Overseer audit in background…');
        try {
            const started = await api.post(`/api/v2/worlds/${worldId}/overseer/audit`, { async_mode: true });
            let res = started;
            if (started?.audit_job_id && started?.status === 'running') {
                const maxPolls = 90;
                for (let i = 0; i < maxPolls; i++) {
                    await new Promise((r) => setTimeout(r, 2000));
                    const poll = await api.get(`/api/v2/worlds/${worldId}/overseer/audit/${started.audit_job_id}`);
                    if (poll?.status === 'completed') {
                        res = poll.result || {};
                        break;
                    }
                    if (poll?.status === 'failed') {
                        throw new Error(poll.error || 'Lore Overseer audit failed');
                    }
                    if (i === maxPolls - 1) {
                        throw new Error('Lore Overseer audit is still running — refresh in a moment.');
                    }
                }
            }
            setOverseerReport(res);
            toast.success(
                `Lore Overseer (${res.score ?? '?'}/10): +${res.locations_added || 0} locations, ${res.locations_expanded || 0} expanded, +${res.lore_added || 0} lore, ${res.cast_fixed || 0} cast fixed`,
                { id: toastId }
            );
            setLoreRefreshKey((k) => k + 1);
            notifyVaultChanged(queryClient);
            refetch();
        } catch (err) {
            toast.error(err?.message || 'Lore Overseer audit failed', { id: toastId });
        } finally {
            setRunningOverseer(false);
        }
    };

    const selectedLocation = useMemo(
        () => locations.find((l) => l.id === selectedLocId) || locations[0] || null,
        [locations, selectedLocId]
    );

    const handleGenerateLocationArt = async (loc) => {
        setGeneratingLocId(loc.id);
        try {
            await api.post(`/api/v2/locations/${loc.id}/generate-image`, {});
            toast.success(`Queued illustration for ${loc.name}`);
        } catch (err) {
            toast.error(err?.message || `Failed to generate art for ${loc.name}`);
        } finally {
            setGeneratingLocId(null);
        }
    };

    const openScheduleEditor = (char) => {
        setEditingScheduleChar(char);
        setScheduleDraft(
            Array.isArray(char.schedule) && char.schedule.length > 0
                ? char.schedule.map((s) => ({ ...s }))
                : cal.phases.slice(0, 3).map((p) => ({
                    phase: p.name,
                    start_tick: p.start_tick,
                    end_tick: (p.start_tick + 240) % cal.ticks_per_day,
                    location_name: char.default_location || locations[0]?.name || '',
                    activity: '',
                }))
        );
    };

    const handleSaveSchedule = async () => {
        if (!editingScheduleChar || updateCharacter.isPending) return;
        try {
            await updateCharacter.mutateAsync({
                id: editingScheduleChar.id,
                schedule: scheduleDraft.filter((s) => s.phase || s.location_name),
            });
            toast.success(`Saved daily schedule for ${editingScheduleChar.name}`);
            setEditingScheduleChar(null);
            refetch();
        } catch {
            // The mutation hook already reported this failure (reportError);
            // a second generic toast was the double-toast bug (FK-13).
        }
    };

    if (isLoading) {
        return (
            <div className="p-8 max-w-7xl mx-auto space-y-6 animate-pulse">
                <div className="h-56 rounded-3xl bg-gray-800/60" />
                <div className="h-12 w-96 rounded-xl bg-gray-800/60" />
                <div className="h-96 rounded-2xl bg-gray-800/40" />
            </div>
        );
    }

    if (selectedRunMissing) {
        return (
            <div className="mx-auto max-w-3xl space-y-4 p-5 sm:p-8">
                <section className="rounded-2xl border border-amber-400/30 bg-amber-950/20 p-5 sm:p-7">
                    <h1 className="font-display text-xl font-semibold text-amber-100">This path is unavailable</h1>
                    <p className="mt-2 text-sm text-amber-100/70">The selected life could not be loaded. Your last-played life has not changed.</p>
                    {isError && <QueryErrorState noun="selected world path" error={error} onRetry={refetch} className="mt-4" />}
                    <button
                        type="button"
                        onClick={returnToLastPlayed}
                        className="mt-4 inline-flex min-h-11 items-center justify-center rounded-xl bg-cyan-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-cyan-400"
                    >
                        Return to last played
                    </button>
                </section>
            </div>
        );
    }

    if (isError || !world) {
        return (
            <div className="p-8 max-w-4xl mx-auto">
                <QueryErrorState noun="world" error={error || { message: 'World not found' }} onRetry={refetch} />
            </div>
        );
    }

    const continuePath = ownerPath(activeView);
    const coverSrc = (dashboard?.resolved_cover_image_path || world.cover_image_path)
        ? assetUrl(dashboard?.resolved_cover_image_path || world.cover_image_path)
        : null;
    const mapSrc = world.map_image_path ? assetUrl(world.map_image_path) : null;
    const worldMood = resolveWorldMood(world);

    return (
        <div className="min-h-full pb-12" style={worldMood.cssVars}>
            {/* Illustrated World Hero Banner */}
            <div
                className="relative min-h-[16rem] md:h-72 w-full overflow-hidden border-b border-white/[0.08]"
                style={{ background: `linear-gradient(135deg, #0b0e14 0%, rgba(${worldMood.accentRgb}, 0.22) 55%, #0b0e14 100%)` }}
            >
                {coverSrc ? (
                    <img src={coverSrc} alt={world.name} className="absolute inset-0 w-full h-full object-cover object-[50%_24%]" />
                ) : (
                    <div className="absolute inset-0 bg-[radial-gradient(circle_at_20%_25%,rgba(34,211,238,0.28),transparent_50%),radial-gradient(circle_at_85%_65%,rgba(168,85,247,0.25),transparent_50%)]" />
                )}
                <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/75 to-gray-950/25" />

                <div className="relative h-full max-w-7xl mx-auto px-4 sm:px-6 py-4 sm:py-5 flex flex-col justify-between gap-4">
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                        <button
                            type="button"
                            onClick={() => navigate('/worlds')}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-gray-950/75 backdrop-blur border border-white/10 text-xs font-medium text-gray-200 hover:text-white hover:border-white/25 transition-colors"
                        >
                            <ArrowLeft size={14} /> <span className="hidden sm:inline">All Worlds</span>
                        </button>
                        <div className="flex items-center gap-2 flex-wrap justify-end">
                            {!viewingAnotherPath && continuePath && (
                                <button
                                    type="button"
                                    onClick={() => navigate(continuePath)}
                                    style={{
                                        backgroundColor: 'var(--world-accent)',
                                        boxShadow: '0 0 22px var(--world-accent-soft)',
                                    }}
                                    className="inline-flex min-h-11 items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-bold text-slate-950 transition-all hover:brightness-110 sm:px-4"
                                >
                                    {activeView?.story_id ? <BookOpen size={13} /> : <MessageSquare size={13} />}
                                    Continue
                                </button>
                            )}
                            <button
                                type="button"
                                onClick={() => setEnterMode('chat')}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-gray-950/65 hover:bg-gray-900/80 backdrop-blur border border-white/20 text-white text-xs font-semibold transition-colors"
                            >
                                <Plus size={13} /> New life
                            </button>
                            {isStudio && (
                                <button
                                    type="button"
                                    onClick={handleOpenFillMissingArt}
                                    className="inline-flex min-h-11 items-center gap-1.5 rounded-xl border border-white/15 bg-gray-950/75 px-3 py-1.5 text-xs font-semibold text-gray-200 backdrop-blur transition-colors hover:border-purple-400/40 hover:bg-purple-500/20 hover:text-purple-100"
                                    title="Preview and queue missing cover, location, and portrait art"
                                >
                                    <ImageIcon size={13} /> <span className="hidden sm:inline">Fill Missing Art</span>
                                </button>
                            )}
                            <button
                                type="button"
                                onClick={isStudio ? showPlay : showStudio}
                                aria-label={isStudio ? 'Return to Play' : 'Open Studio'}
                                className="inline-flex min-h-11 items-center gap-1.5 rounded-xl border border-white/15 bg-gray-950/75 px-3 py-1.5 text-xs font-semibold text-gray-200 backdrop-blur transition-colors hover:border-cyan-400/40 hover:text-white"
                            >
                                <Sparkles size={13} /> <span className="hidden sm:inline">{isStudio ? 'Play' : 'Studio'}</span>
                            </button>
                        </div>
                    </div>

                    <div className="space-y-1.5 pt-2 sm:pt-0">
                        <div className="flex items-center gap-2 text-xs text-cyan-200 drop-shadow flex-wrap">
                            <Globe2 size={14} />
                            <span>
                                {cal.era_name ? `${cal.era_name} · ` : ''}
                                {cal.hours_per_day}h days · {cal.phases.length} phases
                            </span>
                            {isStudio && (
                                <>
                                    <span className="text-white/25">•</span>
                                    <span>
                                        {mainCast.length} {mainCast.length === 1 ? 'character' : 'characters'}
                                        {roleFixtures.length > 0 ? ` · ${roleFixtures.length} ${roleFixtures.length === 1 ? 'local' : 'locals'}` : ''}
                                        {worldInterfaces.length > 0 ? ` · ${worldInterfaces.length} ${worldInterfaces.length === 1 ? 'system' : 'systems'}` : ''}
                                        {' · '}{locations.length} {locations.length === 1 ? 'location' : 'locations'} · {(timelinesData?.timelines || []).length} {(timelinesData?.timelines || []).length === 1 ? 'run' : 'runs'}
                                    </span>
                                </>
                            )}
                        </div>
                        <h1 className="font-display text-2xl md:text-3xl font-semibold text-white drop-shadow">{world.name}</h1>
                        {world.description && (
                            <p className="text-sm text-gray-300 max-w-3xl line-clamp-2">
                                <MacroText text={world.description} ctx={buildMacroCtx({})} />
                            </p>
                        )}
                        {isStudio && (
                        <div className="flex items-center gap-1.5 flex-wrap pt-1">
                            <span className="text-2xs uppercase tracking-wider text-gray-400 mr-1">Play Style:</span>
                            {[
                                { id: 'dating_affinity', label: 'Dating & Affinity' },
                                { id: 'ttrpg_mechanics', label: 'TTRPG & Skills' },
                                { id: 'interface_sandbox', label: 'Interface / Sandbox' },
                            ].map((l) => {
                                const on = effectiveLenses.includes(l.id);
                                return (
                                    <button
                                        key={l.id}
                                        type="button"
                                        disabled={togglingLens === l.id}
                                        onClick={() => handleToggleLens(l.id)}
                                        className={`px-2.5 py-0.5 rounded-full text-2xs font-medium border transition-colors ${
                                            on
                                                ? 'bg-cyan-500/20 border-cyan-400/40 text-cyan-100'
                                                : 'bg-black/40 border-white/10 text-gray-400 hover:text-gray-200'
                                        }`}
                                        title="Click to toggle this play style for this world"
                                    >
                                        {on ? '● ' : '○ '}{l.label}
                                    </button>
                                );
                            })}
                            {Array.isArray(world?.simulation_lenses) && world.simulation_lenses.length > 0 && (
                                <button
                                    type="button"
                                    onClick={async () => {
                                        try {
                                            await api.put(`/api/v2/worlds/${worldId}`, { simulation_lenses: [] });
                                            queryClient.invalidateQueries({ queryKey: ['worlds'] });
                                            refetch();
                                            toast.success('Reset play styles to world defaults');
                                        } catch {
                                            toast.error('Could not reset play styles');
                                        }
                                    }}
                                    className="px-2 py-0.5 rounded-full text-2xs text-gray-400 hover:text-cyan-200 underline decoration-dotted transition-colors"
                                    title="Clear manual overrides and re-infer from this world's entities"
                                >
                                    Reset to auto
                                </button>
                            )}
                        </div>
                        )}
                    </div>
                </div>
            </div>

            {isStudio ? (
            <div className="max-w-7xl mx-auto px-6 pt-5 space-y-3">
                {isStudio && (
                    <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-cyan-500/25 bg-gradient-to-r from-gray-900/95 via-indigo-950/50 to-gray-900/95 px-4 py-3">
                        <div className="flex items-center gap-2 text-xs font-semibold text-gray-200">
                            <Sparkles size={14} className="text-cyan-400" />
                            <span>World Studio</span>
                            <span className="text-gray-400 font-normal hidden sm:inline">
                                · Authoring, Art Generation &amp; AI Reroll tools
                            </span>
                        </div>
                        <div className="flex items-center gap-2 flex-wrap">
                            <button
                                type="button"
                                onClick={() => setActiveEditor({ kind: 'world', entity: world })}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-gray-950/80 border border-white/15 text-xs font-semibold text-gray-200 hover:text-white hover:border-cyan-400/50 transition-colors"
                            >
                                <Pencil size={13} /> Edit World
                            </button>
                            <button
                                type="button"
                                onClick={() => setEnterMode('write')}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-indigo-500/25 hover:bg-indigo-500/35 border border-indigo-400/35 text-xs font-semibold text-indigo-200 transition-colors"
                            >
                                <BookOpen size={13} /> Write Chronicle
                            </button>
                            <button
                                type="button"
                                onClick={openEnrichModal}
                                className="inline-flex min-h-11 items-center gap-1.5 rounded-xl border border-cyan-400/35 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-100 transition-colors hover:bg-cyan-500/25"
                            >
                                <Sparkles size={13} /> Enrich world
                            </button>
                            <button
                                type="button"
                                onClick={() => setShowArtStudio(true)}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-gray-950/80 border border-cyan-400/35 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/20 hover:border-cyan-400/60 transition-colors"
                                title="Batch generate Cover, Map, Locations, Scenarios & NPC Avatars"
                            >
                                <Palette size={13} /> Art Studio
                            </button>
                            <button
                                type="button"
                                onClick={handleRunLoreOverseer}
                                disabled={runningOverseer || rerolling}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-purple-500/20 hover:bg-purple-500/30 border border-purple-400/35 text-xs font-semibold text-purple-200 transition-colors disabled:opacity-50"
                            >
                                <Sparkles size={13} /> {runningOverseer ? 'Auditing...' : 'Lore Overseer'}
                            </button>
                            <button
                                type="button"
                                onClick={() => setShowRerollConfirm(true)}
                                disabled={rerolling || runningOverseer}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-amber-500/20 hover:bg-amber-500/30 border border-amber-400/40 text-xs font-semibold text-amber-200 transition-colors disabled:opacity-50"
                            >
                                <RefreshCw size={13} className={rerolling ? 'animate-spin' : ''} />{' '}
                                {rerolling ? 'Rerolling World...' : 'Full Reroll World'}
                            </button>
                        </div>
                    </div>
                )}

                {overseerReport && (
                    <div className="rounded-2xl border border-purple-400/35 bg-purple-950/35 px-4 py-3 flex items-start justify-between gap-3 text-xs">
                        <div className="space-y-1">
                            <div className="font-semibold text-purple-200">
                                Lore Overseer Audit — Score {overseerReport.score ?? '?'}/10
                            </div>
                            {overseerReport.verdict && (
                                <p className="text-gray-300">{overseerReport.verdict}</p>
                            )}
                            <div className="flex flex-wrap gap-2 text-2xs text-purple-200/90 pt-0.5">
                                <span>+{overseerReport.locations_added || 0} locations</span>
                                <span>· {overseerReport.locations_expanded || 0} expanded</span>
                                <span>· +{overseerReport.lore_added || 0} lore entries</span>
                                <span>· {overseerReport.cast_fixed || 0} cast fixed</span>
                            </div>
                        </div>
                        <button
                            type="button"
                            onClick={() => setOverseerReport(null)}
                            className="p-1 text-gray-400 hover:text-white"
                            aria-label="Dismiss audit report"
                        >
                            <X size={14} />
                        </button>
                    </div>
                )}

                <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-gray-900/60 px-4 py-2.5">
                    <div className="flex items-center gap-2.5 flex-wrap text-xs">
                        <span
                            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full font-semibold ${
                                activeView.mode === 'timeline'
                                    ? 'bg-emerald-500/20 text-emerald-200 border border-emerald-400/35'
                                    : 'bg-white/10 text-gray-200 border border-white/15'
                            }`}
                        >
                            <GitBranch size={12} />
                            {activeView.mode === 'timeline'
                                ? `Live Timeline: ${activeView.timeline_name || 'Active'}`
                                : `Canon (${cal.day_noun || 'Day'} 0 Genesis)`}
                        </span>
                        {activeView.mode === 'timeline' && activeView.world_clock && (
                            <span className="inline-flex items-center gap-1 text-cyan-200 font-medium">
                                <Clock size={12} className="text-cyan-400" />
                                {cal.day_noun || 'Day'} {activeView.world_clock.day || 1}
                                {activeView.world_clock.phase ? ` · ${activeView.world_clock.phase}` : ''}
                                {activeView.world_clock.location ? ` · ${activeView.world_clock.location}` : ''}
                            </span>
                        )}
                        {worldFlags.length > 0 && (
                            <span className="text-amber-200/90">
                                · {worldFlags.length} active consequence{worldFlags.length === 1 ? '' : 's'}
                            </span>
                        )}
                    </div>
                    <div className="flex items-center gap-2 flex-wrap">
                        {availableTimelines.length > 0 && (
                            <select
                                aria-label="World Hub timeline view"
                                value={viewTimelineId}
                                onChange={(e) => selectTimeline(e.target.value)}
                                className="rounded-lg bg-gray-950/90 border border-white/15 px-2.5 py-1 text-xs text-gray-200 focus:outline-none focus:border-cyan-400"
                            >
                                <option value="latest">Latest Active Timeline</option>
                                <option value="canon">Canon ({cal.day_noun || 'Day'} 0 Genesis)</option>
                                {availableTimelines.map((tl) => (
                                    <option key={tl.id} value={tl.id}>
                                        {tl.name || tl.id.slice(0, 8)}
                                    </option>
                                ))}
                            </select>
                        )}
                    </div>
                </div>

                {activeView.mode === 'timeline' && worldFlags.length > 0 && (
                    <div className="flex items-center gap-2 flex-wrap px-1">
                        <span className="text-2xs font-semibold uppercase tracking-wider text-amber-300/90">
                            World Consequences:
                        </span>
                        {worldFlags.slice(-4).map((f) => (
                            <span
                                key={f.key}
                                className="px-2.5 py-0.5 rounded-full bg-amber-500/15 border border-amber-400/30 text-2xs text-amber-100"
                                title={f.summary}
                            >
                                {f.summary}
                            </span>
                        ))}
                    </div>
                )}

                {/* Live Cast Strip ("Right now in this world") */}
                {(() => {
                    const byLoc = presence?.by_location || {};
                    const locNamesById = Object.fromEntries(locations.map((l) => [l.id, l.name]));
                    const livePeople = [];
                    const seenIds = new Set();
                    for (const [lid, rows] of Object.entries(byLoc)) {
                        for (const row of rows || []) {
                            const pk = String(row.presence_kind || '').trim().toLowerCase();
                            if (['entity', 'interface', 'object', 'place', 'setting'].includes(pk)) continue;
                            const id = row.character_id || row.id;
                            if (!id || seenIds.has(id)) continue;
                            seenIds.add(id);
                            livePeople.push({ ...row, _id: id, _loc: row.location_name || locNamesById[lid] || '' });
                        }
                    }
                    if (livePeople.length === 0) return null;
                    return (
                        <div className="space-y-2">
                            <div className="text-2xs font-medium uppercase tracking-wider text-gray-400 flex items-center gap-1.5 px-1">
                                <Users size={11} style={{ color: 'var(--world-accent)' }} /> Right Now in {world.name}
                            </div>
                            <div className="flex items-stretch gap-2.5 overflow-x-auto pb-1 custom-scrollbar">
                                {livePeople.slice(0, 8).map((person) => (
                                    <div
                                        key={person._id}
                                        className="shrink-0 min-w-[230px] flex-1 max-w-[340px] rounded-2xl bg-white/[0.03] hover:bg-white/[0.06] px-3.5 py-2.5 transition-colors flex flex-col justify-between gap-2"
                                    >
                                        <button
                                            type="button"
                                            onClick={() => {
                                                const path = ownerPath(activeView);
                                                if (path) navigate(path);
                                                else setEnterMode('chat');
                                            }}
                                            title={activeView?.chat_id ? `Open live run with ${person.name}` : `Start a run in ${world.name}`}
                                            className="flex items-start gap-2.5 text-left cursor-pointer"
                                        >
                                            <div
                                                className="w-9 h-9 rounded-full shrink-0 flex items-center justify-center text-xs font-bold text-white overflow-hidden mt-0.5"
                                                style={{ backgroundColor: `rgba(${worldMood.accentRgb}, 0.22)` }}
                                            >
                                                {person.avatar_path && !failedAvatars[person._id] ? (
                                                    <img
                                                        src={person._id ? getAvatarUrl(person._id) : assetUrl(person.avatar_path)}
                                                        alt={person.name}
                                                        className="w-full h-full object-cover object-top"
                                                        onError={() => setFailedAvatars((prev) => ({ ...prev, [person._id]: true }))}
                                                    />
                                                ) : (
                                                    (person.name || '?').charAt(0).toUpperCase()
                                                )}
                                            </div>
                                            <div className="min-w-0 flex-1">
                                                <div className="text-xs font-semibold text-gray-100 truncate">{person.name}</div>
                                                <div className="text-2xs text-gray-400 truncate flex items-center gap-1">
                                                    <MapPin size={9} style={{ color: 'var(--world-accent)' }} />
                                                    {person._loc || 'Around'}
                                                </div>
                                                {person.activity && (
                                                    <div className="text-3xs text-gray-500 line-clamp-2 leading-snug mt-0.5">{person.activity}</div>
                                                )}
                                            </div>
                                        </button>
                                        {activeView?.timeline_id && activeView?.chat_id && person.location_id && (
                                            <button
                                                type="button"
                                                onClick={async () => {
                                                    try {
                                                        await api.post(`/api/v2/timelines/${activeView.timeline_id}/travel`, {
                                                            destination_location_id: person.location_id,
                                                            accompany_character_ids: [],
                                                        });
                                                    toast.success(`Traveled to ${person._loc || person.name}`);
                                                    const path = ownerPath(activeView);
                                                    if (path) navigate(path);
                                                    } catch (err) {
                                                        toast.error(err?.message || 'Failed to travel');
                                                    }
                                                }}
                                                className="self-end inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-white/[0.06] hover:bg-white/[0.12] text-3xs font-medium text-gray-200 transition-colors"
                                            >
                                                <MapPin size={9} style={{ color: 'var(--world-accent)' }} /> Meet Here
                                            </button>
                                        )}
                                    </div>
                                ))}
                            </div>
                            {/* "What's Happening" live feed */}
                            {(() => {
                                const feedThreads = (dashboard?.consequence_threads || [])
                                    .filter((t) => t && t.status !== 'resolved' && t.summary)
                                    .slice(-3)
                                    .reverse();
                                if (feedThreads.length === 0) return null;
                                return (
                                    <div className="space-y-1.5 pt-2">
                                        <div className="text-2xs font-medium uppercase tracking-wider text-gray-400 flex items-center gap-1.5 px-1">
                                            <Clock size={11} style={{ color: 'var(--world-accent)' }} /> What&apos;s Happening
                                        </div>
                                        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                                            {feedThreads.map((t, i) => (
                                                <div
                                                    key={t.id || i}
                                                    className="rounded-xl bg-white/[0.03] px-3.5 py-2.5 text-xs text-gray-200 leading-snug space-y-1"
                                                >
                                                    <div className="flex items-center gap-1.5 text-3xs uppercase tracking-wider text-gray-400">
                                                        <span
                                                            className="w-1.5 h-1.5 rounded-full shrink-0"
                                                            style={{
                                                                backgroundColor: t.status === 'escalating' ? '#fb7185' : 'var(--world-accent)',
                                                            }}
                                                        />
                                                        <span>{t.status === 'escalating' ? 'Escalating' : 'Active'}</span>
                                                        {t.location ? <span className="truncate">· {t.location}</span> : null}
                                                    </div>
                                                    <p className="text-gray-200/90 line-clamp-2">{t.summary}</p>
                                                </div>
                                            ))}
                                        </div>
                                    </div>
                                );
                            })()}
                        </div>
                    );
                })()}

                <div className="flex items-center gap-2 border-b border-white/[0.08] pb-3 overflow-x-auto snap-x snap-mandatory -mx-4 px-4 sm:mx-0 sm:px-0">
                    {TABS.map(({ id, label, icon: Icon }) => {
                        const active = activeTab === id;
                        return (
                            <button
                                key={id}
                                type="button"
                                onClick={() => setActiveTab(id)}
                                style={active ? { backgroundColor: 'var(--world-accent-soft)', color: 'var(--world-accent)', boxShadow: 'inset 0 0 0 1px var(--world-accent-border)' } : undefined}
                                className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-medium transition-colors shrink-0 ${
                                    active
                                        ? ''
                                        : 'text-gray-400 hover:text-white hover:bg-white/5'
                                }`}
                            >
                                <Icon size={15} />
                                {label}
                            </button>
                        );
                    })}
                </div>

                {/* TAB 1: ATLAS & LOCATIONS (Clean 3-Mode Panel: Grid / Travel Graph / World Map) */}
                {activeTab === 'atlas' && (
                    <WorldAtlasPanel
                        world={world}
                        cal={cal}
                        effectiveTick={effectiveTick}
                        presence={presence}
                        onScrubTick={setScrubTick}
                        locations={locations}
                        locationEdges={locationEdges}
                        selectedLocation={selectedLocation}
                        onSelectLocation={setSelectedLocId}
                        mapSrc={mapSrc}
                        generatingLocId={generatingLocId}
                        onAddLocation={() => setActiveEditor({ kind: 'location', entity: null })}
                        onEditLocation={(loc) => setActiveEditor({ kind: 'location', entity: loc })}
                        onGenerateLocationArt={handleGenerateLocationArt}
                        onOpenArtStudioFor={(focusKey) => {
                            setArtStudioFocusKey(focusKey);
                            setShowArtStudio(true);
                        }}
                        onOpenLightbox={(item) => setLightbox({ items: [item], index: 0 })}
                    />
                )}

                {/* TAB: ART & GALLERY */}
                {activeTab === 'gallery' && (
                    <WorldGalleryPanel
                        world={world}
                        dashboard={dashboard}
                        onOpenArtStudio={(focusKey) => {
                            setArtStudioFocusKey(focusKey || null);
                            setShowArtStudio(true);
                        }}
                        onOpenLightboxList={(items, index) => setLightbox({ items, index })}
                    />
                )}

                {/* TAB 2: CAST & SCHEDULES (cleanly split into Characters, Locals & Roles, Systems/Interfaces) */}
                {activeTab === 'cast' && (() => {
                    const renderEntityCard = (char) => (
                        <div
                            key={char.id}
                            className="rounded-2xl border border-white/10 bg-gray-900/60 overflow-hidden flex flex-col"
                        >
                            <div className="relative h-48 bg-gradient-to-br from-slate-800 to-purple-950/60">
                                {char.avatar_path && !failedAvatars[char.id] ? (
                                    <img
                                        src={`/api/v2/characters/${char.id}/avatar`}
                                        alt={char.name}
                                        onError={() => setFailedAvatars((prev) => ({ ...prev, [char.id]: true }))}
                                        className="w-full h-full object-cover object-top"
                                    />
                                ) : (
                                    <div className="w-full h-full flex items-center justify-center text-3xl font-bold text-white/25">
                                        {char.name.slice(0, 2).toUpperCase()}
                                    </div>
                                )}
                                <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/30 to-transparent" />
                                <div className="absolute top-3 left-3 flex items-center gap-1.5">
                                    {char.presence_kind && char.presence_kind !== 'person' && (
                                        <span className="px-2 py-0.5 rounded-full bg-gray-950/75 border border-white/15 text-2xs uppercase tracking-wider text-cyan-300">
                                            {char.presence_kind}
                                        </span>
                                    )}
                                    {char.cast_tier === 'role' && (
                                        <span className="px-2 py-0.5 rounded-full bg-amber-950/80 border border-amber-400/30 text-2xs uppercase tracking-wider text-amber-200">
                                            Local
                                        </span>
                                    )}
                                    {char.binding_scope === 'user' && (
                                        <span className="px-2 py-0.5 rounded-full bg-emerald-950/80 border border-emerald-400/35 text-2xs uppercase tracking-wider text-emerald-200">
                                            Bound to You
                                        </span>
                                    )}
                                </div>
                                <div className="absolute bottom-3 left-4 right-4">
                                    <div className="flex items-center gap-2">
                                        <h3 className="text-base font-bold text-white truncate">{char.name}</h3>
                                        {char.routine_modified && (
                                            <span className="px-1.5 py-0.5 rounded-full bg-amber-500/25 border border-amber-400/40 text-2xs font-semibold text-amber-200 shrink-0">
                                                Routine shifted
                                            </span>
                                        )}
                                    </div>
                                    {(char.current_location_name || char.default_location) && (
                                        <div className="text-2xs text-gray-300 flex items-center gap-1">
                                            <MapPin size={11} className="text-cyan-400" />{' '}
                                            {char.current_location_name || char.default_location}
                                            {char.current_activity ? ` · ${char.current_activity}` : ''}
                                        </div>
                                    )}
                                </div>
                            </div>
                            <div className="p-4 flex-1 flex flex-col justify-between gap-3">
                                <p className="text-xs text-gray-400 line-clamp-2">
                                    {char.role_function || char.summary || char.description || 'No description yet.'}
                                </p>
                                {['place', 'setting'].includes(char.presence_kind) ? (
                                    <div className="rounded-lg bg-indigo-500/10 border border-indigo-400/20 px-2.5 py-1.5 text-2xs text-indigo-200">
                                        World Narrator &amp; Setting Rules — shapes laws &amp; atmosphere
                                    </div>
                                ) : ['entity', 'interface', 'object'].includes(char.presence_kind) ? (
                                    <div className="rounded-lg bg-emerald-500/10 border border-emerald-400/20 px-2.5 py-1.5 text-2xs text-emerald-200">
                                        {char.binding_scope === 'user'
                                            ? 'Bound to Your Persona — always accessible across locations'
                                            : 'Non-living System / Artifact — tied to its location'}
                                    </div>
                                ) : char.cast_tier === 'role' ? (
                                    <div className="rounded-lg bg-amber-500/10 border border-amber-400/20 px-2.5 py-1.5 text-2xs text-amber-200">
                                        Local Role · Usually found at {char.default_location || 'assigned post'}
                                    </div>
                                ) : (
                                    <div className="space-y-1.5">
                                        <div className="text-2xs uppercase tracking-wider text-gray-500 font-semibold">
                                            Daily Routine ({(char.schedule || []).length} slots)
                                        </div>
                                        {(char.schedule || []).slice(0, 3).map((slot, i) => (
                                            <div key={i} className="text-2xs text-gray-300 flex items-center justify-between gap-2 bg-white/5 px-2.5 py-1 rounded-lg">
                                                <span className="text-cyan-300 font-medium shrink-0">{slot.phase}</span>
                                                <span className="truncate text-gray-400">{slot.location_name || slot.activity}</span>
                                            </div>
                                        ))}
                                    </div>
                                )}
                                <div className="flex items-center gap-2 pt-1">
                                    <button
                                        type="button"
                                        onClick={() => setActiveEditor({ kind: 'character', entity: char })}
                                        className="inline-flex items-center justify-center gap-1 px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/15 text-xs font-medium text-gray-200 transition-colors"
                                    >
                                        <Pencil size={12} /> Edit
                                    </button>
                                    {!['place', 'setting', 'entity', 'interface', 'object'].includes(char.presence_kind) && (
                                        <button
                                            type="button"
                                            onClick={() => openScheduleEditor(char)}
                                            className="flex-1 px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-xs font-medium text-gray-200 transition-colors"
                                        >
                                            Schedule
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        onClick={() => navigate('/chat', { state: { newChat: { worldId: world.id, characterId: char.id } } })}
                                        className="px-3 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/30 text-xs font-semibold text-cyan-200 transition-colors"
                                    >
                                        Chat
                                    </button>
                                </div>
                            </div>
                        </div>
                    );

                    return (
                    <div className="mt-6 space-y-8">
                        <div className="flex items-center justify-between gap-2 flex-wrap">
                            <h3 className="text-sm font-bold text-white flex items-center gap-2">
                                <Users size={15} className="text-cyan-400" />
                                Characters ({mainCast.length})
                            </h3>
                            <button
                                type="button"
                                onClick={() => setActiveEditor({ kind: 'character', entity: null })}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/35 text-xs font-semibold text-cyan-200 transition-colors"
                            >
                                <Plus size={13} /> Add Character
                            </button>
                        </div>
                        {mainCast.length === 0 ? (
                            <div className="rounded-2xl border border-white/10 bg-gray-900/40 p-8 text-center text-sm text-gray-400">
                                No main characters in this world yet.
                            </div>
                        ) : (
                            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                                {mainCast.map(renderEntityCard)}
                            </div>
                        )}

                        {roleFixtures.length > 0 && (
                            <div className="space-y-3">
                                <h3 className="text-sm font-bold text-amber-200 flex items-center gap-2">
                                    <MapPin size={14} className="text-amber-400" />
                                    Locals &amp; Roles ({roleFixtures.length})
                                </h3>
                                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                                    {roleFixtures.map(renderEntityCard)}
                                </div>
                            </div>
                        )}

                        {worldInterfaces.length > 0 && (
                            <div className="space-y-3">
                                <h3 className="text-sm font-bold text-emerald-200 flex items-center gap-2">
                                    <Sparkles size={14} className="text-emerald-400" />
                                    Systems, Interfaces &amp; World Rules ({worldInterfaces.length})
                                </h3>
                                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                                    {worldInterfaces.map(renderEntityCard)}
                                </div>
                            </div>
                        )}

                        {editingScheduleChar && (
                            <div className="rounded-2xl border border-cyan-500/30 bg-gray-900/95 p-5 space-y-4">
                                <div className="flex items-center justify-between gap-2 flex-wrap">
                                    <h3 className="text-sm font-bold text-white">Daily Schedule — {editingScheduleChar.name}</h3>
                                    <div className="flex items-center gap-2">
                                        <button
                                            type="button"
                                            onClick={() => {
                                                const byPhase = new Map(scheduleDraft.map((s) => [s.phase, s]));
                                                const filled = (cal.phases || []).map((p) => (
                                                    byPhase.get(p.name) || {
                                                        phase: p.name,
                                                        location_name: locations[0]?.name || '',
                                                        activity: '',
                                                    }
                                                ));
                                                setScheduleDraft(filled);
                                            }}
                                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white/[0.06] hover:bg-white/[0.1] text-gray-200 text-xs font-medium"
                                            title="Populate one slot for every calendar phase"
                                        >
                                            <Clock size={12} /> Fill All Phases
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => setScheduleDraft((prev) => [...prev, { phase: cal.phases[0]?.name || 'Morning', location_name: locations[0]?.name || '', activity: '' }])}
                                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-cyan-500/15 text-cyan-200 text-xs font-medium"
                                        >
                                            <Plus size={12} /> Add Slot
                                        </button>
                                    </div>
                                </div>
                                <div className="space-y-2">
                                    {scheduleDraft.map((slot, idx) => (
                                        <div key={idx} className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-center">
                                            <select
                                                value={slot.phase || ''}
                                                onChange={(e) => {
                                                    const next = [...scheduleDraft];
                                                    next[idx] = { ...next[idx], phase: e.target.value };
                                                    setScheduleDraft(next);
                                                }}
                                                className="sm:col-span-3 bg-gray-800 border border-white/10 rounded-lg px-2.5 py-2 text-xs text-gray-200"
                                            >
                                                {cal.phases.map((p) => (
                                                    <option key={p.name} value={p.name}>{p.name}</option>
                                                ))}
                                            </select>
                                            <select
                                                value={slot.location_name || ''}
                                                onChange={(e) => {
                                                    const next = [...scheduleDraft];
                                                    next[idx] = { ...next[idx], location_name: e.target.value };
                                                    setScheduleDraft(next);
                                                }}
                                                className="sm:col-span-4 bg-gray-800 border border-white/10 rounded-lg px-2.5 py-2 text-xs text-gray-200"
                                            >
                                                <option value="">Roaming / anywhere</option>
                                                {locations.map((l) => (
                                                    <option key={l.id} value={l.name}>{l.name}</option>
                                                ))}
                                            </select>
                                            <input
                                                type="text"
                                                value={slot.activity || ''}
                                                placeholder="What they are doing..."
                                                onChange={(e) => {
                                                    const next = [...scheduleDraft];
                                                    next[idx] = { ...next[idx], activity: e.target.value };
                                                    setScheduleDraft(next);
                                                }}
                                                className="sm:col-span-4 bg-gray-800 border border-white/10 rounded-lg px-2.5 py-2 text-xs text-gray-200"
                                            />
                                            <button
                                                type="button"
                                                onClick={() => setScheduleDraft((prev) => prev.filter((_, i) => i !== idx))}
                                                className="sm:col-span-1 p-2 text-gray-500 hover:text-red-400"
                                                aria-label="Remove schedule slot"
                                            >
                                                <Trash2 size={14} />
                                            </button>
                                        </div>
                                    ))}
                                </div>
                                <div className="flex justify-end gap-2">
                                    <button
                                        type="button"
                                        onClick={() => setEditingScheduleChar(null)}
                                        className="px-3.5 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white"
                                    >
                                        Cancel
                                    </button>
                                    <button
                                        type="button"
                                        disabled={updateCharacter.isPending}
                                        onClick={handleSaveSchedule}
                                        className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold"
                                    >
                                        <Save size={13} /> Save Schedule
                                    </button>
                                </div>
                            </div>
                        )}
                    </div>
                    );
                })()}

                {/* TAB 1: OVERVIEW, SCENARIOS & WORLD PERSONAS */}
                {activeTab === 'overview' && (
                    <WorldScenariosPersonasPanel
                        world={world}
                        dashboard={dashboard}
                        onRefresh={refetch}
                        onEditEntity={setActiveEditor}
                    />
                )}

                {/* TAB 2: CAST & RELATIONSHIPS + SCHEDULE EDITOR */}
                {activeTab === 'cast' && (
                    <div className="mt-6 space-y-6">
                        <WorldRelationshipsPanel
                            characters={characters}
                            characterEdges={characterEdges}
                            onRefresh={refetch}
                        />
                    </div>
                )}

                {/* TAB 3: WORLD TIMELINES (GIT GRAPH) */}
                {activeTab === 'timelines' && (
                    <div className="mt-6">
                        <WorldTimelineGraph worldId={world.id} worldName={world.name} />
                    </div>
                )}

                {/* TAB 5: LORE, CALENDAR & CROSSOVERS */}
                {activeTab === 'lore' && (
                    <WorldLoreCalendarPanel
                        world={world}
                        lorebooks={lorebooks}
                        crossovers={crossovers}
                        onRefresh={refetch}
                        onEditEntity={setActiveEditor}
                        refreshKey={loreRefreshKey}
                    />
                )}
            </div>
            ) : (
                <WorldPlaySurface
                    world={world}
                    dashboard={dashboard}
                    scene={scene}
                    sceneLoading={sceneQuery.isLoading}
                    sceneError={sceneQuery.error}
                    onRetryScene={sceneQuery.refetch}
                    timelineId={sceneTimelineId}
                    selectedRunTimelineId={selectedRunTimelineId}
                    viewingAnotherPath={viewingAnotherPath}
                    lastPlayedTimelineId={lastPlayedTimelineId}
                    availableTimelines={availableTimelines}
                    showOtherLives={showOtherLives}
                    onToggleOtherLives={() => setShowOtherLives((open) => !open)}
                    onSelectTimeline={selectTimeline}
                    onReturnToLastPlayed={returnToLastPlayed}
                    onPlayThisPath={() => {
                        const path = ownerPath(activeView);
                        if (path) navigate(path);
                    }}
                    onOpenLedger={(tab) => setSceneDrawerTab(tab)}
                    onNewLife={() => setEnterMode('chat')}
                />
            )}

            {isStudio && <WorldEntityDrawer
                editor={activeEditor}
                world={world}
                dashboard={dashboard}
                onClose={() => setActiveEditor(null)}
                onSaved={(savedKind) => {
                    if (savedKind === 'lore_entry') {
                        setLoreRefreshKey((k) => k + 1);
                    }
                    refetch();
                }}
            />}

            {isStudio && showRerollConfirm && (
                <div
                    className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
                    role="dialog"
                    aria-modal="true"
                    aria-label="Confirm Full World Reroll"
                >
                    <div className="w-full max-w-md rounded-2xl border border-amber-400/35 bg-gray-900 p-6 space-y-4 shadow-2xl">
                        <div className="flex items-start justify-between gap-3">
                            <div>
                                <h3 className="text-base font-bold text-white flex items-center gap-2">
                                    <RefreshCw size={16} className="text-amber-400" />
                                    Full Reroll — {world.name}
                                </h3>
                                <p className="text-xs text-gray-400 mt-1">
                                    Regenerates this world from scratch using uncapped provider output tokens:
                                </p>
                            </div>
                            <button
                                type="button"
                                aria-label="Close reroll confirmation"
                                onClick={() => setShowRerollConfirm(false)}
                                className="p-1 text-gray-400 hover:text-white"
                            >
                                <X size={16} aria-hidden="true" />
                            </button>
                        </div>
                        <ul className="text-xs text-gray-300 space-y-1.5 list-disc list-inside bg-gray-950/70 rounded-xl p-3.5 border border-white/10">
                            <li>Resolves real character names &amp; deep personality dossiers</li>
                            <li>Synthesizes a grounded World Persona (replaces generic defaults)</li>
                            <li>Rewrites World overview &amp; expands all Locations in neutral prose</li>
                            <li>Re-authors Scenarios with original titles, premises &amp; links</li>
                            <li>Generates 30–45 encyclopedia-scale Lorebook entries &amp; embeds them</li>
                        </ul>
                        <div className="flex items-center justify-end gap-2 pt-1">
                            <button
                                type="button"
                                onClick={() => setShowRerollConfirm(false)}
                                className="px-4 py-2 rounded-xl text-xs font-medium text-gray-400 hover:text-white"
                            >
                                Cancel
                            </button>
                            <button
                                type="button"
                                onClick={handleFullRerollWorld}
                                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-bold transition-colors"
                            >
                                <RefreshCw size={13} /> Confirm Full Reroll
                            </button>
                        </div>
                    </div>
                </div>
            )}

            <EnterWorldModal
                isOpen={Boolean(enterMode)}
                initialWorldId={world.id}
                initialMode={enterMode || 'chat'}
                onClose={() => setEnterMode(null)}
            />

            {isStudio && <WorldArtStudioModal
                isOpen={showArtStudio}
                onClose={() => {
                    setShowArtStudio(false);
                    setArtStudioFocusKey(null);
                }}
                world={world}
                dashboard={dashboard}
                initialFocusKey={artStudioFocusKey}
                onQueued={() => refetch()}
            />}

            {isStudio && <WorldArtLightbox
                items={lightbox.items}
                activeIndex={lightbox.index}
                onChangeIndex={(idx) => setLightbox((prev) => ({ ...prev, index: idx }))}
                onClose={() => setLightbox({ items: [], index: null })}
                onRegenerate={(focusKey) => {
                    setArtStudioFocusKey(focusKey);
                    setShowArtStudio(true);
                }}
            />}

            {isStudio && fillArtPreview && (
                <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
                    <div className="w-full max-w-md rounded-2xl border border-white/15 bg-gray-900 p-5 shadow-2xl space-y-4">
                        <div className="flex items-center gap-2 text-purple-300 font-semibold text-sm">
                            <ImageIcon size={16} />
                            <span>Fill Missing Art — {world.name}</span>
                        </div>
                        <div className="space-y-2 text-xs text-gray-300">
                            <div className="grid grid-cols-3 gap-2 text-center">
                                <div className="rounded-lg bg-white/[0.04] border border-white/10 p-2">
                                    <div className="text-lg font-bold text-white">{fillArtPreview.counts?.cover ?? 0}</div>
                                    <div className="text-2xs text-gray-400">Cover</div>
                                </div>
                                <div className="rounded-lg bg-white/[0.04] border border-white/10 p-2">
                                    <div className="text-lg font-bold text-white">{fillArtPreview.counts?.locations ?? 0}</div>
                                    <div className="text-2xs text-gray-400">Locations</div>
                                </div>
                                <div className="rounded-lg bg-white/[0.04] border border-white/10 p-2">
                                    <div className="text-lg font-bold text-white">{fillArtPreview.counts?.characters ?? 0}</div>
                                    <div className="text-2xs text-gray-400">Portraits</div>
                                </div>
                            </div>
                            {(fillArtPreview.counts?.total ?? 0) === 0 ? (
                                <p className="text-emerald-300">All cover, location, and living character art is already present!</p>
                            ) : (
                                <p className="text-gray-400">
                                    Queue up to <strong className="text-white">{Math.min(12, fillArtPreview.counts?.total ?? 0)}</strong> image generation job(s) using your active image worker.
                                    {(fillArtPreview.counts?.total ?? 0) > 12 ? ` (${fillArtPreview.counts.total} total missing; capped at 12 per click.)` : ''}
                                </p>
                            )}
                        </div>
                        <div className="flex items-center justify-end gap-2 pt-1">
                            <button
                                type="button"
                                onClick={() => setFillArtPreview(null)}
                                className="px-3 py-1.5 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-gray-300"
                            >
                                Cancel
                            </button>
                            {(fillArtPreview.counts?.total ?? 0) > 0 && (
                                <button
                                    type="button"
                                    disabled={fillingArt}
                                    onClick={handleConfirmFillMissingArt}
                                    className="px-3.5 py-1.5 rounded-xl bg-purple-500 hover:bg-purple-400 text-white text-xs font-semibold disabled:opacity-50"
                                >
                                    {fillingArt ? 'Queuing...' : `Queue ${Math.min(12, fillArtPreview.counts.total)} Job(s)`}
                                </button>
                            )}
                        </div>
                    </div>
                </div>
            )}

            {isEnrichModalOpen && isStudio && (
                <EnrichWorldModal
                    worldId={worldId}
                    characters={canonCatalog?.characters || []}
                    catalog={canonCatalog}
                    initialCharacterId={enrichCharacterId || null}
                    onClose={closeEnrichModal}
                    onApplied={handleEnrichApplied}
                />
            )}

            {sceneDrawerTab && scene && (
                <WorldLedgerDrawer
                    scene={scene}
                    view="play"
                    initialTab={sceneDrawerTab}
                    open={true}
                    onClose={() => setSceneDrawerTab(null)}
                    onOwnerChange={(result) => {
                        // Stay in the Hub unless the turn created a new owner
                        // (fork/rewind). Otherwise the scene query refreshes.
                        if (result?.chat_id && result.chat_id !== scene?.chat_id) {
                            const path = ownerPath(result);
                            if (path) navigate(path);
                        }
                    }}
                />
            )}
        </div>
    );
}
