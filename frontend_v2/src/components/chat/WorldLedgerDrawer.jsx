import React, { useState } from 'react';
import clsx from 'clsx';
import toast from 'react-hot-toast';
import {
    Activity,
    Briefcase,
    Clock,
    Compass,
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
import { useWorldDashboard } from '../../hooks/useWorlds';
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
export default function WorldLedgerDrawer({
    activeChat,
    activeWorld,
    linkedCharacter,
    onRefreshRun,
    onUpdateChat,
}) {
    const [subTab, setSubTab] = useState('world'); // 'world' | 'persona' | 'lenses'
    const [pulsing, setPulsing] = useState(false);
    const [pulseReason, setPulseReason] = useState('');
    const [roleDraft, setRoleDraft] = useState(activeChat?.world_role || '');
    const [savingRole, setSavingRole] = useState(false);
    const [togglingLens, setTogglingLens] = useState(null);

    const worldId = activeChat?.world_id || activeWorld?.id || null;
    const timelineId = activeChat?.timeline_id || null;
    const { data: dashboard, refetch: refetchDashboard } = useWorldDashboard(worldId, timelineId || 'latest');

    const snap = activeChat?.state_snapshot || {};
    const clock = snap.world_clock || {};
    const cal = resolveCalendar(dashboard?.world || activeWorld);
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
            toast.success(`World Pulse: ${res?.clock?.formatted || label}`);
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
            toast.success('Updated world simulation lenses');
        } catch (err) {
            toast.error(err?.message || 'Failed to update lenses');
        } finally {
            setTogglingLens(null);
        }
    };

    return (
        <div className="p-3.5 space-y-4">
            {/* Compact Sub-tabs */}
            <div className="grid grid-cols-3 gap-1 p-1 rounded-xl bg-white/[0.04] border border-white/10">
                {[
                    { id: 'world', label: 'World', icon: Compass },
                    { id: 'persona', label: 'You', icon: User },
                    { id: 'lenses', label: 'Lenses', icon: Sparkles },
                ].map(({ id, label, icon: Icon }) => (
                    <button
                        key={id}
                        type="button"
                        data-testid={`ledger-tab-${id}`}
                        onClick={() => setSubTab(id)}
                        className={clsx(
                            'flex items-center justify-center gap-1.5 py-1.5 rounded-lg text-xs font-medium transition-all',
                            subTab === id
                                ? 'bg-cyan-500/20 text-cyan-100 border border-cyan-400/35'
                                : 'text-gray-400 hover:text-gray-200'
                        )}
                    >
                        <Icon size={12} />
                        <span>{label}</span>
                    </button>
                ))}
            </div>

            {subTab === 'world' && (
                <div className="space-y-4">
                    {/* Clock & World Pulse Controls */}
                    <div className="rounded-xl border border-cyan-400/20 bg-cyan-950/15 p-3 space-y-2.5">
                        <div className="flex items-center justify-between gap-2">
                            <span className="text-2xs font-semibold uppercase tracking-wider text-cyan-300 flex items-center gap-1.5">
                                <Clock size={12} /> Living World Clock
                            </span>
                            <span className="text-xs font-semibold text-white">{formattedClock}</span>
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
                                World Pulse
                            </button>
                        </div>
                    </div>

                    {/* Active Consequence Threads & Rumors */}
                    <div className="rounded-xl border border-white/10 bg-white/[0.02] p-3 space-y-2">
                        <div className="flex items-center justify-between">
                            <span className="text-2xs font-semibold uppercase tracking-wider text-gray-300 flex items-center gap-1.5">
                                <Flame size={12} className="text-orange-400" /> Consequences &amp; Rumors ({activeThreads.length})
                            </span>
                        </div>
                        {activeThreads.length > 0 ? (
                            <div className="space-y-1.5">
                                {activeThreads.map((t) => (
                                    <div key={t.id} className="rounded-lg bg-black/35 border border-white/10 p-2 space-y-1">
                                        <div className="flex items-center gap-1.5">
                                            <span className={clsx(
                                                'text-3xs px-1.5 py-0.5 rounded uppercase font-semibold',
                                                t.status === 'escalating'
                                                    ? 'bg-red-500/20 text-red-200 border border-red-400/30'
                                                    : 'bg-amber-500/15 text-amber-200 border border-amber-400/25'
                                            )}>
                                                {t.scope} · {t.status}
                                            </span>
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
                                ))}
                            </div>
                        ) : (
                            <p className="text-xs text-gray-500">
                                No active consequence threads yet. Actions with witnesses or major ripples appear here and evolve during World Pulses.
                            </p>
                        )}
                    </div>

                    {/* Local Tier 1 Role NPCs */}
                    {roleFixturesHere.length > 0 && (
                        <div className="rounded-xl border border-white/10 bg-white/[0.02] p-3 space-y-2">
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
                    <div className="rounded-xl border border-white/10 bg-white/[0.02] p-3 space-y-2.5">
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
                                    <div className="text-2xs text-gray-400 mt-0.5">{bi.role_function || bi.summary}</div>
                                </div>
                            ))}
                        </div>
                    )}

                    {/* Inventory / Possessions */}
                    <div className="rounded-xl border border-white/10 bg-white/[0.02] p-3 space-y-2">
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
                            <p className="text-xs text-gray-500">No tracked items yet.</p>
                        )}
                    </div>
                </div>
            )}

            {subTab === 'lenses' && (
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
                                    {relationships.map((r, i) => (
                                        <div key={i} className="text-xs bg-black/35 rounded-lg px-2.5 py-2 border border-white/10 space-y-0.5">
                                            <div className="font-semibold text-white">
                                                <MacroText text={r.target_name || ''} ctx={macroCtx} />
                                            </div>
                                            <div className="text-2xs text-pink-200/90 leading-snug">
                                                <MacroText text={r.status || ''} ctx={macroCtx} />
                                            </div>
                                        </div>
                                    ))}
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
                        </div>
                    )}

                    {effectiveLenses.includes('interface_sandbox') && (
                        <div className="rounded-xl border border-emerald-400/20 bg-emerald-950/15 p-3 space-y-2">
                            <div className="text-2xs font-semibold uppercase tracking-wider text-emerald-300 flex items-center gap-1.5">
                                <Terminal size={12} /> Interface Sandbox State
                            </div>
                            <pre className="text-2xs text-emerald-200/85 bg-black/45 rounded-lg p-2 overflow-x-auto border border-emerald-400/15">
                                {JSON.stringify(lensState.interface_sandbox || { status: 'ready' }, null, 2)}
                            </pre>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
