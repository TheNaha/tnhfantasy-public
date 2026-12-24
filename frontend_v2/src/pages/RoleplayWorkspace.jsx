import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    ArrowRight,
    BookOpen,
    Compass,
    Cpu,
    Globe2,
    MapPin,
    MessageSquare,
    PenLine,
    ScrollText,
    Sparkles,
    Upload,
    Users,
    Wand2,
} from 'lucide-react';
import clsx from 'clsx';
import { useChats } from '../hooks/useChats';
import { useStories } from '../hooks/useStories';
import { useWorlds } from '../hooks/useWorlds';
import { useCharacters } from '../hooks/useCharacters';
import { useWorldVaultDashboard } from '../hooks/useWorldVaultSearch';
import { useProvidersHealth } from '../hooks/useLLMProviderStatus';
import OnboardingWizard from '../components/onboarding/OnboardingWizard';
import EnterWorldModal from '../components/chat/EnterWorldModal';
import { QueryErrorState } from '../components/common/QueryState';
import RoleplayPageShell from '../components/RoleplayPageShell';
import { parseGalleryDate } from '../utils/dateTime';
import { formatWorldClock, resolveCalendar } from '../utils/worldClock';
import { bucketWorldId } from '../components/workspace/worldScope';
import { isSetupComplete, markSetupComplete } from '../utils/setupComplete';
import { EXPERT_TOOLS } from '../constants/navigation';
import { resolveArtUrl } from '../utils/assetUrl';
import { useWorldAmbientTint } from '../utils/worldAmbient';
import { withViewTransition } from '../utils/viewTransition';
import { ownerPath } from '../utils/chronicleRoute';

const charAvatarUrl = (charId) => (charId ? `/api/v2/characters/${charId}/avatar` : null);

const asList = (value) => Array.isArray(value) ? value : (value?.chats || value?.stories || value?.worlds || []);

const resumeRunForWorld = (world) => {
    const run = world?.resume;
    const to = ownerPath(run);
    if (!run?.played_at || !to) return null;
    return {
        ...run,
        id: run.chat_id || run.story_id,
        world_id: world.id,
        world_name: world.name,
        kind: run.chat_id ? 'chat' : 'story',
        to,
        icon: run.chat_id ? MessageSquare : BookOpen,
        color: run.chat_id ? 'text-purple-300' : 'text-amber-300',
    };
};

const formatUpdated = (value) => {
    if (!value) return 'Recently';
    // `parseGalleryDate`, not `new Date(...)`: a backend timestamp with no
    // timezone is UTC, and the bare constructor reads it as local time — which
    // renders the previous day for every user west of Greenwich, on the one
    // line that says when their last chat was.
    const date = parseGalleryDate(value);
    if (Number.isNaN(date.getTime())) return 'Recently';
    return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
};

const worldAccent = (name) => {
    let hash = 0;
    for (let i = 0; i < (name || '').length; i += 1) hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
    return [
        'oklch(0.74 0.14 210)',
        'oklch(0.78 0.15 75)',
        'oklch(0.76 0.15 155)',
        'oklch(0.74 0.16 340)',
        'oklch(0.72 0.16 285)',
        'oklch(0.76 0.15 48)',
    ][hash % 6];
};

export default function RoleplayWorkspace() {
    const navigate = useNavigate();
    const [showExpertTools, setShowExpertTools] = useState(false);
    const [enterWorldConfig, setEnterWorldConfig] = useState(null);
    // The first-run wizard is hosted here, not on /hub. This page is the only
    // front door (`/` redirects here) and /hub had no link pointing at it from
    // anywhere, so a new user was guaranteed to never see onboarding. The
    // wizard's own X and Skip both call markSetupComplete() before onClose(),
    // so dismissing it persists and it does not reappear on the next visit.
    const [showOnboarding, setShowOnboarding] = useState(() => !isSetupComplete());
    const chatsQuery = useChats({ limit: 24 });
    const storiesQuery = useStories();
    const worldsQuery = useWorlds();
    const vaultQuery = useWorldVaultDashboard();
    // The roleplay surface had no worker-health signal at all: the backend
    // computed it (`GET /llm/providers/health`) and nothing asked for it, so
    // a user whose only LLM provider was down saw a failed job and nothing
    // else. The LLM Studio lives in the Resources sidebar group, so a user
    // who never went looking for it had no way to check.
    const healthQuery = useProvidersHealth();
    const health = healthQuery.data;
    const healthTotal = health?.total_count ?? 0;
    const healthHealthy = health?.healthy_count ?? 0;
    const healthAllDown = healthTotal > 0 && healthHealthy === 0;
    const { data: chatData, isLoading: chatsLoading } = chatsQuery;
    const { data: storyData, isLoading: storiesLoading } = storiesQuery;
    const { data: worldData } = worldsQuery;
    const { data: vault } = vaultQuery;
    const { data: allCharacters = [] } = useCharacters();
    const charHasAvatar = useMemo(() => {
        const set = new Set();
        for (const ch of Array.isArray(allCharacters) ? allCharacters : []) {
            if (ch?.id && ch?.avatar_path) set.add(ch.id);
        }
        return set;
    }, [allCharacters]);

    // This is the app's only front door (`/` redirects here), and it had no
    // `isError` branch on any of its four queries. A failed fetch rendered
    // "Your next session will appear here — start with a chat or a story, no
    // setup required" and six count cards all reading `0`, next to a vault that
    // already held characters, chats and a story. It also popped the first-run
    // onboarding wizard at someone whose work already existed, because the
    // wizard is gated on localStorage rather than on the data having loaded.
    // See components/common/QueryState.jsx.
    const sessionsError = chatsQuery.isError || storiesQuery.isError;
    const worldError = vaultQuery.isError || worldsQuery.isError;
    const anyError = sessionsError || worldError;
    const retryAll = () => {
        if (sessionsError) { chatsQuery.refetch?.(); storiesQuery.refetch?.(); }
        if (worldError) { vaultQuery.refetch?.(); worldsQuery.refetch?.(); }
    };

    const chats = asList(chatData);
    const stories = asList(storyData);
    const worlds = asList(worldData);
    const isLoading = chatsLoading || storiesLoading;
    const bucketId = bucketWorldId(worlds);

    const sessions = useMemo(() => {
        return [
            ...chats.map((item) => ({ ...item, kind: 'chat', to: ownerPath({ chat_id: item.id }), icon: MessageSquare, color: 'text-purple-300' })),
            ...stories.map((item) => ({ ...item, kind: 'story', to: ownerPath({ story_id: item.id }), icon: BookOpen, color: 'text-amber-300' })),
        ]
            .sort((a, b) => new Date(b.updated_at || b.created_at || 0) - new Date(a.updated_at || a.created_at || 0));
    }, [chats, stories]);

    // The server's resume projection is the only source of play recency. Chat
    // and Story list timestamps also move for inspection and background work.
    const heroSession = useMemo(
        () => worlds
            .map(resumeRunForWorld)
            .filter(Boolean)
            .sort((a, b) => new Date(b.played_at) - new Date(a.played_at))[0] || null,
        [worlds]
    );
    const heroOwnerId = heroSession?.chat_id || heroSession?.story_id;
    const recentSessions = sessions.filter((session) => session.id !== heroOwnerId).slice(0, 6);
    const activeHeroWorld = useMemo(
        () => (heroSession ? worlds.find((w) => w.id === heroSession.world_id) : null),
        [heroSession, worlds]
    );
    const activeHeroBanner = resolveArtUrl(
        activeHeroWorld?.resolved_cover_image_path || activeHeroWorld?.cover_image_path
    );
    useWorldAmbientTint(activeHeroBanner, activeHeroWorld?.name || '');

    // World-first grouping: each card's resume owner comes from the server's
    // intentional-play projection. Recent sessions remain a separate list.
    const worldCards = useMemo(() => {
        const byWorld = new Map();
        for (const s of sessions) {
            const wid = s.world_id || bucketId || '__none__';
            if (!byWorld.has(wid)) byWorld.set(wid, []);
            byWorld.get(wid).push(s);
        }
        const cards = worlds.map((w) => {
            const members = byWorld.get(w.id) || [];
            return { world: w, sessions: members, latest: resumeRunForWorld(w) };
        });
        // Sessions whose world row didn't load still deserve a strip.
        for (const [wid, members] of byWorld) {
            if (!worlds.some((w) => w.id === wid)) {
                cards.push({ world: { id: wid, name: wid === bucketId ? 'Freeform / shared' : 'Unknown world' }, sessions: members, latest: null });
            }
        }
        return cards.sort((a, b) => {
            const aBucket = a.world.is_shared_bucket || a.world.id === bucketId;
            const bBucket = b.world.is_shared_bucket || b.world.id === bucketId;
            if (aBucket !== bBucket) return aBucket ? 1 : -1;
            const at = new Date(a.latest?.played_at || a.world.created_at || 0);
            const bt = new Date(b.latest?.played_at || b.world.created_at || 0);
            return bt - at;
        });
    }, [worlds, sessions, bucketId]);

    const memberCounts = useMemo(() => {
        const map = new Map();
        for (const s of sessions) {
            const wid = s.world_id || bucketId || '__none__';
            map.set(wid, (map.get(wid) || 0) + 1);
        }
        return map;
    }, [sessions, bucketId]);

    const counts = vault?.counts || {};

    const clockLabelFor = (session, knownWorld = null) => {
        if (!session) return null;
        const world = knownWorld || worlds.find((w) => w.id === (session.world_id || bucketId));
        const cal = resolveCalendar(world || null);
        const wc = session.world_clock || session.state_snapshot?.world_clock || {};
        const day = session.day ?? wc.day;
        const tick = session.tick ?? wc.tick;
        const phase = session.phase ?? wc.phase ?? session.start_phase;
        if (day == null && tick == null && !phase) return null;
        return formatWorldClock(cal, day ?? 1, tick ?? null, phase);
    };

    const resumeInWorld = (card) => {
        if (card.latest?.to) {
            navigate(card.latest.to);
            return;
        }
        setEnterWorldConfig({ worldId: card.world.id, mode: 'chat' });
    };

    return (
        <RoleplayPageShell
            title="Roleplay"
            description="Your worlds, their timelines, and the scenes still unfolding in them."
            icon={Compass}
            maxWidth="max-w-7xl"
        >
            <div className="space-y-8">
                {/* Resume the most recently played life, one click back in. */}
                {!isLoading && !sessionsError && !worldError && !worldsQuery.isLoading && heroSession && (() => {
                    const heroWorld = activeHeroWorld;
                    const heroBanner = resolveArtUrl(heroWorld?.resolved_cover_image_path || heroWorld?.cover_image_path);
                    const heroAvatar = charHasAvatar.has(heroSession.character_id)
                        ? charAvatarUrl(heroSession.character_id)
                        : null;
                    const heroClock = clockLabelFor(heroSession, heroWorld);
                    const heroLocation = heroSession.location || heroSession.world_clock?.location || heroSession.story_location;
                    return (
                        <section
                            aria-label="Continue where you left off"
                            className="relative overflow-hidden rounded-3xl border border-[var(--atelier-border-strong)] atelier-surface p-6 sm:p-8 shadow-2xl"
                        >
                            {heroBanner && (
                                <img
                                    src={heroBanner}
                                    alt=""
                                    className="pointer-events-none absolute inset-0 h-full w-full object-cover opacity-30 blur-[1px]"
                                    onError={(e) => { e.currentTarget.style.display = 'none'; }}
                                />
                            )}
                            <div
                                className="pointer-events-none absolute inset-0"
                                style={{
                                    background:
                                        'linear-gradient(to right, color-mix(in oklch, var(--atelier-canvas) 92%, transparent), color-mix(in oklch, var(--atelier-canvas) 72%, transparent) 55%, color-mix(in oklch, var(--atelier-canvas) 45%, transparent))',
                                }}
                            />
                            <div className="relative flex flex-col gap-5 sm:flex-row sm:items-center">
                                {heroAvatar && (
                                    <div className="h-20 w-20 sm:h-24 sm:w-24 shrink-0 rounded-2xl overflow-hidden border border-[var(--atelier-border-strong)] bg-[var(--atelier-sunken)] shadow-xl">
                                        <img
                                            src={heroAvatar}
                                            alt=""
                                            className="h-full w-full object-cover object-top"
                                            onError={(e) => { e.currentTarget.parentElement.style.display = 'none'; }}
                                        />
                                    </div>
                                )}
                                <div className="min-w-0 flex-1">
                                    <div className="mb-1 flex flex-wrap items-center gap-2 text-2xs font-semibold uppercase tracking-[0.18em] text-[var(--atelier-accent)]">
                                        Continue · {heroSession.world_name || 'World'}
                                        {heroClock && (
                                            <span className="normal-case tracking-normal text-[var(--atelier-text-secondary)]">· {heroClock}</span>
                                        )}
                                    </div>
                                    <h2 className="truncate font-display text-2xl font-semibold text-[var(--atelier-text)] sm:text-3xl">
                                        {heroSession.name || heroSession.title || 'Untitled session'}
                                    </h2>
                                    <p className="mt-1 text-sm text-[var(--atelier-text-secondary)]">
                                        As {heroSession.persona_name || 'Traveler'}
                                        {heroSession.name ? ` · ${heroSession.name}` : ''}
                                        {heroLocation ? ` · ${heroLocation}` : ''}
                                        {heroSession.approximate ? ' · Approximate scene' : ''}
                                    </p>
                                </div>
                                <button
                                    type="button"
                                    onClick={() => withViewTransition(() => navigate(ownerPath(heroSession)))}
                                    className="no-touch-padding inline-flex shrink-0 items-center justify-center gap-2 rounded-xl bg-[var(--atelier-accent-solid)] px-5 py-3 text-sm font-semibold text-[var(--atelier-accent-text)] transition hover:brightness-110 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)] shadow-lg cursor-pointer"
                                >
                                    <MessageSquare size={17} aria-hidden="true" />
                                    Continue — {heroSession.name || heroWorld?.name || 'world'}
                                </button>
                            </div>
                        </section>
                    );
                })()}

                {isLoading && (
                    <section className="relative overflow-hidden rounded-3xl border border-white/10 bg-gradient-to-br from-purple-950/40 via-slate-950/60 to-cyan-950/30 p-6 sm:p-10" aria-label="Loading">
                        <div className="h-8 w-2/3 animate-pulse rounded-lg bg-white/10" />
                        <div className="mt-3 h-4 w-1/2 animate-pulse rounded bg-white/5" />
                    </section>
                )}

                {sessionsError && (
                    <QueryErrorState noun="sessions" onRetry={retryAll} className="border-slate-500/30 bg-slate-500/10" />
                )}

                {!isLoading && !sessionsError && !worldError && !worldsQuery.isLoading && !heroSession && (
                    <section className="relative overflow-hidden rounded-3xl border border-white/10 bg-gradient-to-br from-purple-950/40 via-slate-950/60 to-cyan-950/30 p-6 sm:p-10">
                        <div className="absolute -right-16 -top-24 h-64 w-64 rounded-full bg-cyan-500/10 blur-3xl" />
                        <div className="relative max-w-3xl">
                            <div className="mb-4 flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.2em] text-cyan-300">
                                <Compass size={15} aria-hidden="true" />
                                Roleplay workspace
                            </div>
                            <h2 className="text-3xl font-bold text-white sm:text-5xl">Your next scene starts here.</h2>
                            <p className="mt-3 max-w-2xl text-sm leading-6 text-slate-300 sm:text-base">
                                Pick a world below, import a character card, or start freeform — detail only when you need it.
                            </p>
                        </div>
                    </section>
                )}

                {healthAllDown && (
                    <section
                        role="status"
                        className="flex flex-col gap-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 p-4 sm:flex-row sm:items-center sm:justify-between"
                    >
                        <div className="min-w-0">
                            <p className="text-sm font-semibold text-amber-200">
                                No LLM provider is responding.
                            </p>
                            <p className="mt-1 text-xs text-amber-100/70">
                                Every registered provider failed its health check, so chats and stories cannot
                                be generated right now.
                            </p>
                        </div>
                        <button
                            type="button"
                            onClick={() => navigate('/llm-studio')}
                            className="inline-flex shrink-0 items-center justify-center gap-2 rounded-xl border border-amber-400/40 bg-amber-400/10 px-4 py-2 text-sm font-semibold text-amber-100 transition hover:bg-amber-400/20"
                        >
                            <Cpu size={15} aria-hidden="true" />
                            Open LLM Studio
                        </button>
                    </section>
                )}

                {/* Quick actions — unified Chronicle entry points. */}
                <section aria-label="Quick actions" className="grid grid-cols-2 gap-2 lg:grid-cols-4">
                    <QuickAction icon={PenLine} label="New Chronicle" onClick={() => setEnterWorldConfig({ worldId: null, mode: 'chat' })} primary />
                    <QuickAction
                        icon={BookOpen}
                        label="Write Prose"
                        onClick={() => {
                            const path = heroSession ? ownerPath(heroSession, 'write') : null;
                            if (path) navigate(path);
                            else setEnterWorldConfig({ worldId: null, mode: 'write' });
                        }}
                    />
                    <QuickAction
                        icon={Upload}
                        label="Import a card"
                        onClick={() => navigate('/world-architect?tab=card')}
                    />
                    <QuickAction icon={Wand2} label="World Architect" onClick={() => navigate('/world-architect')} />
                </section>

                {/* Worlds — the primary objects. */}
                <section aria-labelledby="roleplay-worlds-heading">
                    <div className="mb-4 flex items-end justify-between gap-4">
                        <div>
                            <p className="text-xs font-semibold uppercase tracking-[0.18em] text-slate-500">Every universe you keep</p>
                            <h2 id="roleplay-worlds-heading" className="mt-1 text-xl font-semibold text-white">Worlds</h2>
                        </div>
                        <div className="flex items-center gap-3">
                            {/* F-7 (audit): /scenarios now redirects to /worlds and
                                drops intent; scenarios live in each world's
                                Overview tab, so go straight to the list. */}
                            <button type="button" onClick={() => navigate('/worlds')} className="hidden py-1 text-sm text-slate-400 hover:text-white sm:block">
                                Scenarios
                            </button>
                            <button type="button" onClick={() => navigate('/world-vault')} className="whitespace-nowrap shrink-0 py-1 text-sm text-[var(--atelier-accent)] hover:underline">
                                Search everything <ArrowRight size={14} className="inline ml-0.5" aria-hidden="true" />
                            </button>
                        </div>
                    </div>
                    {worldError ? (
                        <QueryErrorState
                            noun="world"
                            error={vaultQuery.error || worldsQuery.error}
                            onRetry={retryAll}
                            className="border-slate-500/30 bg-slate-500/10"
                        />
                    ) : worldCards.length === 0 ? (
                        <div className="rounded-2xl border border-dashed border-white/15 bg-white/5 p-6 text-center">
                            <Sparkles className="mx-auto text-cyan-300" size={24} />
                            <p className="mt-3 font-medium text-white">No worlds yet.</p>
                            <p className="mt-1 text-sm text-slate-400">Create one from the Worlds page, or import a card — it mints its world for you.</p>
                        </div>
                    ) : (
                        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                            {worldCards.map((card) => {
                                const w = card.world;
                                const cal = resolveCalendar(w);
                                const isBucket = w.is_shared_bucket || w.id === bucketId;
                                const accent = worldAccent(w.name);
                                const clock = clockLabelFor(card.latest);
                                const worldCover = resolveArtUrl(w.resolved_cover_image_path || w.cover_image_path);
                                const latestCharId = card.latest?.character_id || card.sessions.find((s) => s.character_id)?.character_id;
                                const avatarCharId = charHasAvatar.has(latestCharId)
                                    ? latestCharId
                                    : card.sessions.find((s) => charHasAvatar.has(s.character_id))?.character_id;
                                const fallbackPortrait = avatarCharId ? charAvatarUrl(avatarCharId) : null;
                                const uniqueCharIds = [...new Set(card.sessions.map((s) => s.character_id).filter((cid) => cid && charHasAvatar.has(cid)))].slice(0, 4);
                                return (
                                    <article
                                        key={w.id}
                                        className="rounded-2xl border border-[var(--atelier-border)] atelier-surface overflow-hidden transition hover:border-[var(--atelier-border-strong)] hover:shadow-xl flex flex-col"
                                        data-testid={`landing-world-${w.id}`}
                                    >
                                        {/* Visual World Cover / Atmospheric Header */}
                                        <div
                                            className="on-dark-scrim relative h-28 w-full overflow-hidden border-b border-[var(--atelier-border)]"
                                            style={{ background: `linear-gradient(135deg, ${accent}33 0%, #0f172a 75%)` }}
                                        >
                                            {(worldCover || fallbackPortrait) && (
                                                <img
                                                    src={worldCover || fallbackPortrait}
                                                    alt=""
                                                    className={clsx(
                                                        'h-full w-full object-cover transition-transform duration-500',
                                                        worldCover ? 'object-[50%_24%] opacity-75' : 'object-[50%_24%] opacity-40 blur-[1px] scale-105'
                                                    )}
                                                    onError={(e) => { e.currentTarget.style.display = 'none'; }}
                                                />
                                            )}
                                            <div
                                                className="pointer-events-none absolute inset-0"
                                                style={{
                                                    background: 'linear-gradient(to top, rgba(11,14,20,0.92), rgba(11,14,20,0.45) 55%, transparent)',
                                                }}
                                            />
                                            {uniqueCharIds.length > 0 && (
                                                <div className="absolute top-2.5 right-3 flex -space-x-2">
                                                    {uniqueCharIds.map((cid) => (
                                                        <img
                                                            key={cid}
                                                            src={charAvatarUrl(cid)}
                                                            alt=""
                                                            className="h-8 w-8 rounded-full object-cover object-top border-2 border-[#0B0E14] bg-slate-900 shadow"
                                                            onError={(e) => { e.currentTarget.style.display = 'none'; }}
                                                        />
                                                    ))}
                                                </div>
                                            )}
                                            <div className="absolute inset-x-4 bottom-2.5 flex items-end gap-2">
                                                <span className="mb-1.5 inline-block h-2.5 w-2.5 shrink-0 rounded-full" style={{ backgroundColor: accent }} />
                                                <div className="min-w-0 flex-1">
                                                    <h3 className="truncate text-base font-bold text-white drop-shadow">
                                                        {w.name || 'Untitled world'}
                                                        {isBucket && <span className="ml-2 text-2xs font-medium uppercase tracking-wider text-slate-400">shared</span>}
                                                    </h3>
                                                    <p className="truncate text-2xs text-slate-300/80">
                                                        {cal.era_name ? `${cal.era_name} · ` : ''}{cal.hours_per_day}h days · {cal.phases.length} phases
                                                        {typeof memberCounts.get(w.id) === 'number' && ` · ${memberCounts.get(w.id)} ${memberCounts.get(w.id) === 1 ? 'session' : 'sessions'}`}
                                                    </p>
                                                </div>
                                            </div>
                                        </div>

                                        <div className="p-4 pt-3 flex-1 flex flex-col">
                                            {card.latest ? (
                                                <button
                                                    type="button"
                                                        onClick={() => navigate(ownerPath(card.latest))}
                                                    className="group w-full rounded-xl border border-[var(--atelier-border)] bg-[var(--atelier-sunken)] px-3 py-2 text-left transition hover:border-[var(--atelier-border-strong)]"
                                                >
                                                    <span className="flex items-center gap-2">
                                                        <span className="flex items-center gap-1" aria-hidden="true">
                                                            {Array.from({ length: Math.max(2, Math.min(10, card.sessions.length + 2)) }, (_, i) => (
                                                                <span key={i} className={`block w-1.5 h-1.5 rounded-full ${i >= card.sessions.length + 1 ? 'bg-[var(--atelier-accent)]' : 'bg-[var(--atelier-text-muted)] opacity-50'}`} />
                                                            ))}
                                                        </span>
                                                        <span className="min-w-0 flex-1">
                                                            <span className="block truncate text-sm font-medium text-[var(--atelier-text)]">
                                                                {card.latest.name || 'Last played life'}
                                                            </span>
                                                            <span className="block truncate text-2xs text-[var(--atelier-text-muted)]">
                                                                {[card.latest.persona_name || 'Traveler', card.latest.location || null, clock].filter(Boolean).join(' · ')}
                                                            </span>
                                                        </span>
                                                        <ArrowRight size={14} className="shrink-0 text-[var(--atelier-text-muted)] transition group-hover:translate-x-0.5 group-hover:text-[var(--atelier-accent)]" aria-hidden="true" />
                                                    </span>
                                                </button>
                                            ) : (
                                            <p className="rounded-xl border border-dashed border-[var(--atelier-border)] px-3 py-2 text-xs text-[var(--atelier-text-muted)]">
                                                    {card.sessions.length > 0 ? 'No life has a recorded play position yet.' : 'Nothing lived here yet.'}
                                            </p>
                                            )}
                                            <div className="mt-3 flex flex-wrap gap-1.5">
                                                <button
                                                    type="button"
                                                    onClick={() => resumeInWorld(card)}
                                                    className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--atelier-accent-soft)] border border-[color-mix(in_oklch,var(--atelier-accent)_32%,transparent)] px-2.5 py-1.5 text-xs font-semibold text-[var(--atelier-accent)] transition hover:brightness-110"
                                                >
                                                    <MessageSquare size={13} aria-hidden="true" />
                                                    {card.latest ? 'Resume' : 'New life'}
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => navigate(`/worlds/${w.id}`)}
                                                    className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--atelier-border)] bg-[var(--atelier-sunken)] px-2.5 py-1.5 text-xs font-medium text-[var(--atelier-text-secondary)] transition hover:text-[var(--atelier-text)] hover:border-[var(--atelier-border-strong)]"
                                                >
                                                    <Globe2 size={13} aria-hidden="true" />
                                                    Open world
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => {
                                                        const path = card.latest ? ownerPath(card.latest, 'write') : null;
                                                        if (path) navigate(path);
                                                        else setEnterWorldConfig({ worldId: w.id, mode: 'write' });
                                                    }}
                                                    className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--atelier-border)] bg-[var(--atelier-sunken)] px-2.5 py-1.5 text-xs font-medium text-[var(--atelier-text-secondary)] transition hover:text-[var(--atelier-text)] hover:border-[var(--atelier-border-strong)]"
                                                >
                                                    <BookOpen size={13} aria-hidden="true" />
                                                    Write prose
                                                </button>
                                            </div>
                                        </div>
                                    </article>
                                );
                            })}
                        </div>
                    )}
                </section>

                {/* Recent sessions (hero already shows the newest). */}
                {recentSessions.length > 0 && (
                    <section aria-labelledby="roleplay-recent-heading">
                        <div className="mb-4 flex items-center justify-between gap-4">
                            <div>
                                <p className="text-xs font-semibold uppercase tracking-[0.18em] text-slate-500">Still unfolding</p>
                                <h2 id="roleplay-recent-heading" className="mt-1 text-xl font-semibold text-white">Recent sessions</h2>
                            </div>
                            <button type="button" onClick={() => navigate('/chat')} className="py-1 text-sm text-slate-400 hover:text-white">
                                View all <ArrowRight size={14} className="inline" aria-hidden="true" />
                            </button>
                        </div>
                        <div className="grid gap-3 md:grid-cols-2">
                            {recentSessions.map((session) => {
                                const Icon = session.icon;
                                const clock = clockLabelFor(session);
                                return (
                                    <button
                                        key={`${session.kind}-${session.id}`}
                                        type="button"
                                        onClick={() => navigate(session.to)}
                                        className="group flex items-center gap-4 rounded-2xl border border-white/10 bg-white/5 p-4 text-left transition hover:border-white/25 hover:bg-white/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                                    >
                                        <span className={clsx('relative flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-white/5 overflow-hidden border border-white/10', session.color)}>
                                            {session.character_id && charHasAvatar.has(session.character_id) ? (
                                                <img
                                                    src={charAvatarUrl(session.character_id)}
                                                    alt=""
                                                    className="h-full w-full object-cover object-top"
                                                    onError={(e) => { e.currentTarget.style.display = 'none'; }}
                                                />
                                            ) : (
                                                <Icon size={20} aria-hidden="true" />
                                            )}
                                        </span>
                                        <span className="min-w-0 flex-1">
                                            <span className="block truncate font-medium text-white">{session.name || session.title || 'Untitled session'}</span>
                                            <span className="mt-1 flex items-center gap-2 text-xs text-slate-500">
                                                <span className="capitalize">{session.kind === 'chat' ? 'Chronicle' : 'Legacy Story'}</span>
                                                <span>·</span>
                                                <span>{clock || formatUpdated(session.updated_at || session.created_at)}</span>
                                            </span>
                                        </span>
                                        <ArrowRight size={16} className="text-slate-600 transition group-hover:translate-x-1 group-hover:text-cyan-300" aria-hidden="true" />
                                    </button>
                                );
                            })}
                        </div>
                    </section>
                )}

                {/* Slim stats strip (counts; no longer a card grid). */}
                {!worldError && (
                    <section aria-label="Vault counts" className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-2xl border border-white/10 bg-white/[0.03] px-4 py-3 text-sm text-slate-400">
                        <Stat icon={Users} label="Characters" value={counts.characters || 0} onClick={() => navigate('/worlds', { state: { tab: 'cast' } })} />
                        <Stat icon={MessageSquare} label="Chronicles" value={counts.chats || 0} onClick={() => navigate('/chat')} />
                        <Stat icon={BookOpen} label="Legacy Stories" value={counts.stories || 0} onClick={() => navigate('/story')} />
                        <Stat icon={ScrollText} label="Lorebooks" value={counts.lorebooks || 0} onClick={() => navigate('/worlds', { state: { tab: 'lore' } })} />
                        <Stat icon={MapPin} label="Locations" value={counts.locations || 0} onClick={() => navigate('/worlds', { state: { tab: 'atlas' } })} />
                        <Stat icon={Globe2} label="Worlds" value={worlds.length} onClick={() => navigate('/worlds')} />
                        {healthTotal > 0 && (
                            <button
                                type="button"
                                onClick={() => navigate('/llm-studio')}
                                className="ml-auto inline-flex items-center gap-1.5 text-xs text-slate-400 hover:text-white"
                            >
                                <Cpu size={13} className={healthAllDown ? 'text-amber-300' : 'text-violet-300'} aria-hidden="true" />
                                {healthHealthy} of {healthTotal} providers responding
                            </button>
                        )}
                    </section>
                )}

                <section aria-labelledby="roleplay-expert-heading" className="rounded-2xl border border-white/10 bg-white/[0.03] p-4 sm:p-5">
                    <button
                        type="button"
                        onClick={() => setShowExpertTools((open) => !open)}
                        aria-expanded={showExpertTools}
                        className="flex w-full items-center justify-between text-left"
                    >
                        <span>
                            <span className="block text-sm font-semibold text-white">Expert tools</span>
                            <span className="mt-1 block text-xs text-slate-500">Advanced entity management and world-building tools</span>
                        </span>
                        <span className="rounded-lg border border-white/10 px-3 py-1.5 text-xs text-slate-400">{showExpertTools ? 'Hide' : 'Show'}</span>
                    </button>
                    {showExpertTools && (
                        <div className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                            {EXPERT_TOOLS.map(({ to, label, description, icon: Icon, color }) => (
                                <button
                                    key={to}
                                    type="button"
                                    onClick={() => navigate(to)}
                                    className="group flex items-center gap-3 rounded-xl border border-white/5 bg-white/5 p-3 text-left transition hover:border-white/20 hover:bg-white/10"
                                >
                                    <Icon size={17} className={color} aria-hidden="true" />
                                    <span className="min-w-0 flex-1">
                                        <span className="block text-sm font-medium text-white">{label}</span>
                                        <span className="block truncate text-xs text-slate-500">{description}</span>
                                    </span>
                                    <ArrowRight size={14} className="text-slate-600 group-hover:text-cyan-300" aria-hidden="true" />
                                </button>
                            ))}
                        </div>
                    )}
                </section>
                {enterWorldConfig && (
                    <EnterWorldModal
                        isOpen
                        initialWorldId={enterWorldConfig.worldId}
                        initialMode={enterWorldConfig.mode}
                        onClose={() => setEnterWorldConfig(null)}
                    />
                )}
                {/* Gated on `!anyError` AND having no Worlds yet:
                    returning users who already have worlds must never be hijacked
                    by a first-run tour. */}
                {showOnboarding && !anyError && !isLoading && worlds.length === 0 && (
                    <OnboardingWizard
                        onClose={() => {
                            markSetupComplete();
                            setShowOnboarding(false);
                        }}
                    />
                )}
            </div>
        </RoleplayPageShell>
    );
}

function QuickAction({ icon: Icon, label, onClick, primary = false }) {
    return (
        <button
            type="button"
            onClick={onClick}
            className={clsx(
                'no-touch-padding inline-flex items-center justify-center gap-2 rounded-xl px-4 py-3 text-sm font-semibold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)] cursor-pointer',
                primary
                    ? 'bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] hover:brightness-110 shadow-sm'
                    : 'border border-[var(--atelier-border)] bg-[var(--atelier-surface)] text-[var(--atelier-text)] hover:border-[var(--atelier-border-strong)]',
            )}
        >
            <Icon size={16} aria-hidden="true" />
            {label}
        </button>
    );
}

function Stat({ icon: Icon, label, value, onClick }) {
    return (
        <button type="button" onClick={onClick} className="inline-flex items-center gap-1.5 hover:text-white">
            <Icon size={14} className="text-cyan-300" aria-hidden="true" />
            <span className="font-semibold text-gray-100">{value}</span>
            <span>{label}</span>
        </button>
    );
}
