# Capability: Multiple Gmail Mailboxes per Person

## What It Does
A signed-in person connects several Gmail mailboxes (e.g. `tools@smalltech.in`, `admin@smalltech.in`, later
`sai@smalltech.in`), each through its own Google consent with inbox0's own Google OAuth client, so the invoice finder
can search all of them.

Part of the GST invoice pack (cross-repo P13; master plan: account0 `spec/roadmap.md` › P12–P16).

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Signed-in person (tenant + Zer0 `sub`) | session | [zer0-signin](zer0-signin.md) (or the legacy Google sign-in) | yes |
| Purpose | `primary` (triage: read + labels) or `invoices` (read-only) | "Connect mailbox" button | yes |
| Google consent code | string | Google redirect | yes |

## Outputs
| Output | Type | Destination |
|---|---|---|
| `gmail_accounts` row per mailbox (encrypted refresh token, purpose, status) | record | [data.md](../data.md) |
| Mailbox list with status `connected` / `needs_reconnect` | API + dashboard section | [ui.md](../ui.md) › Mailboxes |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Google OAuth 2.0 | authorization code (+ PKCE), `access_type=offline`, `prompt=consent select_account`; token refresh; revoke on disconnect | the mailbox shows "Reconnect"; never a traceback |
| Google userinfo (`openid email`) | read the mailbox address the person consented with | connect fails with "Google did not return an email address" |

## Business Rules
- Scopes: `primary` = `openid email gmail.modify` (unchanged triage scope); `invoices` = `openid email
  gmail.readonly`. A mailbox already connected as `primary` also serves the invoice finder.
- One person may connect any number of mailboxes; the same address connected again by the same person updates the
  token (no duplicate row). The same address may be connected by two different people (each holds their own token).
- Exactly one `primary` mailbox per person drives "Clean my inbox"; triage never runs on `invoices` mailboxes.
  Existing users' single mailbox becomes their `primary` (migration).
- Each mailbox's status is independent: a revoked token flips only that mailbox to `needs_reconnect`; the finder skips
  it and reports it by name.
- Disconnect revokes the token at Google and deletes the row (and its candidate metadata).
- Mailboxes belong to the person within one tenant; another tenant member never sees or searches them.
- The OAuth `state` is single-use, 10 minutes, bound to the session.

## Success Criteria
- [ ] With the fake Google OAuth server, a person connects two `invoices` mailboxes and sees both `connected`.
- [ ] Reconnecting the same address replaces the token; the list still has two rows.
- [ ] A refresh failure on one mailbox marks only that one `needs_reconnect`.
- [ ] A second person in the same tenant lists 0 mailboxes (isolation test).
- [ ] An existing pre-migration user keeps their mailbox as `primary` and "Clean my inbox" still works.

> **Assumed:** the Google OAuth consent screen is "Internal" to the smallTech Workspace (or the mailboxes are test
> users). Client companies on another Workspace need either app verification for the restricted Gmail scopes or
> domain-wide delegation (account0 capabilities C23, later). In "External / Testing" mode Google expires refresh
> tokens after 7 days — the mailbox then shows "Reconnect".
> **Assumed:** `invoices` mailboxes ask only `gmail.readonly` (least privilege); inbox0 never writes to them.
