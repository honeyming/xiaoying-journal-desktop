# Security policy

This repository is the generic self-hosted journal service for Xiaoying
Journal. It must not contain personal journal data, tokens, signing material
or maintainer server defaults.

Report vulnerabilities through GitHub Security Advisories. Do not post real
journal content, credentials, database files, media or full logs in public
issues.

## Defaults

- The service binds to `127.0.0.1` by default.
- `/v1/journal/view` is restricted to loopback clients because the page embeds
  the local API token.
- Other clients use `Authorization: Bearer <token>` against `/v1/journal/*`.
- Users may replace the generated token with `XIAOYING_JOURNAL_TOKEN`.
- Pairing codes are one-time, expire after 30–600 seconds (default 120), and
  are stored only as SHA-256 digests.
- A paired device receives its own random token. Only its SHA-256 digest is
  stored in `devices.json`; revoking a device deletes that digest.
- Pairing administration is limited to loopback clients that also present the
  desktop master token. Device tokens cannot create invites or manage peers.
- Exposing the service beyond the local machine requires the user's own
  Tailscale or authenticated HTTPS boundary.
