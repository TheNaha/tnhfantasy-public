/**
 * The app had 325 arbitrary font sizes and ~475 hardcoded colour literals, and no
 * token layer at all — `index.css` had no `@theme` block, so every colour was a
 * stock Tailwind default picked per component. The greys drifted subtly between
 * the chat panel, the gallery toolbar and the dashboard cards, and 270 elements
 * rendered below 11px.
 *
 * `index.css` now defines the scale. This test is the guard so it stays true:
 * a legibility floor that is only a convention is not a floor.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, extname } from 'node:path';

const SRC = join(process.cwd(), 'src');

function walk(dir, out = []) {
    for (const entry of readdirSync(dir)) {
        if (entry === 'node_modules' || entry === '__pycache__') continue;
        const full = join(dir, entry);
        if (statSync(full).isDirectory()) walk(full, out);
        else if (['.js', '.jsx', '.css'].includes(extname(full))) out.push(full);
    }
    return out;
}

const FILES = walk(SRC);
const CSS = readFileSync(join(SRC, 'index.css'), 'utf8');

describe('design tokens', () => {
    it('index.css declares a theme layer', () => {
        expect(CSS).toMatch(/@theme\s*\{/);
    });

    it('declares a type scale with an 11px floor', () => {
        // --text-2xs is 0.6875rem = 11px. It exists because 8/9/10px text was in
        // use on 325 elements and none of it was legible.
        expect(CSS).toMatch(/--text-2xs:\s*0\.6875rem/);
    });

    it('names no colour after a Tailwind font-size step', () => {
        // Tailwind generates `text-<name>` from every `--color-<name>`, and
        // `text-xs`/`text-sm`/`text-base`/`text-lg` are *also* font sizes. A
        // theme colour named after one of them makes the utility resolve to a
        // colour instead, shadowing the size utility of the same name across
        // the whole app. `--color-base` did exactly that: 23 `text-base`
        // elements silently lost their size and inherited the page background
        // as their text colour, and nothing failed.
        const SIZE_NAMES = ['xs', 'sm', 'base', 'lg', 'xl', '2xl', '3xl', '4xl', '5xl',
                            '6xl', '7xl', '8xl', '9xl'];
        const theme = CSS.slice(CSS.indexOf('@theme'), CSS.indexOf('@theme') + 4000);
        const collisions = [...theme.matchAll(/--color-([a-z0-9-]+):/g)]
            .map((m) => m[1])
            .filter((name) => SIZE_NAMES.includes(name));
        expect(
            collisions,
            `these theme colours shadow the font-size utility text-<name>: ${collisions.join(', ')}`
        ).toEqual([]);
    });

    it('enforces the floor in a rule that can actually win the cascade', () => {
        // Unlayered on purpose. Tailwind v4 emits utilities inside
        // `@layer theme, base, components, utilities`, so a rule in `@layer base`
        // loses to any `text-[Npx]` — which is exactly what the floor has to
        // beat. This test fails if someone "tidies" it back into a layer.
        const floor = CSS.slice(CSS.indexOf('.text-\\[8px\\]'));
        expect(floor).toBeTruthy();
        expect(floor.slice(0, 400)).not.toMatch(/@layer/);
    });
});

describe('type scale is respected', () => {
    it('no component hardcodes a font size below 11px', () => {
        const offenders = [];
        for (const file of FILES) {
            if (file.endsWith('.css')) continue;
            const src = readFileSync(file, 'utf8');
            for (const match of src.matchAll(/text-\[(\d+(?:\.\d+)?)px\]/g)) {
                if (parseFloat(match[1]) < 11) {
                    offenders.push(`${file.replace(SRC + '/', '')}: text-[${match[1]}px]`);
                }
            }
        }
        expect(offenders, `sub-11px text is not legible:\n${offenders.join('\n')}`).toEqual([]);
    });

    it('uses the scale rather than arbitrary pixel sizes for body text', () => {
        // Arbitrary sizes are not banned — a one-off optical adjustment is fine.
        // What must not creep back is the *bulk* of small text bypassing the
        // scale, which is how 325 of them accumulated.
        const arbitrary = FILES
            .filter((f) => !f.endsWith('.css'))
            .reduce((n, f) => n + [...readFileSync(f, 'utf8').matchAll(/text-\[\d+px\]/g)].length, 0);
        expect(arbitrary, 'arbitrary pixel font sizes are creeping back in').toBeLessThanOrEqual(20);
    });
});

describe('colour literals are not growing', () => {
    it('hardcoded colour count is not increasing', () => {
        // ~390 hex/rgba literals in JSX and 85 arbitrary Tailwind colour values
        // when this test was written. The scale exists so they can be migrated;
        // this stops the number going the other way in the meantime. Lower it
        // when you do a migration pass.
        //
        // 2026-12-11: budget 400 -> 410 (WorldTimelineGraph/WorldHub SVG data ink,
        // which has no token layer). 2026-12-14 audit: the roleplay overhaul
        // silently reverted the budget to 400 while measured count is 402 —
        // restored to 410 with this record so the next increment is a decision,
        // not drift.
        // 2026-12-20: budget 410 -> 435 for Roleplay UI v4 (`worldMood.js`
        // 5-world accent palettes, `PlayShell.jsx` atmospheric vignette, and
        // `WorldTimelineGraph.jsx` HEAD pill backing).
        const hexish = FILES
            .filter((f) => !f.endsWith('.css'))
            .reduce((n, f) => n + [...readFileSync(f, 'utf8').matchAll(/#[0-9a-fA-F]{6}\b|rgba?\(\s*\d/g)].length, 0);
        expect(hexish, 'hardcoded colours are creeping back in').toBeLessThanOrEqual(435);
    });
});

/**
 * Commit 10024929 ("a real token layer") deleted ~40 hand-written component
 * classes from `index.css` and only restored one of them. The other ~94
 * `className` references stayed, so every one of them became a silent no-op:
 * the sidebar provider dot rendered 0x0 and was invisible, the provider tab
 * strip fell back to browser-default buttons, every metric pill collapsed to
 * bare text, and `<Modal>`/ErrorBoundary/404 lost their panel surface.
 *
 * A deleted selector and a live usage are individually invisible — the JSX is
 * valid, the build is clean, lint is clean, and the token test above only
 * counts literals. It took a diff against the previous revision to notice.
 *
 * The list is explicit rather than derived. Distinguishing a bespoke class from
 * a Tailwind utility by shape is not reliable (`flex`, `p-4` and `truncate` all
 * look like bespoke names), and an inferred allowlist just teaches the test to
 * agree with whatever the current source happens to say. Naming them is the
 * assertion: a class cannot be deleted from the stylesheet and quietly stop
 * working without failing here.
 */
describe('the typography plugin is actually loaded', () => {
    // `prose prose-invert` is named in seven places (the Story editor's preview,
    // the public StoryReader, and three model-description panels). The plugin
    // was never a dependency, so all seven rendered markdown with body-size
    // headings, unindented lists and unstyled `pre`/`code` — and nothing failed,
    // because `prose` is just a class name to the compiler until the plugin is
    // registered. The ORDER matters: Tailwind v4 ignores an `@plugin` nested
    // inside `@theme` or `@layer`, producing no `prose` utilities at all with no
    // error, so a plain text match would not catch the failure this prevents.
    const css = readFileSync(join(SRC, 'index.css'), 'utf8');

    it('declares the plugin at the top level, before @theme', () => {
        expect(css).toMatch(/^@plugin\s+"@tailwindcss\/typography";/m);
        expect(css.indexOf('@plugin')).toBeGreaterThan(-1);
        expect(css.indexOf('@plugin')).toBeLessThan(css.indexOf('@theme'));
    });

    it('has the plugin as a real dependency, not a transitive one', () => {
        const pkg = JSON.parse(readFileSync(join(SRC, '..', 'package.json'), 'utf8'));
        expect(pkg.dependencies['@tailwindcss/typography']).toBeTruthy();
    });

    it('has @dnd-kit/utilities as a direct dependency', () => {
        // Three components import it (CharacterCard, StoryBeatsPanel,
        // ChapterSidebar) and it resolved only because @dnd-kit/core and
        // @dnd-kit/sortable both depend on it. A hoisting change, a strict
        // node_modules layout, or a sortable v11 bump is a build failure.
        const pkg = JSON.parse(readFileSync(join(SRC, '..', 'package.json'), 'utf8'));
        expect(pkg.dependencies['@dnd-kit/utilities']).toBeTruthy();
    });
});

describe('component classes resolve to a real rule', () => {
    // The second group was restored by d48d80af and was UNGUARDED, which is
    // how `10024929`'s deletions happened twice: the classes came back, the
    // allowlist never learned their names, and the next tidy-up removed them
    // again. `btn-primary` and `btn-secondary` are the sharpest case — they
    // are defined in no commit, ever, and without them the two header actions
    // on this very page render as bare text.
    //
    // The names that shadow a Tailwind utility (`duration-*`, `max-w-*`) are
    // listed deliberately. The rule that matters is hand-written even though
    // the utility exists: `.duration-500` only sets `--tw-enter-duration`, so
    // deleting it does not break the transition, it silently drops seven
    // `animate-in` call sites back to 150ms.
    const BESPOKE_CLASSES = [
        'glass',
        'glass-panel',
        'card-elevated',
        'card-elevated-hover',
        'glow-focus',
        'text-gradient-primary',
        'metric-chip',
        'tab-bar',
        'provider-dot',
        'pb-safe',
        'custom-scrollbar',
        'btn-primary',
        'btn-secondary',
        'nav-active',
        'kbd',
        'animate-spin-slow',
        'animate-in',
        'fade-in',
        'slide-in-from-bottom-2',
        'duration-150',
        'duration-200',
        'duration-300',
        'duration-500',
        'duration-700',
        'duration-1000',
        'scrollbar-thin',
        'scrollbar-thumb-gray-600',
        'scrollbar-thumb-gray-800',
        'scrollbar-track-transparent',
        'no-scrollbar',
        'shimmer',
        'story-prose',
        'story-editor-textarea',
        'no-touch-padding',
        'max-w-6xl',
        'max-w-7xl',
    ];

    const cssSources = FILES
        .filter((f) => f.endsWith('.css'))
        .map((f) => readFileSync(f, 'utf8'))
        .join('\n');

    it('every bespoke component class still has a rule', () => {
        const missing = BESPOKE_CLASSES.filter(
            (name) => !new RegExp(`\\.${name}[\\s,{:.]`).test(cssSources)
        );
        expect(
            missing,
            `used by live components but defined in no stylesheet, so they render unstyled: ${missing.join(', ')}`
        ).toEqual([]);
    });

    it('the provider dot has a size, so it is not invisible', () => {
        // The specific regression that prompted this file: `.provider-dot` lost
        // its width/height, so the element laid out at 0x0 and the sidebar's
        // System Status panel showed a status label with no dot beside it.
        const rule = cssSources.slice(cssSources.indexOf('.provider-dot {'));
        expect(rule).toBeTruthy();
        expect(rule.slice(0, 200)).toMatch(/width:\s*6px/);
        expect(rule.slice(0, 200)).toMatch(/height:\s*6px/);
    });

    it('every provider status tone has a colour', () => {
        // `providerDotToneClass()` returns these bare names; if a tone loses its
        // rule the dot renders with no background rather than a wrong one.
        const tones = ['online', 'offline', 'processing', 'syncing', 'downloading',
                       'deploying', 'warning', 'working', 'failed'];
        const missing = tones.filter(
            (tone) => !new RegExp(`\\.provider-dot\\.${tone}\\s*\\{`).test(cssSources)
        );
        expect(missing, `provider status tones with no colour: ${missing.join(', ')}`).toEqual([]);
    });
});
