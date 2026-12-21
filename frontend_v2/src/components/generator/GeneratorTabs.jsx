import { NavLink, useInRouterContext, useLocation } from 'react-router-dom';
import { Wand2, ImagePlus, Paintbrush, Layers3, Cpu } from 'lucide-react';

const WORKBENCH_MODES = [
    { label: 'Text2Img', path: '/generate', icon: Wand2 },
    { label: 'Img2Img', path: '/img2img', icon: ImagePlus },
    { label: 'Edit', path: '/inpaint', icon: Paintbrush },
    { label: 'Batch', path: '/batch-generate', icon: Layers3 },
    { label: 'Workflow', path: '/advanced', icon: Cpu },
];

function GeneratorTabsInner() {
    const location = useLocation();

    const isActive = (path) => {
        if (path === '/generate') {
            return location.pathname === '/generate' || location.pathname === '/generate/';
        }
        return location.pathname.startsWith(path);
    };

    return (
        <div
            role="navigation"
            aria-label="Create workbench modes"
            className="inline-flex items-center gap-1 p-1 bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl overflow-x-auto no-scrollbar max-w-full"
        >
            {WORKBENCH_MODES.map(({ label, path, icon: Icon }) => {
                const active = isActive(path);
                return (
                    <NavLink
                        key={path}
                        to={path}
                        className={`no-touch-padding inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg whitespace-nowrap transition-all duration-150 ${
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
        </div>
    );
}

export default function GeneratorTabs() {
    const inRouter = useInRouterContext();
    if (!inRouter) return null;
    return <GeneratorTabsInner />;
}
