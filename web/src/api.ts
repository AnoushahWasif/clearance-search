export type Me = { id: string; email: string; is_admin: boolean };
export type Group = { id: string; name: string };
export type Person = { id: string; email: string; groups: string[] };
export type Doc = { id: string; title: string; created_at: string; groups: string[] };
export type Asked = { id: string; user_id: string; asked_at: string; question: string; document_ids: string[] };
export type Passage = {
  document_id: string;
  title: string;
  ordinal: number;
  page: number | null;
  heading: string | null;
  body: string;
};
export type Answer = {
  status: 'answered' | 'not_found' | 'unavailable';
  // Each source is a place in `sources`, counted from 1.
  claims: { text: string; sources: number[] }[];
  sources: Passage[];
};
export type Uploaded = { document_id: string; chunks: number; pages_without_text: number[] };

export const SIGNED_OUT = 'signed-out';

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function reason(response: Response): Promise<string> {
  const body: unknown = await response.json().catch(() => null);
  const detail = body && typeof body === 'object' && 'detail' in body ? body.detail : null;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return 'Something in the form is not filled in correctly.';
  return `The server had a problem (${response.status}). Try again.`;
}

async function call<T>(method: string, path: string, body?: object, signal?: AbortSignal): Promise<T> {
  const form = body instanceof FormData;
  let response: Response;
  try {
    response = await fetch(`/api/${path}`, {
      method,
      signal,
      headers: body && !form ? { 'content-type': 'application/json' } : undefined,
      body: form ? body : body && JSON.stringify(body),
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError(0, "Can't reach the server. Check your connection and try again.");
  }
  if (!response.ok) {
    const error = new ApiError(response.status, await reason(response));
    if (response.status === 401 && path !== 'session') window.dispatchEvent(new Event(SIGNED_OUT));
    throw error;
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** Null when nobody is signed in. */
async function me(): Promise<Me | null> {
  try {
    return await call<Me>('GET', 'me');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null;
    throw error;
  }
}

function upload(file: File, title: string, groups: string[]) {
  const form = new FormData();
  form.set('title', title);
  groups.forEach((id) => form.append('group', id));
  form.set('file', file);
  return call<Uploaded>('POST', 'documents', form);
}

const toggle = (on: boolean) => (on ? 'PUT' : 'DELETE');

export const api = {
  me,
  signIn: (email: string, password: string) => call<undefined>('POST', 'session', { email, password }),
  signOut: () => call<undefined>('DELETE', 'session'),
  changePassword: (current: string, next: string) => call<undefined>('PUT', 'me/password', { current, new: next }),
  ask: (question: string, signal: AbortSignal) => call<Answer>('POST', 'ask', { question }, signal),
  docs: () => call<Doc[]>('GET', 'documents'),
  upload,
  deleteDoc: (id: string) => call<undefined>('DELETE', `documents/${id}`),
  share: (doc: string, group: string, on: boolean) => call<undefined>(toggle(on), `documents/${doc}/groups/${group}`),
  groups: () => call<Group[]>('GET', 'groups'),
  addGroup: (name: string) => call<{ id: string }>('POST', 'groups', { name }),
  deleteGroup: (id: string) => call<undefined>('DELETE', `groups/${id}`),
  people: () => call<Person[]>('GET', 'users'),
  addPerson: (email: string, password: string) => call<{ id: string }>('POST', 'users', { email, password }),
  setPassword: (id: string, password: string) => call<undefined>('PUT', `users/${id}/password`, { password }),
  removeSignIn: (id: string) => call<undefined>('DELETE', `users/${id}/sign-in`),
  join: (person: string, group: string, on: boolean) => call<undefined>(toggle(on), `users/${person}/groups/${group}`),
  log: (before?: string) =>
    call<Asked[]>('GET', `questions${before ? `?before=${encodeURIComponent(before)}` : ''}`),
};
