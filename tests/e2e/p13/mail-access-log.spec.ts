import { expect, test } from '@playwright/test';
import { APP_URL, hasSession, openDashboard } from '../helpers';

/**
 * Phase 6 (SMA-175) — spec/ui.md › Phase 6: the signed-out honesty band names
 * Zer0's mail search/read, and the signed-in dashboard has §12 Mail access log
 * (anchor #mail-access). The gate's DB is fresh, so the log shows its empty
 * state; the rows themselves are covered by tests/integration/mail_access.
 */

const REQUIRE_SESSION = process.env.ZI_REQUIRE_SESSION === '1';
const ZER0_MAIL_SENTENCE =
  "If you use inbox0 from Zer0, Zer0 can search your connected mailboxes and read an email you ask about — never stored here, never read by inbox0's AI.";

const norm = (t: string | null) => (t ?? '').replace(/\s+/g, ' ').replace(/[’']/g, "'").trim();

test('the honesty band states the Zer0 mail search/read guarantee', async ({ page, context }) => {
  await context.clearCookies();
  await page.goto(APP_URL, { waitUntil: 'domcontentloaded' });
  const band = page.getByTestId('honesty-zer0-mail');
  await expect(band).toBeVisible();
  expect(norm(await band.textContent())).toBe(ZER0_MAIL_SENTENCE);
});

test.describe('Phase 6 signed-in dashboard — Mail access log', () => {
  test.skip(
    !hasSession() && !REQUIRE_SESSION,
    'ZI_SESSION not set — the dashboard specs need a signed-in session (see tests/e2e/helpers.ts). Loud environment gate, not a pass.',
  );

  test('§12 renders with its anchor, refresh button and empty state', async ({ page }) => {
    if (!hasSession()) throw new Error('ZI_REQUIRE_SESSION=1 but ZI_SESSION is unset.');
    await openDashboard(page);
    const log = page.getByTestId('mail-access-log');
    await expect(log, 'Signed-in dashboard did not render the Mail access log').toBeVisible({ timeout: 30_000 });
    await expect(page.locator('#mail-access')).toHaveCount(1);
    await expect(log.getByRole('heading', { name: 'Mail access log' })).toBeVisible();
    await expect(log.getByRole('button', { name: 'Refresh' })).toBeEnabled({ timeout: 30_000 });
    await expect(log.getByTestId('mail-access-log-empty')).toHaveText(
      'Zer0 has not searched or read your mail yet.',
    );
    await expect(log.getByRole('textbox')).toHaveCount(0); // no search box: Zer0 is the interface
  });
});
