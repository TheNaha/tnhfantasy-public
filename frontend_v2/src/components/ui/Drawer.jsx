import { useEffect, useState } from 'react';
import { Dialog as RadixDialog } from 'radix-ui';
import { Drawer as VaulDrawer } from 'vaul';
import { X } from 'lucide-react';
import clsx from 'clsx';

function useIsMobileViewport() {
    const [isMobile, setIsMobile] = useState(() =>
        typeof window !== 'undefined' ? window.innerWidth < 768 : false
    );
    useEffect(() => {
        if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
        const mql = window.matchMedia('(max-width: 767px)');
        const onChange = (e) => setIsMobile(e.matches);
        setIsMobile(mql.matches);
        mql.addEventListener('change', onChange);
        return () => mql.removeEventListener('change', onChange);
    }, []);
    return isMobile;
}

/**
 * Responsive Atelier Drawer:
 *  - Desktop (>= 768px): sleek right/left slide-over panel via Radix Dialog.
 *  - Mobile (< 768px): native-feeling swipe-to-dismiss bottom sheet via Vaul.
 */
export function ResponsiveDrawer({
    open,
    onOpenChange,
    title,
    description,
    side = 'right',
    widthClass = 'w-[420px] max-w-[92vw]',
    headerExtra,
    className,
    children,
}) {
    const isMobile = useIsMobileViewport();

    if (isMobile) {
        return (
            <VaulDrawer.Root open={open} onOpenChange={onOpenChange}>
                <VaulDrawer.Portal>
                    <VaulDrawer.Overlay className="fixed inset-0 z-[70] bg-black/65 backdrop-blur-sm" />
                    <VaulDrawer.Content
                        className={clsx(
                            'atelier-glass-strong fixed inset-x-0 bottom-0 z-[75] flex max-h-[88dvh] flex-col rounded-t-3xl border-t border-[var(--atelier-border-strong)] outline-none pb-safe',
                            className
                        )}
                    >
                        <div className="mx-auto mt-2.5 mb-1.5 h-1.5 w-11 shrink-0 rounded-full bg-[var(--atelier-border-strong)]" />
                        {(title || headerExtra) && (
                            <div className="flex items-center justify-between gap-2 px-4 py-2.5 border-b border-[var(--atelier-border)] shrink-0">
                                <div className="min-w-0">
                                    {title && (
                                        <VaulDrawer.Title className="text-sm font-semibold text-[var(--atelier-text)] truncate">
                                            {title}
                                        </VaulDrawer.Title>
                                    )}
                                    {description && (
                                        <VaulDrawer.Description className="text-xs text-[var(--atelier-text-muted)] truncate">
                                            {description}
                                        </VaulDrawer.Description>
                                    )}
                                </div>
                                <div className="flex items-center gap-1.5 shrink-0">
                                    {headerExtra}
                                    <button
                                        type="button"
                                        onClick={() => onOpenChange?.(false)}
                                        aria-label="Close drawer"
                                        className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]"
                                    >
                                        <X size={16} />
                                    </button>
                                </div>
                            </div>
                        )}
                        <div className="flex-1 overflow-y-auto custom-scrollbar p-4">{children}</div>
                    </VaulDrawer.Content>
                </VaulDrawer.Portal>
            </VaulDrawer.Root>
        );
    }

    return (
        <RadixDialog.Root open={open} onOpenChange={onOpenChange}>
            <RadixDialog.Portal>
                <RadixDialog.Overlay className="fixed inset-0 z-[70] bg-black/55 backdrop-blur-xs" />
                <RadixDialog.Content
                    className={clsx(
                        'atelier-glass-strong atelier-popover-motion fixed inset-y-0 z-[75] flex flex-col shadow-2xl outline-none',
                        side === 'left'
                            ? 'left-0 border-r border-[var(--atelier-border-strong)]'
                            : 'right-0 border-l border-[var(--atelier-border-strong)]',
                        widthClass,
                        className
                    )}
                >
                    <div className="flex items-start justify-between gap-3 px-5 py-4 border-b border-[var(--atelier-border)] shrink-0">
                        <div className="min-w-0">
                            {title && (
                                <RadixDialog.Title className="text-base font-semibold text-[var(--atelier-text)] truncate">
                                    {title}
                                </RadixDialog.Title>
                            )}
                            {description && (
                                <RadixDialog.Description className="mt-0.5 text-xs text-[var(--atelier-text-muted)]">
                                    {description}
                                </RadixDialog.Description>
                            )}
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                            {headerExtra}
                            <RadixDialog.Close asChild>
                                <button
                                    type="button"
                                    aria-label="Close drawer"
                                    className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] transition-colors cursor-pointer"
                                >
                                    <X size={16} />
                                </button>
                            </RadixDialog.Close>
                        </div>
                    </div>
                    <div className="flex-1 overflow-y-auto custom-scrollbar p-5">{children}</div>
                </RadixDialog.Content>
            </RadixDialog.Portal>
        </RadixDialog.Root>
    );
}

export default ResponsiveDrawer;
