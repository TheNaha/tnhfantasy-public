import { Select as RadixSelect } from 'radix-ui';
import { Check, ChevronDown } from 'lucide-react';
import clsx from 'clsx';

export function Select({
    value,
    onValueChange,
    options = [],
    placeholder = 'Select…',
    disabled = false,
    ariaLabel,
    className,
}) {
    const safeValue = value === '' || value === null || value === undefined ? undefined : String(value);
    return (
        <RadixSelect.Root value={safeValue} onValueChange={onValueChange} disabled={disabled}>
            <RadixSelect.Trigger
                aria-label={ariaLabel}
                className={clsx(
                    'no-touch-padding inline-flex h-9 w-full items-center justify-between gap-2 rounded-xl px-3 text-sm',
                    'bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-[var(--atelier-text)]',
                    'hover:border-[var(--atelier-border-strong)] focus:outline-none focus:border-[var(--atelier-accent)] focus:ring-2 focus:ring-[var(--atelier-accent-soft)]',
                    'disabled:opacity-50 disabled:cursor-not-allowed transition-colors cursor-pointer',
                    className
                )}
            >
                <RadixSelect.Value placeholder={placeholder} />
                <RadixSelect.Icon className="text-[var(--atelier-text-muted)] shrink-0">
                    <ChevronDown size={15} />
                </RadixSelect.Icon>
            </RadixSelect.Trigger>
            <RadixSelect.Portal>
                <RadixSelect.Content
                    position="popper"
                    sideOffset={6}
                    className="atelier-glass-strong atelier-popover-motion z-[80] max-h-72 min-w-[var(--radix-select-trigger-width)] overflow-hidden rounded-xl shadow-2xl"
                >
                    <RadixSelect.Viewport className="p-1 custom-scrollbar">
                        {options.map((opt) => {
                            const itemVal = String(opt.value);
                            return (
                                <RadixSelect.Item
                                    key={itemVal}
                                    value={itemVal}
                                    disabled={opt.disabled}
                                    className="relative flex cursor-pointer select-none items-center rounded-lg py-2 pl-8 pr-3 text-sm text-[var(--atelier-text)] outline-none data-[highlighted]:bg-[var(--atelier-accent-soft)] data-[highlighted]:text-[var(--atelier-text)] data-[disabled]:opacity-40"
                                >
                                    <RadixSelect.ItemIndicator className="absolute left-2.5 inline-flex items-center text-[var(--atelier-accent)]">
                                        <Check size={14} />
                                    </RadixSelect.ItemIndicator>
                                    <RadixSelect.ItemText>{opt.label}</RadixSelect.ItemText>
                                </RadixSelect.Item>
                            );
                        })}
                    </RadixSelect.Viewport>
                </RadixSelect.Content>
            </RadixSelect.Portal>
        </RadixSelect.Root>
    );
}

export default Select;
