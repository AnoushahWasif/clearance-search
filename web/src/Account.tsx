import { useState } from 'react';
import { api, type Me } from './api';
import { useAction } from './hooks';
import { Field, Problem } from './parts';

export function Account({ me }: { me: Me }) {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [done, setDone] = useState(false);
  const { busy, error, run } = useAction();
  return (
    <main>
      <h1>Your account</h1>
      <p>{me.email}</p>
      <form
        className="panel"
        onSubmit={(event) => {
          event.preventDefault();
          setDone(false);
          void run(async () => {
            await api.changePassword(current, next);
            setCurrent('');
            setNext('');
            setDone(true);
          });
        }}
      >
        <h2>Change your password</h2>
        <Field
          label="Current password"
          type="password"
          value={current}
          onChange={setCurrent}
          autoComplete="current-password"
        />
        <Field
          label="New password"
          type="password"
          hint="At least 15 characters. A few unrelated words work well."
          minLength={15}
          maxLength={200}
          value={next}
          onChange={setNext}
          autoComplete="new-password"
        />
        <Problem>{error}</Problem>
        {done && <p role="status">Password changed. You were signed out everywhere else.</p>}
        <button disabled={busy}>Change password</button>
      </form>
    </main>
  );
}
