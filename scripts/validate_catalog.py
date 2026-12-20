#!/usr/bin/env python3
"""Anti-scam validator for ExorStore catalog.json."""

import json
import re
import sys
from pathlib import Path

HEX64_RE = re.compile(r"^[a-fA-F0-9]{64}$")
HIGH_RISK_PERMISSIONS = {
    "BIND_ACCESSIBILITY_SERVICE",
    "READ_SMS",
    "RECEIVE_SMS",
    "SYSTEM_ALERT_WINDOW",
    "WRITE_SETTINGS",
}
REQUIRED_FIELDS = [
    "id",
    "name",
    "packageName",
    "category",
    "developer",
    "kycVerified",
    "auditStatus",
    "priceInr",
    "escrowDays",
    "latestVersion",
    "versionCode",
    "apkUrl",
    "sha256",
    "signingCertSha256",
    "permissions",
]


def validate_catalog_data(data: dict) -> list[str]:
    errors: list[str] = []
    apps = data.get("apps")
    if not isinstance(apps, list) or not apps:
        return ["Catalog must contain a non-empty 'apps' list."]

    seen_ids: set[str] = set()
    seen_pkgs: set[str] = set()

    for idx, app in enumerate(apps):
        prefix = f"apps[{idx}] ({app.get('id', 'unknown')})"
        for field in REQUIRED_FIELDS:
            if field not in app:
                errors.append(f"{prefix}: missing required field '{field}'")

        app_id = app.get("id", "")
        pkg = app.get("packageName", "")
        if app_id in seen_ids:
            errors.append(f"{prefix}: duplicate app id '{app_id}'")
        seen_ids.add(app_id)
        if pkg in seen_pkgs:
            errors.append(f"{prefix}: duplicate packageName '{pkg}'")
        seen_pkgs.add(pkg)

        if app.get("auditStatus") != "PASSED":
            errors.append(f"{prefix}: auditStatus must be 'PASSED'")

        if not HEX64_RE.match(str(app.get("sha256", ""))):
            errors.append(f"{prefix}: invalid sha256 (expected 64 hex chars)")

        if not HEX64_RE.match(str(app.get("signingCertSha256", ""))):
            errors.append(f"{prefix}: invalid signingCertSha256 (expected 64 hex chars)")

        price_inr = app.get("priceInr", 0)
        if not isinstance(price_inr, int) or price_inr < 0:
            errors.append(f"{prefix}: invalid priceInr")
        elif price_inr > 0:
            if app.get("kycVerified") is not True:
                errors.append(f"{prefix}: paid app requires kycVerified == true")
            if int(app.get("escrowDays", 0)) < 7:
                errors.append(f"{prefix}: paid app requires escrowDays >= 7")
            if not str(app.get("apkUrl", "")).startswith("protected://"):
                errors.append(f"{prefix}: paid app apkUrl must use protected:// endpoint (never expose raw public APK URL)")
            if "@" not in str(app.get("payoutUpi", "")):
                errors.append(f"{prefix}: paid app requires a verified payoutUpi handle")

        perms = set(app.get("permissions", []))
        risky = perms.intersection(HIGH_RISK_PERMISSIONS)
        if risky and not app.get("sensitivePermissionsApproved", False):
            errors.append(f"{prefix}: high-risk permissions {sorted(risky)} require sensitivePermissionsApproved=true")

    return errors


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "catalog.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    errors = validate_catalog_data(data)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"Catalog OK: {len(data['apps'])} verified apps passed anti-scam checks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
