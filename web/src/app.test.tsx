import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from './App';
import type { Answer } from './api';

type Reply = { status?: number; body?: unknown } | Promise<never>;
let replies: Record<string, Reply>;
let sent: { call: string; body: unknown }[];

const admin = { id: 'me', email: 'boss@example.com', is_admin: true };
const employee = { id: 'me', email: 'ann@example.com', is_admin: false };
const passage = { document_id: 'd1', title: 'Leave', ordinal: 0, page: null, heading: 'Carry over', body: 'Up to 6 days.' };

beforeEach(() => {
  window.location.hash = '';
  sent = [];
  replies = { 'GET /api/me': { body: employee } };
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    const call = `${options.method} ${url}`;
    sent.push({ call, body: typeof options.body === 'string' ? JSON.parse(options.body) : options.body });
    const reply = replies[call];
    if (reply instanceof Promise) {
      return Promise.race([
        reply,
        new Promise((_, stop) => options.signal?.addEventListener('abort', () => stop(new Error('aborted')))),
      ]);
    }
    if (!reply) throw new TypeError(`no reply for ${call}`);
    const { status = 200, body } = reply;
    return new Response(status === 204 ? null : JSON.stringify(body), { status });
  });
});

async function ask(question = 'carry over?') {
  await userEvent.type(await screen.findByLabelText('What do you want to know?'), question);
  await userEvent.click(screen.getByRole('button', { name: 'Ask' }));
}

const answer = (body: Partial<Answer>) => ({ body: { status: 'answered', claims: [], sources: [], ...body } });

test('says that questions are kept before one is typed', async () => {
  render(<App />);
  expect(await screen.findByLabelText('What do you want to know?')).toHaveAccessibleDescription(
    /saved with your name.*can read them/,
  );
});

test('shows each claim with its passage', async () => {
  const second = { ...passage, ordinal: 1, page: 4, heading: null, body: 'Use them by 30 June.' };
  replies['POST /api/ask'] = answer({
    claims: [
      { text: 'You can keep 6 days.', sources: [1] },
      { text: 'They run out on 30 June.', sources: [2] },
    ],
    sources: [passage, second],
  });
  render(<App />);
  await ask();
  expect(await screen.findByText('You can keep 6 days.')).toBeVisible();
  expect(screen.getByText('page 4')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Show passage 2' }));
  const shown = screen.getByText('Use them by 30 June.').closest('li');
  expect(shown).toHaveFocus();
  expect(shown).toHaveClass('active');
});

test('shows text from files as text', async () => {
  const nasty = '<img src=x onerror="alert(1)">';
  replies['POST /api/ask'] = answer({
    claims: [{ text: nasty, sources: [1] }],
    sources: [{ ...passage, title: nasty, body: nasty }],
  });
  const { container } = render(<App />);
  await ask(nasty);
  expect(await screen.findAllByText(nasty)).toHaveLength(4);
  expect(container.querySelector('img')).toBeNull();
});

test('a refusal says what to do and gives no passages', async () => {
  replies['POST /api/ask'] = answer({ status: 'not_found' });
  render(<App />);
  await ask();
  expect(await screen.findByText(/couldn’t find this/)).toBeVisible();
  expect(screen.queryByText('From your files')).toBeNull();
});

test('without the model it still shows the passages', async () => {
  replies['POST /api/ask'] = answer({ status: 'unavailable', sources: [passage] });
  render(<App />);
  await ask();
  expect(await screen.findByText('No written answer right now')).toBeVisible();
  expect(screen.getByText('Up to 6 days.')).toBeVisible();
});

test('stop waiting really stops', async () => {
  replies['POST /api/ask'] = new Promise<never>(() => undefined);
  render(<App />);
  await ask();
  expect(await screen.findByText(/can take half a minute/)).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Stop waiting' }));
  expect(screen.queryByText(/can take half a minute/)).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled();
});

test.each([
  [{ status: 429, body: { detail: 'too many tries; wait a while' } }, 'too many tries; wait a while'],
  [{ status: 422, body: { detail: [{ loc: ['body'], msg: 'x' }] } }, /not filled in correctly/],
  [{ status: 500, body: 'boom' }, /had a problem \(500\)/],
  [undefined, /Can't reach the server/],
])('a failed question says why: %j', async (reply, text) => {
  if (reply) replies['POST /api/ask'] = reply;
  render(<App />);
  await ask();
  expect(await screen.findByRole('alert')).toHaveTextContent(text);
});

test('losing the session clears the screen', async () => {
  replies['POST /api/ask'] = answer({ claims: [{ text: 'Private.', sources: [1] }], sources: [passage] });
  render(<App />);
  await ask();
  await screen.findByText('Private.');
  replies['POST /api/ask'] = { status: 401, body: { detail: 'sign in first' } };
  await userEvent.click(screen.getByRole('button', { name: 'Ask' }));
  expect(await screen.findByText(/You were signed out/)).toBeVisible();
  expect(screen.queryByText('Private.')).toBeNull();
});

test('signing in, with a wrong password first', async () => {
  replies['GET /api/me'] = { status: 401, body: { detail: 'sign in first' } };
  replies['POST /api/session'] = { status: 401, body: { detail: 'wrong email or password' } };
  render(<App />);
  await userEvent.type(await screen.findByLabelText('Email'), 'ann@example.com');
  await userEvent.type(screen.getByLabelText('Password'), 'x');
  await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('wrong email or password');

  replies['POST /api/session'] = { status: 204 };
  await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
  expect(await screen.findByText(/did not keep the sign-in cookie/)).toBeVisible();

  replies['GET /api/me'] = { body: employee };
  await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
  expect(await screen.findByLabelText('What do you want to know?')).toBeVisible();
});

test('employees get no admin pages, even by address', async () => {
  window.location.hash = '#log';
  render(<App />);
  expect(await screen.findByLabelText('What do you want to know?')).toBeVisible();
  const names = within(screen.getByRole('navigation')).getAllByRole('link').map((link) => link.textContent);
  expect(names).toEqual(['Ask', 'Files', 'Account']);
  expect(sent.map((s) => s.call)).toEqual(['GET /api/me']);
});

describe('as an admin', () => {
  const groups = [
    { id: 'g1', name: 'Staff' },
    { id: 'g2', name: 'Managers' },
  ];
  beforeEach(() => {
    replies['GET /api/me'] = { body: admin };
    replies['GET /api/groups'] = { body: groups };
    replies['GET /api/documents'] = {
      body: [{ id: 'd1', title: 'Leave', created_at: '2027-01-01T10:00:00Z', groups: ['g1'] }],
    };
    replies['GET /api/users'] = {
      body: [
        { id: 'me', email: 'boss@example.com', groups: [] },
        { id: 'p1', email: 'ann@example.com', groups: ['g1'] },
      ],
    };
  });

  test('sharing and unsharing a file', async () => {
    window.location.hash = '#files';
    replies['PUT /api/documents/d1/groups/g2'] = { status: 204 };
    replies['DELETE /api/documents/d1/groups/g1'] = { status: 404, body: { detail: 'not found' } };
    render(<App />);
    const row = within((await screen.findByRole('heading', { name: 'Leave' })).closest('li') as HTMLElement);
    await userEvent.click(row.getByLabelText('Managers'));
    await waitFor(() => expect(sent.at(-1)?.call).toMatch(/^GET/));
    expect(sent.map((s) => s.call)).toContain('PUT /api/documents/d1/groups/g2');
    await userEvent.click(row.getByLabelText('Staff'));
    expect(await row.findByRole('alert')).toHaveTextContent('not found');
    await waitFor(() => expect(row.getByLabelText('Staff')).toBeChecked());
  });

  test('a box shows its new state while it is being saved', async () => {
    window.location.hash = '#files';
    replies['PUT /api/documents/d1/groups/g2'] = new Promise<never>(() => undefined);
    render(<App />);
    const row = within((await screen.findByRole('heading', { name: 'Leave' })).closest('li') as HTMLElement);
    await userEvent.click(row.getByLabelText('Managers'));
    expect(row.getByLabelText('Managers')).toBeChecked();
    expect(row.getByLabelText('Managers')).toBeDisabled();
  });

  test('deleting asks first, with the focus on keeping it', async () => {
    window.location.hash = '#files';
    replies['DELETE /api/documents/d1'] = { status: 204 };
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'Delete Leave' }));
    expect(screen.getByRole('button', { name: 'Keep' })).toHaveFocus();
    await userEvent.keyboard('{Enter}');
    expect(sent.some((s) => s.call.startsWith('DELETE'))).toBe(false);
    await userEvent.click(screen.getByRole('button', { name: 'Delete Leave' }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(sent.map((s) => s.call)).toContain('DELETE /api/documents/d1'));
  });

  test('uploading says what could not be read and that nobody can open it', async () => {
    window.location.hash = '#files';
    replies['POST /api/documents'] = { status: 201, body: { document_id: 'd2', chunks: 1, pages_without_text: [2, 3] } };
    render(<App />);
    await userEvent.upload(await screen.findByLabelText(/^File/), new File(['x'], 'pay_review-2027.pdf'));
    expect(screen.getByLabelText(/^Title/)).toHaveValue('Pay review 2027');
    // jsdom never counts a required file input as filled in, so a click wouldn't submit.
    fireEvent.submit(screen.getByRole('button', { name: 'Add file' }).closest('form') as HTMLFormElement);
    const done = await screen.findByText(/^Saved/);
    expect(done).toHaveTextContent('1 passage. No text on page 2, 3.');
    expect(done).toHaveTextContent("isn't shared with anyone yet");
    const form = sent.find((s) => s.call === 'POST /api/documents')?.body as FormData;
    expect((form.get('file') as File).name).toBe('pay_review-2027.pdf');
  });

  test('removing a sign-in, and no such button for yourself', async () => {
    window.location.hash = '#people';
    replies['DELETE /api/users/p1/sign-in'] = { status: 204 };
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: 'Remove sign-in for ann@example.com' }));
    await userEvent.click(screen.getByRole('button', { name: 'Remove' }));
    expect(await screen.findByText(/^Sign-in removed/)).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Remove sign-in for boss@example.com' })).toBeNull();
    replies['DELETE /api/users/p1/sign-in'] = { status: 404, body: { detail: 'not found' } };
    await userEvent.click(screen.getByRole('button', { name: 'Remove sign-in for ann@example.com' }));
    await userEvent.click(screen.getByRole('button', { name: 'Remove' }));
    expect(await screen.findByText('They already have no sign-in.')).toBeVisible();
  });

  test('the log names people and files, also deleted ones', async () => {
    window.location.hash = '#log';
    replies['GET /api/questions'] = {
      body: [
        { id: 'q1', user_id: 'p1', asked_at: '2027-01-01T10:00:00Z', question: 'sick pay?', document_ids: ['d1', 'zz'] },
      ],
    };
    render(<App />);
    const row = await screen.findByRole('row', { name: /sick pay/ });
    expect(row).toHaveTextContent('ann@example.com');
    expect(row).toHaveTextContent('Leave, a deleted file');
    expect(screen.queryByRole('button', { name: 'Show older' })).toBeNull();
  });
});
