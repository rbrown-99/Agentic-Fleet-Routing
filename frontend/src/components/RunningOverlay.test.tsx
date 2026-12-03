import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import RunningOverlay from './RunningOverlay';

const SLC = { label: 'Salt Lake City', dc_code: '52-DC' };
const DENVER = { label: 'Denver', dc_code: '05-DC' };

describe('RunningOverlay', () => {
  afterEach(() => vi.useRealTimers());
  it('shows the dock departure progress scene and current pipeline step', () => {
    const { container } = render(<RunningOverlay dc={SLC} />);

    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(screen.getByRole('progressbar', { name: 'Dispatch plan progress' })).not.toHaveAttribute('aria-valuenow');
    expect(screen.getByRole('heading', { name: 'Parsing your workbooks' })).toBeVisible();
    expect(screen.getByText('Salt Lake City / 52-DC')).toBeVisible();
    const scene = container.querySelector('.run-overlay-scene');
    expect(scene).toHaveAttribute('data-state', 'parked');
    expect(scene).toHaveAttribute('aria-hidden', 'true');
    expect(scene).not.toContainElement(screen.getByRole('progressbar', { name: 'Dispatch plan progress' }));
    expect(container.querySelector('.run-overlay-dock-sign')).toHaveTextContent('DISTRIBUTION CENTER');
    expect(container.querySelector('.run-overlay-truck')).toBeInTheDocument();
    expect(scene).not.toHaveTextContent(/SLC|Salt Lake|LOGISTICS/);
    expect(container.querySelectorAll('.run-overlay-wheel')).toHaveLength(5);
    expect(container.querySelector('.run-overlay-dock-shelter')).toBeInTheDocument();
    expect(container.querySelector('.run-overlay-dock-light')).toBeInTheDocument();
    expect(container.querySelector('.run-overlay-dock-number')).toHaveTextContent('DOCK 08');
    expect(container.querySelectorAll('.run-overlay-step')).toHaveLength(3);
  });

  it('names the DC being planned in the heading but keeps the scene art generic', () => {
    const { container } = render(<RunningOverlay dc={DENVER} />);
    expect(screen.getByText('Denver / 05-DC')).toBeVisible();
    expect(container.querySelector('.run-overlay-dock-sign')).toHaveTextContent('DISTRIBUTION CENTER');
    expect(container.querySelector('.run-overlay-scene')).not.toHaveTextContent(/Denver|05-DC|LOGISTICS/i);
    expect(container).not.toHaveTextContent(/SLC|Salt Lake/);
  });

  it('stays DC-neutral when no DC is known', () => {
    const { container } = render(<RunningOverlay />);
    expect(screen.getByText('Distribution center')).toBeVisible();
    expect(container).not.toHaveTextContent(/SLC|Salt Lake|Denver/);
  });

  it('does not invent completion or advance stages when a run is slow', () => {
    vi.useFakeTimers();
    const { rerender, container } = render(<RunningOverlay progress={{ status: 'running', stage: 'solving', elapsedSeconds: 1 }} />);
    act(() => vi.advanceTimersByTime(120_000));
    expect(screen.getByRole('heading', { name: 'Building your dispatch plan' })).toBeVisible();
    expect(screen.queryByText(/% complete/)).not.toBeInTheDocument();
    expect(container.querySelectorAll('.run-overlay-step-done')).toHaveLength(1);
    expect(container.querySelector('.run-overlay-scene')).toHaveAttribute('data-state', 'departing');
    expect(screen.getByText('In progress')).toBeVisible();
    rerender(<RunningOverlay progress={{ status: 'done', stage: 'done', elapsedSeconds: 120 }} />);
    expect(screen.getByRole('heading', { name: 'Plan returned' })).toBeVisible();
    expect(container.querySelectorAll('.run-overlay-step-done')).toHaveLength(2);
    expect(screen.getByText('Complete')).toBeVisible();
  });
});