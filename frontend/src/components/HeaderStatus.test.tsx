import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import HeaderStatus from './HeaderStatus';

describe('HeaderStatus', () => {
  it('says Ready, and what comes next, once the server has answered', () => {
    render(<HeaderStatus connection="online" busy={false} />);
    const pill = screen.getByRole('status');
    expect(pill).toHaveClass('header-status--ready');
    expect(pill).toHaveTextContent('Ready to plan');
  });

  it('says it is connecting until the first answer, not Ready', () => {
    render(<HeaderStatus connection="checking" busy={false} />);
    expect(screen.getByRole('status')).toHaveClass('header-status--checking');
    expect(screen.getByRole('status')).toHaveTextContent('Connecting');
    expect(screen.queryByText('Ready')).not.toBeInTheDocument();
  });

  it('says Offline, and that the page keeps retrying, when the server does not answer', () => {
    render(<HeaderStatus connection="offline" busy={false} />);
    expect(screen.getByRole('status')).toHaveClass('header-status--offline');
    expect(screen.getByRole('status')).toHaveTextContent('Offline');
    expect(screen.getByRole('status')).toHaveTextContent('retrying');
  });

  it('says Optimizing while a plan is being built, even with a plan on screen', () => {
    render(<HeaderStatus connection="online" busy routes={20} />);
    expect(screen.getByRole('status')).toHaveClass('header-status--working');
    expect(screen.getByRole('status')).toHaveTextContent('Optimizing');
    expect(screen.queryByText(/routes/)).not.toBeInTheDocument();
  });

  it('counts the routes of the plan on screen, and keeps saying so if the server goes quiet', () => {
    render(<HeaderStatus connection="offline" busy={false} routes={20} />);
    expect(screen.getByRole('status')).toHaveClass('header-status--loaded');
    expect(screen.getByRole('status')).toHaveTextContent('20 routes loaded');
  });
});
