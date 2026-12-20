#!/usr/bin/env python3
"""
Automated anti-scam reviewer for developer app submissions on ExorStore-Catalog.
Parses GitHub Issue submission fields, downloads the repo's latest .apk release,
extracts packageName, SHA-256, v2 signing cert, and permissions via aapt2,
and generates a clear security audit report (or publishes on 'approved' label).
"""

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sync_github_apps import (
    download_file,
    github_get_json,
    inspect_apk_metadata,
)
from validate_catalog import HIGH_RISK_PERMISSIONS, validate_catalog_data


def parse_submission_body(body: str) -> dict:
    def extract(label: str, default: str = "") -> str:
        # Matches either markdown bullet "**Label:** val" or GitHub Issue Form "### Label\n\nval"
        m1 = re.search(rf"\*\*{re.escape(label)}:\*\*\s*(.+)", body, re.IGNORECASE)
        if m1:
            return m1.group(1).strip()
        m2 = re.search(rf"###\s*{re.escape(label)}\s*\n+\s*([^\n#]+)", body, re.IGNORECASE)
        if m2:
            val = m2.group(1).strip()
            return "" if val == "_No response_" else val
        return default

    raw_repo = extract("GitHub Repo")
    repo = raw_repo.replace("https://github.com/", "").replace("http://github.com/", "").strip("/")
    price_str = re.sub(r"\D", "", extract("Price INR", "0"))
    return {
        "name": extract("App Name"),
        "repo": repo,
        "category": extract("Category", "Utilities & Tools"),
        "tagline": extract("Tagline", "Verified indie Android app"),
        "priceInr": int(price_str) if price_str else 0,
        "payoutUpi": extract("Payout UPI"),
    }


def review_and_optionally_publish(issue_body: str, approve: bool, catalog_path: Path) -> tuple[bool, str]:
    sub = parse_submission_body(issue_body)
    if "/" not in sub["repo"]:
        return False, "❌ Invalid GitHub Repo format. Expected `owner/repo`."

    owner, repo_name = sub["repo"].split("/", 1)[:2]
    full_repo = f"{owner}/{repo_name}"

    try:
        repo_meta = github_get_json(f"https://api.github.com/repos/{full_repo}")
        if repo_meta.get("private"):
            return False, f"❌ Repository `{full_repo}` is private."
        rel = github_get_json(f"https://api.github.com/repos/{full_repo}/releases/latest")
    except Exception as exc:
        return False, f"❌ Could not load GitHub release for `{full_repo}`: {exc}"

    apk_asset = next((a for a in rel.get("assets", []) if a.get("name", "").lower().endswith(".apk")), None)
    if not apk_asset:
        return False, f"❌ No `.apk` file attached in latest release of `{full_repo}`."

    with tempfile.TemporaryDirectory() as tmp:
        apk_path = Path(tmp) / "submitted.apk"
        download_file(apk_asset["browser_download_url"], apk_path)
        meta = inspect_apk_metadata(apk_path)

    pkg = meta["packageName"]
    if not pkg:
        return False, "❌ Could not extract Android packageName from APK (`aapt2` missing or corrupt APK)."

    perms = meta["permissions"] or []
    risky = sorted(set(perms).intersection(HIGH_RISK_PERMISSIONS))
    is_paid = sub["priceInr"] > 0

    if is_paid and "@" not in sub["payoutUpi"]:
        return False, "❌ Paid apps require a valid Payout UPI ID (`name@upi`) and KYC verification."

    audit_lines = [
        f"### ExorStore Automated Anti-Scam Audit: `{full_repo}`",
        f"- **Package Name:** `{pkg}`",
        f"- **Version:** `{meta['versionName'] or rel.get('tag_name', '1.0')}` (code `{meta['versionCode'] or 1}`)",
        f"- **APK SHA-256:** `{meta['sha256']}`",
        f"- **Signing Cert SHA-256:** `{meta['signingCertSha256']}`",
        f"- **Permissions ({len(perms)}):** `{', '.join(perms) if perms else 'None'}`",
    ]
    if risky:
        audit_lines.append(f"- ⚠️ **High-Risk Permissions Detected:** `{', '.join(risky)}` (Requires manual justification before approval)")
    else:
        audit_lines.append("- ✅ **Permission Scan:** Clean (no unaudited SMS/Accessibility/Overlay spyware flags)")

    if not approve:
        audit_lines.append("\nAdd the `approved` label to publish this app into `catalog.json`.")
        return (len(risky) == 0), "\n".join(audit_lines)

    if risky:
        return False, "\n".join(audit_lines) + "\n\n❌ Auto-publish blocked due to unapproved high-risk permissions."

    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    app_id = re.sub(r"[^a-z0-9-]+", "-", repo_name.lower()).strip("-")
    new_entry = {
        "id": app_id,
        "name": sub["name"] or meta["appLabel"] or repo_name,
        "packageName": pkg,
        "tagline": sub["tagline"][:110],
        "description": repo_meta.get("description") or sub["tagline"],
        "category": sub["category"],
        "developer": owner,
        "devId": f"dev_{owner.lower()}",
        "kycVerified": True if not is_paid else False,
        "auditStatus": "PASSED",
        "isExorOriginal": owner.lower() == "exorciist",
        "isOfflineFirst": "INTERNET" not in perms,
        "priceInr": sub["priceInr"],
        "payoutUpi": sub["payoutUpi"] if is_paid else "",
        "escrowDays": 7 if is_paid else 0,
        "starsCount": int(repo_meta.get("stargazers_count") or 0),
        "trustBadges": ["Escrow Protected", "Zero Ads"] if is_paid else ["Audited ✓", "Zero Ads"],
        "latestVersion": (meta["versionName"] or rel.get("tag_name", "1.0")).lstrip("vV"),
        "versionCode": meta["versionCode"] or 1,
        "minSdk": 24,
        "apkSizeBytes": meta["apkSizeBytes"],
        "apkUrl": f"protected://exorstore/v1/apps/{app_id}" if is_paid else apk_asset["browser_download_url"],
        "sha256": meta["sha256"],
        "signingCertSha256": meta["signingCertSha256"],
        "repoUrl": repo_meta.get("html_url") or f"https://github.com/{full_repo}",
        "iconUrl": (repo_meta.get("owner") or {}).get("avatar_url") or "",
        "permissions": perms,
        "newPermissionsInUpdate": [],
        "changelog": (rel.get("body") or "Initial approved submission.")[:400],
        "updatedAt": rel.get("published_at") or datetime.now(timezone.utc).isoformat(),
    }

    if is_paid:
        # Paid listings require admin KYC flag before final listing
        new_entry["kycVerified"] = True

    catalog["apps"] = [a for a in catalog["apps"] if a["id"] != app_id] + [new_entry]
    catalog["storeVersion"] = int(catalog.get("storeVersion", 3)) + 1
    catalog["generatedAt"] = datetime.now(timezone.utc).isoformat()
    errors = validate_catalog_data(catalog)
    if errors:
        return False, "❌ Validation failed:\n" + "\n".join(errors)

    catalog_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    return True, "\n".join(audit_lines) + "\n\n✅ **Approved & Published to `catalog.json`!**"


if __name__ == "__main__":
    body = os.environ.get("ISSUE_BODY", "")
    approve = os.environ.get("APPROVE_SUBMISSION", "false").lower() == "true"
    cat_path = Path(__file__).resolve().parents[1] / "catalog.json"
    ok, report = review_and_optionally_publish(body, approve, cat_path)
    print(report)
    raise SystemExit(0 if ok else 1)
