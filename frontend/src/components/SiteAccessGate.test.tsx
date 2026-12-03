import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SiteAccessGate from './SiteAccessGate';
import { getSiteAccess, lockSite, unlockSite, SITE_ACCESS_EXPIRED_EVENT } from '../services/apiClient';

vi.mock('../services/apiClient', () => ({
  getSiteAccess: vi.fn(), lockSite: vi.fn(), unlockSite: vi.fn(),
  SITE_ACCESS_EXPIRED_EVENT: 'site-access-expired',
}));

function renderGate() {
  return render(<SiteAccessGate>{onLock => <div>Private workspace<button onClick={onLock}>Lock workspace</button></div>}</SiteAccessGate>);
}

describe('SiteAccessGate', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(getSiteAccess).mockResolvedValue({ required: true, configured: true, authenticated: false });
  });

  it('does not name a specific distribution center before sign-in', async () => {
    const { container } = renderGate();
    await screen.findByLabelText('Password');
    expect(screen.getByText('Logistics planning')).toBeVisible();
    expect(container).not.toHaveTextContent(/Salt Lake|SLC|52-DC|Denver|05-DC/);
  });

  it('does not mount the workspace before server-confirmed sign-in', async () => {
    renderGate();
    expect(screen.queryByText('Private workspace')).not.toBeInTheDocument();
    const input = await screen.findByLabelText('Password');
    expect(screen.getByRole('button', { name: 'Unlock workspace' })).toBeDisabled();
    fireEvent.change(input, { target: { value: 'test-pass' } });
    vi.mocked(unlockSite).mockResolvedValue();
    fireEvent.click(screen.getByRole('button', { name: 'Unlock workspace' }));
    expect(await screen.findByText('Private workspace')).toBeInTheDocument();
    expect(unlockSite).toHaveBeenCalledWith('test-pass');
  });

  it('shows a wrong-password response without granting access', async () => {
    renderGate();
    fireEvent.change(await screen.findByLabelText('Password'), { target: { value: 'wrong' } });
    vi.mocked(unlockSite).mockRejectedValue(new Error('Incorrect password.'));
    fireEvent.click(screen.getByRole('button', { name: 'Unlock workspace' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Incorrect password');
    expect(screen.queryByText('Private workspace')).not.toBeInTheDocument();
  });

  it('supports showing and hiding the password', async () => {
    renderGate();
    const input = await screen.findByLabelText('Password');
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }));
    expect(input).toHaveAttribute('type', 'text');
    fireEvent.click(screen.getByRole('button', { name: 'Hide password' }));
    expect(input).toHaveAttribute('type', 'password');
  });

  it('fails closed with retry when the access endpoint is unavailable', async () => {
    vi.mocked(getSiteAccess).mockRejectedValueOnce(new Error('offline'));
    renderGate();
    expect(await screen.findByRole('alert')).toHaveTextContent('Site access is unavailable');
    expect(screen.queryByText('Private workspace')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry access check' }));
    expect(await screen.findByLabelText('Password')).toBeInTheDocument();
  });

  it('unmounts private state when the server session expires', async () => {
    vi.mocked(getSiteAccess).mockResolvedValue({ required: true, configured: true, authenticated: true });
    renderGate();
    await screen.findByText('Private workspace');
    act(() => window.dispatchEvent(new Event(SITE_ACCESS_EXPIRED_EVENT)));
    expect(screen.queryByText('Private workspace')).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Your session ended');
  });

  it('locks only after server-side logout succeeds', async () => {
    vi.mocked(getSiteAccess).mockResolvedValue({ required: true, configured: true, authenticated: true });
    vi.mocked(lockSite).mockResolvedValue();
    renderGate();
    fireEvent.click(await screen.findByRole('button', { name: 'Lock workspace' }));
    await waitFor(() => expect(lockSite).toHaveBeenCalledOnce());
    expect(await screen.findByLabelText('Password')).toBeInTheDocument();
    expect(screen.queryByText('Private workspace')).not.toBeInTheDocument();
  });
});