import React, { useState, useMemo } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { Plus, Edit3, Trash2, Search, Globe2, X, MessageSquare, BookOpen, MapPin, Users, ChevronRight, AlertTriangle, Wand2, GitBranch, CircleDot, History } from 'lucide-react';
import toast from 'react-hot-toast';
import { useNavigate } from 'react-router-dom';
import {
    useWorlds,
    useCreateWorld,
    useUpdateWorld,
    useDeleteWorld,
    useWorldDashboard,
    useWorldCrossovers,
    useDeleteCrossover,
    useWorldTimelines,
} from '../hooks/useWorlds';
import EmptyState from '../components/EmptyState';
import { useConfirmation } from '../store/confirmationStore';
import RoleplayPageShell from '../components/RoleplayPageShell';
import CalendarStripEditor from '../components/chat/CalendarStripEditor';
import { resolveCalendar, formatWorldClock } from '../utils/worldClock';
import ModalOverlay from '../components/common/ModalOverlay';
import MacroText from '../components/common/MacroText';
import MacroTextarea from '../components/common/MacroTextarea';
import { buildMacroCtx } from '../utils/macroTokens';
import { assetUrl } from '../utils/assetUrl';
import EnterWorldModal from '../components/chat/EnterWorldModal';
import { ownerPath } from '../utils/chronicleRoute';

const FORM_FIELDS = [
    { key: 'name', label: 'Name', type: 'text', required: true, placeholder: 'World name' },
    { key: 'description', label: 'Description', type: 'textarea', placeholder: 'Overview of this world...' },
    { key: 'calendar_day_noun', label: 'Day noun', type: 'text', placeholder: 'Day' },
    { key: 'calendar_phases', label: 'Phases (comma-separated)', type: 'text', placeholder: 'Dawn, Morning, Midday, Afternoon, Evening, Night' },
    { key: 'calendar_era_name', label: 'Era name', type: 'text', placeholder: 'Age of Ember (optional)' },
];

const DEFAULT_FORM = {
    name: '',
    description: '',
    calendar_day_noun: '',
    calendar_phases: '',
    calendar_era_name: '',
    calendar: null,
};

export default function Worlds() {
    const [searchQuery, setSearchQuery] = useState('');
    const [showForm, setShowForm] = useState(false);
    const [editingWorld, setEditingWorld] = useState(null);
    const [form, setForm] = useState(DEFAULT_FORM);
    const [selectedWorld, setSelectedWorld] = useState(null);
    const [enterWorldConfig, setEnterWorldConfig] = useState(null); // { worldId, mode }
    const [showLegacyBucket, setShowLegacyBucket] = useState(false);

    // `isError` is load-bearing, not decoration. The `/api/v2/campaigns` 404 that
    // this page replaces had no error branch at all, so a failed fetch rendered
    // "No campaigns yet" with a working "New Campaign" button — indistinguishable
    // from a genuinely empty vault, and the reason the dead route survived three
    // audits behind a green suite.
    const { data: worlds = [], isLoading, isError, error, refetch } = useWorlds();
    const createMutation = useCreateWorld();
    const updateMutation = useUpdateWorld();
    const deleteMutation = useDeleteWorld();
    const { confirm } = useConfirmation();
    const navigate = useNavigate();

    const filteredWorlds = useMemo(() => {
        if (!searchQuery.trim()) return worlds;
        const q = searchQuery.toLowerCase();
        return worlds.filter(w =>
            w.name?.toLowerCase().includes(q) ||
            (w.description && w.description.toLowerCase().includes(q))
        );
    }, [worlds, searchQuery]);

    const { realWorlds, bucketWorlds } = useMemo(() => {
        const real = [];
        const bucket = [];
        for (const w of filteredWorlds) {
            if (w.is_bucket || (w.name || '').trim().toLowerCase().startsWith('freeform')) {
                bucket.push(w);
            } else {
                real.push(w);
            }
        }
        return { realWorlds: real, bucketWorlds: bucket };
    }, [filteredWorlds]);

    const resetForm = () => {
        setForm({ ...DEFAULT_FORM, calendar: resolveCalendar(null) });
        setEditingWorld(null);
        setShowForm(false);
    };

    const handleSave = async () => {
        if (!form.name.trim()) {
            toast.error('Name is required');
            return;
        }
        try {
            // Name and description only. Membership is `member.world_id`, owned
            // by the member and written from its own page — this route used to
            // accept four id lists, which is what let a world and its members
            // disagree about who was in it.
            const payload = {
                name: form.name.trim(),
                description: form.description,
                calendar: {
                    day_noun: form.calendar_day_noun.trim() || form.calendar?.day_noun || 'Day',
                    era_name: form.calendar_era_name.trim() || form.calendar?.era_name || null,
                    epoch_year: form.calendar?.epoch_year ?? 1,
                    epoch_day_index: form.calendar?.epoch_day_index ?? 0,
                    days_per_year: form.calendar?.days_per_year ?? 360,
                    hours_per_day: form.calendar?.hours_per_day ?? 24,
                    minutes_per_hour: form.calendar?.minutes_per_hour ?? 60,
                    phases: form.calendar?.phases || [],
                },
            };
            if (editingWorld) {
                await updateMutation.mutateAsync({ id: editingWorld.id, ...payload });
                toast.success('World updated');
            } else {
                await createMutation.mutateAsync(payload);
                toast.success('World created');
            }
            resetForm();
        } catch {
            toast.error('Failed to save world');
        }
    };

    const handleEdit = (world) => {
        setEditingWorld(world);
        setForm({
            name: world.name || '',
            description: world.description || '',
            calendar_day_noun: world.calendar?.day_noun || '',
            calendar_phases: '',
            calendar_era_name: world.calendar?.era_name || '',
            calendar: resolveCalendar(world),
        });
        setShowForm(true);
    };

    const handleDelete = async (world) => {
        const ok = await confirm({
            title: 'Delete World',
            message: `Are you sure you want to delete "${world.name}"?`,
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) return;
        try {
            await deleteMutation.mutateAsync(world.id);
            toast.success('World deleted');
        } catch {
            toast.error('Failed to delete world');
        }
    };

    return (
        <RoleplayPageShell
            title="Worlds"
            description="Organize your characters, chats, stories, and locations into worlds."
            icon={Globe2}
            actions={
                <>
                    <button
                        onClick={() => navigate('/world-architect?tab=card')}
                        className="flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/15 px-3.5 py-2 font-medium text-emerald-300 transition hover:bg-emerald-500/25"
                    >
                        <Wand2 size={16} /> Import a card
                    </button>
                    <button
                        onClick={() => { resetForm(); setShowForm(true); }}
                        className="flex items-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 font-medium text-slate-950 transition hover:bg-cyan-400"
                    >
                        <Plus size={16} /> New World
                    </button>
                </>
            }
        >

            <div className="mb-6">
                <div className="relative max-w-md">
                    <Search className="absolute left-3 top-1/2 -translate-y-2xl -translate-y-1/2 text-gray-400" size={18} />
                    <input
                        type="text"
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        aria-label="Search worlds" placeholder="Search worlds..."
                        className="w-full pl-10 pr-4 py-2.5 bg-gray-800/60 border border-white/10 rounded-lg text-white placeholder-gray-500 focus:outline-none focus:border-blue-500/50"
                    />
                </div>
            </div>

            {isError ? (
                <div role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 p-6 flex items-start gap-3">
                    <AlertTriangle className="text-red-400 shrink-0 mt-0.5" size={20} />
                    <div className="flex-1">
                        <h3 className="font-semibold text-red-300">Could not load your worlds</h3>
                        <p className="text-sm text-red-200/70 mt-1 break-words">
                            {error?.message || 'The request failed.'} This is not the same as having no worlds —
                            nothing below is a real list until this succeeds.
                        </p>
                        <button
                            onClick={() => refetch()}
                            className="mt-3 px-4 py-2 rounded-lg bg-red-500/20 border border-red-500/40 text-red-200 text-sm font-medium hover:bg-red-500/30 transition-colors"
                        >
                            Try again
                        </button>
                    </div>
                </div>
            ) : isLoading ? (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    {[1, 2, 3, 4].map(i => (
                        <div key={i} className="p-4 rounded-xl border border-white/10 bg-gray-800/40 animate-pulse">
                            <div className="flex justify-between items-start mb-3">
                                <div className="flex items-center gap-3">
                                    <div className="w-10 h-10 rounded-lg bg-gray-700" />
                                    <div>
                                        <div className="h-5 bg-gray-700 rounded w-32 mb-1" />
                                        <div className="h-4 bg-gray-700 rounded w-20" />
                                    </div>
                                </div>
                            </div>
                            <div className="h-4 bg-gray-700 rounded w-full mb-2" />
                            <div className="h-4 bg-gray-700 rounded w-5/6" />
                        </div>
                    ))}
                </div>
            ) : filteredWorlds.length === 0 ? (
                <EmptyState
                    type="roleplay"
                    icon={Globe2}
                    title="No worlds yet"
                    description="Import a SillyTavern card or create your first world to start living in it."
                    primaryLabel="New World"
                    onAction={() => { resetForm(); setShowForm(true); }}
                />
            ) : (
                <div className="space-y-8">
                    {(() => {
                        const runCount = (w) => ((w.counts?.chats ?? w.chat_count ?? 0) + (w.counts?.stories ?? w.story_count ?? 0));
                        const activeWorlds = realWorlds.filter((w) => runCount(w) > 0);
                        const shelfWorlds = realWorlds.filter((w) => runCount(w) === 0);
                        const renderCard = (world) => (
                            <WorldCard
                                key={world.id}
                                world={world}
                                onEdit={handleEdit}
                                onDelete={handleDelete}
                                onOpen={setSelectedWorld}
                                onOpenHub={() => navigate(`/worlds/${world.id}`)}
                                onResume={() => {
                                    const path = ownerPath(world.resume);
                                    if (path) navigate(path);
                                }}
                                onEnterWorld={() => setEnterWorldConfig({ worldId: world.id, mode: 'chat' })}
                            />
                        );
                        if (activeWorlds.length === 0 || shelfWorlds.length === 0) {
                            return (
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    {realWorlds.map(renderCard)}
                                </div>
                            );
                        }
                        return (
                            <>
                                <section className="space-y-3">
                                    <h2 className="text-xs font-semibold uppercase tracking-wider text-cyan-300">
                                        Active Worlds ({activeWorlds.length})
                                    </h2>
                                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                        {activeWorlds.map(renderCard)}
                                    </div>
                                </section>
                                <section className="space-y-3">
                                    <h2 className="text-xs font-semibold uppercase tracking-wider text-gray-400">
                                        World Shelf ({shelfWorlds.length})
                                    </h2>
                                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                        {shelfWorlds.map(renderCard)}
                                    </div>
                                </section>
                            </>
                        );
                    })()}

                    {bucketWorlds.length > 0 && (
                        <div className="rounded-xl border border-white/10 bg-gray-900/40 overflow-hidden">
                            <button
                                type="button"
                                onClick={() => setShowLegacyBucket((v) => !v)}
                                className="w-full flex items-center justify-between px-4 py-3 text-xs font-medium text-gray-400 hover:text-white hover:bg-white/5 transition-colors"
                            >
                                <span>Unassigned / Legacy Bucket ({bucketWorlds.length})</span>
                                <ChevronRight size={14} className={showLegacyBucket ? 'rotate-90 transition-transform' : 'transition-transform'} />
                            </button>
                            {showLegacyBucket && (
                                <div className="p-4 pt-2 border-t border-white/5 grid grid-cols-1 md:grid-cols-2 gap-4">
                                    {bucketWorlds.map((world) => (
                                        <WorldCard
                                            key={world.id}
                                            world={world}
                                            onEdit={handleEdit}
                                            onDelete={handleDelete}
                                            onOpen={setSelectedWorld}
                                            onOpenHub={() => navigate(`/worlds/${world.id}`)}
                                            onResume={() => {
                                                const path = ownerPath(world.resume);
                                                if (path) navigate(path);
                                            }}
                                            onEnterWorld={() => setEnterWorldConfig({ worldId: world.id, mode: 'chat' })}
                                        />
                                    ))}
                                </div>
                            )}
                        </div>
                    )}
                </div>
            )}

            {enterWorldConfig && (
                <EnterWorldModal
                    isOpen={Boolean(enterWorldConfig)}
                    initialWorldId={enterWorldConfig.worldId}
                    initialMode={enterWorldConfig.mode}
                    onClose={() => setEnterWorldConfig(null)}
                />
            )}

            <AnimatePresence>
                {showForm && (
                    <WorldFormModal
                        world={editingWorld}
                        form={form}
                        setForm={setForm}
                        onSave={handleSave}
                        onClose={resetForm}
                        isSubmitting={createMutation.isPending || updateMutation.isPending}
                    />
                )}
            </AnimatePresence>

            <AnimatePresence>
                {selectedWorld && (
                    <WorldDashboardModal
                        worldId={selectedWorld.id}
                        worldPreview={selectedWorld}
                        onClose={() => setSelectedWorld(null)}
                        onEnterWorld={(mode = 'chat') => {
                            const id = selectedWorld.id;
                            setSelectedWorld(null);
                            setEnterWorldConfig({ worldId: id, mode });
                        }}
                        onNavigate={(path, state) => { setSelectedWorld(null); navigate(path, state ? { state } : undefined); }}
                    />
                )}
            </AnimatePresence>
        </RoleplayPageShell>
    );
}

function WorldCard({ world, onEdit, onDelete, onOpen, onOpenHub, onResume, onEnterWorld }) {
    const cal = resolveCalendar(world);
    const resumePath = world.resume?.played_at ? ownerPath(world.resume) : null;
    const resumeClock = resumePath
        ? formatWorldClock(
            cal,
            world.resume.day ?? world.resume.world_clock?.day ?? 1,
            world.resume.tick ?? world.resume.world_clock?.tick ?? null,
            world.resume.phase ?? world.resume.world_clock?.phase
        )
        : null;
    const coverSrc = (world.resolved_cover_image_path || world.cover_image_path)
        ? assetUrl(world.resolved_cover_image_path || world.cover_image_path)
        : null;
    const previewAvatars = world.preview_avatars || [];
    return (
        <motion.div
            layout
            onClick={() => onOpen(world)}
            className="rounded-2xl border border-white/10 bg-gray-900/60 hover:bg-gray-800/70 hover:border-cyan-400/30 transition-all group cursor-pointer overflow-hidden flex flex-col"
        >
            <div className="relative h-36 w-full overflow-hidden bg-gradient-to-br from-slate-800 via-indigo-950/70 to-cyan-950/60">
                {coverSrc ? (
                    <img src={coverSrc} alt={world.name} className="w-full h-full object-cover object-[50%_24%] group-hover:scale-105 transition-transform duration-500" />
                ) : (
                    <div className="absolute inset-0 opacity-40 bg-[radial-gradient(circle_at_25%_25%,rgba(34,211,238,0.35),transparent_55%),radial-gradient(circle_at_80%_75%,rgba(168,85,247,0.3),transparent_50%)]" />
                )}
                <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/45 to-transparent" />
                {previewAvatars.length > 0 && (
                    <div className="absolute top-2.5 left-3 flex -space-x-2">
                        {previewAvatars.slice(0, 4).map((a) => (
                            <div
                                key={a.id}
                                title={a.name}
                                className="w-7 h-7 rounded-full border-2 border-gray-950 overflow-hidden bg-gray-800 flex items-center justify-center text-2xs font-bold text-cyan-200 shadow"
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
                <div className="absolute top-2.5 right-2.5 flex items-center gap-1 opacity-100 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity">
                    <button onClick={(e) => { e.stopPropagation(); onOpen(world); }} className="p-1.5 bg-gray-950/70 backdrop-blur text-gray-300 hover:text-cyan-300 rounded-lg border border-white/10" title="Open">
                        <ChevronRight size={13} />
                    </button>
                    <button onClick={(e) => { e.stopPropagation(); onEdit(world); }} className="p-1.5 bg-gray-950/70 backdrop-blur text-gray-300 hover:text-white rounded-lg border border-white/10" title="Edit">
                        <Edit3 size={13} />
                    </button>
                    <button onClick={(e) => { e.stopPropagation(); onDelete(world); }} className="p-1.5 bg-gray-950/70 backdrop-blur text-gray-300 hover:text-red-400 rounded-lg border border-white/10" title="Delete">
                        <Trash2 size={13} />
                    </button>
                </div>
                <div className="absolute bottom-2.5 left-4 right-4 flex items-end justify-between gap-2">
                    <div className="min-w-0">
                        <h3 className="font-bold text-base text-white line-clamp-2 sm:truncate drop-shadow">{world.name}</h3>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                        {onEnterWorld && (
                            <button
                                type="button"
                                onClick={(e) => { e.stopPropagation(); onEnterWorld(); }}
                                className="px-2.5 py-1 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-2xs font-bold text-gray-950 shadow transition-colors"
                            >
                                New life
                            </button>
                        )}
                        {onOpenHub && (
                            <button
                                type="button"
                                onClick={(e) => { e.stopPropagation(); onOpenHub(); }}
                                className="px-2.5 py-1 rounded-lg bg-gray-950/70 hover:bg-gray-900 border border-white/20 text-2xs font-semibold text-gray-100 backdrop-blur transition-colors"
                            >
                                Hub
                            </button>
                        )}
                    </div>
                </div>
            </div>
            <div className="p-4 flex-1 flex flex-col justify-between gap-3">
                {world.description && (
                    <p className="text-xs text-gray-400 line-clamp-2"><MacroText text={world.description} ctx={buildMacroCtx({})} /></p>
                )}
                {resumePath && (
                    <button
                        type="button"
                        onClick={(e) => { e.stopPropagation(); onResume?.(); }}
                        aria-label={`Resume ${world.resume.name || world.name}`}
                        className="w-full rounded-xl border border-cyan-400/25 bg-cyan-950/20 px-3 py-2 text-left transition hover:border-cyan-300/50 hover:bg-cyan-950/35 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                    >
                        <span className="block truncate text-xs font-semibold text-cyan-100">Resume · {world.resume.name || 'Last played'}</span>
                        <span className="mt-0.5 block truncate text-2xs text-cyan-100/65">
                            {[world.resume.persona_name || 'Traveler', world.resume.location, resumeClock].filter(Boolean).join(' · ')}
                        </span>
                    </button>
                )}
                <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="flex items-center gap-3 text-xs text-gray-400">
                        {(world.entity_counts?.total ?? world.counts?.Character ?? 0) > 0 && (
                            <span
                                className="flex items-center gap-1"
                                title={world.entity_counts
                                    ? `${world.entity_counts.main} main · ${world.entity_counts.role} locals · ${world.entity_counts.system} systems`
                                    : `${world.counts.Character} characters`}
                            >
                                <Users size={12} className="text-purple-400" />
                                {world.entity_counts
                                    ? `${world.entity_counts.main}${world.entity_counts.role > 0 || world.entity_counts.system > 0 ? `+${world.entity_counts.role + world.entity_counts.system}` : ''}`
                                    : world.counts.Character}
                            </span>
                        )}
                        {world.counts?.Story > 0 && (
                            <span className="flex items-center gap-1"><BookOpen size={12} className="text-emerald-400" /> {world.counts.Story}</span>
                        )}
                        {world.counts?.Chat > 0 && (
                            <span className="flex items-center gap-1"><MessageSquare size={12} className="text-cyan-400" /> {world.counts.Chat}</span>
                        )}
                        {world.counts?.Location > 0 && (
                            <span className="flex items-center gap-1"><MapPin size={12} className="text-amber-400" /> {world.counts.Location}</span>
                        )}
                    </div>
                    <div className="flex items-center gap-1.5 text-2xs text-slate-400" data-testid="world-calendar-ribbon">
                        <span className="inline-block h-1.5 w-1.5 rounded-full bg-cyan-400/70" />
                        {cal.era_name ? `${cal.era_name} · ` : ''}
                        {cal.hours_per_day}h days · {cal.phases.length} phases
                        {cal.days_per_year ? ` · ${cal.days_per_year}-day years` : ''}
                    </div>
                </div>
            </div>
        </motion.div>
    );
}

function WorldFormModal({ world, form, setForm, onSave, onClose, isSubmitting }) {
    // ModalOverlay owns Escape + backdrop click.
    return (
        <ModalOverlay onClose={onClose} className="z-50 bg-black/60 backdrop-blur-sm">
            <motion.div
                role="dialog"
                aria-modal="true"
                aria-label={world ? 'Edit World' : 'New World'}
                initial={{ opacity: 0, scale: 0.95, y: 10 }}
                animate={{ opacity: 1, scale: 1, y: 0 }}
                exit={{ opacity: 0, scale: 0.95, y: 10 }}
                className="bg-gray-900 border border-white/10 rounded-2xl p-6 w-full max-w-lg shadow-2xl max-h-[80vh] overflow-y-auto"
            >
                <div className="flex items-center justify-between mb-4">
                    <h2 className="text-lg font-semibold text-white">
                        {world ? 'Edit World' : 'New World'}
                    </h2>
                    <button onClick={onClose} aria-label={world ? 'Cancel editing world' : 'Close world form'} className="text-gray-400 hover:text-white">
                        <X size={20} />
                    </button>
                </div>
                {FORM_FIELDS.filter((field) => field.key !== 'calendar_phases').map(field => (
                    <div key={field.key}>
                        <label htmlFor={`world-field-${field.key}`} className="block text-sm font-medium text-gray-300 mb-1">{field.label}{field.required && '*'}</label>
                        {field.type === 'textarea' ? (
                            <MacroTextarea
                                id={`world-field-${field.key}`}
                                value={form[field.key] || ''}
                                onChange={(value) => setForm(f => ({ ...f, [field.key]: value }))}
                                placeholder={field.placeholder}
                                rows={3}
                                ctx={buildMacroCtx({})}
                                ariaLabel={field.label}
                            />
                        ) : (
                            <input
                                id={`world-field-${field.key}`}
                                type={field.type}
                                className="w-full px-3 py-2 bg-gray-800 border border-gray-600 rounded-lg text-white placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
                                value={form[field.key] || ''}
                                onChange={(e) => setForm(f => ({ ...f, [field.key]: e.target.value }))}
                                placeholder={field.placeholder}
                            />
                        )}
                    </div>
                ))}
                <div className="mt-3">
                    <div className="block text-sm font-medium text-gray-300 mb-1">Calendar &amp; day shape</div>
                    <CalendarStripEditor
                        value={{
                            ...(form.calendar || {}),
                            day_noun: form.calendar_day_noun || form.calendar?.day_noun,
                        }}
                        onChange={(calendar) => setForm((f) => ({ ...f, calendar }))}
                    />
                </div>
                <div className="flex gap-2 justify-end mt-4">
                    <button onClick={onClose} className="px-4 py-2 text-gray-400 hover:text-white transition-colors">
                        Cancel
                    </button>
                    <button
                        onClick={onSave}
                        disabled={isSubmitting}
                        className="px-4 py-2 bg-blue-600 text-white rounded-lg font-medium hover:bg-blue-700 disabled:opacity-50 transition-colors"
                    >
                        {world ? 'Update' : 'Create'}
                    </button>
                </div>
            </motion.div>
        </ModalOverlay>
    );
}

function WorldDashboardModal({ worldId, worldPreview, onClose, onEnterWorld, onNavigate }) {
    const { data, isLoading, isError } = useWorldDashboard(worldId);
    const [descExpanded, setDescExpanded] = useState(false);

    const world = data?.world || worldPreview || null;
    const cal = useMemo(() => resolveCalendar(world), [world]);
    const coverPath =
        data?.resolved_cover_image_path ||
        data?.world?.cover_image_path ||
        worldPreview?.resolved_cover_image_path ||
        worldPreview?.cover_image_path ||
        null;
    const coverSrc = coverPath ? assetUrl(coverPath) : null;

    const characters = data?.characters || [];
    const locations = data?.locations || [];
    const chats = data?.chats || [];
    const stories = data?.stories || [];
    const descriptionText = world?.description || '';
    const isLongDescription = descriptionText.length > 220 || descriptionText.includes('\n');

    // ModalOverlay owns Escape + backdrop click.
    return (
        <ModalOverlay onClose={onClose} className="z-50 bg-black/70 backdrop-blur-sm p-3 sm:p-6">
            <motion.div
                role="dialog"
                aria-modal="true"
                aria-label="World dashboard"
                initial={{ opacity: 0, scale: 0.96, y: 12 }}
                animate={{ opacity: 1, scale: 1, y: 0 }}
                exit={{ opacity: 0, scale: 0.96, y: 12 }}
                className="bg-gray-950 border border-white/10 rounded-2xl w-full max-w-5xl shadow-2xl max-h-[88vh] overflow-hidden flex flex-col"
            >
                {/* Hero Cover Banner */}
                <div className="relative h-44 sm:h-52 w-full shrink-0 overflow-hidden bg-gradient-to-br from-slate-900 via-indigo-950/80 to-cyan-950/70">
                    {coverSrc ? (
                        <img
                            src={coverSrc}
                            alt={world?.name || 'World cover'}
                            className="w-full h-full object-cover"
                        />
                    ) : (
                        <div className="absolute inset-0 opacity-50 bg-[radial-gradient(circle_at_20%_25%,rgba(34,211,238,0.35),transparent_55%),radial-gradient(circle_at_80%_75%,rgba(168,85,247,0.3),transparent_50%)]" />
                    )}
                    <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/55 to-black/20" />

                    {/* Top controls */}
                    <div className="absolute top-3 right-3 flex items-center gap-2">
                        <button
                            type="button"
                            onClick={() => onNavigate(`/worlds/${worldId}`)}
                            className="px-3 py-1.5 rounded-lg bg-gray-950/70 hover:bg-gray-900 border border-white/15 text-xs font-medium text-gray-200 backdrop-blur transition-colors flex items-center gap-1.5"
                        >
                            <Globe2 size={13} className="text-cyan-300" /> Full World Hub
                        </button>
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label="Close world dashboard"
                            className="p-1.5 rounded-lg bg-gray-950/70 hover:bg-gray-900 border border-white/15 text-gray-300 hover:text-white backdrop-blur transition-colors"
                        >
                            <X size={18} />
                        </button>
                    </div>

                    {/* Title & Calendar over banner */}
                    <div className="absolute bottom-4 left-6 right-6">
                        <div className="flex items-center gap-2 text-2xs text-cyan-200/80 mb-1">
                            <span className="inline-block h-1.5 w-1.5 rounded-full bg-cyan-400" />
                            <span>
                                {cal.era_name ? `${cal.era_name} · ` : ''}
                                {cal.hours_per_day}h days · {cal.phases.length} phases
                            </span>
                        </div>
                        <h2 className="text-2xl sm:text-3xl font-bold text-white tracking-tight drop-shadow">
                            {world?.name || 'World Dashboard'}
                        </h2>
                    </div>
                </div>

                {/* Scrollable Body */}
                <div className="flex-1 overflow-y-auto p-6 space-y-6">
                    {/* Clamped Description + Action Bar */}
                    <div className="space-y-4">
                        {descriptionText && (
                            <div>
                                <p className={`text-sm text-gray-300/90 leading-relaxed ${descExpanded ? '' : 'line-clamp-3'}`}>
                                    <MacroText text={descriptionText} ctx={buildMacroCtx({})} />
                                </p>
                                {isLongDescription && (
                                    <button
                                        type="button"
                                        onClick={() => setDescExpanded((v) => !v)}
                                        className="mt-1 text-xs font-medium text-cyan-400 hover:text-cyan-300 transition-colors"
                                    >
                                        {descExpanded ? 'Show less' : 'Read more'}
                                    </button>
                                )}
                            </div>
                        )}

                        {/* One primary button (New Chat), the rest secondary */}
                        <div className="flex flex-wrap items-center gap-2">
                            <button
                                type="button"
                                onClick={() => onEnterWorld ? onEnterWorld('chat') : onNavigate('/chat', { worldId, newChat: true })}
                                className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold bg-cyan-500 text-slate-950 rounded-lg hover:bg-cyan-400 shadow-sm shadow-cyan-500/20 transition-colors"
                            >
                                <MessageSquare size={14} /> New Chat
                            </button>
                            <button
                                type="button"
                                onClick={() => onEnterWorld ? onEnterWorld('story') : onNavigate('/story', { worldId, newStory: true })}
                                className="flex items-center gap-1.5 px-3 py-2 text-xs font-medium bg-white/5 border border-white/10 text-gray-200 rounded-lg hover:bg-white/10 transition-colors"
                            >
                                <BookOpen size={13} className="text-emerald-400" /> New Story
                            </button>
                            <button
                                type="button"
                                onClick={() => onNavigate(`/worlds/${worldId}`, { tab: 'cast' })}
                                className="flex items-center gap-1.5 px-3 py-2 text-xs font-medium bg-white/5 border border-white/10 text-gray-300 rounded-lg hover:bg-white/10 transition-colors"
                            >
                                <Plus size={13} className="text-purple-400" /> New Character
                            </button>
                            <button
                                type="button"
                                onClick={() => onNavigate(`/worlds/${worldId}`, { tab: 'atlas' })}
                                className="flex items-center gap-1.5 px-3 py-2 text-xs font-medium bg-white/5 border border-white/10 text-gray-300 rounded-lg hover:bg-white/10 transition-colors"
                            >
                                <Plus size={13} className="text-amber-400" /> New Location
                            </button>
                        </div>
                    </div>

                    {isLoading ? (
                        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
                            <div className="lg:col-span-7 space-y-4">
                                <div className="h-32 bg-gray-900/60 rounded-xl border border-white/5 animate-pulse" />
                                <div className="h-32 bg-gray-900/60 rounded-xl border border-white/5 animate-pulse" />
                            </div>
                            <div className="lg:col-span-5 space-y-3">
                                <div className="h-14 bg-gray-900/60 rounded-xl border border-white/5 animate-pulse" />
                                <div className="h-14 bg-gray-900/60 rounded-xl border border-white/5 animate-pulse" />
                                <div className="h-14 bg-gray-900/60 rounded-xl border border-white/5 animate-pulse" />
                            </div>
                        </div>
                    ) : isError ? (
                        <p role="alert" className="text-sm text-red-300">
                            Could not load this world's contents. The counts below would be a guess, so they are not shown.
                        </p>
                    ) : (
                        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
                            {/* Left Column: Visual Cast & Locations */}
                            <div className="lg:col-span-7 space-y-5">
                                <CharactersGridSection
                                    characters={characters}
                                    onSelect={() => onNavigate(`/worlds/${worldId}`, { tab: 'cast' })}
                                    onAdd={() => onNavigate(`/worlds/${worldId}`, { tab: 'cast' })}
                                />
                                <LocationsGridSection
                                    locations={locations}
                                    onSelect={() => onNavigate(`/worlds/${worldId}`, { tab: 'atlas' })}
                                    onAdd={() => onNavigate(`/worlds/${worldId}`, { tab: 'atlas' })}
                                />
                            </div>

                            {/* Right Column: Chats, Stories, Timelines, Crossovers */}
                            <div className="lg:col-span-5 space-y-3">
                                <CompactSessionSection
                                    title="Chats"
                                    icon={MessageSquare}
                                    accentClass="text-cyan-400"
                                    items={chats}
                                    emptyActionLabel="Start a chat"
                                    onEmptyAction={() => onEnterWorld ? onEnterWorld('chat') : onNavigate('/chat', { worldId, newChat: true })}
                                    onSelect={(id) => onNavigate(ownerPath({ chat_id: id }))}
                                />
                                <CompactSessionSection
                                    title="Stories"
                                    icon={BookOpen}
                                    accentClass="text-emerald-400"
                                    items={stories}
                                    emptyActionLabel="Start a story"
                                    onEmptyAction={() => onEnterWorld ? onEnterWorld('story') : onNavigate('/story', { worldId, newStory: true })}
                                    onSelect={(id) => onNavigate(ownerPath({ story_id: id }))}
                                />
                                <WorldTimelinesSection
                                    worldId={worldId}
                                    onNavigate={onNavigate}
                                    onStartOne={() => onEnterWorld ? onEnterWorld('chat') : onNavigate('/chat', { worldId, newChat: true })}
                                />
                                <WorldCrossoversSection worldId={worldId} />
                            </div>
                        </div>
                    )}
                </div>
            </motion.div>
        </ModalOverlay>
    );
}

function CharactersGridSection({ characters, onSelect, onAdd }) {
    if (characters.length === 0) {
        return (
            <div className="flex items-center justify-between gap-3 px-4 py-3 rounded-xl border border-white/10 bg-gray-900/50">
                <div className="flex items-center gap-2 text-xs text-gray-400 min-w-0">
                    <Users size={14} className="text-purple-400 shrink-0" />
                    <span className="font-medium text-gray-200">Characters (0)</span>
                    <span className="text-gray-600" aria-hidden="true">·</span>
                    <span className="text-gray-500">None yet</span>
                </div>
                <button
                    type="button"
                    onClick={onAdd}
                    className="shrink-0 px-2.5 py-1 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-2xs font-medium text-purple-300 transition-colors"
                >
                    + Add character
                </button>
            </div>
        );
    }

    return (
        <div className="space-y-2.5">
            <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold text-gray-200 flex items-center gap-2">
                    <Users size={14} className="text-purple-400" /> Characters ({characters.length})
                </h3>
                {characters.length > 6 && (
                    <span className="text-2xs text-gray-500">Showing 6 of {characters.length}</span>
                )}
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                {characters.slice(0, 6).map((char) => {
                    const tagline = char.summary || char.personality || char.description || char.default_location || 'Character';
                    return (
                        <button
                            key={char.id}
                            type="button"
                            onClick={() => onSelect(char.id)}
                            className="flex items-center gap-3 p-2.5 rounded-xl border border-white/10 bg-gray-900/60 hover:bg-gray-800/80 hover:border-purple-400/30 transition-all text-left group"
                        >
                            <div className="w-12 h-12 rounded-xl overflow-hidden bg-gray-800 border border-white/10 shrink-0 flex items-center justify-center text-sm font-bold text-purple-300">
                                {char.avatar_path ? (
                                    <img
                                        src={`/api/v2/characters/${char.id}/avatar`}
                                        alt={char.name}
                                        className="w-full h-full object-cover object-top group-hover:scale-105 transition-transform duration-300"
                                    />
                                ) : (
                                    (char.name || '?')[0]
                                )}
                            </div>
                            <div className="min-w-0 flex-1">
                                <div className="text-sm font-semibold text-white truncate group-hover:text-cyan-200 transition-colors">
                                    {char.name}
                                </div>
                                <p className="text-xs text-gray-400 truncate mt-0.5">
                                    {tagline}
                                </p>
                            </div>
                        </button>
                    );
                })}
            </div>
        </div>
    );
}

function LocationsGridSection({ locations, onSelect, onAdd }) {
    if (locations.length === 0) {
        return (
            <div className="flex items-center justify-between gap-3 px-4 py-3 rounded-xl border border-white/10 bg-gray-900/50">
                <div className="flex items-center gap-2 text-xs text-gray-400 min-w-0">
                    <MapPin size={14} className="text-amber-400 shrink-0" />
                    <span className="font-medium text-gray-200">Locations (0)</span>
                    <span className="text-gray-600" aria-hidden="true">·</span>
                    <span className="text-gray-500">None yet</span>
                </div>
                <button
                    type="button"
                    onClick={onAdd}
                    className="shrink-0 px-2.5 py-1 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-2xs font-medium text-amber-300 transition-colors"
                >
                    + Add location
                </button>
            </div>
        );
    }

    return (
        <div className="space-y-2.5">
            <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold text-gray-200 flex items-center gap-2">
                    <MapPin size={14} className="text-amber-400" /> Locations ({locations.length})
                </h3>
                {locations.length > 6 && (
                    <button
                        type="button"
                        onClick={onSelect}
                        className="text-2xs text-cyan-400 hover:text-cyan-300 transition-colors"
                    >
                        View all {locations.length} →
                    </button>
                )}
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                {locations.slice(0, 6).map((loc) => (
                    <button
                        key={loc.id}
                        type="button"
                        onClick={onSelect}
                        className="relative h-24 rounded-xl overflow-hidden border border-white/10 bg-gradient-to-br from-slate-800 via-gray-900 to-amber-950/40 hover:border-amber-400/40 transition-all text-left group"
                    >
                        {loc.image_path ? (
                            <img
                                src={assetUrl(loc.image_path)}
                                alt={loc.name}
                                className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                            />
                        ) : (
                            <div className="w-full h-full flex items-center justify-center opacity-25">
                                <MapPin size={22} className="text-amber-300" />
                            </div>
                        )}
                        <div className="absolute inset-0 bg-gradient-to-t from-gray-950/90 via-gray-950/35 to-transparent" />
                        <div className="absolute bottom-2 left-2.5 right-2.5">
                            <div className="text-xs font-semibold text-white line-clamp-2 drop-shadow">
                                {loc.name}
                            </div>
                        </div>
                    </button>
                ))}
            </div>
        </div>
    );
}

function CompactSessionSection({ title, icon: Icon, accentClass, items, emptyActionLabel, onEmptyAction, onSelect }) {
    if (items.length === 0) {
        return (
            <div className="flex items-center justify-between gap-3 px-4 py-3 rounded-xl border border-white/10 bg-gray-900/50">
                <div className="flex items-center gap-2 text-xs text-gray-400 min-w-0">
                    <Icon size={14} className={`${accentClass} shrink-0`} />
                    <span className="font-medium text-gray-200">{title} (0)</span>
                    <span className="text-gray-600" aria-hidden="true">·</span>
                    <span className="text-gray-500">None yet</span>
                </div>
                <button
                    type="button"
                    onClick={onEmptyAction}
                    className="shrink-0 px-2.5 py-1 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-2xs font-medium text-cyan-300 transition-colors"
                >
                    {emptyActionLabel}
                </button>
            </div>
        );
    }

    return (
        <div className="p-4 bg-gray-900/60 border border-white/10 rounded-xl">
            <div className="flex items-center justify-between mb-2.5">
                <h3 className="text-sm font-semibold text-gray-200 flex items-center gap-2">
                    <Icon size={14} className={accentClass} /> {title} ({items.length})
                </h3>
                <button
                    type="button"
                    onClick={onEmptyAction}
                    className="text-2xs text-cyan-400 hover:text-cyan-300 transition-colors"
                >
                    + New
                </button>
            </div>
            <div className="space-y-1.5">
                {items.slice(0, 5).map((item, idx) => (
                    <button
                        key={item.id || idx}
                        type="button"
                        onClick={() => onSelect(item.id)}
                        className="w-full flex items-center justify-between gap-2 text-left text-xs text-gray-300 hover:text-white px-2.5 py-2 rounded-lg bg-gray-800/40 hover:bg-gray-800 transition-colors"
                    >
                        <span className="truncate font-medium">{item.name || item.title || item.id.slice(0, 8)}</span>
                        <ChevronRight size={13} className="text-gray-500 shrink-0" />
                    </button>
                ))}
                {items.length > 5 && (
                    <p className="text-2xs text-gray-500 pt-1">+{items.length - 5} more</p>
                )}
            </div>
        </div>
    );
}


function WorldCrossoversSection({ worldId }) {
    const { data: grants = [], isLoading, isError } = useWorldCrossovers(worldId);
    const deleteCrossover = useDeleteCrossover();
    const { confirm } = useConfirmation();

    const handleRevoke = async (grant) => {
        const accepted = await confirm({
            title: 'Revoke crossover?',
            message: `Content from '${grant.other_world_name || grant.other_world_id}' will no longer be usable in this world. Chats keep working until their next save, which will then require a new grant.`,
            confirmText: 'Revoke',
            isDangerous: true,
        });
        if (!accepted) return;
        try {
            await deleteCrossover.mutateAsync({ world_id: worldId, edge_id: grant.id });
            toast.success('Crossover revoked');
        } catch {
            toast.error('Failed to revoke crossover');
        }
    };

    if (!isLoading && !isError && grants.length === 0) {
        return (
            <div className="flex items-center justify-between gap-3 px-4 py-3 rounded-xl border border-white/10 bg-gray-900/40" data-testid="world-crossovers">
                <div className="flex items-center gap-2 text-xs text-gray-400 min-w-0">
                    <Globe2 size={14} className="text-gray-500 shrink-0" />
                    <span className="font-medium text-gray-300">Crossovers (0)</span>
                    <span className="text-gray-500 truncate">· Isolated world</span>
                </div>
            </div>
        );
    }

    return (
        <div className="p-4 bg-gray-900/60 border border-white/10 rounded-xl" data-testid="world-crossovers">
            <h3 className="text-sm font-semibold text-gray-200 mb-2.5 flex items-center gap-2">
                <Globe2 size={14} /> Crossovers ({grants.length})
            </h3>
            {isLoading ? (
                <p className="text-xs text-gray-500">Loading…</p>
            ) : isError ? (
                <p className="text-xs text-red-300">Could not load crossovers.</p>
            ) : (
                <div className="space-y-2">
                    {grants.map((grant) => (
                        <div key={grant.id} className="flex items-center justify-between gap-3 text-xs text-gray-300 bg-gray-800/60 rounded-lg px-3 py-2">
                            <span className="min-w-0 truncate">
                                {grant.direction === 'outgoing'
                                    ? <>This world's content may be used in <span className="text-white">{grant.other_world_name || grant.other_world_id}</span></>
                                    : <><span className="text-white">{grant.other_world_name || grant.other_world_id}</span>'s content may be used here</>}
                                {grant.label ? <span className="text-gray-500"> · {grant.label}</span> : null}
                            </span>
                            <button
                                type="button"
                                onClick={() => handleRevoke(grant)}
                                disabled={deleteCrossover.isPending}
                                className="shrink-0 text-red-300 hover:text-red-200 disabled:opacity-40"
                            >
                                Revoke
                            </button>
                        </div>
                    ))}
                </div>
            )}
        </div>
    );
}

function WorldTimelinesSection({ worldId, onNavigate, onStartOne }) {
    const { data, isLoading, isError } = useWorldTimelines(worldId);
    const timelines = useMemo(() => data?.timelines || [], [data]);
    const cal = useMemo(() => resolveCalendar(data?.calendar ? { calendar: data.calendar } : null), [data]);

    // Fork depth by lineage: indent a lane by how many forks separate it
    // from a root timeline. Cycles cannot exist (a fork points at an older
    // row), but the walk is still bounded so a corrupt pointer cannot hang
    // the page.
    const depthById = useMemo(() => {
        const byId = new Map(timelines.map((t) => [t.id, t]));
        const depthOf = (t, seen = new Set()) => {
            if (!t?.forked_from_timeline_id || seen.has(t.id)) return 0;
            seen.add(t.id);
            const parent = byId.get(t.forked_from_timeline_id);
            return parent ? 1 + depthOf(parent, seen) : 1;
        };
        return new Map(timelines.map((t) => [t.id, depthOf(t)]));
    }, [timelines]);

    const clockOf = (commit) => (commit ? formatWorldClock(cal, commit.clock_day ?? 1, commit.clock_tick ?? null, commit.clock_phase || undefined) : null);

    if (!isLoading && !isError && timelines.length === 0) {
        return (
            <div className="flex items-center justify-between gap-3 px-4 py-3 rounded-xl border border-white/10 bg-gray-900/50" data-testid="world-timelines">
                <div className="flex items-center gap-2 text-xs text-gray-400 min-w-0">
                    <History size={14} className="text-cyan-400 shrink-0" />
                    <span className="font-medium text-gray-200">Timelines (0)</span>
                    <span className="text-gray-600" aria-hidden="true">·</span>
                    <span className="text-gray-500">None yet</span>
                </div>
                {onStartOne && (
                    <button
                        type="button"
                        onClick={onStartOne}
                        className="shrink-0 px-2.5 py-1 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-2xs font-medium text-cyan-300 transition-colors"
                    >
                        Start one
                    </button>
                )}
            </div>
        );
    }

    return (
        <div className="p-4 bg-gray-900/60 border border-white/10 rounded-xl" data-testid="world-timelines">
            <h3 className="text-sm font-semibold text-gray-200 mb-2.5 flex items-center gap-2">
                <History size={14} className="text-cyan-400" /> Timelines ({timelines.length})
            </h3>
            {isLoading ? (
                <p className="text-xs text-gray-500">Loading timelines…</p>
            ) : isError ? (
                <p className="text-xs text-red-300">Could not load this world's timelines.</p>
            ) : (
                <div className="space-y-2">
                    {timelines.map((t) => {
                        const depth = depthById.get(t.id) || 0;
                        const isRewound = t.head_commit_id && t.tip && t.head_commit_id !== t.tip.id;
                        const path = ownerPath(t);
                        return (
                            <button
                                key={t.id}
                                type="button"
                                disabled={!path}
                                onClick={() => path && onNavigate(path)}
                                data-testid={`world-timeline-lane-${t.id}`}
                                className="w-full text-left text-xs text-gray-300 bg-gray-800/60 rounded-lg px-3 py-2 hover:bg-gray-800 transition-colors disabled:opacity-50"
                                style={{ marginLeft: Math.min(depth, 6) * 18 }}
                            >
                                <span className="flex items-center gap-2 min-w-0">
                                    {depth > 0 && <GitBranch size={12} className="text-cyan-300 shrink-0" />}
                                    <span className="truncate font-medium text-white">{t.name || (t.kind === 'story' ? 'Untitled story' : 'Untitled chat')}</span>
                                    <span className="shrink-0 text-gray-500">{t.kind === 'story' ? 'story' : 'chat'}</span>
                                    {t.head && <CircleDot size={12} className="text-cyan-300 shrink-0" />}
                                </span>
                                <span className="block truncate mt-1 text-gray-400">
                                    Begins {formatWorldClock(cal, t.start_day ?? 1, t.start_tick ?? null, t.start_phase || undefined)} · {t.start_location_label || 'Starting Scene'}
                                </span>
                                <span className="block truncate mt-0.5 text-gray-500">
                                    {t.tip ? `Tip #${t.tip.seq} · ${clockOf(t.tip)}` : 'No commits yet'}
                                    {t.head && t.tip && t.head_commit_id !== t.tip.id ? ` · HEAD #${t.head.seq} (rewound${isRewound ? '' : '?'})` : ''}
                                    {` · ${t.commit_count ?? 0} commits`}
                                    {t.tip?.clock_location_label ? ` · ${t.tip.clock_location_label}` : ''}
                                </span>
                                {t.head?.summary && (
                                    <span className="block truncate mt-0.5 text-gray-400">“{t.head.summary}”</span>
                                )}
                            </button>
                        );
                    })}
                </div>
            )}
        </div>
    );
}
