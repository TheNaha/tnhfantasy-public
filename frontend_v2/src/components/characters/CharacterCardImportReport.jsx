import { AlertTriangle, CheckCircle2, FileWarning, Info, X } from 'lucide-react';
import ModalOverlay from '../common/ModalOverlay';

function formatBadge(format, spec, specVersion) {
    const parts = [];
    if (format) parts.push(format.toUpperCase());
    if (spec) parts.push(spec);
    if (specVersion) parts.push(`v${specVersion}`);
    return parts.join(' · ') || 'Card';
}

function DetailList({ title, icon: Icon, entries, tone, testId }) {
    if (!entries.length) return null;
    const toneClass = {
        amber: 'border-amber-500/30 bg-amber-500/5 text-amber-200',
        emerald: 'border-emerald-500/30 bg-emerald-500/5 text-emerald-200',
    }[tone] || 'border-white/10 bg-white/5 text-gray-200';

    return (
        <section className={`rounded-xl border p-3 ${toneClass}`} data-testid={testId}>
            <h4 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider">
                <Icon size={13} aria-hidden="true" />
                {title}
            </h4>
            <ul className="mt-2 space-y-1 text-xs">
                {entries.map((entry) => (
                    <li key={entry.id}>
                        <span className="font-medium">{entry.label}</span>
                        {entry.detail && <span className="opacity-75"> — {entry.detail}</span>}
                    </li>
                ))}
            </ul>
        </section>
    );
}

/**
 * Post-import report.
 *
 * Shows what the backend managed to read from the card: detected spec,
 * compatibility warnings, fields that could not be carried over, and
 * extension metadata that was preserved in the character's card metadata.
 */
export default function CharacterCardImportReport({
    character,
    compatibility,
    filename,
    onClose,
    onEdit,
    onChat,
    onEnrich,
}) {
    if (!character && !compatibility?.hasReport) return null;

    const name = character?.name || 'Character';
    const lost = compatibility?.lost || [];
    const preserved = compatibility?.preserved || [];
    const warnings = compatibility?.warnings || [];
    const inert = compatibility?.inert || [];
    // "Lossy" covers two different things and they are NOT the same:
    //   - LOST: the card carried it and this app DROPPED it. The data is gone.
    //   - INERT: the card carried it, it is preserved and will be written
    //     back on export, but nothing here ACTS on it — so the character
    //     behaves differently than it would in SillyTavern.
    // The old report had no `inert` bucket, so a card whose behaviour
    // differed still reported "Fully compatible".
    const lossy = lost.length > 0 || warnings.length > 0;
    const behavesDifferently = inert.length > 0;

    return (
        <ModalOverlay
            onClose={onClose}
            className="z-[95] bg-black/80 backdrop-blur-sm"
        >
            <div
                role="dialog"
                aria-modal="true"
                aria-labelledby="card-import-report-title"
                data-testid="card-import-report"
                className="w-full max-w-xl bg-gray-900 rounded-2xl border border-white/10 shadow-2xl overflow-hidden"
                onClick={(e) => e.stopPropagation()}
            >
                <div className="flex items-start justify-between gap-3 px-5 py-4 border-b border-white/5">
                    <div className="min-w-0">
                        <p className="text-xs font-semibold uppercase tracking-[0.2em] text-cyan-300">
                            Card imported
                        </p>
                        <h2 id="card-import-report-title" className="mt-1 text-lg font-bold text-gray-100">
                            {name}
                        </h2>
                        <p className="mt-0.5 truncate text-xs text-gray-500">
                            {filename ? `${filename} · ` : ''}
                            {formatBadge(compatibility?.format, compatibility?.spec, compatibility?.specVersion)}
                        </p>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        aria-label="Close import report"
                        className="p-2 text-gray-500 hover:text-white rounded-lg hover:bg-white/5 transition-colors"
                    >
                        <X size={18} />
                    </button>
                </div>

                <div className="px-5 py-4 space-y-3 max-h-[55vh] overflow-y-auto custom-scrollbar">
                    {compatibility?.hasReport ? (
                        <div
                            className={`flex items-start gap-2 rounded-xl border p-3 text-xs ${
                                lossy
                                    ? 'border-amber-500/30 bg-amber-500/5 text-amber-200'
                                    : behavesDifferently
                                    ? 'border-sky-500/30 bg-sky-500/5 text-sky-200'
                                    : 'border-emerald-500/30 bg-emerald-500/5 text-emerald-200'
                            }`}
                            data-testid="card-import-status"
                        >
                            {lossy ? (
                                <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                            ) : behavesDifferently ? (
                                <Info size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                            ) : (
                                <CheckCircle2 size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                            )}
                            <span>
                                {lossy
                                    ? 'Imported with warnings. Some card data could not be carried over.'
                                    : behavesDifferently
                                    ? 'Imported. Some card features are preserved but are not executed here, so this character may behave differently than it does in SillyTavern.'
                                    : 'Fully compatible. All reported card data was imported and is in use.'}
                            </span>
                        </div>
                    ) : (
                        <div
                            className="flex items-start gap-2 rounded-xl border border-white/10 bg-white/5 p-3 text-xs text-gray-400"
                            data-testid="card-import-status"
                        >
                            <Info size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                            <span>
                                The backend did not report compatibility details for this card. Imported fields are
                                shown in the character editor.
                            </span>
                        </div>
                    )}

                    {compatibility?.looksLikeWorld && (
                        <div
                            className="rounded-xl border border-cyan-500/30 bg-cyan-500/5 p-3 text-xs text-cyan-200"
                            data-testid="card-import-world-hint"
                        >
                            <p className="font-semibold">This looks like a world, not a character</p>
                            <p className="mt-1 leading-4 text-cyan-300/90">
                                The description is a world bible. As a character it will be re-read every turn as one
                                persona. World Architect can turn the same text into a World with locations, a
                                lorebook and a starting cast instead.
                            </p>
                        </div>
                    )}
                    <DetailList
                        title="Warnings"
                        icon={FileWarning}
                        entries={warnings}
                        tone="amber"
                        testId="card-import-warnings"
                    />
                    <DetailList
                        title="Not imported"
                        icon={AlertTriangle}
                        entries={lost}
                        tone="amber"
                        testId="card-import-lost"
                    />
                    <DetailList
                        title="Preserved, but not used here"
                        icon={Info}
                        entries={inert}
                        tone="amber"
                        testId="card-import-inert"
                    />
                    <DetailList
                        title="Preserved card metadata"
                        icon={CheckCircle2}
                        entries={preserved}
                        tone="emerald"
                        testId="card-import-preserved"
                    />

                    {compatibility?.lorebookConverted && (
                        <p className="text-xs text-gray-400" data-testid="card-import-lorebook">
                            Embedded character book was converted into a lorebook entity.
                        </p>
                    )}
                    {compatibility?.unknownExtensionsPreserved === false && (
                        <p className="text-xs text-amber-300" data-testid="card-import-extensions-lost">
                            Unrecognized extension data could not be preserved.
                        </p>
                    )}
                </div>

                <div className="flex flex-wrap gap-2 px-5 py-4 border-t border-white/5">

                    {onEdit && (
                        <button
                            type="button"
                            onClick={() => onEdit(character)}
                            className="btn-primary flex items-center gap-2"
                        >
                            Review character
                        </button>
                    )}
                    {onChat && (
                        <button
                            type="button"
                            onClick={() => onChat(character)}
                            className="btn-secondary flex items-center gap-2"
                        >
                            Start chat
                        </button>
                    )}
                    {onEnrich && (
                        <button
                            type="button"
                            onClick={() => onEnrich(character)}
                            className={compatibility?.looksLikeWorld ? 'btn-primary flex items-center gap-2' : 'btn-secondary flex items-center gap-2'}
                            data-testid="card-import-enrich"
                        >
                            {compatibility?.looksLikeWorld ? 'Open in World Architect' : 'Enrich in World Architect'}
                        </button>
                    )}
                    <button
                        type="button"
                        onClick={onClose}
                        className={`btn-secondary ${onEdit || onChat ? 'ml-auto' : ''}`}
                    >
                        Close
                    </button>
                </div>
            </div>
        </ModalOverlay>
    );
}
