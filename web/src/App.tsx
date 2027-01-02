import { useCallback, useEffect, useState, useSyncExternalStore } from 'react';
import { Account } from './Account';
import { api, SIGNED_OUT, type Me } from './api';
import { Ask } from './Ask';
import { Files } from './Files';
import { messageOf } from './hooks';
import { Log } from './Log';
import { Problem } from './parts';
import { People } from './People';
import { SignIn } from './SignIn';

type Tab = { hash: string; name: string; adminOnly?: boolean };
const TABS: Tab[] = [
  { hash: '#ask', name: 'Ask' },
  { hash: '#files', name: 'Files' },
  { hash: '#people', name: 'People', adminOnly: true },
  { hash: '#log', name: 'Log', adminOnly: true },
  { hash: '#account', name: 'Account' },
];

const listen = (changed: () => void) => {
  window.addEventListener('hashchange', changed);
  return () => window.removeEventListener('hashchange', changed);
};
const useHash = () => useSyncExternalStore(listen, () => window.location.hash);

function Page({ hash, me }: { hash: string; me: Me }) {
  switch (hash) {
    case '#files':
      return <Files isAdmin={me.is_admin} />;
    case '#people':
      return <People myId={me.id} />;
    case '#log':
      return <Log />;
    case '#account':
      return <Account me={me} />;
    default:
      return <Ask isAdmin={me.is_admin} />;
  }
}

export function App() {
  // Undefined until the server has said who this is.
  const [me, setMe] = useState<Me | null>();
  const [problem, setProblem] = useState('');
  const [notice, setNotice] = useState('');
  const hash = useHash();

  const findOut = useCallback(
    () =>
      api.me().then(
        (found) => {
          setMe(found);
          setProblem('');
        },
        (error: unknown) => setProblem(messageOf(error)),
      ),
    [],
  );

  useEffect(() => {
    void findOut();
  }, [findOut]);

  useEffect(() => {
    const signedOut = () =>
      setMe((old) => {
        if (old) setNotice('You were signed out. Sign in again to carry on.');
        return null;
      });
    window.addEventListener(SIGNED_OUT, signedOut);
    return () => window.removeEventListener(SIGNED_OUT, signedOut);
  }, []);

  if (me === undefined) {
    return (
      <main className="sign-in">
        <Problem>{problem}</Problem>
        {problem && <button onClick={() => void findOut()}>Try again</button>}
      </main>
    );
  }
  if (!me) return <SignIn notice={notice} onDone={setMe} />;

  const tabs = TABS.filter((tab) => me.is_admin || !tab.adminOnly);
  const current = tabs.find((tab) => tab.hash === hash) ?? { hash: '#ask', name: 'Ask' };
  return (
    <>
      <header>
        <span className="name">
          Clearance <mark>Search</mark>
        </span>
        <nav aria-label="Main">
          {tabs.map((tab) => (
            <a key={tab.hash} href={tab.hash} aria-current={tab.hash === current.hash ? 'page' : undefined}>
              {tab.name}
            </a>
          ))}
        </nav>
        <button
          type="button"
          className="plain"
          onClick={() => {
            setNotice('');
            void api.signOut().then(
              () => setMe(null),
              (error: unknown) => setProblem(messageOf(error)),
            );
          }}
        >
          Sign out
        </button>
      </header>
      <Problem>{problem}</Problem>
      {/* The key drops everything on screen when someone else signs in. */}
      <Page key={me.id} hash={current.hash} me={me} />
    </>
  );
}
