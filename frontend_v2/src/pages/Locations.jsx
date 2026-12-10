import React, { useState, useMemo, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { motion, AnimatePresence } from 'framer-motion';
import { Plus, Edit3, Trash2, Search, MapPin, X, Upload, Image as ImageIcon, Loader2, Sparkles } from 'lucide-react';
import toast from 'react-hot-toast';
import { api } from '../api';
import { assetUrl } from '../utils/assetUrl';
import {
    useLocations,
    useCreateLocation,
    useUpdateLocation,
    useDeleteLocation,
    useSearchLocations,
} from '../hooks/useLocations';
import { useWorlds } from '../hooks/useWorlds';
import EmptyState from '../components/EmptyState';
import FormInput from '../components/common/FormInput';
import { useConfirmation } from '../store/confirmationStore';
import RoleplayPageShell from '../components/RoleplayPageShell';

const FORM_FIELDS = [
    { key: 'name', label: 'Name', type: 'text', required: true, placeholder: 'Location name' },
    { key: 'description', label: 'Description', type: 'textarea', placeholder: 'A vivid description of this location...' },
    { key: 'atmosphere', label: 'Atmosphere', type: 'textarea', placeholder: 'The mood, lighting, sounds, and feeling of this place...' },
    // `tags` is deliberately absent. It is a `list[str]`, and the generic
    // `FormInput` below writes `e.target.value` — a string — into whatever field
    // it is given. Two controls were writing the same field with incompatible
    // types: this text box and the chip editor below it. Typing
    // "tavern, forest" here and then pressing Add in the chip editor ran
    // `[...form.tags, tag]` on a string, which spreads one element per
    // character, and persisted `['t','a','v','e','r','n',',',' ','f',…]` — then
    // rendered a chip per character. The chip editor owns the field; the type
    // now matches the writer.
];

const TAG_FIELD = { key: 'tags', label: 'Tags' };

const DEFAULT_FORM = {
    name: '',
    description: '',
    atmosphere: '',
    tags: [],
    image_path: '',
};

import { useSearchParams } from 'react-router-dom';
import { useEscapeKey } from '../hooks/useEscapeKey';
import { QueryErrorState } from '../components/common/QueryState';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';

export default function Locations() {
    const [searchParams, setSearchParams] = useSearchParams();
    const searchQuery = searchParams.get('q') || '';
    const imageInputRef = useRef(null);
    const [uploadingImage, setUploadingImage] = useState(false);

    const setSearchQuery = (query) => {
        // `setSearchParams({})` clears the key. The previous version called
        // `searchParams.delete('q')` and passed the object back, mutating the
        // instance React Router handed us rather than producing a new one.
        setSearchParams(query ? { q: query } : {}, { replace: true });
    };

    const [showForm, setShowForm] = useState(false);
    const [editingLocation, setEditingLocation] = useState(null);
    const [form, setForm] = useState(DEFAULT_FORM);
    const [tagInput, setTagInput] = useState('');
    const [generatingLocationId, setGeneratingLocationId] = useState(null);

    const handleGenerateLocationArt = async (location) => {
        if (generatingLocationId) return;
        setGeneratingLocationId(location.id);
        try {
            await api.post(`/api/v2/locations/${location.id}/generate-image`, {});
            toast.success(`Queued scene art for "${location.name}"`);
        } catch (err) {
            toast.error(err?.message || 'Failed to queue location art');
        } finally {
            setGeneratingLocationId(null);
        }
    };

    const queryClient = useQueryClient();
    // See components/common/QueryState.jsx — a failed fetch used to render
    // "No locations yet" next to a vault that already had one.
    const { data: locations = [], isLoading, isError, error, refetch } = useLocations();
    const { data: worlds = [] } = useWorlds();
    const createMutation = useCreateLocation();
    const updateMutation = useUpdateLocation();
    const deleteMutation = useDeleteLocation();
    const { confirm } = useConfirmation();

    // Server-side search when query is >= 2 chars; fall back to full list otherwise
    const isSearching = searchQuery.trim().length >= 2;
    const { data: searchResults, isFetching: isSearchFetching } = useSearchLocations(
        isSearching ? searchQuery.trim() : null
    );

    const filteredLocations = useMemo(() => {
        if (isSearching) return searchResults ?? [];
        return locations;
    }, [isSearching, searchResults, locations]);

    const resetForm = () => {
        setForm(DEFAULT_FORM);
        setTagInput('');
        setEditingLocation(null);
        setShowForm(false);
    };

    // Escape dismisses, matching the shared ModalOverlay dialogs and the
    // "Esc → Close modals" line in KeyboardShortcutsModal. Placed after
    // `resetForm` so the reference is not a use-before-define.
    useEscapeKey(() => { if (showForm) resetForm(); }, showForm);

    const handleSave = async () => {
        if (!form.name.trim()) {
            toast.error('Name is required');
            return;
        }
        try {
            const payload = {
                name: form.name.trim(),
                description: form.description || '',
                atmosphere: form.atmosphere || '',
                tags: form.tags || [],
                image_path: form.image_path || '',
                ...(form.world_id ? { world_id: form.world_id } : (editingLocation ? { world_id: null } : {})),
            };
            if (editingLocation) {
                await updateMutation.mutateAsync({ id: editingLocation.id, ...payload });
                toast.success('Location updated');
            } else {
                await createMutation.mutateAsync(payload);
                toast.success('Location created');
            }
            resetForm();
        } catch {
            toast.error('Failed to save location');
        }
    };

    const handleEdit = (location) => {
        setEditingLocation(location);
        setForm({
            name: location.name || '',
            description: location.description || '',
            atmosphere: location.atmosphere || '',
            tags: location.tags || [],
            image_path: location.image_path || '',
            world_id: location.world_id || '',
        });
        setShowForm(true);
    };

    const handleDelete = async (location) => {
        const ok = await confirm({
            title: 'Delete Location',
            message: `Are you sure you want to delete "${location.name}"?`,
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) return;
        try {
            await deleteMutation.mutateAsync(location.id);
            toast.success('Location deleted');
        } catch {
            toast.error('Failed to delete location');
        }
    };

    const handleImageUpload = async (e) => {
        const file = e.target.files?.[0];
        e.target.value = '';
        if (!file || !editingLocation) return;
        setUploadingImage(true);
        try {
            const formData = new FormData();
            formData.append('file', file);
            await api.post(`/api/v2/locations/${editingLocation.id}/image`, formData);
            await queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.LOCATIONS) });
            toast.success('Image uploaded');
        } catch {
            toast.error('Failed to upload image');
        } finally {
            setUploadingImage(false);
        }
    };

    const addTag = () => {
        const tag = tagInput.trim();
        // Normalise to a list first. `form.tags` is `list[str]`, but if a
        // string ever reaches it, spreading it yields one element per character
        // and the card renders a chip per character. Coercing here means the
        // bug cannot come back through a future edit to the form.
        const current = Array.isArray(form.tags) ? form.tags : [];
        if (tag && !current.includes(tag)) {
            setForm(f => ({ ...f, tags: [...current, tag] }));
        }
        setTagInput('');
    };

    const removeTag = (tag) => {
        const current = Array.isArray(form.tags) ? form.tags : [];
        setForm(f => ({ ...f, tags: current.filter(t => t !== tag) }));
    };

    return (
        <RoleplayPageShell
            title="Locations"
            description="World-building locations for your fantasy universe."
            icon={MapPin}
            actions={
                <button
                    onClick={() => { resetForm(); setShowForm(true); }}
                    className="flex items-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 font-medium text-slate-950 transition hover:bg-cyan-400"
                >
                    <Plus size={16} /> New Location
                </button>
            }
        >

            <div className="mb-6">
                <div className="relative">
                    <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" size={18} />
                    <input
                        type="text"
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        aria-label="Search locations" placeholder="Search locations..."
                        className="w-full pl-10 pr-4 py-2.5 bg-gray-800 border border-white/10 rounded-lg text-white placeholder-gray-500 focus:outline-none focus:border-blue-500/50"
                    />
                </div>
            </div>

            {isLoading || (isSearching && isSearchFetching && !searchResults) ? (
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                    {[1, 2, 3, 4, 5, 6].map(i => (
                        <div key={i} className="p-4 rounded-xl border border-white/10 bg-gray-800/40 animate-pulse">
                            <div className="flex items-start justify-between mb-2">
                                <div className="flex items-center gap-2">
                                    <div className="w-4 h-4 bg-gray-700 rounded-full" />
                                    <div className="h-5 bg-gray-700 rounded w-24" />
                                </div>
                            </div>
                            <div className="h-4 bg-gray-700 rounded w-full mb-2" />
                            <div className="h-4 bg-gray-700 rounded w-2/3 mb-4" />
                            <div className="flex gap-1">
                                <div className="h-5 bg-gray-700 rounded-full w-12" />
                                <div className="h-5 bg-gray-700 rounded-full w-16" />
                            </div>
                        </div>
                    ))}
                </div>
            ) : isError ? (
                <QueryErrorState noun="locations" error={error} onRetry={refetch} />
            ) : filteredLocations.length === 0 ? (
                <EmptyState
                    type="roleplay"
                    icon={MapPin}
                    title="No locations yet"
                    description="Create your first location to start building your world."
                    primaryLabel="New Location"
                    onAction={() => { resetForm(); setShowForm(true); }}
                />
            ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                    {filteredLocations.map((location) => {
                        const imgSrc = location.image_path
                            ? (location.image_path.startsWith('/static') ? location.image_path : assetUrl(location.image_path))
                            : null;
                        const worldLabel = worlds.find((w) => w.id === location.world_id)?.name;
                        return (
                            <motion.div
                                key={location.id}
                                layout
                                className="rounded-2xl border border-white/10 bg-gray-900/60 hover:bg-gray-900/80 hover:border-white/25 transition-all group overflow-hidden flex flex-col"
                            >
                                <div className="relative h-40 w-full bg-gradient-to-br from-slate-900 via-indigo-950/50 to-cyan-950/35 overflow-hidden shrink-0 border-b border-white/5">
                                    {imgSrc ? (
                                        <img
                                            src={imgSrc}
                                            alt={location.name}
                                            className="w-full h-full object-cover transition-transform duration-500 group-hover:scale-105"
                                        />
                                    ) : (
                                        <div className="w-full h-full flex flex-col items-center justify-center gap-2 text-slate-500">
                                            <MapPin size={28} className="text-cyan-400/50" />
                                            <span className="text-2xs uppercase tracking-widest text-slate-500">No Scene Art Yet</span>
                                        </div>
                                    )}
                                    <div className="pointer-events-none absolute inset-x-0 bottom-0 h-20 bg-gradient-to-t from-[#0B0E14] via-[#0B0E14]/65 to-transparent" />
                                    {worldLabel && (
                                        <span className="absolute top-2.5 left-2.5 px-2 py-0.5 rounded-full bg-black/65 backdrop-blur-md border border-white/10 text-3xs font-medium text-cyan-200">
                                            {worldLabel}
                                        </span>
                                    )}
                                    <button
                                        type="button"
                                        onClick={() => handleGenerateLocationArt(location)}
                                        disabled={generatingLocationId === location.id}
                                        className="absolute top-2.5 right-2.5 inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-black/65 hover:bg-cyan-500/25 backdrop-blur-md border border-white/15 hover:border-cyan-400/40 text-3xs font-semibold text-cyan-200 transition disabled:opacity-50"
                                        title="Generate illustration for this location using ComfyUI"
                                    >
                                        {generatingLocationId === location.id
                                            ? <Loader2 size={11} className="animate-spin" />
                                            : <Sparkles size={11} />}
                                        {imgSrc ? 'Regenerate Art' : 'Generate Art'}
                                    </button>
                                    <div className="absolute inset-x-3.5 bottom-2.5 flex items-center justify-between gap-2">
                                        <h3 className="font-bold text-white text-base line-clamp-2 sm:truncate drop-shadow">{location.name}</h3>
                                        <div className="flex items-center gap-1 opacity-100 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity shrink-0">
                                            <button
                                                onClick={() => handleEdit(location)}
                                                className="p-1.5 text-gray-300 hover:text-white rounded-lg bg-black/50"
                                                title="Edit"
                                            >
                                                <Edit3 size={12} />
                                            </button>
                                            <button
                                                onClick={() => handleDelete(location)}
                                                className="p-1.5 text-gray-300 hover:text-red-400 rounded-lg bg-black/50"
                                                title="Delete"
                                            >
                                                <Trash2 size={12} />
                                            </button>
                                        </div>
                                    </div>
                                </div>
                                <div className="p-4 flex-1 flex flex-col">
                                    {location.description && (
                                        <p className="text-xs text-gray-300 line-clamp-2 mb-2 leading-relaxed">{location.description}</p>
                                    )}
                                    {location.atmosphere && (
                                        <p className="text-2xs text-gray-500 italic mb-2.5 line-clamp-1">{location.atmosphere}</p>
                                    )}
                                    {location.tags && location.tags.length > 0 && (
                                        <div className="flex flex-wrap gap-1 mt-auto">
                                            {location.tags.slice(0, 5).map(tag => (
                                                <span key={tag} className="text-3xs px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-300 border border-blue-500/20">
                                                    {tag}
                                                </span>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            </motion.div>
                        );
                    })}
                </div>
            )}

            <AnimatePresence>
                {showForm && (
                    <motion.div
                        initial={{ opacity: 0 }}
                        animate={{ opacity: 1 }}
                        exit={{ opacity: 0 }}
                        className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4 overflow-y-auto"
                        onClick={(e) => e.target === e.currentTarget && resetForm()}
                    >
                        <motion.div
                            initial={{ opacity: 0, scale: 0.95, y: 10 }}
                            animate={{ opacity: 1, scale: 1, y: 0 }}
                            exit={{ opacity: 0, scale: 0.95, y: 10 }}
                            className="bg-gray-900 border border-white/10 rounded-2xl p-6 w-full max-w-lg shadow-2xl max-h-[85vh] overflow-y-auto"
                            onClick={(e) => e.stopPropagation()}
                        >
                            <div className="flex items-center justify-between mb-4">
                                <h2 className="text-lg font-semibold text-white">
                                    {editingLocation ? 'Edit Location' : 'New Location'}
                                </h2>
                                <button onClick={resetForm} aria-label={editingLocation ? 'Cancel editing location' : 'Close location form'} className="text-gray-400 hover:text-white">
                                    <X size={20} />
                                </button>
                            </div>
                            {FORM_FIELDS.map(field => (
                                <div key={field.key}>
                                    <FormInput
                                        label={field.label}
                                        value={form[field.key]}
                                        onChange={(e) => setForm(f => ({ ...f, [field.key]: e.target.value }))}
                                        type={field.type}
                                        placeholder={field.placeholder}
                                        required={field.required}
                                    />
                                </div>
                            ))}
                            <div className="mb-4">
                                <label htmlFor="location-world-select" className="block text-sm font-medium text-gray-300 mb-1">
                                    World (Optional)
                                </label>
                                <select
                                    id="location-world-select"
                                    value={form.world_id || ''}
                                    onChange={(e) => setForm(f => ({ ...f, world_id: e.target.value }))}
                                    className="w-full px-3 py-2 bg-gray-800 border border-gray-600 rounded-lg text-white text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                                >
                                    <option value="">No World (Global)</option>
                                    {worlds.map(w => (
                                        <option key={w.id} value={w.id}>{w.name}</option>
                                    ))}
                                </select>
                            </div>
                            <div className="mb-4">
                                <label htmlFor="location-tag-input" className="block text-sm font-medium text-gray-300 mb-1">
                                    {TAG_FIELD.label}
                                </label>
                                <div className="flex gap-2 mb-2">
                                    <input
                                        id="location-tag-input"
                                        type="text"
                                        value={tagInput}
                                        onChange={(e) => setTagInput(e.target.value)}
                                        onKeyDown={(e) => e.key === 'Enter' && (e.preventDefault(), addTag())}
                                        placeholder="Add tag..."
                                        className="flex-1 px-3 py-1.5 bg-gray-800 border border-gray-600 rounded-lg text-white text-sm placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
                                    />
                                    <button onClick={addTag} className="px-3 py-1.5 bg-gray-700 text-white rounded-lg text-sm hover:bg-gray-600">
                                        Add
                                    </button>
                                </div>
                                <div className="flex flex-wrap gap-1">
                                    {(form.tags || []).map(tag => (
                                        <span key={tag} className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-300 text-xs border border-blue-500/20">
                                            {tag}
                                            <button onClick={() => removeTag(tag)} aria-label={`Remove tag ${tag}`} className="hover:text-white">
                                                <X size={10} />
                                            </button>
                                        </span>
                                    ))}
                                </div>
                            </div>
                            {editingLocation && (
                                <div className="mb-4">
                                    <label htmlFor="location-image-input" className="block text-sm font-medium text-gray-300 mb-1">Image</label>
                                    <div className="flex items-center gap-3">
                                        <input
                                            id="location-image-input"
                                            ref={imageInputRef}
                                            type="file"
                                            accept="image/*"
                                            className="hidden"
                                            onChange={handleImageUpload}
                                        />
                                        {editingLocation.image_path ? (
                                            <img
                                                src={editingLocation.image_path.startsWith('/static') ? editingLocation.image_path : assetUrl(editingLocation.image_path)}
                                                alt={editingLocation.name}
                                                className="w-16 h-16 rounded-lg object-cover border border-white/10"
                                            />
                                        ) : (
                                            <div className="w-16 h-16 rounded-lg bg-gray-800 border border-white/10 flex items-center justify-center">
                                                <ImageIcon size={20} className="text-gray-600" />
                                            </div>
                                        )}
                                        <button
                                            type="button"
                                            onClick={() => imageInputRef.current?.click()}
                                            disabled={uploadingImage}
                                            className="flex items-center gap-1.5 px-3 py-1.5 text-xs bg-gray-800 text-gray-300 rounded-lg hover:bg-gray-700 transition-colors disabled:opacity-40"
                                        >
                                            {uploadingImage ? <Loader2 size={12} className="animate-spin" /> : <Upload size={12} />}
                                            {uploadingImage ? 'Uploading...' : 'Upload'}
                                        </button>
                                    </div>
                                </div>
                            )}
                            <div className="flex gap-2 justify-end mt-4">
                                <button onClick={resetForm} className="px-4 py-2 text-gray-400 hover:text-white transition-colors">
                                    Cancel
                                </button>
                                <button
                                    onClick={handleSave}
                                    disabled={createMutation.isPending || updateMutation.isPending}
                                    className="px-4 py-2 bg-blue-600 text-white rounded-lg font-medium hover:bg-blue-700 disabled:opacity-50 transition-colors"
                                >
                                    {editingLocation ? 'Update' : 'Create'}
                                </button>
                            </div>
                        </motion.div>
                    </motion.div>
                )}
            </AnimatePresence>
        </RoleplayPageShell>
    );
}
