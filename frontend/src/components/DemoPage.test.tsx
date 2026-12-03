import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { fleetDemo } from '../demo/script';
import DemoPage from './DemoPage';

describe('DemoPage', () => {
  it('lists the chapters and starts with the chosen speed and mode', () => {
    const onStart = vi.fn();
    render(<DemoPage script={fleetDemo} onStart={onStart} />);

    for (const chapter of fleetDemo.chapters) expect(screen.getByText(chapter.title)).toBeVisible();
    expect(screen.getByText(/#demo\/autostart/)).toBeVisible();

    fireEvent.click(screen.getByRole('radio', { name: '1.5×' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Use recorded results/ }));
    fireEvent.click(screen.getByRole('button', { name: /Start demo/ }));

    expect(onStart).toHaveBeenCalledWith({ speed: 1.5, mode: 'recorded' });
  });
});
