import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import FastModeToggle from './FastModeToggle';

describe('FastModeToggle', () => {
    it('renders unchecked by default and reports changes', () => {
        const setFastMode = vi.fn();
        render(<FastModeToggle fastMode={false} setFastMode={setFastMode} />);
        const box = screen.getByRole('checkbox');
        expect(box).not.toBeChecked();
        expect(screen.getByText('Fast mode')).toBeTruthy();
        fireEvent.click(box);
        expect(setFastMode).toHaveBeenCalledWith(true);
    });

    it('renders checked when fast mode is on', () => {
        render(<FastModeToggle fastMode setFastMode={vi.fn()} />);
        expect(screen.getByRole('checkbox')).toBeChecked();
    });
});
