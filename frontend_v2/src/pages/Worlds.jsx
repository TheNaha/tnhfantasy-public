import React, { useState, useMemo } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { Plus, Edit3, Trash2, Search, Globe2, X, MessageSquare, BookOpen, MapPin, Users, ChevronRight, AlertTriangle, Wand2 } from 'lucide-react';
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
} from '../hooks/useWorlds';
import EmptyState from '../components/EmptyState';
import { useConfirmation } from '../store/confirmationStore';
import RoleplayPageShell from '../components/RoleplayPageShell';
import CalendarStripEditor from '../components/chat/CalendarStripEditor';
import { resolveCalendar } from '../utils/worldClock';
import ModalOverlay from '../components/common/ModalOverlay';
import MacroText from '../components/common/MacroText';
import MacroTextarea from '../components/common/MacroTextarea';
import { buildMacroCtx } from '../utils/macroTokens';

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
                        onClick={() => navigate('/world-architect')}
                        className="flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/15 px-3.5 py-2 font-medium text-emerald-300 transition hover:bg-emerald-500/25"
                    >
                        <Wand2 size={16} /> World Architect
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
                    description="Create your first world to start organizing your vault."
                    primaryLabel="New World"
                    onAction={() => { resetForm(); setShowForm(true); }}
                />
            ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    {filteredWorlds.map((world) => (
                        <WorldCard
                            key={world.id}
                            world={world}
                            onEdit={handleEdit}
                            onDelete={handleDelete}
                            onOpen={setSelectedWorld}
                        />
                    ))}
                </div>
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
                        onClose={() => setSelectedWorld(null)}
                        onNavigate={(path, state) => { setSelectedWorld(null); navigate(path, state ? { state } : undefined); }}
                    />
                )}
            </AnimatePresence>
        </RoleplayPageShell>
    );
}

function WorldCard({ world, onEdit, onDelete, onOpen }) {
    const cal = resolveCalendar(world);
    return (
        <motion.div
            layout
            onClick={() => onOpen(world)}
            className="p-5 rounded-xl border border-white/10 bg-gray-800/40 hover:bg-gray-800/60 hover:border-white/20 transition-all group cursor-pointer"
        >
            <div className="flex items-start justify-between mb-3">
                <div className="flex items-center gap-3 min-w-0">
                    <div className="w-10 h-10 rounded-lg bg-gradient-to-br from-cyan-500/20 to-blue-500/20 border border-white/10 flex items-center justify-center shrink-0">
                        <Globe2 size={20} className="text-cyan-400" />
                    </div>
                    <div className="min-w-0 flex-1">
                        {/* `line-clamp-2 sm:truncate`, not `truncate`: a world's
                            name is how you tell two worlds apart, and `truncate`
                            gave it 78px of a 312px card on a phone — "Coherence
                            smoke" lost 44% of itself. Truncation is only
                            acceptable from `sm:` up, where the card is wide
                            enough to show the name in full. */}
                        <h3 className="font-semibold text-white line-clamp-2 sm:truncate">{world.name}</h3>
                        {world.description && (
                            <p className="text-xs text-gray-400 mt-0.5 line-clamp-2"><MacroText text={world.description} ctx={buildMacroCtx({})} /></p>
                        )}
                    </div>
                </div>
                {/* `opacity-100 sm:opacity-0 sm:group-hover:opacity-100`: a
                    hover-revealed control is unreachable on touch — there is no
                    hover, so the row was permanently invisible while still
                    occupying ~80px of the title's row. The card itself is not
                    clickable (`onOpen` is only on the first button here), so
                    hiding it on mobile would remove the only way into the world
                    rather than tidy the layout. Visible on phones, hover-revealed
                    on desktop. */}
                <div className="flex items-center gap-1 opacity-100 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity shrink-0">
                    <button onClick={(e) => { e.stopPropagation(); onOpen(world); }} className="p-1 text-gray-400 hover:text-blue-400 rounded" title="Open">
                        <ChevronRight size={12} />
                    </button>
                    <button onClick={(e) => { e.stopPropagation(); onEdit(world); }} className="p-1 text-gray-400 hover:text-white rounded" title="Edit">
                        <Edit3 size={12} />
                    </button>
                    <button onClick={(e) => { e.stopPropagation(); onDelete(world); }} className="p-1 text-gray-400 hover:text-red-400 rounded" title="Delete">
                        <Trash2 size={12} />
                    </button>
                </div>
            </div>
            <div className="flex items-center gap-4 text-xs text-gray-500">
                {world.counts?.Character > 0 && (
                    <span className="flex items-center gap-1"><Users size={12} /> {world.counts.Character}</span>
                )}
                {world.counts?.Story > 0 && (
                    <span className="flex items-center gap-1"><BookOpen size={12} /> {world.counts.Story}</span>
                )}
                {world.counts?.Chat > 0 && (
                    <span className="flex items-center gap-1"><MessageSquare size={12} /> {world.counts.Chat}</span>
                )}
                {world.counts?.Location > 0 && (
                    <span className="flex items-center gap-1"><MapPin size={12} /> {world.counts.Location}</span>
                )}
            </div>
            <div className="mt-2 flex items-center gap-1.5 text-2xs text-slate-400" data-testid="world-calendar-ribbon">
                <span className="inline-block h-1.5 w-1.5 rounded-full bg-cyan-400/70" />
                {cal.era_name ? `${cal.era_name} · ` : ''}
                {cal.hours_per_day}h days · {cal.phases.length} phases
                {cal.days_per_year ? ` · ${cal.days_per_year}-day years` : ''}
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
                        value={form.calendar}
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

function WorldDashboardModal({ worldId, onClose, onNavigate }) {
    const { data, isLoading, isError } = useWorldDashboard(worldId);

    // ModalOverlay owns Escape + backdrop click.
    return (
        <ModalOverlay onClose={onClose} className="z-50 bg-black/60 backdrop-blur-sm">
            <motion.div
                role="dialog"
                aria-modal="true"
                aria-label="World dashboard"
                initial={{ opacity: 0, scale: 0.95, y: 10 }}
                animate={{ opacity: 1, scale: 1, y: 0 }}
                exit={{ opacity: 0, scale: 0.95, y: 10 }}
                className="bg-gray-900 border border-white/10 rounded-2xl p-6 w-full max-w-2xl shadow-2xl max-h-[80vh] overflow-y-auto"
            >
                <div className="flex items-center justify-between mb-4">
                    <h2 className="text-lg font-semibold text-white">{data?.world?.name || 'World Dashboard'}</h2>
                    <button onClick={onClose} aria-label="Close world dashboard" className="text-gray-400 hover:text-white">
                        <X size={20} />
                    </button>
                </div>

                {isLoading ? (
                    <div className="space-y-6">
                        <div className="grid grid-cols-2 gap-4">
                            {[1, 2, 3, 4].map(i => (
                                <div key={i} className="bg-gray-800/40 rounded-xl p-4 border border-white/5 animate-pulse">
                                    <div className="h-5 bg-gray-700 rounded w-1/3 mb-4" />
                                    <div className="space-y-2">
                                        <div className="h-8 bg-gray-700 rounded w-full" />
                                        <div className="h-8 bg-gray-700 rounded w-full" />
                                    </div>
                                </div>
                            ))}
                        </div>
                    </div>
                ) : isError ? (
                    <p role="alert" className="text-sm text-red-300">
                        Could not load this world's contents. The counts below would be a guess, so they are not shown.
                    </p>
                ) : (
                    <div className="space-y-6">
                        {data?.world?.description && (
                            <p className="text-sm text-gray-400"><MacroText text={data.world.description} ctx={buildMacroCtx({})} /></p>
                        )}
                        <div className="flex flex-wrap gap-2">
                            <button
                                onClick={() => onNavigate('/characters', { worldId, createCharacter: true })}
                                className="flex items-center gap-1.5 px-3 py-1.5 text-xs bg-purple-500/15 text-purple-300 rounded-lg hover:bg-purple-500/25 transition-colors"
                            >
                                <Plus size={13} /> New Character
                            </button>
                            <button
                                onClick={() => onNavigate('/locations', { worldId, createLocation: true })}
                                className="flex items-center gap-1.5 px-3 py-1.5 text-xs bg-white/5 text-gray-300 rounded-lg hover:bg-white/10 transition-colors"
                            >
                                <Plus size={13} /> New Location
                            </button>
                            <button
                                onClick={() => onNavigate('/chat', { worldId, newChat: true })}
                                className="flex items-center gap-1.5 px-3 py-1.5 text-xs bg-white/5 text-gray-300 rounded-lg hover:bg-white/10 transition-colors"
                            >
                                <MessageSquare size={13} /> New Chat
                            </button>
                            <button
                                onClick={() => onNavigate('/story', { worldId, newStory: true })}
                                className="flex items-center gap-1.5 px-3 py-1.5 text-xs bg-white/5 text-gray-300 rounded-lg hover:bg-white/10 transition-colors"
                            >
                                <BookOpen size={13} /> New Story
                            </button>
                        </div>
                        <div className="grid grid-cols-2 gap-4">
                            <DashboardSection title="Characters" items={data?.characters || []} onNavigate={(cid) => onNavigate(`/characters#char-${cid}`)} icon={Users} />
                            <DashboardSection title="Stories" items={data?.stories || []} onNavigate={(sid) => onNavigate(`/story/${sid}`)} icon={BookOpen} />
                            <DashboardSection title="Chats" items={data?.chats || []} onNavigate={(cid) => onNavigate(`/chat/${cid}`)} icon={MessageSquare} />
                            <DashboardSection title="Locations" items={data?.locations || []} onNavigate={() => onNavigate(`/locations`)} icon={MapPin} />
                        </div>
                        <WorldCrossoversSection worldId={worldId} onNavigate={onNavigate} />
                    </div>
                )}
            </motion.div>
        </ModalOverlay>
    );
}

function DashboardSection({ title, items, onNavigate, icon: Icon }) {
    return (
        <div className="p-4 bg-gray-800/40 border border-white/10 rounded-xl">
            <h3 className="text-sm font-medium text-gray-300 mb-3 flex items-center gap-2">
                <Icon size={14} /> {title} ({items.length})
            </h3>
            {items.length === 0 ? (
                <p className="text-xs text-gray-500">None yet</p>
            ) : (
                <div className="space-y-2">
                    {items.slice(0, 5).map((item, idx) => (
                        <button
                            key={idx}
                            onClick={() => onNavigate(item.id)}
                            className="w-full text-left text-xs text-gray-400 hover:text-white truncate p-1.5 rounded hover:bg-white/5 transition-colors"
                        >
                            {item.name || item.title || item.id.slice(0, 8)}
                        </button>
                    ))}
                    {items.length > 5 && (
                        <p className="text-xs text-gray-500">+{items.length - 5} more</p>
                    )}
                </div>
            )}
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

    return (
        <div className="p-4 bg-gray-800/40 border border-white/10 rounded-xl" data-testid="world-crossovers">
            <h3 className="text-sm font-medium text-gray-300 mb-3 flex items-center gap-2">
                <Globe2 size={14} /> Crossovers ({grants.length})
            </h3>
            {isLoading ? (
                <p className="text-xs text-gray-500">Loading…</p>
            ) : isError ? (
                <p className="text-xs text-red-300">Could not load crossovers.</p>
            ) : grants.length === 0 ? (
                <p className="text-xs text-gray-500">No crossovers. Content from other worlds can only be used here behind an explicit grant — attaching something foreign in a chat or story will offer one.</p>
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
