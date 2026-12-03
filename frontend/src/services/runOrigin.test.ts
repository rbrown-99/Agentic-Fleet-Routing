import { afterEach, describe, expect, it, vi } from 'vitest';
import { getRunOrigin, initRunOrigin, RUN_ORIGIN_EVENT, RUN_ORIGIN_KEY, setRunOrigin } from './runOrigin';

const where = (search: string, hash = '') => ({ search, pathname: '/', hash }) as Location;
const address = () => ({ replaceState: vi.fn() }) as unknown as History & { replaceState: ReturnType<typeof vi.fn> };

describe('the engineering mark', () => {
  afterEach(() => { window.localStorage.clear(); vi.restoreAllMocks(); });

  it('is off until it is turned on, and turning it on or off tells the page', () => {
    const heard = vi.fn();
    window.addEventListener(RUN_ORIGIN_EVENT, heard);
    expect(getRunOrigin()).toBeNull();

    setRunOrigin('engineering');
    expect(getRunOrigin()).toBe('engineering');
    expect(window.localStorage.getItem(RUN_ORIGIN_KEY)).toBe('engineering');

    setRunOrigin(null);
    expect(getRunOrigin()).toBeNull();
    expect(heard).toHaveBeenCalledTimes(2);
    window.removeEventListener(RUN_ORIGIN_EVENT, heard);
  });

  it('only ever means engineering: any other stored value is no mark', () => {
    window.localStorage.setItem(RUN_ORIGIN_KEY, 'demo');
    expect(getRunOrigin()).toBeNull();
  });

  it('does not break a browser that blocks storage', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    expect(getRunOrigin()).toBeNull();
    expect(() => setRunOrigin('engineering')).not.toThrow();
  });
});

describe('?origin= in the address', () => {
  afterEach(() => { window.localStorage.clear(); });

  it('turns the mark on and takes the parameter out, keeping the rest of the address', () => {
    const history = address();
    initRunOrigin(where('?origin=engineering&tab=1', '#activity'), history);
    expect(getRunOrigin()).toBe('engineering');
    expect(history.replaceState).toHaveBeenCalledWith(null, '', '/?tab=1#activity');
  });

  it('turns it off with ?origin=team', () => {
    setRunOrigin('engineering');
    const history = address();
    initRunOrigin(where('?origin=team'), history);
    expect(getRunOrigin()).toBeNull();
    expect(history.replaceState).toHaveBeenCalledWith(null, '', '/');
  });

  it('leaves everything alone when there is no parameter, and ignores a value it does not know', () => {
    setRunOrigin('engineering');
    const history = address();
    initRunOrigin(where('?x=1'), history);
    expect(history.replaceState).not.toHaveBeenCalled();

    initRunOrigin(where('?origin=somebody'), history);
    expect(getRunOrigin()).toBe('engineering');
    expect(history.replaceState).toHaveBeenCalledWith(null, '', '/');
  });
});
