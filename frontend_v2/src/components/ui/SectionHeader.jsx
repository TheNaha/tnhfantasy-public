import clsx from 'clsx';

export function SectionHeader({ eyebrow, title, subtitle, actions, className }) {
    return (
        <div className={clsx('flex flex-wrap items-end justify-between gap-3', className)}>
            <div className="min-w-0">
                {eyebrow && (
                    <p className="text-2xs font-semibold uppercase tracking-[0.16em] text-[var(--atelier-text-muted)] mb-1">
                        {eyebrow}
                    </p>
                )}
                {title && (
                    <h1 className="font-display text-2xl sm:text-3xl font-semibold tracking-tight text-[var(--atelier-text)] truncate">
                        {title}
                    </h1>
                )}
                {subtitle && (
                    <p className="mt-1 text-sm text-[var(--atelier-text-secondary)] max-w-2xl">
                        {subtitle}
                    </p>
                )}
            </div>
            {actions && <div className="flex items-center gap-2 shrink-0 flex-wrap">{actions}</div>}
        </div>
    );
}

export function EmptyState({ icon: Icon, title, description, action, className }) {
    return (
        <div
            className={clsx(
                'atelier-surface rounded-2xl px-6 py-12 text-center flex flex-col items-center justify-center gap-3',
                className
            )}
        >
            {Icon && (
                <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)]">
                    <Icon size={20} />
                </div>
            )}
            <div className="space-y-1 max-w-md">
                {title && <h3 className="text-base font-semibold text-[var(--atelier-text)]">{title}</h3>}
                {description && <p className="text-sm text-[var(--atelier-text-secondary)]">{description}</p>}
            </div>
            {action && <div className="mt-2">{action}</div>}
        </div>
    );
}
