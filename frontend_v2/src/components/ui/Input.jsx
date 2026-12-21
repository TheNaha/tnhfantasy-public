import { forwardRef } from 'react';
import clsx from 'clsx';

const baseFieldClass =
    'w-full rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-[var(--atelier-text)] ' +
    'placeholder:text-[var(--atelier-text-muted)] transition-colors duration-150 ' +
    'focus:outline-none focus:border-[var(--atelier-accent)] focus:ring-2 focus:ring-[var(--atelier-accent-soft)] ' +
    'disabled:opacity-50 disabled:cursor-not-allowed';

export const Input = forwardRef(function Input({ className, ...props }, ref) {
    return (
        <input
            ref={ref}
            className={clsx(baseFieldClass, 'h-9 px-3 text-sm', className)}
            {...props}
        />
    );
});

export const Textarea = forwardRef(function Textarea({ className, ...props }, ref) {
    return (
        <textarea
            ref={ref}
            className={clsx(baseFieldClass, 'px-3 py-2.5 text-sm leading-relaxed custom-scrollbar', className)}
            {...props}
        />
    );
});

export default Input;
