import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const hooks = vi.hoisted(() => ({
    scene: null,
    act: vi.fn(),
    travel: vi.fn(),
    forkHere: vi.fn(),
    introduce: vi.fn(),
    rewind: vi.fn(),
    confirm: vi.fn(),
}));

vi.mock('../../store/confirmationStore', () => ({ useConfirmation: () => ({ confirm: hooks.confirm }) }));
vi.mock('../../hooks/useTimeline', () => ({
    useScene: () => ({ data: hooks.scene, isLoading: false, isError: false, refetch: vi.fn() }),
    useAct: () => ({ mutateAsync: hooks.act }),
    useTravel: () => ({ mutateAsync: hooks.travel }),
    useForkHere: () => ({ mutateAsync: hooks.forkHere }),
    useRewindTimeline: () => ({ mutateAsync: hooks.rewind }),
    useIntroduce: () => ({ mutateAsync: hooks.introduce }),
}));

import WorldLedgerDrawer from './WorldLedgerDrawer';

const SCENE = {
    timeline_id: 'tl-1',
    world_id: 'world-1',
    chat_id: 'chat-1',
    head_commit_id: 'commit-3',
    play_version: 8,
    world_revision: 1,
    latest_world_revision: 1,
    calendar: {
        day_noun: 'Day',
        hours_per_day: 20,
        minutes_per_hour: 50,
        phases: [{ name: 'Dawn', start_tick: 0 }, { name: 'Evening', start_tick: 500 }],
    },
    world_clock: { day: 2, tick: 550, time_of_day: 'Evening', location_id: 'loc-harbor' },
    location: { id: 'loc-harbor', name: 'Harbor Square', sub_location: 'North arcade' },
    persona: { id: 'persona-1', name: 'Mira' },
    present: [{ id: 'present-1', character_id: 'char-lyra', name: 'Lyra', can_accompany: true }],
    nearby: [
        { id: 'loc-library', name: 'Old Library', travel_ticks: 60, available: true },
        { id: 'loc-closed', name: 'Closed Gate', travel_ticks: 20, available: false, reason: 'The gate is closed.' },
    ],
    objects: [
        { id: 'obj-passport', name: 'Passport', holder: 'persona', portable: true, condition: 'intact' },
        { id: 'obj-cup', name: 'Tea cup', holder: 'location:loc-harbor', portable: true, condition: 'damaged' },
        { id: 'obj-distant', name: 'Distant key', holder: 'location:loc-other', portable: true, condition: 'intact' },
    ],
    inventory: ['Passport', 'Untracked coin'],
    relationships: [{ id: 'rel-1', target_name: 'Lyra', status: 'A cautious friendship', affinity: 42 }],
    recap: 'The ferry is due before dusk.',
    threads: [{ id: 'thread-1', summary: 'A letter has not arrived.', status: 'active', cause_event_id: 'event-1' }],
    history: [{
        commit_id: 'commit-3', seq: 3, day: 2, tick: 550, location: 'Harbor Square',
        events: [
            { id: 'event-1', kind: 'action', day: 2, tick: 500, location_id: 'loc-harbor', summary: 'The ferryman left a note.' },
            { id: 'event-2', kind: 'deadline', day: 2, tick: 550, location_id: 'loc-harbor', summary: 'The ferry is still expected.', cause_event_id: 'event-1' },
        ],
    }],
};

function renderDrawer(props = {}) {
    return render(<WorldLedgerDrawer scene={SCENE} open={true} {...props} />);
}

describe('WorldLedgerDrawer', () => {
    beforeEach(() => {
        hooks.scene = SCENE;
        hooks.act.mockReset();
        hooks.travel.mockReset();
        hooks.forkHere.mockReset();
        hooks.introduce.mockReset();
        hooks.confirm.mockReset().mockResolvedValue(true);
        hooks.rewind.mockReset().mockResolvedValue({ timeline_id: 'tl-1', play_version: 9 });
        hooks.act.mockResolvedValue({ chat_id: 'chat-1', timeline_id: 'tl-1', events: [{ summary: 'You inspect the passport.' }] });
        hooks.travel.mockResolvedValue({ chat_id: 'chat-1', timeline_id: 'tl-1' });
        hooks.forkHere.mockResolvedValue({ chat_id: 'chat-next', timeline_id: 'tl-next' });
        hooks.introduce.mockResolvedValue({ chat_id: 'chat-1', timeline_id: 'tl-1' });
    });

    it('opens on the player journal with a confirmed day and place', () => {
        renderDrawer();
        const dialog = screen.getByRole('dialog', { name: 'Journal' });
        expect(dialog).toBeInTheDocument();
        expect(within(dialog.querySelector('header')).getByText('Day 2 · 11:00 · Evening')).toBeInTheDocument();
        expect(screen.getByText(/Harbor Square · North arcade/)).toBeInTheDocument();
        expect(screen.getByText('The ferry is due before dusk.')).toBeInTheDocument();
        expect(screen.getByRole('tab', { name: 'Journal' })).toHaveAttribute('aria-selected', 'true');
    });

    it('closes on Escape and restores focus to the opening control', async () => {
        function ControlledDrawer() {
            const [open, setOpen] = React.useState(false);
            return (
                <>
                    <button type="button" onClick={() => setOpen(true)}>Open Journal</button>
                    {open && <WorldLedgerDrawer scene={SCENE} open onClose={() => setOpen(false)} />}
                </>
            );
        }
        render(<ControlledDrawer />);
        const opener = screen.getByRole('button', { name: 'Open Journal' });
        opener.focus();
        fireEvent.click(opener);
        expect(screen.getByRole('button', { name: 'Close Journal' })).toHaveFocus();
        fireEvent.keyDown(window, { key: 'Escape' });
        await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Journal' })).not.toBeInTheDocument());
        expect(opener).toHaveFocus();
    });

    it('uses the scene projection instead of owner snapshots and links visible causes in history', () => {
        renderDrawer({ activeChat: { timeline_id: 'tl-1', state_snapshot: { consequence_threads: [{ summary: 'OWNER-ONLY FUTURE SECRET' }] } } });
        expect(screen.getByRole('link', { name: 'Why? The ferryman left a note.' })).toBeInTheDocument();
        expect(screen.queryByText('OWNER-ONLY FUTURE SECRET')).not.toBeInTheDocument();
    });

    it('offers only scene-projected reachable routes and sends a versioned travel', async () => {
        const onOwnerChange = vi.fn();
        renderDrawer({ initialTab: 'map', onOwnerChange });
        const route = screen.getByRole('button', { name: /Old Library.*1h 10m/i });
        expect(screen.getByRole('button', { name: 'Bring Lyra' })).toHaveAttribute('aria-pressed', 'true');
        expect(route).toBeEnabled();
        expect(screen.getByRole('button', { name: /Closed Gate.*The gate is closed/i })).toBeDisabled();
        fireEvent.click(route);
        expect(hooks.travel).toHaveBeenCalledWith({
            timelineId: 'tl-1',
            playVersion: 8,
            destination_location_id: 'loc-library',
            accompany_character_ids: ['char-lyra'],
        });
        await waitFor(() => expect(onOwnerChange).toHaveBeenCalledWith({ chat_id: 'chat-1', timeline_id: 'tl-1' }));
    });

    it('limits inventory actions to carried and local objects with contextual custody controls', async () => {
        const onOwnerChange = vi.fn();
        renderDrawer({ initialTab: 'you', onOwnerChange });
        expect(screen.getByText('Passport')).toBeInTheDocument();
        expect(screen.getByText('Tea cup')).toBeInTheDocument();
        expect(screen.getByText('Untracked coin')).toBeInTheDocument();
        expect(screen.queryByText('Distant key')).not.toBeInTheDocument();

        const cup = screen.getByText('Tea cup').closest('li');
        hooks.act.mockResolvedValue({ chat_id: 'chat-1', timeline_id: 'tl-1' });
        fireEvent.click(within(cup).getByRole('button', { name: 'Take' }));
        expect(hooks.act).toHaveBeenCalledWith({ timelineId: 'tl-1', playVersion: 8, action: 'take', object_id: 'obj-cup' });
        await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Took Tea cup.'));

        const passport = screen.getByText('Passport').closest('li');
        fireEvent.click(within(passport).getByRole('button', { name: 'Inspect' }));
        expect(hooks.act).toHaveBeenLastCalledWith({ timelineId: 'tl-1', playVersion: 8, action: 'inspect', object_id: 'obj-passport' });
        await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Inspected Passport.'));

        fireEvent.click(within(passport).getByRole('button', { name: 'Drop' }));
        expect(hooks.act).toHaveBeenLastCalledWith({ timelineId: 'tl-1', playVersion: 8, action: 'drop', object_id: 'obj-passport' });
        await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Dropped Passport.'));

        fireEvent.change(within(passport).getByRole('combobox', { name: 'Give Passport to' }), { target: { value: 'char-lyra' } });
        fireEvent.click(within(passport).getByRole('button', { name: 'Give' }));
        expect(hooks.act).toHaveBeenLastCalledWith({ timelineId: 'tl-1', playVersion: 8, action: 'give', object_id: 'obj-passport', target_id: 'char-lyra' });
        await waitFor(() => expect(onOwnerChange).toHaveBeenCalled());
    });

    it('introduces pending catalog changes only in Director at the observed version', async () => {
        hooks.scene = {
            ...SCENE,
            latest_world_revision: 2,
            revision_summary: { created: { location: 1 }, filled: 0 },
        };
        const onOwnerChange = vi.fn();
        renderDrawer({ scene: hooks.scene, initialTab: 'journal', view: 'director', onOwnerChange });
        expect(screen.getByText('New world details are ready')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Introduce here' }));
        expect(hooks.introduce).toHaveBeenCalledWith({ timelineId: 'tl-1', playVersion: 8, world_revision: 2 });
        await waitFor(() => expect(onOwnerChange).toHaveBeenCalledWith({ chat_id: 'chat-1', timeline_id: 'tl-1' }));
    });

    it('previews one rewind per turn and uses the returned version for a new path', async () => {
        const earlier = { commit_id: 'prior', day: 1, tick: 73, location: 'Café', summary: 'First meeting' };
        const onOwnerChange = vi.fn();
        renderDrawer({ scene: { ...SCENE, history: [...SCENE.history, earlier] }, onOwnerChange });
        expect(screen.getByText('Now')).toBeVisible();
        hooks.confirm.mockResolvedValueOnce(false);
        fireEvent.click(screen.getByRole('button', { name: 'Rewind here' }));
        expect(hooks.confirm).toHaveBeenCalledWith(expect.objectContaining({ message: expect.stringMatching(/Café.*Day 1.*01:23.*preserved/) }));
        expect(hooks.rewind).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Alternative path' }));
        await waitFor(() => expect(onOwnerChange).toHaveBeenCalledWith({ chat_id: 'chat-next', timeline_id: 'tl-next' }));
        expect(hooks.rewind).toHaveBeenCalledExactlyOnceWith({ timelineId: 'tl-1', playVersion: 8, commitId: 'prior' });
        expect(hooks.forkHere).toHaveBeenCalledExactlyOnceWith({ timelineId: 'tl-1', playVersion: 9 });
    });

    it('requires deliberate time-loop confirmation for persona carryover', async () => {
        const prior = { commit_id: 'prior', day: 1, tick: 0, location: 'Café', summary: 'Breakfast' };
        renderDrawer({ scene: { ...SCENE, history: [prior] } });
        fireEvent.click(screen.getByRole('button', { name: 'Time loop' }));
        await waitFor(() => expect(hooks.rewind).toHaveBeenCalledWith({ timelineId: 'tl-1', playVersion: 8, commitId: 'prior', mode: 'time_loop' }));
        expect(hooks.forkHere).not.toHaveBeenCalled();
    });

    it('exposes known relationships and forks a rewound chat without losing its future', async () => {
        hooks.scene = { ...SCENE, rewound: true };
        const onOwnerChange = vi.fn();
        renderDrawer({ scene: hooks.scene, initialTab: 'relationships', onOwnerChange });
        expect(screen.getByText('A cautious friendship')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Continue on a new path' }));
        expect(hooks.forkHere).toHaveBeenCalledWith({ timelineId: 'tl-1', playVersion: 8 });
        await waitFor(() => expect(onOwnerChange).toHaveBeenCalledWith({ chat_id: 'chat-next', timeline_id: 'tl-next' }));
    });
});
