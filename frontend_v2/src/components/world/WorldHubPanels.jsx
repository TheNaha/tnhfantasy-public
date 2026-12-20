import React, { useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    BookOpen,
    Clock,
    GitBranch,
    Heart,
    MapPin,
    MessageSquare,
    Pencil,
    Plus,
    Save,
    ShieldCheck,
    Sparkles,
    Tag,
    Trash2,
    User,
    Users,
} from 'lucide-react';
import toast from 'react-hot-toast';
import { api } from '../../api';
import { resolveScenarioArt as resolveScenarioArtShared } from '../../utils/assetUrl';
import { formatWorldClock, resolveCalendar, tickOfPhase } from '../../utils/worldClock';
import CalendarStripEditor from '../chat/CalendarStripEditor';
import { useConfirmation } from '../../store/confirmationStore';
import { QueryClientContext } from '@tanstack/react-query';
import { notifyVaultChanged } from '../../hooks/useWorldVaultResource';
import { useLorebookEntries, invalidateEntryReaders, LOREBOOK_ENTRIES_KEY } from '../../hooks/useLorebooks';
import { QueryErrorState } from '../common/QueryState';
import MacroText from '../common/MacroText';
import { buildMacroCtx } from '../../utils/macroTokens';


/**
 * Tab 1: Overview & Scenarios + World Personas
 */
export function WorldScenariosPersonasPanel({
    world,
    dashboard,
    onRefresh,
    onEditEntity,
}) {
    const navigate = useNavigate();
    const cal = resolveCalendar(world);
    const scenarios = useMemo(() => dashboard?.scenarios || [], [dashboard?.scenarios]);
    const personas = useMemo(() => dashboard?.personas || [], [dashboard?.personas]);
    const characters = useMemo(() => dashboard?.characters || [], [dashboard?.characters]);
    const locations = useMemo(() => dashboard?.locations || [], [dashboard?.locations]);
    const lorebooks = useMemo(() => dashboard?.lorebooks || [], [dashboard?.lorebooks]);

    const charById = Object.fromEntries(characters.map((c) => [c.id, c]));
    const locById = Object.fromEntries(locations.map((l) => [l.id, l]));
    const personaById = Object.fromEntries(personas.map((p) => [p.id, p]));

    const openingScenarios = [...scenarios.filter((s) => (s.scenario_kind || 'opening') === 'opening')].sort((a, b) => {
        if (Boolean(a.is_primary) !== Boolean(b.is_primary)) return a.is_primary ? -1 : 1;
        const va = typeof a.variant_index === 'number' ? a.variant_index : 9999;
        const vb = typeof b.variant_index === 'number' ? b.variant_index : 9999;
        if (va !== vb) return va - vb;
        return (a.name || '').localeCompare(b.name || '');
    });
    const transferScenarios = scenarios.filter((s) => s.scenario_kind === 'transfer');

    const { confirm } = useConfirmation();
    const queryClient = useContext(QueryClientContext);
    const [launchingId, setLaunchingId] = useState(null);
    const [showNewScenario, setShowNewScenario] = useState(false);
    const [scenDraft, setScenDraft] = useState({
        name: '',
        description: '',
        opening_message: '',
        location_id: locations[0]?.id || '',
        start_day: 1,
        start_phase: cal.phases?.[0]?.name || 'Evening',
        suggested_persona_id: personas[0]?.id || '',
        character_ids: characters.slice(0, 1).map((c) => c.id),
    });
    // F-8 (audit): mount-time defaults go stale when dashboard data arrives
    // after mount (or the world changes). Backfill only still-empty/invalid
    // fields — never clobber what the user already picked (the lorebooks
    // panel's selectedLbId effect above is the same pattern).
    useEffect(() => {
        setScenDraft((d) => {
            const patch = {};
            if (!d.location_id && locations[0]) patch.location_id = locations[0].id;
            if (!d.suggested_persona_id && personas[0]) patch.suggested_persona_id = personas[0].id;
            if ((!d.character_ids || d.character_ids.length === 0) && characters[0]) {
                patch.character_ids = characters.slice(0, 1).map((c) => c.id);
            }
            return Object.keys(patch).length ? { ...d, ...patch } : d;
        });
    }, [locations, personas, characters]);

    const [showNewPersona, setShowNewPersona] = useState(false);
    const [personaDraft, setPersonaDraft] = useState({ name: '', description: '' });
    const [saving, setSaving] = useState(false);
    // FK-13: in-flight delete guard. A ref (not state) so the guard is
    // synchronous at handler entry — state would lag a frame and a rapid
    // double-click could stack two confirm dialogs past it.
    const deletingIdsRef = useRef(new Set());
    const [_deletingTick, setDeletingTick] = useState(0);
    const markDeleting = (id, on) => {
        if (on) deletingIdsRef.current.add(id);
        else deletingIdsRef.current.delete(id);
        setDeletingTick((n) => n + 1);
    };

    const handleLaunch = async (scen, mode) => {
        setLaunchingId(`${scen.id}:${mode}`);
        try {
            const res = await api.post(`/api/v2/scenarios/${scen.id}/launch`, { mode });
            toast.success(mode === 'story' ? `Started Story from "${scen.name}"` : `Entered "${scen.name}"`);
            if (mode === 'story' && res?.story_id) navigate(`/story/${res.story_id}`);
            else if (res?.chat_id) navigate(`/chat/${res.chat_id}`);
        } catch (err) {
            toast.error(err?.message || 'Failed to launch scenario');
        } finally {
            setLaunchingId(null);
        }
    };

    const handleCreateScenario = async (e) => {
        e.preventDefault();
        if (!scenDraft.name.trim()) return toast.error('Scenario name is required');
        setSaving(true);
        try {
            await api.post('/api/v2/scenarios', {
                name: scenDraft.name.trim(),
                description: scenDraft.description.trim() || null,
                prompt_template: scenDraft.opening_message.trim() || scenDraft.description.trim() || scenDraft.name.trim(),
                opening_message: scenDraft.opening_message.trim() || null,
                world_id: world.id,
                scenario_kind: 'opening',
                character_ids: scenDraft.character_ids,
                character_id: scenDraft.character_ids[0] || null,
                location_id: scenDraft.location_id || null,
                start_day: Number(scenDraft.start_day) || 1,
                start_phase: scenDraft.start_phase || null,
                start_tick: tickOfPhase(cal, scenDraft.start_phase || undefined),
                lorebook_ids: lorebooks.map((lb) => lb.id),
                suggested_persona_id: scenDraft.suggested_persona_id || null,
            });
            toast.success('Scenario created');
            setShowNewScenario(false);
            setScenDraft((d) => ({ ...d, name: '', description: '', opening_message: '' }));
            notifyVaultChanged(queryClient);
            onRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to create scenario');
        } finally {
            setSaving(false);
        }
    };

    const handleDeleteScenario = async (scen) => {
        if (deletingIdsRef.current.has(scen.id)) return;
        markDeleting(scen.id, true);
        // F-4 (audit): icon-click deletes were immediate and irreversible.
        const ok = await confirm({
            title: 'Delete Scenario',
            message: `Delete scenario "${scen.name}"? This cannot be undone.`,
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) { markDeleting(scen.id, false); return; }
        try {
            await api.delete(`/api/v2/scenarios/${scen.id}`);
            toast.success(`Deleted "${scen.name}"`);
            notifyVaultChanged(queryClient);
            onRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to delete scenario');
        } finally {
            markDeleting(scen.id, false);
        }
    };

    const handleCreatePersona = async (e) => {
        e.preventDefault();
        if (!personaDraft.name.trim()) return toast.error('Persona name is required');
        setSaving(true);
        try {
            await api.post('/api/v2/personas', {
                name: personaDraft.name.trim(),
                description: personaDraft.description.trim() || null,
                world_id: world.id,
            });
            toast.success('World Persona created');
            setShowNewPersona(false);
            setPersonaDraft({ name: '', description: '' });
            notifyVaultChanged(queryClient);
            onRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to create persona');
        } finally {
            setSaving(false);
        }
    };

    const handleDeletePersona = async (p) => {
        if (deletingIdsRef.current.has(p.id)) return;
        markDeleting(p.id, true);
        const ok = await confirm({
            title: 'Delete Persona',
            message: `Delete persona "${p.name}"? This cannot be undone.`,
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) { markDeleting(p.id, false); return; }
        try {
            await api.delete(`/api/v2/personas/${p.id}`);
            toast.success(`Deleted persona "${p.name}"`);
            notifyVaultChanged(queryClient);
            onRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to delete persona');
        } finally {
            markDeleting(p.id, false);
        }
    };


    const renderCard = (s) => {
        const art = resolveScenarioArtShared(s, { locById, charById, worldCover: dashboard?.resolved_cover_image_path });
        const loc = s.location_id ? locById[s.location_id] : null;
        const persona = s.suggested_persona_id ? personaById[s.suggested_persona_id] : null;
        const isTransfer = s.scenario_kind === 'transfer';
        const clockText = formatWorldClock(
            cal,
            s.start_day || 1,
            s.start_tick ?? tickOfPhase(cal, s.start_phase || undefined)
        );
        return (
            <div key={s.id} className="rounded-2xl border border-white/10 bg-gray-900/70 overflow-hidden flex flex-col">
                <div className="relative h-28 bg-gradient-to-br from-slate-800 via-indigo-950/70 to-cyan-950/60">
                    {art.src && (
                        <img
                            src={art.src}
                            alt={s.name}
                            className={`w-full h-full object-cover ${art.isPortrait ? 'object-top' : 'object-center'}`}
                        />
                    )}
                    <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/45 to-transparent" />
                    <div className="absolute top-2 left-2.5">
                        <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-2xs font-semibold uppercase border backdrop-blur ${
                            isTransfer
                                ? 'bg-purple-500/25 border-purple-400/40 text-purple-200'
                                : s.is_primary
                                  ? 'bg-cyan-500/25 border-cyan-400/40 text-cyan-100'
                                  : 'bg-gray-900/75 border-white/15 text-gray-200'
                        }`}>
                            {isTransfer ? <GitBranch size={10} /> : <Sparkles size={10} />}
                            {isTransfer ? 'Transfer Checkpoint' : s.is_primary ? 'Recommended Start' : 'First Scenario'}
                        </span>
                    </div>
                    <div className="absolute top-2 right-2 flex items-center gap-1">
                        {onEditEntity && (
                            <button
                                type="button"
                                onClick={() => onEditEntity({ kind: 'scenario', entity: s })}
                                title="Edit scenario"
                                aria-label={`Edit scenario ${s.name}`}
                                className="p-1.5 rounded-lg bg-gray-950/75 text-gray-300 hover:text-cyan-300 border border-white/10"
                            >
                                <Pencil size={12} />
                            </button>
                        )}
                        <button
                            type="button"
                            onClick={() => handleDeleteScenario(s)}
                            title="Delete scenario"
                            aria-label={`Delete scenario ${s.name || ''}`}
                            className="p-1.5 rounded-lg bg-gray-950/75 text-gray-400 hover:text-red-400 border border-white/10"
                        >
                            <Trash2 size={12} />
                        </button>
                    </div>
                </div>
                <div className="p-4 flex-1 flex flex-col justify-between gap-3">
                    <div>
                        <h4 className="font-bold text-sm text-white">{s.name}</h4>
                        <p className="text-xs text-gray-400 line-clamp-2 mt-1">
                            <MacroText
                                text={String(s.handoff_summary || s.description || s.opening_message || 'Ready to launch.').replace(/\*\*([^*]+)\*\*/g, '$1').replace(/\*([^*]+)\*/g, '$1')}
                                ctx={buildMacroCtx({ user: persona?.name || 'Traveler' })}
                            />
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
                    </div>
                    <div className="flex items-center gap-2 pt-2 border-t border-white/5">
                        <button
                            type="button"
                            disabled={launchingId === `${s.id}:chat`}
                            onClick={() => handleLaunch(s, 'chat')}
                            className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-xl bg-cyan-500 hover:bg-cyan-400 text-gray-950 text-xs font-bold transition-colors disabled:opacity-50"
                        >
                            <MessageSquare size={12} /> Enter World
                        </button>
                        <button
                            type="button"
                            disabled={launchingId === `${s.id}:story`}
                            onClick={() => handleLaunch(s, 'story')}
                            title="Open as standalone Story Sandbox document"
                            aria-label={`Open ${s.name} in Story Sandbox`}
                            className="inline-flex items-center justify-center gap-1 px-2.5 py-1.5 rounded-xl bg-white/5 hover:bg-indigo-500/25 border border-white/10 hover:border-indigo-400/35 text-gray-300 hover:text-indigo-200 text-2xs font-medium transition-colors disabled:opacity-50"
                        >
                            <BookOpen size={12} />
                            <span className="hidden sm:inline">Story</span>
                        </button>
                    </div>
                </div>
            </div>
        );
    };

    return (
        <div className="mt-6 space-y-8">
            {/* First Scenarios */}
            <div className="space-y-3">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                    <h3 className="text-sm font-bold text-white flex items-center gap-2">
                        <Sparkles size={15} className="text-cyan-400" />
                        First Scenarios ({openingScenarios.length})
                    </h3>
                    <button
                        type="button"
                        onClick={() => setShowNewScenario((v) => !v)}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/30 text-xs font-semibold text-cyan-200"
                    >
                        <Plus size={13} /> New Scenario
                    </button>
                </div>

                {showNewScenario && (
                    <form onSubmit={handleCreateScenario} className="rounded-2xl border border-cyan-500/30 bg-gray-900/80 p-4 space-y-3">
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                            <input
                                type="text"
                                placeholder="Scenario title (e.g. Rooftop Confrontation)"
                                value={scenDraft.name}
                                onChange={(e) => setScenDraft((d) => ({ ...d, name: e.target.value }))}
                                className="px-3 py-2 rounded-xl bg-gray-950 border border-white/10 text-xs text-white"
                            />
                            <div className="flex gap-2">
                                <select
                                    value={scenDraft.location_id}
                                    onChange={(e) => setScenDraft((d) => ({ ...d, location_id: e.target.value }))}
                                    className="flex-1 px-3 py-2 rounded-xl bg-gray-950 border border-white/10 text-xs text-white"
                                >
                                    <option value="">Starting Location</option>
                                    {locations.map((l) => (
                                        <option key={l.id} value={l.id}>{l.name}</option>
                                    ))}
                                </select>
                                <input
                                    type="number"
                                    min={1}
                                    value={scenDraft.start_day}
                                    onChange={(e) => setScenDraft((d) => ({ ...d, start_day: Number(e.target.value) || 1 }))}
                                    className="w-16 px-2 py-2 rounded-xl bg-gray-950 border border-white/10 text-xs text-white"
                                    title={cal.day_noun}
                                />
                                <select
                                    value={scenDraft.start_phase}
                                    onChange={(e) => setScenDraft((d) => ({ ...d, start_phase: e.target.value }))}
                                    className="px-2.5 py-2 rounded-xl bg-gray-950 border border-white/10 text-xs text-white"
                                >
                                    {(cal.phases || []).map((p) => (
                                        <option key={p.name} value={p.name}>{p.name}</option>
                                    ))}
                                </select>
                            </div>
                        </div>
                        <textarea
                            rows={2}
                            placeholder="Opening message / scene greeting (supports {{user}} and {{char}})..."
                            value={scenDraft.opening_message}
                            onChange={(e) => setScenDraft((d) => ({ ...d, opening_message: e.target.value }))}
                            className="w-full px-3 py-2 rounded-xl bg-gray-950 border border-white/10 text-xs text-white"
                        />
                        <div className="flex justify-end gap-2">
                            <button type="button" onClick={() => setShowNewScenario(false)} className="px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white">
                                Cancel
                            </button>
                            <button type="submit" disabled={saving} className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-cyan-500 text-gray-950 text-xs font-bold">
                                <Save size={12} /> Save Scenario
                            </button>
                        </div>
                    </form>
                )}

                {openingScenarios.length === 0 ? (
                    <div className="rounded-2xl border border-dashed border-white/15 bg-gray-900/40 p-6 text-center text-xs text-gray-400">
                        No First Scenarios yet. Click <strong>World Studio</strong> above or <strong>+ New Scenario</strong> to create recommended starting points.
                    </div>
                ) : openingScenarios.length > 4 ? (
                    <div className="space-y-4">
                        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                            {openingScenarios.slice(0, 3).map(renderCard)}
                        </div>
                        <div className="rounded-2xl border border-white/10 bg-gray-900/50 divide-y divide-white/[0.06] overflow-hidden">
                            <div className="px-4 py-2 text-2xs uppercase tracking-wider text-gray-400 font-semibold bg-gray-950/40">
                                More starting situations ({openingScenarios.length - 3})
                            </div>
                            {openingScenarios.slice(3).map((s) => {
                                const loc = locations.find((l) => l.id === s.location_id);
                                return (
                                    <div key={s.id} className="px-4 py-2.5 flex items-center justify-between gap-3 hover:bg-white/[0.03] transition-colors">
                                        <div className="min-w-0 flex-1">
                                            <div className="text-sm font-semibold text-white truncate">{s.name}</div>
                                            <div className="text-2xs text-gray-400 truncate mt-0.5">
                                                {loc ? `${loc.name} · ` : ''}
                                                <MacroText
                                                    text={String(s.handoff_summary || s.description || s.opening_message || 'Ready to launch.').replace(/\*\*([^*]+)\*\*/g, '$1').replace(/\*([^*]+)\*/g, '$1')}
                                                    ctx={buildMacroCtx({ user: 'Traveler' })}
                                                />
                                            </div>
                                        </div>
                                        <div className="flex items-center gap-1.5 shrink-0">
                                            <button
                                                type="button"
                                                disabled={launchingId === `${s.id}:chat`}
                                                onClick={() => handleLaunch(s, 'chat')}
                                                className="px-3 py-1 rounded-lg bg-cyan-500/20 hover:bg-cyan-500 text-cyan-200 hover:text-gray-950 border border-cyan-400/30 text-2xs font-bold transition-colors disabled:opacity-50"
                                            >
                                                Enter World
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => handleDeleteScenario(s)}
                                                aria-label={`Delete scenario ${s.name || ''}`}
                                                className="p-1.5 rounded-lg text-gray-500 hover:text-red-400 transition-colors"
                                            >
                                                <Trash2 size={12} />
                                            </button>
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    </div>
                ) : (
                    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                        {openingScenarios.map(renderCard)}
                    </div>
                )}
            </div>

            {/* Transfer / Timeline Scenarios */}
            {transferScenarios.length > 0 && (
                <div className="space-y-3">
                    <h3 className="text-sm font-bold text-white flex items-center gap-2">
                        <GitBranch size={15} className="text-purple-400" />
                        Timeline Checkpoints & Transfers ({transferScenarios.length})
                    </h3>
                    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                        {transferScenarios.map(renderCard)}
                    </div>
                </div>
            )}

            {/* World Personas */}
            <div className="space-y-3">
                <div className="flex items-center justify-between gap-2">
                    <h3 className="text-sm font-bold text-white flex items-center gap-2">
                        <User size={15} className="text-amber-400" />
                        World Personas ({personas.length})
                    </h3>
                    <button
                        type="button"
                        onClick={() => setShowNewPersona((v) => !v)}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-amber-500/15 hover:bg-amber-500/25 border border-amber-400/30 text-xs font-semibold text-amber-200"
                    >
                        <Plus size={13} /> Add World Persona
                    </button>
                </div>

                {showNewPersona && (
                    <form onSubmit={handleCreatePersona} className="rounded-2xl border border-amber-500/30 bg-gray-900/80 p-4 space-y-3">
                        <input
                            type="text"
                            placeholder="Persona name (e.g. The New Transfer Student)"
                            value={personaDraft.name}
                            onChange={(e) => setPersonaDraft((d) => ({ ...d, name: e.target.value }))}
                            className="w-full px-3 py-2 rounded-xl bg-gray-950 border border-white/10 text-xs text-white"
                        />
                        <textarea
                            rows={2}
                            placeholder="Persona role, appearance, background in this world..."
                            value={personaDraft.description}
                            onChange={(e) => setPersonaDraft((d) => ({ ...d, description: e.target.value }))}
                            className="w-full px-3 py-2 rounded-xl bg-gray-950 border border-white/10 text-xs text-white"
                        />
                        <div className="flex justify-end gap-2">
                            <button type="button" onClick={() => setShowNewPersona(false)} className="px-3 py-1.5 rounded-lg text-xs text-gray-400 hover:text-white">
                                Cancel
                            </button>
                            <button type="submit" disabled={saving} className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-amber-500 text-gray-950 text-xs font-bold">
                                <Save size={12} /> Save Persona
                            </button>
                        </div>
                    </form>
                )}

                {personas.length === 0 ? (
                    <div className="rounded-2xl border border-dashed border-white/15 bg-gray-900/40 p-5 text-xs text-gray-400">
                        No world-native Personas yet — click <strong>World Studio</strong> to auto-synthesize one, or add one here (Global Personas also work in any world).
                    </div>
                ) : (
                    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                        {personas.map((p) => (
                            <div key={p.id} className="rounded-xl border border-white/10 bg-gray-900/60 p-4 flex items-start justify-between gap-3">
                                <div className="min-w-0">
                                    <div className="font-semibold text-sm text-amber-200">{p.name}</div>
                                    <p className="text-xs text-gray-400 mt-1 line-clamp-3">{p.description || 'World protagonist persona.'}</p>
                                </div>
                                <div className="flex items-center gap-1 shrink-0">
                                    {onEditEntity && (
                                        <button
                                            type="button"
                                            onClick={() => onEditEntity({ kind: 'persona', entity: p })}
                                            className="p-1.5 rounded-lg text-gray-400 hover:text-amber-300 hover:bg-white/5"
                                            title="Edit persona"
                                            aria-label={`Edit persona ${p.name}`}
                                        >
                                            <Pencil size={13} />
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        onClick={() => handleDeletePersona(p)}
                                        className="p-1.5 rounded-lg text-gray-500 hover:text-red-400 hover:bg-white/5"
                                        title="Delete persona"
                                        aria-label={`Delete persona ${p.name || ''}`}
                                    >
                                        <Trash2 size={13} />
                                    </button>
                                </div>
                            </div>
                        ))}
                    </div>
                )}
            </div>
        </div>
    );
}

/**
 * Tab 5: Interactive Lorebooks & Entries (Always-On vs Triggered) + Calendar Editor + Crossovers
 */
export function WorldLoreCalendarPanel({
    world,
    lorebooks = [],
    crossovers = [],
    onRefresh,
    onEditEntity,
    refreshKey = 0,
}) {
    const { confirm } = useConfirmation();
    const queryClient = useContext(QueryClientContext);
    const [selectedLbId, setSelectedLbId] = useState(lorebooks[0]?.id || null);
    // Canonical entries query (was a raw-effect fetch into useState with
    // errors swallowed to "empty lorebook" — FK-6).
    const entriesQuery = useLorebookEntries(selectedLbId);
    const entries = Array.isArray(entriesQuery.data) ? entriesQuery.data : [];
    const loadingEntries = entriesQuery.isLoading;
    const entriesError = entriesQuery.error;
    // FK-6 follow-up: await the entries refetch so the list never shows a
    // just-deleted entry (re-clickable) or misses a just-added one between
    // mutation response and refetch completion.
    const refreshEntries = async () => {
        invalidateEntryReaders(queryClient, selectedLbId);
        await queryClient.refetchQueries({ queryKey: LOREBOOK_ENTRIES_KEY(selectedLbId), type: 'active' });
    };
    const [newEntry, setNewEntry] = useState({ content: '', keysText: '', always_on: false });
    const [addingEntry, setAddingEntry] = useState(false);
    const [calDraft, setCalDraft] = useState(() => resolveCalendar(world));
    const [savingCal, setSavingCal] = useState(false);

    useEffect(() => {
        if (!selectedLbId && lorebooks.length > 0) {
            setSelectedLbId(lorebooks[0].id);
        }
    }, [lorebooks, selectedLbId]);

    useEffect(() => {
        setCalDraft(resolveCalendar(world));
    }, [world]);

    // Drawer edits reach this list via the hub's refreshKey bump.
    useEffect(() => {
        if (refreshKey) entriesQuery.refetch();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [refreshKey]);

    const handleAddEntry = async (e) => {
        e.preventDefault();
        if (!selectedLbId || !newEntry.content.trim() || addingEntry) return;
        const keys = newEntry.keysText
            .split(',')
            .map((k) => k.trim())
            .filter(Boolean);
        setAddingEntry(true);
        try {
            await api.post(`/api/v2/lorebooks/${selectedLbId}/entries`, {
                content: newEntry.content.trim(),
                keys,
                always_on: newEntry.always_on,
                enabled: true,
            });
            setNewEntry({ content: '', keysText: '', always_on: false });
            toast.success('Lore entry added');
            await refreshEntries();
            notifyVaultChanged(queryClient);
        } catch (err) {
            toast.error(err?.message || 'Failed to add lore entry');
        } finally {
            setAddingEntry(false);
        }
    };

    const handleToggleAlwaysOn = async (entry) => {
        try {
            const updated = await api.put(`/api/v2/lorebooks/${selectedLbId}/entries/${entry.id}`, {
                always_on: !entry.always_on,
            });
            toast.success(updated.always_on ? 'Marked as Core World Rule (Always-On)' : 'Set to Triggered Reference Lore');
            await refreshEntries();
            notifyVaultChanged(queryClient);
        } catch (err) {
            toast.error(err?.message || 'Failed to update entry');
        }
    };

    const handleDeleteEntry = async (entry) => {
        const ok = await confirm({
            title: 'Delete Lore Entry',
            message: 'Delete this lorebook entry? This cannot be undone.',
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) return;
        try {
            await api.delete(`/api/v2/lorebooks/${selectedLbId}/entries/${entry.id}`);
            toast.success('Lore entry deleted');
            await refreshEntries();
            notifyVaultChanged(queryClient);
        } catch (err) {
            toast.error(err?.message || 'Failed to delete entry');
        }
    };

    const handleSaveCalendar = async () => {
        setSavingCal(true);
        try {
            await api.put(`/api/v2/worlds/${world.id}`, { calendar: calDraft });
            toast.success('World calendar saved');
            notifyVaultChanged(queryClient);
            onRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to save calendar');
        } finally {
            setSavingCal(false);
        }
    };

    return (
        <div className="mt-6 space-y-6">
            {/* Lorebooks & Entry Editor */}
            <div className="rounded-2xl border border-white/10 bg-gray-900/60 p-5 space-y-4">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                    <h3 className="text-sm font-bold text-white flex items-center gap-2">
                        <BookOpen size={15} className="text-emerald-400" />
                        World Lorebooks ({lorebooks.length})
                    </h3>
                    <div className="flex items-center gap-2 flex-wrap">
                        <span className="px-2.5 py-0.5 rounded-full bg-emerald-500/10 border border-emerald-400/25 text-2xs font-medium text-emerald-200">
                            Canon · Day 0
                        </span>
                        {lorebooks.length > 0 && (
                            <div className="flex gap-1.5 flex-wrap">
                                {lorebooks.map((lb) => (
                                    <button
                                        key={lb.id}
                                        type="button"
                                        onClick={() => setSelectedLbId(lb.id)}
                                        className={`px-3 py-1 rounded-lg text-xs font-medium transition-colors ${
                                            selectedLbId === lb.id
                                                ? 'bg-emerald-500/20 text-emerald-200 border border-emerald-400/40'
                                                : 'bg-white/5 text-gray-400 hover:text-white border border-white/10'
                                        }`}
                                    >
                                        {lb.name}
                                    </button>
                                ))}
                            </div>
                        )}
                    </div>
                </div>

                {selectedLbId ? (
                    <>
                        <form onSubmit={handleAddEntry} className="rounded-xl bg-gray-950/70 border border-white/10 p-3.5 space-y-2.5">
                            <textarea
                                rows={2}
                                placeholder="Add a world rule or reference fact..."
                                value={newEntry.content}
                                onChange={(e) => setNewEntry((d) => ({ ...d, content: e.target.value }))}
                                className="w-full px-3 py-2 rounded-lg bg-gray-900 border border-white/10 text-xs text-white"
                            />
                            <div className="flex items-center justify-between gap-3 flex-wrap">
                                <input
                                    type="text"
                                    placeholder="Trigger keywords (comma-separated, e.g. chess, tournament)"
                                    value={newEntry.keysText}
                                    onChange={(e) => setNewEntry((d) => ({ ...d, keysText: e.target.value }))}
                                    className="flex-1 min-w-[220px] px-3 py-1.5 rounded-lg bg-gray-900 border border-white/10 text-xs text-white"
                                />
                                <label className="inline-flex items-center gap-2 text-xs text-gray-300 cursor-pointer">
                                    <input
                                        type="checkbox"
                                        checked={newEntry.always_on}
                                        onChange={(e) => setNewEntry((d) => ({ ...d, always_on: e.target.checked }))}
                                        className="rounded border-white/20 bg-gray-900 text-cyan-500"
                                    />
                                    Core World Rule (Always-On)
                                </label>
                                <button type="submit" className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-emerald-500 text-gray-950 text-xs font-bold">
                                    <Plus size={12} /> Add Entry
                                </button>
                            </div>
                        </form>

                        {loadingEntries ? (
                            <p className="text-xs text-gray-500">Loading lore entries...</p>
                        ) : entriesError ? (
                            <QueryErrorState noun="lore entries" error={entriesError} onRetry={() => entriesQuery.refetch()} className="!p-3" />
                        ) : entries.length === 0 ? (
                            <p className="text-xs text-gray-500">No entries in this lorebook yet.</p>
                        ) : (
                            <div className="space-y-2 max-h-[380px] overflow-y-auto pr-1 custom-scrollbar">
                                {entries.map((entry) => {
                                    const isAlways = Boolean(entry.always_on) || !(entry.keys || []).length;
                                    return (
                                        <div key={entry.id} className="p-3 rounded-xl bg-white/5 border border-white/10 flex items-start justify-between gap-3">
                                            <div className="space-y-1.5 min-w-0">
                                                <div className="flex items-center gap-1.5 flex-wrap">
                                                    <button
                                                        type="button"
                                                        onClick={() => handleToggleAlwaysOn(entry)}
                                                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-2xs font-semibold border transition-colors ${
                                                            isAlways
                                                                ? 'bg-cyan-500/20 border-cyan-400/40 text-cyan-200'
                                                                : 'bg-gray-800 border-white/15 text-gray-300 hover:border-cyan-400/40'
                                                        }`}
                                                        title="Click to toggle Always-On Core Rule vs Triggered Reference Lore"
                                                    >
                                                        {isAlways ? <ShieldCheck size={10} /> : <Tag size={10} />}
                                                        {isAlways ? 'Core Rule (Always-On)' : 'Triggered Lore'}
                                                    </button>
                                                    {(entry.keys || []).map((k) => (
                                                        <span key={k} className="px-1.5 py-0.5 rounded bg-gray-900 text-2xs text-gray-400 border border-white/10">
                                                            {k}
                                                        </span>
                                                    ))}
                                                </div>
                                                <p className="text-xs text-gray-200 whitespace-pre-wrap">{entry.content}</p>
                                            </div>
                                            <div className="flex items-center gap-1 shrink-0">
                                                {onEditEntity && (
                                                    <button
                                                        type="button"
                                                        onClick={() => onEditEntity({ kind: 'lore_entry', entity: entry, lorebookId: selectedLbId })}
                                                        className="p-1.5 rounded-lg text-gray-400 hover:text-cyan-300 hover:bg-white/5"
                                                        title="Edit lore entry"
                                                        aria-label="Edit lore entry"
                                                    >
                                                        <Pencil size={13} />
                                                    </button>
                                                )}
                                                <button
                                                    type="button"
                                                    onClick={() => handleDeleteEntry(entry)}
                                                    className="p-1.5 rounded-lg text-gray-500 hover:text-red-400 hover:bg-white/5"
                                                    title="Delete lore entry"
                                                    aria-label={`Delete lore entry: ${(entry.content || '').slice(0, 40)}`}
                                                >
                                                    <Trash2 size={13} />
                                                </button>
                                            </div>
                                        </div>
                                    );
                                })}
                            </div>
                        )}
                    </>
                ) : (
                    <p className="text-xs text-gray-500">No lorebooks attached to this world yet.</p>
                )}
            </div>

            {/* Custom World Calendar Editor + Crossovers */}
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
                <div className="lg:col-span-2 rounded-2xl border border-white/10 bg-gray-900/60 p-5 space-y-4">
                    <div className="flex items-center justify-between">
                        <h3 className="text-sm font-bold text-white flex items-center gap-2">
                            <Clock size={15} className="text-cyan-400" />
                            Custom World Calendar
                        </h3>
                        <button
                            type="button"
                            disabled={savingCal}
                            onClick={handleSaveCalendar}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-cyan-500 hover:bg-cyan-400 text-gray-950 text-xs font-bold disabled:opacity-50"
                        >
                            <Save size={12} /> {savingCal ? 'Saving...' : 'Save Calendar'}
                        </button>
                    </div>
                    <CalendarStripEditor value={calDraft} onChange={setCalDraft} />
                </div>

                <div className="rounded-2xl border border-white/10 bg-gray-900/60 p-5 space-y-3">
                    <h3 className="text-sm font-bold text-white">Active Crossovers ({crossovers.length})</h3>
                    {crossovers.length === 0 ? (
                        <p className="text-xs text-gray-500">No crossover bridges linked to this world.</p>
                    ) : (
                        <div className="space-y-2">
                            {crossovers.map((co) => (
                                <div key={co.id} className="text-xs text-gray-200 bg-purple-500/10 border border-purple-500/20 rounded-xl px-3 py-2.5">
                                    <div className="font-semibold text-purple-200">
                                        {co.direction === 'outgoing' ? '→ ' : '← '}
                                        {co.other_world_name || 'Connected World'}
                                    </div>
                                    {co.label && <div className="text-2xs text-gray-400 mt-0.5">{co.label}</div>}
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
}

/**
 * Embedded Character Relationships panel for the Cast & Relationships tab
 */
export function WorldRelationshipsPanel({ characters = [], characterEdges = [], onRefresh }) {
    const { confirm } = useConfirmation();
    const queryClient = useContext(QueryClientContext);
    const charById = Object.fromEntries(characters.map((c) => [c.id, c]));
    const [sourceId, setSourceId] = useState(characters[0]?.id || '');
    const [targetId, setTargetId] = useState(characters[1]?.id || '');
    // F-8 (audit): backfill source/target once characters arrive; keep any
    // user pick that still exists in the list.
    useEffect(() => {
        if (!sourceId && characters[0]) setSourceId(characters[0].id);
        else if (sourceId && !characters.some((c) => c.id === sourceId) && characters[0]) setSourceId(characters[0].id);
    }, [characters, sourceId]);
    useEffect(() => {
        if (!targetId && characters[1]) setTargetId(characters[1].id);
        else if (targetId && !characters.some((c) => c.id === targetId) && characters[1]) setTargetId(characters[1].id);
    }, [characters, targetId]);
    const [label, setLabel] = useState('');

    const [addingRel, setAddingRel] = useState(false);

    const handleAdd = async (e) => {
        e.preventDefault();
        if (addingRel) return;
        if (!sourceId || !targetId || sourceId === targetId) {
            return toast.error('Pick two different characters');
        }
        setAddingRel(true);
        try {
            await api.post('/api/v2/world-vault/graph-edges', {
                source_entity_type: 'character',
                source_entity_id: sourceId,
                target_entity_type: 'character',
                target_entity_id: targetId,
                relation_type: 'relationship',
                label: label.trim() || 'connected',
            });
            setLabel('');
            toast.success('Relationship added');
            notifyVaultChanged(queryClient);
            onRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to add relationship');
        } finally {
            setAddingRel(false);
        }
    };

    const handleDelete = async (edgeId) => {
        const ok = await confirm({
            title: 'Delete Relationship',
            message: 'Remove this character relationship?',
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) return;
        try {
            await api.delete(`/api/v2/world-vault/graph-edges/${edgeId}`);
            toast.success('Relationship removed');
            notifyVaultChanged(queryClient);
            onRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to remove relationship');
        }
    };

    return (
        <div className="rounded-2xl border border-white/10 bg-gray-900/60 p-5 space-y-4">
            <h3 className="text-sm font-bold text-white flex items-center gap-2">
                <Heart size={15} className="text-rose-400" />
                Cast Relationships ({characterEdges.length})
            </h3>
            {characters.length >= 2 && (
                <form onSubmit={handleAdd} className="flex flex-wrap gap-2 items-center">
                    <select value={sourceId} onChange={(e) => setSourceId(e.target.value)} className="px-2.5 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white">
                        {characters.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                    <span className="text-xs text-gray-500">→</span>
                    <select value={targetId} onChange={(e) => setTargetId(e.target.value)} className="px-2.5 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white">
                        {characters.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                    <input
                        type="text"
                        placeholder="Relation (e.g. rivals, siblings, allies)"
                        value={label}
                        onChange={(e) => setLabel(e.target.value)}
                        className="flex-1 min-w-[160px] px-3 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                    />
                    <button type="submit" className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-rose-500/20 hover:bg-rose-500/30 border border-rose-400/30 text-xs font-semibold text-rose-200">
                        <Plus size={12} /> Link
                    </button>
                </form>
            )}
            {characterEdges.length === 0 ? (
                <p className="text-xs text-gray-500 flex items-center gap-1.5">
                    <Users size={13} /> No character relationships defined yet.
                </p>
            ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                    {characterEdges.map((edge) => (
                        <div key={edge.id} className="flex items-center justify-between gap-2 px-3 py-2 rounded-xl bg-white/5 border border-white/10 text-xs">
                            <div className="text-gray-200 truncate">
                                <span className="font-semibold text-white">{charById[edge.source_character_id]?.name || 'Character'}</span>
                                <span className="mx-2 text-rose-300">— {edge.label || edge.relation_type} →</span>
                                <span className="font-semibold text-white">{charById[edge.target_character_id]?.name || 'Character'}</span>
                            </div>
                            <button type="button" aria-label={`Delete relationship ${edge.label || edge.relation_type || ''}`} onClick={() => handleDelete(edge.id)} className="p-1 text-gray-500 hover:text-red-400">
                                <Trash2 size={12} aria-hidden="true" />
                            </button>
                        </div>
                    ))}
                </div>
            )}
        </div>
    );
}
