# Capability: Sign in via Zer0

## What It Does
The dashboard's "Sign in with Google" goes through Zer0 (identity contract v1 part B, zer0 `spec/identity.md`), so one
Google login serves every smallTech agent; Gmail mailboxes are connected separately afterwards
([multi-mailbox](multi-mailbox.md)).

Part of the GST invoice pack (cross-repo P13; master plan: account0 `spec/roadmap.md` › P12–P16).

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Authorization code + `state` | query | Zer0 redirect to `/auth/zer0/callback` | yes |
| ID token claims (`sub`, `tenant`, `roles` for inbox0, `email`, `name`, `picture`, `nonce`) | JWT | Zer0 token endpoint | yes |

## Outputs
| Output | Type | Destination |
|---|---|---|
| inbox0 session cookie (own lifetime, own logout) | signed cookie | browser |
| `users` row keyed by (`zer0_tenant`, `zer0_sub`) | record | [data.md](../data.md) |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Zer0 | discovery, `authorization_endpoint`, `token_endpoint` (client_secret_basic, PKCE S256), JWKS | "Sign-in failed — try again" page (502 for code exchange, 400 for a bad token); never a traceback |

## Business Rules
- Rollout switch (contract B): `AGENT_ZER0_ISSUER` unset → today's Google sign-in unchanged. Set (with
  `AGENT_ZER0_CLIENT_ID` = `inbox0`, `AGENT_ZER0_CLIENT_SECRET`, optional `AGENT_ZER0_TENANT`) → Zer0 is the only
  sign-in; `AGENT_LEGACY_LOGIN=true` keeps the old Google sign-in as break-glass (default false).
- Flow as tools0 `spec/zer0-identity.md` part B: state, nonce, PKCE verifier kept server-side, single use, 10 minutes;
  ID token verified (RS256/JWKS, `iss`, `aud` = client id, `exp`/`iat` 60 s skew, `nonce`, `email_verified`).
- Any role for inbox0 (viewer+) may sign in and connect their own mailboxes; no role → Zer0 itself refuses.
- User matching: (`zer0_tenant`, `zer0_sub`); else, once, an existing pre-Zer0 user with the same verified email and
  no Zer0 link is linked (keeps their mailbox, taxonomy and runs); else a new user.
- inbox0 logout ends its own session only.
- Redirect URI to register at Zer0: `<AGENT_PUBLIC_URL>/auth/zer0/callback` (local `http://localhost:3000/auth/zer0/callback`,
  proxied to the backend like `/auth/google/*`; hosted `https://inbox0.smalltech.in/auth/zer0/callback`).

## Success Criteria
- [ ] Fake Zer0: sign-in sets the session; state mismatch / reuse, nonce mismatch, PKCE mismatch, code exchange
      failure, wrong aud/iss, expired token are each refused with a page, not a traceback.
- [ ] A pre-Zer0 user signing in via Zer0 with the same email keeps their mailbox and runs.
- [ ] With `AGENT_ZER0_ISSUER` unset the Phase 1 Google sign-in test still passes.
