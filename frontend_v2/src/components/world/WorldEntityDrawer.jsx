import React, { useContext, useEffect, useState } from 'react';
import { Save, Trash2, X } from 'lucide-react';
import toast from 'react-hot-toast';
import { api } from '../../api';
import { resolveCalendar, tickOfPhase } from '../../utils/worldClock';
import { QueryClientContext } from '@tanstack/react-query';
import { notifyVaultChanged } from '../../hooks/useWorldVaultResource';
import { useEscapeKey } from '../../hooks/useEscapeKey';
import { useConfirmation } from '../../store/confirmationStore';


/**
 * Wide right-hand slide-over editor drawer for full CRUD editing on WorldHub.
 *
 * Supported `editor.kind` values:
 *   - 'world'
 *   - 'character' (edit when entity.id present, create when absent)
 *   - 'location'  (edit when entity.id present, create when absent)
 *   - 'scenario'
 *   - 'persona'
 *   - 'lore_entry'
 */
export default function WorldEntityDrawer({
    editor,
    world,
    dashboard,
    onClose,
    onSaved,
}) {
    const queryClient = useContext(QueryClientContext);
    const { confirm } = useConfirmation();
    const [draft, setDraft] = useState({});
    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    // FK-11: Escape closes the drawer like every other overlay (ModalOverlay
    // pattern); it previously had none.
    useEscapeKey(onClose, Boolean(editor));

    const cal = resolveCalendar(world);
    const locations = dashboard?.locations || [];
    const characters = dashboard?.characters || [];
    const personas = dashboard?.personas || [];
    const lorebooks = dashboard?.lorebooks || [];

    useEffect(() => {
        if (!editor) return;
        const { kind, entity } = editor;
        if (kind === 'world') {
            setDraft({
                name: entity?.name || '',
                description: entity?.description || '',
                cover_image_path: entity?.cover_image_path || '',
                map_image_path: entity?.map_image_path || '',
            });
        } else if (kind === 'character') {
            setDraft({
                name: entity?.name || '',
                presence_kind: entity?.presence_kind || 'person',
                cast_tier: entity?.cast_tier || '',
                binding_scope: entity?.binding_scope || '',
                role_function: entity?.role_function || '',
                default_location: entity?.default_location || locations[0]?.name || '',
                summary: entity?.summary || '',
                description: entity?.description || '',
                personality: entity?.personality || '',
                first_mes: entity?.first_mes || '',
            });
        } else if (kind === 'location') {
            setDraft({
                name: entity?.name || '',
                atmosphere: entity?.atmosphere || '',
                description: entity?.description || '',
                tagsText: Array.isArray(entity?.tags) ? entity.tags.join(', ') : '',
                default_time: entity?.default_time || cal.phases?.[0]?.name || 'Morning',
            });
        } else if (kind === 'scenario') {
            setDraft({
                name: entity?.name || '',
                description: entity?.description || '',
                opening_message: entity?.opening_message || entity?.prompt_template || '',
                location_id: entity?.location_id || '',
                start_day: entity?.start_day ?? 1,
                start_phase: entity?.start_phase || cal.phases?.[0]?.name || 'Morning',
                suggested_persona_id: entity?.suggested_persona_id || '',
                character_ids: Array.isArray(entity?.character_ids)
                    ? [...entity.character_ids]
                    : entity?.character_id
                      ? [entity.character_id]
                      : [],
            });
        } else if (kind === 'persona') {
            setDraft({
                name: entity?.name || '',
                description: entity?.description || '',
            });
        } else if (kind === 'lore_entry') {
            setDraft({
                keysText: Array.isArray(entity?.keys) ? entity.keys.join(', ') : '',
                category: entity?.category || 'lore',
                content: entity?.content || '',
                always_on: Boolean(entity?.always_on),
                enabled: entity?.enabled !== false,
            });
        }
    }, [editor]); // eslint-disable-line react-hooks/exhaustive-deps

    if (!editor) return null;

    const { kind, entity, lorebookId } = editor;
    const isNew = !entity?.id;

    const titleMap = {
        world: 'Edit World Details',
        character: isNew ? 'Add Cast Character' : `Edit Character — ${entity.name}`,
        location: isNew ? 'Add World Location' : `Edit Location — ${entity.name}`,
        scenario: `Edit Scenario — ${entity?.name || ''}`,
        persona: `Edit World Persona — ${entity?.name || ''}`,
        lore_entry: 'Edit Lorebook Entry',
    };

    const handleSubmit = async (e) => {
        e.preventDefault();
        setSaving(true);
        try {
            if (kind === 'world') {
                if (!draft.name?.trim()) return toast.error('World name is required');
                await api.put(`/api/v2/worlds/${world.id}`, {
                    name: draft.name.trim(),
                    description: draft.description?.trim() || null,
                    cover_image_path: draft.cover_image_path?.trim() || null,
                    map_image_path: draft.map_image_path?.trim() || null,
                });
                toast.success('World details saved');
            } else if (kind === 'character') {
                if (!draft.name?.trim()) return toast.error('Character name is required');
                const payload = {
                    name: draft.name.trim(),
                    presence_kind: draft.presence_kind || 'person',
                    cast_tier: draft.cast_tier?.trim() || null,
                    binding_scope: draft.binding_scope?.trim() || null,
                    role_function: draft.role_function?.trim() || null,
                    default_location: draft.default_location?.trim() || null,
                    summary: draft.summary?.trim() || null,
                    description: draft.description?.trim() || '',
                    personality: draft.personality?.trim() || '',
                    first_mes: draft.first_mes?.trim() || '',
                };
                if (isNew) {
                    await api.post('/api/v2/characters', {
                        ...payload,
                        world_id: world.id,
                        lorebook_ids: lorebooks.map((lb) => lb.id),
                    });
                    toast.success(`Added ${payload.name} to cast`);
                } else {
                    await api.put(`/api/v2/characters/${entity.id}`, payload);
                    toast.success(`Saved ${payload.name}`);
                }
            } else if (kind === 'location') {
                if (!draft.name?.trim()) return toast.error('Location name is required');
                const tags = (draft.tagsText || '')
                    .split(',')
                    .map((t) => t.trim())
                    .filter(Boolean);
                const payload = {
                    name: draft.name.trim(),
                    atmosphere: draft.atmosphere?.trim() || null,
                    description: draft.description?.trim() || '',
                    tags,
                    default_time: draft.default_time?.trim() || null,
                };
                if (isNew) {
                    await api.post('/api/v2/locations', { ...payload, world_id: world.id });
                    toast.success(`Added location "${payload.name}"`);
                } else {
                    await api.put(`/api/v2/locations/${entity.id}`, payload);
                    toast.success(`Saved location "${payload.name}"`);
                }
            } else if (kind === 'scenario') {
                if (!draft.name?.trim()) return toast.error('Scenario title is required');
                await api.put(`/api/v2/scenarios/${entity.id}`, {
                    name: draft.name.trim(),
                    description: draft.description?.trim() || null,
                    opening_message: draft.opening_message?.trim() || null,
                    prompt_template: draft.opening_message?.trim() || draft.description?.trim() || draft.name.trim(),
                    location_id: draft.location_id || null,
                    start_day: Number(draft.start_day) || 1,
                    start_phase: draft.start_phase || null,
                    start_tick: tickOfPhase(cal, draft.start_phase || undefined),
                    suggested_persona_id: draft.suggested_persona_id || null,
                    character_ids: draft.character_ids || [],
                    character_id: (draft.character_ids || [])[0] || null,
                });
                toast.success(`Saved scenario "${draft.name.trim()}"`);
            } else if (kind === 'persona') {
                if (!draft.name?.trim()) return toast.error('Persona name is required');
                await api.put(`/api/v2/personas/${entity.id}`, {
                    name: draft.name.trim(),
                    description: draft.description?.trim() || null,
                });
                toast.success(`Saved persona "${draft.name.trim()}"`);
            } else if (kind === 'lore_entry') {
                if (!draft.content?.trim()) return toast.error('Lore content cannot be empty');
                const keys = (draft.keysText || '')
                    .split(',')
                    .map((k) => k.trim())
                    .filter(Boolean);
                await api.put(`/api/v2/lorebooks/${lorebookId}/entries/${entity.id}`, {
                    keys,
                    category: draft.category?.trim() || 'lore',
                    content: draft.content.trim(),
                    always_on: Boolean(draft.always_on),
                    enabled: Boolean(draft.enabled),
                });
                toast.success('Lore entry saved & re-embedded');
            }
            notifyVaultChanged(queryClient);
            onSaved?.(kind);
            onClose?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to save changes');
        } finally {
            setSaving(false);
        }
    };

    const handleDelete = async () => {
        if (isNew || deleting) return;
        const confirmed = await confirm({
            title: 'Delete?',
            message: `Delete "${entity.name || 'this item'}"? This cannot be undone.`,
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!confirmed) return;
        setDeleting(true);
        try {
            if (kind === 'character') {
                await api.delete(`/api/v2/characters/${entity.id}`);
                toast.success(`Deleted character "${entity.name}"`);
            } else if (kind === 'location') {
                await api.delete(`/api/v2/locations/${entity.id}`);
                toast.success(`Deleted location "${entity.name}"`);
            } else if (kind === 'scenario') {
                await api.delete(`/api/v2/scenarios/${entity.id}`);
                toast.success(`Deleted scenario "${entity.name}"`);
            } else if (kind === 'persona') {
                await api.delete(`/api/v2/personas/${entity.id}`);
                toast.success(`Deleted persona "${entity.name}"`);
            } else if (kind === 'lore_entry') {
                await api.delete(`/api/v2/lorebooks/${lorebookId}/entries/${entity.id}`);
                toast.success('Deleted lore entry');
            }
            notifyVaultChanged(queryClient);
            onSaved?.(kind);
            onClose?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to delete');
        } finally {
            setDeleting(false);
        }
    };

    const toggleScenarioChar = (cid) => {
        setDraft((prev) => {
            const cur = Array.isArray(prev.character_ids) ? prev.character_ids : [];
            const next = cur.includes(cid) ? cur.filter((id) => id !== cid) : [...cur, cid];
            return { ...prev, character_ids: next };
        });
    };

    const fieldClass =
        'w-full rounded-xl bg-gray-950/90 border border-white/15 px-3.5 py-2.5 text-sm text-gray-100 placeholder-gray-500 focus:outline-none focus:border-cyan-400';
    const labelClass = 'block text-xs font-semibold uppercase tracking-wider text-gray-400 mb-1.5';

    return (
        <div
            className="fixed inset-0 z-50 flex justify-end bg-black/65 backdrop-blur-xs"
            role="dialog"
            aria-modal="true"
            aria-label={titleMap[kind] || 'Edit Entity'}
        >
            <div className="flex-1" onClick={onClose} />
            <div className="w-full max-w-2xl bg-gray-900 border-l border-white/15 shadow-2xl flex flex-col h-full">
                {/* Drawer Header */}
                <div className="px-6 py-4 border-b border-white/10 flex items-center justify-between gap-3 bg-gray-950/60">
                    <div>
                        <h2 className="text-base font-bold text-white">{titleMap[kind]}</h2>
                        <p className="text-xs text-gray-400 mt-0.5">
                            Changes save directly to {world?.name || 'this world'}
                        </p>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        aria-label="Close editor"
                        className="p-2 rounded-xl text-gray-400 hover:text-white hover:bg-white/10 transition-colors"
                    >
                        <X size={18} />
                    </button>
                </div>

                {/* Drawer Body */}
                <form id="world-entity-drawer-form" onSubmit={handleSubmit} className="flex-1 overflow-y-auto px-6 py-5 space-y-4 custom-scrollbar">
                    {kind === 'world' && (
                        <>
                            <div>
                                <label className={labelClass}>World Name</label>
                                <input
                                    type="text"
                                    value={draft.name || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value }))}
                                    className={fieldClass}
                                    required
                                />
                            </div>
                            <div>
                                <label className={labelClass}>World Description (Neutral Setting Overview)</label>
                                <textarea
                                    rows={12}
                                    value={draft.description || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, description: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                    placeholder="Rich encyclopedia overview of this world..."
                                />
                            </div>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                                <div>
                                    <label className={labelClass}>Cover Image Path</label>
                                    <input
                                        type="text"
                                        value={draft.cover_image_path || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, cover_image_path: e.target.value }))}
                                        className={fieldClass}
                                        placeholder="Optional asset path"
                                    />
                                </div>
                                <div>
                                    <label className={labelClass}>Map Image Path</label>
                                    <input
                                        type="text"
                                        value={draft.map_image_path || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, map_image_path: e.target.value }))}
                                        className={fieldClass}
                                        placeholder="Optional map asset path"
                                    />
                                </div>
                            </div>
                        </>
                    )}

                    {kind === 'character' && (
                        <>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                                <div>
                                    <label className={labelClass}>Character Name</label>
                                    <input
                                        type="text"
                                        value={draft.name || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value }))}
                                        className={fieldClass}
                                        required
                                    />
                                </div>
                                <div>
                                    <label className={labelClass}>Presence Kind</label>
                                    <select
                                        value={draft.presence_kind || 'person'}
                                        onChange={(e) => setDraft((d) => ({ ...d, presence_kind: e.target.value }))}
                                        className={fieldClass}
                                    >
                                        <option value="person">Person (Living Cast)</option>
                                        <option value="entity">Entity / Non-Living / AI</option>
                                        <option value="place">World / Narrator Card</option>
                                    </select>
                                </div>
                            </div>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                                <div>
                                    <label className={labelClass}>Cast Tier</label>
                                    <select
                                        value={draft.cast_tier || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, cast_tier: e.target.value }))}
                                        className={fieldClass}
                                    >
                                        <option value="">Main Cast (default)</option>
                                        <option value="role">Role NPC (Pinned Fixture)</option>
                                        <option value="extra">Transient Extra (Ephemeral)</option>
                                    </select>
                                </div>
                                <div>
                                    <label className={labelClass}>Binding Scope</label>
                                    <select
                                        value={draft.binding_scope || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, binding_scope: e.target.value }))}
                                        className={fieldClass}
                                    >
                                        <option value="">Location / World Default</option>
                                        <option value="user">Bound to You (Always Accessible)</option>
                                        <option value="location">Pinned to Location</option>
                                        <option value="world">World-Wide Layer</option>
                                    </select>
                                </div>
                            </div>
                            <div>
                                <label className={labelClass}>Role Function (Optional)</label>
                                <input
                                    type="text"
                                    value={draft.role_function || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, role_function: e.target.value }))}
                                    className={fieldClass}
                                    placeholder="e.g. Court docket console, corridor cleaner, guild clerk"
                                />
                            </div>
                            <div>
                                <label className={labelClass}>Default Location</label>
                                <select
                                    value={draft.default_location || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, default_location: e.target.value }))}
                                    className={fieldClass}
                                >
                                    <option value="">None / Roaming</option>
                                    {locations.map((l) => (
                                        <option key={l.id} value={l.name}>{l.name}</option>
                                    ))}
                                </select>
                            </div>
                            <div>
                                <label className={labelClass}>One-Line Tagline / Summary</label>
                                <input
                                    type="text"
                                    value={draft.summary || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, summary: e.target.value }))}
                                    className={fieldClass}
                                    placeholder="Short tagline shown on character cards"
                                />
                            </div>
                            <div>
                                <label className={labelClass}>Description & Appearance</label>
                                <textarea
                                    rows={8}
                                    value={draft.description || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, description: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                />
                            </div>
                            <div>
                                <label className={labelClass}>Personality & Psychology Dossier</label>
                                <textarea
                                    rows={8}
                                    value={draft.personality || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, personality: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                />
                            </div>
                            <div>
                                <label className={labelClass}>Default Opening Message</label>
                                <textarea
                                    rows={5}
                                    value={draft.first_mes || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, first_mes: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                />
                            </div>
                        </>
                    )}

                    {kind === 'location' && (
                        <>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                                <div>
                                    <label className={labelClass}>Location Name</label>
                                    <input
                                        type="text"
                                        value={draft.name || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value }))}
                                        className={fieldClass}
                                        required
                                    />
                                </div>
                                <div>
                                    <label className={labelClass}>Default Phase</label>
                                    <select
                                        value={draft.default_time || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, default_time: e.target.value }))}
                                        className={fieldClass}
                                    >
                                        {cal.phases.map((p) => (
                                            <option key={p.name} value={p.name}>{p.name}</option>
                                        ))}
                                    </select>
                                </div>
                            </div>
                            <div>
                                <label className={labelClass}>Atmosphere (Sensory Hook)</label>
                                <input
                                    type="text"
                                    value={draft.atmosphere || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, atmosphere: e.target.value }))}
                                    className={fieldClass}
                                    placeholder="Light, sound, smell, mood..."
                                />
                            </div>
                            <div>
                                <label className={labelClass}>Encyclopedia Description</label>
                                <textarea
                                    rows={12}
                                    value={draft.description || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, description: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                />
                            </div>
                            <div>
                                <label className={labelClass}>Tags (comma-separated)</label>
                                <input
                                    type="text"
                                    value={draft.tagsText || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, tagsText: e.target.value }))}
                                    className={fieldClass}
                                    placeholder="campus, quiet, indoor"
                                />
                            </div>
                        </>
                    )}

                    {kind === 'scenario' && (
                        <>
                            <div>
                                <label className={labelClass}>Scenario Title</label>
                                <input
                                    type="text"
                                    value={draft.name || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value }))}
                                    className={fieldClass}
                                    required
                                />
                            </div>
                            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                                <div>
                                    <label className={labelClass}>Starting Location</label>
                                    <select
                                        value={draft.location_id || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, location_id: e.target.value }))}
                                        className={fieldClass}
                                    >
                                        <option value="">None</option>
                                        {locations.map((l) => (
                                            <option key={l.id} value={l.id}>{l.name}</option>
                                        ))}
                                    </select>
                                </div>
                                <div>
                                    <label className={labelClass}>Start Day</label>
                                    <input
                                        type="number"
                                        min={1}
                                        value={draft.start_day ?? 1}
                                        onChange={(e) => setDraft((d) => ({ ...d, start_day: Number(e.target.value) || 1 }))}
                                        className={fieldClass}
                                    />
                                </div>
                                <div>
                                    <label className={labelClass}>Start Phase</label>
                                    <select
                                        value={draft.start_phase || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, start_phase: e.target.value }))}
                                        className={fieldClass}
                                    >
                                        {cal.phases.map((p) => (
                                            <option key={p.name} value={p.name}>{p.name}</option>
                                        ))}
                                    </select>
                                </div>
                            </div>
                            <div>
                                <label className={labelClass}>Suggested Persona</label>
                                <select
                                    value={draft.suggested_persona_id || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, suggested_persona_id: e.target.value }))}
                                    className={fieldClass}
                                >
                                    <option value="">None</option>
                                    {personas.map((p) => (
                                        <option key={p.id} value={p.id}>{p.name}</option>
                                    ))}
                                </select>
                            </div>
                            {characters.length > 0 && (
                                <div>
                                    <label className={labelClass}>Cast Present</label>
                                    <div className="flex flex-wrap gap-2">
                                        {characters.map((c) => {
                                            const checked = (draft.character_ids || []).includes(c.id);
                                            return (
                                                <button
                                                    key={c.id}
                                                    type="button"
                                                    onClick={() => toggleScenarioChar(c.id)}
                                                    className={`px-3 py-1 rounded-lg text-xs font-medium border transition-colors ${
                                                        checked
                                                            ? 'bg-cyan-500/20 border-cyan-400/50 text-cyan-200'
                                                            : 'bg-gray-950 border-white/10 text-gray-400 hover:text-white'
                                                    }`}
                                                >
                                                    {c.name}
                                                </button>
                                            );
                                        })}
                                    </div>
                                </div>
                            )}
                            <div>
                                <label className={labelClass}>Teaser Premise / Synopsis</label>
                                <textarea
                                    rows={4}
                                    value={draft.description || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, description: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                />
                            </div>
                            <div>
                                <label className={labelClass}>Opening Message (First Message)</label>
                                <textarea
                                    rows={9}
                                    value={draft.opening_message || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, opening_message: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                />
                            </div>
                        </>
                    )}

                    {kind === 'persona' && (
                        <>
                            <div>
                                <label className={labelClass}>Persona Name / Role</label>
                                <input
                                    type="text"
                                    value={draft.name || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value }))}
                                    className={fieldClass}
                                    required
                                />
                            </div>
                            <div>
                                <label className={labelClass}>Persona Description</label>
                                <textarea
                                    rows={10}
                                    value={draft.description || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, description: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                />
                            </div>
                        </>
                    )}

                    {kind === 'lore_entry' && (
                        <>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                                <div>
                                    <label className={labelClass}>Trigger Keywords (comma-separated)</label>
                                    <input
                                        type="text"
                                        value={draft.keysText || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, keysText: e.target.value }))}
                                        className={fieldClass}
                                        placeholder="campus, cherry blossoms, cafe"
                                    />
                                </div>
                                <div>
                                    <label className={labelClass}>Category</label>
                                    <input
                                        type="text"
                                        value={draft.category || ''}
                                        onChange={(e) => setDraft((d) => ({ ...d, category: e.target.value }))}
                                        className={fieldClass}
                                        placeholder="geography, culture, institutions..."
                                    />
                                </div>
                            </div>
                            <label className="inline-flex items-center gap-2 text-xs text-gray-300 cursor-pointer">
                                <input
                                    type="checkbox"
                                    checked={Boolean(draft.always_on)}
                                    onChange={(e) => setDraft((d) => ({ ...d, always_on: e.target.checked }))}
                                    className="rounded border-white/20 bg-gray-900 text-cyan-500"
                                />
                                Core World Rule (Always-On in every prompt — leave unchecked for RAG + Reranker retrieval)
                            </label>
                            <div>
                                <label className={labelClass}>Encyclopedia Lore Content</label>
                                <textarea
                                    rows={14}
                                    value={draft.content || ''}
                                    onChange={(e) => setDraft((d) => ({ ...d, content: e.target.value }))}
                                    className={`${fieldClass} leading-relaxed`}
                                    required
                                />
                            </div>
                        </>
                    )}
                </form>

                {/* Drawer Footer */}
                <div className="px-6 py-4 border-t border-white/10 bg-gray-950/60 flex items-center justify-between gap-3">
                    {!isNew && kind !== 'world' ? (
                        <button
                            type="button"
                            onClick={handleDelete}
                            disabled={deleting || saving}
                            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-red-500/15 hover:bg-red-500/25 border border-red-400/30 text-xs font-semibold text-red-300 transition-colors disabled:opacity-50"
                        >
                            <Trash2 size={13} /> {deleting ? 'Deleting...' : 'Delete'}
                        </button>
                    ) : (
                        <div />
                    )}
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            onClick={onClose}
                            className="px-4 py-2 rounded-xl text-xs font-medium text-gray-400 hover:text-white transition-colors"
                        >
                            Cancel
                        </button>
                        <button
                            type="submit"
                            form="world-entity-drawer-form"
                            disabled={saving}
                            className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-bold transition-colors disabled:opacity-50"
                        >
                            <Save size={13} /> {saving ? 'Saving...' : 'Save Changes'}
                        </button>
                    </div>
                </div>
            </div>
        </div>
    );
}
