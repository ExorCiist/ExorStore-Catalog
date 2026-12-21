#!/usr/bin/env python3
"""
Pure-GitHub Star-Tiered Android App Store Indexer for ExorStore.
Removes F-Droid / external stores completely and indexes ONLY verified Exor Originals +
public GitHub repositories with published Android .apk releases across 4 explicit star tiers:
  - tier-500-plus : 500+ Stars (Verified Community)
  - tier-250-500  : 250-500 Stars (Trusted)
  - tier-50-250   : 50-250 Stars (Rising Indie)
  - tier-0-50     : 0-50 Stars (Untrusted — Install at Your Own Risk)

Includes strict 4-way deduplication (canonical repo URL, real packageName, apkUrl, and name+dev).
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

STAR_TIER_DEFS = [
    ("tier-500-plus", "500+ ★ Verified", "Verified"),
    ("tier-250-500", "250–500 ★ Trusted", "Shield"),
    ("tier-50-250", "50–250 ★ Indie", "AutoAwesome"),
    ("tier-0-50", "0–50 ★ Untrusted", "Warning"),
]

TOPIC_CATEGORY_DEFS = [
    ("games-emulators", "Games & Emulators", "SportsEsports"),
    ("music-audio", "Music & Audio", "MusicNote"),
    ("video-media", "Video & Media", "PlayCircle"),
    ("privacy-security", "Privacy & Security", "Shield"),
    ("utilities-tools", "Utilities & Tools", "Build"),
    ("productivity-notes", "Productivity & Notes", "Description"),
    ("books-manga", "Books & Manga", "MenuBook"),
    ("social-clients", "Social & Clients", "Forum"),
    ("ai-learning", "AI & Learning", "AutoAwesome"),
    ("camera-photos", "Camera & Photos", "PhotoCamera"),
    ("dev-terminal", "Dev & Terminal", "Terminal"),
    ("customization", "Themes & Tweaks", "Palette"),
    ("finance-health", "Finance, Health & Maps", "Favorite"),
]
ALL_CATEGORY_DEFS = STAR_TIER_DEFS + TOPIC_CATEGORY_DEFS
CATEGORY_NAMES = {cid: cname for cid, cname, _ in ALL_CATEGORY_DEFS}

# Explicit GitHub queries covering granular star brackets + untagged & multiplatform Android APKs
GITHUB_QUERIES = [
    # 500+ Stars (sub-sliced deeply)
    (None, "topic:android stars:>=2000 sort:stars", 3),
    (None, "topic:android stars:1000..1999 sort:stars", 3),
    (None, "topic:android stars:500..999 sort:stars", 4),
    (None, "topic:android stars:>=500 sort:updated", 3),
    # 250-500 Stars (fine slices so 435★ YMusicV4 & peers aren't missed!)
    (None, "topic:android stars:400..499 sort:stars", 3),
    (None, "topic:android stars:320..399 sort:stars", 3),
    (None, "topic:android stars:250..319 sort:stars", 3),
    (None, "topic:android stars:250..499 sort:updated", 3),
    # 50-250 Stars (fine slices)
    (None, "topic:android stars:150..249 sort:stars", 3),
    (None, "topic:android stars:90..149 sort:stars", 3),
    (None, "topic:android stars:50..89 sort:stars", 3),
    (None, "topic:android stars:50..249 sort:updated", 3),
    # 0-50 Stars (Untrusted — gives 0-star indie apps an automatic place in the store!)
    (None, "topic:android stars:25..49 sort:updated", 3),
    (None, "topic:android stars:10..24 sort:updated", 3),
    (None, "topic:android stars:1..9 sort:updated", 3),
    (None, "topic:android stars:0..49 sort:updated", 4),
    (None, "topic:android stars:0..15 sort:updated", 3),
    # Untagged & Kotlin Multiplatform / Flutter Android APK discovery
    (None, "\"android\" \"apk\" stars:>=150 sort:stars", 3),
    (None, "\"android\" \"kotlin multiplatform\" stars:>=50 sort:stars", 2),
    (None, "\"android\" \"flutter\" \"apk\" stars:>=50 sort:stars", 2),
    # Functional topic coverage across all star counts
    ("music-audio", "topic:android music OR audio OR player stars:>=5 sort:stars", 3),
    ("music-audio", "android youtube music player stars:>=50 sort:stars", 2),
    ("video-media", "topic:android video OR youtube OR anime OR iptv stars:>=5 sort:stars", 3),
    ("privacy-security", "topic:android vpn OR adblock OR privacy OR password stars:>=5 sort:stars", 3),
    ("utilities-tools", "topic:android file-manager OR launcher OR keyboard OR utility stars:>=5 sort:stars", 3),
    ("productivity-notes", "topic:android notes OR pdf OR markdown OR todo stars:>=5 sort:stars", 3),
    ("books-manga", "topic:android manga OR tachiyomi OR ebook OR reader stars:>=5 sort:stars", 3),
    ("social-clients", "topic:android telegram OR reddit OR mastodon OR client stars:>=5 sort:stars", 2),
    ("games-emulators", "topic:android emulator OR game OR retro OR chess stars:>=5 sort:stars", 3),
    ("ai-learning", "topic:android ai OR llm OR chatgpt OR translate OR learning stars:>=5 sort:stars", 2),
    ("camera-photos", "topic:android camera OR gallery OR photo OR wallpaper stars:>=5 sort:stars", 2),
    ("dev-terminal", "topic:android terminal OR termux OR ssh OR adb stars:>=5 sort:stars", 2),
    ("customization", "topic:android shizuku OR theme OR widget OR material-you stars:>=5 sort:stars", 2),
    ("finance-health", "topic:android finance OR expense OR weather OR maps OR health stars:>=5 sort:stars", 2),
]

GRAPHQL_QUERY = """
query($q: String!, $cursor: String) {
  search(query: $q, type: REPOSITORY, first: 30, after: $cursor) {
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
          ... on Tree { entries { name type } }
        }
        appGradleKts: object(expression: "HEAD:app/build.gradle.kts") { ... on Blob { text } }
        appGradle: object(expression: "HEAD:app/build.gradle") { ... on Blob { text } }
        composeAppGradleKts: object(expression: "HEAD:composeApp/build.gradle.kts") { ... on Blob { text } }
        androidAppGradleKts: object(expression: "HEAD:androidApp/build.gradle.kts") { ... on Blob { text } }
        androidManifest: object(expression: "HEAD:app/src/main/AndroidManifest.xml") { ... on Blob { text } }
        flutterGradle: object(expression: "HEAD:android/app/build.gradle") { ... on Blob { text } }
        releases(first: 2, orderBy: {field: CREATED_AT, direction: DESC}) {
          nodes {
            tagName
            publishedAt
            description
            releaseAssets(first: 30) {
              nodes { name downloadUrl size }
            }
          }
        }
      }
    }
  }
}
"""

APP_ID_RE = re.compile(r'(?:applicationId|namespace)\s*(?:=|\s)\s*["\']([a-zA-Z0-9_.]+)["\']')
MANIFEST_PKG_RE = re.compile(r'package\s*=\s*["\']([a-zA-Z0-9_.]+)["\']')


def resolve_token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    raise RuntimeError("GITHUB_TOKEN or authenticated gh CLI required")


def normalize_repo_url(url: str) -> str:
    u = str(url or "").strip().lower().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    if "github.com/" in u:
        idx = u.find("github.com/")
        parts = u[idx + len("github.com/") :].split("/")
        if len(parts) >= 2:
            return f"https://github.com/{parts[0]}/{parts[1]}"
    return u


def classify_star_tier(stars_count: int) -> str:
    if stars_count >= 500:
        return "tier-500-plus"
    if stars_count >= 250:
        return "tier-250-500"
    if stars_count >= 50:
        return "tier-50-250"
    return "tier-0-50"


def infer_topic_category(hint_cat_id: str | None, name: str, desc: str) -> str:
    blob = f"{name} {desc}".lower()
    if any(k in blob for k in ("termux", "terminal emulator", "ssh client", "adb", "shell", "compiler", "git client")):
        return "dev-terminal"
    if any(k in blob for k in ("music", "audio", "mp3", "podcast", "equalizer", "metrolist", "simpmusic", "lyrics", "spotify")):
        return "music-audio"
    if any(k in blob for k in ("newpipe", "libretube", "video player", "anime", "iptv", "jellyfin", "stremio", "ytdlnis", "youtube", "movie")):
        return "video-media"
    if any(k in blob for k in ("manga", "tachiyomi", "mihon", "ebook", "epub", "comic", "novel", "reader")):
        return "books-manga"
    if any(k in blob for k in ("image editor", "photo editor", "imagetoolbox", "camera", "gallery", "wallpaper")):
        return "camera-photos"
    if any(k in blob for k in ("emulator", "chess", "sudoku", "gameboy", "retroarch", "puzzle", "arcade", "2048", "game")) and "terminal" not in blob:
        return "games-emulators"
    if any(k in blob for k in ("adblock", "adaway", "vpn", "wireguard", "v2ray", "keepass", "authenticator", "2fa", "vault", "privacy", "firewall", "dns")):
        return "privacy-security"
    if any(k in blob for k in ("notes", "markdown", "todo", "calendar", "pdf", "scanner", "habit", "office", "tasks")):
        return "productivity-notes"
    if any(k in blob for k in ("telegram", "reddit", "mastodon", "bluesky", "matrix", "rss", "fediverse", "social", "chat client")):
        return "social-clients"
    if any(k in blob for k in ("ai", "llm", "chatgpt", "gemini", "ollama", "translate", "dictionary", "flashcard", "learn")):
        return "ai-learning"
    if any(k in blob for k in ("shizuku", "lsposed", "magisk", "icon pack", "widget", "theme", "material you", "substratum")):
        return "customization"
    if any(k in blob for k in ("expense", "budget", "wallet", "finance", "weather", "map", "navigation", "fitness", "health", "step counter")):
        return "finance-health"
    if hint_cat_id and hint_cat_id in CATEGORY_NAMES:
        return hint_cat_id
    return "utilities-tools"


class DeduplicateRegistry:
    """Prevents duplicate apps by repo URL, real packageName, apkUrl, or normalized title+dev."""

    def __init__(self):
        self.items: list[dict] = []
        self.by_id: dict[str, dict] = {}
        self.by_repo: dict[str, dict] = {}
        self.by_pkg: dict[str, dict] = {}
        self.by_apk_url: dict[str, dict] = {}
        self.by_name_dev: dict[tuple[str, str], dict] = {}
        self.duplicates_blocked: int = 0

    def register(self, app: dict) -> bool:
        app_id = app.get("id", "")
        repo_norm = normalize_repo_url(app.get("repoUrl", ""))
        pkg = str(app.get("packageName", "")).strip().lower()
        apk_url = str(app.get("apkUrl", "")).strip().lower()
        title_dev = (
            re.sub(r"[^a-z0-9]+", "", str(app.get("name", "")).lower()),
            re.sub(r"[^a-z0-9]+", "", str(app.get("developer", "")).lower()),
        )

        existing = (
            self.by_id.get(app_id)
            or (self.by_repo.get(repo_norm) if repo_norm else None)
            or (self.by_pkg.get(pkg) if pkg and not pkg.startswith("github.") else None)
            or (self.by_apk_url.get(apk_url) if apk_url and not apk_url.startswith("protected://") else None)
            or (self.by_name_dev.get(title_dev) if title_dev[0] and title_dev[1] else None)
        )
        if existing is not None:
            self.duplicates_blocked += 1
            # Enrich canonical item without creating a duplicate card
            if int(app.get("starsCount") or 0) > int(existing.get("starsCount") or 0):
                existing["starsCount"] = app["starsCount"]
            if not existing.get("screenshots") and app.get("screenshots"):
                existing["screenshots"] = app["screenshots"]
            if (not existing.get("iconUrl") or "avatars.githubusercontent.com" in existing.get("iconUrl", "")) and app.get("iconUrl"):
                existing["iconUrl"] = app["iconUrl"]
            return False

        self.items.append(app)
        if app_id:
            self.by_id[app_id] = app
        if repo_norm:
            self.by_repo[repo_norm] = app
        if pkg and not pkg.startswith("github."):
            self.by_pkg[pkg] = app
        if apk_url and not apk_url.startswith("protected://"):
            self.by_apk_url[apk_url] = app
        if title_dev[0] and title_dev[1]:
            self.by_name_dev[title_dev] = app
        return True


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
    with urllib.request.urlopen(req, timeout=20) as resp:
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
        if not any(arch in n for arch in ("arm64", "armeabi", "x86", "universal")):
            s += 25
        return s

    best = max(apks, key=score)
    if "debug" in best["name"].lower() and len(apks) > 1:
        non_debug = [a for a in apks if "debug" not in a["name"].lower()]
        if non_debug:
            best = max(non_debug, key=score)
    return best


def is_likely_sdk_library(name: str, desc: str) -> bool:
    blob = f"{name} {desc}".lower()
    sdk_markers = ("android library", "ui library", "jetpack compose library", "gradle plugin", "demo library", "widget library")
    app_markers = ("app", "player", "browser", "reader", "client", "manager", "downloader", "launcher", "wallet", "vault", "game")
    return any(m in blob for m in sdk_markers) and not any(m in name.lower() for m in app_markers)


def extract_package_name(node: dict) -> str:
    for key in ("appGradleKts", "appGradle", "composeAppGradleKts", "androidAppGradleKts", "flutterGradle"):
        blob = node.get(key)
        if blob and blob.get("text"):
            match = APP_ID_RE.search(blob["text"])
            if match:
                pkg = match.group(1)
                if "." in pkg and "$" not in pkg and not pkg.endswith(".test"):
                    return pkg
    manifest = node.get("androidManifest")
    if manifest and manifest.get("text"):
        m = MANIFEST_PKG_RE.search(manifest["text"])
        if m and "." in m.group(1):
            return m.group(1)
    owner_repo = node["nameWithOwner"].lower().replace("-", "").replace("_", "")
    owner, repo = owner_repo.split("/", 1)
    return f"github.{owner}.{repo}"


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


def parse_version_code(tag: str) -> int:
    digits = [int(re.sub(r"\D", "", p)) for p in tag.lstrip("vV").split(".") if re.sub(r"\D", "", p)]
    if not digits:
        return 1
    major = digits[0] if len(digits) > 0 else 0
    minor = digits[1] if len(digits) > 1 else 0
    patch = digits[2] if len(digits) > 2 else 0
    return min(999_999_999, major * 10_000 + minor * 100 + patch)


def repo_to_store_app(node: dict, hint_cat_id: str | None) -> dict | None:
    if not node or node.get("isArchived"):
        return None
    rel_nodes = (node.get("releases") or {}).get("nodes") or []
    rel = None
    assets = []
    apk = None
    for cand in rel_nodes:
        if not cand:
            continue
        cand_assets = (cand.get("releaseAssets") or {}).get("nodes") or []
        cand_apk = pick_best_apk_asset(cand_assets)
        if cand_apk:
            rel = cand
            assets = cand_assets
            apk = cand_apk
            break
    if not rel or not apk:
        return None

    desc = (node.get("description") or "").strip()
    if is_likely_sdk_library(node["name"], desc):
        return None

    full_name = node["nameWithOwner"]
    safe_id = "gh_" + re.sub(r"[^a-z0-9_]+", "_", full_name.lower()).strip("_")
    tag = rel.get("tagName") or "1.0.0"
    stars = int(node.get("stargazerCount") or 0)
    clean_name = node["name"].replace("-", " ").replace("_", " ").strip()
    topic_cat_id = infer_topic_category(hint_cat_id, clean_name, desc)
    tier_id = classify_star_tier(stars)

    if stars < 50:
        audit_status = "UNTRUSTED_LOW_STAR"
        badges = ["⚠️ Untrusted (0–50★) • Own Risk", f"★ {stars}", "Unaudited GitHub"]
    elif stars < 250:
        audit_status = "GITHUB_INDIE"
        badges = ["50–250★ Indie", f"★ {stars}", "GitHub Release"]
    elif stars < 500:
        audit_status = "GITHUB_TRUSTED"
        badges = ["250–500★ Trusted", f"★ {stars}", "GitHub Release"]
    else:
        audit_status = "GITHUB_VERIFIED"
        badges = ["500+★ Verified", f"★ {stars}", "GitHub Popular"]

    branch = (node.get("defaultBranchRef") or {}).get("name") or "main"
    if node.get("fastlaneIcon"):
        icon_url = f"https://raw.githubusercontent.com/{full_name}/{branch}/fastlane/metadata/android/en-US/images/icon.png"
    else:
        icon_url = (node.get("owner") or {}).get("avatarUrl") or ""

    entries = ((node.get("fastlaneScreens") or {}).get("entries") or [])
    imgs = sorted(
        e["name"] for e in entries
        if e.get("type") == "blob" and str(e.get("name", "")).lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
    )
    screenshots = [
        f"https://raw.githubusercontent.com/{full_name}/{branch}/fastlane/metadata/android/en-US/images/phoneScreenshots/{img}"
        for img in imgs[:6]
    ]

    variants = [
        {
            "name": a["name"],
            "apkUrl": a["downloadUrl"],
            "sizeBytes": int(a.get("size") or 0),
            "abiTag": detect_abi_tag(a["name"]),
        }
        for a in assets if str(a.get("name", "")).lower().endswith(".apk")
    ][:6]

    return {
        "id": safe_id,
        "name": clean_name[:80],
        "packageName": extract_package_name(node),
        "tagline": (
            f"⚠️ Untrusted ({stars}★) • Install at own risk — " + (desc[:85] if desc else clean_name)
            if stars < 50
            else (desc[:115] if desc else f"Open-source Android app by {(node.get('owner') or {}).get('login', 'GitHub')}")
        ),
        "description": desc or f"Official GitHub Release from {full_name}.",
        "category": CATEGORY_NAMES[topic_cat_id],
        "_topicCatId": topic_cat_id,
        "_tierId": tier_id,
        "developer": ((node.get("owner") or {}).get("login") or full_name.split("/")[0])[:60],
        "devId": "",
        "kycVerified": False,
        "auditStatus": audit_status,
        "isExorOriginal": False,
        "isOfflineFirst": False,
        "priceInr": 0,
        "payoutUpi": "",
        "escrowDays": 0,
        "starsCount": stars,
        "trustBadges": badges,
        "latestVersion": tag.lstrip("vV"),
        "versionCode": parse_version_code(tag),
        "minSdk": 24,
        "apkSizeBytes": int(apk.get("size") or 0),
        "apkUrl": apk["downloadUrl"],
        "sha256": "0" * 64,
        "signingCertSha256": "0" * 64,
        "repoUrl": node["url"],
        "iconUrl": icon_url,
        "screenshots": screenshots,
        "variants": variants,
        "permissions": [],
        "newPermissionsInUpdate": [],
        "changelog": (rel.get("description") or "").strip()[:400],
        "updatedAt": rel.get("publishedAt") or "",
    }


def quality_score(app: dict) -> tuple:
    score = int(app.get("starsCount") or 0) * 10
    if not str(app.get("packageName", "")).startswith("github."):
        score += 900
    screens = len(app.get("screenshots") or [])
    if screens >= 2:
        score += 1200
    elif screens == 1:
        score += 500
    icon = app.get("iconUrl") or ""
    if icon and "avatars.githubusercontent.com" not in icon:
        score += 700
    if app.get("updatedAt", "").startswith(("2025-", "2026-")):
        score += 400
    return (1 if app.get("isExorOriginal") else 0, score, app.get("updatedAt") or "")


def strip_internal_keys(app: dict) -> dict:
    return {k: v for k, v in app.items() if not k.startswith("_")}


def compact_search_entry(app: dict) -> dict:
    entry = strip_internal_keys(app)
    entry["description"] = entry.get("description", "")[:160]
    entry["changelog"] = ""
    entry["screenshots"] = (entry.get("screenshots") or [])[:2]
    entry["variants"] = (entry.get("variants") or [])[:2]
    return entry


def write_paginated_category(pages_dir: Path, cat_id: str, cat_name: str, apps: list[dict]) -> dict:
    total = len(apps)
    num_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    for page_idx in range(num_pages):
        chunk = [strip_internal_keys(a) for a in apps[page_idx * PAGE_SIZE : (page_idx + 1) * PAGE_SIZE]]
        page_num = page_idx + 1
        page_payload = {
            "categoryId": cat_id,
            "categoryName": cat_name,
            "page": page_num,
            "totalPages": num_pages,
            "totalApps": total,
            "apps": chunk,
        }
        (pages_dir / f"{cat_id}_p{page_num}.json").write_text(
            json.dumps(page_payload, separators=(",", ":")), encoding="utf-8"
        )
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
    registry = DeduplicateRegistry()

    for orig in curated.get("apps", []):
        copy = dict(orig)
        copy["_topicCatId"] = infer_topic_category(None, copy.get("name", ""), copy.get("category", ""))
        copy["_tierId"] = "tier-500-plus"
        registry.register(copy)

    for hint_cat, query, max_pages in GITHUB_QUERIES:
        cursor = None
        for page_i in range(max_pages):
            try:
                print(f"GitHub query: {query} (p{page_i + 1})", flush=True)
                res = graphql_search(query, token, cursor)
            except Exception as exc:
                print(f"Query warning ({query}): {exc}", file=sys.stderr, flush=True)
                break
            for node in res.get("nodes") or []:
                if not node:
                    continue
                app = repo_to_store_app(node, hint_cat)
                if app:
                    registry.register(app)
            page_info = res.get("pageInfo") or {}
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")

    all_apps = sorted(registry.items, key=quality_score, reverse=True)

    category_apps_map: dict[str, list[dict]] = {cid: [] for cid, _, _ in ALL_CATEGORY_DEFS}
    for app in all_apps:
        tid = app.get("_tierId")
        if tid in category_apps_map:
            category_apps_map[tid].append(app)
        cid = app.get("_topicCatId") or "utilities-tools"
        if cid in category_apps_map:
            category_apps_map[cid].append(app)

    category_summaries = []
    for cid, cname, icon_key in ALL_CATEGORY_DEFS:
        if cid == "tier-0-50":
            # Sort 0-50 star indie releases by most recently updated first so 0-star fresh apps shine!
            cat_list = sorted(category_apps_map[cid], key=lambda a: (a.get("updatedAt") or "", a.get("starsCount", 0)), reverse=True)
        else:
            cat_list = sorted(category_apps_map[cid], key=quality_score, reverse=True)
        summary = write_paginated_category(pages_dir, cid, cname, cat_list)
        summary["icon"] = icon_key
        category_summaries.append(summary)
        print(f"Category {cname}: {len(cat_list)} apps ({summary['pages']} pages)")

    all_summary = write_paginated_category(pages_dir, "all", "All GitHub Apps", all_apps)
    all_summary["icon"] = "Apps"

    non_games = [a for a in all_apps if a.get("_topicCatId") != "games-emulators" and not a.get("isExorOriginal")]
    games = category_apps_map["games-emulators"]

    featured_apps = [
        strip_internal_keys(a)
        for a in non_games
        if a.get("starsCount", 0) >= 50 and a.get("screenshots") and a.get("iconUrl")
    ][:12]
    if not featured_apps:
        featured_apps = [strip_internal_keys(a) for a in non_games[:10]]
    top_apps = [strip_internal_keys(a) for a in non_games if a.get("starsCount", 0) >= 250][:30]
    updated_recent = [
        strip_internal_keys(a)
        for a in sorted([a for a in all_apps if a.get("updatedAt")], key=lambda x: x.get("updatedAt", ""), reverse=True)[:30]
    ]
    featured_games = [strip_internal_keys(a) for a in games if a.get("screenshots")][:10] or [strip_internal_keys(a) for a in games[:8]]
    top_games = [strip_internal_keys(a) for a in games[:30]]
    category_rows = {
        cid: [strip_internal_keys(a) for a in category_apps_map[cid][:12]]
        for cid, _, _ in ALL_CATEGORY_DEFS
    }

    home_feed = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "featuredApps": featured_apps,
        "topApps": top_apps,
        "updatedRecentApps": updated_recent,
        "featuredGames": featured_games,
        "topGames": top_games,
        "categoryRows": category_rows,
    }
    (catalog_dir / "home_feed.json").write_text(json.dumps(home_feed, separators=(",", ":")), encoding="utf-8")

    search_entries = [compact_search_entry(a) for a in all_apps]
    (catalog_dir / "search_index.json").write_text(json.dumps(search_entries, separators=(",", ":")), encoding="utf-8")

    index_payload = {
        "storeVersion": int(curated.get("storeVersion", 3)) + 10,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "totalIndexedApps": len(all_apps),
        "homeFeedUrl": f"{RAW_BASE}/home_feed.json",
        "searchIndexUrl": f"{RAW_BASE}/search_index.json",
        "categories": [all_summary] + category_summaries,
    }
    (catalog_dir / "index.json").write_text(json.dumps(index_payload, indent=2) + "\n", encoding="utf-8")
    print(f"Done! Pure GitHub Apps: {len(all_apps)} (blocked {registry.duplicates_blocked} duplicates) across {len(category_summaries)} categories & star tiers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
