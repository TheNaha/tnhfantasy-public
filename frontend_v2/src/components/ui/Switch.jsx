import { Switch as RadixSwitch } from 'radix-ui';
import clsx from 'clsx';

export function Switch({ checked, onCheckedChange, disabled = false, id, ariaLabel, className }) {
    return (
        <RadixSwitch.Root
            id={id}
            checked={Boolean(checked)}
            onCheckedChange={onCheckedChange}
            disabled={disabled}
            aria-label={ariaLabel}
            className={clsx(
                'no-touch-padding peer inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border transition-colors duration-150',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)]',
                'disabled:cursor-not-allowed disabled:opacity-45',
                checked
                    ? 'bg-[var(--atelier-accent-solid)] border-transparent'
                    : 'bg-[var(--atelier-sunken)] border-[var(--atelier-border-strong)]',
                className
            )}
        >
            <RadixSwitch.Thumb
                className={clsx(
                    'pointer-events-none block h-4 w-4 rounded-full bg-[var(--atelier-text)] shadow-sm transition-transform duration-150',
                    checked ? 'translate-x-5' : 'translate-x-1'
                )}
            />
        </RadixSwitch.Root>
    );
}

export default Switch;
