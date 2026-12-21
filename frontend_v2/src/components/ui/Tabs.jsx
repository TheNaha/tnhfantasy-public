import { Tabs as RadixTabs } from 'radix-ui';
import clsx from 'clsx';

export const Tabs = RadixTabs.Root;
export const TabsContent = RadixTabs.Content;

export function TabsList({ variant = 'segmented', className, children, ...props }) {
    return (
        <RadixTabs.List
            className={clsx(
                variant === 'segmented'
                    ? 'inline-flex items-center gap-1 rounded-xl bg-[var(--atelier-sunken)] p-1 border border-[var(--atelier-border)] overflow-x-auto no-scrollbar'
                    : 'flex items-center gap-1 border-b border-[var(--atelier-border)] overflow-x-auto no-scrollbar',
                className
            )}
            {...props}
        >
            {children}
        </RadixTabs.List>
    );
}

export function TabsTrigger({ variant = 'segmented', className, children, ...props }) {
    return (
        <RadixTabs.Trigger
            className={clsx(
                'no-touch-padding inline-flex items-center gap-1.5 whitespace-nowrap font-medium transition-all duration-150 cursor-pointer outline-none',
                'focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)]',
                variant === 'segmented'
                    ? 'rounded-lg px-3 py-1.5 text-xs text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] data-[state=active]:bg-[var(--atelier-elevated)] data-[state=active]:text-[var(--atelier-text)] data-[state=active]:shadow-sm'
                    : 'relative px-3 py-2.5 text-xs text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] data-[state=active]:text-[var(--atelier-text)] data-[state=active]:after:absolute data-[state=active]:after:inset-x-2 data-[state=active]:after:bottom-0 data-[state=active]:after:h-0.5 data-[state=active]:after:rounded-full data-[state=active]:after:bg-[var(--atelier-accent)]',
                className
            )}
            {...props}
        >
            {children}
        </RadixTabs.Trigger>
    );
}

export default Tabs;
