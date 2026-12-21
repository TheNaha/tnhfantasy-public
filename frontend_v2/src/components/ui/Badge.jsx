import clsx from 'clsx';

const TONES = {
    neutral:
        'bg-[color-mix(in_oklch,var(--atelier-text)_7%,transparent)] text-[var(--atelier-text-secondary)] border-[var(--atelier-border)]',
    accent:
        'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] border-[color-mix(in_oklch,var(--atelier-accent)_30%,transparent)]',
    success:
        'bg-[color-mix(in_oklch,var(--atelier-success)_14%,transparent)] text-[var(--atelier-success)] border-[color-mix(in_oklch,var(--atelier-success)_30%,transparent)]',
    warning:
        'bg-[color-mix(in_oklch,var(--atelier-warning)_14%,transparent)] text-[var(--atelier-warning)] border-[color-mix(in_oklch,var(--atelier-warning)_30%,transparent)]',
    danger:
        'bg-[color-mix(in_oklch,var(--atelier-danger)_14%,transparent)] text-[var(--atelier-danger)] border-[color-mix(in_oklch,var(--atelier-danger)_30%,transparent)]',
    glass:
        'atelier-glass text-[var(--atelier-text)] border-[var(--atelier-border-strong)]',
};

export function Badge({ tone = 'neutral', className, children, ...props }) {
    return (
        <span
            className={clsx(
                'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-2xs font-medium tracking-wide whitespace-nowrap',
                TONES[tone] || TONES.neutral,
                className
            )}
            {...props}
        >
            {children}
        </span>
    );
}

export default Badge;
