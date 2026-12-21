import { forwardRef } from 'react';
import clsx from 'clsx';

const VARIANTS = {
    primary:
        'bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] hover:brightness-110 border border-transparent shadow-sm',
    secondary:
        'bg-[var(--atelier-elevated)] text-[var(--atelier-text)] border border-[var(--atelier-border-strong)] hover:bg-[color-mix(in_oklch,var(--atelier-elevated)_82%,var(--atelier-text)_8%)]',
    subtle:
        'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] border border-[color-mix(in_oklch,var(--atelier-accent)_28%,transparent)] hover:bg-[color-mix(in_oklch,var(--atelier-accent)_20%,transparent)]',
    ghost:
        'bg-transparent text-[var(--atelier-text-secondary)] border border-transparent hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)]',
    danger:
        'bg-[color-mix(in_oklch,var(--atelier-danger)_16%,transparent)] text-[var(--atelier-danger)] border border-[color-mix(in_oklch,var(--atelier-danger)_32%,transparent)] hover:bg-[color-mix(in_oklch,var(--atelier-danger)_24%,transparent)]',
};

const SIZES = {
    xs: 'h-7 px-2.5 text-xs gap-1.5 rounded-lg',
    sm: 'h-8 px-3 text-xs gap-1.5 rounded-lg',
    md: 'h-9 px-3.5 text-sm gap-2 rounded-xl',
    lg: 'h-11 px-5 text-sm gap-2 rounded-xl',
    icon: 'h-9 w-9 p-0 rounded-xl justify-center',
    'icon-sm': 'h-8 w-8 p-0 rounded-lg justify-center',
};

export const Button = forwardRef(function Button(
    { variant = 'secondary', size = 'md', className, type = 'button', children, ...props },
    ref
) {
    return (
        <button
            ref={ref}
            type={type}
            className={clsx(
                'no-touch-padding inline-flex items-center justify-center font-medium transition-all duration-150 select-none',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--atelier-canvas)]',
                'disabled:opacity-45 disabled:pointer-events-none cursor-pointer',
                VARIANTS[variant] || VARIANTS.secondary,
                SIZES[size] || SIZES.md,
                className
            )}
            {...props}
        >
            {children}
        </button>
    );
});

export default Button;
