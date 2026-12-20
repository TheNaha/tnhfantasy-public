/**
 * Subtle per-world visual mood tokens for the "Atmospheric Interactive Novel" theme.
 *
 * Derives a refined accent hue and prose font pairing from a world's genre,
 * name, and description while keeping the dark translucent chrome cohesive
 * across the entire application.
 */

export const WORLD_MOODS = {
    desert_court: {
        id: 'desert_court',
        label: 'Desert & Court',
        accentHex: '#f59e0b',
        accentRgb: '245, 158, 11',
        proseFont: 'Georgia, "Iowan Old Style", "Palatino Linotype", serif',
    },
    cozy_slice: {
        id: 'cozy_slice',
        label: 'Cozy & Warm',
        accentHex: '#86efac',
        accentRgb: '134, 239, 172',
        proseFont: '"Iowan Old Style", Georgia, "Palatino Linotype", serif',
    },
    scifi_expedition: {
        id: 'scifi_expedition',
        label: 'Sci-Fi & Expedition',
        accentHex: '#22d3ee',
        accentRgb: '34, 211, 238',
        proseFont: 'Inter, ui-sans-serif, system-ui, -apple-system, sans-serif',
    },
    gothic_dark: {
        id: 'gothic_dark',
        label: 'Gothic & Dark',
        accentHex: '#fb7185',
        accentRgb: '251, 113, 133',
        proseFont: '"Palatino Linotype", Georgia, serif',
    },
    default_fantasy: {
        id: 'default_fantasy',
        label: 'Interactive Novel',
        accentHex: '#a5b4fc',
        accentRgb: '165, 180, 252',
        proseFont: 'Georgia, "Iowan Old Style", serif',
    },
};

const MOOD_RULES = [
    {
        id: 'scifi_expedition',
        cues: ['orbital', 'sci-fi', 'scifi', 'space', 'spire', 'tether', 'cyber', 'android', 'station', 'terminal', 'hull', 'starship', 'expedition', 'post-nemesis'],
    },
    {
        id: 'gothic_dark',
        cues: ['gothic', 'vampire', 'blood', 'horror', 'curse', 'dungeon', 'ruin', 'ember', 'assassin', 'eldritch', 'crypt', 'shadow'],
    },
    {
        id: 'desert_court',
        cues: ['desert', 'sultan', 'saffron', 'court', 'heist', 'intrigue', 'clockwork', 'brass', 'noir', 'merchant', 'lantern ward', 'guild', 'covenant'],
    },
    {
        id: 'cozy_slice',
        cues: ['cozy', 'romance', 'attic', 'conservatory', 'tea', 'bakery', 'campus', 'high school', 'college', 'apartment', 'blossom', 'rainy', 'rain season', 'slice of life', 'slice-of-life'],
    },
];

export function resolveWorldMood(world) {
    if (!world) {
        return buildMoodPayload(WORLD_MOODS.default_fantasy);
    }
    const blob = [
        world.genre,
        world.name,
        world.description,
        Array.isArray(world.tags) ? world.tags.join(' ') : '',
    ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase();

    for (const rule of MOOD_RULES) {
        if (rule.cues.some((cue) => blob.includes(cue))) {
            return buildMoodPayload(WORLD_MOODS[rule.id]);
        }
    }
    return buildMoodPayload(WORLD_MOODS.default_fantasy);
}

function buildMoodPayload(mood) {
    return {
        ...mood,
        cssVars: {
            '--world-accent': mood.accentHex,
            '--world-accent-rgb': mood.accentRgb,
            '--world-accent-soft': `rgba(${mood.accentRgb}, 0.14)`,
            '--world-accent-border': `rgba(${mood.accentRgb}, 0.32)`,
            '--world-accent-glow': `rgba(${mood.accentRgb}, 0.22)`,
            '--world-prose-font': mood.proseFont,
        },
    };
}
