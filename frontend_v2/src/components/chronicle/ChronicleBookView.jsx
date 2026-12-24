import { useMemo, useState } from 'react';
import clsx from 'clsx';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
    ArrowLeft, BookOpen, Check, Copy, Download, Globe, Loader2,
    Lock, MapPin, Printer, Sparkles, Clapperboard
} from 'lucide-react';
import toast from 'react-hot-toast';
import { chronicleApi } from '../../api/chronicleApi';
import { buildQueryKey, QUERY_KEYS } from '../../constants/queryKeys';
import { awaitJobText } from '../../hooks/useLLMJobResult';
import { assetUrl } from '../../utils/assetUrl';
import { copyToClipboard } from '../../utils/clipboard';
import { renderInlineMarkdown } from '../../utils/inlineMarkdown';

export function ChronicleBookRenderer({
    book,
    chatId = null,
    readOnly = false,
    onRefresh,
    onExitBookView,
}) {
    const [editionByChapter, setEditionByChapter] = useState({}); // dividerId -> 'live' | 'novelized'
    const [novelizingId, setNovelizingId] = useState(null);
    const [publishing, setPublishing] = useState(false);
    const [copiedLink, setCopiedLink] = useState(false);

    const chapters = useMemo(() => book?.chapters || [], [book?.chapters]);

    const handleNovelize = async (ch) => {
        if (!chatId || !ch.divider_id || novelizingId) return;
        setNovelizingId(ch.divider_id);
        const toastId = toast.loading(`Novelizing "${ch.title}" into literary prose…`);
        try {
            const res = await chronicleApi.novelizeChapter(chatId, ch.divider_id);
            if (!res?.job_id) throw new Error('No novelization job returned');
            const compiled = await awaitJobText(res.job_id);
            if (!compiled || !compiled.trim()) throw new Error('Empty novelization output');
            await chronicleApi.updateChapterDivider(chatId, ch.divider_id, {
                novelized_prose: compiled.trim(),
                novelized_source_hash: res.source_hash,
            });
            setEditionByChapter((prev) => ({ ...prev, [ch.divider_id]: 'novelized' }));
            onRefresh?.();
            toast.success(`"${ch.title}" novelized!`, { id: toastId });
        } catch (err) {
            toast.error(err?.message || 'Novelization failed', { id: toastId });
        } finally {
            setNovelizingId(null);
        }
    };

    const handleDownloadMarkdown = () => {
        if (!book?.markdown) return;
        const blob = new Blob([book.markdown], { type: 'text/markdown;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `${(book.title || 'chronicle').replace(/[^a-z0-9-_]+/gi, '_')}.md`;
        a.click();
        URL.revokeObjectURL(url);
        toast.success('Exported Chronicle Markdown');
    };

    const handleTogglePublish = async () => {
        if (!chatId || publishing) return;
        setPublishing(true);
        try {
            if (book?.share_token) {
                await chronicleApi.unpublishChronicle(chatId);
                toast.success('Public reader link revoked');
            } else {
                const res = await chronicleApi.publishChronicle(chatId);
                const fullUrl = `${window.location.origin}${res.reader_path}`;
                await copyToClipboard(fullUrl);
                toast.success('Published! Public Book link copied to clipboard');
            }
            onRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Publish action failed');
        } finally {
            setPublishing(false);
        }
    };

    const handleCopyShareLink = async () => {
        if (!book?.share_token) return;
        const fullUrl = `${window.location.origin}/read/chronicle/${book.share_token}`;
        const ok = await copyToClipboard(fullUrl);
        if (ok) {
            setCopiedLink(true);
            toast.success('Reader link copied');
            setTimeout(() => setCopiedLink(false), 1800);
        }
    };

    return (
        <div
            data-testid="chronicle-book-view"
            className="flex-1 min-h-0 flex flex-col overflow-hidden atelier-canvas"
        >
            {/* Slim Book Toolbar */}
            <div className="no-print shrink-0 atelier-glass border-b border-[var(--atelier-border)] px-3 sm:px-4 py-2.5 flex items-center justify-between gap-2 z-10">
                <div className="flex items-center gap-2 sm:gap-2.5 flex-1 min-w-0">
                    {onExitBookView && (
                        <button
                            type="button"
                            onClick={onExitBookView}
                            className="no-touch-padding h-8 px-2.5 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-xs font-medium text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 cursor-pointer"
                        >
                            <ArrowLeft size={14} />
                            <span>Back to Play</span>
                        </button>
                    )}
                    <BookOpen size={15} className="text-[var(--atelier-accent)] shrink-0" />
                    <span className="font-display text-sm sm:text-base font-semibold text-[var(--atelier-text)] truncate">
                        {book?.title || 'Chronicle'}
                    </span>
                    <span className="hidden sm:inline text-2xs text-[var(--atelier-text-muted)] tabular-nums whitespace-nowrap shrink-0">
                        {chapters.length} {chapters.length === 1 ? 'chapter' : 'chapters'} · {(book?.total_words || 0).toLocaleString()} words
                    </span>
                </div>

                <div className="flex items-center gap-1.5 shrink-0">
                    {book?.markdown && (
                        <button
                            type="button"
                            onClick={handleDownloadMarkdown}
                            title="Export Markdown"
                            aria-label="Export Markdown"
                            className="no-touch-padding h-8 px-2.5 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-xs font-medium text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 cursor-pointer"
                        >
                            <Download size={13} />
                            <span className="hidden sm:inline">Markdown</span>
                        </button>
                    )}
                    {(chatId || book?.share_token) && (
                        <a
                            href={readOnly && book?.share_token ? chronicleApi.publicEpubUrl(book.share_token) : chronicleApi.epubUrl(chatId)}
                            title="Download EPUB ebook"
                            aria-label="Download EPUB ebook"
                            className="no-touch-padding h-8 px-2.5 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-xs font-medium text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 cursor-pointer"
                        >
                            <BookOpen size={13} />
                            <span className="hidden sm:inline">EPUB</span>
                        </a>
                    )}
                    <button
                        type="button"
                        onClick={() => window.print()}
                        title="Print / Save as PDF"
                        aria-label="Print Chronicle"
                        className="no-touch-padding h-8 w-8 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hidden sm:inline-flex items-center justify-center shrink-0 cursor-pointer"
                    >
                        <Printer size={13} />
                    </button>
                    {!readOnly && chatId && (
                        <>
                            {book?.share_token && (
                                <button
                                    type="button"
                                    onClick={handleCopyShareLink}
                                    className="no-touch-padding h-8 px-2.5 rounded-xl bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] text-xs font-medium inline-flex items-center gap-1.5 cursor-pointer"
                                >
                                    {copiedLink ? <Check size={13} /> : <Copy size={13} />}
                                    <span className="hidden sm:inline">Copy Link</span>
                                </button>
                            )}
                            <button
                                type="button"
                                disabled={publishing}
                                onClick={handleTogglePublish}
                                className="no-touch-padding h-8 px-2.5 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-xs font-medium text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1.5 disabled:opacity-50 cursor-pointer"
                            >
                                {publishing ? (
                                    <Loader2 size={13} className="animate-spin" />
                                ) : book?.share_token ? (
                                    <Lock size={13} />
                                ) : (
                                    <Globe size={13} className="text-[var(--atelier-accent)]" />
                                )}
                                <span>{book?.share_token ? 'Unpublish' : 'Publish'}</span>
                            </button>
                        </>
                    )}
                </div>
            </div>

            {/* Book Body */}
            <div className="flex-1 overflow-y-auto custom-scrollbar px-4 py-8 sm:px-8">
                <div className="max-w-3xl mx-auto space-y-12 pb-20">
                    {/* Title Page */}
                    <header className="text-center space-y-3 pb-8 border-b border-[var(--atelier-border)]">
                        {book?.world_name && (
                            <p className="text-2xs font-semibold uppercase tracking-[0.22em] text-[var(--atelier-accent)]">
                                {book.world_name}
                            </p>
                        )}
                        <h1 className="font-display text-3xl sm:text-4xl font-semibold tracking-tight text-[var(--atelier-text)]">
                            {book?.title || 'Untitled Chronicle'}
                        </h1>
                        <p className="text-xs text-[var(--atelier-text-muted)] tabular-nums">
                            {chapters.length} {chapters.length === 1 ? 'Chapter' : 'Chapters'} · {(book?.total_words || 0).toLocaleString()} words
                        </p>
                    </header>

                    {/* Chapters */}
                    {chapters.map((ch) => {
                        const key = ch.divider_id || `ch-${ch.chapter_number}`;
                        const mode = editionByChapter[ch.divider_id] || (ch.has_novelized ? 'novelized' : 'live');
                        const showNovelized = mode === 'novelized' && Boolean(ch.novelized_prose);

                        return (
                            <section key={key} id={`book-ch-${ch.chapter_number}`} className="space-y-6">
                                <div className="flex flex-wrap items-end justify-between gap-3 pb-3 border-b border-[var(--atelier-border)]">
                                    <div>
                                        <p className="text-2xs font-semibold uppercase tracking-[0.2em] text-[var(--atelier-text-muted)]">
                                            {!ch.divider_id && ch.title === 'Prologue' ? 'Opening' : `Chapter ${ch.chapter_number}`}
                                        </p>
                                        <h2 className="font-display text-2xl font-semibold text-[var(--atelier-text)] mt-0.5">
                                            {ch.title}
                                        </h2>
                                        {ch.subtitle && (
                                            <p className="text-xs italic text-[var(--atelier-text-secondary)] mt-1">
                                                {ch.subtitle}
                                            </p>
                                        )}
                                    </div>

                                    {!readOnly && ch.divider_id && (
                                        <div className="flex items-center gap-1.5">
                                            {ch.has_novelized && (
                                                <div className="inline-flex rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-0.5 text-2xs">
                                                    <button
                                                        type="button"
                                                        onClick={() => setEditionByChapter((p) => ({ ...p, [ch.divider_id]: 'live' }))}
                                                        className={`no-touch-padding px-2 py-1 rounded-md cursor-pointer ${!showNovelized ? 'bg-[var(--atelier-elevated)] text-[var(--atelier-text)] font-medium' : 'text-[var(--atelier-text-muted)]'}`}
                                                    >
                                                        Live
                                                    </button>
                                                    <button
                                                        type="button"
                                                        onClick={() => setEditionByChapter((p) => ({ ...p, [ch.divider_id]: 'novelized' }))}
                                                        className={`no-touch-padding px-2 py-1 rounded-md cursor-pointer ${showNovelized ? 'bg-[var(--atelier-elevated)] text-[var(--atelier-text)] font-medium' : 'text-[var(--atelier-text-muted)]'}`}
                                                    >
                                                        Novelized
                                                    </button>
                                                </div>
                                            )}
                                            <button
                                                type="button"
                                                disabled={novelizingId === ch.divider_id}
                                                onClick={() => handleNovelize(ch)}
                                                className="no-touch-padding h-7 px-2.5 rounded-lg bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] text-2xs font-medium inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
                                            >
                                                {novelizingId === ch.divider_id ? <Loader2 size={11} className="animate-spin" /> : <Sparkles size={11} />}
                                                <span>{ch.has_novelized ? 'Re-novelize' : 'Novelize'}</span>
                                            </button>
                                        </div>
                                    )}
                                </div>

                                {showNovelized && ch.cover_image_path && (
                                    <figure className="my-4">
                                        <img
                                            src={assetUrl(ch.cover_image_path)}
                                            alt={`${ch.title} illustration`}
                                            loading="lazy"
                                            className="w-full max-h-[380px] object-cover rounded-2xl border border-[var(--atelier-border)] shadow-xl"
                                        />
                                    </figure>
                                )}
                                {showNovelized ? (
                                    <div className="font-serif text-base sm:text-[17px] leading-[1.9] text-[var(--atelier-text)] space-y-4">
                                        {String(ch.novelized_prose).split(/\n{2,}/).map((p, i) => (
                                            <p key={i} className="whitespace-pre-wrap">{renderInlineMarkdown(p.trim())}</p>
                                        ))}
                                    </div>
                                ) : (
                                    <div className="space-y-5">
                                        {(ch.entries || []).map((entry) => {
                                            if (entry.kind === 'image' && entry.image_path) {
                                                return (
                                                    <figure key={entry.id} className="my-6">
                                                        <img
                                                            src={assetUrl(entry.image_path)}
                                                            alt={entry.content || 'Scene illustration'}
                                                            loading="lazy"
                                                            className="w-full max-h-[520px] object-cover rounded-2xl border border-[var(--atelier-border)] shadow-xl"
                                                        />
                                                        {entry.content && (
                                                            <figcaption className="mt-2 text-center text-xs italic text-[var(--atelier-text-muted)]">
                                                                {entry.content}
                                                            </figcaption>
                                                        )}
                                                    </figure>
                                                );
                                            }
                                            if (entry.kind === 'cutaway') {
                                                return (
                                                    <div key={entry.id} className="my-6 py-4 px-5 rounded-2xl atelier-surface space-y-3">
                                                        <div className="flex items-center justify-center gap-2 text-2xs uppercase tracking-[0.18em] text-[var(--atelier-warning)]">
                                                            <Clapperboard size={11} />
                                                            <span>Meanwhile</span>
                                                            {entry.cutaway_location_label && (
                                                                <span className="inline-flex items-center gap-1">
                                                                    · <MapPin size={10} /> {entry.cutaway_location_label}
                                                                </span>
                                                            )}
                                                        </div>
                                                        <div className="font-serif text-base leading-[1.85] text-[var(--atelier-text)] space-y-3">
                                                            {String(entry.content || '').split(/\n{2,}/).map((p, i) => (
                                                                <p key={i}>{renderInlineMarkdown(p.trim())}</p>
                                                            ))}
                                                        </div>
                                                    </div>
                                                );
                                            }
                                            if (entry.kind === 'prose') {
                                                return (
                                                    <div key={entry.id} className="font-serif text-base sm:text-[17px] leading-[1.9] text-[var(--atelier-text)] space-y-3.5">
                                                        {String(entry.content || '').split(/\n{2,}/).map((p, i) => (
                                                            <p key={i}>{renderInlineMarkdown(p.trim())}</p>
                                                        ))}
                                                    </div>
                                                );
                                            }
                                            if (entry.kind === 'user_dialogue' || entry.kind === 'char_dialogue') {
                                                return (
                                                    <div key={entry.id} className="font-serif text-base leading-[1.85] text-[var(--atelier-text)] space-y-2.5">
                                                        <span className="font-sans text-xs font-semibold uppercase tracking-[0.12em] text-[var(--atelier-accent)] mr-2">
                                                            {entry.speaker}
                                                        </span>
                                                        {String(entry.content || '').split(/\n{2,}/).map((p, i) => (
                                                            <span key={i} className={clsx('whitespace-pre-wrap', i > 0 && 'block')}>
                                                                {renderInlineMarkdown(p.trim())}
                                                            </span>
                                                        ))}
                                                    </div>
                                                );
                                            }
                                            if (entry.kind === 'narration' || entry.kind === 'pulse') {
                                                return (
                                                    <p key={entry.id} className="font-serif text-sm italic leading-relaxed text-[var(--atelier-text-secondary)] pl-4 border-l border-[var(--atelier-border-strong)]">
                                                        {renderInlineMarkdown(entry.content)}
                                                    </p>
                                                );
                                            }
                                            return null;
                                        })}
                                    </div>
                                )}
                            </section>
                        );
                    })}
                </div>
            </div>
        </div>
    );
}

export default function ChronicleBookView({ chatId, onExitBookView }) {
    const queryClient = useQueryClient();
    const { data: book, isLoading, isError, refetch } = useQuery({
        queryKey: ['chronicle-book', chatId],
        queryFn: ({ signal }) => chronicleApi.getBook(chatId, { signal }),
        enabled: Boolean(chatId),
    });

    if (isLoading) {
        return (
            <div className="flex-1 flex items-center justify-center">
                <Loader2 size={28} className="animate-spin text-[var(--atelier-accent)]" />
            </div>
        );
    }

    if (isError || !book) {
        return (
            <div className="flex-1 flex flex-col items-center justify-center gap-3 p-6 text-center">
                <p className="text-sm text-[var(--atelier-text-secondary)]">Could not load Book View.</p>
                <button
                    type="button"
                    onClick={() => refetch()}
                    className="no-touch-padding h-8 px-3 rounded-xl bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] text-xs font-medium cursor-pointer"
                >
                    Retry
                </button>
            </div>
        );
    }

    return (
        <ChronicleBookRenderer
            book={book}
            chatId={chatId}
            onExitBookView={onExitBookView}
            onRefresh={() => {
                queryClient.invalidateQueries({ queryKey: ['chronicle-book', chatId], exact: true });
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, chatId), exact: true });
                refetch();
            }}
        />
    );
}
