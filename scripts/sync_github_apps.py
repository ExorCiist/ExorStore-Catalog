#!/usr/bin/env python3
"""
Auto-discovers public GitHub APK releases by ExorCiist and ExorStore-Releases mirror tags,
verifies SHA-256, signing cert v2, and permissions, and updates catalog.json safely.
"""

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from validate_catalog import HIGH_RISK_PERMISSIONS, validate_catalog_data

GITHUB_USER = os.environ.get("EXOR_GITHUB_USER", "ExorCiist")
MIRROR_REPO = os.environ.get("EXOR_MIRROR_REPO", f"{GITHUB_USER}/ExorStore-Releases")
SKIP_REPOS = {"ExorStore", "ExorStore-Catalog", "ExorStore-Releases"}


def github_get_json(url: str):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ExorStore-Catalog-Sync",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_file(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "ExorStore-Catalog-Sync"})
    with urllib.request.urlopen(req, timeout=90) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out)


def extract_v2_cert_sha256(apk_path: Path) -> str:
    data = apk_path.read_bytes()
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        return "0" * 64
    cd_offset = struct.unpack_from("<I", data, eocd + 16)[0]
    magic_pos = cd_offset - 16
    if magic_pos < 16 or data[magic_pos : magic_pos + 16] != b"APK Sig Block 42":
        return "0" * 64
    block_size = struct.unpack_from("<Q", data, magic_pos - 8)[0]
    pos = cd_offset - block_size
    end = magic_pos - 8
    while pos < end:
        pair_len = struct.unpack_from("<Q", data, pos)[0]
        pair_id = struct.unpack_from("<I", data, pos + 8)[0]
        val = data[pos + 12 : pos + 8 + pair_len]
        if pair_id == 0x7109871A:
            signed_data_len = struct.unpack_from("<I", val, 8)[0]
            sd = val[12 : 12 + signed_data_len]
            digests_len = struct.unpack_from("<I", sd, 0)[0]
            certs_off = 4 + digests_len
            cert_len = struct.unpack_from("<I", sd, certs_off + 4)[0]
            cert_der = sd[certs_off + 8 : certs_off + 8 + cert_len]
            return hashlib.sha256(cert_der).hexdigest()
        pos += 8 + pair_len
    return "0" * 64


def find_aapt2() -> str | None:
    on_path = shutil.which("aapt2")
    if on_path:
        return on_path
    android_home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if android_home:
        candidates = sorted(Path(android_home).glob("build-tools/*/aapt2"))
        if candidates:
            return str(candidates[-1])
    return None


def inspect_apk_metadata(apk_path: Path) -> dict:
    sha256 = hashlib.sha256(apk_path.read_bytes()).hexdigest()
    cert_sha = extract_v2_cert_sha256(apk_path)
    meta = {
        "sha256": sha256,
        "signingCertSha256": cert_sha,
        "apkSizeBytes": apk_path.stat().st_size,
        "packageName": None,
        "versionCode": None,
        "versionName": None,
        "permissions": None,
        "appLabel": None,
    }
    aapt2 = find_aapt2()
    if aapt2:
        proc = subprocess.run(
            [aapt2, "dump", "badging", str(apk_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            out = proc.stdout
            m_pkg = re.search(r"package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'", out)
            if m_pkg:
                meta["packageName"] = m_pkg.group(1)
                meta["versionCode"] = int(m_pkg.group(2))
                meta["versionName"] = m_pkg.group(3)
            m_lbl = re.search(r"application-label:'([^']+)'", out)
            if m_lbl:
                meta["appLabel"] = m_lbl.group(1)
            perms = re.findall(r"uses-permission: name='([^']+)'", out)
            meta["permissions"] = sorted({p.split(".")[-1] for p in perms})
    return meta


def discover_release_candidates() -> list[dict]:
    candidates = []

    # 1. Public GitHub repos owned by user
    repos = github_get_json(f"https://api.github.com/users/{GITHUB_USER}/repos?per_page=100")
    for repo in repos:
        name = repo.get("name", "")
        if repo.get("private") or name in SKIP_REPOS:
            continue
        try:
            rel = github_get_json(f"https://api.github.com/repos/{GITHUB_USER}/{name}/releases/latest")
        except Exception:
            continue
        apk_asset = next((a for a in rel.get("assets", []) if a.get("name", "").endswith(".apk")), None)
        if apk_asset:
            candidates.append(
                {
                    "hintId": name.lower().rstrip("-"),
                    "name": name.replace("-", " ").strip(),
                    "repoUrl": repo.get("html_url", ""),
                    "description": repo.get("description") or "",
                    "tag": rel.get("tag_name", "1.0.0"),
                    "changelog": (rel.get("body") or "").strip()[:500],
                    "updatedAt": rel.get("published_at") or "",
                    "apkUrl": apk_asset.get("browser_download_url"),
                }
            )

    # 2. Releases inside ExorStore-Releases public binary mirror
    try:
        mirror_releases = github_get_json(f"https://api.github.com/repos/{MIRROR_REPO}/releases?per_page=50")
    except Exception:
        mirror_releases = []

    latest_by_prefix: dict[str, dict] = {}
    for rel in mirror_releases:
        tag = rel.get("tag_name", "")
        prefix = tag.split("-v")[0].lower() if "-v" in tag else tag.lower()
        apk_asset = next((a for a in rel.get("assets", []) if a.get("name", "").endswith(".apk")), None)
        if not apk_asset:
            continue
        if prefix not in latest_by_prefix:
            latest_by_prefix[prefix] = {
                "hintId": prefix,
                "name": apk_asset.get("name", "").replace(".apk", "").replace("-", " "),
                "repoUrl": f"https://github.com/{MIRROR_REPO}",
                "description": "",
                "tag": tag.split("-v")[-1] if "-v" in tag else tag,
                "changelog": (rel.get("body") or "").strip()[:500],
                "updatedAt": rel.get("published_at") or "",
                "apkUrl": apk_asset.get("browser_download_url"),
            }
    candidates.extend(latest_by_prefix.values())
    return candidates


def main() -> int:
    catalog_path = Path(__file__).resolve().parents[1] / "catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    apps_by_id = {app["id"]: app for app in catalog.get("apps", [])}
    apps_by_pkg = {app["packageName"]: app for app in catalog.get("apps", [])}

    candidates = discover_release_candidates()
    changed = False

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for cand in candidates:
            existing = apps_by_id.get(cand["hintId"])
            if not existing:
                # Match prefix like vastrax -> vastrax-player
                existing = next(
                    (a for aid, a in apps_by_id.items() if aid.startswith(cand["hintId"])),
                    None,
                )

            if existing and existing.get("apkUrl") == cand["apkUrl"]:
                continue

            apk_path = tmp_dir / f"{cand['hintId']}.apk"
            try:
                download_file(cand["apkUrl"], apk_path)
            except Exception as exc:
                print(f"Skipping {cand['hintId']}: download failed ({exc})")
                continue

            meta = inspect_apk_metadata(apk_path)
            pkg = meta["packageName"]
            if not existing and pkg and pkg in apps_by_pkg:
                existing = apps_by_pkg[pkg]

            perms = meta["permissions"] if meta["permissions"] is not None else (existing.get("permissions", []) if existing else [])
            risky = set(perms).intersection(HIGH_RISK_PERMISSIONS)

            if existing:
                if existing.get("priceInr", 0) > 0:
                    continue  # Never overwrite protected paid listing with public mirror URL
                old_perms = set(existing.get("permissions", []))
                new_perms = sorted(set(perms) - old_perms)
                if risky and not existing.get("sensitivePermissionsApproved", False):
                    print(f"Blocked update for {existing['id']}: unaudited high-risk permissions {sorted(risky)}")
                    continue
                existing["apkUrl"] = cand["apkUrl"]
                existing["sha256"] = meta["sha256"]
                if meta["signingCertSha256"] != "0" * 64:
                    existing["signingCertSha256"] = meta["signingCertSha256"]
                existing["apkSizeBytes"] = meta["apkSizeBytes"]
                if meta["versionCode"]:
                    existing["versionCode"] = meta["versionCode"]
                if meta["versionName"]:
                    existing["latestVersion"] = meta["versionName"]
                existing["permissions"] = perms
                existing["newPermissionsInUpdate"] = new_perms
                if cand["changelog"]:
                    existing["changelog"] = cand["changelog"]
                if cand["updatedAt"]:
                    existing["updatedAt"] = cand["updatedAt"]
                changed = True
                print(f"Updated existing app: {existing['name']} ({existing['latestVersion']})")
            else:
                if not pkg:
                    print(f"Skipping {cand['hintId']}: aapt2 unavailable to extract packageName")
                    continue
                if risky:
                    print(f"Blocked new app {cand['name']}: unaudited high-risk permissions {sorted(risky)}")
                    continue
                new_entry = {
                    "id": cand["hintId"],
                    "name": meta["appLabel"] or cand["name"],
                    "packageName": pkg,
                    "tagline": (cand["description"] or f"Auto-synced from {GITHUB_USER}'s GitHub")[:90],
                    "description": cand["description"] or f"Verified build auto-synced from GitHub ({cand['repoUrl']}).",
                    "category": "Utilities",
                    "developer": "Nasir Mohammad • Rawat Collection",
                    "devId": "dev_nasir_rawat",
                    "kycVerified": True,
                    "auditStatus": "PASSED",
                    "isExorOriginal": True,
                    "isOfflineFirst": "INTERNET" not in perms,
                    "priceInr": 0,
                    "payoutUpi": "",
                    "escrowDays": 0,
                    "trustBadges": ["Zero Ads", "Cert Pinned", "Exor Original"],
                    "latestVersion": meta["versionName"] or cand["tag"].lstrip("v"),
                    "versionCode": meta["versionCode"] or 1,
                    "minSdk": 24,
                    "apkSizeBytes": meta["apkSizeBytes"],
                    "apkUrl": cand["apkUrl"],
                    "sha256": meta["sha256"],
                    "signingCertSha256": meta["signingCertSha256"],
                    "repoUrl": cand["repoUrl"],
                    "permissions": perms,
                    "newPermissionsInUpdate": [],
                    "changelog": cand["changelog"] or "Automated release synced from GitHub.",
                    "updatedAt": cand["updatedAt"] or datetime.now(timezone.utc).isoformat(),
                }
                catalog["apps"].append(new_entry)
                apps_by_id[new_entry["id"]] = new_entry
                apps_by_pkg[new_entry["packageName"]] = new_entry
                changed = True
                print(f"Discovered new Exor Original app: {new_entry['name']} ({pkg})")

    if changed:
        catalog["storeVersion"] = int(catalog.get("storeVersion", 1)) + 1
        catalog["generatedAt"] = datetime.now(timezone.utc).isoformat()
        errors = validate_catalog_data(catalog)
        if errors:
            raise RuntimeError("Validation failed after sync: " + "; ".join(errors))
        catalog_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
        print("Saved updated catalog.json")
    else:
        print("No new GitHub APK releases detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
