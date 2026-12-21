import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
    Home, Wand2, Settings2, HardDrive, Menu, X, BarChart3, Server,
    Globe, MessageSquare, BookOpen, Images, Sparkles, ChevronDown, Layers3,
    Command, HelpCircle, FileText, ImagePlus, Paintbrush, Image as ImageIcon,
    PanelLeftClose, PanelLeft, Cpu, Clock, Activity
} from 'lucide-react';
import { useMemo, useState, memo, useEffect, useRef } from 'react';
import clsx from 'clsx';
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts';
import KeyboardShortcutsModal from './KeyboardShortcutsModal';
import GlobalCommandPalette from './GlobalCommandPalette';
import LiveQueuePill from './shell/LiveQueuePill';
import ThemeSwitcher from './shell/ThemeSwitcher';
import { Popover, PopoverTrigger, PopoverContent } from './ui/Popover';
import { EXPERT_TOOLS } from '../constants/navigation';
import { useBranding } from '../hooks/useBranding';
import useProvidersPageData from '../hooks/useProvidersPageData';
import useSettingsStore from '../store/settingsStore';
import { withViewTransition } from '../utils/viewTransition';
import {
    providerBadgeToneClass,
    providerDotToneClass,
    providerTextToneClass,
    summarizeProviderStatus,
} from '../utils/providerStatus';

const PILLAR_MATCHERS = {
    worlds: /^\/(roleplay|worlds|world-architect|world-vault|personas|voices|chat|story|relationship-timeline|image-to-story|batch-story)(\/|$)/,
    create: /^\/(generate|img2img|inpaint|batch-generate|advanced|prompts)(\/|$)/,
    gallery: /^\/gallery(\/|$)/,
    system: /^\/(system|providers|llm-studio|models|statistics|activity|tasks|settings)(\/|$)/,
};

function getActivePillar(pathname) {
    if (PILLAR_MATCHERS.create.test(pathname)) return 'create';
    if (PILLAR_MATCHERS.gallery.test(pathname)) return 'gallery';
    if (PILLAR_MATCHERS.system.test(pathname)) return 'system';
    return 'worlds';
}

const NavItem = ({ to, icon: Icon, label, onNavigate, isCollapsed, matchPrefix }) => {
    const location = useLocation();
    const isActive = matchPrefix
        ? matchPrefix.test(location.pathname)
        : to === '/'
            ? location.pathname === '/'
            : location.pathname === to || location.pathname.startsWith(`${to}/`);

    return (
        <Link
            to={to}
            onClick={onNavigate}
            aria-label={label}
            title={label}
            aria-current={isActive ? 'page' : undefined}
            className={clsx(
                'no-touch-padding group relative flex items-center rounded-xl transition-all duration-150 focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)] outline-none',
                isCollapsed
                    ? 'lg:justify-center lg:px-0 lg:w-10 lg:h-10 lg:mx-auto gap-3 px-3 py-2'
                    : 'gap-3 px-3 py-2',
                isActive
                    ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-text)] font-medium border border-[color-mix(in_oklch,var(--atelier-accent)_28%,transparent)]'
                    : 'text-[var(--atelier-text-secondary)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] hover:text-[var(--atelier-text)] border border-transparent'
            )}
        >
            <Icon
                size={18}
                className={clsx(
                    'transition-colors duration-150 shrink-0',
                    isActive
                        ? 'text-[var(--atelier-accent)]'
                        : 'text-[var(--atelier-text-muted)] group-hover:text-[var(--atelier-text)]'
                )}
                aria-hidden="true"
            />
            <span className={clsx('text-sm truncate', isCollapsed && 'lg:hidden')}>{label}</span>
        </Link>
    );
};

const EMPTY_STATS = Object.freeze({});

const ProviderStatusPanel = memo(function ProviderStatusPanel({ isCollapsed }) {
    const { providers, lbStats, isLoading, isError } = useProvidersPageData();

    const providerStatsMap = useMemo(() => {
        const map = new Map();
        if (lbStats?.provider_stats) {
            lbStats.provider_stats.forEach((stat) => map.set(stat.id, stat));
        }
        return map;
    }, [lbStats]);

    const providerEntries = useMemo(() => providers.map((provider) => {
        const stats = providerStatsMap.get(provider.id) || EMPTY_STATS;
        const summary = summarizeProviderStatus(provider, {
            jobsAssigned: stats.jobs_assigned ?? 0,
            providerFailures: stats.failures ?? 0,
        });
        return { provider, stats, summary };
    }), [providerStatsMap, providers]);

    const runningProviderCount = providerEntries.filter((entry) => entry.summary.isOnline).length;
    const enabledProviderEntries = providerEntries.filter((entry) => !entry.summary.isDisabled);
    const disabledProviderCount = providerEntries.length - enabledProviderEntries.length;

    const [expanded, setExpanded] = useState(false);

    // Failures ONLY apply to enabled (active) providers. An intentionally paused provider is not a failure.
    const hasFailure = enabledProviderEntries.some(
        (entry) => entry.summary.errorCount > 0 || entry.summary.stage === 'error' || entry.summary.stage === 'deploy_failed'
    );
    const hasWarning = !hasFailure && enabledProviderEntries.some(
        (entry) => entry.summary.warningCount > 0 || entry.summary.stage === 'warning'
    );

    const statusDotTone = hasFailure
        ? 'text-[var(--atelier-danger)] bg-[var(--atelier-danger)]'
        : hasWarning
            ? 'text-[var(--atelier-warning)] bg-[var(--atelier-warning)]'
            : runningProviderCount > 0
                ? 'text-[var(--atelier-success)] bg-[var(--atelier-success)]'
                : 'text-[var(--atelier-text-muted)] bg-[var(--atelier-text-muted)]';

    const statusText = useMemo(() => {
        if (isLoading) return 'Checking providers…';
        if (isError) return 'Providers unavailable';
        if (providerEntries.length === 0) return '0 providers';
        if (disabledProviderCount === 0) {
            return `${runningProviderCount}/${providerEntries.length} online`;
        }
        if (enabledProviderEntries.length === 0) {
            return `${disabledProviderCount} paused`;
        }
        return `${runningProviderCount}/${enabledProviderEntries.length} online · ${disabledProviderCount} paused`;
    }, [isLoading, isError, providerEntries.length, disabledProviderCount, enabledProviderEntries.length, runningProviderCount]);

    if (isCollapsed) {
        return (
            <div className="shrink-0 p-2 border-t border-[var(--atelier-border)] hidden lg:flex justify-center">
                <Popover>
                    <PopoverTrigger asChild>
                        <button
                            type="button"
                            className="no-touch-padding relative p-2 rounded-xl text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] transition-colors cursor-pointer"
                            title={`Providers: ${statusText}`}
                            aria-label={`Providers: ${statusText}${hasFailure ? ' · needs attention' : ''}`}
                        >
                            <Server size={17} />
                            <span className={`absolute top-1.5 right-1.5 w-2 h-2 rounded-full ${statusDotTone}`} />
                        </button>
                    </PopoverTrigger>
                    <PopoverContent align="end" side="right" className="w-72 p-3">
                        <div className="flex items-center justify-between mb-2">
                            <span className="text-2xs font-semibold uppercase tracking-wider text-[var(--atelier-text-muted)]">System Status</span>
                            <Link to="/providers" className="no-touch-padding text-2xs text-[var(--atelier-accent)] hover:underline">
                                Manage
                            </Link>
                        </div>
                        <p className="text-xs text-[var(--atelier-text-secondary)] mb-2 flex items-center gap-1.5">
                            <span className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full ${statusDotTone}`} />
                            <span>{statusText}</span>
                            {hasFailure && <span className="text-2xs font-medium text-[var(--atelier-danger)]">needs attention</span>}
                        </p>
                        {providerEntries.length > 0 ? (
                            <div className="space-y-1 max-h-48 overflow-y-auto custom-scrollbar pr-1">
                                {providerEntries.map(({ provider, summary }) => (
                                    <div key={provider.id} className="flex items-center gap-1.5">
                                        <span className={`provider-dot ${providerDotToneClass(summary.dotTone)}`} />
                                        <span className={`text-xs truncate font-medium ${providerTextToneClass(summary.stage)}`}>
                                            {provider.id}
                                        </span>
                                        <span className={`inline-flex items-center rounded border px-1 py-0.5 text-2xs font-semibold uppercase tracking-wide bg-[var(--atelier-surface)] ${providerBadgeToneClass(summary.stage)}`}>
                                            {summary.label}
                                        </span>
                                        {summary.isDisabled && (
                                            <span className="text-2xs text-[var(--atelier-text-muted)] ml-auto font-medium">
                                                paused
                                            </span>
                                        )}
                                    </div>
                                ))}
                            </div>
                        ) : (
                            <p className="text-xs text-[var(--atelier-text-muted)]">No providers connected</p>
                        )}
                        <div className="mt-2 pt-2 border-t border-[var(--atelier-border)] text-2xs font-medium text-[var(--atelier-text-muted)] flex justify-between">
                            <span>Active Pool</span>
                            <span className="text-[var(--atelier-text-secondary)] tabular-nums">
                                {runningProviderCount}/{enabledProviderEntries.length} online
                                {disabledProviderCount > 0 && (
                                    <span className="text-[var(--atelier-text-muted)] ml-1">({disabledProviderCount} paused)</span>
                                )}
                            </span>
                        </div>
                    </PopoverContent>
                </Popover>
            </div>
        );
    }

    return (
        <div className="shrink-0 p-2.5 border-t border-[var(--atelier-border)]">
            <div className="rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] overflow-hidden">
                <button
                    type="button"
                    onClick={() => setExpanded((open) => !open)}
                    aria-expanded={expanded}
                    className="no-touch-padding w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-[color-mix(in_oklch,var(--atelier-text)_4%,transparent)] transition-colors cursor-pointer"
                    title={
                        hasFailure
                            ? 'One or more active providers report errors or failures'
                            : disabledProviderCount > 0
                                ? `${runningProviderCount} of ${enabledProviderEntries.length} active providers online (${disabledProviderCount} paused intentionally)`
                                : `${runningProviderCount} of ${providerEntries.length} providers online`
                    }
                >
                    <span className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full ${statusDotTone}`} />
                    <span className="text-xs font-medium text-[var(--atelier-text-secondary)] whitespace-nowrap tabular-nums">
                        {statusText}
                    </span>
                    {hasFailure && (
                        <span
                            className="text-2xs font-medium text-[var(--atelier-danger)] truncate"
                            title="Active provider is offline or reporting errors"
                        >
                            needs attention
                        </span>
                    )}
                    <ChevronDown
                        size={14}
                        aria-hidden="true"
                        className={`ml-auto text-[var(--atelier-text-muted)] transition-transform ${expanded ? 'rotate-180' : ''}`}
                    />
                </button>
                {expanded && (
                    <div className="px-3 pb-3 border-t border-[var(--atelier-border)] pt-2">
                        <div className="flex items-center justify-between mb-2">
                            <span className="text-2xs font-semibold uppercase tracking-wider text-[var(--atelier-text-muted)]">System Status</span>
                            <Link to="/providers" className="no-touch-padding text-2xs text-[var(--atelier-accent)] hover:underline">
                                Manage
                            </Link>
                        </div>
                        {providerEntries.length > 0 ? (
                            <div className="space-y-1 max-h-48 overflow-y-auto custom-scrollbar pr-1">
                                {providerEntries.map(({ provider, summary }) => {
                                    const statusMeta = [
                                        summary.jobsAssigned > 0 ? `${summary.jobsAssigned} jobs` : null,
                                        summary.downloadsActive > 0 ? `${summary.downloadsActive} dl` : null,
                                        summary.downloadsQueued > 0 ? `${summary.downloadsQueued} queued` : null,
                                    ].filter(Boolean).join(' · ');
                                    const subtitle = summary.isDisabled
                                        ? 'Intentionally paused — excluded from load balancer routing'
                                        : [summary.message, statusMeta].filter(Boolean).join(' · ');

                                    return (
                                        <div
                                            key={provider.id}
                                            className="flex items-center gap-1.5 group"
                                            title={subtitle}
                                        >
                                            <span className={`provider-dot ${providerDotToneClass(summary.dotTone)}`} />
                                            <span className={`text-xs truncate font-medium ${providerTextToneClass(summary.stage)}`}>
                                                {provider.id}
                                            </span>
                                            <span className={`inline-flex items-center rounded border px-1 py-0.5 text-2xs font-semibold uppercase tracking-wide bg-[var(--atelier-surface)] ${providerBadgeToneClass(summary.stage)}`}>
                                                {summary.label}
                                            </span>
                                            {summary.isDisabled && (
                                                <span
                                                    className="text-2xs text-[var(--atelier-text-muted)] ml-auto font-medium"
                                                    title="Paused by user — excluded from load balancer"
                                                >
                                                    paused
                                                </span>
                                            )}
                                        </div>
                                    );
                                })}
                            </div>
                        ) : (
                            <p className="text-xs text-[var(--atelier-text-muted)]">No providers connected</p>
                        )}
                        <div className="mt-2 pt-2 border-t border-[var(--atelier-border)] text-2xs font-medium text-[var(--atelier-text-muted)] flex justify-between">
                            <span>Active Pool</span>
                            <span className="text-[var(--atelier-text-secondary)] tabular-nums">
                                {runningProviderCount}/{enabledProviderEntries.length} online
                                {disabledProviderCount > 0 && (
                                    <span className="text-[var(--atelier-text-muted)] ml-1">({disabledProviderCount} paused)</span>
                                )}
                            </span>
                        </div>
                    </div>
                )}
            </div>
        </div>
    );
});

export default function Layout({ children }) {
    const railExpandedStore = useSettingsStore((s) => s.settings.ui?.railExpanded);
    const updateSetting = useSettingsStore((s) => s.updateSetting);

    // Preserve localStorage compatibility while exposing clean slim/expanded rail control.
    const [isSidebarCollapsed, setIsSidebarCollapsed] = useState(() => {
        try {
            const legacy = localStorage.getItem('tnh_sidebar_collapsed');
            if (legacy !== null) return legacy === 'true';
        } catch {
            /* ignore storage error */
        }
        return railExpandedStore === false ? true : false;
    });

    const toggleSidebarCollapse = () => {
        const next = !isSidebarCollapsed;
        setIsSidebarCollapsed(next);
        try {
            localStorage.setItem('tnh_sidebar_collapsed', String(next));
        } catch {
            /* ignore storage error */
        }
        updateSetting('ui', 'railExpanded', !next);
    };

    const [isMobileMenuOpen, setIsMobileMenuOpen] = useState(false);
    const [showRoleplayTools, setShowRoleplayTools] = useState(false);
    const [showShortcutsModal, setShowShortcutsModal] = useState(false);
    const [showCommandPalette, setShowCommandPalette] = useState(false);
    const { data: branding } = useBranding();
    const rawName = branding?.appName;
    const brandName = !rawName || rawName === 'TNH-Comfy' ? 'TNHFantasy' : rawName;
    const safeBranding = {
        appName: brandName,
        logoUrl: branding?.logoUrl || '/logo.png',
        faviconUrl: branding?.faviconUrl || '/favicon.ico',
    };

    const location = useLocation();
    const navigate = useNavigate();
    const activePillar = getActivePillar(location.pathname);

    const isFullBleed = /^\/(chat|story|characters)/.test(location.pathname);
    const isImmersiveMobile = /^\/(chat|story)\/[^/]+/.test(location.pathname);
    const isEdgeToEdge = isFullBleed || /^\/(gallery|generate|img2img|inpaint|batch-generate|advanced)/.test(location.pathname);
    const showGeneratorShortcut = location.pathname === '/gallery' || location.pathname === '/';
    const mainScrollRef = useRef(null);

    useEffect(() => {
        const el = mainScrollRef.current;
        if (el) el.scrollTop = 0;
        window.scrollTo(0, 0);
    }, [location.pathname]);

    useKeyboardShortcuts({
        onShowHelp: () => setShowShortcutsModal(true),
        onEscape: () => setShowShortcutsModal(false),
    });

    // Global Cmd/Ctrl+K (command palette) and `[` (toggle rail)
    useEffect(() => {
        const onKeyDown = (e) => {
            const target = e.target;
            const typing =
                target instanceof HTMLElement &&
                (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable);
            if (typing) return;

            if (e.key.toLowerCase() === 'k' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                setShowCommandPalette((open) => !open);
                return;
            }
            if (e.key === '[' && !e.ctrlKey && !e.metaKey && !e.altKey) {
                e.preventDefault();
                setIsSidebarCollapsed((prev) => {
                    const next = !prev;
                    try {
                        localStorage.setItem('tnh_sidebar_collapsed', String(next));
                    } catch {
                        /* ignore */
                    }
                    return next;
                });
            }
        };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    }, []);

    const mobileTabs = [
        { id: 'worlds', to: '/worlds', label: 'Worlds', icon: Globe },
        { id: 'create', to: '/generate', label: 'Create', icon: Wand2 },
        { id: 'gallery', to: '/gallery', label: 'Gallery', icon: Images },
        { id: 'system', to: '/providers', label: 'System', icon: Server },
    ];

    const goMobileTab = (to) => {
        setIsMobileMenuOpen(false);
        withViewTransition(() => navigate(to));
    };

    return (
        <div className="flex min-h-screen lg:h-screen atelier-canvas atelier-ambient-bg lg:overflow-hidden overflow-x-hidden font-sans selection:bg-[var(--atelier-accent-soft)] relative">
            <a
                href="#main-scroll-container"
                className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-16 lg:focus:top-4 focus:z-[60] focus:inline-flex focus:items-center focus:rounded-xl focus:bg-[var(--atelier-accent-solid)] focus:px-4 focus:py-2 focus:text-sm focus:font-semibold focus:text-[var(--atelier-accent-text)] focus:shadow-lg"
            >
                Skip to main content
            </a>

            {/* Compact Mobile Top Bar (hidden only inside active immersive chat/story sessions which render their own header) */}
            {!isImmersiveMobile && (
                <header className="lg:hidden fixed top-0 left-0 right-0 h-13 atelier-glass border-b border-[var(--atelier-border)] flex items-center px-3 z-40">
                    <button
                        type="button"
                        onClick={() => setIsMobileMenuOpen(!isMobileMenuOpen)}
                        className="no-touch-padding p-2 text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)] outline-none rounded-xl"
                        aria-label="Toggle mobile menu"
                        aria-expanded={isMobileMenuOpen}
                        aria-controls="mobile-sidebar"
                    >
                        <Menu size={20} aria-hidden="true" />
                    </button>
                    <div className="ml-2 flex items-center gap-2 min-w-0 flex-1">
                        <img src={safeBranding.logoUrl} alt="Logo" className="w-6 h-6 shrink-0" />
                        <h1 className="text-base font-bold text-gradient-primary truncate font-display">
                            {safeBranding.appName}
                        </h1>
                    </div>
                    <div className="ml-auto flex items-center gap-1">
                        <LiveQueuePill compact side="bottom" />
                        {showGeneratorShortcut && (
                            <button
                                type="button"
                                onClick={() => withViewTransition(() => navigate('/generate'))}
                                className="no-touch-padding lg:hidden p-2 text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)] outline-none rounded-xl"
                                aria-label="Go to Generator"
                                title="Go to Generator"
                            >
                                <ImageIcon size={18} aria-hidden="true" />
                            </button>
                        )}
                        <ThemeSwitcher compact side="bottom" />
                        <button
                            type="button"
                            onClick={() => setShowCommandPalette(true)}
                            className="no-touch-padding p-2 text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)] outline-none rounded-xl"
                            aria-label="Open command palette"
                            title="Command palette (Cmd/Ctrl+K)"
                        >
                            <Command size={18} aria-hidden="true" />
                        </button>
                    </div>
                </header>
            )}

            {/* Mobile Drawer Backdrop */}
            {isMobileMenuOpen && (
                <div
                    className="fixed inset-0 bg-black/65 backdrop-blur-xs z-40 lg:hidden"
                    onClick={() => setIsMobileMenuOpen(false)}
                />
            )}

            {/* Unified Desktop Icon Rail / Expandable Sidebar + Mobile Drawer */}
            <aside
                id="mobile-sidebar"
                aria-label="Primary navigation"
                className={clsx(
                    'fixed inset-y-0 left-0 z-50 lg:z-30 bg-[var(--atelier-surface)]/95 lg:bg-[var(--atelier-surface)]/80 backdrop-blur-xl border-r border-[var(--atelier-border)] flex flex-col transition-all duration-200 lg:static lg:translate-x-0',
                    isMobileMenuOpen ? 'translate-x-0 shadow-2xl' : '-translate-x-full',
                    isSidebarCollapsed ? 'w-64 lg:w-16' : 'w-64 lg:w-60'
                )}
            >
                {/* Brand Header */}
                <div
                    className={clsx(
                        'h-14 shrink-0 flex items-center border-b border-[var(--atelier-border)] transition-all',
                        isSidebarCollapsed ? 'px-4 lg:px-2 lg:justify-center justify-between' : 'px-4 justify-between'
                    )}
                >
                    <Link
                        to="/worlds"
                        onClick={() => setIsMobileMenuOpen(false)}
                        className="no-touch-padding flex items-center gap-2.5 min-w-0 group"
                    >
                        <img src={safeBranding.logoUrl} alt="Logo" className="w-7 h-7 shrink-0" />
                        <span
                            className={clsx(
                                'text-base font-bold font-display tracking-tight text-[var(--atelier-text)] truncate',
                                isSidebarCollapsed && 'lg:hidden'
                            )}
                        >
                            {safeBranding.appName}
                        </span>
                    </Link>

                    <button
                        type="button"
                        onClick={toggleSidebarCollapse}
                        className={clsx(
                            'no-touch-padding hidden lg:flex items-center justify-center p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] transition-colors cursor-pointer',
                            isSidebarCollapsed && 'hidden'
                        )}
                        aria-label="Collapse sidebar"
                        title="Collapse sidebar ([)"
                    >
                        <PanelLeftClose size={17} />
                    </button>

                    <button
                        type="button"
                        onClick={() => setIsMobileMenuOpen(false)}
                        className="no-touch-padding lg:hidden text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] bg-[var(--atelier-sunken)] rounded-full p-1.5"
                        aria-label="Close mobile menu"
                    >
                        <X size={18} aria-hidden="true" />
                    </button>
                </div>

                {isSidebarCollapsed && (
                    <div className="hidden lg:flex justify-center py-2 border-b border-[var(--atelier-border)]">
                        <button
                            type="button"
                            onClick={toggleSidebarCollapse}
                            className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] transition-colors cursor-pointer"
                            aria-label="Expand sidebar"
                            title="Expand sidebar ([)"
                        >
                            <PanelLeft size={17} />
                        </button>
                    </div>
                )}

                {/* Navigation Column (single canonical link tree — zero duplicate DOM links) */}
                <nav
                    className={clsx(
                        'flex-1 min-h-0 py-3 space-y-1 overflow-y-auto custom-scrollbar',
                        isSidebarCollapsed ? 'lg:px-2 px-3' : 'px-3'
                    )}
                >
                    <div className={clsx('text-2xs font-semibold text-[var(--atelier-text-muted)] uppercase tracking-[0.14em] mb-1.5 px-3', isSidebarCollapsed && 'lg:hidden')}>
                        Worlds &amp; Roleplay
                    </div>
                    <NavItem
                        onNavigate={() => setIsMobileMenuOpen(false)}
                        to="/worlds"
                        icon={Globe}
                        label="World"
                        isCollapsed={isSidebarCollapsed}
                        matchPrefix={isSidebarCollapsed ? PILLAR_MATCHERS.worlds : undefined}
                    />
                    <div className={clsx(isSidebarCollapsed && 'lg:hidden', 'space-y-1')}>
                        <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/roleplay" icon={Home} label="Home" isCollapsed={false} />
                    </div>
                    <NavItem
                        onNavigate={() => setIsMobileMenuOpen(false)}
                        to="/chat"
                        icon={MessageSquare}
                        label="Chronicles"
                        isCollapsed={isSidebarCollapsed}
                        matchPrefix={/^\/(chat|story)(\/|$)/}
                    />

                    {!isSidebarCollapsed && (
                        <>
                            <button
                                type="button"
                                onClick={() => setShowRoleplayTools((open) => !open)}
                                aria-expanded={showRoleplayTools}
                                className="no-touch-padding mt-1 flex w-full items-center gap-3 rounded-xl px-3 py-2 text-left text-xs font-medium text-[var(--atelier-text-muted)] transition hover:bg-[color-mix(in_oklch,var(--atelier-text)_5%,transparent)] hover:text-[var(--atelier-text)] cursor-pointer"
                            >
                                <Layers3 size={16} aria-hidden="true" />
                                <span className="flex-1">Expert tools</span>
                                <ChevronDown
                                    size={14}
                                    className={showRoleplayTools ? 'rotate-180 transition-transform' : 'transition-transform'}
                                    aria-hidden="true"
                                />
                            </button>
                            {showRoleplayTools && (
                                <div className="mt-1 space-y-0.5 border-l border-[var(--atelier-border-strong)] pl-2.5 ml-3.5">
                                    {EXPERT_TOOLS.filter((t) => t.to !== '/llm-studio').map(({ to, icon: Icon, label }) => (
                                        <NavItem key={to} onNavigate={() => setIsMobileMenuOpen(false)} to={to} icon={Icon} label={label} isCollapsed={false} />
                                    ))}
                                </div>
                            )}
                        </>
                    )}

                    <div className={clsx('pt-3 pb-1 px-3 text-2xs font-semibold text-[var(--atelier-text-muted)] uppercase tracking-[0.14em]', isSidebarCollapsed && 'lg:hidden')}>
                        Studio &amp; Gallery
                    </div>
                    {isSidebarCollapsed && <div className="hidden lg:block w-7 mx-auto my-1.5 border-t border-[var(--atelier-border)]" />}
                    <NavItem
                        onNavigate={() => setIsMobileMenuOpen(false)}
                        to="/generate"
                        icon={Wand2}
                        label="Create"
                        isCollapsed={isSidebarCollapsed}
                        matchPrefix={isSidebarCollapsed ? PILLAR_MATCHERS.create : undefined}
                    />
                    <NavItem
                        onNavigate={() => setIsMobileMenuOpen(false)}
                        to="/gallery"
                        icon={Images}
                        label="Gallery"
                        isCollapsed={isSidebarCollapsed}
                        matchPrefix={isSidebarCollapsed ? PILLAR_MATCHERS.gallery : undefined}
                    />
                    <div className={clsx(isSidebarCollapsed && 'lg:hidden', 'space-y-1')}>
                        <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/img2img" icon={ImagePlus} label="Img2Img" isCollapsed={false} />
                        <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/inpaint" icon={Paintbrush} label="Inpaint" isCollapsed={false} />
                        <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/batch-generate" icon={Sparkles} label="Batch" isCollapsed={false} />
                        <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/prompts" icon={FileText} label="Prompts" isCollapsed={false} />
                    </div>

                    <div className={clsx('pt-3 pb-1 px-3 text-2xs font-semibold text-[var(--atelier-text-muted)] uppercase tracking-[0.14em]', isSidebarCollapsed && 'lg:hidden')}>
                        System
                    </div>
                    {isSidebarCollapsed && <div className="hidden lg:block w-7 mx-auto my-1.5 border-t border-[var(--atelier-border)]" />}
                    <NavItem
                        onNavigate={() => setIsMobileMenuOpen(false)}
                        to="/providers"
                        icon={Server}
                        label="Providers"
                        isCollapsed={isSidebarCollapsed}
                        matchPrefix={isSidebarCollapsed ? /^\/(providers|activity|statistics|tasks)(\/|$)/ : undefined}
                    />
                    <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/llm-studio" icon={Cpu} label="LLM Studio" isCollapsed={isSidebarCollapsed} />
                    <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/models/installed" icon={HardDrive} label="Models" isCollapsed={isSidebarCollapsed} />
                    <div className={clsx(isSidebarCollapsed && 'lg:hidden', 'space-y-1')}>
                        <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/activity" icon={Activity} label="Activity" isCollapsed={false} />
                        <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/statistics" icon={BarChart3} label="Statistics" isCollapsed={false} />
                        <NavItem onNavigate={() => setIsMobileMenuOpen(false)} to="/tasks" icon={Clock} label="Tasks" isCollapsed={false} />
                    </div>
                </nav>

                {/* Live Queue & Provider Health */}
                <div className={clsx('shrink-0 px-2 py-1.5 border-t border-[var(--atelier-border)]', isSidebarCollapsed && 'lg:flex lg:justify-center')}>
                    <LiveQueuePill compact={isSidebarCollapsed} side="right" />
                </div>

                <ProviderStatusPanel isCollapsed={isSidebarCollapsed} />

                {/* Bottom Utilities */}
                <div
                    className={clsx(
                        'shrink-0 flex items-center p-2 border-t border-[var(--atelier-border)]',
                        isSidebarCollapsed ? 'lg:flex-col lg:gap-1.5 justify-center' : 'gap-1'
                    )}
                >
                    <button
                        type="button"
                        onClick={() => setShowCommandPalette(true)}
                        className={clsx(
                            'no-touch-padding flex items-center rounded-xl text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] transition-colors text-xs font-medium cursor-pointer',
                            isSidebarCollapsed ? 'lg:justify-center lg:p-2 lg:w-9 lg:h-9 gap-2 px-3 py-2 w-full' : 'gap-2 px-2.5 py-2 flex-1 min-w-0'
                        )}
                        aria-label="Open command palette"
                        title="Quick search (Cmd/Ctrl+K)"
                    >
                        <Command size={15} aria-hidden="true" className="shrink-0" />
                        <span className={clsx('truncate', isSidebarCollapsed && 'lg:hidden')}>Search</span>
                        <kbd className={clsx('kbd ml-auto shrink-0', isSidebarCollapsed && 'lg:hidden')}>⌘K</kbd>
                    </button>
                    <ThemeSwitcher compact side="right" />
                    <Link
                        to="/settings"
                        onClick={() => setIsMobileMenuOpen(false)}
                        className={clsx(
                            'no-touch-padding p-2 rounded-xl text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] transition-colors shrink-0',
                            location.pathname === '/settings' && 'text-[var(--atelier-accent)] bg-[var(--atelier-accent-soft)]'
                        )}
                        aria-label="Settings"
                        title="Settings"
                    >
                        <Settings2 size={16} aria-hidden="true" />
                    </Link>
                    <button
                        type="button"
                        onClick={() => setShowShortcutsModal(true)}
                        className="no-touch-padding p-2 rounded-xl text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] transition-colors shrink-0 cursor-pointer"
                        aria-label="Keyboard shortcuts"
                        title="Keyboard shortcuts (?)"
                    >
                        <HelpCircle size={16} aria-hidden="true" />
                    </button>
                </div>
            </aside>

            {/* Main Viewport Stage */}
            <div
                className={clsx(
                    'flex-1 flex flex-col min-w-0 relative z-10',
                    !isImmersiveMobile && 'pt-13 lg:pt-0 pb-16 lg:pb-0',
                    isFullBleed ? 'h-[100dvh] lg:h-screen overflow-hidden' : 'lg:overflow-hidden'
                )}
            >
                <main
                    id="main-scroll-container"
                    ref={mainScrollRef}
                    tabIndex={-1}
                    className={clsx(
                        'flex-1 relative z-10 outline-none',
                        isFullBleed
                            ? 'flex flex-col overflow-y-auto overflow-x-auto'
                            : isEdgeToEdge
                                ? 'lg:overflow-y-auto px-2 py-2 sm:px-4 sm:py-3 lg:px-5 lg:py-4'
                                : 'lg:overflow-y-auto px-3 py-4 sm:px-5 lg:px-8 lg:py-6'
                    )}
                >
                    {children}
                </main>
            </div>

            {/* Mobile Frosted 4-Tab Bottom Navigation Bar */}
            {!isImmersiveMobile && (
                <nav
                    aria-label="Mobile navigation"
                    className="lg:hidden fixed bottom-0 inset-x-0 z-40 atelier-glass-strong border-t border-[var(--atelier-border)] pb-safe"
                >
                    <div className="grid grid-cols-4 h-14 px-2">
                        {mobileTabs.map(({ id, to, label, icon: Icon }) => {
                            const active = activePillar === id;
                            return (
                                <button
                                    key={id}
                                    type="button"
                                    onClick={() => goMobileTab(to)}
                                    aria-current={active ? 'page' : undefined}
                                    className={clsx(
                                        'no-touch-padding flex flex-col items-center justify-center gap-0.5 rounded-xl transition-colors cursor-pointer',
                                        active
                                            ? 'text-[var(--atelier-accent)]'
                                            : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                                    )}
                                >
                                    <Icon size={19} aria-hidden="true" />
                                    <span className="text-2xs font-medium">{label}</span>
                                </button>
                            );
                        })}
                    </div>
                </nav>
            )}

            <KeyboardShortcutsModal
                isOpen={showShortcutsModal}
                onClose={() => setShowShortcutsModal(false)}
            />

            {showCommandPalette && (
                <GlobalCommandPalette
                    onClose={() => setShowCommandPalette(false)}
                />
            )}
        </div>
    );
}
