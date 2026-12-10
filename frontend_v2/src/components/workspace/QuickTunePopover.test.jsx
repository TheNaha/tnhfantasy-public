import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import QuickTunePopover from './QuickTunePopover';

describe('QuickTunePopover', () => {
    it('opens popover, updates temperature & tension, and switches chat director mode', () => {
        const onUpdate = vi.fn();
        const onUpdateTension = vi.fn();
        const onOpenFullSettings = vi.fn();

        render(
            <QuickTunePopover
                mode="chat"
                temperature={0.8}
                maxOutputTokens={1024}
                tension={2}
                directorEnabled={true}
                directorMode="steered"
                maxAutonomousTurns={2}
                onUpdate={onUpdate}
                onUpdateTension={onUpdateTension}
                onOpenFullSettings={onOpenFullSettings}
            />
        );

        fireEvent.click(screen.getByRole('button', { name: /quick tune/i }));
        expect(screen.getByText('Live Stage Tuning')).toBeInTheDocument();

        // Click Wild director mode
        fireEvent.click(screen.getByRole('button', { name: /wild/i }));
        expect(onUpdate).toHaveBeenCalledWith({ director_enabled: true, director_mode: 'wild' });

        // Click tension segment 4
        fireEvent.click(screen.getByRole('button', { name: /tension 4/i }));
        expect(onUpdateTension).toHaveBeenCalledWith(4);

        // Click "All AI, Model & Gate Settings"
        fireEvent.click(screen.getByRole('button', { name: /all ai, model & gate settings/i }));
        expect(onOpenFullSettings).toHaveBeenCalledTimes(1);
    });

    it('renders story POV and word goal chips in story mode', () => {
        const onUpdate = vi.fn();

        render(
            <QuickTunePopover
                mode="story"
                temperature={0.75}
                maxOutputTokens={1536}
                tension={3}
                pov="third"
                wordCountGoal={1000}
                onUpdate={onUpdate}
                onUpdateTension={vi.fn()}
            />
        );

        fireEvent.click(screen.getByRole('button', { name: /quick tune/i }));

        fireEvent.click(screen.getByRole('button', { name: '1st Person' }));
        expect(onUpdate).toHaveBeenCalledWith({ pov: 'first' });

        fireEvent.click(screen.getByRole('button', { name: '2000' }));
        expect(onUpdate).toHaveBeenCalledWith({ word_count_goal: 2000 });
    });
});
