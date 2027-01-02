import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';

const password = process.env.E2E_PASSWORD ?? '';
const first = 'a first password to change';
const question = 'How many unused days can I keep?';
const leave = `# Carrying leave over
You can carry over up to 6 unused days. They must be used by 30 June or they are lost.

# Sick leave
You need a doctor's note from the fourth day.
`;

async function signIn(page: Page, email: string, secret: string) {
  await page.goto('/');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(secret);
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible();
}

async function ask(page: Page, text: string) {
  await page.getByRole('link', { name: 'Ask' }).click();
  await page.getByLabel('What do you want to know?').fill(text);
  await page.getByRole('button', { name: 'Ask' }).click();
}

let shots = 0;
/** A picture to look at, and an accessibility check of the same screen in both colour schemes. */
async function look(page: Page, name: string) {
  for (const colorScheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme });
    const { violations } = await new AxeBuilder({ page }).analyze();
    expect(violations.map((v) => `${name} ${colorScheme} ${v.id}: ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
    await page.screenshot({ path: `test-results/look/${++shots}-${name}-${colorScheme}.png`, fullPage: true });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}

test('an admin shares a file, someone asks about it, and then loses access', async ({ browser }) => {
  const admin = await (await browser.newContext()).newPage();
  const ann = await (await browser.newContext()).newPage();
  const errors: string[] = [];
  for (const page of [admin, ann]) {
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (message) => {
      if (/content security policy/i.test(message.text())) errors.push(message.text());
    });
  }

  await admin.goto('/');
  await look(admin, 'sign-in');
  await signIn(admin, 'boss@example.com', password);

  await admin.getByRole('link', { name: 'People' }).click();
  for (const group of ['Staff', 'Managers']) {
    await admin.getByLabel('New group').fill(group);
    await admin.getByRole('button', { name: 'Add group' }).click();
    await expect(admin.getByRole('button', { name: `Delete ${group}` })).toBeVisible();
  }
  await admin.getByLabel('Their email').fill('ann@example.com');
  await admin.getByLabel(/^First password/).fill(first);
  await admin.getByRole('button', { name: 'Add person' }).click();
  const annsGroups = admin.getByRole('group', { name: 'Groups for ann@example.com' });
  await annsGroups.getByLabel('Staff').check();
  await expect(annsGroups.getByLabel('Staff')).toBeChecked();
  await look(admin, 'people');

  await admin.getByRole('link', { name: 'Files' }).click();
  await admin.getByLabel(/^File/).setInputFiles({ name: 'leave.md', mimeType: 'text/markdown', buffer: Buffer.from(leave) });
  await admin.getByRole('group', { name: 'Who can open it' }).getByLabel('Staff').check();
  await admin.getByRole('button', { name: 'Add file' }).click();
  await expect(admin.getByText('Saved “leave” as 2 passages.')).toBeVisible();
  await look(admin, 'files');

  // The admin isn't in Staff, so even they get nothing.
  await ask(admin, question);
  await expect(admin.getByText(/couldn’t find this/)).toBeVisible();
  await look(admin, 'not-found');

  await signIn(ann, 'ann@example.com', first);
  await expect(ann.getByRole('link', { name: 'People' })).toHaveCount(0);
  await ask(ann, question);
  await expect(ann.getByText(/can take half a minute/)).toBeVisible();
  const answer = ann.getByRole('region', { name: 'Answer' });
  await expect(answer.getByText('You can carry over up to 6 unused days.')).toBeVisible();
  await answer.getByRole('button', { name: 'Show passage 1' }).click();
  const passage = ann.locator('#passage-1');
  await expect(passage).toBeFocused();
  await expect(passage).toContainText('Carrying leave over');
  await look(ann, 'answer');
  await ann.setViewportSize({ width: 360, height: 740 });
  expect(await ann.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await look(ann, 'answer-phone');
  await ann.setViewportSize({ width: 1280, height: 720 });
  await ann.getByRole('link', { name: 'Files' }).click();
  await expect(ann.getByText('Shared with Staff')).toBeVisible();
  await look(ann, 'my-files');

  await admin.getByRole('link', { name: 'Log' }).click();
  await expect(admin.getByRole('row', { name: /ann@example.com/ })).toContainText(question);
  await look(admin, 'log');

  await admin.getByRole('link', { name: 'People' }).click();
  await annsGroups.getByLabel('Staff').uncheck();
  await expect(annsGroups.getByLabel('Staff')).not.toBeChecked();
  await ask(ann, question);
  await expect(ann.getByText(/couldn’t find this/)).toBeVisible();
  await ann.getByRole('link', { name: 'Files' }).click();
  await expect(ann.getByText('No files are shared with you yet.')).toBeVisible();

  await admin.getByRole('button', { name: 'Remove sign-in for ann@example.com' }).click();
  await admin.getByRole('button', { name: 'Remove', exact: true }).click();
  await expect(admin.getByText(/^Sign-in removed/)).toBeVisible();
  await ask(ann, question);
  await expect(ann.getByText(/You were signed out/)).toBeVisible();

  expect(errors).toEqual([]);
});
