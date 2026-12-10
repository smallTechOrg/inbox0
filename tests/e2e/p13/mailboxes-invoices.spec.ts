import { readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { hasSession, openDashboard } from '../helpers';

/**
 * Phase 4 (cross-repo P13) signed-in dashboard — spec/ui.md §§9–11:
 * Mailboxes, Invoice finder, Invoice access log.
 *
 * Runs against the live stack: backend on :8001 with INBOX0_GMAIL_FAKE_DIR
 * fake mailboxes (tools@acme.test + admin@acme.test), frontend on :3000,
 * signed in via the ZI_SESSION cookie (tests/e2e/helpers.ts).
 *
 * The expected finder result for 2026-11 is owned by the invoices slice's
 * fixture: tests/fixtures/fake_gmail/expected_2026-11.json
 *   { "mailboxes": { "<address>": <candidate count>, … }, "subjects": [ … ] }
 *
 * Without ZI_SESSION these specs skip LOUDLY — unless ZI_REQUIRE_SESSION=1
 * (the gate), in which case a missing session is a FAILURE, never a skip.
 */

const MAILBOXES = ['tools@acme.test', 'admin@acme.test'];
const MONTH = '2026-11';
const REQUIRE_SESSION = process.env.ZI_REQUIRE_SESSION === '1';

interface Expected {
  mailboxes: Record<string, number>;
  subjects: string[];
}

function loadExpected(): Expected {
  const specDir = path.dirname(test.info().file);
  const file = path.resolve(specDir, '../../fixtures/fake_gmail/expected_2026-11.json');
  if (!existsSync(file)) {
    throw new Error(
      `Missing fixture expectations ${file} — the invoices slice owns it; the finder cannot be checked without it.`,
    );
  }
  const raw = JSON.parse(readFileSync(file, 'utf8')) as Partial<Expected>;
  if (!raw.mailboxes || typeof raw.mailboxes !== 'object' || !Array.isArray(raw.subjects)) {
    throw new Error(`${file} must have shape {"mailboxes": {address: count}, "subjects": [..]}`);
  }
  return { mailboxes: raw.mailboxes, subjects: raw.subjects.map(String) };
}

async function openSignedIn(page: Page): Promise<void> {
  await openDashboard(page);
  // A stale/invalid cookie lands on the front door — fail with a clear reason.
  await expect(
    page.getByTestId('mailboxes-section'),
    'Signed-in dashboard did not render — is ZI_SESSION valid for this backend?',
  ).toBeVisible({ timeout: 30_000 });
}

test.describe('P13 signed-in dashboard — mailboxes + invoice finder', () => {
  test.skip(
    !hasSession() && !REQUIRE_SESSION,
    'ZI_SESSION not set — the P13 dashboard specs need a signed-in session (see tests/e2e/helpers.ts). Loud environment gate, not a pass.',
  );

  test.beforeEach(() => {
    if (!hasSession()) {
      throw new Error('ZI_REQUIRE_SESSION=1 but ZI_SESSION is unset — the gate requires a signed-in session.');
    }
  });

  test('Mailboxes lists exactly the two fake mailboxes, both connected', async ({ page }) => {
    await openSignedIn(page);
    const section = page.getByTestId('mailboxes-section');
    await expect(section.getByRole('heading', { name: 'Mailboxes' })).toBeVisible();
    await expect(page.locator('#mailboxes')).toHaveCount(1);

    const rows = section.getByTestId('mailbox-row');
    await expect(rows).toHaveCount(2, { timeout: 30_000 });

    const addresses = (await rows.getByTestId('mailbox-address').allTextContents()).map((t) => t.trim());
    expect(addresses.sort()).toEqual([...MAILBOXES].sort());

    for (const address of MAILBOXES) {
      const row = section.locator(`[data-testid="mailbox-row"][data-address="${address}"]`);
      await expect(row).toHaveAttribute('data-status', 'connected');
      await expect(row.getByTestId('mailbox-status')).toHaveText('Connected');
      await expect(row.getByRole('button', { name: 'Disconnect' })).toBeVisible();
    }
    await expect(
      section.getByRole('link', { name: 'Connect another mailbox (for invoices)' }),
    ).toHaveAttribute('href', /\/api\/mailboxes\/connect\?purpose=invoices/);
  });

  test(`Invoice finder for ${MONTH} shows the expected candidates and per-mailbox counts`, async ({ page }) => {
    test.setTimeout(240_000);
    const expected = loadExpected();
    await openSignedIn(page);

    const finder = page.getByTestId('invoice-finder-section');
    await expect(finder).toBeVisible();
    await expect(finder).toContainText('account0 collects these when you click Collect month there.');

    const month = finder.getByTestId('invoice-month');
    await month.fill(MONTH);
    await expect(month).toHaveValue(MONTH);
    await finder.getByRole('button', { name: 'Find invoices' }).click();

    // Loading state carries text; then the per-mailbox summary arrives.
    const summary = finder.getByTestId('invoice-mailbox-summary');
    await expect(summary).toBeVisible({ timeout: 180_000 });
    await expect(finder.getByRole('alert')).toHaveCount(0);

    for (const [address, count] of Object.entries(expected.mailboxes)) {
      const stat = summary.locator(`[data-testid="invoice-mailbox-stat"][data-mailbox="${address}"]`);
      await expect(stat, `summary stat for ${address}`).toHaveCount(1);
      await expect(stat).toHaveAttribute('data-count', String(count));
      await expect(stat).toHaveAttribute('data-error', '');
      await expect(stat).toContainText(new RegExp(`${address.replace(/[.@]/g, '\\$&')} ${count}\\b`));
    }

    // Page through every candidate (100 per page).
    const loadMore = finder.getByTestId('invoice-load-more');
    for (let i = 0; i < 10 && (await loadMore.count()) > 0; i += 1) {
      await loadMore.click();
      await expect(loadMore.getByText('Loading more candidates…')).toHaveCount(0, { timeout: 60_000 });
    }

    const total = Object.values(expected.mailboxes).reduce((a, b) => a + b, 0);
    const rows = finder.getByTestId('invoice-row');
    await expect(rows).toHaveCount(total);

    const subjects = (await rows.getByTestId('invoice-subject').allTextContents()).map((s) => s.trim());
    for (const subject of expected.subjects) {
      expect(subjects, `expected candidate subject "${subject}"`).toContain(subject);
    }
    for (const subject of subjects) {
      expect(expected.subjects, `unexpected candidate subject "${subject}"`).toContain(subject);
    }

    // Every row carries an In/Out hint, a document cell and a tier — metadata only.
    const directions = (await rows.getByTestId('invoice-direction').allTextContents()).map((s) => s.trim());
    for (const d of directions) expect(['In', 'Out']).toContain(d);
    await expect(finder.getByRole('button', { name: /download/i })).toHaveCount(0);
  });

  test('Invoice access log renders its rows or the exact empty state', async ({ page }) => {
    await openSignedIn(page);
    const log = page.getByTestId('invoice-access-log');
    await expect(log).toBeVisible();
    await expect(log.getByText(/Loading the invoice access log/)).toHaveCount(0, { timeout: 30_000 });
    const rows = log.getByTestId('access-log-row');
    if ((await rows.count()) === 0) {
      await expect(log.getByTestId('invoice-access-log-empty')).toHaveText(
        'account0 has not fetched any invoice yet.',
      );
    } else {
      await expect(rows.first()).toContainText(/ for /);
    }
  });
});
