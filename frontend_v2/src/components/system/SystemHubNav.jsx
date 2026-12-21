import { NavLink, useInRouterContext, useLocation } from 'react-router-dom';
import { Server, Cpu, HardDrive, Activity, BarChart3, Clock, Settings2, DollarSign } from 'lucide-react';

const SYSTEM_TABS = [
    { to: '/providers', label: 'Providers', icon: Server, exact: true },
    { to: '/providers/cost', label: 'Cost', icon: DollarSign },
    { to: '/llm-studio', label: 'LLM Studio', icon: Cpu },
    { to: '/models/installed', label: 'Models', icon: HardDrive, matchPrefix: '/models' },
    { to: '/activity', label: 'Activity', icon: Activity },
    { to: '/statistics', label: 'Statistics', icon: BarChart3 },
    { to: '/tasks', label: 'Tasks', icon: Clock },
    { to: '/settings', label: 'Settings', icon: Settings2 },
];

function SystemHubNavInner() {
    const location = useLocation();

    return (
        <nav
            aria-label="System hub navigation"
            className="mb-5 flex items-center gap-1 p-1 rounded-2xl atelier-glass overflow-x-auto no-scrollbar w-full"
        >
            {SYSTEM_TABS.map(({ to, label, icon: Icon, exact, matchPrefix }) => {
                const active = exact
                    ? location.pathname === to
                    : matchPrefix
                        ? location.pathname.startsWith(matchPrefix)
                        : location.pathname === to || location.pathname.startsWith(`${to}/`);
                return (
                    <NavLink
                        key={to}
                        to={to}
                        className={`no-touch-padding inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium whitespace-nowrap transition-all shrink-0 ${
                            active
                                ? 'bg-[var(--atelier-elevated)] text-[var(--atelier-text)] border border-[var(--atelier-border-strong)] shadow-xs'
                                : 'text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_5%,transparent)] border border-transparent'
                        }`}
                    >
                        <Icon
                            size={14}
                            className={active ? 'text-[var(--atelier-accent)]' : 'text-[var(--atelier-text-muted)]'}
                            aria-hidden="true"
                        />
                        <span>{label}</span>
                    </NavLink>
                );
            })}
        </nav>
    );
}

export default function SystemHubNav() {
    const inRouter = useInRouterContext();
    if (!inRouter) return null;
    return <SystemHubNavInner />;
}
