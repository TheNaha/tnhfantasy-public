import { BookOpen, Contact, Mic, Wand2, Database, Cpu } from 'lucide-react';

/**
 * Canonical navigation definitions.
 *
 * World-scoped entities (Characters, Locations, Lorebooks, Scenarios,
 * Relationships, Timelines) live inside each World's World Hub (`/worlds/:id`).
 * EXPERT_TOOLS holds only the genuinely cross-world / global utilities.
 */
export const EXPERT_TOOLS = [
    { to: '/world-architect', label: 'Import Card / Architect', icon: Wand2, description: 'Turn SillyTavern cards, stories/PDFs, or crossovers into living worlds', color: 'text-emerald-300' },
    { to: '/personas', label: 'Personas', icon: Contact, description: 'Who you are across worlds — sets {{user}}', color: 'text-sky-300' },
    { to: '/voices', label: 'Voices', icon: Mic, description: 'Narration and TTS voices', color: 'text-pink-300' },
    { to: '/world-vault', label: 'World Vault', icon: Database, description: 'Search across every world, cast, lorebook, and story', color: 'text-cyan-300' },
    { to: '/llm-studio', label: 'LLM Studio', icon: Cpu, description: 'Models, agents, and the roleplay pipeline', color: 'text-violet-300' },
    { to: '/story', label: 'Legacy Stories', icon: BookOpen, description: 'Open or upgrade standalone stories into Unified Chronicles', color: 'text-amber-300' },
];
