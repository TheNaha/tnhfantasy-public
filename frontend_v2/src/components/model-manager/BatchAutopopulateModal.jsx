import { useState, useEffect } from 'react';
import { X, Loader2, Check, ExternalLink, Wand2 } from 'lucide-react';
import toast from 'react-hot-toast';
import ModalOverlay from '../common/ModalOverlay';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '../../api';
import * as ws from '../../api/websocket';
import { invalidateModelCaches } from '../../utils/modelCacheInvalidation';
import { useAutopopulatePending, useBatchAutopopulateCandidates } from '../../hooks/useCivitaiSearch';
import { useAutopopulateModel, useAutopopulateStatus } from '../../hooks/useAutopopulate';

function CandidateSelector({ model, candidatesData, onDecision }) {
    const candidates = candidatesData?.data?.candidates || [];
    const error = candidatesData?.error || null;
    
    const [manualSelectedId, setManualSelectedId] = useState(null);
    const selectedId = manualSelectedId || (candidates.length > 0 ? candidates[0].civitai_model.id : null);

    if (!candidatesData) {
        // `role="alert"`: this row is the whole statement about a failed
        // per-model candidates fetch, and the row immediately below it says
        // "No matches found automatically." for `candidates.length === 0`. The
        // structural guard in `test/queryErrorInvariants.test.jsx` reads
        // `role="alert"` as error handling; a bare red paragraph is invisible to
        // it, which is how a hand-rolled failure state goes missing unnoticed.
        return (
            <div role="alert" className="flex items-center justify-between bg-red-900/20 border border-red-700/30 rounded p-3">
                <div>
                    <p className="text-red-400 text-sm font-medium">{model.name}</p>
                    <p className="text-red-500/70 text-xs">{error}</p>
                </div>
                <button
                    onClick={() => onDecision(model.id, null, 'skip')}
                    className="px-3 py-1 bg-gray-800 hover:bg-gray-700 rounded text-xs transition-colors"
                >
                    Skip
                </button>
            </div>
        );
    }

    if (candidates.length === 0) {
        return (
            <div className="flex items-center justify-between bg-gray-800/40 border border-gray-700/50 rounded p-3">
                <div>
                    <p className="text-gray-300 text-sm font-medium">{model.name}</p>
                    <p className="text-gray-500 text-xs">No matches found automatically.</p>
                </div>
                <button
                    onClick={() => onDecision(model.id, null, 'skip')}
                    className="px-3 py-1 bg-gray-800 hover:bg-gray-700 rounded text-xs transition-colors"
                >
                    Skip
                </button>
            </div>
        );
    }

    return (
        <div className="bg-gray-800/60 border border-gray-700 rounded p-3 space-y-3">
            <div className="flex items-start justify-between">
                <div>
                    <p className="text-white text-sm font-medium leading-tight">{model.name}</p>
                    <p className="text-gray-500 text-xs mt-0.5">{model.directory}</p>
                </div>
                <div className="flex gap-2 shrink-0">
                    <button
                        onClick={() => onDecision(model.id, null, 'skip')}
                        className="px-3 py-1.5 bg-gray-700 hover:bg-gray-600 rounded text-xs transition-colors"
                    >
                        Skip
                    </button>
                    <button
                        onClick={() => onDecision(model.id, selectedId, 'approve')}
                        disabled={!selectedId}
                        className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white rounded text-xs transition-colors flex items-center gap-1"
                    >
                        <Check size={14} /> Approve
                    </button>
                </div>
            </div>

            <div className="flex gap-2 overflow-x-auto pb-1 scrollbar-thin scrollbar-thumb-gray-600">
                {candidates.map(c => {
                    const cm = c.civitai_model;
                    const isSelected = selectedId === cm.id;
                    const imageUrl = cm.modelVersions?.[0]?.images?.[0]?.url;
                    
                    return (
                        <div
                            key={cm.id}
                            role="button"
                            tabIndex={0}
                            aria-label={`${isSelected ? 'Selected' : 'Select'} ${cm.name}`}
                            aria-pressed={isSelected}
                            onClick={() => setManualSelectedId(cm.id)}
                            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setManualSelectedId(cm.id); } }}
                            className={`shrink-0 w-48 p-2 rounded cursor-pointer border flex flex-col gap-2 ${isSelected ? 'border-blue-500 bg-blue-500/10' : 'border-gray-700 bg-gray-800 hover:border-gray-500'}`}
                        >
                            {imageUrl && (
                                <div className="w-full aspect-square bg-gray-900 rounded overflow-hidden relative border border-gray-700/50">
                                    <img src={imageUrl} alt={cm.name} className="w-full h-full object-cover" />
                                </div>
                            )}
                            <div>
                                <p className="text-xs text-white font-medium line-clamp-1" title={cm.name}>{cm.name}</p>
                                <p className="text-xs text-gray-400 mt-1 flex justify-between items-center">
                                    <span>{c.score}% Match</span>
                                    <a href={`https://civitai.com/models/${cm.id}`} target="_blank" rel="noreferrer" className="text-blue-400 hover:underline inline-flex items-center gap-1" onClick={e => e.stopPropagation()}>
                                        View <ExternalLink size={10} />
                                    </a>
                                </p>
                            </div>
                        </div>
                    );
                })}
            </div>
        </div>
    );
}

export default function BatchAutopopulateModal({ onClose }) {
    const queryClient = useQueryClient();
    const autopopulate = useAutopopulateModel();
    const [processingId, setProcessingId] = useState(null);
    const [autoProgress, setAutoProgress] = useState(null);
    const [isAutoPopulatingAll, setIsAutoPopulatingAll] = useState(false);
    
    const { data: pendingModels = [], isLoading: isPendingLoading } = useAutopopulatePending();
    const { data: statusData } = useAutopopulateStatus({
        refetchInterval: isAutoPopulatingAll ? 3000 : false,
    });
    
    // Once pending models load, fetch batch candidates
    const modelIds = pendingModels.map(m => m.id);
    const { data: batchCandidates = [], isLoading: isBatchLoading } = useBatchAutopopulateCandidates(modelIds);
    
    const candidatesByModelId = {};
    for (const res of batchCandidates) {
        candidatesByModelId[res.model_id] = res;
    }

    const loading = isPendingLoading || isBatchLoading;

    // Batch autopopulate rewrites names, tags, previews and stats for every
    // pending model. Its completion paths used to close the modal with nothing
    // invalidated, so the installed grid and the generator lists showed the old
    // metadata until the 5-minute staleTime lapsed. The single-model path and
    // BatchResyncModal both invalidate these on completion, through the shared
    // helper so the two caches cannot drift apart again.
    const invalidateModelCachesOnComplete = () => invalidateModelCaches(queryClient);

    useEffect(() => {
        let timer = null;
        if (isAutoPopulatingAll && statusData && statusData.needs_population === 0) {
            toast.success('Batch autopopulation complete!');
            setIsAutoPopulatingAll(false);
            invalidateModelCachesOnComplete();
            timer = setTimeout(() => {
                onClose();
            }, 1500);
        }
        return () => {
            clearTimeout(timer);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps -- invalidateModelCachesOnComplete is recreated per render but only reads stable queryClient
    }, [isAutoPopulatingAll, statusData, onClose]);

    useEffect(() => {
        let timer = null;
        const handleProgress = (payload) => {
            setAutoProgress(payload);
            if (payload.status === 'completed') {
                toast.success('Batch autopopulation complete!');
                setIsAutoPopulatingAll(false);
                invalidateModelCachesOnComplete();
                clearTimeout(timer);
                timer = setTimeout(() => {
                    onClose(); // close modal when done
                }, 1500);
            }
        };
        ws.on('AUTOPOPULATE_PROGRESS', handleProgress);
        return () => {
            ws.off('AUTOPOPULATE_PROGRESS', handleProgress);
            clearTimeout(timer);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps -- invalidateModelCachesOnComplete only reads stable queryClient
    }, [onClose]);

    const handleDecision = async (modelId, civitaiId, action) => {
        if (action === 'approve') {
            setProcessingId(modelId);
            try {
                // `useAutopopulateModel` owns the POST and both invalidations
                // (the pending list included) — on success the model drops
                // off the list via the refetch. This modal used to also
                // remove the row itself, outside the try: a FAILED approval
                // still deleted the row, so the model looked handled when
                // it wasn't (2026-12-10 F-30).
                await autopopulate.mutateAsync({ modelId, civitaiId });
                toast.success('Metadata applied!');
            } catch (err) {
                toast.error('Failed to apply metadata: ' + err.message);
            } finally {
                setProcessingId(null);
            }
        }
    };

    const handleAutoPopulateAll = async () => {
        setIsAutoPopulatingAll(true);
        try {
            const res = await api.post('/api/v2/models/autopopulate-all');
            if (res.status === 'completed') {
                toast.success('Batch autopopulation complete!');
                setIsAutoPopulatingAll(false);
                invalidateModelCachesOnComplete();
                onClose();
            } else if (res.status === 'processing') {
                setAutoProgress({ status: 'processing', processed: 0, total: pendingModels.length, current_model: 'Starting...' });
            }
        } catch (err) {
            toast.error('Failed to start batch autopopulation: ' + err.message);
            setIsAutoPopulatingAll(false);
        }
    };

    return (
        <ModalOverlay onClose={onClose} className="z-[60] bg-black/80 backdrop-blur-sm">
            <div className="bg-gray-900 rounded-2xl border border-gray-700 w-full max-w-3xl max-h-[85vh] flex flex-col" onClick={e => e.stopPropagation()}>
                <div className="p-5 border-b border-gray-800 flex items-center justify-between">
                    <div>
                        <h2 className="text-xl font-bold text-white flex items-center gap-2">
                            <Wand2 size={20} className="text-purple-400" />
                            Batch Autopopulate
                        </h2>
                        <p className="text-sm text-gray-400 mt-1 flex items-center gap-2 flex-wrap">
                            <span>Review and approve matching candidates for your auto-discovered models.</span>
                            {statusData && (
                                <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-mono font-medium bg-purple-500/15 border border-purple-500/25 text-purple-300">
                                    {statusData.needs_population ?? 0} needing population, {statusData.population_complete ?? 0} populated
                                </span>
                            )}
                        </p>
                    </div>
                    <div className="flex items-center gap-3">
                        {!autoProgress && pendingModels.length > 0 && (
                            <button
                                onClick={handleAutoPopulateAll}
                                disabled={isAutoPopulatingAll || loading}
                                className="px-4 py-1.5 bg-purple-600 hover:bg-purple-500 disabled:opacity-50 text-white rounded-lg text-sm font-medium transition-colors flex items-center gap-2"
                            >
                                {isAutoPopulatingAll ? <Loader2 size={16} className="animate-spin" /> : <Wand2 size={16} />}
                                Auto-Populate All
                            </button>
                        )}
                        <button onClick={onClose} aria-label="Close batch autopopulate" className="p-2 hover:bg-gray-800 rounded-full transition-colors">
                            <X size={20} />
                        </button>
                    </div>
                </div>

                <div className="flex-1 overflow-y-auto p-5">
                    {autoProgress ? (
                        <div className="flex flex-col items-center justify-center py-12">
                            <Wand2 className="text-purple-500 mb-6 animate-pulse" size={48} />
                            <h3 className="text-white text-xl font-bold mb-2">Populating Metadata...</h3>
                            <p className="text-gray-400 mb-8">{autoProgress.current_model}</p>
                            
                            <div className="w-full max-w-md bg-gray-800 rounded-full h-3 mb-2 overflow-hidden border border-gray-700">
                                <div 
                                    className="bg-purple-500 h-full transition-all duration-300"
                                    style={{ width: `${Math.max(5, (autoProgress.processed / Math.max(1, autoProgress.total)) * 100)}%` }}
                                ></div>
                            </div>
                            <div className="flex justify-between w-full max-w-md text-xs text-gray-500">
                                <span>{autoProgress.processed} / {autoProgress.total} processed</span>
                                <span>{Math.round((autoProgress.processed / Math.max(1, autoProgress.total)) * 100)}%</span>
                            </div>

                            <div className="mt-8 flex gap-4 text-sm">
                                <div className="bg-gray-800/50 px-4 py-2 rounded-lg border border-green-900/30">
                                    <span className="text-green-400 font-bold">{autoProgress.results?.success || 0}</span> Success
                                </div>
                                <div className="bg-gray-800/50 px-4 py-2 rounded-lg border border-red-900/30">
                                    <span className="text-red-400 font-bold">{autoProgress.results?.failed || 0}</span> Failed
                                </div>
                                <div className="bg-gray-800/50 px-4 py-2 rounded-lg border border-yellow-900/30">
                                    <span className="text-yellow-400 font-bold">{autoProgress.results?.not_found || 0}</span> Not Found
                                </div>
                            </div>
                        </div>
                    ) : loading ? (
                        <div className="flex flex-col items-center justify-center py-12 text-gray-400">
                            <Loader2 className="animate-spin mb-4" size={32} />
                            <p>Finding models that need metadata...</p>
                        </div>
                    ) : pendingModels.length === 0 ? (
                        <div className="text-center py-12">
                            <Wand2 className="mx-auto mb-4 text-gray-600" size={48} />
                            <p className="text-gray-300 font-medium text-lg">All Caught Up!</p>
                            <p className="text-gray-500 mt-1">No auto-discovered models left to process.</p>
                        </div>
                    ) : (
                        <div className="space-y-4">
                            <p className="text-sm text-gray-400 font-medium">{pendingModels.length} models remaining</p>
                            {pendingModels.map((model) => (
                                <div key={model.id} className="relative">
                                    {processingId === model.id && (
                                        <div className="absolute inset-0 z-10 bg-gray-900/50 backdrop-blur-sm flex items-center justify-center rounded">
                                            <Loader2 className="animate-spin text-blue-500" size={24} />
                                        </div>
                                    )}
                                    <CandidateSelector 
                                        model={model} 
                                        candidatesData={candidatesByModelId[model.id]}
                                        onDecision={handleDecision}
                                    />
                                </div>
                            ))}
                        </div>
                    )}
                </div>

                <div className="p-4 border-t border-gray-800 bg-gray-900 rounded-b-2xl flex justify-end">
                    <button onClick={onClose} className="px-5 py-2 bg-gray-800 hover:bg-gray-700 text-gray-300 rounded-xl text-sm transition-colors">
                        Close
                    </button>
                </div>
            </div>
        </ModalOverlay>
    );
}
