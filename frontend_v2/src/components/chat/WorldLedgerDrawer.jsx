import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import clsx from 'clsx';
import toast from 'react-hot-toast';
import {
    Activity,
    BookOpen,
    Briefcase,
    Clock,
    Compass,
    Dices,
    Flame,
    Heart,
    Loader2,
    MapPin,
    Shield,
    Sparkles,
    Terminal,
    User,
    Users,
} from 'lucide-react';
import { api } from '../../api';
import { useWorldDashboard, useWorldPresence } from '../../hooks/useWorlds';
import DiscoveredNpcsCard from './DiscoveredNpcsCard';
import MacroText from '../common/MacroText';
import { buildMacroCtx } from '../../utils/macroTokens';
import { formatWorldClock, resolveCalendar } from '../../utils/worldClock';

const LENS_META = [
    {
        id: 'dating_affinity',
        label: 'Dating & Affinity',
        icon: Heart,
        accent: 'pink',
        desc: 'Tracks emotional dynamics, closeness, trust, and romantic subtext.',
    },
    {
        id: 'ttrpg_mechanics',
        label: 'TTRPG & Skills',
        icon: Shield,
        accent: 'amber',
        desc: 'Emphasizes ranks, skills, danger, scene tension, and skill checks.',
    },
    {
        id: 'interface_sandbox',
        label: 'Interface / Sandbox',
        icon: Terminal,
        accent: 'emerald',
        desc: 'Tracks bound artifact rules, command outputs, and reality-altering state.',
    },
];

/**
 * Clean, diegetic Living World Ledger drawer:
 *   - Consequence Threads & Rumors
 *   - Quick World Pulse (Wait / Rest / Next Phase)
 *   - Local Role Fixtures & Ephemeral Scene Extras
 *   - Persona + Per-World Role + Inventory + Bound Interfaces
 *   - Per-World Simulation Lenses (toggleable live)
 */
function formatDeadlineBadge(thread, curDay, curTick, ticksPerDay) {
    if (typeof thread?.due_day !== 'number') return null;
    const dueTick = typeof thread.due_tick === 'number' ? thread.due_tick : 0;
    const tpd = Math.max(1, ticksPerDay || 1440);
    const delta = (thread.due_day * tpd + dueTick) - ((curDay || 1) * tpd + (typeof curTick === 'number' ? curTick : 0));
    if (delta <= 0) {
        return { label: thread.deadline_label ? `OVERDUE · ${thread.deadline_label}` : 'OVERDUE', overdue: true };
    }
    const hrs = Math.floor(delta / 60);
    const mins = delta % 60;
    const span = hrs > 0 ? `${hrs}h ${mins}m` : `${mins}m`;
    return { label: thread.deadline_label ? `Due in ${span} · ${thread.deadline_label}` : `Due in ${span}`, overdue: false };
}

export default function WorldLedgerDrawer({
    activeChat,
    activeWorld,
    linkedCharacter,
    onRefreshRun,
    onUpdateChat,
    onOpenBookView,
    onSwitchToWriteMode,
    hideSubTabs = false,
}) {
    const navigate = useNavigate();
    const [subTab, setSubTab] = useState('world'); // 'world' | 'persona' | 'lenses'
    const [pulsing, setPulsing] = useState(false);
    const [pulseReason, setPulseReason] = useState('');
    const [roleDraft, setRoleDraft] = useState(activeChat?.world_role || '');
    const [savingRole, setSavingRole] = useState(false);
    const [togglingLens, setTogglingLens] = useState(null);
    const [handingOff, setHandingOff] = useState(false);
    const [lastCheck, setLastCheck] = useState(null);
    const [excludedCompanions, setExcludedCompanions] = useState(() => new Set());

    const worldId = activeChat?.world_id || activeWorld?.id || null;
    const timelineId = activeChat?.timeline_id || null;
    const { data: dashboard, refetch: refetchDashboard } = useWorldDashboard(worldId, timelineId || 'latest');
    const [consolidating, setConsolidating] = useState(false);

    const snap = activeChat?.state_snapshot || {};
    const clock = snap.world_clock || {};
    const cal = resolveCalendar(dashboard?.world || activeWorld);
    const { data: livePresence } = useWorldPresence(
        worldId,
        typeof clock.tick === 'number' ? clock.tick : null,
        timelineId || null,
    );
    const formattedClock = formatWorldClock(
        cal,
        clock.day || 1,
        typeof clock.tick === 'number' ? clock.tick : null,
        clock.time_of_day || activeChat?.story_time || ''
    );
    const macroCtx = buildMacroCtx({
        char: linkedCharacter?.name || activeChat?.character_name || '',
        user: activeChat?.persona_name || 'Traveler',
    });

    const threads = Array.isArray(snap.consequence_threads) ? snap.consequence_threads : [];
    const activeThreads = threads.filter((t) => t?.status !== 'resolved');
    const sceneExtras = Array.isArray(snap.scene_extras) ? snap.scene_extras : [];
    const discoveredNpcs = Array.isArray(snap.discovered_npcs) ? snap.discovered_npcs : [];
    const inventory = Array.isArray(snap.inventory) ? snap.inventory : [];
    const relationships = Array.isArray(snap.relationships) ? snap.relationships : [];
    const userSkills = Array.isArray(snap.user_skills) ? snap.user_skills : [];
    const lensState = snap.lens_state || {};

    const dashboardChars = dashboard?.characters || [];
    const curLocName = (activeChat?.story_location || clock.location || '').trim().toLowerCase();
    const roleFixturesHere = dashboardChars.filter(
        (c) =>
            c.cast_tier === 'role' &&
            (!curLocName || (c.current_location_name || c.default_location || '').trim().toLowerCase() === curLocName)
    );
    const boundInterfaces = dashboardChars.filter(
        (c) =>
            ['entity', 'interface', 'object'].includes(c.presence_kind) &&
            c.binding_scope === 'user'
    );

    const effectiveLenses = dashboard?.effective_simulation_lenses || activeWorld?.simulation_lenses || ['dating_affinity'];

    const handleWorldPulse = async ({ minutes = 60, targetPhase = null, label = 'Time passes' }) => {
        if (!timelineId || pulsing) return;
        setPulsing(true);
        try {
            const res = await api.post(`/api/v2/timelines/${timelineId}/pulse`, {
                minutes_elapsed: minutes,
                target_phase: targetPhase,
                reason: pulseReason.trim() || label,
                use_llm: true,
            });
            const evCount = Array.isArray(res?.triggered_events) ? res.triggered_events.length : 0;
            const rumCount = Array.isArray(res?.rumor_spreads) ? res.rumor_spreads.length : 0;
            const extrasNote = [
                evCount > 0 ? `${evCount} event${evCount === 1 ? '' : 's'}` : '',
                rumCount > 0 ? `${rumCount} rumor${rumCount === 1 ? '' : 's'} spread` : '',
            ].filter(Boolean).join(' · ');
            toast.success(`${res?.clock?.formatted || label}${extrasNote ? ` · ${extrasNote}` : ''}`);
            setPulseReason('');
            onRefreshRun?.();
            refetchDashboard?.();
        } catch (err) {
            toast.error(err?.message || 'World Pulse failed');
        } finally {
            setPulsing(false);
        }
    };

    const handleSaveWorldRole = async () => {
        if (!activeChat?.id || savingRole) return;
        setSavingRole(true);
        try {
            await onUpdateChat?.({ world_role: roleDraft.trim() || null });
            toast.success('Updated your role in this world');
        } catch (err) {
            toast.error(err?.message || 'Failed to save role');
        } finally {
            setSavingRole(false);
        }
    };

    const handleContinueAsStory = async () => {
        if (!timelineId || handingOff) return;
        setHandingOff(true);
        try {
            const res = await api.post(`/api/v2/timelines/${timelineId}/open-story`, {});
            const storyId = res?.story_id;
            const chapterId = res?.chapter_id;
            if (!storyId) throw new Error('Could not open Narrative Story mode on this timeline');
            toast.success(res?.created ? 'Opened Narrative Story mode on this shared timeline' : 'Switched to Narrative Story mode');
            navigate(chapterId ? `/story/${storyId}/chapter/${chapterId}` : `/story/${storyId}`);
        } catch (err) {
            toast.error(err?.message || 'Story mode switch failed');
        } finally {
            setHandingOff(false);
        }
    };

    const handleQuickRoll = () => {
        const d1 = 1 + Math.floor(Math.random() * 6);
        const d2 = 1 + Math.floor(Math.random() * 6);
        const skillBonus = Math.min(3, Math.floor(userSkills.length / 2));
        const total = d1 + d2 + skillBonus;
        const target = 6 + Math.max(1, Math.round(Number(snap.scene_tension) || 2));
        const outcome = total >= target + 2 ? 'Strong Success' : total >= target ? 'Success' : total >= target - 2 ? 'Mixed / Cost' : 'Setback';
        setLastCheck({ d1, d2, skillBonus, total, target, outcome });
    };

    const handleToggleLens = async (lensId) => {
        if (!worldId || togglingLens) return;
        setTogglingLens(lensId);
        try {
            const current = new Set(effectiveLenses);
            if (current.has(lensId)) {
                if (current.size <= 1) {
                    toast('Keep at least one active lens for this world');
                    setTogglingLens(null);
                    return;
                }
                current.delete(lensId);
            } else {
                current.add(lensId);
            }
            await api.put(`/api/v2/worlds/${worldId}`, {
                simulation_lenses: Array.from(current),
            });
            refetchDashboard?.();
            onRefreshRun?.();
            toast.success('Updated play style for this world');
        } catch (err) {
            toast.error(err?.message || 'Failed to update play style');
        } finally {
            setTogglingLens(null);
        }
    };

    return (
        <div className="p-3.5 space-y-3.5">
            {/* Compact Sub-tabs (hidden inside the flattened 4-tab Atelier Inspector) */}
            {!hideSubTabs && (
                <div className="grid grid-cols-3 gap-1 p-1 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)]">
                    {[
                        { id: 'world', label: 'World', icon: Compass },
                        { id: 'persona', label: 'You', icon: User },
                        { id: 'lenses', label: 'Play Style', icon: Sparkles },
                    ].map(({ id, label, icon: Icon }) => (
                        <button
                            key={id}
                            type="button"
                            data-testid={`ledger-tab-${id}`}
                            onClick={() => setSubTab(id)}
                            className={clsx(
                                'no-touch-padding flex items-center justify-center gap-1.5 py-1.5 rounded-lg text-xs font-medium transition-all cursor-pointer',
                                subTab === id
                                    ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-text)] border border-[var(--atelier-accent)]/35'
                                    : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text-secondary)] border border-transparent'
                            )}
                        >
                            <Icon size={12} />
                            <span>{label}</span>
                        </button>
                    ))}
                </div>
            )}

            {(hideSubTabs || subTab === 'world') && (
                <div className="space-y-3.5">
                    {/* Clock & World Pulse Controls */}
                    <div className="rounded-2xl border border-[var(--atelier-border)] bg-[var(--atelier-sunken)] p-3 space-y-2.5">
                        <div className="space-y-1">
                            <span className="text-2xs font-semibold uppercase tracking-[0.14em] text-[var(--atelier-accent)] flex items-center gap-1.5 whitespace-nowrap">
                                <Clock size={12} className="shrink-0" /> Living World Clock
                            </span>
                            <div className="text-xs font-semibold text-[var(--atelier-text)] leading-snug">{formattedClock}</div>
                        </div>
                        {activeChat?.story_location && (
                            <div className="text-xs text-gray-300 flex items-center gap-1.5">
                                <MapPin size={12} className="text-amber-300 shrink-0" />
                                <span className="truncate">{activeChat.story_location}</span>
                            </div>
                        )}
                        <input
                            type="text"
                            value={pulseReason}
                            onChange={(e) => setPulseReason(e.target.value)}
                            placeholder="Optional: why time passes (e.g. Resting at inn)..."
                            className="w-full rounded-lg bg-black/40 border border-white/10 px-2.5 py-1.5 text-xs text-gray-200 placeholder:text-gray-500 focus:outline-none focus:border-cyan-400/50"
                        />
                        <div className="grid grid-cols-3 gap-1.5">
                            <button
                                type="button"
                                data-testid="world-pulse-wait-30"
                                disabled={!timelineId || pulsing}
                                onClick={() => handleWorldPulse({ minutes: 30, label: 'Waiting briefly' })}
                                className="px-2 py-1.5 rounded-lg bg-white/5 hover:bg-cyan-500/20 border border-white/10 hover:border-cyan-400/35 text-2xs font-medium text-gray-200 transition-colors disabled:opacity-50"
                            >
                                {pulsing ? <Loader2 size={11} className="animate-spin mx-auto" /> : '+30m Wait'}
                            </button>
                            <button
                                type="button"
                                disabled={!timelineId || pulsing}
                                onClick={() => handleWorldPulse({ minutes: 120, label: 'Resting for a couple hours' })}
                                className="px-2 py-1.5 rounded-lg bg-white/5 hover:bg-cyan-500/20 border border-white/10 hover:border-cyan-400/35 text-2xs font-medium text-gray-200 transition-colors disabled:opacity-50"
                            >
                                +2h Rest
                            </button>
                            <button
                                type="button"
                                disabled={!timelineId || pulsing}
                                onClick={() => handleWorldPulse({ minutes: 240, label: 'Advancing to the next phase' })}
                                className="px-2 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/35 text-2xs font-semibold text-cyan-100 transition-colors disabled:opacity-50"
                            >
                                Pass Time
                            </button>
                        </div>
                        {timelineId && (onOpenBookView || onSwitchToWriteMode) ? (
                            <div className="grid grid-cols-2 gap-1.5">
                                {onSwitchToWriteMode && (
                                    <button
                                        type="button"
                                        data-testid="ledger-write-mode-btn"
                                        onClick={onSwitchToWriteMode}
                                        className="inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-[var(--atelier-accent-soft)] border border-[color-mix(in_oklch,var(--atelier-accent)_35%,transparent)] text-2xs font-semibold text-[var(--atelier-accent)] hover:brightness-110 transition-all cursor-pointer"
                                    >
                                        <BookOpen size={11} />
                                        <span>Write Mode</span>
                                    </button>
                                )}
                                {onOpenBookView && (
                                    <button
                                        type="button"
                                        data-testid="ledger-book-view-btn"
                                        onClick={onOpenBookView}
                                        className="inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-2xs font-semibold text-[var(--atelier-text)] hover:border-[var(--atelier-accent)] transition-colors cursor-pointer"
                                    >
                                        <BookOpen size={11} />
                                        <span>Book View</span>
                                    </button>
                                )}
                            </div>
                        ) : timelineId ? (
                            <button
                                type="button"
                                data-testid="continue-as-story-btn"
                                disabled={handingOff}
                                onClick={handleContinueAsStory}
                                className="w-full inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-indigo-500/15 hover:bg-indigo-500/25 border border-indigo-400/30 text-2xs font-semibold text-indigo-200 transition-colors disabled:opacity-50"
                            >
                                {handingOff ? <Loader2 size={11} className="animate-spin" /> : <BookOpen size={11} />}
                                <span>Switch to Narrative Story (Shared Timeline)</span>
                            </button>
                        ) : null}
                    </div>

                    {/* Clickable Connected Exits (spatial travel straight from Chat) */}
                    {timelineId && (() => {
                        const locs = Array.isArray(dashboard?.locations) ? dashboard.locations : [];
                        const edges = Array.isArray(dashboard?.location_edges) ? dashboard.location_edges : [];
                        let curLocId = activeChat?.location_id || locs.find((l) => (l.name || '').trim().toLowerCase() === curLocName)?.id;
                        if (!curLocId && curLocName && locs.length > 0) {
                            const matched = locs.find((l) => curLocName.includes((l.name || '').trim().toLowerCase()));
                            curLocId = matched?.id || null;
                        }
                        if (locs.length < 2) return null;
                        const locById = Object.fromEntries(locs.map((l) => [l.id, l]));
                        const exits = [];
                        const seen = new Set();
                        const collectEdgesFor = (anchorId) => {
                            for (const ed of edges) {
                                const srcId = ed.source_location_id || ed.source_entity_id;
                                const dstId = ed.target_location_id || ed.target_entity_id;
                                const bidir = ed.bidirectional !== false && ed.edge_metadata?.bidirectional !== false;
                                let destId = null;
                                if (srcId === anchorId) destId = dstId;
                                else if (bidir && dstId === anchorId) destId = srcId;
                                if (!destId || seen.has(destId) || !locById[destId] || destId === curLocId) continue;
                                seen.add(destId);
                                exits.push({
                                    id: destId,
                                    name: locById[destId].name,
                                    mins: ed.travel_ticks || ed.edge_metadata?.travel_ticks || 20,
                                    desc: ed.route_desc || ed.edge_metadata?.route_desc || ed.terrain || ed.edge_metadata?.terrain || '',
                                });
                            }
                        };
                        if (curLocId) collectEdgesFor(curLocId);
                        // If the player stepped into a transient auto-discovered sub-area with no graph edges yet,
                        // resolve exits from the parent named location referenced in its name.
                        if (exits.length === 0 && curLocName) {
                            const parentLoc = locs.find(
                                (l) => l.id !== curLocId && l.name && curLocName.includes(l.name.trim().toLowerCase())
                            );
                            if (parentLoc) {
                                exits.push({ id: parentLoc.id, name: parentLoc.name, mins: 5, desc: 'Back to main area' });
                                seen.add(parentLoc.id);
                                collectEdgesFor(parentLoc.id);
                            }
                        }
                        if (exits.length === 0) return null;
                        const sceneCompanions = [];
                        if (linkedCharacter?.id && !['entity', 'interface', 'object', 'place', 'setting'].includes(String(linkedCharacter.presence_kind || '').toLowerCase())) {
                            sceneCompanions.push({ id: linkedCharacter.id, name: linkedCharacter.name });
                        }
                        const extraIds = Array.isArray(activeChat?.additional_character_ids) ? activeChat.additional_character_ids : [];
                        const worldChars = Array.isArray(dashboard?.characters) ? dashboard.characters : [];
                        for (const eid of extraIds) {
                            if (sceneCompanions.some((c) => c.id === eid)) continue;
                            const found = worldChars.find((c) => c.id === eid);
                            if (found && !['entity', 'interface', 'object', 'place', 'setting'].includes(String(found.presence_kind || '').toLowerCase())) {
                                sceneCompanions.push({ id: found.id, name: found.name });
                            }
                        }
                        const accompanyIds = sceneCompanions
                            .filter((c) => !excludedCompanions.has(c.id))
                            .map((c) => c.id);
                        return (
                            <div className="pt-3.5 border-t border-white/[0.07] space-y-2">
                                <span className="text-2xs font-semibold uppercase tracking-wider text-cyan-300 flex items-center gap-1.5">
                                    <Compass size={12} /> Connected Places ({exits.length})
                                </span>
                                {sceneCompanions.length > 0 && (
                                    <div className="flex flex-wrap items-center gap-1.5">
                                        <span className="text-2xs text-gray-500">Bring along:</span>
                                        {sceneCompanions.map((comp) => {
                                            const on = !excludedCompanions.has(comp.id);
                                            return (
                                                <button
                                                    key={comp.id}
                                                    type="button"
                                                    onClick={() => {
                                                        setExcludedCompanions((prev) => {
                                                            const next = new Set(prev);
                                                            if (next.has(comp.id)) next.delete(comp.id);
                                                            else next.add(comp.id);
                                                            return next;
                                                        });
                                                    }}
                                                    className={`px-2 py-0.5 rounded-full text-2xs border transition-colors ${
                                                        on
                                                            ? 'bg-emerald-500/20 border-emerald-400/40 text-emerald-200'
                                                            : 'bg-white/[0.03] border-white/10 text-gray-500 line-through'
                                                    }`}
                                                >
                                                    {comp.name}
                                                </button>
                                            );
                                        })}
                                    </div>
                                )}
                                <div className="space-y-1.5">
                                    {exits.slice(0, 6).map((ex) => (
                                        <button
                                            key={ex.id}
                                            type="button"
                                            disabled={pulsing}
                                            onClick={async () => {
                                                setPulsing(true);
                                                try {
                                                    const res = await api.post(`/api/v2/timelines/${timelineId}/travel`, {
                                                        destination_location_id: ex.id,
                                                        accompany_character_ids: accompanyIds,
                                                    });
                                                    const brought = Array.isArray(res?.accompanied_characters) && res.accompanied_characters.length > 0
                                                        ? ` with ${res.accompanied_characters.map((c) => c.name).join(', ')}`
                                                        : '';
                                                    toast.success(`Traveled to ${ex.name}${brought} (+${ex.mins}m)`);
                                                    refetchDashboard?.();
                                                    onRefreshRun?.();
                                                } catch (err) {
                                                    toast.error(err?.message || 'Travel failed');
                                                } finally {
                                                    setPulsing(false);
                                                }
                                            }}
                                            className="w-full text-left rounded-lg bg-black/35 hover:bg-cyan-500/15 border border-white/10 hover:border-cyan-400/35 px-2.5 py-1.5 transition-colors disabled:opacity-50"
                                        >
                                            <div className="flex items-center justify-between gap-2 text-xs text-gray-200 font-medium">
                                                <span className="truncate">{ex.name}</span>
                                                <span className="text-2xs text-cyan-300 shrink-0">{ex.mins}m</span>
                                            </div>
                                            {ex.desc && <div className="text-2xs text-gray-400 truncate">{ex.desc}</div>}
                                        </button>
                                    ))}
                                </div>
                            </div>
                        );
                    })()}

                    {/* Elsewhere Right Now (Live Schedule / Whereabouts) */}
                    {livePresence && (() => {
                        const hereIds = new Set();
                        const locNames = Object.fromEntries(
                            (Array.isArray(dashboard?.locations) ? dashboard.locations : []).map((l) => [l.id, l.name])
                        );
                        const allByLoc = livePresence.by_location || {};
                        const elsewhere = [];
                        for (const [locId, rows] of Object.entries(allByLoc)) {
                            const locLabel = locNames[locId] || '';
                            for (const row of rows || []) {
                                if (row.cast_tier === 'role') continue;
                                const pk = String(row.presence_kind || '').trim().toLowerCase();
                                if (['entity', 'interface', 'object', 'place', 'setting'].includes(pk)) continue;
                                const rLocName = row.location_name || locLabel;
                                const rLoc = rLocName.trim().toLowerCase();
                                const rid = row.character_id || row.id;
                                if (curLocName && rLoc === curLocName) hereIds.add(rid);
                                else elsewhere.push({ ...row, _key: rid, location_name: rLocName });
                            }
                        }
                        if (elsewhere.length === 0) return null;
                        return (
                            <div className="pt-3.5 border-t border-white/[0.07] space-y-2">
                                <span className="text-2xs font-semibold uppercase tracking-wider text-purple-300 flex items-center gap-1.5">
                                    <Users size={12} /> Elsewhere ({elsewhere.length})
                                </span>
                                <div className="space-y-1">
                                    {elsewhere.slice(0, 5).map((npc) => (
                                        <div key={npc._key} className="flex items-center justify-between gap-2 text-2xs rounded-lg bg-black/30 px-2.5 py-1.5 border border-white/[0.06]">
                                            <span className="text-gray-200 font-medium truncate">{npc.name}</span>
                                            <span className="text-gray-400 truncate max-w-[140px]">
                                                <MapPin size={9} className="inline mr-0.5 text-cyan-400" />
                                                {npc.location_name || 'Unknown'}
                                            </span>
                                        </div>
                                    ))}
                                </div>
                            </div>
                        );
                    })()}

                    {/* Relationship Arcs (Dating / Social Sim Lens) */}
                    {relationships.length > 0 && effectiveLenses.includes('dating_affinity') && (
                        <div className="rounded-xl border border-pink-400/20 bg-pink-950/15 p-3 space-y-2">
                            <span className="text-2xs font-semibold uppercase tracking-wider text-pink-300 flex items-center gap-1.5">
                                <Heart size={12} /> Relationships &amp; Arcs ({relationships.length})
                            </span>
                            <div className="space-y-1.5">
                                {relationships.slice(0, 6).map((rel, idx) => {
                                    const name = rel?.target_name || rel?.name || rel?.target || rel?.character || `NPC ${idx + 1}`;
                                    const stage = rel?.status || rel?.stage || null;
                                    const aff = typeof rel?.affinity === 'number' ? rel.affinity : (typeof rel?.affection === 'number' ? rel.affection : null);
                                    const reason = rel?.last_shift_reason || rel?.reason || rel?.impression || null;
                                    return (
                                        <div key={idx} className="rounded-lg bg-black/35 border border-pink-400/15 px-2.5 py-2 space-y-1">
                                            <div className="flex items-center justify-between gap-2 text-xs">
                                                <span className="font-semibold text-pink-100 truncate">{name}</span>
                                                {aff != null && (
                                                    <span className="text-2xs font-mono font-semibold text-pink-200 px-1.5 py-0.5 rounded-full bg-pink-500/20 border border-pink-400/30 shrink-0">
                                                        {aff}%
                                                    </span>
                                                )}
                                            </div>
                                            {stage && <div className="text-2xs text-pink-200/85 leading-snug">{stage}</div>}
                                            {reason && <p className="text-2xs text-gray-400 leading-snug">{reason}</p>}
                                        </div>
                                    );
                                })}
                            </div>
                        </div>
                    )}

                    {/* Lorekeeper Memory Maintenance (moved out of Canon Lorebook) */}
                    {worldId && (
                        <button
                            type="button"
                            disabled={consolidating}
                            onClick={async () => {
                                setConsolidating(true);
                                try {
                                    const res = await api.post(`/api/v2/worlds/${worldId}/lorekeeper/consolidate`, {});
                                    if ((res?.consolidated_groups || 0) > 0) {
                                        toast.success(`Consolidated ${res.consolidated_groups} memory groups`);
                                    } else {
                                        toast.success(`Reviewed ${res?.reviewed || 0} memories — clean`);
                                    }
                                    onRefreshRun?.();
                                } catch (err) {
                                    toast.error(err?.message || 'Lorekeeper consolidation failed');
                                } finally {
                                    setConsolidating(false);
                                }
                            }}
                            className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-xl bg-purple-500/10 hover:bg-purple-500/20 border border-purple-400/25 text-2xs font-medium text-purple-200 transition-colors disabled:opacity-50"
                            title="Merge duplicate run memories and refresh semantic embeddings"
                        >
                            {consolidating ? <Loader2 size={11} className="animate-spin" /> : <Sparkles size={11} />}
                            {consolidating ? 'Consolidating…' : 'Tidy Memories (GM Tool)'}
                        </button>
                    )}

                    {/* Faction Standing & Heat */}
                    {Array.isArray(snap.factions) && snap.factions.length > 0 && (
                        <div className="pt-3.5 border-t border-white/[0.07] space-y-2">
                            <span className="text-2xs font-semibold uppercase tracking-wider text-amber-300 flex items-center gap-1.5">
                                <Shield size={12} /> Factions &amp; Standing ({snap.factions.length})
                            </span>
                            <div className="space-y-1.5">
                                {snap.factions.slice(0, 6).map((f) => (
                                    <div key={f.name} className="rounded-lg bg-black/35 border border-white/10 px-2.5 py-1.5 space-y-1">
                                        <div className="flex items-center justify-between gap-2 text-xs">
                                            <span className="font-medium text-gray-100 truncate">{f.name}</span>
                                            <span className="text-2xs uppercase tracking-wider text-amber-200/90 shrink-0">
                                                {f.status || 'neutral'}
                                            </span>
                                        </div>
                                        <div className="flex items-center gap-2 text-2xs text-gray-400">
                                            <span>Standing {f.standing >= 0 ? `+${f.standing}` : f.standing}</span>
                                            <span className="text-white/20">·</span>
                                            <span className={f.heat >= 50 ? 'text-rose-300 font-semibold' : ''}>Heat {f.heat}</span>
                                        </div>
                                        {f.note && <div className="text-2xs text-gray-400 truncate">{f.note}</div>}
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}

                    {/* Active Consequence Threads & Rumors */}
                    <div className="pt-3.5 border-t border-white/[0.07] space-y-2">
                        <div className="flex items-center justify-between">
                            <span className="text-2xs font-semibold uppercase tracking-wider text-gray-300 flex items-center gap-1.5">
                                <Flame size={12} className="text-orange-400" /> Active Threads ({activeThreads.length})
                            </span>
                        </div>
                        {activeThreads.length > 0 ? (
                            <div className="space-y-1.5">
                                {activeThreads.map((t) => {
                                    const dl = formatDeadlineBadge(t, clock.day || 1, clock.tick, cal.ticks_per_day);
                                    return (
                                        <div key={t.id} className="rounded-xl bg-white/[0.035] hover:bg-white/[0.05] p-2.5 space-y-1 transition-colors">
                                            <div className="flex items-center gap-1.5 flex-wrap">
                                                <span className={clsx(
                                                    'text-3xs px-1.5 py-0.5 rounded-full font-medium whitespace-nowrap shrink-0 inline-flex items-center gap-1',
                                                    t.status === 'escalating'
                                                        ? 'bg-rose-500/15 text-rose-200'
                                                        : 'bg-amber-500/12 text-amber-200'
                                                )}>
                                                    <span className={clsx('w-1.5 h-1.5 rounded-full', t.status === 'escalating' ? 'bg-rose-400' : 'bg-amber-400')} />
                                                    {t.status ? t.status.charAt(0).toUpperCase() + t.status.slice(1) : 'Active'} · {t.scope ? t.scope.charAt(0).toUpperCase() + t.scope.slice(1) : 'Local'}
                                                </span>
                                                {dl && (
                                                    <span
                                                        data-testid="thread-deadline-badge"
                                                        className={clsx(
                                                            'text-3xs px-1.5 py-0.5 rounded font-semibold whitespace-nowrap shrink-0 inline-flex items-center gap-1',
                                                            dl.overdue
                                                                ? 'bg-rose-500/25 text-rose-200 border border-rose-400/40'
                                                                : 'bg-cyan-500/15 text-cyan-200 border border-cyan-400/30'
                                                        )}
                                                    >
                                                        <Clock size={9} /> {dl.label}
                                                    </span>
                                                )}
                                                {t.location && (
                                                    <span className="text-3xs text-gray-500 truncate">{t.location}</span>
                                                )}
                                            </div>
                                            <p className="text-xs text-gray-200 leading-snug">{t.summary}</p>
                                            {Array.isArray(t.witnesses) && t.witnesses.length > 0 && (
                                                <div className="text-3xs text-gray-400">
                                                    Witnesses: {t.witnesses.join(', ')}
                                                </div>
                                            )}
                                        </div>
                                    );
                                })}
                            </div>
                        ) : (
                            <p className="text-xs text-gray-500">
                                No active consequence threads yet. Actions with witnesses or major ripples appear here and evolve during World Pulses.
                            </p>
                        )}
                    </div>

                    {/* Local Tier 1 Role NPCs */}
                    {roleFixturesHere.length > 0 && (
                        <div className="pt-3.5 border-t border-white/[0.07] space-y-2">
                            <div className="text-2xs font-semibold uppercase tracking-wider text-gray-300 flex items-center gap-1.5">
                                <Users size={12} className="text-sky-400" /> Local Role Fixtures ({roleFixturesHere.length})
                            </div>
                            <div className="space-y-1.5">
                                {roleFixturesHere.map((c) => (
                                    <div key={c.id} className="rounded-lg bg-black/35 border border-white/10 px-2.5 py-2">
                                        <div className="text-xs font-semibold text-white">{c.name}</div>
                                        <div className="text-2xs text-gray-400">{c.role_function || c.summary}</div>
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}

                    {/* Tier 0 Transient Scene Extras & Discovered NPCs */}
                    <DiscoveredNpcsCard
                        worldId={worldId}
                        chatId={activeChat?.id}
                        discoveredNpcs={discoveredNpcs}
                        sceneExtras={sceneExtras}
                        currentLocation={activeChat?.story_location}
                        onPromoted={() => {
                            onRefreshRun?.();
                            refetchDashboard?.();
                        }}
                    />
                </div>
            )}

            {subTab === 'persona' && (
                <div className="space-y-4">
                    <div className="pt-3.5 border-t border-white/[0.07] space-y-2.5">
                        <div className="text-2xs font-semibold uppercase tracking-wider text-sky-300 flex items-center gap-1.5">
                            <User size={12} /> Living As
                        </div>
                        <div className="text-sm font-bold text-white">
                            {activeChat?.persona_name || 'Traveler'}
                        </div>
                        {activeChat?.persona_description && (
                            <p className="text-xs text-gray-400 leading-relaxed">
                                {activeChat.persona_description}
                            </p>
                        )}
                        <div className="pt-2 border-t border-white/10 space-y-1.5">
                            <label className="text-2xs font-semibold uppercase tracking-wider text-gray-400 block">
                                Role in {activeWorld?.name || 'this World'}
                            </label>
                            <textarea
                                rows={2}
                                value={roleDraft}
                                onChange={(e) => setRoleDraft(e.target.value)}
                                placeholder="e.g. Unranked Anomaly in Aedros, New Neighbor on Bau Bau Lane..."
                                className="w-full rounded-lg bg-black/40 border border-white/10 px-2.5 py-1.5 text-xs text-gray-100 placeholder:text-gray-500 focus:outline-none focus:border-cyan-400/50 resize-none"
                            />
                            <button
                                type="button"
                                disabled={savingRole}
                                onClick={handleSaveWorldRole}
                                className="px-3 py-1 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/35 text-2xs font-semibold text-cyan-100 transition-colors disabled:opacity-50"
                            >
                                {savingRole ? 'Saving...' : 'Save World Role'}
                            </button>
                        </div>
                    </div>

                    {/* Bound Interfaces (e.g. Command Line) */}
                    {boundInterfaces.length > 0 && (
                        <div className="rounded-xl border border-emerald-400/25 bg-emerald-950/20 p-3 space-y-2">
                            <div className="text-2xs font-semibold uppercase tracking-wider text-emerald-300 flex items-center gap-1.5">
                                <Terminal size={12} /> Bound Interfaces ({boundInterfaces.length})
                            </div>
                            {boundInterfaces.map((bi) => (
                                <div key={bi.id} className="rounded-lg bg-black/40 border border-emerald-400/20 px-2.5 py-2">
                                    <div className="text-xs font-semibold text-emerald-200">{bi.name}</div>
                                    <div className="text-2xs text-gray-400 mt-0.5">
                                        <MacroText text={bi.role_function || bi.summary || ''} ctx={macroCtx} />
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}

                    {/* TTRPG Resources & Conditions */}
                    {effectiveLenses.includes('ttrpg_mechanics') && (() => {
                        const ttrpg = lensState?.ttrpg_mechanics || {};
                        const conds = Array.isArray(ttrpg.conditions) ? ttrpg.conditions : [];
                        const hasCurrency = typeof ttrpg.currency === 'number';
                        const hasRank = Boolean(ttrpg.rank);
                        if (!hasCurrency && !hasRank && conds.length === 0 && userSkills.length === 0) return null;
                        return (
                            <div className="rounded-xl border border-amber-400/25 bg-amber-950/15 p-3 space-y-2">
                                <div className="text-2xs font-semibold uppercase tracking-wider text-amber-300 flex items-center gap-1.5">
                                    <Shield size={12} /> Character Sheet
                                </div>
                                <div className="flex flex-wrap gap-2 text-xs">
                                    {hasRank && (
                                        <span className="px-2 py-0.5 rounded-lg bg-amber-500/15 border border-amber-400/25 text-amber-100 font-semibold">
                                            Rank: {ttrpg.rank}
                                        </span>
                                    )}
                                    {hasCurrency && (
                                        <span className="px-2 py-0.5 rounded-lg bg-yellow-500/15 border border-yellow-400/25 text-yellow-100 font-mono">
                                            {ttrpg.currency} {ttrpg.currency_name || 'coin'}
                                        </span>
                                    )}
                                </div>
                                {conds.length > 0 && (
                                    <div className="flex flex-wrap gap-1">
                                        {conds.map((c, i) => (
                                            <span key={i} className="px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-400/25 text-rose-200 text-2xs">
                                                {String(c)}
                                            </span>
                                        ))}
                                    </div>
                                )}
                                {userSkills.length > 0 && (
                                    <div className="flex flex-wrap gap-1 pt-1">
                                        {userSkills.slice(0, 10).map((sk, i) => (
                                            <span key={i} className="px-1.5 py-0.5 rounded bg-white/5 border border-white/10 text-gray-200 text-2xs">
                                                {typeof sk === 'string' ? sk : (sk?.name || String(sk))}
                                            </span>
                                        ))}
                                    </div>
                                )}
                            </div>
                        );
                    })()}

                    {/* Time-Loop Continuity (Persona-retained memories only) */}
                    {snap.time_loop && typeof snap.time_loop === 'object' && (
                        <div className="rounded-xl border border-cyan-400/30 bg-cyan-950/20 p-3 space-y-1.5">
                            <div className="text-2xs font-semibold uppercase tracking-wider text-cyan-300 flex items-center gap-1.5">
                                <Clock size={12} /> Time Loop #{snap.time_loop.loop_count || 1}
                            </div>
                            <p className="text-2xs text-gray-300">
                                World reset to an earlier commit; only your Persona retains prior knowledge and skills.
                            </p>
                            {Array.isArray(snap.time_loop.retained_memories) && snap.time_loop.retained_memories.length > 0 && (
                                <ul className="space-y-1 pt-1">
                                    {snap.time_loop.retained_memories.slice(0, 5).map((m, idx) => (
                                        <li key={idx} className="text-2xs text-cyan-100/90 pl-2 border-l border-cyan-400/40">
                                            {m}
                                        </li>
                                    ))}
                                </ul>
                            )}
                        </div>
                    )}

                    {/* Inventory / Possessions */}
                    <div className="pt-3.5 border-t border-white/[0.07] space-y-2">
                        <div className="text-2xs font-semibold uppercase tracking-wider text-gray-300 flex items-center gap-1.5">
                            <Briefcase size={12} className="text-amber-300" /> Possessions ({inventory.length})
                        </div>
                        {inventory.length > 0 ? (
                            <div className="flex flex-wrap gap-1.5">
                                {inventory.map((item, idx) => (
                                    <span
                                        key={idx}
                                        className="px-2 py-1 rounded-lg bg-white/5 border border-white/10 text-xs text-gray-200"
                                    >
                                        {typeof item === 'string' ? item : (item?.name || String(item))}
                                    </span>
                                ))}
                            </div>
                        ) : (
                            <p className="text-xs text-gray-500">Empty pack — items picked up during play appear here.</p>
                        )}
                    </div>
                </div>
            )}

            {(hideSubTabs || subTab === 'lenses') && (
                hideSubTabs ? (
                    <details className="rounded-2xl border border-[var(--atelier-border)] bg-[var(--atelier-sunken)] p-3">
                        <summary className="text-2xs font-semibold uppercase tracking-[0.14em] text-[var(--atelier-text-muted)] cursor-pointer select-none flex items-center gap-1.5">
                            <Sparkles size={11} className="text-[var(--atelier-accent)]" /> Play Style &amp; Lenses
                        </summary>
                        <div className="space-y-2 pt-2.5">
                            {LENS_META.map(({ id, label, icon: Icon, desc }) => {
                                const active = effectiveLenses.includes(id);
                                return (
                                    <button
                                        key={id}
                                        type="button"
                                        disabled={togglingLens === id}
                                        onClick={() => handleToggleLens(id)}
                                        className={clsx(
                                            'no-touch-padding w-full flex items-start gap-2.5 rounded-xl px-2.5 py-2 text-left border transition-colors cursor-pointer disabled:opacity-50',
                                            active
                                                ? 'bg-[var(--atelier-accent-soft)] border-[var(--atelier-accent)]/35 text-[var(--atelier-text)]'
                                                : 'bg-[var(--atelier-surface)] border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)]'
                                        )}
                                    >
                                        <Icon size={13} className={active ? 'text-[var(--atelier-accent)] shrink-0 mt-0.5' : 'shrink-0 mt-0.5 opacity-70'} />
                                        <div className="min-w-0">
                                            <div className="text-xs font-semibold">{label}</div>
                                            <div className="text-2xs text-[var(--atelier-text-muted)] leading-snug">{desc}</div>
                                        </div>
                                    </button>
                                );
                            })}
                        </div>
                    </details>
                ) : (
                <div className="space-y-4">
                    <div className="space-y-2">
                        <div className="text-2xs font-semibold uppercase tracking-wider text-gray-400">
                            Active World Simulation Lenses
                        </div>
                        {LENS_META.map(({ id, label, icon: Icon, desc }) => {
                            const active = effectiveLenses.includes(id);
                            return (
                                <button
                                    key={id}
                                    type="button"
                                    disabled={togglingLens === id}
                                    onClick={() => handleToggleLens(id)}
                                    className={clsx(
                                        'w-full text-left rounded-xl p-3 border transition-all',
                                        active
                                            ? 'bg-cyan-500/15 border-cyan-400/40 text-white'
                                            : 'bg-white/[0.02] border-white/10 text-gray-400 hover:bg-white/5'
                                    )}
                                >
                                    <div className="flex items-center justify-between gap-2 min-w-0">
                                        <span className="inline-flex items-center gap-2 text-xs font-semibold min-w-0 truncate">
                                            <Icon size={13} className={clsx('shrink-0', active ? 'text-cyan-300' : 'text-gray-500')} />
                                            <span className="truncate">{label}</span>
                                        </span>
                                        <span className={clsx(
                                            'text-3xs px-2 py-0.5 rounded-full font-semibold uppercase shrink-0',
                                            active ? 'bg-cyan-500/25 text-cyan-200' : 'bg-white/5 text-gray-500'
                                        )}>
                                            {active ? 'Active' : 'Off'}
                                        </span>
                                    </div>
                                    <p className="text-2xs text-gray-400 mt-1">{desc}</p>
                                </button>
                            );
                        })}
                    </div>

                    {effectiveLenses.includes('dating_affinity') && (
                        <div className="rounded-xl border border-pink-400/20 bg-pink-950/15 p-3 space-y-2">
                            <div className="text-2xs font-semibold uppercase tracking-wider text-pink-300 flex items-center gap-1.5">
                                <Heart size={12} /> Affinity &amp; Vibe
                            </div>
                            {snap.relationship_status && (
                                <p className="text-xs text-pink-100 leading-relaxed">
                                    <MacroText text={snap.relationship_status} ctx={macroCtx} />
                                </p>
                            )}
                            {relationships.length > 0 ? (
                                <div className="space-y-2">
                                    {relationships.map((r, i) => {
                                        const pct = typeof r.affinity === 'number' ? Math.max(0, Math.min(100, r.affinity)) : null;
                                        return (
                                            <div key={i} className="text-xs bg-black/35 rounded-lg px-2.5 py-2 border border-white/10 space-y-1">
                                                <div className="flex items-center justify-between gap-2">
                                                    <span className="font-semibold text-white">
                                                        <MacroText text={r.target_name || ''} ctx={macroCtx} />
                                                    </span>
                                                    {pct !== null && (
                                                        <span className="text-3xs font-mono text-pink-200/90">{pct}/100</span>
                                                    )}
                                                </div>
                                                {pct !== null && (
                                                    <div className="h-1.5 rounded-full bg-white/10 overflow-hidden">
                                                        <div
                                                            className="h-full rounded-full bg-gradient-to-r from-pink-500 to-rose-400 transition-all"
                                                            style={{ width: `${pct}%` }}
                                                        />
                                                    </div>
                                                )}
                                                <div className="text-2xs text-pink-200/90 leading-snug">
                                                    <MacroText text={r.status || ''} ctx={macroCtx} />
                                                </div>
                                            </div>
                                        );
                                    })}
                                </div>
                            ) : (
                                <p className="text-xs text-gray-500">
                                    Relationship shifts with {linkedCharacter?.name || 'the cast'} will track here.
                                </p>
                            )}
                        </div>
                    )}

                    {effectiveLenses.includes('ttrpg_mechanics') && (
                        <div className="rounded-xl border border-amber-400/20 bg-amber-950/15 p-3 space-y-2">
                            <div className="text-2xs font-semibold uppercase tracking-wider text-amber-300 flex items-center gap-1.5">
                                <Activity size={12} /> TTRPG Status
                            </div>
                            <div className="grid grid-cols-2 gap-2 text-xs">
                                <div className="rounded-lg bg-black/35 p-2 border border-white/10">
                                    <div className="text-3xs text-gray-500 uppercase">Tension</div>
                                    <div className="font-semibold text-amber-200">
                                        {snap.scene_tension != null ? `${snap.scene_tension} / 5` : 'Calm'}
                                    </div>
                                </div>
                                <div className="rounded-lg bg-black/35 p-2 border border-white/10">
                                    <div className="text-3xs text-gray-500 uppercase">Condition</div>
                                    <div className="font-semibold text-gray-200 truncate">
                                        {snap.physical_condition || 'Healthy'}
                                    </div>
                                </div>
                            </div>
                            {userSkills.length > 0 && (
                                <div className="flex flex-wrap gap-1 pt-1">
                                    {userSkills.map((s, idx) => (
                                        <span key={idx} className="px-2 py-0.5 rounded bg-amber-500/15 border border-amber-400/25 text-2xs text-amber-100">
                                            {s}
                                        </span>
                                    ))}
                                </div>
                            )}
                            <div className="pt-1 space-y-1.5">
                                <button
                                    type="button"
                                    data-testid="ttrpg-quick-roll-btn"
                                    onClick={handleQuickRoll}
                                    className="w-full inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-400/35 text-2xs font-semibold text-amber-100 transition-colors"
                                >
                                    <Dices size={12} /> Roll 2d6 Check (vs DC {6 + Math.max(1, Math.round(Number(snap.scene_tension) || 2))})
                                </button>
                                {lastCheck && (
                                    <div className="rounded-lg bg-black/45 border border-amber-400/20 px-2.5 py-1.5 text-2xs flex items-center justify-between gap-2">
                                        <span className="font-mono text-gray-300">
                                            [{lastCheck.d1}+{lastCheck.d2}]{lastCheck.skillBonus > 0 ? `+${lastCheck.skillBonus}` : ''} = <strong className="text-white">{lastCheck.total}</strong>
                                        </span>
                                        <span className="font-semibold text-amber-200">{lastCheck.outcome}</span>
                                    </div>
                                )}
                            </div>
                        </div>
                    )}

                    {effectiveLenses.includes('interface_sandbox') && (
                        <div className="rounded-xl border border-emerald-400/20 bg-emerald-950/15 p-3 space-y-2">
                            <div className="text-2xs font-semibold uppercase tracking-wider text-emerald-300 flex items-center gap-1.5">
                                <Terminal size={12} /> Interface Sandbox State
                            </div>
                            {Array.isArray(lensState?.interface_sandbox?.active_effects) && lensState.interface_sandbox.active_effects.length > 0 && (
                                <div className="flex flex-wrap gap-1">
                                    {lensState.interface_sandbox.active_effects.map((eff, i) => (
                                        <span key={i} className="px-2 py-0.5 rounded bg-emerald-500/15 border border-emerald-400/30 text-2xs text-emerald-100">
                                            {typeof eff === 'string' ? eff : JSON.stringify(eff)}
                                        </span>
                                    ))}
                                </div>
                            )}
                            <pre className="text-2xs text-emerald-200/85 bg-black/45 rounded-lg p-2 overflow-x-auto border border-emerald-400/15">
                                {JSON.stringify(lensState.interface_sandbox || { status: 'ready' }, null, 2)}
                            </pre>
                        </div>
                    )}
                </div>
                )
            )}
        </div>
    );
}
