"""Community OS catalog and GitHub Releases fetcher for R36S firmwares."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from r36studio.config import load_config, update_config
from r36studio.paths import get_database_dir

GITHUB_REPO_RE = re.compile(
    r"(?:https?://(?:www\.)?github\.com/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git|/.*)?$"
)
RELEASE_CACHE_TTL = 3600  # 1 hour
IMAGE_ASSET_EXTS = (".img.xz", ".img.gz", ".img.zip", ".img", ".xz", ".gz", ".zip", ".7z")
MULTIPART_ASSET_RE = re.compile(
    r"^(?P<base>.+?\.(?:7z|zip|rar|xz|gz|img))\.(?P<part>\d{3})$",
    re.IGNORECASE,
)


def is_image_asset_name(name: str) -> bool:
    low = (name or "").strip().lower()
    if not low:
        return False
    if low.endswith(IMAGE_ASSET_EXTS):
        return True
    return bool(MULTIPART_ASSET_RE.match(low))


def group_release_assets(assets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group split archive volumes (.7z.001/.002) into single downloadable bundles while preserving single assets."""
    multi_map: dict[str, dict[str, Any]] = {}
    groups: list[dict[str, Any]] = []

    for asset in assets or []:
        name = str(asset.get("name") or "")
        m = MULTIPART_ASSET_RE.match(name)
        if m:
            base = m.group("base")
            part_num = int(m.group("part"))
            key = base.lower()
            entry = multi_map.get(key)
            if not entry:
                entry = {
                    "base_name": base,
                    "is_image": True,
                    "is_multipart": True,
                    "parts": [],
                }
                multi_map[key] = entry
            entry["parts"].append({
                "part_number": part_num,
                "name": name,
                "size_bytes": int(asset.get("size_bytes") or 0),
                "download_url": str(asset.get("download_url") or ""),
            })
        else:
            groups.append({
                "base_name": name,
                "is_image": bool(asset.get("is_image")),
                "is_multipart": False,
                "part_count": 1,
                "total_size_bytes": int(asset.get("size_bytes") or 0),
                "parts": [
                    {
                        "part_number": 1,
                        "name": name,
                        "size_bytes": int(asset.get("size_bytes") or 0),
                        "download_url": str(asset.get("download_url") or ""),
                    }
                ],
            })

    for entry in multi_map.values():
        entry["parts"].sort(key=lambda p: p["part_number"])
        entry["part_count"] = len(entry["parts"])
        entry["total_size_bytes"] = sum(p["size_bytes"] for p in entry["parts"])
        groups.append(entry)

    groups.sort(key=lambda g: (not g["is_image"], g["base_name"].lower()))
    return groups


def _release_has_image_assets(rel_data: Optional[dict[str, Any]]) -> bool:
    if not rel_data:
        return False
    return any(is_image_asset_name(str(a.get("name") or "")) for a in (rel_data.get("assets") or []))


def select_best_release_with_images(
    latest_rel: Optional[dict[str, Any]],
    recent_releases: list[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Prefer latest release if it has OS image assets; otherwise fall back to newest release with images."""
    if _release_has_image_assets(latest_rel):
        return latest_rel
    for rel in recent_releases or []:
        if rel.get("draft"):
            continue
        if _release_has_image_assets(rel):
            return rel
    return latest_rel or (recent_releases[0] if recent_releases else None)


def parse_github_repo(url_or_slug: str) -> Optional[str]:
    """Extract canonical 'owner/repo' from a GitHub URL or slug."""
    cleaned = url_or_slug.strip().rstrip("/")
    m = GITHUB_REPO_RE.match(cleaned)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    if owner.lower() in {"http:", "https:"}:
        return None
    return f"{owner}/{repo}"


class OsManagerService:
    def __init__(self, database_dir: Optional[Path] = None) -> None:
        self.database_dir = database_dir or get_database_dir()
        self.cache_path = self.database_dir / "os_releases_cache.json"

    def _load_builtin_catalog(self) -> list[dict[str, Any]]:
        cat_path = self.database_dir / "os_catalog.json"
        if not cat_path.is_file():
            return []
        try:
            data = json.loads(cat_path.read_text(encoding="utf-8"))
            return data.get("systems", [])
        except Exception:
            return []

    def _load_release_cache(self) -> dict[str, Any]:
        if not self.cache_path.is_file():
            return {}
        try:
            return json.loads(self.cache_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_release_cache(self, cache: dict[str, Any]) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")

    def _load_hardware_families(self) -> dict[str, Any]:
        hw_path = self.database_dir / "hardware_families.json"
        if not hw_path.is_file():
            return {}
        try:
            return json.loads(hw_path.read_text(encoding="utf-8")).get("families", {})
        except Exception:
            return {}

    def get_catalog(self, hardware_family: str = "unknown") -> dict[str, Any]:
        builtin = self._load_builtin_catalog()
        hw_families = self._load_hardware_families()
        fam_meta = hw_families.get(hardware_family) or {}
        custom_repos = load_config().get("custom_os_repos", [])

        compatible: list[dict[str, Any]] = []
        incompatible: list[dict[str, Any]] = []
        community_custom: list[dict[str, Any]] = []

        all_entries: list[dict[str, Any]] = []
        for entry in builtin:
            repo_slug = parse_github_repo(entry.get("homepage", "")) or ""
            all_entries.append({**entry, "github_repo": repo_slug, "is_custom": False})
        for custom in custom_repos:
            all_entries.append({**custom, "is_custom": True})

        for item in all_entries:
            targets = item.get("target_hardware") or ["original_r36s", "clone_k36"]
            raw_status = item.get("status", "")
            maint = item.get("maintenance_status", "active")
            is_custom = bool(item.get("is_custom", False))

            if hardware_family == "incompatible_fake":
                reason = fam_meta.get(
                    "incompatible_reason",
                    "Chip não-RK3326 detectado — nenhuma imagem ArkOS/dArkOS/ROCKNIX/AmberELEC é compatível.",
                )
                enriched = {**item, "compat_status": "incompatible", "reason": reason}
                incompatible.append(enriched)
            elif hardware_family in {"unknown", "ambiguous"} or "universal" in targets:
                status = (
                    "caution"
                    if hardware_family in {"unknown", "ambiguous"}
                    else ("recommended" if raw_status.startswith("recommended") and maint == "active" else "compatible")
                )
                reason = (
                    "Hardware não confirmado ou ambíguo — verifique seu DTB antes de gravar."
                    if hardware_family in {"unknown", "ambiguous"}
                    else "Compatível com placas originais e clones."
                )
                enriched = {**item, "compat_status": status, "reason": reason}
                compatible.append(enriched)
            elif hardware_family in targets:
                status = "recommended" if (raw_status.startswith("recommended") and maint == "active") else "compatible"
                if maint in {"archived", "legacy"}:
                    reason = "Compatível com sua placa, mas arquivado/legado — prefira opções ativas."
                elif status == "recommended":
                    reason = f"Recomendado para {fam_meta.get('short_label') or hardware_family}."
                else:
                    reason = f"Compatível com {fam_meta.get('short_label') or hardware_family}."
                enriched = {**item, "compat_status": status, "reason": reason}
                compatible.append(enriched)
            else:
                reason = fam_meta.get(
                    "incompatible_reason",
                    "Não compatível com a família de placa detectada.",
                )
                enriched = {**item, "compat_status": "incompatible", "reason": reason}
                incompatible.append(enriched)

            if is_custom:
                community_custom.append(enriched)

        compatible.sort(
            key=lambda x: (
                0 if x.get("compat_status") == "recommended" else (2 if x.get("maintenance_status") in {"archived", "legacy", "stock"} else 1),
                x.get("name", "").lower(),
            )
        )

        return {
            "hardware_family": hardware_family,
            "compatible": compatible,
            "incompatible": incompatible,
            "custom_count": len(community_custom),
        }

    def fetch_github_release(self, repo_or_url: str, force_refresh: bool = False) -> dict[str, Any]:
        repo = parse_github_repo(repo_or_url)
        if not repo:
            raise ValueError("URL ou repositório GitHub inválido. Use o formato 'usuario/repositorio' ou link do GitHub.")

        cache = self._load_release_cache()
        cached = cache.get(repo.lower())
        if (
            not force_refresh
            and cached
            and (time.time() - cached.get("_fetched_at", 0)) < RELEASE_CACHE_TTL
        ):
            return cached["data"]

        headers = {
            "User-Agent": "R36Studio/0.2.0",
            "Accept": "application/vnd.github+json",
        }
        with httpx.Client(follow_redirects=True, headers=headers, timeout=15.0) as client:
            repo_resp = client.get(f"https://api.github.com/repos/{repo}")
            if repo_resp.status_code == 404:
                raise ValueError(f"Repositório '{repo}' não encontrado no GitHub.")
            repo_resp.raise_for_status()
            repo_meta = repo_resp.json()

            rel_data: Optional[dict[str, Any]] = None
            rel_resp = client.get(f"https://api.github.com/repos/{repo}/releases/latest")
            if rel_resp.status_code == 200:
                rel_data = rel_resp.json()

            if not _release_has_image_assets(rel_data):
                list_resp = client.get(f"https://api.github.com/repos/{repo}/releases?per_page=8")
                if list_resp.status_code == 200 and isinstance(list_resp.json(), list):
                    rel_data = select_best_release_with_images(rel_data, list_resp.json())

        assets: list[dict[str, Any]] = []
        if rel_data:
            for a in rel_data.get("assets", []):
                name = str(a.get("name") or "")
                assets.append(
                    {
                        "name": name,
                        "size_bytes": int(a.get("size") or 0),
                        "download_url": str(a.get("browser_download_url") or ""),
                        "is_image": is_image_asset_name(name),
                    }
                )
            assets.sort(key=lambda x: (not x["is_image"], x["name"].lower()))
        asset_groups = group_release_assets(assets)

        result = {
            "repo": repo,
            "repo_name": str(repo_meta.get("name") or repo),
            "description": str(repo_meta.get("description") or "").strip(),
            "stars": int(repo_meta.get("stargazers_count") or 0),
            "homepage": str(repo_meta.get("html_url") or f"https://github.com/{repo}"),
            "has_release": rel_data is not None,
            "tag_name": str(rel_data.get("tag_name") or "") if rel_data else "",
            "release_name": str(rel_data.get("name") or "") if rel_data else "",
            "published_at": str(rel_data.get("published_at") or "")[:10] if rel_data else "",
            "release_url": str(rel_data.get("html_url") or "") if rel_data else "",
            "assets": assets,
            "asset_groups": asset_groups,
        }

        cache[repo.lower()] = {"_fetched_at": time.time(), "data": result}
        self._save_release_cache(cache)
        return result

    def add_custom_repo(
        self,
        repo_or_url: str,
        target_hardware: list[str],
        display_name: str = "",
    ) -> dict[str, Any]:
        info = self.fetch_github_release(repo_or_url, force_refresh=False)
        repo = info["repo"]
        repo_id = f"custom_{re.sub(r'[^a-z0-9]+', '_', repo.lower()).strip('_')}"

        cfg = load_config()
        existing = [r for r in cfg.get("custom_os_repos", []) if r.get("id") != repo_id]
        entry = {
            "id": repo_id,
            "name": display_name.strip() or info["repo_name"],
            "github_repo": repo,
            "target_hardware": target_hardware or ["universal"],
            "status": "compatible_custom",
            "summary": info["description"] or f"Repositório comunitário ({repo}).",
            "homepage": info["homepage"],
            "profile_id": "arkos",
        }
        existing.append(entry)
        update_config({"custom_os_repos": existing})
        return {"entry": entry, "release": info}

    def remove_custom_repo(self, repo_id: str) -> dict[str, Any]:
        cfg = load_config()
        current = cfg.get("custom_os_repos", [])
        updated = [r for r in current if r.get("id") != repo_id]
        update_config({"custom_os_repos": updated})
        return {"removed": repo_id, "remaining": len(updated)}
