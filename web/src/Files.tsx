import { useRef, useState } from 'react';
import { api, type Doc, type Group } from './api';
import { useAction, useLoaded } from './hooks';
import { Confirm, Field, GroupBoxes, Loading, Problem } from './parts';

const loadFiles = async () => {
  const [docs, groups] = await Promise.all([api.docs(), api.groups()]);
  return { docs, groups };
};

function Upload({ groups, onDone }: { groups: Group[]; onDone: () => Promise<void> }) {
  const [title, setTitle] = useState('');
  const [chosen, setChosen] = useState<string[]>([]);
  const [file, setFile] = useState<File>();
  const [done, setDone] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const { busy, error, run } = useAction();

  return (
    <form
      className="panel"
      onSubmit={(event) => {
        event.preventDefault();
        if (!file) return;
        setDone('');
        void run(async () => {
          const saved = await api.upload(file, title, chosen);
          const empty = saved.pages_without_text;
          setDone(
            `Saved “${title}” as ${saved.chunks} ${saved.chunks === 1 ? 'passage' : 'passages'}.` +
              (empty.length
                ? ` No text on page ${empty.join(', ')}. Scanned pages can't be searched.`
                : '') +
              (chosen.length ? '' : " It isn't shared with anyone yet."),
          );
          setTitle('');
          setFile(undefined);
          setChosen([]);
          if (input.current) input.current.value = '';
          await onDone();
        });
      }}
    >
      <h2>Add a file</h2>
      <label className="field">
        <span>File</span>
        <small>Markdown, text or PDF, up to 20 MB</small>
        <input
          ref={input}
          type="file"
          accept=".md,.markdown,.txt,.pdf"
          required
          onChange={(event) => {
            const picked = event.target.files?.[0];
            setFile(picked);
            if (!picked || title) return;
            const name = picked.name.replace(/\.[^.]+$/, '').replaceAll(/[-_]+/g, ' ');
            setTitle(name.charAt(0).toUpperCase() + name.slice(1));
          }}
        />
      </label>
      <Field label="Title" value={title} onChange={setTitle} maxLength={500} hint="Everyone who can open it sees this" />
      <GroupBoxes
        legend="Who can open it"
        groups={groups}
        chosen={chosen}
        onChange={(id, on) => {
          setChosen((old) => (on ? [...old, id] : old.filter((other) => other !== id)));
          return undefined;
        }}
      />
      <Problem>{error}</Problem>
      {done && <p role="status">{done}</p>}
      <button disabled={busy}>{busy ? 'Reading the file…' : 'Add file'}</button>
    </form>
  );
}

function FileRow({ doc, groups, onDone }: { doc: Doc; groups: Group[]; onDone: () => Promise<void> }) {
  const { busy, error, run } = useAction();
  const change = (what: () => Promise<unknown>) => run(what).then(onDone);
  return (
    <li>
      <h3>{doc.title}</h3>
      <p className="quiet">
        Added {new Date(doc.created_at).toLocaleDateString()}
        {!doc.groups.length && ', not shared with anyone'}
      </p>
      <GroupBoxes
        legend={`Who can open ${doc.title}`}
        groups={groups}
        chosen={doc.groups}
        disabled={busy}
        onChange={(group, on) => change(() => api.share(doc.id, group, on))}
      />
      <Problem>{error}</Problem>
      <Confirm
        label={`Delete ${doc.title}`}
        question="Delete it for everyone?"
        yes="Delete"
        disabled={busy}
        onYes={() => void change(() => api.deleteDoc(doc.id))}
      />
    </li>
  );
}

export function Files({ isAdmin }: { isAdmin: boolean }) {
  const { data, error, reload } = useLoaded(loadFiles);
  const names = new Map(data?.groups.map((group) => [group.id, group.name]));

  return (
    <main>
      <h1>{isAdmin ? 'All files' : 'Files you can open'}</h1>
      {isAdmin && (
        <p>You see every title here. You can only read a file, or ask about it, if you are in one of its groups.</p>
      )}
      {data && isAdmin && <Upload groups={data.groups} onDone={reload} />}
      {(!data || error) && <Loading error={error} />}
      {data?.docs.length === 0 && (
        <p className="quiet">{isAdmin ? 'No files yet.' : 'No files are shared with you yet. Ask an admin.'}</p>
      )}
      {isAdmin && data && data.docs.length > 0 && <h2>Who can open what</h2>}
      <ul className="rows">
        {data?.docs.map((doc) =>
          isAdmin ? (
            <FileRow key={doc.id} doc={doc} groups={data.groups} onDone={reload} />
          ) : (
            <li key={doc.id}>
              <h2>{doc.title}</h2>
              <p className="quiet">Shared with {doc.groups.map((id) => names.get(id)).join(', ')}</p>
            </li>
          ),
        )}
      </ul>
    </main>
  );
}
