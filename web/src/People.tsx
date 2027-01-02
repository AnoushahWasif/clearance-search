import { useState } from 'react';
import { api, type Group, type Person } from './api';
import { useAction, useLoaded } from './hooks';
import { Confirm, Field, GroupBoxes, Loading, Problem } from './parts';

const MIN_PASSWORD = 15;

const loadPeople = async () => {
  const [people, groups] = await Promise.all([api.people(), api.groups()]);
  return { people, groups };
};

function Groups({ groups, onDone }: { groups: Group[]; onDone: () => Promise<void> }) {
  const [name, setName] = useState('');
  const { busy, error, run } = useAction();
  return (
    <section className="panel">
      <h2>Groups</h2>
      <ul className="tags">
        {groups.map((group) => (
          <li key={group.id}>
            {group.name}
            <Confirm
              label={`Delete ${group.name}`}
              question="Its people lose the files it opens."
              yes="Delete"
              disabled={busy}
              onYes={() => void run(() => api.deleteGroup(group.id)).then(onDone)}
            />
          </li>
        ))}
      </ul>
      <form
        className="inline"
        onSubmit={(event) => {
          event.preventDefault();
          void run(async () => {
            await api.addGroup(name);
            setName('');
            await onDone();
          });
        }}
      >
        <Field label="New group" value={name} onChange={setName} maxLength={200} />
        <button disabled={busy}>Add group</button>
      </form>
      <Problem>{error}</Problem>
    </section>
  );
}

function AddPerson({ onDone }: { onDone: () => Promise<void> }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [done, setDone] = useState('');
  const { busy, error, run } = useAction();
  return (
    <form
      className="panel"
      onSubmit={(event) => {
        event.preventDefault();
        setDone('');
        void run(async () => {
          await api.addPerson(email, password);
          setDone(`Added ${email}. Give them the password in person, and ask them to change it.`);
          setEmail('');
          setPassword('');
          await onDone();
        });
      }}
    >
      <h2>Add a person</h2>
      <Field label="Their email" type="email" value={email} onChange={setEmail} autoComplete="off" />
      <Field
        label="First password"
        type="password"
        hint={`At least ${MIN_PASSWORD} characters`}
        minLength={MIN_PASSWORD}
        value={password}
        onChange={setPassword}
        autoComplete="new-password"
      />
      <Problem>{error}</Problem>
      {done && <p role="status">{done}</p>}
      <button disabled={busy}>Add person</button>
    </form>
  );
}

function PersonRow(props: { person: Person; groups: Group[]; isMe: boolean; onDone: () => Promise<void> }) {
  const { person, onDone } = props;
  const [password, setPassword] = useState('');
  const [done, setDone] = useState('');
  const { busy, error, run } = useAction();
  return (
    <li>
      <h3>
        {person.email}
        {props.isMe && ' (you)'}
      </h3>
      <GroupBoxes
        legend={`Groups for ${person.email}`}
        groups={props.groups}
        chosen={person.groups}
        disabled={busy}
        onChange={(group, on) => run(() => api.join(person.id, group, on)).then(onDone)}
      />
      {!props.isMe && (
        <>
          <details>
            <summary>Set a new password</summary>
            <form
              className="inline"
              onSubmit={(event) => {
                event.preventDefault();
                setDone('');
                void run(async () => {
                  await api.setPassword(person.id, password);
                  setPassword('');
                  setDone('New password set. They are signed out everywhere.');
                });
              }}
            >
              <Field
                label={`New password for ${person.email}`}
                type="password"
                minLength={MIN_PASSWORD}
                value={password}
                onChange={setPassword}
                autoComplete="new-password"
              />
              <button disabled={busy}>Set password</button>
            </form>
          </details>
          <Confirm
            label={`Remove sign-in for ${person.email}`}
            question="They are signed out now and can't come back in."
            yes="Remove"
            disabled={busy}
            onYes={() => {
              setDone('');
              void run(() => api.removeSignIn(person.id)).then((worked) => {
                if (worked) setDone('Sign-in removed. Set a new password to let them back in.');
              });
            }}
          />
        </>
      )}
      <Problem>{error === 'not found' ? 'They already have no sign-in.' : error}</Problem>
      {done && <p role="status">{done}</p>}
    </li>
  );
}

export function People({ myId }: { myId: string }) {
  const { data, error, reload } = useLoaded(loadPeople);
  return (
    <main>
      <h1>People and groups</h1>
      <p>A file is shared with groups. Changes here apply to the next thing someone asks.</p>
      {(!data || error) && <Loading error={error} />}
      {data && (
        <>
          <div className="side-by-side">
            <Groups groups={data.groups} onDone={reload} />
            <AddPerson onDone={reload} />
          </div>
          <h2>People</h2>
          <ul className="rows">
            {data.people.map((person) => (
              <PersonRow
                key={person.id}
                person={person}
                groups={data.groups}
                isMe={person.id === myId}
                onDone={reload}
              />
            ))}
          </ul>
        </>
      )}
    </main>
  );
}
