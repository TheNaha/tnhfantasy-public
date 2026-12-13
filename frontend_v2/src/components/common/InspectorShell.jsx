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
        <div className="flex items-center gap-1 border-b border-white/5 px-2 pt-2" role="tablist" aria-label={title}>
            {tabs.map(({ id, label, icon: Icon }) => (
                <button
                    key={id}
                    type="button"
                    role="tab"
                    aria-selected={activeTab === id}
                    onClick={() => onTabChange?.(id)}
                    className={clsx(
                        'inline-flex items-center gap-1.5 rounded-t-lg px-3 py-2 text-xs font-semibold transition-colors',
                        activeTab === id
                            ? 'bg-white/10 text-cyan-200'
                            : 'text-gray-400 hover:bg-white/5 hover:text-gray-200',
                    )}
                >
                    {Icon && <Icon size={13} aria-hidden="true" />}
                    {label}
                </button>
            ))}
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
                    'relative flex flex-col overflow-hidden bg-gray-900',
                    // Mobile: bottom sheet.
                    'fixed inset-x-0 bottom-0 z-40 max-h-[78vh] rounded-t-3xl border-t border-white/10 shadow-2xl',
                    // Desktop: in-flow rail (resizable when onWidthChange is provided).
                    onWidthChange
                        ? 'lg:static lg:z-auto lg:max-h-none lg:w-[var(--inspector-w)] lg:shrink-0 lg:rounded-none lg:border-l lg:border-t-0 lg:border-white/5 lg:bg-gray-900/70'
                        : 'lg:static lg:z-auto lg:max-h-none lg:w-[360px] lg:shrink-0 lg:rounded-none lg:border-l lg:border-t-0 lg:border-white/5 lg:bg-gray-900/70',
                )}
            >
                {onWidthChange && (
                    <div
                        role="separator"
                        aria-orientation="vertical"
                        aria-label={`Resize ${title}`}
                        title="Drag to resize panel"
                        onMouseDown={handleResizeMouseDown}
                        className="hidden lg:block absolute left-0 top-0 bottom-0 w-1.5 cursor-col-resize z-20 hover:bg-cyan-400/40 active:bg-cyan-400/70 transition-colors"
                    />
                )}
                <div className="flex h-12 shrink-0 items-center justify-between border-b border-white/5 bg-gray-900/60 px-4 backdrop-blur-md lg:h-14">
                    <h3 className="flex items-center gap-2 text-sm font-semibold text-gray-200">{title}</h3>
                    <div className="flex items-center gap-1">
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label={`Close ${title}`}
                            title={`Close ${title}`}
                            className="rounded-xl p-1.5 text-gray-400 hover:bg-white/10 hover:text-white transition-colors"
                        >
                            <X size={16} />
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
