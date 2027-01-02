import { useState } from 'react';
import { api, type Asked } from './api';
import { useAction, useLoaded } from './hooks';
import { Loading, Problem } from './parts';

const PAGE = 200;

const loadLog = async () => {
  const [log, people, docs] = await Promise.all([api.log(), api.people(), api.docs()]);
  return {
    log,
    emails: new Map(people.map((person) => [person.id, person.email])),
    titles: new Map(docs.map((doc) => [doc.id, doc.title])),
  };
};

export function Log() {
  const { data, error } = useLoaded(loadLog);
  const [older, setOlder] = useState<Asked[]>([]);
  const [more, setMore] = useState(true);
  const { busy, error: olderError, run } = useAction();
  if (!data) {
    return (
      <main>
        <h1>Question log</h1>
        <Loading error={error} />
      </main>
    );
  }
  const rows = [...data.log, ...older];
  const last = rows.at(-1);
  return (
    <main>
      <h1>Question log</h1>
      <p>Who asked what, and which files the search showed them. Answers aren&rsquo;t kept.</p>
      {!rows.length && <p className="quiet">No questions yet.</p>}
      {/* Focusable so it can be scrolled sideways with the keyboard. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex */}
      <div className="scroll" role="region" aria-label="Questions" tabIndex={0}>
        {rows.length > 0 && (
          <table>
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">Who</th>
                <th scope="col">Question</th>
                <th scope="col">Files shown</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id}>
                  <td>{new Date(row.asked_at).toLocaleString()}</td>
                  <td>{data.emails.get(row.user_id)}</td>
                  <td>{row.question}</td>
                  <td>{row.document_ids.map((id) => data.titles.get(id) ?? 'a deleted file').join(', ') || 'none'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <Problem>{olderError}</Problem>
      {last && more && rows.length % PAGE === 0 && (
        <button
          type="button"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              const page = await api.log(last.asked_at);
              setOlder((old) => [...old, ...page]);
              setMore(page.length === PAGE);
            })
          }
        >
          Show older
        </button>
      )}
    </main>
  );
}
