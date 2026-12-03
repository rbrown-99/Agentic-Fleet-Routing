import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import MessageBody from './MessageBody';

describe('MessageBody', () => {
  it('renders labels followed by bullets as a paragraph and a list', () => {
    const { container } = render(
      <MessageBody content={'Lead sentence with `dc_profiles.py`.\n\n**Today**\n- SLC keeps relays\n- Denver runs sessions\n\n## Open\n1. Grouping\n2. Caps'} />,
    );
    const paragraphs = container.querySelectorAll('p.msg-para');
    expect(paragraphs[0].querySelector('code')?.textContent).toBe('dc_profiles.py');
    const group = container.querySelector('.msg-group');
    expect(group?.querySelector('p strong')?.textContent).toBe('Today');
    expect(Array.from(group?.querySelectorAll('ul li') ?? []).map(item => item.textContent)).toEqual([
      'SLC keeps relays', 'Denver runs sessions',
    ]);
    expect(container.querySelector('.msg-heading')?.textContent).toBe('Open');
    expect(container.querySelectorAll('ol li')).toHaveLength(2);
  });

  it('keeps plain multi-line text as one paragraph and never renders HTML', () => {
    const { container } = render(<MessageBody content={'Line one\nLine <b>two</b>'} />);
    expect(container.querySelectorAll('p')).toHaveLength(1);
    expect(container.querySelectorAll('br')).toHaveLength(1);
    expect(container.querySelector('b')).toBeNull();
    expect(container.textContent).toContain('Line <b>two</b>');
  });
});
