import { expect, test } from '@playwright/test';
import { APP_URL, assertPageIsStyled } from '../helpers';

/**
 * Phase 4 (cross-repo P13) signed-out front door — spec/ui.md § Phase 4:
 * the honesty band gains the account0 sentence, and "Sign in with Google"
 * goes via Zer0 exactly when the backend reports `zer0_issuer_configured`
 * (same look, plus the caption). Runs anonymously; no session needed.
 */

const ACCOUNT0_SENTENCE =
  "If you allow account0 (in Zer0), inbox0 passes invoice PDFs from your connected mailboxes to account0 on request — never stored here, never read by inbox0’s AI.";

test.describe('P13 signed-out front door', () => {
  test('the honesty band states the account0 invoice-PDF guarantee', async ({ page }) => {
    await page.goto(APP_URL, { waitUntil: 'domcontentloaded' });
    await assertPageIsStyled(page);
    const band = page.getByTestId('honesty-account0');
    await expect(band).toBeVisible();
    // Normalize the typographic apostrophe so ' and ’ both match.
    const text = ((await band.textContent()) ?? '').replace(/\s+/g, ' ').replace(/[’']/g, "'").trim();
    expect(text).toBe(ACCOUNT0_SENTENCE.replace(/[’']/g, "'"));
  });

  test('the sign-in button routes via Zer0 exactly when the backend has Zer0 configured', async ({
    page,
    request,
  }) => {
    const health = await request.get('/api/health');
    expect(health.ok(), 'GET /api/health must answer through the frontend proxy').toBeTruthy();
    const body = (await health.json()) as { data?: { zer0_issuer_configured?: boolean } };
    const viaZer0 = body.data?.zer0_issuer_configured === true;

    await page.goto(APP_URL, { waitUntil: 'domcontentloaded' });
    const signIn = page.getByRole('link', { name: /sign in with google/i });
    await expect(signIn).toBeVisible();
    await expect(signIn).toHaveAttribute('href', viaZer0 ? '/auth/zer0/login' : '/auth/google/login');

    const caption = page.getByText('One Google sign-in for all smallTech agents', { exact: true });
    if (viaZer0) await expect(caption).toBeVisible();
    else await expect(caption).toHaveCount(0);
  });
});
