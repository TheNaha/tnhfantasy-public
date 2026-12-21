import { useCallback, useMemo, useState } from 'react';
import { Download, Plus, RefreshCw, Rocket, Search, Wrench } from 'lucide-react';
import { motion, AnimatePresence } from 'framer-motion';
import toast from 'react-hot-toast';
import ProviderListItem from '../components/providers/ProviderListItem';
import ProviderDetailPanel from '../components/providers/ProviderDetailPanel';
import LoadBalancerBar from '../components/providers/LoadBalancerBar';
import ProviderModal from '../components/providers/ProviderModal';
import AddModelToProviderModal from '../components/providers/AddModelToProviderModal';
import ActionOutputModal from '../components/providers/ActionOutputModal';
import { useConfirmation } from '../store/confirmationStore';
import { providersApi } from '../api';
import { summarizeProviderStatus, transportFromProvider, providerLifecycleState, countProviderStates } from '../utils/providerStatus';
import useProvidersPageData, { useProviderMutations } from '../hooks/useProvidersPageData';
import { QueryErrorState } from '../components/common/QueryState';
import SystemHubNav from '../components/system/SystemHubNav';

const FILTERS = [
    { id: 'all', label: 'All' },
    { id: 'image', label: 'Image' },
    { id: 'llm', label: 'LLM' },
    { id: 'tts', label: 'Voice' },
    { id: 'hybrid', label: 'Hybrid' },
    { id: 'issues', label: 'Needs Attention' },
];

export default function Providers() {
    const [showAddModal, setShowAddModal] = useState(false);
    const [showAddModelModal, setShowAddModelModal] = useState(false);
    const [editingProvider, setEditingProvider] = useState(null);
    const [isRefreshing, setIsRefreshing] = useState(false);
    const [search, setSearch] = useState('');
    const [filter, setFilter] = useState('all');
    const [stateFilter, setStateFilter] = useState('all');
    const [selectedProviderId, setSelectedProviderId] = useState(null);
    const [drawerTab, setDrawerTab] = useState('runtime');
    const [actionOutput, setActionOutput] = useState(null);
    const { confirm } = useConfirmation();

    const {
        providers,
        lbConfig,
        lbStats,
        isLoading,
        isError,
        error,
        refreshAll: refreshProviderData,
    } = useProvidersPageData();
    const {
        actionLoading,
        reconcileProvider,
        quickSyncProvider,
        setupProvider,
        resetProviderModelStatus,
        toggleProviderEnabled,
        deleteProvider,
        updateLoadBalancerStrategy,
        saveProvider,
    } = useProviderMutations();

    const refreshAll = useCallback(async () => {
        setIsRefreshing(true);
        try {
            await refreshProviderData();
        } finally {
            setIsRefreshing(false);
        }
    }, [refreshProviderData]);

    const providerStatsMap = useMemo(() => {
        const map = new Map();
        if (lbStats?.provider_stats) {
            lbStats.provider_stats.forEach((stat) => map.set(stat.id, stat));
        }
        return map;
    }, [lbStats]);

    const filteredProviders = useMemo(() => {
        return providers.filter((provider) => {
            const query = search.trim().toLowerCase();
            const matchesSearch = !query || [
                provider.id,
                provider.type,
                provider.credential_summary?.account_label,
            ].filter(Boolean).some((value) => value.toLowerCase().includes(query));

            const hasIssues = provider.enabled && (
                (provider.diagnostics?.warnings?.length || 0) > 0
                || (provider.diagnostics?.errors?.length || 0) > 0
                || (provider.reconciliation_state?.status === 'failed')
            );

            const matchesStateFilter =
                stateFilter === 'all' || providerLifecycleState(provider) === stateFilter;

            const matchesFilter = (
                filter === 'all'
                || (filter === 'image' && (provider.worker_type === 'image' || provider.worker_type === 'hybrid' || (!provider.worker_type && !provider.capabilities?.length) || (Array.isArray(provider.capabilities) && provider.capabilities.includes('image'))))
                || (filter === 'llm' && (provider.worker_type === 'llm' || provider.worker_type === 'hybrid' || (Array.isArray(provider.capabilities) && provider.capabilities.includes('llm'))))
                || (filter === 'tts' && (provider.worker_type === 'tts' || (Array.isArray(provider.capabilities) && provider.capabilities.includes('tts'))))
                || (filter === 'hybrid' && (provider.worker_type === 'hybrid' || (Array.isArray(provider.capabilities) && provider.capabilities.length > 1)))
                || (filter === 'issues' && hasIssues)
            );

            return matchesSearch && matchesFilter && matchesStateFilter;
        });
    }, [filter, providers, search, stateFilter]);

    const selectedProvider = useMemo(
        () => providers.find((p) => p.id === selectedProviderId) || null,
        [providers, selectedProviderId]
    );

    // ── Actions ──

    const handleReconcile = async (providerId) => {
        try {
            await reconcileProvider(providerId);
        } catch (error) { toast.error(`Reconciliation failed: ${error.message}`); }
    };

    const handleQuickSync = async (providerId) => {
        try {
            await quickSyncProvider(providerId);
        } catch (error) { toast.error(`Quick sync failed: ${error.message}`); }
    };
    const handleSetup = async (providerId) => {
        try {
            const result = await setupProvider(providerId);
            toast.success(result.message || 'Provider setup completed');
            setActionOutput({
                title: `Setup: ${providerId}`,
                status: 'success',
                message: result.message || 'Provider setup completed',
                details: JSON.stringify(result, null, 2),
            });
        } catch (error) {
            toast.error(`Setup failed: ${error.message}`);
            setActionOutput({
                title: `Setup: ${providerId}`,
                status: 'failed',
                message: error.message,
                details: error?.data ? JSON.stringify(error.data, null, 2) : error.stack || error.message,
            });
        }
    };
    const handleDeployProvider = (provider) => {
        if (!provider) return;
        setSelectedProviderId(provider.id);
        setDrawerTab('deploy');
    };

    const handleDelete = async (providerId) => {
        // Destructive and immediate — no confirmation was wired up, so a stray
        // click on the delete icon removed the provider and its model status
        // records outright.
        const ok = await confirm({
            title: 'Delete Provider',
            message: `Delete "${providerId}" and its model status records? Jobs already queued for it will fail.`,
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) return;
        try {
            await deleteProvider(providerId);
            if (selectedProviderId === providerId) setSelectedProviderId(null);
            toast.success('Provider deleted');
        } catch (error) { toast.error(`Delete failed: ${error.message}`); }
    };
    const handleToggleEnabled = async (providerId, currentlyEnabled) => {
        try { await toggleProviderEnabled(providerId, currentlyEnabled); }
        catch (error) { toast.error(`Toggle failed: ${error.message}`); }
    };
    const handleSaveProvider = async (provider, payload) => {
        try {
            await saveProvider(provider, payload);
            toast.success('Provider saved');
        } catch (error) { toast.error(`Save failed: ${error.message}`); }
    };
    const handleCleanupState = async () => {
        try {
            const result = await providersApi.cleanupState();
            await refreshAll();
            toast.success(
                `Cleanup: ${result.orphaned_statuses_removed || 0} orphaned removed, ${result.stale_downloading_reset || 0} stale reset.`,
            );
        } catch (error) { toast.error(`Cleanup failed: ${error.message}`); }
    };
    const handleUpdateLBStrategy = async (strategy) => {
        try { await updateLoadBalancerStrategy(strategy, lbConfig); }
        catch (error) { toast.error(`Strategy update failed: ${error.message}`); }
    };
    const executeResetStatus = async (providerId) => {
        try {
            const result = await resetProviderModelStatus(providerId);
            toast.success(`Reset complete! ${result.deleted_count || 0} entries cleared.`);
        } catch (error) { toast.error(`Reset failed: ${error.message}`); }
    };

    // ── Stats helpers ──
    const onlineCount = providers.filter((p) => summarizeProviderStatus(p).isOnline).length;
    const pausedCount = providers.filter((p) => !p.enabled).length;

    const { counts: stateCounts } = useMemo(() => countProviderStates(providers), [providers]);
    const inFlightJobs = useMemo(() => {
        let total = 0;
        if (lbStats?.provider_stats) {
            lbStats.provider_stats.forEach((stat) => {
                total += stat.jobs_assigned ?? 0;
            });
        }
        return total;
    }, [lbStats]);

    return (
        <motion.div
            className="mx-auto max-w-7xl"
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            transition={{ duration: 0.2 }}
        >
            <SystemHubNav />

            {/* ── Page Header ── */}
            <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
                <div>
                    <h1 className="font-display text-2xl sm:text-3xl font-semibold tracking-tight text-[var(--atelier-text)]">
                        Providers
                    </h1>
                    <p className="text-xs text-[var(--atelier-text-secondary)] mt-1 tabular-nums">
                        {providers.length} provider{providers.length !== 1 ? 's' : ''} configured
                        {onlineCount > 0 && (
                            <span className="text-[var(--atelier-success)] font-medium ml-1.5">· {onlineCount} online</span>
                        )}
                        {pausedCount > 0 && (
                            <span className="text-[var(--atelier-text-muted)] ml-1.5">· {pausedCount} paused</span>
                        )}
                    </p>
                </div>

                {/* ── Primary Toolbar Actions ── */}
                <div className="flex flex-wrap items-center gap-2">
                    <button
                        type="button"
                        className="no-touch-padding h-9 px-3.5 rounded-xl text-xs font-semibold bg-[var(--atelier-accent-solid)] hover:brightness-110 text-[var(--atelier-accent-text)] flex items-center gap-1.5 shadow-sm transition-all cursor-pointer"
                        onClick={() => setShowAddModal(true)}
                    >
                        <Plus size={15} />
                        Add Provider
                    </button>
                    <button
                        type="button"
                        className="no-touch-padding h-9 px-3 rounded-xl text-xs font-medium bg-[var(--atelier-surface)] hover:border-[var(--atelier-border-strong)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] border border-[var(--atelier-border)] flex items-center gap-1.5 transition-colors disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer"
                        onClick={() => setShowAddModelModal(true)}
                        disabled={providers.length === 0}
                    >
                        <Download size={14} />
                        Add Model
                    </button>
                    <button
                        type="button"
                        className="no-touch-padding h-9 px-3 rounded-xl text-xs font-medium bg-[var(--atelier-surface)] hover:border-[var(--atelier-border-strong)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] border border-[var(--atelier-border)] flex items-center gap-1.5 transition-colors cursor-pointer"
                        onClick={refreshAll}
                        disabled={isRefreshing}
                    >
                        <RefreshCw size={14} className={isRefreshing ? 'animate-spin' : ''} />
                        Refresh
                    </button>
                    <button
                        type="button"
                        className="no-touch-padding h-9 px-3 rounded-xl text-xs font-medium bg-[color-mix(in_oklch,var(--atelier-danger)_12%,transparent)] hover:bg-[color-mix(in_oklch,var(--atelier-danger)_20%,transparent)] text-[var(--atelier-danger)] border border-[color-mix(in_oklch,var(--atelier-danger)_28%,transparent)] flex items-center gap-1.5 transition-colors cursor-pointer"
                        onClick={handleCleanupState}
                    >
                        <Wrench size={14} />
                        Cleanup
                    </button>
                </div>
            </div>

            {providers.length === 0 && (
                <p className="mb-3 text-xs text-[var(--atelier-text-muted)] italic">
                    Add Model is disabled — no provider to add a model to.
                </p>
            )}

            {/* ── Attention banner ── */}
            {providers.some((p) => p.enabled && (p.diagnostics?.warnings?.length || 0) > 0) && (
                <div className="mb-5 rounded-2xl border border-[color-mix(in_oklch,var(--atelier-warning)_32%,transparent)] bg-[color-mix(in_oklch,var(--atelier-warning)_10%,transparent)] p-3.5 flex items-start gap-3">
                    <span className="mt-0.5 flex-shrink-0 text-[var(--atelier-warning)]">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                            <circle cx="12" cy="12" r="10" />
                            <line x1="12" y1="8" x2="12" y2="12" />
                            <line x1="12" y1="16" x2="12.01" y2="16" />
                        </svg>
                    </span>
                    <div>
                        <p className="text-xs font-semibold text-[var(--atelier-warning)]">
                            {providers.filter((p) => p.enabled && (p.diagnostics?.warnings?.length || 0) > 0).length} provider needs <span className="font-bold">attention</span>
                        </p>
                        <p className="text-xs text-[var(--atelier-text-secondary)] mt-0.5">
                            Issues detected on an active provider. <a href="#providers" className="underline underline-offset-2 hover:text-[var(--atelier-text)] transition-colors">Review issues →</a>
                        </p>
                    </div>
                </div>
            )}

            {/* ── Fleet overview strip ── */}
            <div className="mb-4 flex flex-wrap gap-1.5">
                {[
                    { key: 'all', label: 'All', count: providers.length, tone: 'text-[var(--atelier-text)]' },
                    { key: 'ready', label: 'Ready', count: stateCounts.ready, tone: 'text-[var(--atelier-success)]' },
                    { key: 'warm', label: 'Warm', count: stateCounts.warm, tone: 'text-[var(--atelier-warning)]' },
                    { key: 'cooling', label: 'Cooling', count: stateCounts.cooling, tone: 'text-orange-300' },
                    { key: 'cold', label: 'Cold', count: stateCounts.cold, tone: 'text-[var(--atelier-text-secondary)]' },
                    { key: 'offline', label: 'Offline', count: stateCounts.offline, tone: 'text-[var(--atelier-danger)]' },
                    { key: 'disabled', label: 'Disabled', count: stateCounts.disabled, tone: 'text-[var(--atelier-text-muted)]' },
                ].map((chip) => (
                    <button
                        key={chip.key}
                        type="button"
                        onClick={() => setStateFilter(chip.key === 'all' ? 'all' : chip.key)}
                        className={`no-touch-padding flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium transition-all cursor-pointer tabular-nums ${
                            stateFilter === chip.key
                                ? 'border-[color-mix(in_oklch,var(--atelier-accent)_40%,transparent)] bg-[var(--atelier-accent-soft)] text-[var(--atelier-text)]'
                                : 'border-[var(--atelier-border)] bg-[var(--atelier-surface)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)]'
                        }`}
                    >
                        <span className={`font-semibold ${chip.tone}`}>{chip.count}</span>
                        <span>{chip.label}</span>
                    </button>
                ))}
                <span className="flex items-center gap-1.5 rounded-full border border-[var(--atelier-border)] bg-[var(--atelier-surface)] px-3 py-1 text-xs font-medium text-[var(--atelier-text-secondary)] tabular-nums">
                    <span className="font-semibold text-[var(--atelier-accent)]">{inFlightJobs}</span>
                    <span>In-flight</span>
                </span>
            </div>
            {/* ── Load Balancer Bar ── */}
            <LoadBalancerBar
                config={lbConfig}
                stats={lbStats}
                onUpdateStrategy={handleUpdateLBStrategy}
                providers={providers}
            />

            {/* ── Search + Filters ── */}
            <div className="mb-5 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                <label className="relative block max-w-md flex-1">
                    <Search size={15} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[var(--atelier-text-muted)]" />
                    <input
                        type="text"
                        value={search}
                        onChange={(e) => setSearch(e.target.value)}
                        aria-label="Search providers"
                        placeholder="Search providers…"
                        className="w-full h-9 bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl pl-9 pr-4 text-sm text-[var(--atelier-text)] focus:outline-none focus:border-[var(--atelier-accent)] focus:ring-2 focus:ring-[var(--atelier-accent-soft)] placeholder:text-[var(--atelier-text-muted)]"
                    />
                </label>

                <div className="flex flex-wrap gap-1 p-1 bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl w-fit">
                    {FILTERS.map((option) => (
                        <button
                            key={option.id}
                            type="button"
                            onClick={() => setFilter(option.id)}
                            className={`no-touch-padding px-3 py-1.5 text-xs font-medium rounded-lg transition-all cursor-pointer ${
                                filter === option.id
                                    ? 'bg-[var(--atelier-elevated)] text-[var(--atelier-text)] border border-[var(--atelier-border-strong)] shadow-xs'
                                    : 'text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] border border-transparent'
                            }`}
                        >
                            {option.label}
                        </button>
                    ))}
                </div>
            </div>

            {/* ── Provider List ── */}
            {isLoading ? (
                <div className="glass-panel flex h-64 items-center justify-center rounded-3xl border border-white/5 shadow-2xl relative overflow-hidden">
                     <div className="absolute inset-0 bg-gradient-to-br from-blue-500/5 to-purple-500/5 animate-pulse" />
                    <div className="flex flex-col items-center gap-4 relative z-10">
                        <RefreshCw size={32} className="animate-spin text-blue-400 drop-shadow-[0_0_10px_rgba(59,130,246,0.5)]" />
                        <div className="text-sm font-bold text-gray-400 tracking-wider uppercase">Loading providers...</div>
                    </div>
                </div>
            ) : isError ? (
                <QueryErrorState
                    error={error}
                    noun="providers"
                    onRetry={() => refreshProviderData()}
                />
            ) : filteredProviders.length > 0 ? (
                <div className="space-y-8">
                    {[
                        { key: 'modal', label: 'Modal Workers', badge: 'Serverless' },
                        { key: 'beam', label: 'Beam Workers', badge: 'Serverless' },
                        { key: 'remote', label: 'Remote Workers', badge: 'Self-hosted' },
                        { key: 'direct', label: 'Direct / Hosted API', badge: 'API' },
                    ].map((section) => {
                        const sectionProviders = filteredProviders.filter((p) => transportFromProvider(p) === section.key);
                        if (sectionProviders.length === 0) return null;
                        return (
                            <div key={section.key}>
                                <h2 className="text-xl font-bold text-gray-200 mb-4 px-2 tracking-wide flex items-center gap-2">
                                    <span>{section.label}</span>
                                    <span className="text-xs font-normal text-indigo-400 bg-indigo-500/10 border border-indigo-500/20 px-2 py-0.5 rounded-full uppercase tracking-wider">{section.badge}</span>
                                </h2>
                                <div className="space-y-4">
                                    {sectionProviders.map((provider) => (
                                        <ProviderListItem
                                            key={provider.id}
                                            provider={provider}
                                            actionLabel={actionLoading[provider.id] ?? null}
                                            isSelected={selectedProviderId === provider.id}
                                            onSelect={(id) => {
                                                setSelectedProviderId(selectedProviderId === id ? null : id);
                                                setDrawerTab('runtime');
                                            }}
                                            onToggleEnabled={handleToggleEnabled}
                                            onEdit={() => setEditingProvider(provider)}
                                            onDelete={() => handleDelete(provider.id)}
                                            onDeploy={handleDeployProvider}
                                            onViewIssue={() => setSelectedProviderId(provider.id)}
                                            providerFailures={providerStatsMap.get(provider.id)?.failures ?? 0}
                                            jobsAssigned={providerStatsMap.get(provider.id)?.jobs_assigned ?? 0}
                                        />
                                    ))}
                                </div>
                            </div>
                        );
                    })}
                </div>
            ) : (
                <div className="glass-panel flex h-64 flex-col items-center justify-center rounded-3xl border border-white/5 shadow-2xl text-center relative overflow-hidden">
                    <div className="absolute top-0 right-0 w-64 h-64 bg-blue-500/5 rounded-full blur-3xl -translate-y-1/2 translate-x-1/2 pointer-events-none" />
                    <div className="absolute bottom-0 left-0 w-64 h-64 bg-purple-500/5 rounded-full blur-3xl translate-y-1/2 -translate-x-1/2 pointer-events-none" />
                    <div className="relative z-10 flex flex-col items-center">
                        <Wrench size={48} className="mb-4 text-gray-600/50 drop-shadow-md" />
                        <p className="mb-2 text-xl font-bold text-white tracking-wide">
                            {providers.length === 0 ? 'No providers configured' : 'No matches'}
                        </p>
                        <p className="mb-6 max-w-sm text-sm text-gray-400 font-medium">
                            {providers.length === 0
                                ? 'Create a provider to start dispatching inference jobs.'
                                : 'Adjust your search or filter.'}
                        </p>
                        {providers.length === 0 && (
                            <button
                                onClick={() => setShowAddModal(true)}
                                className="bg-gradient-to-r from-blue-600 to-violet-600 hover:from-blue-500 hover:to-violet-500 text-white px-6 py-3 rounded-xl font-bold transition-all duration-300 flex items-center gap-2 shadow-lg hover:shadow-[0_0_15px_rgba(59,130,246,0.4)] transform active:scale-95 border border-white/10"
                            >
                                <Plus size={18} strokeWidth={2.5} />
                                Add Provider
                            </button>
                        )}
                    </div>
                </div>
            )}

            {/* ── Side Drawer ── */}
            <AnimatePresence>
                {selectedProvider && (
                    <ProviderDetailPanel
                        provider={selectedProvider}
                        initialTab={drawerTab}
                        onClose={() => {
                            setSelectedProviderId(null);
                            setDrawerTab('runtime');
                        }}
                        loading={actionLoading[selectedProvider.id]}
                        onReconcile={() => handleReconcile(selectedProvider.id)}
                        onQuickSync={() => handleQuickSync(selectedProvider.id)}
                        onResetStatus={async () => {
                            const accepted = await confirm({
                                title: 'Reset Provider Status',
                                message: 'This clears persisted provider sync rows and forces the next reconciliation to rebuild model state.',
                                confirmText: 'Reset Provider',
                                isDangerous: true,
                            });
                            if (accepted) executeResetStatus(selectedProvider.id);
                        }}
                        onSetup={() => handleSetup(selectedProvider.id)}
                        onDeploy={() => {
                            setDrawerTab('deploy');
                        }}
                        providerFailures={providerStatsMap.get(selectedProvider.id)?.failures ?? 0}
                        jobsAssigned={providerStatsMap.get(selectedProvider.id)?.jobs_assigned ?? 0}
                    />
                )}
            </AnimatePresence>

            {/* ── Modals ── */}
            {(showAddModal || editingProvider) && (
                <ProviderModal
                    provider={editingProvider}
                    onClose={() => { setShowAddModal(false); setEditingProvider(null); }}
                    onSave={async () => { setShowAddModal(false); setEditingProvider(null); await refreshAll(); }}
                    saveProvider={handleSaveProvider}
                />
            )}

            {showAddModelModal && (
                <AddModelToProviderModal
                    providers={providers}
                    onClose={() => setShowAddModelModal(false)}
                />
            )}

            {actionOutput && (
                <ActionOutputModal
                    output={actionOutput}
                    onClose={() => setActionOutput(null)}
                />
            )}
        </motion.div>
    );
}
