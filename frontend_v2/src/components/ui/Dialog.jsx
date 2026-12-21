import { Dialog as RadixDialog } from 'radix-ui';
import { X } from 'lucide-react';
import clsx from 'clsx';

export const Dialog = RadixDialog.Root;
export const DialogTrigger = RadixDialog.Trigger;
export const DialogClose = RadixDialog.Close;

export function DialogContent({
    title,
    description,
    maxWidth = 'max-w-lg',
    className,
    children,
    hideClose = false,
}) {
    return (
        <RadixDialog.Portal>
            <RadixDialog.Overlay className="fixed inset-0 z-[70] bg-black/65 backdrop-blur-sm" />
            <RadixDialog.Content
                className={clsx(
                    'atelier-glass-strong atelier-popover-motion fixed left-1/2 top-1/2 z-[75] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2',
                    'rounded-2xl shadow-2xl overflow-hidden outline-none max-h-[90dvh] flex flex-col',
                    maxWidth,
                    className
                )}
            >
                {(title || !hideClose) && (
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
                        {!hideClose && (
                            <RadixDialog.Close asChild>
                                <button
                                    type="button"
                                    aria-label="Close dialog"
                                    className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] transition-colors cursor-pointer"
                                >
                                    <X size={16} />
                                </button>
                            </RadixDialog.Close>
                        )}
                    </div>
                )}
                <div className="flex-1 overflow-y-auto custom-scrollbar p-5">{children}</div>
            </RadixDialog.Content>
        </RadixDialog.Portal>
    );
}

export default Dialog;
