---
name: account-registry
description: "Use when locating which CloakBrowser profile holds an account or website session, checking profile guardrails or multi-account candidates before opening a browser, recording a newly registered or moved account, or auditing registry drift. Not for storing raw passwords, TOTP seeds, API keys, or cookies; delegate secrets to bitwarden-vault and browser control to cloak-browser or agent-browser."
compatibility: "Python 3.10+ (stdlib only for JSON registries; PyYAML required when reading YAML registries)."
metadata:
  version: "1.0.0"
---

# Account Registry

Route agents to the right isolated CloakBrowser profile and credential pointers without coupling to browser, mailbox, or vault internals.

## Registry location and preconditions

- Default registry directory: `$ACCOUNT_REGISTRY_DIR`, falling back to `~/apps/account-registry` (mode `0700`, files `0600`).
- Expected files inside that directory: `profiles.yaml` and `accounts.yaml` (or `.json` equivalents).
- Keep all real account data outside this skill directory. When initializing a new host, copy [assets/profiles.example.yaml](assets/profiles.example.yaml) and [assets/accounts.example.yaml](assets/accounts.example.yaml) into the private registry directory and replace placeholders.
- Read [references/schema.md](references/schema.md) before editing entries, adding new fields, or choosing drift-check flags.

## 1. Lookup before browser or credential actions

1. Search `accounts.yaml` by domain, service name, alias, or tag. Read `profiles.yaml` to verify the resolved profile's persona, root identities, and guardrails.
2. Branch strictly by match count:
   - **One match**: use its `cloak_profile` (or `null` for API-only accounts), `auth_mode`, `status`, `vault_ref`, `mailbox_ref`, and the profile's `guardrails`.
   - **Multiple matches** (same site across multiple profiles) and the user did not explicitly specify the profile or role: **stop and list every candidate** (`id`, `cloak_profile`, `role`, `auth_mode`, `status`, `notes`), then ask the user which one to use. Never pick silently.
   - **Zero matches**: stop and ask the user which profile to use (or check `bitwarden-vault` first if this runtime holds `bitwarden` MCP). Never open or probe multiple CloakBrowser profiles to guess where an account lives.
3. Done when the target profile, authentication mode, and active guardrails are explicit before any browser command or secret lookup runs.

## 2. Execute through existing skills

Keep execution decoupled from this skill:

- **Browser**: hand off to the runtime's installed browser skill (`cloak-browser` in Hermes; `agent-browser` for host agents) using `--cloak-profile <name>`. Obey profile `guardrails`:
  - `no_cloak_stop: true` — leave the browser running; close only temporary tabs you opened.
  - `no_cross_login: true` — keep accounts belonging to other personas out of this profile.
- **Credentials (`NEEDS_LOGIN` or API keys)**: look up `vault_ref` via `bitwarden-vault` only when this runtime has `bitwarden` MCP access. If `bitwarden` is unavailable, `vault_ref` is absent, or login requires interactive SSO/2FA/CAPTCHA, pause and ask the operator to sign in via CloakBrowser KasmVNC (or, from a coordinator profile, dispatch a task to the credential-holding worker profile).
- **Verification mail**: hand off `mailbox_ref` to `cf-temp-mail-agent-mail`.

## 3. Record changes (write-back)

Update the registry whenever you register a new account, move an account to a different profile, or confirm a persistent status change (`needs_login`, `disabled`, `archived`):

1. Edit `accounts.yaml` (and `profiles.yaml` if a profile was added or updated) following [references/schema.md](references/schema.md). Store **non-secret pointers only** (`vault_ref`, `mailbox_ref`, `sso_via`); keep passwords, TOTP seeds, API keys, JWTs, and cookies out of the registry.
2. Validate every edit by running the bundled checker from this skill's directory (or by absolute path):
   ```sh
   python3 -B scripts/check.py --dir ~/apps/account-registry
   ```
   Exit `0` confirms valid schema and zero detected secret patterns; exit `1` means validation or secret-guard failure; exit `2` means invalid arguments or missing files.
3. If the registry directory is a local private Git repository, inspect `git diff` and commit locally for audit and rollback.

## 4. Drift audit and cold-start discovery

- **Drift check**: run
  ```sh
  python3 -B scripts/check.py --dir ~/apps/account-registry --check-cloak --check-mailboxes
  ```
  Add `--check-checkin <path>` when a check-in script maintains its own `PROFILES` map. Cloak profile checks invoke the existing `cloak-browser cloak-status` or `agent-browser cloak-profiles` command (no Manager API coupling) and mailbox checks test file existence only.
- **Cold-start or periodic session discovery**: run the strictly read-only scanner `python3 -B scripts/discover.py` (see `--help` for arguments) to summarize profile metadata, filtered cookie root domains (without reading or decrypting cookie values), mailbox filenames, and optional check-in mappings for human review.

## Failure handling and delivery

- If the registry directory is missing, report the expected path and stop rather than inventing profile assignments.
- If `check.py` exits non-zero after an edit, fix the reported schema or secret-pattern errors before finishing; revert broken edits via local `git checkout` if needed.
- In the final reply, state the matched account `id`, `cloak_profile`, action completed, and—when the registry was edited or audited—the `check.py` outcome.
