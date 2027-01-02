import { useState, type ReactNode } from 'react';
import type { Group } from './api';

export function Problem({ children }: { children: string }) {
  return children ? (
    <p className="problem" role="alert">
      {children}
    </p>
  ) : null;
}

export function Field(props: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: string;
  hint?: string;
  autoComplete?: string;
  minLength?: number;
  maxLength?: number;
}) {
  const { label, hint, onChange, type = 'text', ...rest } = props;
  return (
    <label className="field">
      <span>{label}</span>
      {hint && <small>{hint}</small>}
      <input {...rest} type={type} required onChange={(event) => onChange(event.target.value)} />
    </label>
  );
}

export function GroupBoxes(props: {
  legend: string;
  groups: Group[];
  chosen: string[];
  disabled?: boolean;
  onChange: (group: string, on: boolean) => void;
}) {
  if (!props.groups.length) return <p className="quiet">No groups yet. Add one under People.</p>;
  return (
    <fieldset className="boxes" disabled={props.disabled}>
      <legend>{props.legend}</legend>
      {props.groups.map((group) => (
        <label key={group.id}>
          <input
            type="checkbox"
            checked={props.chosen.includes(group.id)}
            onChange={(event) => props.onChange(group.id, event.target.checked)}
          />
          {group.name}
        </label>
      ))}
    </fieldset>
  );
}

/** Asks once more before doing something that can't be undone. */
export function Confirm(props: { label: string; question: string; yes: string; disabled?: boolean; onYes: () => void }) {
  const [asking, setAsking] = useState(false);
  if (!asking) {
    return (
      <button type="button" className="plain danger" disabled={props.disabled} onClick={() => setAsking(true)}>
        {props.label}
      </button>
    );
  }
  return (
    <span className="confirm" role="group" aria-label={props.question}>
      <span>{props.question}</span>
      <button
        type="button"
        className="danger"
        onClick={() => {
          setAsking(false);
          props.onYes();
        }}
      >
        {props.yes}
      </button>
      {/* Focus lands on the safe choice. */}
      <button type="button" className="plain" ref={(button) => button?.focus()} onClick={() => setAsking(false)}>
        Keep
      </button>
    </span>
  );
}

export function Loading({ error, children }: { error: string; children?: ReactNode }) {
  return error ? <Problem>{error}</Problem> : <p className="quiet">{children ?? 'Loading…'}</p>;
}
