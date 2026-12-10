import React, { useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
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
    Plus,
    Save,
    Sparkles,
    Trash2,
    Users,
} from 'lucide-react';
import toast from 'react-hot-toast';
import {
    useWorldDashboard,
    useWorldPresence,
    useWorldTimelines,
    useWorldCrossovers,
    useGenerateWorldArt,
} from '../hooks/useWorlds';
import { useUpdateCharacter } from '../hooks/useCharacters';
import { api } from '../api';
import { assetUrl } from '../utils/assetUrl';
import { formatWorldClock, resolveCalendar } from '../utils/worldClock';
import { QueryErrorState } from '../components/common/QueryState';
import MacroText from '../components/common/MacroText';
import { buildMacroCtx } from '../utils/macroTokens';
import WorldTimelineGraph from '../components/world/WorldTimelineGraph';

const TABS = [
    { id: 'atlas', label: 'Atlas & Locations', icon: Compass },
    { id: 'cast', label: 'Cast & Schedules', icon: Users },
    { id: 'timelines', label: 'Timelines', icon: GitBranch },
    { id: 'lore', label: 'Lore & Rules', icon: BookOpen },
];

export default function WorldHub() {
    const { worldId } = useParams();
    const navigate = useNavigate();
    const [activeTab, setActiveTab] = useState('atlas');
    const [scrubTick, setScrubTick] = useState(null);
    const [selectedLocId, setSelectedLocId] = useState(null);
    const [editingScheduleChar, setEditingScheduleChar] = useState(null);
    const [scheduleDraft, setScheduleDraft] = useState([]);
    const [generatingLocId, setGeneratingLocId] = useState(null);

    const { data: dashboard, isLoading, isError, error, refetch } = useWorldDashboard(worldId);
    const world = dashboard?.world || null;
    const cal = useMemo(() => resolveCalendar(world), [world]);
    const effectiveTick = scrubTick != null ? scrubTick : (cal.phases?.[0]?.start_tick ?? 480);

    const { data: presence } = useWorldPresence(worldId, effectiveTick);
    const { data: timelinesData } = useWorldTimelines(worldId);
    const { data: crossovers = [] } = useWorldCrossovers(worldId);
    const generateWorldArt = useGenerateWorldArt();
    const updateCharacter = useUpdateCharacter();

    const locations = useMemo(() => dashboard?.locations || [], [dashboard?.locations]);
    const locationEdges = dashboard?.location_edges || [];
    const characters = dashboard?.characters || [];
    const lorebooks = dashboard?.lorebooks || [];
    const scenarios = dashboard?.scenarios || [];
    const chats = dashboard?.chats || [];
    const stories = dashboard?.stories || [];

    const selectedLocation = useMemo(
        () => locations.find((l) => l.id === selectedLocId) || locations[0] || null,
        [locations, selectedLocId]
    );

    const handleGenerateWorldArt = async (artKind) => {
        try {
            await generateWorldArt.mutateAsync({ worldId, art_kind: artKind });
            toast.success(`Queued ${artKind === 'map' ? 'world atlas map' : 'world cover banner'} generation`);
        } catch {
            // hook reports toast
        }
    };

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
        if (!editingScheduleChar) return;
        try {
            await updateCharacter.mutateAsync({
                id: editingScheduleChar.id,
                schedule: scheduleDraft.filter((s) => s.phase || s.location_name),
            });
            toast.success(`Saved daily schedule for ${editingScheduleChar.name}`);
            setEditingScheduleChar(null);
            refetch();
        } catch {
            toast.error('Failed to save character schedule');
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

    if (isError || !world) {
        return (
            <div className="p-8 max-w-4xl mx-auto">
                <QueryErrorState noun="world" error={error || { message: 'World not found' }} onRetry={refetch} />
            </div>
        );
    }

    const coverSrc = world.cover_image_path ? assetUrl(world.cover_image_path) : null;
    const mapSrc = world.map_image_path ? assetUrl(world.map_image_path) : null;

    return (
        <div className="min-h-full pb-12">
            {/* Illustrated World Hero Banner */}
            <div className="relative h-64 md:h-72 w-full overflow-hidden border-b border-white/10 bg-gradient-to-br from-slate-900 via-indigo-950/80 to-cyan-950/70">
                {coverSrc ? (
                    <img src={coverSrc} alt={world.name} className="w-full h-full object-cover" />
                ) : (
                    <div className="absolute inset-0 bg-[radial-gradient(circle_at_20%_25%,rgba(34,211,238,0.28),transparent_50%),radial-gradient(circle_at_85%_65%,rgba(168,85,247,0.25),transparent_50%)]" />
                )}
                <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/60 to-gray-950/20" />

                <div className="relative h-full max-w-7xl mx-auto px-6 py-5 flex flex-col justify-between">
                    <div className="flex items-center justify-between gap-3 flex-wrap">
                        <button
                            type="button"
                            onClick={() => navigate('/worlds')}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-gray-950/70 backdrop-blur border border-white/10 text-xs font-medium text-gray-200 hover:text-white hover:border-white/25 transition-colors"
                        >
                            <ArrowLeft size={14} /> All Worlds
                        </button>
                        <div className="flex items-center gap-2 flex-wrap">
                            <button
                                type="button"
                                onClick={() => handleGenerateWorldArt('cover')}
                                disabled={generateWorldArt.isPending}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-gray-950/70 backdrop-blur border border-white/10 text-xs font-medium text-cyan-200 hover:bg-cyan-500/20 hover:border-cyan-400/40 transition-colors disabled:opacity-50"
                            >
                                <Sparkles size={13} /> Generate Cover
                            </button>
                            <button
                                type="button"
                                onClick={() => handleGenerateWorldArt('map')}
                                disabled={generateWorldArt.isPending}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-gray-950/70 backdrop-blur border border-white/10 text-xs font-medium text-emerald-200 hover:bg-emerald-500/20 hover:border-emerald-400/40 transition-colors disabled:opacity-50"
                            >
                                <ImageIcon size={13} /> Generate Map
                            </button>
                            <button
                                type="button"
                                onClick={() => navigate('/chat', { state: { newChat: { worldId: world.id } } })}
                                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold transition-colors"
                            >
                                <MessageSquare size={13} /> New Chat
                            </button>
                            <button
                                type="button"
                                onClick={() => navigate('/story')}
                                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-indigo-500/90 hover:bg-indigo-400 text-white text-xs font-semibold transition-colors"
                            >
                                <BookOpen size={13} /> Story Mode
                            </button>
                        </div>
                    </div>

                    <div className="space-y-2">
                        <div className="flex items-center gap-2 text-xs text-cyan-300/90">
                            <Globe2 size={14} />
                            <span>
                                {cal.era_name ? `${cal.era_name} · ` : ''}
                                {cal.hours_per_day}h days · {cal.phases.length} phases
                            </span>
                            <span className="text-white/25">•</span>
                            <span>{characters.length} cast · {locations.length} locations · {(timelinesData?.timelines || []).length} timelines</span>
                        </div>
                        <h1 className="text-2xl md:text-3xl font-bold text-white drop-shadow">{world.name}</h1>
                        {world.description && (
                            <p className="text-sm text-gray-300 max-w-3xl line-clamp-2">
                                <MacroText text={world.description} ctx={buildMacroCtx({})} />
                            </p>
                        )}
                    </div>
                </div>
            </div>

            {/* Tab Navigation */}
            <div className="max-w-7xl mx-auto px-6 pt-5">
                <div className="flex items-center gap-2 border-b border-white/10 pb-3 overflow-x-auto">
                    {TABS.map(({ id, label, icon: Icon }) => {
                        const active = activeTab === id;
                        return (
                            <button
                                key={id}
                                type="button"
                                onClick={() => setActiveTab(id)}
                                className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-medium transition-colors shrink-0 ${
                                    active
                                        ? 'bg-cyan-500/20 text-cyan-200 border border-cyan-400/40'
                                        : 'text-gray-400 hover:text-white hover:bg-white/5 border border-transparent'
                                }`}
                            >
                                <Icon size={15} />
                                {label}
                            </button>
                        );
                    })}
                </div>

                {/* TAB 1: ATLAS & LOCATIONS */}
                {activeTab === 'atlas' && (
                    <div className="mt-6 space-y-5">
                        {/* Live Phase Scrubber */}
                        <div className="glass-panel rounded-2xl border border-white/10 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
                            <div className="flex items-center gap-2.5">
                                <Clock size={16} className="text-cyan-400 shrink-0" />
                                <div>
                                    <div className="text-xs font-semibold uppercase tracking-wider text-gray-400">Living World Clock Preview</div>
                                    <div className="text-sm font-medium text-cyan-200">
                                        {formatWorldClock(cal, 1, effectiveTick)}
                                    </div>
                                </div>
                            </div>
                            <div className="flex items-center gap-1.5 flex-wrap">
                                {cal.phases.map((p) => {
                                    const isCur = presence?.phase === p.name;
                                    return (
                                        <button
                                            key={p.name}
                                            type="button"
                                            onClick={() => setScrubTick(p.start_tick)}
                                            className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                                                isCur
                                                    ? 'bg-cyan-500 text-slate-950 font-semibold'
                                                    : 'bg-gray-800/70 text-gray-300 hover:bg-gray-700/80 border border-white/10'
                                            }`}
                                        >
                                            {p.name}
                                        </button>
                                    );
                                })}
                            </div>
                        </div>

                        <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
                            {/* Interactive Visual Map Canvas */}
                            <div className="lg:col-span-2 rounded-2xl border border-white/10 bg-gray-950/80 overflow-hidden relative min-h-[420px]">
                                {mapSrc ? (
                                    <img src={mapSrc} alt={`${world.name} map`} className="absolute inset-0 w-full h-full object-cover opacity-55" />
                                ) : (
                                    <div
                                        className="absolute inset-0 opacity-25"
                                        style={{
                                            backgroundImage:
                                                'radial-gradient(circle at 1px 1px, rgba(148,163,184,0.35) 1px, transparent 0)',
                                            backgroundSize: '28px 28px',
                                        }}
                                    />
                                )}
                                <svg viewBox="0 0 1000 600" className="relative w-full h-[420px]">
                                    {/* Travel edges with tick costs */}
                                    {locationEdges.map((edge) => {
                                        const s = locations.find((l) => l.id === edge.source_location_id);
                                        const t = locations.find((l) => l.id === edge.target_location_id);
                                        if (!s || !t) return null;
                                        const x1 = (s.map_x ?? 0.5) * 900 + 50;
                                        const y1 = (s.map_y ?? 0.5) * 500 + 50;
                                        const x2 = (t.map_x ?? 0.5) * 900 + 50;
                                        const y2 = (t.map_y ?? 0.5) * 500 + 50;
                                        return (
                                            <g key={edge.id}>
                                                <line
                                                    x1={x1}
                                                    y1={y1}
                                                    x2={x2}
                                                    y2={y2}
                                                    stroke="#22d3ee"
                                                    strokeOpacity="0.45"
                                                    strokeWidth="2.5"
                                                    strokeDasharray="6 4"
                                                />
                                                <rect
                                                    x={(x1 + x2) / 2 - 22}
                                                    y={(y1 + y2) / 2 - 10}
                                                    width="44"
                                                    height="20"
                                                    rx="6"
                                                    fill="#0f172a"
                                                    fillOpacity="0.88"
                                                    stroke="#22d3ee"
                                                    strokeOpacity="0.35"
                                                />
                                                <text
                                                    x={(x1 + x2) / 2}
                                                    y={(y1 + y2) / 2 + 4}
                                                    textAnchor="middle"
                                                    fill="#a5f3fc"
                                                    fontSize="11"
                                                    fontWeight="600"
                                                >
                                                    {edge.travel_ticks}m
                                                </text>
                                            </g>
                                        );
                                    })}

                                    {/* Location nodes with live NPC presence count */}
                                    {locations.map((loc, idx) => {
                                        const angle = (2 * Math.PI * idx) / Math.max(1, locations.length);
                                        const nx = typeof loc.map_x === 'number' ? loc.map_x : 0.5 + 0.3 * Math.cos(angle);
                                        const ny = typeof loc.map_y === 'number' ? loc.map_y : 0.5 + 0.3 * Math.sin(angle);
                                        const cx = nx * 900 + 50;
                                        const cy = ny * 500 + 50;
                                        const active = selectedLocation?.id === loc.id;
                                        const here = presence?.by_location?.[loc.id] || [];
                                        return (
                                            <g
                                                key={loc.id}
                                                onClick={() => setSelectedLocId(loc.id)}
                                                className="cursor-pointer"
                                            >
                                                <circle
                                                    cx={cx}
                                                    cy={cy}
                                                    r={active ? 26 : 20}
                                                    fill={active ? '#0e7490' : '#1e293b'}
                                                    stroke={active ? '#67e8f9' : '#94a3b8'}
                                                    strokeWidth={active ? 3 : 2}
                                                />
                                                <text
                                                    x={cx}
                                                    y={cy + 4}
                                                    textAnchor="middle"
                                                    fill="#f8fafc"
                                                    fontSize="12"
                                                    fontWeight="700"
                                                >
                                                    {loc.name.slice(0, 2).toUpperCase()}
                                                </text>
                                                {here.length > 0 && (
                                                    <g transform={`translate(${cx + 16}, ${cy - 18})`}>
                                                        <circle r="10" fill="#a855f7" stroke="#0f172a" strokeWidth="2" />
                                                        <text textAnchor="middle" y="4" fill="#fff" fontSize="10" fontWeight="700">
                                                            {here.length}
                                                        </text>
                                                    </g>
                                                )}
                                                <text
                                                    x={cx}
                                                    y={cy + 40}
                                                    textAnchor="middle"
                                                    fill="#e2e8f0"
                                                    fontSize="12"
                                                    fontWeight="600"
                                                >
                                                    {loc.name}
                                                </text>
                                            </g>
                                        );
                                    })}
                                </svg>
                            </div>

                            {/* Selected Location Visual Inspector */}
                            <div className="rounded-2xl border border-white/10 bg-gray-900/70 overflow-hidden flex flex-col">
                                {selectedLocation ? (
                                    <>
                                        <div className="relative h-40 bg-gradient-to-br from-slate-800 to-cyan-950/70">
                                            {selectedLocation.image_path ? (
                                                <img
                                                    src={assetUrl(selectedLocation.image_path)}
                                                    alt={selectedLocation.name}
                                                    className="w-full h-full object-cover"
                                                />
                                            ) : (
                                                <div className="w-full h-full flex items-center justify-center text-cyan-400/40">
                                                    <MapPin size={40} />
                                                </div>
                                            )}
                                            <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-transparent to-transparent" />
                                            <div className="absolute bottom-3 left-4 right-4 flex items-end justify-between gap-2">
                                                <h3 className="font-bold text-white text-lg truncate">{selectedLocation.name}</h3>
                                                <button
                                                    type="button"
                                                    onClick={() => handleGenerateLocationArt(selectedLocation)}
                                                    disabled={generatingLocId === selectedLocation.id}
                                                    className="px-2.5 py-1 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/35 border border-cyan-400/30 text-[11px] font-semibold text-cyan-200 shrink-0"
                                                >
                                                    {generatingLocId === selectedLocation.id ? 'Queuing…' : 'Generate Art'}
                                                </button>
                                            </div>
                                        </div>
                                        <div className="p-4 space-y-4 flex-1">
                                            {selectedLocation.atmosphere && (
                                                <div className="text-xs text-cyan-300/90 italic">{selectedLocation.atmosphere}</div>
                                            )}
                                            {selectedLocation.description && (
                                                <p className="text-xs text-gray-300 leading-relaxed">{selectedLocation.description}</p>
                                            )}
                                            <div>
                                                <div className="text-[11px] font-semibold uppercase tracking-wider text-gray-400 mb-2">
                                                    Present during {presence?.phase || cal.phases[0]?.name}
                                                </div>
                                                {(presence?.by_location?.[selectedLocation.id] || []).length > 0 ? (
                                                    <div className="space-y-2">
                                                        {presence.by_location[selectedLocation.id].map((npc) => (
                                                            <div
                                                                key={npc.character_id}
                                                                className="flex items-center gap-2.5 p-2 rounded-xl bg-white/5 border border-white/10"
                                                            >
                                                                {npc.avatar_path ? (
                                                                    <img
                                                                        src={`/api/v2/characters/${npc.character_id}/avatar`}
                                                                        alt={npc.name}
                                                                        className="w-8 h-8 rounded-full object-cover shrink-0"
                                                                    />
                                                                ) : (
                                                                    <div className="w-8 h-8 rounded-full bg-purple-500/20 flex items-center justify-center text-xs font-bold text-purple-200 shrink-0">
                                                                        {npc.name.slice(0, 1)}
                                                                    </div>
                                                                )}
                                                                <div className="min-w-0">
                                                                    <div className="text-xs font-semibold text-white truncate">{npc.name}</div>
                                                                    <div className="text-[11px] text-gray-400 truncate">{npc.activity}</div>
                                                                </div>
                                                            </div>
                                                        ))}
                                                    </div>
                                                ) : (
                                                    <p className="text-xs text-gray-500">Quiet right now — no scheduled NPCs here at this phase.</p>
                                                )}
                                            </div>
                                        </div>
                                    </>
                                ) : (
                                    <div className="p-6 text-sm text-gray-400">No locations in this world yet.</div>
                                )}
                            </div>
                        </div>
                    </div>
                )}

                {/* TAB 2: CAST & SCHEDULES */}
                {activeTab === 'cast' && (
                    <div className="mt-6 space-y-6">
                        {characters.length === 0 ? (
                            <div className="rounded-2xl border border-white/10 bg-gray-900/40 p-10 text-center text-sm text-gray-400">
                                No characters belong to this world yet.
                            </div>
                        ) : (
                            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                                {characters.map((char) => (
                                    <div
                                        key={char.id}
                                        className="rounded-2xl border border-white/10 bg-gray-900/60 overflow-hidden flex flex-col"
                                    >
                                        <div className="relative h-48 bg-gradient-to-br from-slate-800 to-purple-950/60">
                                            {char.avatar_path ? (
                                                <img src={`/api/v2/characters/${char.id}/avatar`} alt={char.name} className="w-full h-full object-cover object-top" />
                                            ) : (
                                                <div className="w-full h-full flex items-center justify-center text-3xl font-bold text-white/25">
                                                    {char.name.slice(0, 2).toUpperCase()}
                                                </div>
                                            )}
                                            <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/30 to-transparent" />
                                            {char.presence_kind && (
                                                <span className="absolute top-3 left-3 px-2 py-0.5 rounded-full bg-gray-950/75 border border-white/15 text-[10px] uppercase tracking-wider text-cyan-300">
                                                    {char.presence_kind}
                                                </span>
                                            )}
                                            <div className="absolute bottom-3 left-4 right-4">
                                                <h3 className="text-base font-bold text-white truncate">{char.name}</h3>
                                                {char.default_location && (
                                                    <div className="text-[11px] text-gray-300 flex items-center gap-1">
                                                        <MapPin size={11} className="text-cyan-400" /> {char.default_location}
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                        <div className="p-4 flex-1 flex flex-col justify-between gap-3">
                                            <p className="text-xs text-gray-400 line-clamp-2">
                                                {char.summary || char.description || 'No description yet.'}
                                            </p>
                                            <div className="space-y-1.5">
                                                <div className="text-[10px] uppercase tracking-wider text-gray-500 font-semibold">
                                                    Daily Routine ({(char.schedule || []).length} slots)
                                                </div>
                                                {(char.schedule || []).slice(0, 3).map((slot, i) => (
                                                    <div key={i} className="text-[11px] text-gray-300 flex items-center justify-between gap-2 bg-white/5 px-2.5 py-1 rounded-lg">
                                                        <span className="text-cyan-300 font-medium shrink-0">{slot.phase}</span>
                                                        <span className="truncate text-gray-400">{slot.location_name || slot.activity}</span>
                                                    </div>
                                                ))}
                                            </div>
                                            <div className="flex items-center gap-2 pt-1">
                                                <button
                                                    type="button"
                                                    onClick={() => openScheduleEditor(char)}
                                                    className="flex-1 px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-xs font-medium text-gray-200 transition-colors"
                                                >
                                                    Edit Schedule
                                                </button>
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
                                ))}
                            </div>
                        )}

                        {editingScheduleChar && (
                            <div className="rounded-2xl border border-cyan-500/30 bg-gray-900/95 p-5 space-y-4">
                                <div className="flex items-center justify-between">
                                    <h3 className="text-sm font-bold text-white">Daily Schedule — {editingScheduleChar.name}</h3>
                                    <button
                                        type="button"
                                        onClick={() => setScheduleDraft((prev) => [...prev, { phase: cal.phases[0]?.name || 'Morning', location_name: locations[0]?.name || '', activity: '' }])}
                                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-cyan-500/15 text-cyan-200 text-xs font-medium"
                                    >
                                        <Plus size={12} /> Add Slot
                                    </button>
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
                                        onClick={handleSaveSchedule}
                                        className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold"
                                    >
                                        <Save size={13} /> Save Schedule
                                    </button>
                                </div>
                            </div>
                        )}
                    </div>
                )}

                {/* TAB 3: WORLD TIMELINES (GIT GRAPH) */}
                {activeTab === 'timelines' && (
                    <div className="mt-6">
                        <WorldTimelineGraph worldId={world.id} worldName={world.name} />
                    </div>
                )}

                {/* TAB 4: LORE & RULES */}
                {activeTab === 'lore' && (
                    <div className="mt-6 grid grid-cols-1 lg:grid-cols-2 gap-5">
                        <div className="rounded-2xl border border-white/10 bg-gray-900/60 p-5 space-y-3">
                            <h3 className="text-sm font-bold text-white">Lorebooks ({lorebooks.length})</h3>
                            {lorebooks.length === 0 ? (
                                <p className="text-xs text-gray-500">No lorebooks attached yet.</p>
                            ) : (
                                <div className="space-y-2">
                                    {lorebooks.map((lb) => (
                                        <button
                                            key={lb.id}
                                            type="button"
                                            onClick={() => navigate('/lorebooks')}
                                            className="w-full text-left p-3 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 transition-colors"
                                        >
                                            <div className="text-sm font-medium text-white">{lb.name}</div>
                                            {lb.description && <div className="text-xs text-gray-400 line-clamp-2 mt-0.5">{lb.description}</div>}
                                        </button>
                                    ))}
                                </div>
                            )}
                        </div>
                        <div className="rounded-2xl border border-white/10 bg-gray-900/60 p-5 space-y-3">
                            <h3 className="text-sm font-bold text-white">Scenarios ({scenarios.length}) & Crossovers ({crossovers.length})</h3>
                            {scenarios.map((s) => (
                                <div key={s.id} className="p-3 rounded-xl bg-white/5 border border-white/10">
                                    <div className="text-sm font-medium text-white">{s.name}</div>
                                    {s.description && <div className="text-xs text-gray-400 line-clamp-2 mt-0.5">{s.description}</div>}
                                </div>
                            ))}
                            {crossovers.length > 0 && (
                                <div className="pt-2 space-y-1.5">
                                    <div className="text-xs font-semibold text-purple-300">Active Crossovers</div>
                                    {crossovers.map((co) => (
                                        <div key={co.id} className="text-xs text-gray-300 bg-purple-500/10 border border-purple-500/20 rounded-lg px-3 py-2">
                                            {co.direction === 'outgoing' ? '→' : '←'} {co.other_world_name || co.other_world_id} ({co.label})
                                        </div>
                                    ))}
                                </div>
                            )}
                            {(chats.length > 0 || stories.length > 0) && (
                                <div className="pt-2 flex gap-2 text-xs text-gray-400">
                                    <span>{chats.length} Chats</span>
                                    <span>·</span>
                                    <span>{stories.length} Stories</span>
                                </div>
                            )}
                        </div>
                    </div>
                )}
            </div>
        </div>
    );
}
