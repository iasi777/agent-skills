#!/usr/bin/env python3
"""Validate an account-registry directory and optionally check external drift.

Requires only Python 3.10+ stdlib for JSON registries; PyYAML is imported only
when loading .yaml/.yml files.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import datetime
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any

from _checkin import parse_checkin_profiles

PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ACCOUNT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
DOMAIN_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$"
)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

ALLOWED_PROFILE_KEYS = {"persona", "region", "root_identities", "guardrails", "notes"}
ALLOWED_GUARDRAIL_KEYS = {"no_cloak_stop", "no_cross_login", "notes"}
ALLOWED_ACCOUNT_KEYS = {
    "id",
    "service",
    "domains",
    "cloak_profile",
    "role",
    "aliases",
    "auth_mode",
    "sso_via",
    "vault_ref",
    "mailbox_ref",
    "tags",
    "status",
    "notes",
    "verified_at",
}
REQUIRED_ACCOUNT_KEYS = {
    "id",
    "service",
    "domains",
    "cloak_profile",
    "auth_mode",
    "status",
}
ALLOWED_AUTH_MODES = {
    "cookie_session",
    "google_sso",
    "oauth",
    "password",
    "api_key",
    "api_key_and_session",
    "phone_sms",
    "mixed",
}
ALLOWED_STATUSES = {"active", "needs_login", "disabled", "archived"}

FORBIDDEN_SECRET_KEYS = {
    "password",
    "passwd",
    "pwd",
    "secret",
    "totp",
    "totp_secret",
    "otp_secret",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "auth_token",
    "token",
    "jwt",
    "cookie",
    "cookies",
    "session_cookie",
    "private_key",
    "master_password",
    "client_secret",
    "recovery_code",
}

SECRET_VALUE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("private_key_pem", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("otpauth_uri", re.compile(r"otpauth://", re.IGNORECASE)),
    ("bearer_header", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)),
    ("sk_api_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("cloak_license_key", re.compile(r"\bcb_[A-Za-z0-9_-]{16,}\b")),
    (
        "inline_secret_assignment",
        re.compile(r"\b(?:password|passwd|totp_secret|api_key|secret_key|auth_token)\s*[:=]\s*\S+", re.IGNORECASE),
    ),
]


class InputError(Exception):
    """Missing, unreadable, or unparseable registry file (exit code 2)."""


@dataclass
class Diagnostics:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def promote_warnings(self) -> None:
        if self.warnings:
            self.errors.extend(f"[strict] {w}" for w in self.warnings)
            self.warnings.clear()


def resolve_registry_file(base_dir: Path, stem: str) -> Path:
    candidates = [base_dir / f"{stem}{ext}" for ext in (".yaml", ".yml", ".json")]
    found = [p for p in candidates if p.is_file()]
    if not found:
        names = ", ".join(p.name for p in candidates)
        raise InputError(f"Missing {stem} registry file in {base_dir} (expected one of: {names})")
    if len(found) > 1:
        names = ", ".join(p.name for p in found)
        raise InputError(f"Ambiguous {stem} registry files in {base_dir}: {names}")
    return found[0]


def load_data(path: Path) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"Cannot read {path}: {exc}") from exc
    if path.suffix == ".json":
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise InputError(f"Invalid JSON in {path}: {exc}") from exc
    if path.suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError as exc:
            raise InputError(
                f"PyYAML is required to read {path.name}; install PyYAML or store the registry as .json"
            ) from exc
        try:
            return yaml.safe_load(raw)
        except Exception as exc:
            raise InputError(f"Invalid YAML in {path}: {exc}") from exc
    raise InputError(f"Unsupported registry extension: {path}")


def scan_secrets(obj: Any, path: str, diag: Diagnostics) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            key_str = str(key)
            child_path = f"{path}.{key_str}" if path else key_str
            if key_str.lower() in FORBIDDEN_SECRET_KEYS:
                diag.error(f"{child_path}: forbidden secret key name")
            scan_secrets(value, child_path, diag)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            scan_secrets(item, f"{path}[{idx}]", diag)
    elif isinstance(obj, str):
        for rule_name, pattern in SECRET_VALUE_PATTERNS:
            if pattern.search(obj):
                diag.error(f"{path}: suspected secret value matched ({rule_name})")


def _check_str_list(value: Any, path: str, diag: Diagnostics, *, non_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        diag.error(f"{path}: expected list of non-empty strings")
        return []
    if non_empty and not value:
        diag.error(f"{path}: must not be empty")
    return value


def validate_profiles(data: Any, diag: Diagnostics) -> dict[str, dict[str, Any]]:
    if not isinstance(data, dict):
        diag.error("profiles file: top-level value must be a mapping")
        return {}
    extra_top = sorted(set(data.keys()) - {"profiles"})
    if extra_top:
        diag.error(f"profiles file: unknown top-level keys: {', '.join(extra_top)}")
    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        diag.error("profiles: must be a non-empty mapping")
        return {}

    validated: dict[str, dict[str, Any]] = {}
    for name, entry in raw_profiles.items():
        if not isinstance(name, str) or not PROFILE_NAME_RE.fullmatch(name):
            diag.error("profiles: invalid profile name entry")
            continue
        p_path = f"profiles.{name}"
        if not isinstance(entry, dict):
            diag.error(f"{p_path}: entry must be a mapping")
            continue
        extra = sorted(set(entry.keys()) - ALLOWED_PROFILE_KEYS)
        if extra:
            diag.error(f"{p_path}: unknown keys: {', '.join(extra)}")
        persona = entry.get("persona")
        if not isinstance(persona, str) or not persona.strip():
            diag.error(f"{p_path}.persona: required non-empty string")
        if "region" in entry and entry["region"] is not None:
            if not isinstance(entry["region"], str) or not entry["region"].strip():
                diag.error(f"{p_path}.region: expected non-empty string or null")
        if "root_identities" in entry and entry["root_identities"] is not None:
            _check_str_list(entry["root_identities"], f"{p_path}.root_identities", diag)
        if "guardrails" in entry and entry["guardrails"] is not None:
            gr = entry["guardrails"]
            if not isinstance(gr, dict):
                diag.error(f"{p_path}.guardrails: expected mapping")
            else:
                extra_gr = sorted(set(gr.keys()) - ALLOWED_GUARDRAIL_KEYS)
                if extra_gr:
                    diag.error(f"{p_path}.guardrails: unknown keys: {', '.join(extra_gr)}")
                for flag in ("no_cloak_stop", "no_cross_login"):
                    if flag in gr and type(gr[flag]) is not bool:
                        diag.error(f"{p_path}.guardrails.{flag}: expected boolean")
                if "notes" in gr and gr["notes"] is not None and not isinstance(gr["notes"], str):
                    diag.error(f"{p_path}.guardrails.notes: expected string")
        if "notes" in entry and entry["notes"] is not None and not isinstance(entry["notes"], str):
            diag.error(f"{p_path}.notes: expected string")
        validated[name] = entry
    return validated


def _valid_iso_date(value: Any) -> bool:
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return True
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return False
    try:
        datetime.date.fromisoformat(value)
        return True
    except ValueError:
        return False


def validate_accounts(
    data: Any, profiles: dict[str, dict[str, Any]], diag: Diagnostics
) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        diag.error("accounts file: top-level value must be a mapping")
        return []
    extra_top = sorted(set(data.keys()) - {"accounts"})
    if extra_top:
        diag.error(f"accounts file: unknown top-level keys: {', '.join(extra_top)}")
    raw_accounts = data.get("accounts")
    if not isinstance(raw_accounts, list):
        diag.error("accounts: must be a list")
        return []

    seen_ids: set[str] = set()
    validated: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_accounts):
        a_path = f"accounts[{idx}]"
        if not isinstance(entry, dict):
            diag.error(f"{a_path}: entry must be a mapping")
            continue
        extra = sorted(set(entry.keys()) - ALLOWED_ACCOUNT_KEYS)
        if extra:
            diag.error(f"{a_path}: unknown keys: {', '.join(extra)}")
        missing = sorted(REQUIRED_ACCOUNT_KEYS - set(entry.keys()))
        if missing:
            diag.error(f"{a_path}: missing required keys: {', '.join(missing)}")

        acct_id = entry.get("id")
        if not isinstance(acct_id, str) or not ACCOUNT_ID_RE.fullmatch(acct_id):
            diag.error(f"{a_path}.id: invalid slug (lowercase alphanumeric, dot, dash, underscore)")
        else:
            if acct_id in seen_ids:
                diag.error(f"{a_path}.id: duplicate account id '{acct_id}'")
            seen_ids.add(acct_id)

        service = entry.get("service")
        if not isinstance(service, str) or not service.strip():
            diag.error(f"{a_path}.service: required non-empty string")

        domains = _check_str_list(entry.get("domains"), f"{a_path}.domains", diag, non_empty=True)
        for d_idx, dom in enumerate(domains):
            if not DOMAIN_RE.fullmatch(dom):
                diag.error(
                    f"{a_path}.domains[{d_idx}]: invalid lowercase hostname (omit scheme, path, or whitespace)"
                )

        cp = entry.get("cloak_profile")
        if cp is not None:
            if not isinstance(cp, str) or cp not in profiles:
                if isinstance(cp, str) and PROFILE_NAME_RE.fullmatch(cp):
                    diag.error(f"{a_path}.cloak_profile: '{cp}' is not defined in profiles")
                else:
                    diag.error(f"{a_path}.cloak_profile: invalid or undefined profile reference")

        auth_mode = entry.get("auth_mode")
        if auth_mode not in ALLOWED_AUTH_MODES:
            diag.error(
                f"{a_path}.auth_mode: invalid value; allowed: {sorted(ALLOWED_AUTH_MODES)}"
            )

        status = entry.get("status")
        if status not in ALLOWED_STATUSES:
            diag.error(f"{a_path}.status: invalid value; allowed: {sorted(ALLOWED_STATUSES)}")

        for opt_str in ("role", "sso_via", "vault_ref", "notes"):
            if opt_str in entry and entry[opt_str] is not None:
                if not isinstance(entry[opt_str], str):
                    diag.error(f"{a_path}.{opt_str}: expected string or null")

        if "mailbox_ref" in entry and entry["mailbox_ref"] is not None:
            mb = entry["mailbox_ref"]
            if not isinstance(mb, str) or not mb.strip():
                diag.error(f"{a_path}.mailbox_ref: expected non-empty filename or null")
            elif "/" in mb or "\\" in mb or mb in (".", "..") or ".." in mb:
                diag.error(f"{a_path}.mailbox_ref: must be a plain filename without path traversal")

        for opt_list in ("aliases", "tags"):
            if opt_list in entry and entry[opt_list] is not None:
                _check_str_list(entry[opt_list], f"{a_path}.{opt_list}", diag)

        if "verified_at" in entry and entry["verified_at"] is not None:
            if not _valid_iso_date(entry["verified_at"]):
                diag.error(f"{a_path}.verified_at: expected YYYY-MM-DD calendar date")

        validated.append(entry)
    return validated


def detect_cloak_command(explicit_cmd: str | None) -> list[str] | None:
    if explicit_cmd:
        return shlex.split(explicit_cmd)
    if os.environ.get("HERMES_HOME") and shutil.which("cloak-browser"):
        return ["cloak-browser", "cloak-status"]
    if shutil.which("agent-browser"):
        return ["agent-browser", "cloak-profiles"]
    if shutil.which("cloak-browser"):
        return ["cloak-browser", "cloak-status"]
    return None


def check_cloak_drift(
    profiles: dict[str, dict[str, Any]],
    cloak_cmd: str | None,
    diag: Diagnostics,
) -> dict[str, Any]:
    cmd = detect_cloak_command(cloak_cmd)
    if not cmd:
        diag.error(
            "cloak drift check failed: neither cloak-browser nor agent-browser found on PATH (pass --cloak-cmd to override)"
        )
        return {"checked": False, "reason": "command_not_found"}
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        diag.error(f"cloak drift check unavailable ({type(exc).__name__}): {' '.join(cmd)}")
        return {"checked": False, "reason": type(exc).__name__}
    if proc.returncode != 0:
        diag.error(f"cloak command exited {proc.returncode}: {' '.join(cmd)}")
        return {"checked": False, "reason": f"exit_{proc.returncode}"}
    try:
        payload = json.loads(proc.stdout)
        live_list = payload.get("profiles") if isinstance(payload, dict) else None
        if not isinstance(live_list, list):
            raise ValueError("missing profiles list")
        live_names = {
            item["name"]
            for item in live_list
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
    except (ValueError, json.JSONDecodeError) as exc:
        diag.error(f"cloak command returned unexpected JSON: {exc}")
        return {"checked": False, "reason": "invalid_json"}

    reg_names = set(profiles.keys())
    missing = sorted(reg_names - live_names)
    unregistered = sorted(live_names - reg_names)
    for name in missing:
        diag.error(f"cloak drift: registered profile '{name}' does not exist in CloakBrowser")
    for name in unregistered:
        diag.warn(f"cloak drift: live CloakBrowser profile '{name}' is not registered in profiles")
    return {
        "checked": True,
        "command": cmd,
        "missing_in_cloak": missing,
        "unregistered_in_registry": unregistered,
    }


def check_mailbox_drift(
    accounts: list[dict[str, Any]],
    mailboxes_dir: Path,
    diag: Diagnostics,
) -> dict[str, Any]:
    refs = sorted(
        {
            acct["mailbox_ref"]
            for acct in accounts
            if isinstance(acct.get("mailbox_ref"), str)
            and acct["mailbox_ref"].strip()
            and "/" not in acct["mailbox_ref"]
            and "\\" not in acct["mailbox_ref"]
            and ".." not in acct["mailbox_ref"]
        }
    )
    if not refs:
        return {"checked": True, "checked_count": 0, "missing": []}
    if not mailboxes_dir.is_dir():
        diag.error(f"mailbox drift: directory not found ({mailboxes_dir})")
        return {"checked": False, "reason": "dir_not_found", "missing": refs}
    missing = [ref for ref in refs if not (mailboxes_dir / ref).is_file()]
    for ref in missing:
        diag.error(f"mailbox drift: referenced file '{ref}' not found in {mailboxes_dir}")
    return {"checked": True, "checked_count": len(refs), "missing": missing}


def check_checkin_drift(
    accounts: list[dict[str, Any]],
    checkin_path: Path,
    diag: Diagnostics,
) -> dict[str, Any]:
    if not checkin_path.is_file():
        diag.error(f"checkin drift: script not found ({checkin_path})")
        return {"checked": False, "reason": "file_not_found"}
    try:
        script_map = parse_checkin_profiles(checkin_path, required=True)
    except (OSError, SyntaxError, ValueError) as exc:
        diag.error(f"checkin drift: failed to parse PROFILES from {checkin_path}: {exc}")
        return {"checked": False, "reason": "parse_error"}

    checkin_accounts = [
        acct
        for acct in accounts
        if "checkin" in (acct.get("tags") or [])
        and acct.get("status") in ("active", "needs_login")
        and isinstance(acct.get("cloak_profile"), str)
    ]

    matched_account_ids: set[str] = set()
    missing_in_registry: list[str] = []
    for profile, sites in sorted(script_map.items()):
        for site in sites:
            site_l = site.lower()
            found = False
            for acct in checkin_accounts:
                if acct.get("cloak_profile") != profile:
                    continue
                keys = {
                    str(acct.get("service", "")).lower(),
                    str(acct.get("id", "")).lower(),
                    *(str(a).lower() for a in (acct.get("aliases") or [])),
                }
                if site_l in keys:
                    found = True
                    matched_account_ids.add(str(acct["id"]))
                    break
            if not found:
                missing_in_registry.append(f"{profile}:{site}")
                diag.error(
                    f"checkin drift: {profile}/{site} exists in {checkin_path.name} but has no active checkin account in registry"
                )

    extra_in_registry = sorted(
        f"{acct['cloak_profile']}:{acct['id']}"
        for acct in checkin_accounts
        if str(acct["id"]) not in matched_account_ids
    )
    for item in extra_in_registry:
        diag.warn(
            f"checkin drift: registry checkin account '{item}' is not listed in {checkin_path.name} PROFILES"
        )

    return {
        "checked": True,
        "missing_in_registry": missing_in_registry,
        "extra_in_registry": extra_in_registry,
    }


def build_parser() -> argparse.ArgumentParser:
    default_dir = os.environ.get("ACCOUNT_REGISTRY_DIR") or str(
        Path.home() / "apps/account-registry"
    )
    parser = argparse.ArgumentParser(
        description="Validate account-registry schema, block secret leakage, and optionally audit external drift."
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path(default_dir),
        help="Registry directory containing profiles.{yaml,json} and accounts.{yaml,json} (default: $ACCOUNT_REGISTRY_DIR or ~/apps/account-registry)",
    )
    parser.add_argument(
        "--check-cloak",
        action="store_true",
        help="Compare registered profiles against live CloakBrowser profiles via cloak-browser/agent-browser",
    )
    parser.add_argument(
        "--cloak-cmd",
        default=None,
        help="Explicit command returning JSON {profiles:[{name:...}]} for --check-cloak",
    )
    parser.add_argument(
        "--check-mailboxes",
        action="store_true",
        help="Verify referenced mailbox_ref filenames exist (existence only, never reads contents)",
    )
    parser.add_argument(
        "--mailboxes-dir",
        type=Path,
        default=Path.home() / ".cf-temp-mail/mailboxes",
        help="Directory for --check-mailboxes (default: ~/.cf-temp-mail/mailboxes)",
    )
    parser.add_argument(
        "--check-checkin",
        type=Path,
        default=None,
        help="Optional checkin.py path whose literal PROFILES dict is compared against checkin-tagged accounts",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings (unregistered live Cloak profiles, extra checkin entries) as errors",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON report to stdout",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        profiles_file = resolve_registry_file(args.dir, "profiles")
        accounts_file = resolve_registry_file(args.dir, "accounts")
        profiles_raw = load_data(profiles_file)
        accounts_raw = load_data(accounts_file)
    except InputError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    diag = Diagnostics()
    scan_secrets(profiles_raw, "profiles_file", diag)
    scan_secrets(accounts_raw, "accounts_file", diag)

    profiles: dict[str, dict[str, Any]] = {}
    accounts: list[dict[str, Any]] = []
    external: dict[str, Any] = {}

    # Stop immediately on secret leakage so downstream validation/drift checks
    # never touch or format suspected secret strings.
    if not diag.errors:
        profiles = validate_profiles(profiles_raw, diag)
        accounts = validate_accounts(accounts_raw, profiles, diag)
        if args.check_cloak:
            external["cloak"] = check_cloak_drift(profiles, args.cloak_cmd, diag)
        if args.check_mailboxes:
            external["mailboxes"] = check_mailbox_drift(accounts, args.mailboxes_dir, diag)
        if args.check_checkin is not None:
            external["checkin"] = check_checkin_drift(accounts, args.check_checkin, diag)

    if args.strict:
        diag.promote_warnings()

    ok = not diag.errors
    report = {
        "ok": ok,
        "registry_dir": str(args.dir),
        "profiles_file": profiles_file.name,
        "accounts_file": accounts_file.name,
        "profile_count": len(profiles),
        "account_count": len(accounts),
        "errors": diag.errors,
        "warnings": diag.warnings,
        "external": external,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status_label = "OK" if ok else "FAIL"
        print(
            f"{status_label}: {len(profiles)} profiles, {len(accounts)} accounts "
            f"({profiles_file.name}, {accounts_file.name})"
        )
        for w in diag.warnings:
            print(f"WARN: {w}")
        for e in diag.errors:
            print(f"ERROR: {e}")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
