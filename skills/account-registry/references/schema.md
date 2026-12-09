# Account Registry Schema and Scripts

Contents: [Directory layout](#directory-layout) · [profiles.yaml schema](#profilesyaml-schema) · [accounts.yaml schema](#accountsyaml-schema) · [Secret-leakage guard](#secret-leakage-guard) · [Scripts and exit codes](#scripts-and-exit-codes)

## Directory layout

Store the live registry outside the skill package, typically at `~/apps/account-registry` (or `$ACCOUNT_REGISTRY_DIR`):

- Directory mode `0700`; registry files mode `0600`.
- Required files: `profiles.yaml` and `accounts.yaml` (or `profiles.json` and `accounts.json`; do not keep both `.yaml` and `.json` for the same basename).
- Optional: initialize a local-only Git repository (`git init`, no public remote) inside the registry directory for diff audit and instant rollback.

## `profiles.yaml` schema

Top-level key: `profiles` (mapping of exact CloakBrowser profile name -> object).

| Field | Required | Type | Notes |
| --- | --- | --- | --- |
| `persona` | yes | string | Short description of this profile's role and isolation purpose |
| `region` | no | string | Expected region label (e.g. `US`, `KR`, `JP`, `TW`, `local`); informational only |
| `root_identities` | no | list[string] | Non-secret root identity labels signed into this profile (e.g. `google:us-demo`, `forum:us-demo`) |
| `guardrails` | no | object | Allowed keys: `no_cloak_stop` (bool), `no_cross_login` (bool), `notes` (string) |
| `notes` | no | string | Extra non-secret operating notes |

Do not copy volatile runtime fields (`proxy`, `status`, `vnc_ws_port`) into `profiles.yaml`; query those live via the browser skill when needed.

## `accounts.yaml` schema

Top-level key: `accounts` (list of objects).

| Field | Required | Type | Notes |
| --- | --- | --- | --- |
| `id` | yes | string | Unique slug matching `^[a-z0-9][a-z0-9._-]{0,63}$` |
| `service` | yes | string | Canonical service or site name |
| `domains` | yes | list[string] | Non-empty list of lowercase hostnames (no scheme, path, or whitespace) |
| `cloak_profile` | yes | string or `null` | Exact key in `profiles.yaml`, or `null` for API/CLI-only accounts |
| `auth_mode` | yes | enum | One of `cookie_session`, `google_sso`, `oauth`, `password`, `api_key`, `api_key_and_session`, `phone_sms`, `mixed` |
| `status` | yes | enum | One of `active`, `needs_login`, `disabled`, `archived` |
| `role` | no | string | Disambiguation label when multiple accounts exist for one service (e.g. `primary`, `secondary`, `free-tier`, `paid-tier`) |
| `aliases` | no | list[string] | Search keywords or alternate names |
| `sso_via` | no | string | Root identity used for SSO login (e.g. `google:us-demo`) |
| `vault_ref` | no | string or `null` | Pointer to Vaultwarden collection/item name or ID; never a secret value |
| `mailbox_ref` | no | string or `null` | Relative filename under `~/.cf-temp-mail/mailboxes/` (no path traversal) |
| `tags` | no | list[string] | Free-form lowercase tags (e.g. `checkin`, `llm-serve`, `domain`, `sandbox`) |
| `notes` | no | string | Non-secret quotas, quirks, or login hints |
| `verified_at` | no | string | Calendar date `YYYY-MM-DD` when the mapping was last verified |

Unknown top-level or entry keys fail validation so typos are caught immediately.

## Secret-leakage guard

`scripts/check.py` recursively inspects every key and string value:

- **Forbidden key names** (case-insensitive): `password`, `passwd`, `pwd`, `secret`, `totp`, `totp_secret`, `otp_secret`, `api_key`, `apikey`, `access_token`, `refresh_token`, `auth_token`, `token`, `jwt`, `cookie`, `cookies`, `session_cookie`, `private_key`, `master_password`, `client_secret`, `recovery_code`.
- **Forbidden value patterns**: JWTs (`eyJ...`), PEM private keys, `otpauth://` URIs, `Bearer ...` headers, `sk-...`, GitHub tokens (`ghp_`/`gho_`/`github_pat_`), Google API keys (`AIza...`), Slack tokens (`xox...`), Cloak license keys (`cb_...`), and inline `password=...` / `api_key:...` assignments.
- Error reports name only the field path and rule name; matched strings are never echoed.

## Scripts and exit codes

Checked against the target CloakBrowser/Hermes runtime conventions on 2026-12-09. Run from the skill root (or by absolute path). Both scripts support `--help` and require only Python 3.10+ stdlib for JSON files (`PyYAML` is needed only when loading `.yaml`/`.yml`).

### `scripts/check.py`

```sh
python3 -B scripts/check.py [--dir PATH] [--check-cloak] [--cloak-cmd CMD] \
  [--check-mailboxes] [--mailboxes-dir PATH] [--check-checkin PATH] [--strict] [--json]
```

- `--dir`: registry directory (defaults to `$ACCOUNT_REGISTRY_DIR` or `~/apps/account-registry`).
- Secret scanning runs first; if any forbidden key or secret pattern matches, validation stops immediately with exit `1` without echoing matched values.
- `--check-cloak`: compares `profiles` keys against live Cloak profiles obtained by running `--cloak-cmd` (or auto-detected `cloak-browser cloak-status` / `agent-browser cloak-profiles`). Unavailable commands, failed invocations, invalid JSON, or missing registered profiles are errors (exit `1`); unregistered live profiles are warnings unless `--strict` is set.
- `--check-mailboxes`: checks `Path(mailboxes_dir / mailbox_ref).is_file()` without reading file contents. A missing directory or missing referenced file fails with exit `1`.
- `--check-checkin`: statically parses a Python file's module-level `PROFILES = {...}` (plain or type-annotated assignment, via `ast.parse`, no execution) and compares `(profile, site)` entries against accounts tagged `checkin`.
- `--strict`: promotes warnings (such as unregistered live Cloak profiles or extra check-in registry entries) to errors.
- Exit codes: `0` clean; `1` schema, secret-guard, or drift failure; `2` CLI usage or unreadable/missing input file.

### `scripts/discover.py`

```sh
python3 -B scripts/discover.py [--cloak-data-dir PATH] [--mailboxes-dir PATH] \
  [--checkin-file PATH] [--include-noise] [--json]
```

- Strictly read-only (`sqlite3` opened with `mode=ro&immutable=1`).
- Reads Cloak `profiles.db` core columns (`id`, `name`, plus optional `geoip`/`timezone`/`locale` when present) and `Cookies` host-key counts (`value` and `encrypted_value` are never queried; Chromium `Preferences` is not read). Per-profile cookie read errors are reported on that profile without aborting the remaining scan.
- Reads `mailboxes/*.json` only for `address`/`email` (never prints tokens or passwords).
- Exit codes: `0` success; `2` invalid arguments or missing data directory.
