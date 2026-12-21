---
title: Signing in from an app
summary: How a desktop or other native app signs a person in through the browser, with a code and PKCE, and what its tokens may do.
audience: dev
order: 41
covers:
  - server/app_tokens.py
  - server/app_auth_routes.py
  - templates/app_authorize.html
  - server/auth.py::_app_user
  - server/dashboard_authz.py
---

# Signing in from an app

An app such as [MATE Workroom](https://github.com/antiv/mate_workroom), the desktop app,
signs a person in through the system browser, as
OAuth 2.0 for native apps describes (RFC 8252). The person signs in on the usual
login page, with the form or single sign-on, and allows the app. The app gets an
access token and a refresh token that act as that person. Nothing here is specific
to one app: any client that follows the steps below can sign in.

## The flow

1. The app picks a verifier (43–128 characters of `A-Z a-z 0-9 - . _ ~`) and
   listens on a loopback port. It opens the system browser at:

   ```
   GET /auth/app/authorize?response_type=code
       &client_id=mate-desktop
       &redirect_uri=http://127.0.0.1:53682/callback
       &code_challenge=<base64url(SHA-256(verifier)), no padding>
       &code_challenge_method=S256
       &state=<anything, up to 500 characters>
       &device_name=<shown to the person and under Connected apps>
   ```

   - `client_id` is the app's name for itself: lowercase letters, digits and hyphens,
     at most 64. No registration is needed.
   - `redirect_uri` must be `http://127.0.0.1:<port>/...` or `http://[::1]:<port>/...`:
     a port is required, with no user info and no fragment. `localhost` is refused,
     since a hosts file can point it elsewhere. A phone app uses its own address
     instead: see [Phone apps](#phone-apps).
   - Only `S256` is accepted. `device_name` is cut to 100 printable characters and
     defaults to the `client_id`.

   A request that fails a check gets an error page. The browser is never sent to an
   unchecked `redirect_uri`.

2. The request is kept in the dashboard session (`app_authorize`). Someone not signed in
   goes to `/login?redirect=/auth/app/authorize` and comes back to the same request after
   signing in. The query string does not carry it through the login page.

3. The page names the device, the app and the person, with **Allow** and **Deny**. It
   is sent with `X-Frame-Options: DENY`, `Cache-Control: no-store` and
   `Referrer-Policy: no-referrer`. The form carries a nonce from the session. Only the
   signed-in session counts: a Bearer token, an app's included, can't allow an app.
   A `pending` user is sent back with `error=access_denied`.

4. **Allow** sends the browser to `redirect_uri?code=...&state=...` (303); **Deny**
   sends `error=access_denied&state=...`. The code lives 2 minutes.

5. The app exchanges the code:

   ```
   POST /auth/app/token
   grant_type=authorization_code&code=...&redirect_uri=...&client_id=...&code_verifier=...
   ```

   The body may be a form or JSON. The answer, with `Cache-Control: no-store`:

   ```json
   {"access_token": "mate_at_...", "token_type": "Bearer", "expires_in": 3600,
    "refresh_token": "mate_rt_..."}
   ```

   A code works once, also when the attempt fails: the row is deleted before the
   checks. The `client_id` and `redirect_uri` must be the ones of step 1, and the
   verifier's S256 must be the challenge. Errors are OAuth's: 400 with `error`
   (`invalid_request`, `invalid_grant`, `unsupported_grant_type`) and
   `error_description`.

6. Before the access token expires, the app refreshes:

   ```
   POST /auth/app/token
   grant_type=refresh_token&refresh_token=mate_rt_...&client_id=...
   ```

   The answer has a new access token and a new refresh token, and the old ones stop
   working. A refresh token lasts 30 days, so an app used at least once a month stays
   signed in. An app refreshes once at a time: see [Refusals](#refusals).

7. To sign out, the app sends `POST /auth/app/revoke` with `token=` either of its
   tokens. The answer is always 200 (RFC 7009). `DELETE /auth/token` and
   `POST /auth/logout` with the access token sign it out the same way; `/auth/logout`
   then leaves the built-in account's sign-in alone.

The person sees and signs out their apps under **Connected apps** in the user menu
([Connected apps](../user/connected-apps.md)):

- `GET /dashboard/api/apps` lists the caller's own apps, in every workspace, since an
  app is the person's and not a workspace's;
- `DELETE /dashboard/api/apps/{app_id}` signs one out. Any other person's id is 404,
  for a platform administrator too.

`DashboardAuthzMiddleware` allowlists both for non-admins.
`test_cross_workspace.py` lists the first under `ABOUT_THE_CALLER`, and calls the
second with an app of the other workspace's user.


## Phone apps

A phone app has no loopback listener. RFC 8252 gives it two other addresses, and
`app_tokens.valid_redirect` takes both, with no user info and no fragment:

- **Its own scheme** (7.1): `com.example.app:/callback`. The scheme must be one of
  `APP_REDIRECT_SCHEMES`, each a reverse domain name; anything else in the setting is
  ignored. The address names no host, so `com.example.app://host/...` is refused.
  None by default: any app on a phone may register a scheme, so a server allows one only
  when its admin names it. MATE Workroom's phone apps need
  `APP_REDIRECT_SCHEMES=rs.antonijevic.mate.desktop`.
- **A claimed https address** (7.2), an Android App Link or an iOS Universal Link: it
  must be one of `APP_REDIRECT_URLS`, or under one that ends in `/`. None by default.

Everything else is the same: PKCE with `S256`, the page, the code bound to its
`client_id` and `redirect_uri`, and the tokens. Another app on the phone can register
the same scheme. It can't use a code it catches, which needs the verifier, but it can
start a sign-in of its own, as any app on a computer can on loopback. So the page
names the device and the app, and the person allows it.

## What the token is

A request with `Authorization: Bearer mate_at_...` is its person:

- **Roles.** The person's roles at the moment of the request. `get_user_role` gives
  `admin` only to `AUTH_USERNAME` and a user with the `admin` role. Every other
  holder is `user`, unlike a token of `POST /auth/token`, which is always the
  administrator.
- **Workspace.** The one `X-MATE-Workspace` names, else the person's default, as on the
  dashboard (`resolve_workspace`). A token is not bound to one workspace, unlike a
  personal access token. A workspace the person is not a member of is a 404.
- **Where it works:**
  - the dashboard API, through `get_dashboard_auth_user` and `DashboardAuthzMiddleware`;
  - the agent proxy (`/list-apps`, `/apps/...`, `/run_sse`), through `get_auth_user`.
    The proxy treats a member as it treats a single sign-on member: their own user id
    only, and only the agents of the request's workspace;
  - the OpenAI API (`/v1`), through `get_pat_user`, with the same `ALLOWED_API_ROLES`
    check as a personal access token.

`_app_user` in `server/auth.py` looks the token up once per request and keeps the
answer in `request.state.app_user`, and the app's client id in `request.state.app_client`.
`app_client()` gives the client id, which marks the app's runs as `app:<client id>` on the
usage log (see [Where a run came from](run-origin.md)). On the dashboard API and the proxy, a session
cookie on the same request wins over the token, as it does over any Bearer token. `DashboardAuthzMiddleware` reads the caller
off the event loop, since an app token is a database lookup.

The routes an app uses with the token, and `GET /api/client/info`, which tells whether a
server has app sign-in (`app_sign_in` in `features`), are in
[A client's contract](client-contract.md).

## Storage

Migration V063 adds two tables. Both keep SHA-256 hashes only.

| Table | Holds |
|---|---|
| `app_authorization_codes` | a code: its person, `client_id`, `device_name`, `redirect_uri`, challenge, expiry |
| `app_tokens` | one row per signed-in app: `access_hash` and `refresh_hash` with their expiries, `previous_refresh_hash`, `refresh_family` and `refreshed_at` (V064), `created_at`, `last_used_at` |

- `last_used_at` is written at most once a minute.
- Codes past their expiry are deleted when a new code is made. Rows whose refresh token
  has expired are deleted at the next sign-in.
- Signing out deletes the row, whether the app or Connected apps does it.

## Refusals

- **A refresh token used again.** A refresh token is `mate_rt_<family>.<secret>`. The
  family is a random id given at the sign-in and kept in `refresh_family`, the same in
  every refresh token of that sign-in. A refresh is a compare-and-set on
  `refresh_hash`, so of two refreshes with one token, only one succeeds. A token of the
  family that is not the current one, however many refreshes ago it was replaced, means
  someone else holds a copy: the row is deleted, and the audit log records `app.revoke`
  with `"reason": "refresh token reused"`. The one exception is the token just replaced
  (`previous_refresh_hash`) within `REUSE_GRACE_SECONDS` (10) of the refresh
  (`refreshed_at`): the same app refreshing twice at once. That one is refused, and the
  app stays signed in with the tokens the other request got. An app that lost the
  answer to a refresh signs in again. A sign-in made before V064 has no family, and
  signs in again.
- **A person who may no longer sign in.** Every use checks the person
  (`user_allowed`): the built-in account, or a `users` row that is not `pending`.
  Deleting a user on the Users page deletes their apps and codes
  (`delete_for_user`). A token outlives a workspace membership, but the workspace
  check then refuses that workspace.

## Audit

- `app.sign_in` is written on a code exchange.
- `app.revoke` is written on a sign-out, by the app or from Connected apps
  (`"by": "connected apps"`), and on a reused refresh token.

Both have resource type `app`, the row id, and `user_id`, `client_id` and
`device_name` in the details. A refresh is not audited.

## Tests

`shared/test/test_app_sign_in.py` runs the real auth server on the two workspaces of
`test_cross_workspace.py`. It covers:

- the page and its refusals;
- PKCE, the code's single use and its expiry;
- rotation and reuse;
- a member versus an administrator;
- the workspace header on the proxy and `/v1`;
- a user who turns pending or is deleted;
- Connected apps: only the person's own apps are listed and signed out.

The browser test `test_an_app_signs_in_and_is_signed_out` does the whole flow in
Chromium under `CSP_MODE=enforce`. The app's side is a loopback listener on a free
port, and the test signs the app out from the dialog.
