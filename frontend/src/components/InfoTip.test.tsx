import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import InfoTip from './InfoTip';

function renderTip() {
  render(
    <div>
      <InfoTip label="How commodity mixing works" title="Commodity mixing">
        <p>Explains the loading rule.</p>
      </InfoTip>
      <button type="button">Elsewhere</button>
    </div>,
  );
  return {
    trigger: screen.getByRole('button', { name: 'How commodity mixing works' }),
    panel: screen.getByRole('tooltip', { hidden: true }),
  };
}

describe('InfoTip', () => {
  afterEach(() => vi.useRealTimers());

  it('stays hidden until asked and describes its trigger', () => {
    const { trigger, panel } = renderTip();

    expect(panel).not.toBeVisible();
    expect(trigger).toHaveAttribute('aria-describedby', panel.id);
    expect(trigger).toHaveAccessibleDescription(/Commodity mixing\s*Explains the loading rule\./);
  });

  it('opens on keyboard focus and closes on blur or Escape', () => {
    const { trigger, panel } = renderTip();

    fireEvent.focus(trigger);
    expect(panel).toBeVisible();
    expect(screen.getByText('Commodity mixing')).toBeVisible();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(panel).not.toBeVisible();

    fireEvent.focus(trigger);
    expect(panel).toBeVisible();
    fireEvent.blur(trigger);
    expect(panel).not.toBeVisible();
  });

  it('opens on hover and closes shortly after the pointer leaves', () => {
    vi.useFakeTimers();
    const { trigger, panel } = renderTip();
    const root = trigger.parentElement as HTMLElement;

    fireEvent.mouseEnter(root);
    expect(panel).toBeVisible();

    fireEvent.mouseLeave(root);
    expect(panel).toBeVisible();
    act(() => { vi.advanceTimersByTime(200); });
    expect(panel).not.toBeVisible();
  });

  it('pins open on click and closes on a second click or an outside press', () => {
    const { trigger, panel } = renderTip();

    fireEvent.click(trigger);
    expect(panel).toBeVisible();
    fireEvent.click(trigger);
    expect(panel).not.toBeVisible();

    fireEvent.click(trigger);
    expect(panel).toBeVisible();
    fireEvent.pointerDown(panel);
    expect(panel).toBeVisible();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Elsewhere' }));
    expect(panel).not.toBeVisible();
  });

  it('portals to the body and flips above the trigger when there is no room below', () => {
    const { trigger, panel } = renderTip();
    expect(panel.parentElement).toBe(document.body);
    Object.defineProperty(panel, 'offsetWidth', { configurable: true, value: 300 });
    Object.defineProperty(panel, 'offsetHeight', { configurable: true, value: 300 });
    const rectAt = (top: number, right: number) => () => ({
      top, bottom: top + 28, left: right - 28, right, width: 28, height: 28, x: right - 28, y: top, toJSON: () => ({}),
    }) as DOMRect;

    // jsdom viewport is 1024 x 768.
    trigger.getBoundingClientRect = rectAt(700, 428);
    fireEvent.focus(trigger);
    expect(panel).toBeVisible();
    expect(panel).toHaveAttribute('data-side', 'top');
    expect(panel.style.top).toBe('392px');
    expect(panel.style.left).toBe('134px');
    fireEvent.blur(trigger);

    trigger.getBoundingClientRect = rectAt(100, 100);
    fireEvent.focus(trigger);
    expect(panel).toHaveAttribute('data-side', 'bottom');
    expect(panel.style.top).toBe('136px');
    expect(panel.style.left).toBe('8px');
  });
});
