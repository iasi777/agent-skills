"""Offline unit tests for account-registry check.py and discover.py."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

SKILL_DIR = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = SKILL_DIR / "scripts" / "check.py"
DISCOVER_SCRIPT = SKILL_DIR / "scripts" / "discover.py"
ASSETS_DIR = SKILL_DIR / "assets"

try:
    import yaml  # type: ignore[import-not-found]
    HAS_YAML = True
except ImportError:
    HAS_YAML = False


def run_script(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def sample_profiles() -> dict:
    return {
        "profiles": {
            "US-demo": {
                "region": "US",
                "persona": "Primary US browser persona",
                "root_identities": ["google:us-demo"],
                "guardrails": {"no_cloak_stop": True, "no_cross_login": True},
            },
            "KR-demo": {
                "region": "KR",
                "persona": "KR daily check-in persona",
                "guardrails": {"no_cloak_stop": False},
            },
        }
    }


def sample_accounts() -> dict:
    return {
        "accounts": [
            {
                "id": "site-kr",
                "service": "demo-site",
                "domains": ["site.example.com"],
                "cloak_profile": "KR-demo",
                "role": "primary",
                "auth_mode": "cookie_session",
                "vault_ref": "hermes-sites / demo-site",
                "mailbox_ref": "inbox.json",
                "tags": ["checkin"],
                "status": "active",
                "verified_at": "2026-12-09",
            },
            {
                "id": "api-only",
                "service": "demo-api",
                "domains": ["api.example.com"],
                "cloak_profile": None,
                "auth_mode": "api_key",
                "vault_ref": "hermes-api / demo-api",
                "status": "active",
            },
        ]
    }


def write_json_registry(tmpdir: Path, profiles: dict, accounts: dict) -> None:
    (tmpdir / "profiles.json").write_text(json.dumps(profiles, indent=2), encoding="utf-8")
    (tmpdir / "accounts.json").write_text(json.dumps(accounts, indent=2), encoding="utf-8")


class CheckScriptTests(unittest.TestCase):
    def test_help_exits_zero(self) -> None:
        res = run_script(CHECK_SCRIPT, "--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("--check-cloak", res.stdout)

    def test_valid_json_registry_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            write_json_registry(tdir, sample_profiles(), sample_accounts())
            res = run_script(CHECK_SCRIPT, "--dir", str(tdir), "--json")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            report = json.loads(res.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["profile_count"], 2)
            self.assertEqual(report["account_count"], 2)

    @unittest.skipUnless(HAS_YAML, "PyYAML not installed")
    def test_example_yaml_assets_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            (tdir / "profiles.yaml").write_text(
                (ASSETS_DIR / "profiles.example.yaml").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (tdir / "accounts.yaml").write_text(
                (ASSETS_DIR / "accounts.example.yaml").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            res = run_script(CHECK_SCRIPT, "--dir", str(tdir), "--json")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            report = json.loads(res.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["profile_count"], 2)
            self.assertEqual(report["account_count"], 3)

    def test_missing_files_return_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = run_script(CHECK_SCRIPT, "--dir", tmp)
            self.assertEqual(res.returncode, 2)

    def test_schema_errors_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            accounts = sample_accounts()
            accounts["accounts"].append(
                {
                    "id": "site-kr",
                    "service": "bad",
                    "domains": ["https://Bad.Example/path"],
                    "cloak_profile": "NO-SUCH-PROFILE",
                    "auth_mode": "magic",
                    "status": "unknown",
                    "mailbox_ref": "../escape.json",
                    "verified_at": "2026-02-30",
                }
            )
            write_json_registry(tdir, sample_profiles(), accounts)
            res = run_script(CHECK_SCRIPT, "--dir", str(tdir), "--json")
            self.assertEqual(res.returncode, 1)
            report = json.loads(res.stdout)
            joined = "\n".join(report["errors"])
            self.assertIn("duplicate account id", joined)
            self.assertIn("invalid lowercase hostname", joined)
            self.assertIn("NO-SUCH-PROFILE", joined)
            self.assertIn("auth_mode", joined)
            self.assertIn("status", joined)
            self.assertIn("path traversal", joined)
            self.assertIn("verified_at", joined)

    def test_secret_guard_blocks_keys_and_values_without_echoing_even_in_validated_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            accounts = sample_accounts()
            fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
            fake_sk = "sk-proj-1234567890abcdefghijklmnop"
            fake_ghp = "ghp_1234567890abcdefghij1234567890"
            accounts["accounts"][0]["domains"] = [fake_jwt]
            accounts["accounts"][0]["auth_mode"] = fake_sk
            accounts["accounts"][0]["mailbox_ref"] = fake_ghp
            accounts["accounts"][1]["password"] = "hunter2"
            write_json_registry(tdir, sample_profiles(), accounts)
            res = run_script(
                CHECK_SCRIPT,
                "--dir",
                str(tdir),
                "--check-mailboxes",
                "--mailboxes-dir",
                str(tdir),
                "--json",
            )
            self.assertEqual(res.returncode, 1)
            combined = res.stdout + res.stderr
            self.assertNotIn(fake_jwt, combined)
            self.assertNotIn(fake_sk, combined)
            self.assertNotIn(fake_ghp, combined)
            self.assertNotIn("hunter2", combined)
            report = json.loads(res.stdout)
            joined = "\n".join(report["errors"])
            self.assertIn("jwt_token", joined)
            self.assertIn("sk_api_key", joined)
            self.assertIn("github_token", joined)
            self.assertIn("forbidden secret key name", joined)

    def test_cloak_drift_check_detects_missing_and_unregistered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            write_json_registry(tdir, sample_profiles(), sample_accounts())
            mock_cli = tdir / "mock_cloak.py"
            mock_cli.write_text(
                'import json; print(json.dumps({"profiles": [{"name": "KR-demo", "status": "running"}, {"name": "JP-new", "status": "stopped"}]}))\n',
                encoding="utf-8",
            )
            cmd = f"{sys.executable} {mock_cli}"
            res = run_script(CHECK_SCRIPT, "--dir", str(tdir), "--check-cloak", "--cloak-cmd", cmd, "--json")
            self.assertEqual(res.returncode, 1)
            report = json.loads(res.stdout)
            self.assertEqual(report["external"]["cloak"]["missing_in_cloak"], ["US-demo"])
            self.assertEqual(report["external"]["cloak"]["unregistered_in_registry"], ["JP-new"])
            self.assertTrue(any("JP-new" in w for w in report["warnings"]))

    def test_cloak_check_fails_closed_when_command_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            write_json_registry(tdir, sample_profiles(), sample_accounts())
            fail_cli = tdir / "fail_cloak.py"
            fail_cli.write_text("import sys; sys.exit(4)\n", encoding="utf-8")
            cmd = f"{sys.executable} {fail_cli}"
            res = run_script(CHECK_SCRIPT, "--dir", str(tdir), "--check-cloak", "--cloak-cmd", cmd, "--json")
            self.assertEqual(res.returncode, 1)
            report = json.loads(res.stdout)
            self.assertFalse(report["ok"])
            self.assertEqual(report["external"]["cloak"]["reason"], "exit_4")

    def test_mailbox_check_fails_closed_when_dir_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            write_json_registry(tdir, sample_profiles(), sample_accounts())
            res = run_script(
                CHECK_SCRIPT,
                "--dir",
                str(tdir),
                "--check-mailboxes",
                "--mailboxes-dir",
                str(tdir / "missing-mailboxes"),
                "--json",
            )
            self.assertEqual(res.returncode, 1)
            report = json.loads(res.stdout)
            self.assertFalse(report["ok"])
            self.assertEqual(report["external"]["mailboxes"]["reason"], "dir_not_found")

    def test_mailbox_and_annotated_checkin_drift_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            write_json_registry(tdir, sample_profiles(), sample_accounts())
            mb_dir = tdir / "mailboxes"
            mb_dir.mkdir()
            (mb_dir / "inbox.json").write_text("{}", encoding="utf-8")

            checkin_py = tdir / "checkin.py"
            checkin_py.write_text(
                'PROFILES: dict[str, list[str]] = {"KR-demo": ["demo-site", "missing-site"]}\n',
                encoding="utf-8",
            )
            res = run_script(
                CHECK_SCRIPT,
                "--dir",
                str(tdir),
                "--check-mailboxes",
                "--mailboxes-dir",
                str(mb_dir),
                "--check-checkin",
                str(checkin_py),
                "--json",
            )
            self.assertEqual(res.returncode, 1)
            report = json.loads(res.stdout)
            self.assertEqual(report["external"]["mailboxes"]["missing"], [])
            self.assertEqual(
                report["external"]["checkin"]["missing_in_registry"],
                ["KR-demo:missing-site"],
            )


class DiscoverScriptTests(unittest.TestCase):
    def test_help_exits_zero(self) -> None:
        res = run_script(DISCOVER_SCRIPT, "--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("--cloak-data-dir", res.stdout)

    def test_readonly_discovery_minimal_schema_per_profile_error_and_no_preferences(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            cb_dir = tdir / "cloak"
            pid_ok = "11111111-1111-1111-1111-111111111111"
            pid_bad = "22222222-2222-2222-2222-222222222222"
            pdefault_ok = cb_dir / "profiles" / pid_ok / "Default"
            pdefault_bad = cb_dir / "profiles" / pid_bad / "Default"
            (pdefault_ok / "Network").mkdir(parents=True)
            (pdefault_bad / "Network").mkdir(parents=True)

            # Minimal profiles.db with only required id & name columns
            pdb = sqlite3.connect(cb_dir / "profiles.db")
            pdb.execute("CREATE TABLE profiles (id TEXT, name TEXT)")
            pdb.execute("INSERT INTO profiles VALUES (?, ?)", (pid_ok, "US-demo"))
            pdb.execute("INSERT INTO profiles VALUES (?, ?)", (pid_bad, "KR-broken"))
            pdb.commit()
            pdb.close()

            # Preferences file that discover.py MUST ignore (no personal email emitted)
            (pdefault_ok / "Preferences").write_text(
                json.dumps({"account_info": [{"email": "private-person@example.net"}]}),
                encoding="utf-8",
            )

            # Healthy Cookies DB
            cdb = sqlite3.connect(pdefault_ok / "Network" / "Cookies")
            cdb.execute(
                "CREATE TABLE cookies (host_key TEXT, value TEXT, encrypted_value BLOB, is_persistent INT, is_httponly INT, last_access_utc INT)"
            )
            cdb.execute(
                "INSERT INTO cookies VALUES ('.app.example.org', 'TOPSECRET', X'DEADBEEF', 1, 1, 100)"
            )
            cdb.execute(
                "INSERT INTO cookies VALUES ('.doubleclick.net', 'ADSECRET', X'CAFE', 1, 1, 200)"
            )
            cdb.commit()
            cdb.close()

            # Corrupt Cookies DB in second profile must not abort whole scan
            (pdefault_bad / "Network" / "Cookies").write_bytes(b"not a sqlite database")

            # Synthetic mailbox file containing jwt that must NEVER appear in output
            mb_dir = tdir / "mailboxes"
            mb_dir.mkdir()
            (mb_dir / "demo.json").write_text(
                json.dumps({"address": "demo@example.com", "jwt": "SUPER_SECRET_JWT"}),
                encoding="utf-8",
            )

            # Annotated checkin file
            checkin_py = tdir / "checkin.py"
            checkin_py.write_text(
                'PROFILES: dict[str, list[str]] = {"US-demo": ["demo-site"]}\n',
                encoding="utf-8",
            )

            res = run_script(
                DISCOVER_SCRIPT,
                "--cloak-data-dir",
                str(cb_dir),
                "--mailboxes-dir",
                str(mb_dir),
                "--checkin-file",
                str(checkin_py),
                "--json",
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn("TOPSECRET", res.stdout)
            self.assertNotIn("SUPER_SECRET_JWT", res.stdout)
            self.assertNotIn("private-person@example.net", res.stdout)
            data = json.loads(res.stdout)
            by_name = {p["name"]: p for p in data["profiles"]}
            self.assertEqual(set(by_name.keys()), {"US-demo", "KR-broken"})
            self.assertEqual(
                [d["domain"] for d in by_name["US-demo"]["strong_domains"]],
                ["example.org"],
            )
            self.assertEqual(by_name["US-demo"]["filtered_noise_hosts"], 1)
            self.assertIn("cookie_error", by_name["KR-broken"])
            self.assertEqual(data["mailboxes"], [{"file": "demo.json", "address": "demo@example.com"}])
            self.assertEqual(data["checkin_profiles"], {"US-demo": ["demo-site"]})


if __name__ == "__main__":
    unittest.main()
