import { useEffect, useRef, useState } from 'react';
import { Wand2, BookOpen, Sparkles, Loader2, ScanEye } from 'lucide-react';
import toast from 'react-hot-toast';
import { useGeneratorStore } from '../../store/generatorStore';
import { magicPrompt } from '../../api/promptsApi';
import PromptLibrary from './PromptLibrary';
import InterrogateModal from './InterrogateModal';

export default function PromptPanel({ onInterrogateClick }) {
    const prompt = useGeneratorStore((state) => state.prompt);
    const setPrompt = useGeneratorStore((state) => state.setPrompt);
    const negativePrompt = useGeneratorStore((state) => state.negativePrompt);
    const setNegativePrompt = useGeneratorStore((state) => state.setNegativePrompt);
    const [showPromptLibrary, setShowPromptLibrary] = useState(false);
    const [showInterrogate, setShowInterrogate] = useState(false);
    const [isMagicLoading, setIsMagicLoading] = useState(false);

    const promptRef = useRef(null);
    const negPromptRef = useRef(null);

    const handleMagicPrompt = async () => {
        if (!prompt.trim()) return;
        setIsMagicLoading(true);
        try {
            const data = await magicPrompt(prompt);
            if (data?.enriched_prompt) {
                setPrompt(data.enriched_prompt);
                toast.success('Prompt enriched!', { icon: '✨' });
            }
        } catch {
            toast.error('Failed to enrich prompt');
        } finally {
            setIsMagicLoading(false);
        }
    };

    // Auto-resize textareas
    useEffect(() => {
        if (promptRef.current) {
            promptRef.current.style.height = 'auto';
            promptRef.current.style.height = promptRef.current.scrollHeight + 'px';
        }
    }, [prompt]);

    useEffect(() => {
        if (negPromptRef.current) {
            negPromptRef.current.style.height = 'auto';
            negPromptRef.current.style.height = negPromptRef.current.scrollHeight + 'px';
        }
    }, [negativePrompt]);

    const handleSelectPromptFromLibrary = (selected) => {
        setPrompt(selected.text);
        if (selected.negative) {
            setNegativePrompt(selected.negative);
        }
    };

    return (
        <div className="atelier-surface p-4 sm:p-5 rounded-2xl shadow-lg space-y-3.5">
            <div className="flex flex-wrap justify-between items-center gap-2">
                <h3 className="font-display text-base font-semibold flex items-center gap-2 text-[var(--atelier-text)]">
                    <Wand2 size={17} className="text-[var(--atelier-accent)]" />
                    Prompt Studio
                </h3>
                <div className="flex items-center gap-1.5">
                    <button
                        onClick={onInterrogateClick || (() => setShowInterrogate(true))}
                        className="no-touch-padding h-8 px-2.5 bg-[var(--atelier-sunken)] hover:border-[var(--atelier-border-strong)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] border border-[var(--atelier-border)] text-xs rounded-xl flex items-center gap-1.5 transition-colors cursor-pointer"
                        aria-label="Interrogate Image"
                        type="button"
                        title="Extract prompt and tags from an image"
                    >
                        <ScanEye size={14} className="text-[var(--atelier-success)]" aria-hidden="true" />
                        <span className="hidden sm:inline font-medium">Interrogate</span>
                    </button>
                    <button
                        onClick={handleMagicPrompt}
                        disabled={isMagicLoading || !prompt.trim()}
                        className="no-touch-padding h-8 px-2.5 bg-[var(--atelier-sunken)] hover:border-[var(--atelier-border-strong)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] border border-[var(--atelier-border)] text-xs rounded-xl flex items-center gap-1.5 transition-colors disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer"
                        aria-label="Magic Prompt"
                        type="button"
                    >
                        {isMagicLoading ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} className="text-[var(--atelier-accent)]" aria-hidden="true" />}
                        <span className="hidden sm:inline font-medium">Magic</span>
                    </button>
                    <button
                        onClick={() => setShowPromptLibrary(true)}
                        className="no-touch-padding h-8 px-2.5 bg-[var(--atelier-accent-soft)] hover:brightness-110 text-[var(--atelier-accent)] border border-[color-mix(in_oklch,var(--atelier-accent)_30%,transparent)] text-xs rounded-xl flex items-center gap-1.5 transition-all cursor-pointer"
                        aria-label="Open prompt library"
                        type="button"
                    >
                        <BookOpen size={14} aria-hidden="true" />
                        <span className="font-medium">Library</span>
                    </button>
                </div>
            </div>
            
            <div className="space-y-1.5 group">
                <label className="block text-2xs font-semibold text-[var(--atelier-text-muted)] uppercase tracking-[0.14em] px-0.5">Positive Prompt</label>
                <textarea
                    ref={promptRef}
                    className="w-full bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl p-3 sm:p-3.5 text-sm text-[var(--atelier-text)] min-h-[4.5rem] lg:min-h-[7.5rem] focus:ring-2 focus:ring-[var(--atelier-accent-soft)] focus:border-[var(--atelier-accent)] outline-none resize-y overflow-hidden transition-colors glow-focus placeholder:text-[var(--atelier-text-muted)]"
                    value={prompt}
                    onChange={(e) => setPrompt(e.target.value)}
                    placeholder="Describe the scene, lighting, composition, and mood…"
                />
            </div>
            
            <div className="space-y-1.5 group">
                <label className="block text-2xs font-semibold text-[var(--atelier-text-muted)] uppercase tracking-[0.14em] px-0.5">Negative Prompt</label>
                <textarea
                    ref={negPromptRef}
                    className="w-full bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl p-3 text-sm text-[var(--atelier-text)] min-h-[3rem] lg:min-h-[4.5rem] focus:ring-2 focus:ring-[var(--atelier-accent-soft)] focus:border-[var(--atelier-accent)] outline-none resize-y overflow-hidden transition-colors glow-focus placeholder:text-[var(--atelier-text-muted)]"
                    value={negativePrompt}
                    onChange={(e) => setNegativePrompt(e.target.value)}
                    placeholder="Artifacts or elements to exclude…"
                />
            </div>
            
            <PromptLibrary
                isOpen={showPromptLibrary}
                onClose={() => setShowPromptLibrary(false)}
                onSelectPrompt={handleSelectPromptFromLibrary}
            />

            <InterrogateModal
                isOpen={showInterrogate}
                onClose={() => setShowInterrogate(false)}
            />
        </div>
    );
}
