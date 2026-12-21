import { Popover as RadixPopover, Tooltip as RadixTooltip } from 'radix-ui';
import clsx from 'clsx';

export const Popover = RadixPopover.Root;
export const PopoverTrigger = RadixPopover.Trigger;

export function PopoverContent({ align = 'end', sideOffset = 8, className, children, ...props }) {
    return (
        <RadixPopover.Portal>
            <RadixPopover.Content
                align={align}
                sideOffset={sideOffset}
                className={clsx(
                    'atelier-glass-strong atelier-popover-motion z-[75] rounded-2xl p-3 shadow-2xl outline-none',
                    className
                )}
                {...props}
            >
                {children}
            </RadixPopover.Content>
        </RadixPopover.Portal>
    );
}

export const TooltipProvider = RadixTooltip.Provider;

export function Tooltip({ content, side = 'right', children }) {
    if (!content) return children;
    return (
        <RadixTooltip.Root delayDuration={250}>
            <RadixTooltip.Trigger asChild>{children}</RadixTooltip.Trigger>
            <RadixTooltip.Portal>
                <RadixTooltip.Content
                    side={side}
                    sideOffset={8}
                    className="atelier-glass-strong z-[90] rounded-lg px-2.5 py-1.5 text-xs font-medium text-[var(--atelier-text)] shadow-xl select-none"
                >
                    {content}
                </RadixTooltip.Content>
            </RadixTooltip.Portal>
        </RadixTooltip.Root>
    );
}
