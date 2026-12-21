import clsx from 'clsx';
import { Compass } from 'lucide-react';

export default function RoleplayPageShell({
    eyebrow = 'Roleplay',
    title,
    description,
    icon: Icon = Compass,
    actions,
    children,
    maxWidth = 'max-w-7xl',
    className,
}) {
    return (
        <div className={clsx('mx-auto w-full px-1 py-2 sm:px-2 sm:py-3', maxWidth, className)}>
            <header className="mb-6 flex flex-col gap-3 border-b border-[var(--atelier-border)] pb-5 sm:flex-row sm:items-end sm:justify-between">
                <div className="flex min-w-0 items-start gap-3">
                    <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border border-[color-mix(in_oklch,var(--atelier-accent)_28%,transparent)] bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)]">
                        <Icon size={19} aria-hidden="true" />
                    </span>
                    <div className="min-w-0">
                        <p className="text-2xs font-semibold uppercase tracking-[0.18em] text-[var(--atelier-accent)]">{eyebrow}</p>
                        <h1 className="mt-0.5 font-display text-2xl font-semibold tracking-tight text-[var(--atelier-text)] sm:text-3xl">{title}</h1>
                        {description && <p className="mt-1 max-w-2xl text-sm leading-6 text-[var(--atelier-text-secondary)]">{description}</p>}
                    </div>
                </div>
                {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
            </header>
            {children}
        </div>
    );
}
