import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { ArrowRight, Eye, EyeOff, LoaderCircle, LockKeyhole, RefreshCw } from 'lucide-react';
import BrandLogo from './BrandLogo';
import { getSiteAccess, lockSite, unlockSite, SITE_ACCESS_EXPIRED_EVENT, type SiteAccessStatus } from '../services/apiClient';

interface Props {
  children: (onLock?: () => Promise<void>) => ReactNode;
}

export default function SiteAccessGate({ children }: Props) {
  const [access, setAccess] = useState<SiteAccessStatus | null>(null);
  const [password, setPassword] = useState('');
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);

  async function checkAccess() {
    const current = ++generation.current;
    setError('');
    try {
      const status = await getSiteAccess();
      if (current === generation.current) setAccess(status);
    } catch {
      if (current === generation.current) {
        setAccess(null);
        setError('Site access is unavailable. Please retry.');
      }
    }
  }

  useEffect(() => {
    void checkAccess();
    const expired = () => {
      generation.current += 1;
      setAccess({ required: true, configured: true, authenticated: false });
      setPassword('');
      setError('Your session ended. Sign in again to continue.');
    };
    const checkOnFocus = () => { void checkAccess(); };
    window.addEventListener(SITE_ACCESS_EXPIRED_EVENT, expired);
    window.addEventListener('focus', checkOnFocus);
    return () => {
      generation.current += 1;
      window.removeEventListener(SITE_ACCESS_EXPIRED_EVENT, expired);
      window.removeEventListener('focus', checkOnFocus);
    };
  }, []);

  async function signIn(event: FormEvent) {
    event.preventDefault();
    if (!password || busy) return;
    generation.current += 1;
    setBusy(true);
    setError('');
    try {
      await unlockSite(password);
      generation.current += 1;
      setPassword('');
      setVisible(false);
      setAccess({ required: true, configured: true, authenticated: true });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Sign-in failed. Please retry.');
    } finally {
      setBusy(false);
    }
  }

  async function signOut() {
    await lockSite();
    generation.current += 1;
    setPassword('');
    setError('');
    setAccess({ required: true, configured: true, authenticated: false });
  }

  if (access?.authenticated) return <>{children(access.required ? signOut : undefined)}</>;

  return (
    <main className="site-access">
      <section className="site-access-content" aria-labelledby="site-access-title">
        <BrandLogo height={42} />
        <div className="site-access-heading">
          <span className="site-access-location">Logistics planning</span>
          <h1 id="site-access-title">Routing pilot</h1>
          <LockKeyhole size={22} className="site-access-lock" aria-hidden="true" />
        </div>
        {!access ? (
          error ? (
            <>
              <p role="alert" className="site-access-error">{error}</p>
              <button type="button" className="site-access-submit" onClick={() => void checkAccess()}>
                <RefreshCw size={17} aria-hidden="true" /> Retry access check
              </button>
            </>
          ) : <p role="status"><LoaderCircle size={18} className="site-access-spinner" aria-hidden="true" /> Checking access...</p>
        ) : !access.configured ? (
          <p role="alert" className="site-access-error">Access is not configured. Contact the demo owner.</p>
        ) : (
          <form onSubmit={signIn} className="site-access-form">
            <label htmlFor="site-password">Password</label>
            <div className="site-access-password">
              <input id="site-password" type={visible ? 'text' : 'password'} autoComplete="current-password"
                autoCapitalize="none" spellCheck={false} autoFocus required maxLength={256}
                value={password} onChange={event => setPassword(event.target.value)} disabled={busy}
                aria-invalid={!!error} aria-describedby={error ? 'site-access-error' : undefined} />
              <button type="button" onClick={() => setVisible(value => !value)} disabled={busy}
                aria-label={visible ? 'Hide password' : 'Show password'} title={visible ? 'Hide password' : 'Show password'}>
                {visible ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
              </button>
            </div>
            {error && <p role="alert" id="site-access-error" className="site-access-error">{error}</p>}
            <button className="site-access-submit" type="submit" disabled={!password || busy}>
              {busy ? <><LoaderCircle size={17} className="site-access-spinner" aria-hidden="true" /> Signing in...</>
                : <>Unlock workspace <ArrowRight size={17} aria-hidden="true" /></>}
            </button>
          </form>
        )}
      </section>
    </main>
  );
}