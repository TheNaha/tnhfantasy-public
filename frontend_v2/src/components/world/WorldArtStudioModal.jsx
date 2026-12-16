import React, { useEffect, useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { buildQueryKey, QUERY_KEYS } from '../../constants/queryKeys';
import {
    Check,
    ChevronDown,
    ChevronUp,
    Compass,
    Image as ImageIcon,
    Loader2,
    MapPin,
    Palette,
    RefreshCw,
    SlidersHorizontal,
    Sparkles,
    User,
    Users,
    Wand2,
    X,
} from 'lucide-react';
import toast from 'react-hot-toast';
import ModalOverlay from '../common/ModalOverlay';
import ModelSelector from '../ModelSelector';
import { api } from '../../api';

const FAMILY_PRESETS = {
    illustrious: {
        label: 'Illustrious XL',
        badge: 'Danbooru Tags',
        steps: 28,
        cfg: 5.5,
        sampler_name: 'euler_ancestral',
        scheduler: 'normal',
        negative_prompt:
            'lowres, bad quality, worst quality, text, watermark, signature, logo, blurry, jpeg artifacts, username, artist name, bad anatomy, extra digits',
    },
    pony: {
        label: 'Pony XL',
        badge: 'Score + Booru',
        steps: 28,
        cfg: 6.0,
        sampler_name: 'euler_ancestral',
        scheduler: 'normal',
        negative_prompt:
            'score_6, score_5, score_4, lowres, bad quality, worst quality, text, watermark, signature, blurry, 3d, realistic, photo, bad anatomy',
    },
    sdxl: {
        label: 'SDXL',
        badge: 'Natural Prose',
        steps: 26,
        cfg: 6.5,
        sampler_name: 'dpmpp_2m',
        scheduler: 'karras',
        negative_prompt: 'lowres, blurry, worst quality, text, watermark, signature, deformed, bad anatomy',
    },
    flux: {
        label: 'Flux',
        badge: 'Natural Prose',
        steps: 24,
        cfg: 3.5,
        sampler_name: 'euler',
        scheduler: 'simple',
        negative_prompt: '',
    },
};

function itemKey(kind, targetId) {
    return `${kind}:${targetId || 'world'}`;
}

export default function WorldArtStudioModal({ isOpen, onClose, world, dashboard, onQueued, initialFocusKey = null }) {
    const queryClient = useQueryClient();
    const savedProfile = world?.art_prompts?.studio_profile || {};

    const [modelFamily, setModelFamily] = useState(savedProfile.model_family || 'illustrious');
    const [checkpoint, setCheckpoint] = useState(savedProfile.checkpoint || '');
    const [lora, setLora] = useState(savedProfile.lora || '');
    const [styleHint, setStyleHint] = useState(savedProfile.style_hint || '');
    const [showAdvanced, setShowAdvanced] = useState(false);

    const preset = FAMILY_PRESETS[modelFamily] || FAMILY_PRESETS.illustrious;
    const [steps, setSteps] = useState(savedProfile.steps ?? preset.steps);
    const [cfg, setCfg] = useState(savedProfile.cfg ?? preset.cfg);
    const [samplerName, setSamplerName] = useState(savedProfile.sampler_name || preset.sampler_name);
    const [scheduler, setScheduler] = useState(savedProfile.scheduler || preset.scheduler);
    const [negativePrompt, setNegativePrompt] = useState(
        savedProfile.negative_prompt !== undefined ? savedProfile.negative_prompt : preset.negative_prompt
    );

    const [selectedKeys, setSelectedKeys] = useState(() => new Set());
    const [promptsByKey, setPromptsByKey] = useState({});
    const [expandedKey, setExpandedKey] = useState(null);
    const [suggestingAll, setSuggestingAll] = useState(false);
    const [suggestingKey, setSuggestingKey] = useState(null);
    const [queuing, setQueuing] = useState(false);

    const allItems = useMemo(() => {
        if (!world) return [];
        const list = [
            {
                key: itemKey('cover'),
                kind: 'cover',
                target_id: null,
                label: `${world.name} — Cover Banner`,
                group: 'World',
                hasArt: Boolean(world.cover_image_path),
                defaultPrompt: world.art_prompts?.banner_prompt || '',
                width: 1216,
                height: 832,
            },
            {
                key: itemKey('map'),
                kind: 'map',
                target_id: null,
                label: `${world.name} — Atlas Map`,
                group: 'World',
                hasArt: Boolean(world.map_image_path),
                defaultPrompt: world.art_prompts?.map_prompt || '',
                width: 1024,
                height: 1024,
            },
        ];
        for (const loc of dashboard?.locations || []) {
            list.push({
                key: itemKey('location', loc.id),
                kind: 'location',
                target_id: loc.id,
                label: loc.name,
                group: 'Locations',
                hasArt: Boolean(loc.image_path),
                defaultPrompt: loc.image_prompt || '',
                width: 1216,
                height: 832,
            });
        }
        for (const sc of (dashboard?.scenarios || []).slice(0, 8)) {
            list.push({
                key: itemKey('scenario', sc.id),
                kind: 'scenario',
                target_id: sc.id,
                label: sc.name,
                group: 'Scenarios',
                hasArt: Boolean(sc.cover_image_path),
                defaultPrompt: '',
                width: 1216,
                height: 832,
            });
        }
        for (const ch of dashboard?.characters || []) {
            list.push({
                key: itemKey('avatar', ch.id),
                kind: 'avatar',
                target_id: ch.id,
                label: ch.name,
                group: 'Cast Portraits',
                hasArt: Boolean(ch.avatar_path),
                defaultPrompt: '',
                width: 832,
                height: 1216,
            });
        }
        for (const pr of dashboard?.personas || []) {
            list.push({
                key: itemKey('persona', pr.id),
                kind: 'persona',
                target_id: pr.id,
                label: `${pr.name} (Persona)`,
                group: 'Personas',
                hasArt: Boolean(pr.avatar_path),
                defaultPrompt: '',
                width: 832,
                height: 1216,
            });
        }
        return list;
    }, [world, dashboard]);

    // Pre-select focused item (if launched from Gallery/Lightbox) or missing World + Cast + Persona + Location items
    useEffect(() => {
        if (!isOpen || !allItems.length) return;
        const initial = new Set();
        const initialPrompts = {};
        for (const item of allItems) {
            if (initialFocusKey) {
                if (item.key === initialFocusKey) initial.add(item.key);
            } else if (!item.hasArt && item.group !== 'Scenarios') {
                initial.add(item.key);
            }
            if (item.defaultPrompt) {
                initialPrompts[item.key] = {
                    prompt: item.defaultPrompt,
                    width: item.width,
                    height: item.height,
                };
            }
        }
        setSelectedKeys(initial);
        if (initialFocusKey) setExpandedKey(initialFocusKey);
        setPromptsByKey((prev) => ({ ...initialPrompts, ...prev }));
    }, [isOpen, allItems, initialFocusKey]);

    const handleFamilyChange = (family) => {
        setModelFamily(family);
        const p = FAMILY_PRESETS[family] || FAMILY_PRESETS.illustrious;
        setSteps(p.steps);
        setCfg(p.cfg);
        setSamplerName(p.sampler_name);
        setScheduler(p.scheduler);
        setNegativePrompt(p.negative_prompt);
    };

    const toggleItem = (key) => {
        setSelectedKeys((prev) => {
            const next = new Set(prev);
            if (next.has(key)) next.delete(key);
            else next.add(key);
            return next;
        });
    };

    const selectMissing = () => {
        setSelectedKeys(new Set(allItems.filter((i) => !i.hasArt).map((i) => i.key)));
    };

    const handleSuggestPrompts = async (singleItem = null) => {
        const targets = singleItem
            ? [singleItem]
            : allItems.filter((i) => selectedKeys.has(i.key));
        if (!targets.length) {
            toast.error('Select at least one illustration target first');
            return;
        }
        if (singleItem) setSuggestingKey(singleItem.key);
        else setSuggestingAll(true);

        try {
            const res = await api.post(`/api/v2/worlds/${world.id}/art-studio/suggest-prompts`, {
                model_family: modelFamily,
                style_hint: styleHint,
                targets: targets.map((t) => ({ kind: t.kind, target_id: t.target_id })),
            });
            const updates = {};
            for (const p of res?.prompts || []) {
                const k = itemKey(p.kind, p.target_id);
                updates[k] = {
                    prompt: p.prompt || '',
                    negative_prompt: p.negative_prompt,
                    width: p.width,
                    height: p.height,
                };
            }
            setPromptsByKey((prev) => ({ ...prev, ...updates }));
            toast.success(
                singleItem
                    ? `Updated prompt for ${singleItem.label}`
                    : `LLM wrote ${Object.keys(updates).length} ${preset.label} prompts`
            );
        } catch (err) {
            toast.error(err?.message || 'Failed to generate prompts with LLM');
        } finally {
            setSuggestingAll(false);
            setSuggestingKey(null);
        }
    };

    const handleBatchQueue = async () => {
        const chosen = allItems.filter((i) => selectedKeys.has(i.key));
        if (!chosen.length || queuing) return;

        setQueuing(true);
        try {
            // Auto-generate prompts via LLM for any selected items that don't have one yet
            const missingPrompts = chosen.filter((i) => !(promptsByKey[i.key]?.prompt || '').trim());
            let workingPrompts = { ...promptsByKey };
            if (missingPrompts.length > 0) {
                const res = await api.post(`/api/v2/worlds/${world.id}/art-studio/suggest-prompts`, {
                    model_family: modelFamily,
                    style_hint: styleHint,
                    targets: missingPrompts.map((t) => ({ kind: t.kind, target_id: t.target_id })),
                });
                for (const p of res?.prompts || []) {
                    const k = itemKey(p.kind, p.target_id);
                    workingPrompts[k] = {
                        prompt: p.prompt || '',
                        negative_prompt: p.negative_prompt,
                        width: p.width,
                        height: p.height,
                    };
                }
                setPromptsByKey(workingPrompts);
            }

            const batchItems = chosen
                .map((i) => {
                    const entry = workingPrompts[i.key] || {};
                    const prompt = (entry.prompt || i.defaultPrompt || '').trim();
                    if (!prompt) return null;
                    return {
                        kind: i.kind,
                        target_id: i.target_id,
                        prompt,
                        negative_prompt: entry.negative_prompt !== undefined ? entry.negative_prompt : negativePrompt,
                        width: entry.width || i.width,
                        height: entry.height || i.height,
                    };
                })
                .filter(Boolean);

            if (!batchItems.length) {
                toast.error('No prompts ready to queue');
                return;
            }

            const res = await api.post(`/api/v2/worlds/${world.id}/art-studio/batch-generate`, {
                model_family: modelFamily,
                checkpoint: checkpoint || null,
                lora: lora || null,
                style_hint: styleHint,
                negative_prompt: negativePrompt,
                steps: Number(steps) || preset.steps,
                cfg: Number(cfg) || preset.cfg,
                sampler_name: samplerName,
                scheduler,
                items: batchItems,
            });
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            // Real dashboard key is ['world_vault','worlds',id,'dashboard',tl];
            // the bare ['worlds', id] matched nothing (FK-2).
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.WORLDS, world.id) });
            toast.success(`Queued ${res?.queued_count || batchItems.length} ${preset.label} illustration jobs`);
            onQueued?.(res);
            onClose?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to queue world art batch');
        } finally {
            setQueuing(false);
        }
    };

    if (!isOpen || !world) return null;

    const groups = ['World', 'Cast Portraits', 'Personas', 'Locations', 'Scenarios'].filter((g) =>
        allItems.some((i) => i.group === g)
    );

    const groupIcon = (g) => {
        if (g === 'World') return <Compass size={13} className="text-cyan-400" />;
        if (g === 'Cast Portraits') return <Users size={13} className="text-purple-400" />;
        if (g === 'Personas') return <User size={13} className="text-emerald-400" />;
        if (g === 'Locations') return <MapPin size={13} className="text-amber-400" />;
        return <Sparkles size={13} className="text-indigo-400" />;
    };

    return (
        <ModalOverlay isOpen={isOpen} onClose={onClose} className="z-50 bg-black/75 backdrop-blur-sm p-3 sm:p-6">
            <div
                role="dialog"
                aria-modal="true"
                aria-label="World Art Studio"
                onClick={(e) => e.stopPropagation()}
                className="w-full max-w-4xl max-h-[88vh] bg-gray-950 border border-white/10 rounded-2xl shadow-2xl overflow-hidden flex flex-col"
            >
                {/* Header */}
                <div className="flex items-center justify-between px-5 py-4 border-b border-white/10 bg-gray-900/70">
                    <div className="flex items-center gap-2.5">
                        <div className="w-9 h-9 rounded-xl bg-cyan-500/15 border border-cyan-400/30 flex items-center justify-center text-cyan-300">
                            <Palette size={18} />
                        </div>
                        <div>
                            <h2 className="text-base font-bold text-white">World Art Studio — {world.name}</h2>
                            <p className="text-xs text-gray-400">
                                Pick a model preset and let the LLM author consistent prompts across your entire world.
                            </p>
                        </div>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        aria-label="Close Art Studio"
                        className="p-1.5 rounded-lg text-gray-400 hover:text-white hover:bg-white/10 transition-colors"
                    >
                        <X size={18} />
                    </button>
                </div>

                {/* Body */}
                <div className="flex-1 overflow-y-auto p-5 space-y-5">
                    {/* Step 1: Simple Preset & Model Controls */}
                    <div className="rounded-xl border border-white/10 bg-gray-900/50 p-4 space-y-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="text-xs font-semibold uppercase tracking-wider text-cyan-300">
                                Model Family Preset
                            </span>
                            <div className="flex flex-wrap gap-1.5">
                                {Object.entries(FAMILY_PRESETS).map(([id, cfgItem]) => (
                                    <button
                                        key={id}
                                        type="button"
                                        onClick={() => handleFamilyChange(id)}
                                        className={`px-3 py-1.5 rounded-lg text-xs font-semibold border transition-all ${
                                            modelFamily === id
                                                ? 'bg-cyan-500 text-slate-950 border-cyan-400 shadow'
                                                : 'bg-gray-900 text-gray-300 border-white/10 hover:border-white/25'
                                        }`}
                                    >
                                        {cfgItem.label}
                                        <span className={`ml-1.5 text-2xs ${modelFamily === id ? 'text-slate-900/80' : 'text-gray-500'}`}>
                                            {cfgItem.badge}
                                        </span>
                                    </button>
                                ))}
                            </div>
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                            <div>
                                <div className="flex items-center justify-between mb-1">
                                    <label className="block text-xs font-medium text-gray-300">Checkpoint</label>
                                    {checkpoint && (
                                        <button
                                            type="button"
                                            onClick={() => setCheckpoint('')}
                                            className="text-3xs text-gray-400 hover:text-gray-200 transition-colors"
                                        >
                                            Reset default
                                        </button>
                                    )}
                                </div>
                                <ModelSelector
                                    directory="models/checkpoints"
                                    value={checkpoint}
                                    onChange={(m) => setCheckpoint(typeof m === 'string' ? m : (m?.name || m?.path || ''))}
                                    placeholder="Default configured checkpoint"
                                />
                            </div>
                            <div>
                                <label className="block text-xs font-medium text-gray-300 mb-1">
                                    World Style Hint <span className="text-gray-500">(optional)</span>
                                </label>
                                <input
                                    type="text"
                                    value={styleHint}
                                    onChange={(e) => setStyleHint(e.target.value)}
                                    placeholder="e.g. anime background, makoto shinkai style, moody lighting"
                                    className="w-full px-3 py-2 rounded-lg bg-gray-950 border border-white/10 text-xs text-white placeholder-gray-500 focus:outline-none focus:border-cyan-500/60"
                                />
                            </div>
                        </div>

                        {/* Collapsible Advanced Settings */}
                        <div className="pt-1 border-t border-white/5">
                            <button
                                type="button"
                                onClick={() => setShowAdvanced((v) => !v)}
                                className="inline-flex items-center gap-1.5 text-xs font-medium text-gray-400 hover:text-white transition-colors"
                            >
                                <SlidersHorizontal size={13} />
                                Advanced settings (LoRA, negative prompt, steps {steps}, CFG {cfg}, {samplerName})
                                {showAdvanced ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                            </button>

                            {showAdvanced && (
                                <div className="mt-3 space-y-3 pt-3 border-t border-white/5">
                                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                                        <div>
                                            <div className="flex items-center justify-between mb-1">
                                                <label className="block text-xs font-medium text-gray-300">LoRA (optional)</label>
                                                {lora && (
                                                    <button
                                                        type="button"
                                                        onClick={() => setLora('')}
                                                        className="text-3xs text-gray-400 hover:text-gray-200 transition-colors"
                                                    >
                                                        Clear
                                                    </button>
                                                )}
                                            </div>
                                            <ModelSelector
                                                directory="models/loras"
                                                value={lora}
                                                onChange={(m) => setLora(typeof m === 'string' ? m : (m?.name || m?.path || ''))}
                                                placeholder="None"
                                            />
                                        </div>
                                        <div className="grid grid-cols-2 gap-2">
                                            <div>
                                                <label className="block text-xs font-medium text-gray-300 mb-1">Steps</label>
                                                <input
                                                    type="number"
                                                    min={1}
                                                    max={80}
                                                    value={steps}
                                                    onChange={(e) => setSteps(e.target.value)}
                                                    className="w-full px-2.5 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                                />
                                            </div>
                                            <div>
                                                <label className="block text-xs font-medium text-gray-300 mb-1">CFG</label>
                                                <input
                                                    type="number"
                                                    step="0.5"
                                                    min={1}
                                                    max={20}
                                                    value={cfg}
                                                    onChange={(e) => setCfg(e.target.value)}
                                                    className="w-full px-2.5 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                                />
                                            </div>
                                        </div>
                                    </div>
                                    <div className="grid grid-cols-2 gap-3">
                                        <div>
                                            <label className="block text-xs font-medium text-gray-300 mb-1">Sampler</label>
                                            <input
                                                type="text"
                                                value={samplerName}
                                                onChange={(e) => setSamplerName(e.target.value)}
                                                className="w-full px-2.5 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                            />
                                        </div>
                                        <div>
                                            <label className="block text-xs font-medium text-gray-300 mb-1">Scheduler</label>
                                            <input
                                                type="text"
                                                value={scheduler}
                                                onChange={(e) => setScheduler(e.target.value)}
                                                className="w-full px-2.5 py-1.5 rounded-lg bg-gray-950 border border-white/10 text-xs text-white"
                                            />
                                        </div>
                                    </div>
                                    <div>
                                        <label className="block text-xs font-medium text-gray-300 mb-1">Negative Prompt</label>
                                        <textarea
                                            rows={2}
                                            value={negativePrompt}
                                            onChange={(e) => setNegativePrompt(e.target.value)}
                                            className="w-full px-3 py-2 rounded-lg bg-gray-950 border border-white/10 text-xs text-gray-200 focus:outline-none focus:border-cyan-500/60"
                                        />
                                    </div>
                                </div>
                            )}
                        </div>
                    </div>

                    {/* Step 2: Targets & Prompts */}
                    <div className="space-y-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                                <span className="text-xs font-semibold uppercase tracking-wider text-gray-300">
                                    Illustrations ({selectedKeys.size} selected)
                                </span>
                                <button
                                    type="button"
                                    onClick={selectMissing}
                                    className="text-2xs text-cyan-400 hover:text-cyan-300"
                                >
                                    Select missing
                                </button>
                                <span className="text-gray-600">·</span>
                                <button
                                    type="button"
                                    onClick={() => setSelectedKeys(new Set())}
                                    className="text-2xs text-gray-400 hover:text-gray-200"
                                >
                                    Clear
                                </button>
                            </div>
                            <button
                                type="button"
                                disabled={suggestingAll || selectedKeys.size === 0}
                                onClick={() => handleSuggestPrompts(null)}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-500/20 hover:bg-indigo-500/30 border border-indigo-400/40 text-xs font-semibold text-indigo-200 disabled:opacity-40 transition-colors"
                            >
                                {suggestingAll ? <Loader2 size={13} className="animate-spin" /> : <Wand2 size={13} />}
                                Write Prompts with LLM ({preset.label})
                            </button>
                        </div>

                        {groups.map((group) => (
                            <div key={group} className="space-y-1.5">
                                <h3 className="text-xs font-semibold text-gray-400 flex items-center gap-1.5 pt-1">
                                    {groupIcon(group)} {group}
                                </h3>
                                <div className="space-y-1.5">
                                    {allItems
                                        .filter((i) => i.group === group)
                                        .map((item) => {
                                            const checked = selectedKeys.has(item.key);
                                            const expanded = expandedKey === item.key;
                                            const entry = promptsByKey[item.key] || {};
                                            const currentPrompt = entry.prompt ?? item.defaultPrompt ?? '';
                                            return (
                                                <div
                                                    key={item.key}
                                                    className={`rounded-xl border transition-colors ${
                                                        checked
                                                            ? 'border-cyan-500/40 bg-cyan-950/15'
                                                            : 'border-white/10 bg-gray-900/40'
                                                    }`}
                                                >
                                                    <div className="flex items-center justify-between gap-2 px-3 py-2.5">
                                                        <button
                                                            type="button"
                                                            onClick={() => toggleItem(item.key)}
                                                            className="flex items-center gap-2.5 min-w-0 flex-1 text-left"
                                                        >
                                                            <span
                                                                className={`w-4 h-4 rounded border flex items-center justify-center shrink-0 ${
                                                                    checked
                                                                        ? 'bg-cyan-500 border-cyan-400 text-slate-950'
                                                                        : 'border-white/25 bg-gray-950'
                                                                }`}
                                                            >
                                                                {checked && <Check size={11} strokeWidth={3} />}
                                                            </span>
                                                            <div className="min-w-0 flex-1">
                                                                <div className="flex items-center gap-2">
                                                                    <span className="text-xs font-semibold text-white truncate">
                                                                        {item.label}
                                                                    </span>
                                                                    <span className="text-2xs text-gray-500 shrink-0">
                                                                        {entry.width || item.width}×{entry.height || item.height}
                                                                    </span>
                                                                    {item.hasArt ? (
                                                                        <span className="text-2xs px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-400/25 shrink-0">
                                                                            Has art
                                                                        </span>
                                                                    ) : (
                                                                        <span className="text-2xs px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-400/25 shrink-0">
                                                                            Missing
                                                                        </span>
                                                                    )}
                                                                </div>
                                                                {currentPrompt && !expanded && (
                                                                    <p className="text-2xs text-gray-400 truncate mt-0.5">
                                                                        {currentPrompt}
                                                                    </p>
                                                                )}
                                                            </div>
                                                        </button>

                                                        <div className="flex items-center gap-1 shrink-0">
                                                            <button
                                                                type="button"
                                                                disabled={suggestingKey === item.key}
                                                                onClick={() => handleSuggestPrompts(item)}
                                                                title="Write / regenerate prompt for this item with LLM"
                                                                className="p-1.5 rounded-lg text-indigo-300 hover:bg-indigo-500/15 transition-colors disabled:opacity-40"
                                                            >
                                                                {suggestingKey === item.key ? (
                                                                    <Loader2 size={13} className="animate-spin" />
                                                                ) : (
                                                                    <RefreshCw size={13} />
                                                                )}
                                                            </button>
                                                            <button
                                                                type="button"
                                                                onClick={() => setExpandedKey(expanded ? null : item.key)}
                                                                title="Edit prompt manually"
                                                                className="px-2 py-1 rounded-lg text-2xs text-gray-400 hover:text-white hover:bg-white/10 transition-colors"
                                                            >
                                                                {expanded ? 'Hide' : 'Edit'}
                                                            </button>
                                                        </div>
                                                    </div>

                                                    {expanded && (
                                                        <div className="px-3 pb-3 pt-1 border-t border-white/5 space-y-2">
                                                            <textarea
                                                                rows={3}
                                                                value={currentPrompt}
                                                                onChange={(e) =>
                                                                    setPromptsByKey((prev) => ({
                                                                        ...prev,
                                                                        [item.key]: {
                                                                            ...entry,
                                                                            prompt: e.target.value,
                                                                            width: entry.width || item.width,
                                                                            height: entry.height || item.height,
                                                                        },
                                                                    }))
                                                                }
                                                                placeholder="Leave blank to auto-write with LLM on queue, or type your own prompt..."
                                                                className="w-full px-3 py-2 rounded-lg bg-gray-950 border border-white/10 text-xs text-gray-100 focus:outline-none focus:border-cyan-500/60"
                                                            />
                                                        </div>
                                                    )}
                                                </div>
                                            );
                                        })}
                                </div>
                            </div>
                        ))}
                    </div>
                </div>

                {/* Footer */}
                <div className="flex items-center justify-between gap-3 px-5 py-3.5 border-t border-white/10 bg-gray-900/70">
                    <span className="text-xs text-gray-400">
                        Missing prompts are auto-authored by the LLM for <strong>{preset.label}</strong> when queued.
                    </span>
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            onClick={onClose}
                            className="px-3.5 py-2 rounded-lg text-xs font-medium text-gray-300 hover:text-white hover:bg-white/5 transition-colors"
                        >
                            Cancel
                        </button>
                        <button
                            type="button"
                            disabled={queuing || selectedKeys.size === 0}
                            onClick={handleBatchQueue}
                            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-xs font-bold text-slate-950 shadow disabled:opacity-40 transition-colors"
                        >
                            {queuing ? <Loader2 size={14} className="animate-spin" /> : <ImageIcon size={14} />}
                            Queue {selectedKeys.size} Illustration{selectedKeys.size === 1 ? '' : 's'}
                        </button>
                    </div>
                </div>
            </div>
        </ModalOverlay>
    );
}
