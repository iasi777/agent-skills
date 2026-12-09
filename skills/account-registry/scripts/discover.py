#!/usr/bin/env python3
"""Read-only cold-start discovery helper for CloakBrowser profiles and local clues.

Strictly read-only: opens SQLite databases in immutable read-only mode, never
queries cookie values or encrypted payloads, never reads Chromium Preferences,
and reads only address fields from mailbox JSON files. Pure Python 3.10+ stdlib.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

from _checkin import parse_checkin_profiles

NOISE_DOMAINS = {
    "152media-ssp.com",
    "1rx.io",
    "33across.com",
    "360yield.com",
    "3lift.com",
    "4dex.io",
    "a-mo.net",
    "a-mx.com",
    "ad-stir.com",
    "adform.net",
    "adkernel.com",
    "admanmedia.com",
    "adnxs.com",
    "adroll.com",
    "ads-tinyorbit.com",
    "ads-twitter.com",
    "adsrvr.org",
    "adtdp.com",
    "advolve.io",
    "akamaihd.net",
    "akamaized.net",
    "amazon-adsystem.com",
    "amplitude.com",
    "amx1.net",
    "analytics.twitter.com",
    "appier.net",
    "aralego.com",
    "arkoselabs.com",
    "bannerflow.net",
    "bat.bing.com",
    "bidr.io",
    "bidswitch.net",
    "blismedia.com",
    "bounceexchange.com",
    "bttrack.com",
    "casalemedia.com",
    "cdn.jsdelivr.net",
    "cdnjs.cloudflare.com",
    "challenges.cloudflare.com",
    "clarity.ms",
    "cloudflareinsights.com",
    "cloudfront.net",
    "company-target.com",
    "connectad.io",
    "connatix.com",
    "contextweb.com",
    "cookielaw.org",
    "creativecdn.com",
    "criteo.com",
    "crwdcntrl.net",
    "ctnsnet.com",
    "cxense.com",
    "datadoghq.com",
    "deepintent.com",
    "demdex.net",
    "dianomi.com",
    "dotomi.com",
    "doubleclick.net",
    "e-planning.net",
    "everesttech.net",
    "facebook.net",
    "fastly.net",
    "fbcdn.net",
    "fbthirdpartypixel.com",
    "fontawesome.com",
    "funcaptcha.com",
    "fwmrm.net",
    "google-analytics.com",
    "googleadservices.com",
    "googleapis.com",
    "googlesyndication.com",
    "googletagmanager.com",
    "googleusercontent.com",
    "gravatar.com",
    "gstatic.com",
    "hcaptcha.com",
    "hotjar.com",
    "hs-analytics.net",
    "hs-banner.com",
    "hs-scripts.com",
    "hsforms.com",
    "hubspot.com",
    "id5-sync.com",
    "intentiq.com",
    "intercom.io",
    "intercomcdn.com",
    "ipredictive.com",
    "js.stripe.com",
    "krushmedia.com",
    "krxd.net",
    "kueezrtb.com",
    "ladsp.com",
    "liftdsp.com",
    "lijit.com",
    "linksynergy.com",
    "loopme.me",
    "m.stripe.network",
    "mathtag.com",
    "media.net",
    "mediagotechnology.com",
    "mgid.com",
    "microad.jp",
    "minutemedia-prebid.com",
    "mixpanel.com",
    "ml314.com",
    "moloco.com",
    "newrelic.com",
    "nr-data.net",
    "nrich.ai",
    "octocaptcha.com",
    "onetrust.com",
    "openx.net",
    "optimizely.com",
    "outbrain.com",
    "paypalobjects.com",
    "piano.io",
    "pippio.com",
    "pmbmonetize.live",
    "primis.tech",
    "pubmatic.com",
    "quantserve.com",
    "recaptcha.net",
    "rezync.com",
    "rfihub.com",
    "rkdms.com",
    "rlcdn.com",
    "rtb.mx",
    "rtbscale.com",
    "rubiconproject.com",
    "sc-static.net",
    "scorecardresearch.com",
    "seedtag.com",
    "segment.io",
    "semasio.net",
    "sentry.io",
    "shb-sync.com",
    "simpli.fi",
    "sitescout.com",
    "smaato.net",
    "smartadserver.com",
    "smilewanted.com",
    "socdm.com",
    "sportradarserving.com",
    "stackadapt.com",
    "startappnetwork.com",
    "static.cloudflareinsights.com",
    "stripe.network",
    "stripecdn.com",
    "syncingbridge.com",
    "t.co",
    "t13.io",
    "taboola.com",
    "tapad.com",
    "the-ozone-project.com",
    "tinypass.com",
    "travelaudience.com",
    "tribalfusion.com",
    "trustedstack.com",
    "turn.com",
    "turnstile.cloudflare.com",
    "tynt.com",
    "uncn.jp",
    "unpkg.com",
    "unrulymedia.com",
    "w55c.net",
    "yellowblue.io",
    "ymmobi.com",
    "zucks.net",
}

MULTI_PART_TLDS = {
    "co.id",
    "co.jp",
    "co.kr",
    "co.uk",
    "com.cn",
    "com.hk",
    "com.tw",
    "github.io",
    "ne.jp",
    "net.cn",
    "netlify.app",
    "or.jp",
    "org.cn",
    "org.tw",
    "pages.dev",
    "pp.ua",
    "vercel.app",
    "workers.dev",
    "x10.mx",
}


@dataclass
class DomainStats:
    cookies: int = 0
    persistent: int = 0
    httponly: int = 0
    last_access: int = 0

    def add(self, cookies: int, persistent: int, httponly: int, last_access: int) -> None:
        self.cookies += cookies
        self.persistent += persistent
        self.httponly += httponly
        if last_access > self.last_access:
            self.last_access = last_access

    @property
    def is_strong(self) -> bool:
        return self.httponly > 0 or self.persistent >= 2

    def sort_key(self) -> tuple[bool, bool, int, int]:
        return (self.httponly > 0, self.persistent > 0, self.cookies, self.last_access)


def root_domain(host: str) -> str:
    cleaned = host.lstrip(".").lower()
    parts = cleaned.split(".")
    if len(parts) <= 2 or all(p.isdigit() for p in parts):
        return cleaned
    last2 = ".".join(parts[-2:])
    if last2 in MULTI_PART_TLDS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last2


def _empty_cookie_result(error: str | None = None) -> dict[str, Any]:
    res: dict[str, Any] = {
        "strong_domains": [],
        "other_domains": [],
        "filtered_noise_hosts": 0,
    }
    if error is not None:
        res["cookie_error"] = error
    return res


def _read_cookie_domains(profile_default_dir: Path, include_noise: bool) -> dict[str, Any]:
    for rel in ("Network/Cookies", "Cookies"):
        cookie_db = profile_default_dir / rel
        if not cookie_db.is_file():
            continue
        try:
            con = sqlite3.connect(f"file:{cookie_db}?mode=ro&immutable=1", uri=True)
            try:
                rows = con.execute(
                    """
                    SELECT host_key, COUNT(*),
                           SUM(CASE WHEN is_persistent=1 THEN 1 ELSE 0 END),
                           SUM(CASE WHEN is_httponly=1 THEN 1 ELSE 0 END),
                           MAX(last_access_utc)
                    FROM cookies
                    GROUP BY host_key
                    """
                ).fetchall()
            finally:
                con.close()
        except (sqlite3.Error, OSError) as exc:
            return _empty_cookie_result(f"{type(exc).__name__}: {exc}")

        agg: dict[str, DomainStats] = defaultdict(DomainStats)
        filtered_noise = 0
        for host_key, cnt, persistent, httponly, last_access in rows:
            rd = root_domain(str(host_key))
            stripped = str(host_key).lstrip(".").lower()
            if not include_noise and (rd in NOISE_DOMAINS or stripped in NOISE_DOMAINS):
                filtered_noise += 1
                continue
            agg[rd].add(
                int(cnt or 0),
                int(persistent or 0),
                int(httponly or 0),
                int(last_access or 0),
            )

        ranked = sorted(agg.items(), key=lambda kv: kv[1].sort_key(), reverse=True)
        strong = [
            {
                "domain": domain,
                "cookies": stats.cookies,
                "persistent": stats.persistent,
                "httponly": stats.httponly,
            }
            for domain, stats in ranked
            if stats.is_strong
        ]
        other = [domain for domain, stats in ranked if not stats.is_strong]
        return {
            "strong_domains": strong,
            "other_domains": other,
            "filtered_noise_hosts": filtered_noise,
        }
    return _empty_cookie_result()


def scan_cloak_profiles(cloak_data_dir: Path, include_noise: bool) -> list[dict[str, Any]]:
    db_path = cloak_data_dir / "profiles.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"CloakBrowser profiles.db not found at {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(profiles)").fetchall()}
        if not {"id", "name"}.issubset(cols):
            raise sqlite3.OperationalError("profiles table missing required id/name columns")
        optional_cols = [c for c in ("geoip", "timezone", "locale") if c in cols]
        select_cols = ["id", "name", *optional_cols]
        order_clause = "ORDER BY sort_order, name" if "sort_order" in cols else "ORDER BY name"
        rows = con.execute(f"SELECT {', '.join(select_cols)} FROM profiles {order_clause}").fetchall()
    finally:
        con.close()

    results: list[dict[str, Any]] = []
    for row in rows:
        record = dict(zip(select_cols, row))
        pid = str(record["id"])
        default_dir = cloak_data_dir / "profiles" / pid / "Default"
        cookie_info = (
            _read_cookie_domains(default_dir, include_noise)
            if default_dir.is_dir()
            else _empty_cookie_result()
        )
        results.append(
            {
                "name": str(record["name"]),
                "geoip": bool(record["geoip"]) if "geoip" in record and record["geoip"] is not None else None,
                "timezone": record.get("timezone"),
                "locale": record.get("locale"),
                **cookie_info,
            }
        )
    return results


def scan_mailboxes(mailboxes_dir: Path) -> list[dict[str, Any]]:
    if not mailboxes_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(mailboxes_dir.iterdir()):
        if not path.is_file() or path.suffix != ".json":
            continue
        address = None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_addr = data.get("address") or data.get("email")
                if isinstance(raw_addr, str) and raw_addr.strip():
                    address = raw_addr.strip()
        except (OSError, json.JSONDecodeError):
            pass
        out.append({"file": path.name, "address": address})
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only discovery of CloakBrowser profile domains, mailboxes, and check-in mappings."
    )
    parser.add_argument(
        "--cloak-data-dir",
        type=Path,
        default=Path.home() / ".local/share/cloakbrowser-manager/data",
        help="CloakBrowser Manager data directory (default: ~/.local/share/cloakbrowser-manager/data)",
    )
    parser.add_argument(
        "--mailboxes-dir",
        type=Path,
        default=Path.home() / ".cf-temp-mail/mailboxes",
        help="Optional mailbox directory (default: ~/.cf-temp-mail/mailboxes)",
    )
    parser.add_argument(
        "--checkin-file",
        type=Path,
        default=None,
        help="Optional checkin.py file to inspect literal PROFILES mapping",
    )
    parser.add_argument(
        "--include-noise",
        action="store_true",
        help="Include common ad-tech and CDN domains in cookie domain output",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON output",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        profiles = scan_cloak_profiles(args.cloak_data_dir, args.include_noise)
    except (FileNotFoundError, OSError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    mailboxes = scan_mailboxes(args.mailboxes_dir)
    checkin_map: dict[str, list[str]] = {}
    if args.checkin_file is not None:
        if not args.checkin_file.is_file():
            print(f"ERROR: checkin file not found: {args.checkin_file}", file=sys.stderr)
            return 2
        try:
            checkin_map = parse_checkin_profiles(args.checkin_file, required=False)
        except (OSError, SyntaxError, ValueError) as exc:
            print(f"ERROR: failed to parse {args.checkin_file}: {exc}", file=sys.stderr)
            return 2

    report = {
        "profiles": profiles,
        "mailboxes": mailboxes,
        "checkin_profiles": checkin_map,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print(f"CloakBrowser profiles discovered: {len(profiles)}")
    for prof in profiles:
        strong = [d["domain"] for d in prof["strong_domains"]]
        print(
            f"\n[{prof['name']}] geoip={prof['geoip']} tz={prof['timezone']} "
            f"strong_domains={len(strong)} filtered_noise={prof['filtered_noise_hosts']}"
        )
        if prof.get("cookie_error"):
            print(f"  cookie_error: {prof['cookie_error']}")
        if strong:
            print("  domains:", ", ".join(strong[:40]))
    if mailboxes:
        print(f"\nMailboxes ({len(mailboxes)}):")
        for mb in mailboxes:
            print(f"  {mb['file']} -> {mb['address']}")
    if checkin_map:
        print("\nCheck-in PROFILES:")
        for pname, sites in sorted(checkin_map.items()):
            print(f"  {pname}: {', '.join(sites)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
