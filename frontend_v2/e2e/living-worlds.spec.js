import { test, expect } from '@playwright/test';
import { dismissOnboarding } from './fixtures.js';

const world = { id: 'glass', name: 'The Glass Signal', description: 'Two roommates, an unfinished chess game, and a promise by the river.',
    calendar: { hours_per_day: 20, minutes_per_hour: 50, phases: [{ name: 'Early', start_tick: 0 }, { name: 'Late', start_tick: 500 }] } };
const names = ['Mira', 'Kaoru', 'Megumi', 'Ouchi'];
const characters = names.map((name, i) => ({ name, id: name.toLowerCase(), world_id: world.id, presence_kind: 'person',
    description: i ? 'A regular at the riverside.' : 'A quiet pianist who collects chess sets.', location_id: i ? 'pier' : 'flat' }));
const locations = [{ id: 'flat', world_id: world.id, name: 'Apartment' }, { id: 'pier', world_id: world.id, name: 'Pier' }];
const persona = { id: 'lynn', name: 'Lynn', role: 'Roommate' };
const greeting = 'Home at last, Lynn. Mira turns the chessboard around. “Your move.”';
const source = { name: 'Mira', description: characters[0].description, first_mes: 'A stranger sits across from you at the café.', alternate_greetings: [greeting] };
const key = { id: 'key', name: 'Spare key', holder: 'persona', portable: true, condition: 'intact' };
const readiness = { ready: true, issues: [] };
const choices = [source.first_mes, greeting].map((first_mes, i) => ({ id: `opening-${i}`, is_primary: i === 0, title: i ? 'At home' : 'Strangers',
    selected: true, first_mes, location_ref: 'place:0', cast_refs: ['cast:0'], persona_ref: 'persona:0', start_day: 2, start_tick: i ? 73 : 0,
    start_phase: 'Early', initial_state_snapshot: { objects: i ? [key] : [], consequence_threads: [], npc_plans: [] } }));
const preview = { source_type: 'character_card', source_card: source, world, persona: { ...persona, ref: 'persona:0', create: true },
    characters: [{ ...characters[0], ref: 'cast:0', origin: 'card' }], secondary_npcs: [], locations: locations.map((p, i) => ({ ...p, ref: `place:${i}` })),
    scenarios: choices, location_connections: [{ from: 'Apartment', to: 'Pier', travel_ticks: 30 }],
    analysis_meta: { enrichment_report: { scale: 'intimate', tone: 'Quiet mystery' } }, readiness };

async function fixture(page) {
    const unexpected = [], writes = [];
    const runs = new Map();
    let played;
    const message = (run, content, kind, meta = {}) => {
        const row = { chat_id: run.chat_id, id: `${run.chat_id}-${run.messages.length}`, role: kind === 'prose' ? 'story' : 'char',
            kind, content, character_id: kind === 'char' ? 'mira' : null, message_metadata: meta, created_at: '2025-01-01T10:00:00Z' };
        run.messages.push(row);
        return row;
    };
    const enter = (id, tick) => {
        const run = { chat_id: id, timeline_id: `life-${id}`, name: id === 'home' ? 'At home' : 'After rewind', version: 0, tick,
            history: [], messages: [], holder: 'persona', rewound: false };
        runs.set(id, run);
        played = run;
        message(run, greeting, 'char');
        return run;
    };
    const stamp = (run, kind, summary, hidden = false) => {
        if (kind !== 'system') run.version += 1;
        const seq = run.history.length + 1;
        const item = { commit_id: `${run.timeline_id}-${seq}`, kind, day: 2, tick: run.tick, seq, summary,
            events: [{ id: `e-${seq}`, summary, kind: 'action' }], location: 'Apartment', hidden };
        run.history.unshift(item);
        played = run;
        return item;
    };
    const identity = run => ({ timeline_id: run.timeline_id, chat_id: run.chat_id, name: run.name, story_id: null, world_id: world.id });
    const clock = run => ({ day: 2, tick: run.tick, time_of_day: 'Early', location_id: 'flat', location: 'Apartment' });
    const chat = run => ({ ...identity(run), id: run.chat_id, character_id: 'mira', persona_name: 'Lynn', location_id: 'flat',
        story_location: 'Apartment', state_snapshot: { world_clock: clock(run) }, active_lorebook_ids: [], play_mode: 'live' });
    const scene = (run, director) => {
        const history = run.history.filter(h => director || !h.hidden);
        return { ...identity(run), play_version: run.version, world_revision: 0, latest_world_revision: 0, world_name: world.name,
            world_clock: clock(run), calendar: world.calendar, head_commit_id: run.history[0].commit_id,
            tip_commit_id: run.tip || run.history[0].commit_id, rewound: run.rewound, persona, location: locations[0], scenario: { id: 'opening-1', name: 'At home' },
            nearby: [{ id: 'pier', name: 'Pier', travel_ticks: 30, available: true }], present: [{ ...characters[0], character_id: 'mira', can_accompany: true }],
            objects: run.holder === 'persona' ? [key] : [], inventory: run.holder === 'persona' ? ['Spare key'] : [],
            threads: [{ id: 'club', summary: 'Return the chess clock by dusk.', status: 'active' }], relationships: [], bound_interfaces: [],
            recap: history[0].summary, history, oldest_seq: 1, has_older: false, ...(director ? { characters, locations, warnings: [], npc_plans: [] } : {}) };
    };
    await dismissOnboarding(page);
    await page.route('**/socket.io/**', route => route.abort());
    await page.routeWebSocket('**/socket.io/**', socket => socket.close());
    // Vite also serves /src/api/*.js. Mock only HTTP API endpoints.
    await page.route(url => url.pathname.startsWith('/api/'), async route => {
        const req = route.request();
        const url = new URL(req.url());
        const path = url.pathname.replace(/^\/api\/(v2\/)?/, '');
        const [, id, op] = path.split('/');
        const run = path.startsWith('timelines/') ? [...runs.values()].find(r => r.timeline_id === id) : runs.get(id);
        const director = url.searchParams.get('view') === 'director';
        const reply = (json, status = 200) => route.fulfill({ json, status });
        if (req.method() === 'GET') {
            if (path === 'worlds') return reply(played ? [{ ...world, resume: { ...identity(played), day: 2, tick: played.tick, phase: 'Early',
                persona_name: persona.name, location: 'Apartment', played_at: '2025-01-01T12:00:00Z' } }] : []);
            if (path === 'worlds/glass') return reply(world);
            if (path === 'worlds/glass/dashboard') return reply({ world, characters, locations, personas: [persona], scenarios: choices,
                available_timelines: [...runs.values()].map(r => ({ ...identity(r), id: r.timeline_id })),
                active_view: { ...identity(played), world_clock: clock(played), mode: 'timeline' }, lorebooks: [],
                chats: [...runs.values()].map(chat), stories: [], location_edges: [], character_edges: [], chronology_log: [] });
            if (path === 'worlds/glass/timelines') return reply([...runs.values()].map(r => ({ ...identity(r), id: r.timeline_id })));
            if (path === 'chats') return reply([...runs.values()].map(chat));
            if (path === 'characters') return reply(played ? characters : []);
            if (path === 'locations') return reply(played ? locations : []);
            if (path === 'personas') return reply(played ? [persona] : []);
            if (path.startsWith('chats/') && run) {
                if (!op) return reply(chat(run));
                if (op === 'messages') return reply(run.messages.filter(m => director || !m.message_metadata.is_cutaway));
                if (op === 'book') return reply({ title: world.name, chapters: [{ title: 'Home', chapter_number: 1, entries: run.messages.map(m => ({ ...m,
                    kind: m.message_metadata.is_cutaway ? 'cutaway' : 'prose', cutaway_location_label: 'Pier' })) }] });
                if (op === 'recap') return reply({ beat_count: 1, active_threads: [], latest_chapter: 'Home', recent_cutaways: [] });
                if (op === 'timeline') return reply({ ...scene(run, director), timeline: { id: run.timeline_id, name: run.name }, commits: [], forks: [] });
            }
            if (op === 'scene' && run) return reply(scene(run, director));
            if (path.includes('settings') || path.includes('config') || path.includes('health')) return reply({});
            return reply([]);
        }
        writes.push(path);
        if (req.method() === 'POST' && path === 'world-vault/onboarding/analyze-card') return reply(preview);
        if (req.method() === 'POST' && path === 'world-vault/onboarding/review-card') return reply(readiness);
        if (req.method() === 'POST' && path === 'world-vault/onboarding/commit') {
            const payload = req.postDataJSON();
            expect(payload.scenarios[1]).toMatchObject({ is_primary: true, start_tick: 73 });
            expect(payload.interactive_launch).toBe(true);
            const home = enter('home', 73);
            stamp(home, 'system', 'The chessboard is ready.');
            return reply(identity(home));
        }
        if (req.method() === 'POST' && run && ['act', 'pulse', 'rewind', 'prose'].includes(op)) {
            const data = req.postDataJSON();
            expect(data.play_version).toBe(run.version);
            if (op === 'act') {
                if (data.action === 'inspect') return reply({ ...identity(run), play_version: run.version, changed: false, result: 'Spare key is intact.' });
                expect(data).toMatchObject({ action: 'give', object_id: 'key', target_id: 'mira' });
                run.holder = 'character:mira';
                run.tick += 5;
                const summary = 'You give the spare key to Mira.';
                stamp(run, 'player_action', summary);
                message(run, summary, 'narrator');
                return reply({ ...identity(run), play_version: run.version, changed: true, result: summary });
            }
            if (op === 'pulse') {
                expect(data.minutes_elapsed).toBe(50);
                run.tick += data.minutes_elapsed;
                stamp(run, 'world_pulse', 'One hour passes.');
                return reply({ ...identity(run), changed: true, play_version: run.version, chronicle: 'One hour passes.' });
            }
            if (op === 'rewind') {
                const idx = run.history.findIndex(c => c.commit_id === data.commit_id);
                expect(idx).toBeGreaterThan(0);
                run.rewound = true;
                run.tip = run.history[0].commit_id;
                run.version++;
                run.history = run.history.slice(idx);
                run.tick = run.history[0].tick;
                run.messages = run.messages.filter(m => !m.message_metadata.is_cutaway);
                return reply({ ...identity(run), play_version: run.version });
            }
            if (data.is_cutaway && data.content.includes('gives the wafer')) return reply({ error: 'Revise this passage.', field: 'draft',
                code: 'WORLD_CONFLICT', details: { conflicts: [{ field: 'holder', reason: 'Kaoru holds the wafer.' }] } }, 409);
            if (data.is_cutaway) expect(data.elapsed_ticks).toBe(0);
            const active = run.rewound ? enter('new-path', run.tick) : run;
            if (!data.is_cutaway) active.tick += 15;
            const row = message(active, data.content, 'prose', { is_cutaway: data.is_cutaway, entry_mode: 'prose' });
            stamp(active, data.is_cutaway ? 'cutaway_beat' : 'prose_beat', data.content, data.is_cutaway);
            return reply({ ...identity(active), changed: true, message_id: row.id, play_version: active.version, is_cutaway: data.is_cutaway });
        }
        unexpected.push(`${req.method()} ${path}`);
        return reply({ error: 'Unexpected write' }, 405);
    });
    return { unexpected, writes };
}

for (const [width, height] of [[1365, 768], [390, 844]]) {
    test(`from a card to another path at ${width}`, async ({ page }, info) => {
        await page.setViewportSize({ width, height });
        const { unexpected, writes } = await fixture(page);
        const button = name => page.getByRole('button', { name, exact: true });
        const mode = name => page.getByRole('tab', { name, exact: true });
        const proof = async label => {
            await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
            await page.screenshot({ path: info.outputPath(`${label}-${width}.png`), animations: 'disabled' });
        };
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        await page.goto('/roleplay');
        await button('Import a card').click();
        await page.getByLabel('Upload SillyTavern cards').setInputFiles({ name: 'Mira.json', mimeType: 'application/json',
            buffer: Buffer.from(JSON.stringify({ spec: 'chara_card_v2', spec_version: '2.0', data: source })) });
        expect(writes).toEqual([]);
        await button('Build a playable world').click();
        await button('At home').click();
        await expect(page.locator('blockquote')).toContainText('Your move.');
        await button('Start here').click();
        await expect(button('Create & play')).toBeEnabled();
        await page.getByRole('heading', { name: 'World preview' }).scrollIntoViewIfNeeded();
        await proof('preview');
        expect(writes.filter(p => p.endsWith('/commit'))).toHaveLength(0);
        await button('Create & play').click();
        await expect(page).toHaveURL(/\/chat\/home$/);
        const strip = page.locator('header').filter({ has: button('Journal') });
        await expect(strip).toBeVisible({ timeout: 20000 });
        for (const text of ['01:23', 'Lynn', 'Apartment', 'With you', 'Mira']) await expect(strip).toContainText(text);
        await expect(page.getByTestId('inspector-shell')).toHaveCount(0);
        await expect(page.getByPlaceholder('Type a message...')).toBeInViewport();
        await proof('play');
        await mode('Act').focus();
        await page.keyboard.press('Enter');
        await button('Inspect Spare key').click();
        await expect(page.getByText('Spare key is intact.')).toBeVisible();
        await button('Give Spare key to Mira').click();
        await expect(page.getByText(/01:28/).first()).toBeVisible();
        await mode('Meanwhile').click();
        await page.getByLabel('Cutaway location').selectOption('pier');
        await button('Megumi').click();
        await button('Ouchi').click();
        const author = page.getByPlaceholder('Write a simultaneous cutaway');
        const impossible = 'Megumi gives the wafer to Ouchi.';
        await author.fill(impossible);
        await button('Add only').click();
        await expect(page.getByRole('alert')).toContainText('Kaoru holds the wafer.');
        await expect(author).toHaveValue(impossible);
        await button('Revise').click();
        await author.fill('Ouchi reads ORCHID-17 at the pier.');
        await button('Add only').click();
        await expect(author).toHaveValue('');
        await button('Book').click();
        await expect(page.getByTestId('chronicle-book-view')).toContainText('ORCHID-17');
        await page.getByTestId('chronicle-play-view-btn').click();
        await expect(page.getByText(/ORCHID-17/)).toHaveCount(0);
        await mode('Wait').click();
        await button('1 hour').click();
        await expect(page.getByText(/02:28/).first()).toBeVisible();
        const journal = button('Journal');
        await journal.focus();
        await page.keyboard.press('Enter');
        await expect(page.getByText('Rewind here').first()).toBeVisible();
        await page.keyboard.press('Escape');
        await expect(journal).toBeFocused();
        await journal.click();
        await page.getByText('Rewind here', { exact: true }).last().click();
        await button('Rewind').click();
        const drawer = page.getByTestId('world-ledger-drawer');
        await expect(drawer.getByRole('button', { name: 'Continue on a new path' })).toBeVisible();
        expect(writes.filter(p => p.endsWith('/rewind'))).toHaveLength(1);
        await page.keyboard.press('Escape');
        await expect(drawer).not.toBeVisible();
        await expect(button('Continue on a new path')).toBeVisible();
        await mode('Write').click();
        await page.getByPlaceholder('Write a passage').fill('Lynn opens the window.');
        await button('Add only').click();
        await expect(page).toHaveURL(/\/chat\/new-path$/);
        await expect(button('Back to World Hub')).toBeVisible();
        await button('Back to World Hub').click();
        await expect(page).toHaveURL(/\/worlds\/glass\?timeline=life-new-path/);
        const hub = page.getByRole('main', { name: `${world.name} Play` });
        await expect(hub.getByText('Lynn', { exact: true })).toBeVisible();
        await expect(hub.getByText('Apartment', { exact: true })).toBeVisible();
        await expect(hub.getByText('Mira', { exact: true })).toBeVisible();
        await expect(hub.getByText(/01:38/)).toBeVisible();
        await expect(hub.getByRole('region', { name: 'Last observable event' })).toContainText('Lynn opens the window.');
        await expect(page.getByText(/ORCHID-17/)).toHaveCount(0);
        await proof('hub');
        expect(unexpected).toEqual([]);
        expect(errors).toEqual([]);
        expect(writes.filter(x => x.endsWith('/commit'))).toHaveLength(1);
        expect(writes.filter(x => x.endsWith('/prose'))).toHaveLength(3);
    });
}
