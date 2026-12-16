import React, { useEffect, useState } from 'react';
import {
    CheckCircle2,
    Cpu,
    Database,
    Play,
    Plus,
    RefreshCw,
    Search,
    ShieldCheck,
    Sparkles,
    Trash2,
} from 'lucide-react';
import toast from 'react-hot-toast';
import { api } from '../../api';
import { useConfirmation } from '../../store/confirmationStore';

export default function EmbeddingsRerankerTab() {
    const { confirm } = useConfirmation();
    const [busySpaceIds, setBusySpaceIds] = useState(() => new Set());
    const [data, setData] = useState(null);
    const [loading, setLoading] = useState(true);
    const [rebuildingIds, setRebuildingIds] = useState({});
    const [showAddForm, setShowAddForm] = useState(false);
    const [newSpace, setNewSpace] = useState({
        name: '',
        backend: 'openai_compatible',
        provider_id: 'omniroute',
        model_name: '',
    });
    const [savingReranker, setSavingReranker] = useState(false);
    const [pendingMinScore, setPendingMinScore] = useState(null);

    // Live Retrieval Tester
    const [testQuery, setTestQuery] = useState('');
    const [testWorldId, setTestWorldId] = useState('');
    const [testSpaceId, setTestSpaceId] = useState('');
    const [testing, setTesting] = useState(false);
    const [testResult, setTestResult] = useState(null);

    const loadData = async () => {
        try {
            const res = await api.get('/api/v2/rag-studio/spaces');
            setData(res);
            const activeBuilds = {};
            for (const sp of res?.spaces || []) {
                if (sp.status === 'building' || sp.progress?.status === 'building') {
                    activeBuilds[sp.id] = true;
                }
            }
            setRebuildingIds(activeBuilds);
        } catch (err) {
            toast.error(err?.message || 'Failed to load RAG & Embeddings Studio');
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        loadData();
    }, []);

    // Poll while any space is actively rebuilding
    useEffect(() => {
        const activeList = Object.keys(rebuildingIds).filter((k) => rebuildingIds[k]);
        if (activeList.length === 0) return undefined;
        const timer = setInterval(() => {
            loadData();
        }, 2500);
        return () => clearInterval(timer);
    }, [rebuildingIds]);

    const handleActivate = async (spaceId, role) => {
        if (busySpaceIds.has(spaceId)) return;
        setBusySpaceIds((prev) => new Set(prev).add(spaceId));
        try {
            await api.post(`/api/v2/rag-studio/spaces/${encodeURIComponent(spaceId)}/activate`, { role });
            toast.success(role === 'active' ? 'Active embedding space switched' : 'Fallback embedding space updated');
            await loadData();
        } catch (err) {
            toast.error(err?.message || 'Failed to switch embedding space');
        } finally {
            setBusySpaceIds((prev) => {
                const next = new Set(prev);
                next.delete(spaceId);
                return next;
            });
        }
    };

    const handleRebuild = async (spaceId) => {
        setRebuildingIds((prev) => ({ ...prev, [spaceId]: true }));
        try {
            await api.post(`/api/v2/rag-studio/spaces/${encodeURIComponent(spaceId)}/rebuild`, { sync: false });
            toast.success('Index rebuild started in background');
            await loadData();
        } catch (err) {
            setRebuildingIds((prev) => ({ ...prev, [spaceId]: false }));
            toast.error(err?.message || 'Failed to start index rebuild');
        }
    };

    const handleDelete = async (spaceId) => {
        if (busySpaceIds.has(spaceId)) return;
        // FK-7: this was the last unconfirmed irreversible delete in the new
        // panels — every sibling goes through confirmationStore.
        const ok = await confirm({
            title: 'Delete Embedding Space',
            message: 'Delete this embedding space and all of its stored vectors? This cannot be undone.',
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) return;
        setBusySpaceIds((prev) => new Set(prev).add(spaceId));
        try {
            await api.delete(`/api/v2/rag-studio/spaces/${encodeURIComponent(spaceId)}`);
            toast.success('Embedding space deleted');
            await loadData();
        } catch (err) {
            toast.error(err?.message || 'Failed to delete space');
        } finally {
            setBusySpaceIds((prev) => {
                const next = new Set(prev);
                next.delete(spaceId);
                return next;
            });
        }
    };

    const handleCreateSpace = async (e) => {
        e.preventDefault();
        if (!newSpace.name.trim() || !newSpace.model_name.trim()) {
            toast.error('Name and model ID are required');
            return;
        }
        try {
            await api.post('/api/v2/rag-studio/spaces', {
                ...newSpace,
                provider_id: newSpace.backend === 'openai_compatible' ? newSpace.provider_id : null,
                probe: true,
            });
            toast.success(`Registered embedding space "${newSpace.name}"`);
            setNewSpace({ name: '', backend: 'openai_compatible', provider_id: 'omniroute', model_name: '' });
            setShowAddForm(false);
            await loadData();
        } catch (err) {
            toast.error(err?.message || 'Failed to register space');
        }
    };

    const handleUpdateReranker = async (patch) => {
        setSavingReranker(true);
        try {
            await api.patch('/api/v2/rag-studio/reranker', patch);
            toast.success('CPU Reranker settings saved');
            await loadData();
        } catch (err) {
            toast.error(err?.message || 'Failed to save reranker settings');
        } finally {
            setSavingReranker(false);
        }
    };

    const handleTestRetrieval = async (e) => {
        e.preventDefault();
        if (!testQuery.trim()) return;
        setTesting(true);
        try {
            const res = await api.post('/api/v2/rag-studio/test-retrieval', {
                query: testQuery.trim(),
                world_id: testWorldId || null,
                space_id: testSpaceId || null,
                limit: 6,
            });
            setTestResult(res);
        } catch (err) {
            toast.error(err?.message || 'Retrieval test failed');
        } finally {
            setTesting(false);
        }
    };

    if (loading) {
        return <div className="p-8 text-sm text-gray-400">Loading Embeddings &amp; Reranker Studio…</div>;
    }

    const spaces = data?.spaces || [];
    const corpus = data?.corpus || { lorebook_entries: 0, character_memories: 0, timeline_episodes: 0, total: 0 };
    const reranker = data?.reranker || { enabled: true, model: 'cross-encoder/ms-marco-MiniLM-L-6-v2', min_score: -2.0 };
    const availableRerankers = data?.available_rerankers || [];
    const providers = data?.providers || [];
    const worlds = data?.worlds || [];

    return (
        <div className="space-y-6">
            {/* Header & Corpus Summary */}
            <div className="rounded-2xl border border-white/10 bg-gray-900/60 p-5 flex flex-wrap items-center justify-between gap-4">
                <div>
                    <div className="flex items-center gap-2 text-cyan-300 text-xs font-semibold uppercase tracking-wider">
                        <Database size={14} /> Dynamic Multi-Embedding Vector Store (pgvector)
                    </div>
                    <h2 className="text-lg font-bold text-white mt-1">Embeddings &amp; CPU Reranker Studio</h2>
                    <p className="text-xs text-gray-400 mt-0.5">
                        Store multiple embedding spaces at each model&apos;s full native dimensions (384, 768, 1536, 3072+), switch active spaces in real time, and refine hybrid RRF matches with a local CPU Cross-Encoder.
                    </p>
                </div>
                <div className="flex items-center gap-3 flex-wrap">
                    <div className="px-3 py-2 rounded-xl bg-white/5 border border-white/10 text-xs text-gray-300">
                        Corpus: <span className="font-bold text-white">{corpus.total}</span> items (
                        {corpus.lorebook_entries} lore · {corpus.character_memories} memories · {corpus.timeline_episodes} episodes)
                    </div>
                    <button
                        type="button"
                        onClick={() => setShowAddForm((v) => !v)}
                        className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold transition-colors"
                    >
                        <Plus size={14} /> Add Embedding Space
                    </button>
                </div>
            </div>

            {/* Register New Space Form */}
            {showAddForm && (
                <form
                    onSubmit={handleCreateSpace}
                    className="rounded-2xl border border-cyan-500/30 bg-gray-900/80 p-5 grid grid-cols-1 md:grid-cols-4 gap-3"
                >
                    <div>
                        <label className="block text-2xs text-gray-400 mb-1">Display Name</label>
                        <input
                            type="text"
                            value={newSpace.name}
                            onChange={(e) => setNewSpace((s) => ({ ...s, name: e.target.value }))}
                            placeholder="e.g. Gemini Embedding 2"
                            className="w-full rounded-lg bg-gray-950 border border-white/15 px-3 py-2 text-xs text-white"
                        />
                    </div>
                    <div>
                        <label className="block text-2xs text-gray-400 mb-1">Backend</label>
                        <select
                            value={newSpace.backend}
                            onChange={(e) => setNewSpace((s) => ({ ...s, backend: e.target.value }))}
                            className="w-full rounded-lg bg-gray-950 border border-white/15 px-3 py-2 text-xs text-white"
                        >
                            <option value="openai_compatible">Remote OpenAI-Compatible (OmniRoute)</option>
                            <option value="local_sentence_transformers">Local CPU (sentence-transformers)</option>
                        </select>
                    </div>
                    {newSpace.backend === 'openai_compatible' ? (
                        <div>
                            <label className="block text-2xs text-gray-400 mb-1">Provider</label>
                            <select
                                value={newSpace.provider_id}
                                onChange={(e) => setNewSpace((s) => ({ ...s, provider_id: e.target.value }))}
                                className="w-full rounded-lg bg-gray-950 border border-white/15 px-3 py-2 text-xs text-white"
                            >
                                {providers.map((p) => (
                                    <option key={p.id} value={p.id}>
                                        {p.name || p.id} ({p.id})
                                    </option>
                                ))}
                            </select>
                        </div>
                    ) : (
                        <div className="flex items-end text-xs text-gray-500 pb-2">Runs locally on CPU</div>
                    )}
                    <div>
                        <label className="block text-2xs text-gray-400 mb-1">Model Name</label>
                        <div className="flex gap-2">
                            <input
                                type="text"
                                value={newSpace.model_name}
                                onChange={(e) => setNewSpace((s) => ({ ...s, model_name: e.target.value }))}
                                placeholder={newSpace.backend === 'openai_compatible' ? 'gemini/gemini-embedding-2' : 'BAAI/bge-small-en-v1.5'}
                                className="flex-1 rounded-lg bg-gray-950 border border-white/15 px-3 py-2 text-xs text-white"
                            />
                            <button
                                type="submit"
                                className="px-3.5 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold shrink-0"
                            >
                                Register
                            </button>
                        </div>
                    </div>
                </form>
            )}

            {/* Embedding Spaces Grid */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                {spaces.map((sp) => {
                    const isBuilding = sp.status === 'building' || sp.progress?.status === 'building' || rebuildingIds[sp.id];
                    const pct =
                        corpus.total > 0 ? Math.min(100, Math.round(((sp.vector_count || 0) / corpus.total) * 100)) : 100;
                    return (
                        <div
                            key={sp.id}
                            className={`rounded-2xl border p-5 space-y-3 transition-colors ${
                                sp.is_active
                                    ? 'border-cyan-400/50 bg-cyan-950/20'
                                    : sp.is_fallback
                                        ? 'border-amber-400/35 bg-amber-950/15'
                                        : 'border-white/10 bg-gray-900/60'
                            }`}
                        >
                            <div className="flex items-start justify-between gap-3">
                                <div className="min-w-0">
                                    <div className="flex items-center gap-2 flex-wrap">
                                        <h3 className="text-sm font-bold text-white truncate">{sp.name}</h3>
                                        {sp.is_active && (
                                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-cyan-500/20 border border-cyan-400/40 text-2xs font-semibold text-cyan-200">
                                                <CheckCircle2 size={10} /> ACTIVE PRIMARY
                                            </span>
                                        )}
                                        {sp.is_fallback && (
                                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/20 border border-amber-400/40 text-2xs font-semibold text-amber-200">
                                                <ShieldCheck size={10} /> STANDBY FALLBACK
                                            </span>
                                        )}
                                    </div>
                                    <div className="text-2xs text-gray-400 mt-1 font-mono truncate">
                                        {sp.backend === 'openai_compatible' ? `${sp.provider_id} → ` : 'local CPU → '}
                                        {sp.model_name}
                                    </div>
                                </div>
                                <div className="text-right shrink-0">
                                    <div className="text-xs font-bold text-cyan-200">
                                        {sp.dimensions ? `${sp.dimensions}d` : 'auto-dim'}
                                    </div>
                                    <div className="text-2xs text-gray-400">
                                        {sp.vector_count || 0} / {corpus.total} ({pct}%)
                                    </div>
                                </div>
                            </div>

                            {/* Coverage Bar */}
                            <div className="h-1.5 w-full rounded-full bg-gray-800 overflow-hidden">
                                <div
                                    className={`h-full transition-all ${sp.status === 'error' ? 'bg-red-500' : 'bg-cyan-400'}`}
                                    style={{ width: `${isBuilding && sp.progress?.total ? Math.round((sp.progress.processed / sp.progress.total) * 100) : pct}%` }}
                                />
                            </div>

                            {sp.last_error && (
                                <div className="text-2xs text-red-300 bg-red-950/40 border border-red-500/30 rounded-lg px-2.5 py-1.5">
                                    {sp.last_error}
                                </div>
                            )}

                            <div className="flex items-center justify-between gap-2 flex-wrap pt-1">
                                <div className="flex items-center gap-2 flex-wrap">
                                    {!sp.is_active && (
                                        <button
                                            type="button"
                                            onClick={() => handleActivate(sp.id, 'active')}
                                            className="px-2.5 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/35 text-xs font-semibold text-cyan-200"
                                        >
                                            Set Active
                                        </button>
                                    )}
                                    {!sp.is_fallback && (
                                        <button
                                            type="button"
                                            onClick={() => handleActivate(sp.id, 'fallback')}
                                            className="px-2.5 py-1.5 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 border border-amber-400/30 text-xs font-medium text-amber-200"
                                        >
                                            Set Fallback
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        disabled={isBuilding}
                                        onClick={() => handleRebuild(sp.id)}
                                        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-white/10 hover:bg-white/15 border border-white/15 text-xs font-semibold text-white disabled:opacity-50"
                                    >
                                        <RefreshCw size={12} className={isBuilding ? 'animate-spin' : ''} />
                                        {isBuilding
                                            ? `Building (${sp.progress?.processed || 0}/${sp.progress?.total || corpus.total})…`
                                            : sp.vector_count > 0
                                                ? 'Rebuild Index'
                                                : 'Build Index'}
                                    </button>
                                </div>
                                {!sp.is_active && (
                                    <button
                                        type="button"
                                        disabled={busySpaceIds.has(sp.id)}
                                        onClick={() => handleDelete(sp.id)}
                                        className="p-1.5 rounded-lg text-gray-400 hover:text-red-300 hover:bg-red-500/10 disabled:opacity-40"
                                        title="Delete space"
                                        aria-label={`Delete embedding space ${sp.name}`}
                                    >
                                        <Trash2 size={14} />
                                    </button>
                                )}
                            </div>
                        </div>
                    );
                })}
            </div>

            {/* CPU Cross-Encoder Reranker Configuration */}
            <div className="rounded-2xl border border-white/10 bg-gray-900/60 p-5 space-y-4">
                <div className="flex items-center justify-between gap-3 flex-wrap">
                    <div className="flex items-center gap-2">
                        <Cpu size={16} className="text-purple-400" />
                        <div>
                            <h3 className="text-sm font-bold text-white">Local CPU Cross-Encoder Reranker</h3>
                            <p className="text-xs text-gray-400">
                                Rescores top-15 Hybrid RRF candidates so unrelated hobbies or trivia never leak into the Actor prompt.
                            </p>
                        </div>
                    </div>
                    <label className="inline-flex items-center gap-2 text-xs font-semibold text-gray-200 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={!!reranker.enabled}
                            disabled={savingReranker}
                            onChange={(e) => handleUpdateReranker({ enabled: e.target.checked })}
                            className="rounded border-white/20 bg-gray-950 text-purple-500"
                        />
                        Enabled
                    </label>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div>
                        <label className="block text-2xs text-gray-400 mb-1">CPU Reranker Model</label>
                        <select
                            value={reranker.model}
                            disabled={savingReranker}
                            onChange={(e) => handleUpdateReranker({ model: e.target.value })}
                            className="w-full rounded-lg bg-gray-950 border border-white/15 px-3 py-2 text-xs text-white"
                        >
                            {availableRerankers.map((m) => (
                                <option key={m.id} value={m.id}>
                                    {m.name}
                                </option>
                            ))}
                        </select>
                    </div>
                    <div>
                        <label className="block text-2xs text-gray-400 mb-1">
                            Minimum Relevance Score Cutoff ({pendingMinScore ?? reranker.min_score})
                        </label>
                        <input
                            type="range"
                            min="-8"
                            max="4"
                            step="0.5"
                            value={pendingMinScore ?? reranker.min_score}
                            disabled={savingReranker}
                            aria-label="Minimum relevance score cutoff"
                            onChange={(e) => setPendingMinScore(parseFloat(e.target.value))}
                            onMouseUp={(e) => { handleUpdateReranker({ min_score: parseFloat(e.target.value) }); setPendingMinScore(null); }}
                            onTouchEnd={(e) => { handleUpdateReranker({ min_score: parseFloat(e.target.value) }); setPendingMinScore(null); }}
                            // Keyboard arrows only fire onChange; save the pending
                            // value on blur instead of discarding it silently.
                            onBlur={() => {
                                if (pendingMinScore !== null && pendingMinScore !== reranker.min_score) {
                                    handleUpdateReranker({ min_score: pendingMinScore });
                                }
                                setPendingMinScore(null);
                            }}
                            className="w-full accent-purple-400"
                        />
                        <div className="flex justify-between text-2xs text-gray-500">
                            <span>-8 (Permissive)</span>
                            <span>-2 (Balanced)</span>
                            <span>+4 (Strict)</span>
                        </div>
                    </div>
                </div>
            </div>

            {/* Live Retrieval Tester */}
            <div className="rounded-2xl border border-white/10 bg-gray-900/60 p-5 space-y-4">
                <div className="flex items-center gap-2">
                    <Sparkles size={16} className="text-emerald-400" />
                    <h3 className="text-sm font-bold text-white">Live Hybrid RRF + Reranker Tester</h3>
                </div>
                <form onSubmit={handleTestRetrieval} className="grid grid-cols-1 md:grid-cols-4 gap-3">
                    <div className="md:col-span-2 relative">
                        <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
                        <input
                            type="text"
                            value={testQuery}
                            onChange={(e) => setTestQuery(e.target.value)}
                            placeholder="Test a scene query (e.g. 'walking through the rain to the convenience store')..."
                            className="w-full rounded-lg bg-gray-950 border border-white/15 pl-9 pr-3 py-2 text-xs text-white"
                        />
                    </div>
                    <select
                        value={testWorldId}
                        onChange={(e) => setTestWorldId(e.target.value)}
                        className="rounded-lg bg-gray-950 border border-white/15 px-3 py-2 text-xs text-white"
                    >
                        <option value="">All Worlds</option>
                        {worlds.map((w) => (
                            <option key={w.id} value={w.id}>
                                {w.name}
                            </option>
                        ))}
                    </select>
                    <div className="flex gap-2">
                        <select
                            value={testSpaceId}
                            onChange={(e) => setTestSpaceId(e.target.value)}
                            className="flex-1 rounded-lg bg-gray-950 border border-white/15 px-2.5 py-2 text-xs text-white"
                        >
                            <option value="">Active Space</option>
                            {spaces.map((sp) => (
                                <option key={sp.id} value={sp.id}>
                                    {sp.name}
                                </option>
                            ))}
                        </select>
                        <button
                            type="submit"
                            disabled={testing || !testQuery.trim()}
                            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold disabled:opacity-50 shrink-0"
                        >
                            <Play size={12} /> {testing ? 'Testing…' : 'Test'}
                        </button>
                    </div>
                </form>

                {testResult && (
                    <div className="space-y-2.5 pt-2">
                        <div className="text-2xs text-gray-400 flex items-center gap-3 flex-wrap">
                            <span>
                                Space: <strong className="text-cyan-200">{testResult.meta?.used_space || 'keyword-only'}</strong>
                                {testResult.meta?.used_fallback ? ' (fallback used)' : ''}
                            </span>
                            <span>Vector hits: {testResult.meta?.vector_hits ?? 0}</span>
                            <span>Keyword hits: {testResult.meta?.keyword_hits ?? 0}</span>
                            <span>Reranked: {testResult.meta?.reranked ? 'Yes' : 'No'}</span>
                        </div>
                        {(testResult.results || []).length === 0 ? (
                            <p className="text-xs text-gray-500">No lorebook entries passed the relevance cutoff.</p>
                        ) : (
                            <div className="space-y-2">
                                {testResult.results.map((r) => (
                                    <div key={r.id} className="rounded-xl bg-white/5 border border-white/10 p-3 space-y-1">
                                        <div className="flex items-center justify-between gap-2 text-2xs">
                                            <span className="font-semibold text-cyan-200">
                                                {(r.keys || []).join(', ') || (r.always_on ? 'Core World Rule (Always On)' : 'Lore Entry')}
                                            </span>
                                            {r.rerank_score != null && (
                                                <span className="px-2 py-0.5 rounded-full bg-purple-500/20 text-purple-200 font-mono">
                                                    score: {r.rerank_score}
                                                </span>
                                            )}
                                        </div>
                                        <p className="text-xs text-gray-300 leading-relaxed">{r.content}</p>
                                    </div>
                                ))}
                            </div>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
}
