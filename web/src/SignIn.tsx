import { useState } from 'react';
import { api, type Me } from './api';
import { useAction } from './hooks';
import { Field, Problem } from './parts';

export function SignIn({ notice, onDone }: { notice: string; onDone: (me: Me) => void }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const { busy, error, run } = useAction();

  return (
    <main className="sign-in">
      <h1>
        Clearance <mark>Search</mark>
      </h1>
      <p>Ask about your company&rsquo;s files. You only get answers from the ones you can open.</p>
      {notice && !error && <p role="status">{notice}</p>}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void run(async () => {
            await api.signIn(email, password);
            const me = await api.me();
            if (!me) throw new Error('Your browser did not keep the sign-in cookie. Use https, or localhost.');
            onDone(me);
          });
        }}
      >
        <Field label="Email" type="email" value={email} onChange={setEmail} autoComplete="username" />
        <Field
          label="Password"
          type="password"
          value={password}
          onChange={setPassword}
          autoComplete="current-password"
        />
        <Problem>{error}</Problem>
        <button disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
      </form>
      <p className="quiet">No account, or forgot the password? An admin can set one for you.</p>
    </main>
  );
}
