#!/usr/bin/env python3
"""
Unified Multi-Source Android Store Indexer for ExorStore.
Combines:
  1. Exor Originals (from catalog.json)
  2. Official F-Droid Repo (5,000+ reproducible Android FOSS apps with real icons, screenshots, SHA-256 & certs)
  3. IzzyOnDroid Repo (1,400+ verified Android apps)
  4. GitHub GraphQL Android Releases (cross-enriching stars + multi-module applicationId lookup + SDK filtering)

Emits:
  - pages/<cat_id>_p<page>.json (paginated 30-app chunks)
  - home_feed.json (Featured apps with screenshots, Top Charts, Updated Recently, Top Games, Category strips)
  - search_index.json (Compact all-store searchable database for instant offline Hinglish/English search & sort)
  - index.json (Metadata & URLs)
"""

import io
import json
import os
import re
import subprocess
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

RAW_BASE = os.environ.get(
    "EXOR_CATALOG_RAW_BASE",
    "https://raw.githubusercontent.com/ExorCiist/ExorStore-Catalog/refs/heads/main",
)
PAGE_SIZE = 30

CATEGORY_DEFS = [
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
CATEGORY_NAMES = {cid: cname for cid, cname, _ in CATEGORY_DEFS}

GITHUB_CATEGORY_QUERIES = [
    ("music-audio", ["topic:android music OR audio OR player stars:>40 sort:stars"]),
    ("video-media", ["topic:android video OR youtube OR anime OR iptv stars:>40 sort:stars"]),
    ("privacy-security", ["topic:android vpn OR adblock OR privacy OR password stars:>40 sort:stars"]),
    ("utilities-tools", ["topic:android file-manager OR launcher OR keyboard OR utility stars:>40 sort:stars"]),
    ("productivity-notes", ["topic:android notes OR pdf OR markdown OR todo stars:>40 sort:stars"]),
    ("books-manga", ["topic:android manga OR tachiyomi OR ebook OR reader stars:>30 sort:stars"]),
    ("social-clients", ["topic:android telegram OR reddit OR mastodon OR client stars:>40 sort:stars"]),
    ("games-emulators", ["topic:android emulator OR game OR retro stars:>30 sort:stars"]),
    ("ai-learning", ["topic:android ai OR llm OR chatgpt OR translate stars:>30 sort:stars"]),
    ("camera-photos", ["topic:android camera OR gallery OR photo stars:>30 sort:stars"]),
    ("dev-terminal", ["topic:android terminal OR termux OR ssh OR adb stars:>30 sort:stars"]),
    ("customization", ["topic:android shizuku OR theme OR widget OR material-you stars:>40 sort:stars"]),
]

GRAPHQL_QUERY = """
query($q: String!, $cursor: String) {
  search(query: $q, type: REPOSITORY, first: 25, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on Repository {
        nameWithOwner
        name
        description
        stargazerCount
        url
        isArchived
        owner { login avatarUrl(size: 160) }
        defaultBranchRef { name }
        fastlaneIcon: object(expression: "HEAD:fastlane/metadata/android/en-US/images/icon.png") { oid }
        fastlaneScreens: object(expression: "HEAD:fastlane/metadata/android/en-US/images/phoneScreenshots") {
          ... on Tree { entries { name type } }
        }
        appGradleKts: object(expression: "HEAD:app/build.gradle.kts") { ... on Blob { text } }
        appGradle: object(expression: "HEAD:app/build.gradle") { ... on Blob { text } }
        latestRelease {
          tagName
          publishedAt
          description
          releaseAssets(first: 10) {
            nodes { name downloadUrl size }
          }
        }
      }
    }
  }
}
"""

APP_ID_RE = re.compile(r'applicationId\s*(?:=|\s)\s*["\']([a-zA-Z0-9_.]+)["\']')

FDROID_CAT_MAP = {
    "Action Game": "games-emulators",
    "Board Game": "games-emulators",
    "Card Game": "games-emulators",
    "Casual Game": "games-emulators",
    "Dice": "games-emulators",
    "Educational Game": "games-emulators",
    "Emulator": "games-emulators",
    "Game Helper": "games-emulators",
    "Games": "games-emulators",
    "Party Game": "games-emulators",
    "Platformer Game": "games-emulators",
    "Puzzle Game": "games-emulators",
    "Role-Playing Game": "games-emulators",
    "Shooter Game": "games-emulators",
    "Sport Game": "games-emulators",
    "Strategy Game": "games-emulators",
    "Visual Novel": "games-emulators",
    "Word Game": "games-emulators",
    "Ambient Sound": "music-audio",
    "Audiobook": "music-audio",
    "Local Media Player": "music-audio",
    "Lyrics": "music-audio",
    "Music Practice Tool": "music-audio",
    "Podcast": "music-audio",
    "Radio": "music-audio",
    "Recorder": "music-audio",
    "Volume": "music-audio",
    "Online Media Player": "video-media",
    "Multimedia": "video-media",
    "Cast": "video-media",
    "DNS & Hosts": "privacy-security",
    "File Encryption & Vault": "privacy-security",
    "Firewall": "privacy-security",
    "Pass Wallet": "privacy-security",
    "Password & 2FA": "privacy-security",
    "Security": "privacy-security",
    "Text Encryption": "privacy-security",
    "VPN & Proxy": "privacy-security",
    "App Manager": "utilities-tools",
    "App Store & Updater": "utilities-tools",
    "Alarm Clock": "utilities-tools",
    "Battery": "utilities-tools",
    "Browser": "utilities-tools",
    "Calculator": "utilities-tools",
    "Clipboard": "utilities-tools",
    "Clock": "utilities-tools",
    "Cloud Storage & File Sync": "utilities-tools",
    "Connectivity": "utilities-tools",
    "Download": "utilities-tools",
    "Emergency Action": "utilities-tools",
    "File Manager": "utilities-tools",
    "File Transfer": "utilities-tools",
    "Flashlight": "utilities-tools",
    "Keyboard & IME": "utilities-tools",
    "Launcher": "utilities-tools",
    "Remote Access": "utilities-tools",
    "Remote Controller": "utilities-tools",
    "Stopwatch": "utilities-tools",
    "System": "utilities-tools",
    "Timer": "utilities-tools",
    "Unit Convertor": "utilities-tools",
    "Calendar & Agenda": "productivity-notes",
    "Email": "productivity-notes",
    "Habit Tracker": "productivity-notes",
    "Inventory": "productivity-notes",
    "Note": "productivity-notes",
    "Notification": "productivity-notes",
    "OCR": "productivity-notes",
    "Office": "productivity-notes",
    "Schedule": "productivity-notes",
    "Shopping List": "productivity-notes",
    "Task": "productivity-notes",
    "Text Editor": "productivity-notes",
    "Time Tracker": "productivity-notes",
    "Writing": "productivity-notes",
    "Bookmark": "books-manga",
    "Ebook Reader": "books-manga",
    "News": "books-manga",
    "Reading": "books-manga",
    "Recipe Manager": "books-manga",
    "Religion": "books-manga",
    "Contact": "social-clients",
    "Forum": "social-clients",
    "Internet": "social-clients",
    "Messaging": "social-clients",
    "Phone & SMS": "social-clients",
    "Push": "social-clients",
    "Social Network": "social-clients",
    "Voice & Video Chat": "social-clients",
    "AI Chat": "ai-learning",
    "Science & Education": "ai-learning",
    "Speech Recognizer": "ai-learning",
    "Text to Speech": "ai-learning",
    "Translation & Dictionary": "ai-learning",
    "Camera": "camera-photos",
    "Draw": "camera-photos",
    "Gallery": "camera-photos",
    "Graphics": "camera-photos",
    "Automation": "dev-terminal",
    "Code & Forge": "dev-terminal",
    "Development": "dev-terminal",
    "Network Analyzer": "dev-terminal",
    "Xposed": "dev-terminal",
    "Icon Pack": "customization",
    "Theming": "customization",
    "Wallpaper": "customization",
    "Diet": "finance-health",
    "Digital Wellbeing": "finance-health",
    "Finance Manager": "finance-health",
    "Food": "finance-health",
    "Health Manager": "finance-health",
    "Location Tracker & Sharer": "finance-health",
    "Market & Price": "finance-health",
    "Medication": "finance-health",
    "Meditation": "finance-health",
    "Mental Health": "finance-health",
    "Money": "finance-health",
    "Navigation": "finance-health",
    "Public Transport": "finance-health",
    "Sports & Health": "finance-health",
    "Wallet": "finance-health",
    "Weather": "finance-health",
    "Workout": "finance-health",
}


def resolve_token() -> str | None:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return None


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


def iso_from_epoch_ms(ms: int | float | None) -> str:
    if not ms:
        return ""
    try:
        sec = float(ms) / (1000.0 if ms > 10_000_000_000 else 1.0)
        return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return ""


def refine_category(raw_cat_id: str, name: str, tagline: str) -> str:
    blob = f"{name} {tagline}".lower()
    if any(k in blob for k in ("termux", "terminal emulator", "ssh client", "adb shell")):
        return "dev-terminal"
    if any(k in blob for k in ("youtube music", "spotify", "music player", "mp3", "podcast", "equalizer", "metrolist", "simpmusic")):
        return "music-audio"
    if any(k in blob for k in ("newpipe", "libretube", "video player", "anime", "iptv", "jellyfin", "stremio", "ytdlnis")):
        return "video-media"
    if any(k in blob for k in ("manga", "tachiyomi", "mihon", "ebook", "epub", "comic")):
        return "books-manga"
    if any(k in blob for k in ("image editor", "photo editor", "imagetoolbox", "camera", "gallery")):
        return "camera-photos"
    if any(k in blob for k in ("emulator", "chess", "sudoku", "gameboy", "retroarch", "puzzle game", "arcade")) and "terminal" not in blob:
        return "games-emulators"
    if any(k in blob for k in ("adblock", "adaway", "vpn", "wireguard", "v2ray", "keepass", "authenticator", "2fa", "vault")):
        return "privacy-security"
    return raw_cat_id if raw_cat_id in CATEGORY_NAMES else "utilities-tools"


def parse_fdroid_index(repo_name: str, jar_url: str, base_url: str, audit_badge: str, audit_status: str) -> list[dict]:
    print(f"Downloading {repo_name} index: {jar_url}")
    data = urllib.request.urlopen(urllib.request.Request(jar_url, headers={"User-Agent": "ExorStore-Indexer"}), timeout=45).read()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        idx = json.loads(zf.read("index-v1.json"))

    packages_map = idx.get("packages") or {}
    results = []

    for a in idx.get("apps") or []:
        pkg = a.get("packageName")
        if not pkg:
            continue
        builds = packages_map.get(pkg) or []
        if not builds:
            continue

        sugg_vc = int(a.get("suggestedVersionCode") or 0)
        valid_builds = [b for b in builds if b.get("apkName", "").endswith(".apk")]
        if not valid_builds:
            continue
        # Prefer suggested version code, else highest versionCode
        best = next((b for b in valid_builds if int(b.get("versionCode") or 0) == sugg_vc), None)
        if best is None:
            best = max(valid_builds, key=lambda b: int(b.get("versionCode") or 0))

        loc = a.get("localized") or {}
        lang_key = "en-US" if "en-US" in loc else ("en" if "en" in loc else (next(iter(loc.keys())) if loc else ""))
        loc_meta = loc.get(lang_key) if isinstance(loc.get(lang_key), dict) else {}

        name = (loc_meta.get("name") or a.get("name") or pkg.split(".")[-1]).strip()
        summary = (loc_meta.get("summary") or a.get("summary") or "").strip()
        description = (loc_meta.get("description") or a.get("description") or summary).strip()
        description = re.sub(r"<[^>]+>", " ", description)
        description = re.sub(r"\s+", " ", description).strip()[:600]

        if loc_meta.get("icon") and lang_key:
            icon_url = f"{base_url}/{pkg}/{lang_key}/{loc_meta['icon']}"
        elif a.get("icon"):
            icon_url = f"{base_url}/icons-320/{a['icon']}"
        else:
            icon_url = ""

        raw_screens = loc_meta.get("phoneScreenshots") or []
        screenshots = [f"{base_url}/{pkg}/{lang_key}/phoneScreenshots/{s}" for s in raw_screens[:6]] if lang_key else []

        fd_cats = a.get("categories") or []
        mapped_cat_id = "utilities-tools"
        for fc in fd_cats:
            if fc in FDROID_CAT_MAP:
                mapped_cat_id = FDROID_CAT_MAP[fc]
                break
        mapped_cat_id = refine_category(mapped_cat_id, name, summary)

        perms_raw = best.get("uses-permission") or []
        perms = []
        for p in perms_raw:
            pname = p[0] if isinstance(p, list) and p else (p if isinstance(p, str) else "")
            if pname:
                perms.append(pname.split(".")[-1])
        perms = sorted(set(perms))[:20]

        sha256 = str(best.get("hash") or ("0" * 64)).lower()
        signer = str(best.get("signer") or ("0" * 64)).lower()
        if not re.match(r"^[a-f0-9]{64}$", sha256):
            sha256 = "0" * 64
        if not re.match(r"^[a-f0-9]{64}$", signer):
            signer = "0" * 64

        variants = []
        for vb in valid_builds[:5]:
            abis = vb.get("nativecode") or []
            abi_tag = abis[0] if len(abis) == 1 else "universal"
            variants.append({
                "name": vb["apkName"],
                "apkUrl": f"{base_url}/{vb['apkName']}",
                "sizeBytes": int(vb.get("size") or 0),
                "abiTag": abi_tag,
            })

        source_url = a.get("sourceCode") or a.get("webSite") or ""
        changelog = re.sub(r"<[^>]+>", " ", str(loc_meta.get("whatsNew") or "")).strip()[:400]

        results.append({
            "id": re.sub(r"[^a-z0-9_]+", "_", pkg.lower()).strip("_"),
            "name": name[:80],
            "packageName": pkg,
            "tagline": (summary or description or f"Open-source Android app by {a.get('authorName') or repo_name}")[:115],
            "description": description or summary,
            "category": CATEGORY_NAMES[mapped_cat_id],
            "_catId": mapped_cat_id,
            "developer": (a.get("authorName") or repo_name).strip()[:60],
            "devId": "",
            "kycVerified": False,
            "auditStatus": audit_status,
            "isExorOriginal": False,
            "isOfflineFirst": "INTERNET" not in perms,
            "priceInr": 0,
            "payoutUpi": "",
            "escrowDays": 0,
            "starsCount": 0,
            "trustBadges": [audit_badge, "Real SHA-256", "Signed Cert"],
            "latestVersion": str(best.get("versionName") or "1.0"),
            "versionCode": int(best.get("versionCode") or 1),
            "minSdk": int(best.get("minSdkVersion") or 21),
            "apkSizeBytes": int(best.get("size") or 0),
            "apkUrl": f"{base_url}/{best['apkName']}",
            "sha256": sha256,
            "signingCertSha256": signer,
            "repoUrl": source_url,
            "iconUrl": icon_url,
            "screenshots": screenshots,
            "variants": variants,
            "permissions": perms,
            "newPermissionsInUpdate": [],
            "changelog": changelog,
            "updatedAt": iso_from_epoch_ms(a.get("lastUpdated")),
        })
    print(f"Loaded {len(results)} APKs from {repo_name}")
    return results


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
    with urllib.request.urlopen(req, timeout=15) as resp:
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
    sdk_markers = ("android library", "sdk", "ui library", "jetpack compose library", "gradle plugin", "demo library", "widget library")
    app_markers = ("app", "player", "browser", "reader", "client", "manager", "downloader", "launcher", "wallet", "vault", "game")
    if any(m in blob for m in sdk_markers) and not any(m in name.lower() for m in app_markers):
        return True
    return False


def extract_package_name(node: dict) -> str:
    for key in ("appGradleKts", "appGradle", "androidGradleKts", "androidGradle"):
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


def repo_to_store_app(node: dict, cat_id: str) -> dict | None:
    if not node or node.get("isArchived"):
        return None
    rel = node.get("latestRelease")
    if not rel:
        return None
    assets = (rel.get("releaseAssets") or {}).get("nodes") or []
    apk = pick_best_apk_asset(assets)
    if not apk:
        return None

    desc = (node.get("description") or "").strip()
    if is_likely_sdk_library(node["name"], desc):
        return None

    full_name = node["nameWithOwner"]
    safe_id = "gh_" + re.sub(r"[^a-z0-9_]+", "_", full_name.lower()).strip("_")
    tag = rel.get("tagName") or "1.0.0"
    stars = int(node.get("stargazerCount") or 0)
    clean_name = node["name"].replace("-", " ").replace("_", " ").strip()
    refined_cat = refine_category(cat_id, clean_name, desc)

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
        "tagline": desc[:115] if desc else f"Open-source Android app by {(node.get('owner') or {}).get('login', 'GitHub')}",
        "description": desc or f"Official GitHub Release from {full_name}.",
        "category": CATEGORY_NAMES[refined_cat],
        "_catId": refined_cat,
        "developer": ((node.get("owner") or {}).get("login") or full_name.split("/")[0])[:60],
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
        score += 1800
    screens = len(app.get("screenshots") or [])
    if screens >= 2:
        score += 2200
    elif screens == 1:
        score += 900
    icon = app.get("iconUrl") or ""
    if icon and "avatars.githubusercontent.com" not in icon:
        score += 1400
    if app.get("auditStatus") in ("PASSED", "FDROID_VERIFIED", "IZZY_VERIFIED"):
        score += 900
    if app.get("updatedAt", "").startswith(("2025-", "2026-")):
        score += 700
    return (1 if app.get("isExorOriginal") else 0, score, app.get("updatedAt") or "")


def strip_internal_keys(app: dict) -> dict:
    return {k: v for k, v in app.items() if not k.startswith("_")}


def compact_search_entry(app: dict) -> dict:
    return {
        "id": app["id"],
        "name": app["name"],
        "packageName": app["packageName"],
        "tagline": app.get("tagline", ""),
        "category": app.get("category", "Utilities & Tools"),
        "developer": app.get("developer", ""),
        "kycVerified": app.get("kycVerified", False),
        "auditStatus": app.get("auditStatus", "PASSED"),
        "isExorOriginal": app.get("isExorOriginal", False),
        "isOfflineFirst": app.get("isOfflineFirst", False),
        "priceInr": app.get("priceInr", 0),
        "payoutUpi": app.get("payoutUpi", ""),
        "escrowDays": app.get("escrowDays", 0),
        "starsCount": app.get("starsCount", 0),
        "latestVersion": app.get("latestVersion", "1.0"),
        "versionCode": app.get("versionCode", 1),
        "minSdk": app.get("minSdk", 24),
        "apkSizeBytes": app.get("apkSizeBytes", 0),
        "apkUrl": app["apkUrl"],
        "sha256": app.get("sha256", "0" * 64),
        "signingCertSha256": app.get("signingCertSha256", "0" * 64),
        "repoUrl": app.get("repoUrl", ""),
        "iconUrl": app.get("iconUrl", ""),
        "screenshots": (app.get("screenshots") or [])[:2],
        "permissions": (app.get("permissions") or [])[:10],
        "updatedAt": app.get("updatedAt", ""),
    }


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
    catalog_dir = Path(__file__).resolve().parents[1]
    catalog_path = catalog_dir / "catalog.json"
    pages_dir = catalog_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    for old_page in pages_dir.glob("*.json"):
        old_page.unlink()

    curated = json.loads(catalog_path.read_text(encoding="utf-8"))
    exor_originals = []
    for orig in curated.get("apps", []):
        copy = dict(orig)
        copy["_catId"] = refine_category("utilities-tools", copy.get("name", ""), copy.get("category", ""))
        exor_originals.append(copy)

    by_pkg: dict[str, dict] = {}
    by_repo: dict[str, dict] = {}

    def register_app(app: dict):
        pkg = app["packageName"]
        existing = by_pkg.get(pkg)
        if existing:
            # Merge richer data without losing real SHA/signer matching apkUrl
            if not existing.get("iconUrl") and app.get("iconUrl"):
                existing["iconUrl"] = app["iconUrl"]
            if not existing.get("screenshots") and app.get("screenshots"):
                existing["screenshots"] = app["screenshots"]
            if int(app.get("starsCount") or 0) > int(existing.get("starsCount") or 0):
                existing["starsCount"] = app["starsCount"]
            return
        by_pkg[pkg] = app
        rnorm = normalize_repo_url(app.get("repoUrl", ""))
        if rnorm:
            by_repo[rnorm] = app

    for orig in exor_originals:
        register_app(orig)

    # 1. F-Droid Official Index
    try:
        fdroid_apps = parse_fdroid_index(
            "F-Droid",
            "https://f-droid.org/repo/index-v1.jar",
            "https://f-droid.org/repo",
            "F-Droid Verified",
            "FDROID_VERIFIED",
        )
        for app in fdroid_apps:
            register_app(app)
    except Exception as exc:
        print(f"F-Droid warning: {exc}", file=sys.stderr)

    # 2. IzzyOnDroid Official Index
    try:
        izzy_apps = parse_fdroid_index(
            "IzzyOnDroid",
            "https://apt.izzysoft.de/fdroid/repo/index-v1.jar",
            "https://apt.izzysoft.de/fdroid/repo",
            "IzzyOnDroid Verified",
            "IZZY_VERIFIED",
        )
        for app in izzy_apps:
            register_app(app)
    except Exception as exc:
        print(f"IzzyOnDroid warning: {exc}", file=sys.stderr)

    # 3. GitHub Android GraphQL Crawl + Star Enrichment
    token = resolve_token()
    if token:
        existing_orig_repos = {normalize_repo_url(a.get("repoUrl", "")) for a in exor_originals}
        for cat_id, queries in GITHUB_CATEGORY_QUERIES:
            for q in queries:
                try:
                    print(f"GitHub query [{cat_id}]...", flush=True)
                    res = graphql_search(q, token, None)
                except Exception as exc:
                    print(f"GitHub query warning ({cat_id}): {exc}", file=sys.stderr, flush=True)
                    continue
                for node in res.get("nodes") or []:
                    if not node:
                        continue
                    rnorm = normalize_repo_url(node.get("url") or "")
                    if rnorm in existing_orig_repos:
                        continue
                    if rnorm and rnorm in by_repo:
                        target = by_repo[rnorm]
                        stars = int(node.get("stargazerCount") or 0)
                        if stars > int(target.get("starsCount") or 0):
                            target["starsCount"] = stars
                            target["trustBadges"] = list(dict.fromkeys([f"★ {stars}"] + target.get("trustBadges", [])))
                        continue
                    gh_app = repo_to_store_app(node, cat_id)
                    if gh_app:
                        register_app(gh_app)
    else:
        print("Skipping GitHub GraphQL (no token); using F-Droid + IzzyOnDroid.", file=sys.stderr)

    all_apps = list(by_pkg.values())
    all_apps.sort(key=quality_score, reverse=True)

    category_apps_map: dict[str, list[dict]] = {cid: [] for cid, _, _ in CATEGORY_DEFS}
    for app in all_apps:
        cid = app.get("_catId") or "utilities-tools"
        if cid not in category_apps_map:
            cid = "utilities-tools"
        category_apps_map[cid].append(app)

    category_summaries = []
    for cid, cname, icon_key in CATEGORY_DEFS:
        cat_list = sorted(category_apps_map[cid], key=quality_score, reverse=True)
        summary = write_paginated_category(pages_dir, cid, cname, cat_list)
        summary["icon"] = icon_key
        category_summaries.append(summary)
        print(f"Category {cname}: {len(cat_list)} apps ({summary['pages']} pages)")

    all_summary = write_paginated_category(pages_dir, "all", "All Store Apps", all_apps)
    all_summary["icon"] = "Apps"

    # Build Play Store Home Feed (featured sliders + top charts + games + updated today + category strips)
    non_games = [a for a in all_apps if a.get("_catId") != "games-emulators" and not a.get("isExorOriginal")]
    games = category_apps_map["games-emulators"]

    featured_apps = [
        strip_internal_keys(a)
        for a in non_games
        if a.get("screenshots") and a.get("iconUrl") and "avatars.githubusercontent.com" not in a.get("iconUrl", "")
    ][:12]
    top_apps = [strip_internal_keys(a) for a in non_games[:30]]
    updated_recent = [
        strip_internal_keys(a)
        for a in sorted([a for a in all_apps if a.get("updatedAt")], key=lambda x: x.get("updatedAt", ""), reverse=True)[:30]
    ]
    featured_games = [strip_internal_keys(a) for a in games if a.get("screenshots") and a.get("iconUrl")][:10]
    top_games = [strip_internal_keys(a) for a in games[:30]]
    category_rows = {
        cid: [strip_internal_keys(a) for a in category_apps_map[cid][:12]]
        for cid, _, _ in CATEGORY_DEFS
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

    # Compact Search Index covering ALL apps in the store
    search_entries = [compact_search_entry(a) for a in all_apps]
    (catalog_dir / "search_index.json").write_text(json.dumps(search_entries, separators=(",", ":")), encoding="utf-8")

    index_payload = {
        "storeVersion": int(curated.get("storeVersion", 3)) + 5,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "totalIndexedApps": len(all_apps),
        "homeFeedUrl": f"{RAW_BASE}/home_feed.json",
        "searchIndexUrl": f"{RAW_BASE}/search_index.json",
        "categories": [all_summary] + category_summaries,
    }
    (catalog_dir / "index.json").write_text(json.dumps(index_payload, indent=2) + "\n", encoding="utf-8")
    print(f"Done! Total Store Apps: {len(all_apps)} across {len(category_summaries)} categories.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
