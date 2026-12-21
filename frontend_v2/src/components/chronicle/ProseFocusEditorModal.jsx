import { useEffect, useState } from 'react';
import { useEditor, EditorContent } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import {
    Bold, Italic, Quote, Undo2, Redo2, Save, Loader2, History,
    RefreshCw, Expand, AlignLeft, RotateCcw
} from 'lucide-react';
import toast from 'react-hot-toast';
import { ResponsiveDrawer } from '../ui/Drawer';
import { chronicleApi } from '../../api/chronicleApi';
import { awaitJobText } from '../../hooks/useLLMJobResult';

function plainTextToHtml(text) {
    const safe = String(text || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
    const paras = safe.split(/\n{2,}/).filter((p) => p.trim().length > 0);
    if (paras.length === 0) return '<p></p>';
    return paras.map((p) => `<p>${p.replace(/\n/g, '<br />')}</p>`).join('');
}

function htmlToPlainText(editor) {
    if (!editor) return '';
    return editor.getText({ blockSeparator: '\n\n' }).trim();
}

export default function ProseFocusEditorModal({
    open,
    onOpenChange,
    message,
    chatId,
    onSaved,
}) {
    const [saving, setSaving] = useState(false);
    const [aiBusy, setAiBusy] = useState(null);
    const [showRevisions, setShowRevisions] = useState(false);
    const [restoringIdx, setRestoringIdx] = useState(null);

    const meta = message?.message_metadata || {};
    const revisions = Array.isArray(meta.revisions) ? meta.revisions : [];

    const editor = useEditor({
        extensions: [StarterKit],
        content: plainTextToHtml(message?.content || ''),
        editorProps: {
            attributes: {
                class:
                    'font-serif text-base leading-[1.85] text-[var(--atelier-text)] focus:outline-none min-h-[260px] prose prose-invert max-w-none',
            },
        },
    });

    useEffect(() => {
        if (open && editor && message) {
            editor.commands.setContent(plainTextToHtml(message.content || ''), false);
            setShowRevisions(false);
        }
    }, [open, message, editor]);

    const handleSave = async () => {
        if (!chatId || !message?.id || !editor || saving) return;
        const text = htmlToPlainText(editor);
        if (!text) {
            toast.error('Passage cannot be empty');
            return;
        }
        setSaving(true);
        try {
            const updated = await chronicleApi.updateProse(chatId, message.id, {
                content: text,
                note: 'focus-edit',
            });
            onSaved?.(updated);
            toast.success('Prose saved (prior version archived in revisions)');
            onOpenChange?.(false);
        } catch (err) {
            toast.error(err?.message || 'Failed to save prose');
        } finally {
            setSaving(false);
        }
    };

    const handleAiRefine = async (action) => {
        if (!chatId || !message?.id || !editor || aiBusy) return;
        setAiBusy(action);
        const toastId = toast.loading(`Running AI ${action}…`);
        try {
            // Save current editor buffer first if changed
            const currentText = htmlToPlainText(editor);
            if (currentText && currentText !== (message.content || '').trim()) {
                await chronicleApi.updateProse(chatId, message.id, { content: currentText, note: 'pre-ai' });
            }
            const res = await chronicleApi.runProseAction(chatId, message.id, { action });
            if (!res?.job_id) throw new Error('No LLM job returned');
            const refined = await awaitJobText(res.job_id);
            if (!refined || !refined.trim()) throw new Error('Empty AI result');
            editor.commands.setContent(plainTextToHtml(refined.trim()), false);
            toast.success(`Applied ${action} — review and click Save`, { id: toastId });
        } catch (err) {
            toast.error(err?.message || `Failed to ${action}`, { id: toastId });
        } finally {
            setAiBusy(null);
        }
    };

    const handleRestore = async (idx) => {
        if (!chatId || !message?.id || restoringIdx !== null) return;
        setRestoringIdx(idx);
        try {
            const updated = await chronicleApi.restoreProseRevision(chatId, message.id, idx);
            if (editor) {
                editor.commands.setContent(plainTextToHtml(updated.content || ''), false);
            }
            onSaved?.(updated);
            toast.success(`Restored revision #${idx + 1}`);
        } catch (err) {
            toast.error(err?.message || 'Failed to restore revision');
        } finally {
            setRestoringIdx(null);
        }
    };

    return (
        <ResponsiveDrawer
            open={open}
            onOpenChange={onOpenChange}
            title={meta.is_cutaway ? 'Focus Editor · Cutaway Passage' : 'Focus Editor · Prose Passage'}
            description="Distraction-free TipTap prose editor with automatic revision history."
            widthClass="w-[640px] max-w-[94vw]"
            headerExtra={
                <button
                    type="button"
                    disabled={saving}
                    onClick={handleSave}
                    className="no-touch-padding h-8 px-3 rounded-xl bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] text-xs font-semibold inline-flex items-center gap-1.5 hover:brightness-110 disabled:opacity-50 cursor-pointer"
                >
                    {saving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
                    <span>Save</span>
                </button>
            }
        >
            <div className="space-y-4">
                {/* Compact TipTap & AI Toolbar */}
                <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-[var(--atelier-border)]">
                    <div className="flex items-center gap-1">
                        <button
                            type="button"
                            onClick={() => editor?.chain().focus().toggleBold().run()}
                            aria-label="Bold"
                            className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] cursor-pointer"
                        >
                            <Bold size={14} />
                        </button>
                        <button
                            type="button"
                            onClick={() => editor?.chain().focus().toggleItalic().run()}
                            aria-label="Italic"
                            className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] cursor-pointer"
                        >
                            <Italic size={14} />
                        </button>
                        <button
                            type="button"
                            onClick={() => editor?.chain().focus().toggleBlockquote().run()}
                            aria-label="Blockquote"
                            className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] cursor-pointer"
                        >
                            <Quote size={14} />
                        </button>
                        <div className="w-px h-4 bg-[var(--atelier-border)] mx-1" />
                        <button
                            type="button"
                            onClick={() => editor?.chain().focus().undo().run()}
                            aria-label="Undo"
                            className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] cursor-pointer"
                        >
                            <Undo2 size={14} />
                        </button>
                        <button
                            type="button"
                            onClick={() => editor?.chain().focus().redo().run()}
                            aria-label="Redo"
                            className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] cursor-pointer"
                        >
                            <Redo2 size={14} />
                        </button>
                    </div>

                    <div className="flex items-center gap-1">
                        <button
                            type="button"
                            disabled={Boolean(aiBusy)}
                            onClick={() => handleAiRefine('rewrite')}
                            className="no-touch-padding h-7 px-2 rounded-lg text-2xs font-medium bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1 disabled:opacity-45 cursor-pointer"
                        >
                            {aiBusy === 'rewrite' ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />}
                            Rewrite
                        </button>
                        <button
                            type="button"
                            disabled={Boolean(aiBusy)}
                            onClick={() => handleAiRefine('expand')}
                            className="no-touch-padding h-7 px-2 rounded-lg text-2xs font-medium bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1 disabled:opacity-45 cursor-pointer"
                        >
                            {aiBusy === 'expand' ? <Loader2 size={11} className="animate-spin" /> : <Expand size={11} />}
                            Expand
                        </button>
                        <button
                            type="button"
                            disabled={Boolean(aiBusy)}
                            onClick={() => handleAiRefine('summarize')}
                            className="no-touch-padding h-7 px-2 rounded-lg text-2xs font-medium bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1 disabled:opacity-45 cursor-pointer"
                        >
                            {aiBusy === 'summarize' ? <Loader2 size={11} className="animate-spin" /> : <AlignLeft size={11} />}
                            Summarize
                        </button>
                        {revisions.length > 0 && (
                            <button
                                type="button"
                                onClick={() => setShowRevisions((v) => !v)}
                                className="no-touch-padding h-7 px-2 rounded-lg text-2xs font-medium bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] inline-flex items-center gap-1 cursor-pointer"
                            >
                                <History size={11} />
                                {revisions.length}
                            </button>
                        )}
                    </div>
                </div>

                {/* Revision History Panel */}
                {showRevisions && revisions.length > 0 && (
                    <div className="rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-3 space-y-2 max-h-48 overflow-y-auto custom-scrollbar">
                        <div className="text-2xs font-semibold uppercase tracking-[0.14em] text-[var(--atelier-text-muted)]">
                            Saved Revisions
                        </div>
                        {[...revisions].reverse().map((rev, rIdx) => {
                            const origIdx = revisions.length - 1 - rIdx;
                            return (
                                <div
                                    key={`${origIdx}-${rev.saved_at || ''}`}
                                    className="flex items-start justify-between gap-2 rounded-lg bg-[var(--atelier-surface)] border border-[var(--atelier-border)] p-2.5"
                                >
                                    <div className="min-w-0 flex-1">
                                        <div className="text-2xs text-[var(--atelier-text-muted)]">
                                            Rev #{origIdx + 1} · {rev.note || 'edit'}
                                        </div>
                                        <p className="text-xs text-[var(--atelier-text-secondary)] line-clamp-2 mt-0.5 font-serif">
                                            {rev.content}
                                        </p>
                                    </div>
                                    <button
                                        type="button"
                                        disabled={restoringIdx !== null}
                                        onClick={() => handleRestore(origIdx)}
                                        className="no-touch-padding shrink-0 h-7 px-2 rounded-lg text-2xs font-medium bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] inline-flex items-center gap-1 cursor-pointer"
                                    >
                                        {restoringIdx === origIdx ? <Loader2 size={11} className="animate-spin" /> : <RotateCcw size={11} />}
                                        Restore
                                    </button>
                                </div>
                            );
                        })}
                    </div>
                )}

                {/* TipTap Canvas */}
                <div className="rounded-2xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-4 sm:p-5">
                    <EditorContent editor={editor} />
                </div>
            </div>
        </ResponsiveDrawer>
    );
}
