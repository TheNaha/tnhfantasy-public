import React, { useEffect, useState } from 'react';
import { GitMerge, X, AlertTriangle, Check, Sparkles } from 'lucide-react';
import toast from 'react-hot-toast';
import ModalOverlay from '../common/ModalOverlay';
import { api } from '../../api';

export default function TimelineMergeModal({
    isOpen,
    onClose,
    targetTimeline,
    sourceTimeline,
    sourceCommit = null,
    onMerged,
}) {
    const [strategy, setStrategy] = useState('target_wins');
    const [summary, setSummary] = useState('');
    const [recordCanon, setRecordCanon] = useState(true);
    const [preview, setPreview] = useState(null);
    const [loadingPreview, setLoadingPreview] = useState(false);
    const [previewError, setPreviewError] = useState(null);
    const [merging, setMerging] = useState(false);

    useEffect(() => {
        if (!isOpen || !targetTimeline?.id || !sourceTimeline?.id) return;
        let cancelled = false;
        setLoadingPreview(true);
        setPreviewError(null);
        api.post(`/api/v2/timelines/${targetTimeline.id}/merge/preview`, {
            source_timeline_id: sourceTimeline.id,
            source_commit_id: sourceCommit?.id || null,
            strategy,
        })
            .then((res) => {
                if (cancelled) return;
                setPreview(res);
                setSummary((prev) => prev || res.suggested_summary || '');
            })
            .catch((err) => {
                if (!cancelled) setPreviewError(err?.message || 'Failed to compute merge preview');
            })
            .finally(() => {
                if (!cancelled) setLoadingPreview(false);
            });
        return () => {
            cancelled = true;
        };
    }, [isOpen, targetTimeline?.id, sourceTimeline?.id, sourceCommit?.id, strategy]);

    if (!isOpen || !targetTimeline || !sourceTimeline) return null;

    const handleMerge = async () => {
        setMerging(true);
        try {
            const res = await api.post(`/api/v2/timelines/${targetTimeline.id}/merge`, {
                source_timeline_id: sourceTimeline.id,
                source_commit_id: sourceCommit?.id || null,
                strategy,
                summary: summary.trim() || undefined,
                record_canon: recordCanon,
            });
            toast.success('Timelines merged');
            onMerged?.(res);
            onClose();
        } catch (err) {
            toast.error(err?.message || 'Failed to merge timelines');
        } finally {
            setMerging(false);
        }
    };

    const diff = preview?.diff || {};
    const conflicts = preview?.conflicts || [];

    return (
        <ModalOverlay onClose={onClose} className="z-50 bg-black/70 backdrop-blur-sm">
            <div
                role="dialog"
                aria-modal="true"
                aria-labelledby="merge-timeline-title"
                className="w-full max-w-xl bg-gray-900 border border-purple-500/30 rounded-2xl shadow-2xl overflow-hidden"
                onClick={(e) => e.stopPropagation()}
            >
                <div className="flex items-center justify-between px-6 py-4 border-b border-white/10 bg-purple-950/20">
                    <div className="flex items-center gap-2.5">
                        <GitMerge size={18} className="text-purple-400" />
                        <h3 id="merge-timeline-title" className="text-base font-bold text-white">
                            Merge Parallel Timelines
                        </h3>
                    </div>
                    <button type="button" onClick={onClose} aria-label="Close merge modal" className="text-gray-400 hover:text-white">
                        <X size={18} />
                    </button>
                </div>

                <div className="p-6 space-y-5 max-h-[75vh] overflow-y-auto custom-scrollbar">
                    <div className="rounded-xl border border-white/10 bg-white/5 p-3.5 text-xs text-gray-300 flex items-center justify-between gap-2 flex-wrap">
                        <div>
                            <span className="text-gray-400">From:</span>{' '}
                            <span className="font-semibold text-purple-300">{sourceTimeline.name}</span>
                            {sourceCommit && <span className="text-gray-500"> (#{sourceCommit.seq})</span>}
                        </div>
                        <span className="text-gray-500">→</span>
                        <div>
                            <span className="text-gray-400">Into:</span>{' '}
                            <span className="font-semibold text-cyan-300">{targetTimeline.name}</span>
                        </div>
                    </div>

                    <div className="space-y-1.5">
                        <label className="block text-xs font-semibold uppercase tracking-wider text-gray-400">
                            Conflict Resolution Strategy
                        </label>
                        <div className="grid grid-cols-2 gap-2">
                            {[
                                { id: 'target_wins', label: 'Keep target state on conflicts' },
                                { id: 'source_wins', label: 'Adopt incoming branch on conflicts' },
                            ].map((opt) => (
                                <button
                                    key={opt.id}
                                    type="button"
                                    onClick={() => setStrategy(opt.id)}
                                    className={`px-3 py-2 rounded-xl border text-xs font-medium text-left transition-colors ${
                                        strategy === opt.id
                                            ? 'border-purple-400/60 bg-purple-500/15 text-purple-100'
                                            : 'border-white/10 bg-gray-800/50 text-gray-400 hover:text-gray-200'
                                    }`}
                                >
                                    {opt.label}
                                </button>
                            ))}
                        </div>
                    </div>

                    {loadingPreview ? (
                        <div className="text-xs text-gray-400 py-4 text-center">Computing state reconciliation…</div>
                    ) : previewError ? (
                        <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-300 flex items-center gap-2">
                            <AlertTriangle size={14} className="shrink-0" />
                            <span>{previewError}</span>
                        </div>
                    ) : preview && (
                        <div className="space-y-3">
                            {(diff.added_inventory?.length > 0 || diff.added_quests?.length > 0) && (
                                <div className="rounded-xl border border-emerald-500/20 bg-emerald-500/10 p-3 space-y-1.5 text-xs">
                                    <div className="font-semibold text-emerald-300 flex items-center gap-1.5">
                                        <Check size={13} /> Carrying over into target
                                    </div>
                                    {diff.added_inventory?.length > 0 && (
                                        <div className="text-gray-200">
                                            <span className="text-gray-400">Inventory:</span> {diff.added_inventory.join(', ')}
                                        </div>
                                    )}
                                    {diff.added_quests?.length > 0 && (
                                        <div className="text-gray-200">
                                            <span className="text-gray-400">Quests:</span> {diff.added_quests.join('; ')}
                                        </div>
                                    )}
                                </div>
                            )}

                            {conflicts.length > 0 ? (
                                <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 p-3 space-y-2 text-xs">
                                    <div className="font-semibold text-amber-300">
                                        Reconciled Differences ({conflicts.length})
                                    </div>
                                    {conflicts.map((c) => (
                                        <div key={c.field} className="grid grid-cols-3 gap-2 text-[11px] border-t border-white/5 pt-1.5">
                                            <span className="text-gray-400 font-mono">{c.field}</span>
                                            <span className="text-gray-400 truncate" title={String(c.target_value)}>
                                                Target: {String(c.target_value)}
                                            </span>
                                            <span className="text-purple-200 font-medium truncate" title={String(c.resolved)}>
                                                → {String(c.resolved)}
                                            </span>
                                        </div>
                                    ))}
                                </div>
                            ) : (
                                <div className="rounded-xl border border-white/10 bg-white/5 p-3 text-xs text-gray-300">
                                    Clean merge — no scalar state conflicts between these timelines.
                                </div>
                            )}
                        </div>
                    )}

                    <div className="space-y-1.5">
                        <label htmlFor="merge-summary-input" className="block text-xs font-semibold uppercase tracking-wider text-gray-400">
                            Convergence Commit Summary
                        </label>
                        <input
                            id="merge-summary-input"
                            type="text"
                            value={summary}
                            onChange={(e) => setSummary(e.target.value)}
                            placeholder="Describe how these timelines converged..."
                            className="w-full bg-gray-800/70 border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-gray-100 focus:outline-none focus:border-purple-400/60"
                        />
                    </div>

                    <label className="flex items-center gap-2 text-xs text-gray-300 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={recordCanon}
                            onChange={(e) => setRecordCanon(e.target.checked)}
                            className="accent-purple-500 rounded"
                        />
                        <Sparkles size={13} className="text-purple-400" />
                        Record convergence in this world&rsquo;s Canon Chronicle lorebook
                    </label>
                </div>

                <div className="px-6 py-4 border-t border-white/10 bg-gray-950/60 flex justify-end gap-2">
                    <button
                        type="button"
                        onClick={onClose}
                        className="px-4 py-2 rounded-xl text-xs font-medium text-gray-400 hover:text-white"
                    >
                        Cancel
                    </button>
                    <button
                        type="button"
                        onClick={handleMerge}
                        disabled={merging || loadingPreview || Boolean(previewError)}
                        className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-purple-600 hover:bg-purple-500 text-white text-xs font-semibold transition-colors disabled:opacity-50"
                    >
                        <GitMerge size={14} />
                        {merging ? 'Merging…' : 'Create Merge Commit'}
                    </button>
                </div>
            </div>
        </ModalOverlay>
    );
}
