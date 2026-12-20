#!/usr/bin/env python3
"""
Crawls GitHub Android repositories with published .apk releases across 12 categories
using GitHub GraphQL API, ranks Android ABI compatibility, extracts real applicationId
and fastlane/owner icons, and emits paginated 30-app JSON shards + index.json.
"""

import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

RAW_BASE = os.environ.get(
    "EXOR_CATALOG_RAW_BASE",
    "https://raw.githubusercontent.com/ExorCiist/ExorStore-Catalog/refs/heads/main",
)
PAGE_SIZE = 30

# (id, display_name, icon_key, github_search_queries)
CATEGORIES = [
    (
        "music-audio",
        "Music & Audio",
        "MusicNote",
        [
            "topic:android music player stars:>200",
            "topic:android audio OR podcast OR youtube-music stars:20..200",
            "topic:android equalizer OR radio OR mp3 stars:>15",
            "topic:android music OR audio stars:>=15 sort:updated",
        ],
    ),
    (
        "video-media",
        "Video & Media",
        "PlayCircle",
        [
            "topic:android video player OR youtube stars:>200",
            "topic:android iptv OR anime OR jellyfin OR streaming stars:20..200",
            "topic:android media-player OR stremio stars:>15",
            "topic:android video OR player OR anime stars:>=15 sort:updated",
        ],
    ),
    (
        "privacy-security",
        "Privacy & Security",
        "Shield",
        [
            "topic:android vpn OR adblock OR dns OR firewall stars:>150",
            "topic:android password-manager OR authenticator OR vault stars:15..200",
            "topic:android privacy OR vpn OR security stars:>=15 sort:updated",
        ],
    ),
    (
        "utilities-tools",
        "Utilities & Tools",
        "Build",
        [
            "topic:android file-manager OR launcher OR keyboard stars:>150",
            "topic:android utility OR calculator OR cleaner OR clock stars:20..200",
            "topic:android utility OR launcher OR file-manager stars:>=15 sort:updated",
        ],
    ),
    (
        "productivity-notes",
        "Productivity & Notes",
        "Description",
        [
            "topic:android notes OR markdown OR todo OR calendar stars:>150",
            "topic:android pdf OR scanner OR habit-tracker OR tasks stars:15..200",
            "topic:android notes OR productivity OR todo stars:>=15 sort:updated",
        ],
    ),
    (
        "books-manga",
        "Books & Manga",
        "MenuBook",
        [
            "topic:android manga OR tachiyomi OR mihon OR comic stars:>100",
            "topic:android epub OR ebook OR reader OR novel stars:15..150",
            "topic:android manga OR reader OR ebook stars:>=15 sort:updated",
        ],
    ),
    (
        "social-clients",
        "Social & Clients",
        "Forum",
        [
            "topic:android telegram OR reddit OR mastodon OR rss stars:>150",
            "topic:android bluesky OR matrix OR fediverse OR client stars:15..200",
            "topic:android client OR rss OR social stars:>=15 sort:updated",
        ],
    ),
    (
        "games-emulators",
        "Games & Emulators",
        "SportsEsports",
        [
            "topic:android emulator OR retro OR game stars:>200",
            "topic:android chess OR puzzle OR 2048 OR game stars:20..200",
            "topic:android game OR emulator stars:>=15 sort:updated",
        ],
    ),
    (
        "ai-learning",
        "AI & Learning",
        "AutoAwesome",
        [
            "topic:android ai OR llm OR chatgpt OR gemini OR ollama stars:>100",
            "topic:android flashcard OR translate OR dictionary OR learning stars:15..200",
            "topic:android ai OR llm OR learning stars:>=15 sort:updated",
        ],
    ),
    (
        "camera-photos",
        "Camera & Photos",
        "PhotoCamera",
        [
            "topic:android camera OR gallery OR photo-editor stars:>100",
            "topic:android wallpaper OR gcam OR image-viewer stars:15..200",
            "topic:android camera OR gallery OR wallpaper stars:>=15 sort:updated",
        ],
    ),
    (
        "dev-terminal",
        "Dev & Terminal",
        "Terminal",
        [
            "topic:android terminal OR termux OR ssh OR git OR adb stars:>100",
            "topic:android code-editor OR developer OR json stars:15..150",
            "topic:android terminal OR developer OR git stars:>=15 sort:updated",
        ],
    ),
    (
        "customization",
        "Themes & Tweaks",
        "Palette",
        [
            "topic:android shizuku OR lsposed OR magisk OR material-you stars:>150",
            "topic:android icon-pack OR widget OR theme OR customization stars:15..200",
            "topic:android theme OR widget OR shizuku stars:>=15 sort:updated",
        ],
    ),
]

GRAPHQL_QUERY = """
query($q: String!, $cursor: String) {
  search(query: $q, type: REPOSITORY, first: 40, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on Repository {
        nameWithOwner
        name
        description
        stargazerCount
        url
        isArchived
        isFork
        owner { login avatarUrl(size: 160) }
        defaultBranchRef { name }
        fastlaneIcon: object(expression: "HEAD:fastlane/metadata/android/en-US/images/icon.png") { oid }
        fastlaneScreens: object(expression: "HEAD:fastlane/metadata/android/en-US/images/phoneScreenshots") {
          ... on Tree {
            entries { name type }
          }
        }
        appGradleKts: object(expression: "HEAD:app/build.gradle.kts") { ... on Blob { text } }
        appGradle: object(expression: "HEAD:app/build.gradle") { ... on Blob { text } }
        latestRelease {
          tagName
          publishedAt
          description
          isPrerelease
          releaseAssets(first: 15) {
            nodes {
              name
              downloadUrl
              size
            }
          }
        }
      }
    }
  }
}
"""

APP_ID_RE = re.compile(r'applicationId\s*(?:=|\s)\s*["\']([a-zA-Z0-9_.]+)["\']')


def resolve_token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    raise RuntimeError("GITHUB_TOKEN or authenticated gh CLI required")


def graphql_search(query: str, token: str, cursor: str | None = None) -> dict:
    payload = json.dumps({"query": GRAPHQL_QUERY, "variables": {"q": query, "cursor": cursor}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "ExorStore-Indexer",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "errors" in data and not data.get("data"):
        raise RuntimeError(str(data["errors"]))
    return data.get("data", {}).get("search", {})


def pick_best_apk_asset(assets: list[dict]) -> dict | None:
    apks = [a for a in assets if str(a.get("name", "")).lower().endswith(".apk")]
    if not apks:
        return None

    def score(asset: dict) -> int:
        n = asset["name"].lower()
        s = 0
        if "debug" in n or "unsigned" in n:
            s -= 100
        if "wear" in n or "tv" in n or "auto" in n:
            s -= 80
        if "x86" in n:
            s -= 40
        if "universal" in n or "all-arch" in n or "fat" in n:
            s += 50
        if "arm64" in n or "aarch64" in n:
            s += 40
        if "foss" in n or "release" in n:
            s += 15
        if "armeabi" in n:
            s += 10
        # Clean single-apk names like AppName.apk
        if not any(arch in n for arch in ("arm64", "armeabi", "x86", "universal")):
            s += 25
        return s

    best = max(apks, key=score)
    if "debug" in best["name"].lower() and len(apks) > 1:
        non_debug = [a for a in apks if "debug" not in a["name"].lower()]
        if non_debug:
            best = max(non_debug, key=score)
    return best


def extract_package_name(node: dict) -> str:
    for key in ("appGradleKts", "appGradle"):
        blob = node.get(key)
        if blob and blob.get("text"):
            match = APP_ID_RE.search(blob["text"])
            if match:
                pkg = match.group(1)
                if "." in pkg and "$" not in pkg:
                    return pkg
    owner_repo = node["nameWithOwner"].lower().replace("-", "").replace("_", "")
    owner, repo = owner_repo.split("/", 1)
    return f"github.{owner}.{repo}"


def resolve_icon_url(node: dict) -> str:
    if node.get("fastlaneIcon") and node.get("defaultBranchRef"):
        branch = node["defaultBranchRef"]["name"]
        return f"https://raw.githubusercontent.com/{node['nameWithOwner']}/{branch}/fastlane/metadata/android/en-US/images/icon.png"
    return (node.get("owner") or {}).get("avatarUrl") or ""


def resolve_screenshots(node: dict) -> list[str]:
    tree = node.get("fastlaneScreens") or {}
    entries = tree.get("entries") or []
    branch_ref = node.get("defaultBranchRef") or {}
    branch = branch_ref.get("name")
    if not entries or not branch:
        return []
    imgs = [
        e["name"]
        for e in entries
        if e.get("type") == "blob" and str(e.get("name", "")).lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
    ]
    imgs.sort()
    return [
        f"https://raw.githubusercontent.com/{node['nameWithOwner']}/{branch}/fastlane/metadata/android/en-US/images/phoneScreenshots/{img}"
        for img in imgs[:6]
    ]


def detect_abi_tag(filename: str) -> str:
    low = filename.lower()
    if "universal" in low or "all-arch" in low or "fat" in low:
        return "universal"
    if "arm64" in low or "aarch64" in low:
        return "arm64-v8a"
    if "armeabi" in low:
        return "armeabi-v7a"
    if "x86_64" in low:
        return "x86_64"
    if "x86" in low:
        return "x86"
    return "universal"


def extract_variants(assets: list[dict]) -> list[dict]:
    apks = [a for a in assets if str(a.get("name", "")).lower().endswith(".apk")]
    return [
        {
            "name": a["name"],
            "apkUrl": a["downloadUrl"],
            "sizeBytes": int(a.get("size") or 0),
            "abiTag": detect_abi_tag(a["name"]),
        }
        for a in apks[:8]
    ]


def parse_version_code(tag: str) -> int:
    digits = [int(re.sub(r"\D", "", p)) for p in tag.lstrip("vV").split(".") if re.sub(r"\D", "", p)]
    if not digits:
        return 1
    major = digits[0] if len(digits) > 0 else 0
    minor = digits[1] if len(digits) > 1 else 0
    patch = digits[2] if len(digits) > 2 else 0
    return min(999_999_999, major * 10_000 + minor * 100 + patch)


def repo_to_store_app(node: dict, category_name: str) -> dict | None:
    if not node or node.get("isArchived"):
        return None
    rel = node.get("latestRelease")
    if not rel:
        return None
    assets = (rel.get("releaseAssets") or {}).get("nodes") or []
    apk = pick_best_apk_asset(assets)
    if not apk:
        return None

    full_name = node["nameWithOwner"]
    safe_id = "gh_" + re.sub(r"[^a-z0-9_]+", "_", full_name.lower()).strip("_")
    tag = rel.get("tagName") or "1.0.0"
    desc = (node.get("description") or "").strip()
    changelog = (rel.get("description") or "").strip()[:450]
    stars = int(node.get("stargazerCount") or 0)

    return {
        "id": safe_id,
        "name": node["name"].replace("-", " ").replace("_", " ").strip(),
        "packageName": extract_package_name(node),
        "tagline": desc[:110] if desc else f"Open-source Android app by {(node.get('owner') or {}).get('login', 'GitHub')}",
        "description": desc or f"Official GitHub Release from {full_name}.",
        "category": category_name,
        "developer": (node.get("owner") or {}).get("login") or full_name.split("/")[0],
        "devId": "",
        "kycVerified": False,
        "auditStatus": "GITHUB_INDEXED",
        "isExorOriginal": False,
        "isOfflineFirst": False,
        "priceInr": 0,
        "payoutUpi": "",
        "escrowDays": 0,
        "starsCount": stars,
        "trustBadges": ["GitHub Release", f"★ {stars}", "Zero Ads (FOSS)"],
        "latestVersion": tag.lstrip("vV"),
        "versionCode": parse_version_code(tag),
        "minSdk": 24,
        "apkSizeBytes": int(apk.get("size") or 0),
        "apkUrl": apk["downloadUrl"],
        "sha256": "0" * 64,
        "signingCertSha256": "0" * 64,
        "repoUrl": node["url"],
        "iconUrl": resolve_icon_url(node),
        "screenshots": resolve_screenshots(node),
        "variants": extract_variants(assets),
        "permissions": [],
        "newPermissionsInUpdate": [],
        "changelog": changelog,
        "updatedAt": rel.get("publishedAt") or "",
    }


def write_paginated_category(pages_dir: Path, cat_id: str, cat_name: str, apps: list[dict]) -> dict:
    total = len(apps)
    num_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    for page_idx in range(num_pages):
        chunk = apps[page_idx * PAGE_SIZE : (page_idx + 1) * PAGE_SIZE]
        page_num = page_idx + 1
        page_payload = {
            "categoryId": cat_id,
            "categoryName": cat_name,
            "page": page_num,
            "totalPages": num_pages,
            "totalApps": total,
            "apps": chunk,
        }
        out_path = pages_dir / f"{cat_id}_p{page_num}.json"
        out_path.write_text(json.dumps(page_payload, separators=(",", ":")), encoding="utf-8")

    return {
        "id": cat_id,
        "name": cat_name,
        "totalApps": total,
        "pages": num_pages,
        "pageUrlTemplate": f"{RAW_BASE}/pages/{cat_id}_p{{page}}.json",
    }


def main() -> int:
    token = resolve_token()
    catalog_dir = Path(__file__).resolve().parents[1]
    catalog_path = catalog_dir / "catalog.json"
    pages_dir = catalog_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    for old_page in pages_dir.glob("*.json"):
        old_page.unlink()

    curated = json.loads(catalog_path.read_text(encoding="utf-8"))
    exor_originals = curated.get("apps", [])
    existing_repos = {a.get("repoUrl", "").rstrip("/").lower() for a in exor_originals if a.get("repoUrl")}

    seen_global: dict[str, dict] = {}
    for orig in exor_originals:
        seen_global[orig["id"]] = orig

    category_apps_map: dict[str, list[dict]] = {}
    category_summaries: list[dict] = []

    for cat_id, cat_name, icon_key, queries in CATEGORIES:
        cat_seen: dict[str, dict] = {}
        for q in queries:
            cursor = None
            # Up to 2 pages (80 repos) per sub-query keeps CI run under ~45s
            for _ in range(2):
                try:
                    res = graphql_search(q, token, cursor)
                except Exception as exc:
                    print(f"Query warning ({q}): {exc}", file=sys.stderr)
                    break
                for node in res.get("nodes") or []:
                    if not node:
                        continue
                    repo_url = (node.get("url") or "").rstrip("/").lower()
                    if repo_url in existing_repos:
                        continue
                    app = repo_to_store_app(node, cat_name)
                    if app:
                        cat_seen[app["id"]] = app
                        seen_global[app["id"]] = app
                page_info = res.get("pageInfo") or {}
                if not page_info.get("hasNextPage"):
                    break
                cursor = page_info.get("endCursor")

        sorted_cat = sorted(cat_seen.values(), key=lambda a: a.get("starsCount", 0), reverse=True)
        category_apps_map[cat_id] = sorted_cat
        summary = write_paginated_category(pages_dir, cat_id, cat_name, sorted_cat)
        summary["icon"] = icon_key
        category_summaries.append(summary)
        print(f"Indexed {cat_name}: {len(sorted_cat)} APK apps ({summary['pages']} pages)")

    # Build master "all" index sorted by Exor Originals first, then highest GitHub stars
    crawled_all = [a for a in seen_global.values() if not a.get("isExorOriginal")]
    crawled_all.sort(key=lambda a: a.get("starsCount", 0), reverse=True)
    all_ordered = exor_originals + crawled_all

    all_summary = write_paginated_category(pages_dir, "all", "All GitHub Apps", all_ordered)
    all_summary["icon"] = "Apps"

    index_payload = {
        "storeVersion": int(curated.get("storeVersion", 3)) + 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "totalIndexedApps": len(all_ordered),
        "categories": [all_summary] + category_summaries,
    }
    (catalog_dir / "index.json").write_text(json.dumps(index_payload, indent=2) + "\n", encoding="utf-8")
    print(f"Done! Total indexed GitHub Android APK apps: {len(all_ordered)} across {len(category_summaries)} categories.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
