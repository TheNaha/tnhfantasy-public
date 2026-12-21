import React from 'react';
import clsx from 'clsx';
import { X } from 'lucide-react';

/**
 * One inspector surface for the chat/story workspaces.
 *
 * Desktop (`lg`+): an in-flow right rail beside the transcript — never an
 * overlay, so nothing can cover the conversation or another dialog.
 * Mobile: a bottom sheet over a dimmed backdrop (`z-40` tier).
 *
 * This replaces the previous arrangement where the context column, the
 * timeline overlay panel, and the mobile tab-switcher competed for the
 * same pixels with three different positioning strategies (and the
 * overlaps that came with them).
 *
 * Props:
 *   open        — rail visible on desktop / sheet open on mobile
 *   onClose     — close (mobile X/backdrop; desktop collapse button)
 *   tabs        — [{id, label, icon?}]
 *   activeTab   — current tab id
 *   onTabChange — (id) => void
 *   title       — rail header title
 *   children    — { [tabId]: ReactNode } bodies, or a single node for
 *                 single-tab use (renders without a tab bar)
 */
export default function InspectorShell({ open, onClose, tabs = [], activeTab, onTabChange, title = 'Inspector', width = 360, onWidthChange, children }) {
    if (!open) return null;

    const handleResizeMouseDown = (e) => {
        if (!onWidthChange) return;
        e.preventDefault();
        const startX = e.clientX;
        const startW = width;
        const onMove = (ev) => {
            const next = Math.max(280, Math.min(580, startW + (startX - ev.clientX)));
            onWidthChange(next);
        };
        const onUp = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onUp);
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
    };

    const isMulti = tabs.length > 1 && children && typeof children === 'object' && !React.isValidElement(children);
    const body = isMulti ? children[activeTab] : children;

    const tabBar = tabs.length > 1 && (
        <div
            className="flex shrink-0 items-center border-b border-[var(--atelier-border)] bg-[var(--atelier-surface)] px-2"
            role="tablist"
            aria-label={title}
        >
            {tabs.map(({ id, label, icon: Icon }) => {
                const isActive = activeTab === id;
                return (
                    <button
                        key={id}
                        type="button"
                        role="tab"
                        aria-selected={isActive}
                        data-testid={`inspector-tab-${id}`}
                        onClick={() => onTabChange?.(id)}
                        className={clsx(
                            'no-touch-padding flex-1 inline-flex items-center justify-center gap-1.5 border-b-2 px-1 py-2.5 text-xs font-medium whitespace-nowrap transition-colors cursor-pointer',
                            isActive
                                ? 'border-[var(--atelier-accent)] text-[var(--atelier-text)]'
                                : 'border-transparent text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text-secondary)]',
                        )}
                    >
                        {Icon && <Icon size={13} className={isActive ? 'text-[var(--atelier-accent)] shrink-0' : 'shrink-0'} aria-hidden="true" />}
                        <span>{label}</span>
                    </button>
                );
            })}
        </div>
    );

    return (
        <>
            {/* Mobile sheet backdrop */}
            <button
                type="button"
                aria-label={`Close ${title}`}
                onClick={onClose}
                className="fixed inset-0 z-40 bg-black/60 lg:hidden"
            />
            <aside
                aria-label={title}
                data-testid="inspector-shell"
                style={onWidthChange ? { '--inspector-w': `${width}px` } : undefined}
                className={clsx(
                    'relative flex flex-col overflow-hidden bg-[var(--atelier-surface)]',
                    // Mobile: bottom sheet.
                    'fixed inset-x-0 bottom-0 z-40 max-h-[80vh] rounded-t-3xl border-t border-[var(--atelier-border)] shadow-2xl',
                    // Desktop: in-flow rail (resizable when onWidthChange is provided).
                    onWidthChange
                        ? 'lg:static lg:z-auto lg:max-h-none lg:w-[var(--inspector-w)] lg:shrink-0 lg:rounded-none lg:border-l lg:border-t-0 lg:border-[var(--atelier-border)]'
                        : 'lg:static lg:z-auto lg:max-h-none lg:w-[360px] lg:shrink-0 lg:rounded-none lg:border-l lg:border-t-0 lg:border-[var(--atelier-border)]',
                )}
            >
                {onWidthChange && (
                    <div
                        role="separator"
                        aria-orientation="vertical"
                        aria-label={`Resize ${title}`}
                        title="Drag to resize panel"
                        onMouseDown={handleResizeMouseDown}
                        className="hidden lg:block absolute left-0 top-0 bottom-0 w-1.5 cursor-col-resize z-20 hover:bg-[var(--atelier-accent)]/35 active:bg-[var(--atelier-accent)]/60 transition-colors"
                    />
                )}
                <div className="flex h-11 shrink-0 items-center justify-between border-b border-[var(--atelier-border)] bg-[var(--atelier-surface)] px-3.5 lg:h-12">
                    <h3 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.14em] text-[var(--atelier-text-secondary)]">{title}</h3>
                    <div className="flex items-center gap-1">
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label={`Close ${title}`}
                            title={`Close ${title}`}
                            className="no-touch-padding rounded-lg p-1.5 text-[var(--atelier-text-muted)] hover:bg-[var(--atelier-sunken)] hover:text-[var(--atelier-text)] transition-colors cursor-pointer"
                        >
                            <X size={15} />
                        </button>
                    </div>
                </div>
                {tabBar}
                <div className="min-h-0 flex-1 overflow-y-auto custom-scrollbar relative bg-gray-900/40">
                    {body}
                </div>
            </aside>
        </>
    );
}
