from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import textwrap
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from html import unescape as html_unescape
from pathlib import Path
from typing import Callable

from zapret_zen import __version__
from zapret_zen.domain import UpdateInfo
from zapret_zen.runtime_env import is_packaged_runtime, packaged_install_root
from zapret_zen.services import linux_install
from zapret_zen.services.github_network import DownloadCancelledError, GitHubNetworkClient, is_github_rate_limit_error
from zapret_zen.services.install_method import (
    InstallContext,
    InstallMethod,
    detect_install_context,
    expected_asset_name,
    normalize_channel,
    parse_sha256sums,
    select_release_asset,
    verify_sha256_file,
)
from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.storage import StorageManager
from zapret_zen.services.update_guard import clear_failed_update_state
from zapret_zen.services.win_update_launch import launch_detached_cmd


class UpdateManagedByPackageManager(RuntimeError):
    """The installation is owned by AUR and must be upgraded externally."""


class UpdateIntegrityError(RuntimeError):
    """A downloaded update did not match the release checksum."""
_PS1_TEMPLATE = """\
$ErrorActionPreference = 'SilentlyContinue'
$pidToWait = {{PID}}
$src = '{{SRC}}'
$dst = '{{DST}}'
$launch = '{{LAUNCH}}'
$tempRoot = '{{TEMP_ROOT}}'
$logPath = '{{LOG_PATH}}'
$preserve = @('data', 'mods', 'configs', 'cache', 'logs', 'backups', 'portable.flag')
Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] updater started')

function Remove-PathRobust([string]$targetPath) {
  if (-not (Test-Path $targetPath)) { return $true }
  for ($i = 0; $i -lt 6; $i++) {
    try {
      attrib -r -s -h $targetPath /s /d *> $null
    } catch {}
    try {
      Remove-Item $targetPath -Recurse -Force -ErrorAction Stop
      return $true
    } catch {
      Start-Sleep -Milliseconds 300
    }
  }
  $quarantineRoot = Join-Path $env:TEMP 'zapret_zen_update_quarantine'
  New-Item -ItemType Directory -Path $quarantineRoot -Force | Out-Null
  $moved = Join-Path $quarantineRoot ((Split-Path $targetPath -Leaf) + '_' + [guid]::NewGuid().ToString('N'))
  try {
    Move-Item $targetPath $moved -Force -ErrorAction Stop
    return $true
  } catch {
    return $false
  }
}

function Add-UpdateLog([string]$message) {
  try {
    Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] ' + $message)
  } catch {}
}

function Get-PythonRuntimeDlls([string]$dir) {
  return @(Get-ChildItem -LiteralPath $dir -File -Force -Filter 'python3*.dll' -ErrorAction SilentlyContinue)
}

function Test-StandalonePayload([string]$sourceDir) {
  return (Test-Path (Join-Path $sourceDir 'zapret_zen.exe')) -and
         (Test-Path (Join-Path $sourceDir 'python3.dll')) -and
         (@(Get-PythonRuntimeDlls $sourceDir).Count -gt 0)
}

function Test-InstalledStandalone([string]$targetDir) {
  return (Test-Path (Join-Path $targetDir 'zapret_zen.exe')) -and
         (Test-Path (Join-Path $targetDir 'python3.dll')) -and
         (@(Get-PythonRuntimeDlls $targetDir).Count -gt 0)
}

function Is-Preserved([string]$name) {
  if ($preserve -contains $name) { return $true }
  return $name.StartsWith('unins000')
}

function Clean-Replace([string]$sourceDir, [string]$targetDir) {
  New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
  Get-ChildItem -LiteralPath $targetDir -Force -ErrorAction SilentlyContinue | ForEach-Object {
    if (Is-Preserved $_.Name) { return }
    if (-not (Remove-PathRobust $_.FullName)) {
      Add-UpdateLog ('stale item NOT removed from target: ' + $_.FullName)
    }
  }
  Get-ChildItem -LiteralPath $sourceDir -Force -ErrorAction SilentlyContinue | ForEach-Object {
    if (Is-Preserved $_.Name) { return }
    $dest = Join-Path $targetDir $_.Name
    try {
      if ($_.PSIsContainer) {
        Copy-Item $_.FullName $dest -Recurse -Force -ErrorAction Stop
      } else {
        Copy-Item $_.FullName $dest -Force -ErrorAction Stop
      }
    } catch {
      Add-UpdateLog ('copy failed: ' + $_.FullName + ' -> ' + $dest + ' | ' + $_.Exception.Message)
    }
  }
}

for ($i = 0; $i -lt 40; $i++) {
  if (-not (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 250
}

if (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue) {
  Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] forcing old process stop')
  Stop-Process -Id $pidToWait -Force -ErrorAction SilentlyContinue
  for ($i = 0; $i -lt 20; $i++) {
    if (-not (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 250
  }
}

# sc.exe, а НЕ sc: в PowerShell sc — алиас Set-Content, он создавал файл
# "stop"/"delete" с содержимым zapret вместо управления сервисом.
try { sc.exe stop zapret *> $null } catch {}
try { sc.exe delete zapret *> $null } catch {}
foreach ($image in @('zapret_zen.exe', 'TgWsProxy_windows.exe', 'tg-ws-proxy-rs.exe', 'winws2.exe', 'winws.exe', 'zapret-zen-core.exe')) {
  try { taskkill /F /T /IM $image *> $null } catch {}
}
try { sc.exe stop zapret2 *> $null } catch {}
try { sc.exe delete zapret2 *> $null } catch {}

New-Item -ItemType Directory -Path $dst -Force | Out-Null
Add-UpdateLog ('preserved items are kept in place: ' + (($preserve + @('unins000.*')) -join ', '))

$sourceIsStandalone = Test-StandalonePayload $src
if ($sourceIsStandalone) {
  Add-UpdateLog 'standalone payload detected: performing full clean replacement of the install directory'
} else {
  Add-UpdateLog 'payload not recognized as standalone; still performing full clean replacement'
}

Clean-Replace $src $dst
Add-UpdateLog 'install directory fully replaced (old runtime files removed, new payload copied)'

$runtimeRetry = @('_internal')
$runtimeRetry += @('zapret_zen.exe', 'python3.dll')
$runtimeRetry += @(Get-PythonRuntimeDlls $src | ForEach-Object { $_.Name })

if ($sourceIsStandalone -and -not (Test-InstalledStandalone $dst)) {
  Add-UpdateLog 'standalone validation failed after clean replace, retrying top-level runtime files'
  foreach ($fileName in $runtimeRetry) {
    $sourceFile = Join-Path $src $fileName
    $targetFile = Join-Path $dst $fileName
    if (Test-Path $sourceFile) {
      [void](Remove-PathRobust $targetFile)
      try {
        if (Test-Path $sourceFile -PathType Container) {
          New-Item -ItemType Directory -Path $targetFile -Force | Out-Null
          Copy-Item (Join-Path $sourceFile '*') $targetFile -Recurse -Force -ErrorAction Stop
        } else {
          New-Item -ItemType Directory -Path (Split-Path $targetFile -Parent) -Force | Out-Null
          Copy-Item $sourceFile $targetFile -Force -ErrorAction Stop
        }
        Add-UpdateLog ('runtime item copied: ' + $fileName)
      } catch {
        Add-UpdateLog ('runtime item copy failed: ' + $fileName + ' | ' + $_.Exception.Message)
      }
    }
  }
}

if ($sourceIsStandalone -and -not (Test-InstalledStandalone $dst)) {
  Add-UpdateLog 'standalone validation failed, aborting relaunch to avoid broken install'
  Remove-Item $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
  exit 2
}

Start-Sleep -Milliseconds 400

$qpaPlugin = Get-ChildItem -LiteralPath $dst -File -Recurse -ErrorAction SilentlyContinue |
             Where-Object { $_.Name -eq 'qwindows.dll' -and (Split-Path $_.DirectoryName -Leaf) -eq 'platforms' } |
             Select-Object -First 1
if (-not $qpaPlugin) {
  Add-UpdateLog 'ERROR: Qt Windows platform plugin (platforms/qwindows.dll) missing after update'
  Start-Process -FilePath (Join-Path $dst 'zapret_zen.exe') -WorkingDirectory $dst
  Remove-Item $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
  exit 3
}
Add-UpdateLog ('Qt platform plugin found: ' + $qpaPlugin.FullName)

$launch = Join-Path $dst 'zapret_zen.exe'
Start-Process -FilePath $launch -WorkingDirectory $dst
Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] relaunched app')
Remove-Item $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
Remove-Item '{{SELF_DELETE}}' -Force -ErrorAction SilentlyContinue"""


_INSTALL_BUILD_STAMP_FILE = "installed_build_stamp.json"


def record_installed_build_stamp() -> None:
    """Persist when the running binary was applied.

    Written once per distinct executable build on that build's first
    startup.  The file lives in the update-safe ``cache`` directory and
    survives in-place app updates, so ``_installed_build_timestamp`` can
    tell whether a similarly-versioned release asset is genuinely newer
    than the build currently installed.
    """
    if not is_packaged_runtime():
        return
    try:
        cache_dir = packaged_install_root() / "cache"
        stamp_path = cache_dir / _INSTALL_BUILD_STAMP_FILE
        try:
            current_mtime = datetime.fromtimestamp(Path(sys.executable).stat().st_mtime, tz=timezone.utc).isoformat()
        except OSError:
            return
        try:
            existing = json.loads(stamp_path.read_text(encoding="utf-8")) if stamp_path.exists() else {}
        except Exception:
            existing = {}
        if str(existing.get("exe_mtime", "")) == current_mtime and "installed_at" in existing:
            return
        if not cache_dir.is_dir():
            return
        stamp_path.write_text(
            json.dumps(
                {
                    "installed_at": datetime.now(timezone.utc).isoformat(),
                    "exe_mtime": current_mtime,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


class UpdatesManager:
    REPO_URL = "https://github.com/peshk0v/Zapret-Zen"
    API_LATEST = "https://api.github.com/repos/peshk0v/Zapret-Zen/releases/latest"
    API_RELEASES = "https://api.github.com/repos/peshk0v/Zapret-Zen/releases"
    ATOM_FEED = "https://github.com/peshk0v/Zapret-Zen/releases.atom"
    SOURCEFORGE_PROJECT_URL = "https://sourceforge.net/projects/zapret-zen"
    CODEBERG_PROJECT_URL = "https://codeberg.org/peshk0v/Zapret-Zen"
    CODEBERG_RELEASES_URL = "https://codeberg.org/peshk0v/Zapret-Zen/releases"
    CODEBERG_API_RELEASES = "https://codeberg.org/api/v1/repos/peshk0v/Zapret-Zen/releases"
    _CACHE_FILE = "app_update_check.json"
    _CACHE_TTL_SECONDS = 3600
    _METADATA_TIMEOUT = 8
    _DOWNLOAD_CONNECT_TIMEOUT = 15
    _DOWNLOAD_READ_TIMEOUT = 20
    _DOWNLOAD_BUDGET = 120

    def __init__(
        self,
        storage: StorageManager,
        logging: LoggingManager,
        *,
        processes: object | None = None,
        install_context: InstallContext | None = None,
    ) -> None:
        self.storage = storage
        self.logging = logging
        self.install_context = install_context or detect_install_context()
        recovery = getattr(processes, "with_github_connectivity_recovery", None)
        self.github = GitHubNetworkClient(logging, recovery_runner=recovery if callable(recovery) else None)
        self._domain_bypass = getattr(processes, "with_domain_connectivity_recovery", None) if processes is not None else None

    @property
    def managed_by_package_manager(self) -> bool:
        return self.install_context.managed_by_package_manager

    @property
    def self_update_allowed(self) -> bool:
        return self.install_context.self_update_allowed

    @property
    def supports_silent_staging(self) -> bool:
        """Background download-and-install-on-next-launch is Windows-only."""
        return sys.platform.startswith("win") and not self.managed_by_package_manager

    @property
    def target_arch(self) -> str:
        return self.install_context.target_arch

    def check_updates(self) -> list[UpdateInfo]:
        app_release = self.fetch_latest_application_release()
        app_status = UpdateInfo(
            target="application",
            current_version=__version__,
            latest_version=str(app_release.get("latest_version", __version__)),
            status=str(app_release.get("status", "error")),
            changelog=str(app_release.get("body", "")),
        )

        cache_file = self.storage.paths.cache_dir / "mods_index.json"
        cache_stamp = datetime.fromtimestamp(cache_file.stat().st_mtime).isoformat() if cache_file.exists() else "missing"
        updates = [
            app_status,
            UpdateInfo(
                target="mods-index",
                current_version=cache_stamp,
                latest_version=cache_stamp,
                status="ready",
                changelog="Local sample index loaded",
            ),
        ]
        self.logging.log("info", "Update check completed", items=len(updates), app_status=app_status.status)
        return updates

    def fetch_latest_application_release(
        self,
        update_branch: str = "release",
        progress: Callable[[float | None, int, int, str, str], None] | None = None,
        *,
        force: bool = False,
    ) -> dict[str, str]:
        cached = self._cached_check_result(update_branch=update_branch) if not force else None
        if cached is not None:
            return cached
        try:
            if progress is not None:
                progress(None, 0, 0, "check-github", "")
            payload = self.github.github_json(self.API_RELEASES, timeout=self._METADATA_TIMEOUT, purpose="app-release-metadata", retry=False)
        except Exception as error:
            if is_github_rate_limit_error(error):
                atom_result = self._fetch_release_via_atom(update_branch)
                if atom_result is not None:
                    return atom_result
                stale = self._cached_check_result(ignore_ttl=True, update_branch=update_branch)
                if stale is not None:
                    return stale
            self.logging.log("warning", "Failed to fetch latest app release", error=str(error))
            if progress is not None:
                progress(None, 0, 0, "check-github-fallback", "")
            sourceforge_result = self._fetch_latest_via_sourceforge(progress, update_branch)
            if sourceforge_result is not None:
                return sourceforge_result
            codeberg_result = self._fetch_latest_via_codeberg(progress, update_branch)
            if codeberg_result is not None:
                return codeberg_result
            friendly_error = self._friendly_network_error(error)
            return {
                "status": "error",
                "current_version": __version__,
                "latest_version": __version__,
                "error": friendly_error,
                "html_url": self.REPO_URL + "/releases",
            }

        releases = self._normalize_release_entries(payload, normalize_channel(update_branch) == "beta")
        if not releases:
            codeberg_result = self._fetch_latest_via_codeberg(progress, update_branch)
            if codeberg_result is not None:
                return codeberg_result
            return {
                "status": "error",
                "current_version": __version__,
                "latest_version": __version__,
                "error": "No GitHub releases were found.",
                "html_url": self.REPO_URL + "/releases",
                "releases": [],
            }
        return self._compose_release_result(releases, update_branch=update_branch)

    def _fetch_release_via_atom(self, update_branch: str = "release") -> dict[str, str] | None:
        try:
            text = self._download_atom_text()
        except Exception as error:
            self.logging.log("warning", "Failed to fetch app releases via atom feed", error=str(error))
            return None
        releases = self._normalize_atom_entries(text)
        if normalize_channel(update_branch) != "beta":
            releases = [item for item in releases if not self._is_prerelease_version(str(item["version"]))]
        if not releases:
            return None
        return self._compose_release_result(releases, update_branch=update_branch)

    def _fetch_latest_via_sourceforge(
        self,
        progress: Callable[[float | None, int, int, str, str], None] | None = None,
        update_branch: str = "",
    ) -> dict[str, str] | None:
        page_url = self.SOURCEFORGE_PROJECT_URL + "/files/"
        try:
            html = self._download_text(page_url)
        except Exception as error:
            self.logging.log("warning", "SourceForge files page unavailable", error=str(error))
            return None
        if not html:
            return None
        versions = self._extract_sourceforge_versions(html)
        if normalize_channel(update_branch) != "beta":
            versions = [item for item in versions if not self._is_prerelease_version(item)]
        if not versions:
            self.logging.log("warning", "No versions found on SourceForge files page")
            return None
        latest_version = versions[0]
        asset_name = self._detect_sourceforge_asset_name(html, latest_version) or self._default_asset_name(latest_version)
        result: dict[str, str] = {
            "status": "available",
            "current_version": __version__,
            "latest_version": latest_version,
            "html_url": self.SOURCEFORGE_PROJECT_URL + "/files/",
            "body": "SourceForge",
            "asset_name": asset_name,
            "asset_url": self._build_sourceforge_asset_url(asset_name),
            "asset_kind": self.install_context.method.asset_kind,
            "asset_digest": "",
            "install_method": self.install_context.method.value,
            "managed_by_package_manager": self.install_context.managed_by_package_manager,
            "self_update_allowed": self.install_context.self_update_allowed,
            "requires_elevation": self.install_context.requires_elevation,
            "package_manager_hint": self.install_context.package_manager_hint,
            "target_arch": self.target_arch,
            "is_hotfix": "",
            "source": "sourceforge",
        }
        if self._version_key(latest_version) <= self._version_key(__version__):
            result["status"] = "up-to-date"
        self._cache_check_result(result, update_branch=update_branch)
        return result

    def _build_sourceforge_asset_url(self, asset_name: str) -> str:
        name = str(asset_name or "").strip()
        if not name:
            return ""
        return f"{self.SOURCEFORGE_PROJECT_URL}/files/{urllib.parse.quote(name)}/download"

    def _build_codeberg_asset_url(self, asset_name: str, tag: str) -> str:
        name = str(asset_name or "").strip()
        release_tag = str(tag or "").strip()
        if not name or not release_tag:
            return ""
        return (
            f"{self.CODEBERG_PROJECT_URL}/releases/download/"
            f"{urllib.parse.quote(release_tag)}/{urllib.parse.quote(name)}"
        )

    @staticmethod
    def _is_prerelease_version(version: str) -> bool:
        return bool(re.search(r"b\d+$", str(version or ""), re.IGNORECASE))

    @staticmethod
    def _extract_release_tag(url: str) -> str:
        match = re.search(r"/releases/tag/([^/?#]+)", str(url or ""))
        return urllib.parse.unquote(match.group(1)) if match else ""

    def _codeberg_tag_candidates(self, release_info: dict[str, str]) -> list[str]:
        candidates: list[str] = []
        extracted = self._extract_release_tag(str(release_info.get("html_url") or ""))
        if extracted:
            candidates.append(extracted)
        version = str(release_info.get("latest_version") or "").strip()
        for candidate in (version, f"v{version}" if version else ""):
            if candidate and candidate not in candidates:
                candidates.append(candidate)
        return candidates

    def _codeberg_asset_url(self, release_info: dict[str, str], asset_name: str) -> str:
        """Resolve the best Codeberg (mirror) download URL for this update.

        Prefers the asset URL published on the mirror itself (resolved
        through the Codeberg API for the matching release tag) and falls
        back to the conventional release download URL built from the
        asset name.
        """
        asset_url = str(release_info.get("asset_url") or "").strip()
        if "codeberg.org" in asset_url:
            return asset_url
        name = str(asset_name or "").strip()
        for tag in self._codeberg_tag_candidates(release_info):
            try:
                payload = self.github.github_json(
                    f"{self.CODEBERG_API_RELEASES}/tags/{urllib.parse.quote(tag)}",
                    timeout=self._METADATA_TIMEOUT,
                    purpose="app-release-metadata",
                    retry=False,
                )
            except Exception as error:
                self.logging.log("warning", "Codeberg mirror release lookup failed", tag=tag, error=str(error))
                url = self._build_codeberg_asset_url(name or self._default_asset_name(str(release_info.get("latest_version") or "")), tag)
                if url:
                    return url
                continue
            if not isinstance(payload, dict):
                continue
            assets = [item for item in (payload.get("assets") or []) if isinstance(item, dict)]
            if name:
                for candidate in assets:
                    if str(candidate.get("name") or "") == name:
                        url = str(candidate.get("browser_download_url") or "")
                        if url:
                            return url
            asset = self._pick_release_asset(assets)
            if asset:
                url = str(asset.get("browser_download_url") or "")
                if url:
                    return url
            return ""
        return ""

    def _fetch_latest_via_codeberg(
        self,
        progress: Callable[[float | None, int, int, str, str], None] | None = None,
        update_branch: str = "",
    ) -> dict[str, str] | None:
        if progress is not None:
            progress(None, 0, 0, "check-codeberg", "")
        try:
            payload = self.github.github_json(
                self.CODEBERG_API_RELEASES,
                timeout=self._METADATA_TIMEOUT,
                purpose="app-release-metadata",
                retry=False,
            )
        except Exception as error:
            self.logging.log("warning", "Codeberg mirror releases API unavailable", error=str(error))
            return None
        releases = self._normalize_release_entries(payload, normalize_channel(update_branch) == "beta")
        if not releases:
            self.logging.log("warning", "No releases found on Codeberg mirror")
            return None
        result = self._compose_release_result(releases, update_branch=update_branch)
        result["source"] = "codeberg"
        if "codeberg.org" not in str(result.get("html_url") or ""):
            result["html_url"] = self.CODEBERG_RELEASES_URL
        self._cache_check_result(result, update_branch=update_branch)
        return result

    def _default_asset_name(self, version: str = "") -> str:
        return expected_asset_name(
            self.install_context.method,
            self.target_arch,
            version or __version__,
        )

    def _download_text(self, url: str) -> str:
        data = self.github.github_bytes(url, timeout=self._METADATA_TIMEOUT, purpose="sourceforge-page", retry=False)
        return data.decode("utf-8", errors="replace")

    def _extract_sourceforge_versions(self, html: str) -> list[str]:
        candidates: set[str] = set()
        for match in re.finditer(r"(?i)zapret[\s_-]*zen[^0-9A-Za-z<]{0,24}(?:v)?(\d+\.\d+\.\d+)", html):
            candidates.add(match.group(1))
        for match in re.finditer(r"(?i)/files/(?:v)?(\d+\.\d+\.\d+)/", html):
            candidates.add(match.group(1))
        valid = [item for item in candidates if self._version_key(item) > self._version_key("0.0.0")]
        return sorted(valid, key=self._version_key, reverse=True)

    def _detect_sourceforge_asset_name(self, html: str, version: str) -> str:
        method = self.install_context.method
        arch = self.target_arch
        if method is InstallMethod.WINDOWS:
            want = "arm64" if arch == "aarch64" else "x64"
            pattern = re.compile(r"[^\"'<>\s]*zapret[^\"'<>\s]*win_(?:" + want + r")\.zip", re.IGNORECASE)
            suffixes = (".zip",)
        else:
            extension = re.escape(method.asset_extension)
            pattern = re.compile(
                r"[^\"'<>\s]*zapret-zen-v?[0-9][^\"'<>\s]*-linux-(?:x86_64|aarch64|amd64)\." + extension,
                re.IGNORECASE,
            )
            suffixes = (f".{method.asset_extension}",)
        for match in pattern.finditer(html):
            name = re.sub(r"^.*?/(?=[^/]*$)", "", match.group(0))
            name = re.sub(r"[?&].*$", "", name)
            if name.lower().startswith(("zapret-", "zapret_")) and name.lower().endswith(suffixes):
                return name
        return ""

    @staticmethod
    def _friendly_network_error(error: BaseException) -> str:
        text = str(error)
        reason = getattr(error, "reason", None)
        winerror = getattr(reason, "winerror", None)
        if winerror == 10060:
            return "Connection timed out (WinError 10060). Please check your network connection and try again."
        if isinstance(error, TimeoutError) or "timed out" in text.lower() or "timeout" in text.lower():
            return "Connection timed out. Please check your network connection and try again."
        if "CERTIFICATE_VERIFY_FAILED" in text.upper():
            return "Unable to verify the server certificate on this system. Please try again later."
        if "HTTP Error 404" in text:
            return "The requested update was not found on the update server."
        return "Unable to reach the update server. Please check your network connection and try again."

    @staticmethod
    def _friendly_download_error(errors: list[str]) -> str:
        combined = "\n".join(errors)
        lower = combined.lower()
        if "10060" in combined or "winerror 10060" in lower:
            return "Connection timed out (WinError 10060) while downloading the update. Please check your network connection and try again."
        if "timed out" in lower or "timeout" in lower:
            return "Connection timed out while downloading the update. Please check your network connection and try again."
        if "certificate_verify_failed" in lower:
            return "Unable to verify the update server certificate. Please try again later."
        if "404" in combined:
            return "The requested update was not found on any mirror. Please try again later."
        return "The update could not be downloaded from any mirror. Please try again later."

    def _compose_release_result(self, releases: list[dict[str, object]], *, update_branch: str = "") -> dict[str, str]:
        latest = releases[0]
        release_payload = latest["payload"]
        latest_version = str(latest["version"]).strip() or __version__
        html_url = str(latest["html_url"]).strip() or (self.REPO_URL + "/releases")
        body = str(latest["body"]).strip()
        asset = self._pick_release_asset(release_payload.get("assets") or [])
        latest_release_stamp = self._release_timestamp(latest, asset)
        installed_stamp = self._installed_build_timestamp()
        is_newer_version = self._version_key(latest_version) > self._version_key(__version__)
        is_same_version_hotfix = bool(
            asset is not None
            and self._version_key(latest_version) == self._version_key(__version__)
            and latest_release_stamp is not None
            and installed_stamp is not None
            and latest_release_stamp.timestamp() > installed_stamp.timestamp() + 300
        )
        status = "available" if is_newer_version or is_same_version_hotfix else "up-to-date"
        hotfix_id = (
            str(asset.get("digest") or asset.get("id") or asset.get("node_id") or "")
            if is_same_version_hotfix and asset is not None
            else ""
        )
        newer_releases = [
            {
                "version": str(item["version"]),
                "body": str(item["body"]),
                "html_url": str(item["html_url"]),
                "is_latest": bool(idx == 0),
                "is_hotfix": bool(idx == 0 and is_same_version_hotfix),
            }
            for idx, item in enumerate(releases)
            if self._version_key(str(item["version"])) > self._version_key(__version__) or (idx == 0 and is_same_version_hotfix)
        ]
        asset_digest = ""
        if asset:
            raw_digest = str(asset.get("digest") or "").strip().lower()
            if raw_digest.startswith("sha256:"):
                raw_digest = raw_digest[7:]
            if len(raw_digest) == 64 and all(ch in "0123456789abcdef" for ch in raw_digest):
                asset_digest = raw_digest
        context = self.install_context
        self_update_allowed = context.self_update_allowed and asset is not None
        update_error = ""
        if status == "available" and asset is None and not context.managed_by_package_manager:
            update_error = (
                "No update package is published for this installation method "
                f"({context.method.value}, {self.target_arch})."
            )
        result = {
            "status": status,
            "current_version": __version__,
            "latest_version": latest_version,
            "html_url": html_url,
            "body": body,
            "asset_name": str(asset.get("name", "")) if asset else "",
            "asset_url": str(asset.get("browser_download_url", "")) if asset else "",
            "asset_kind": context.method.asset_kind,
            "asset_digest": asset_digest,
            "install_method": context.method.value,
            "managed_by_package_manager": context.managed_by_package_manager,
            "self_update_allowed": self_update_allowed,
            "requires_elevation": context.requires_elevation,
            "package_manager_hint": context.package_manager_hint,
            "target_arch": self.target_arch,
            "error": update_error,
            "is_hotfix": bool(is_same_version_hotfix),
            "hotfix_id": hotfix_id,
            "release_updated_at": latest_release_stamp.isoformat() if latest_release_stamp else "",
            "installed_build_at": installed_stamp.isoformat() if installed_stamp else "",
            "releases": newer_releases,
        }
        self._cache_check_result(result, update_branch=update_branch)
        return result

    def _request_json(self, url: str, *, timeout: int) -> object:
        return self.github.github_json(url, timeout=timeout, purpose="app-release-metadata")

    def _download_bytes(self, url: str, *, timeout: int) -> bytes:
        return self.github.github_bytes(url, timeout=timeout, purpose="app-update-download")

    def _download_atom_text(self) -> str:
        data = self.github.github_bytes(self.ATOM_FEED, timeout=10, purpose="app-release-atom", retry=False)
        return data.decode("utf-8", errors="replace")

    def _cache_path(self) -> Path:
        return self.storage.paths.cache_dir / self._CACHE_FILE

    def _cached_check_result(self, *, ignore_ttl: bool = False, update_branch: str = "") -> dict[str, str] | None:
        try:
            raw = self.storage.read_json(self._cache_path(), default={}) or {}
        except Exception:
            return None
        result = raw.get("result")
        if not isinstance(result, dict):
            return None
        status = str(result.get("status", ""))
        if status not in {"available", "up-to-date"}:
            return None
        cached_version = str(result.get("current_version", ""))
        if cached_version and cached_version != __version__:
            return None
        cached_branch = str(raw.get("branch", "") or "")
        if update_branch and cached_branch != update_branch:
            return None
        cached_method = str(result.get("install_method", "") or "")
        if cached_method and cached_method != self.install_context.method.value:
            return None
        if ignore_ttl:
            return dict(result)
        checked_at = raw.get("checked_at")
        try:
            stamp = datetime.fromisoformat(str(checked_at))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if age <= self._CACHE_TTL_SECONDS:
            return dict(result)
        return None

    def _cache_check_result(self, result: dict[str, str], *, update_branch: str = "") -> None:
        if str(result.get("status", "")) not in {"available", "up-to-date"}:
            return
        try:
            self.storage.write_json(
                self._cache_path(),
                {"checked_at": datetime.now(timezone.utc).isoformat(), "branch": update_branch, "result": result},
            )
        except Exception:
            pass

    @staticmethod
    def _atom_text(entry: ET.Element, tag: str, ns: dict[str, str]) -> str:
        node = entry.find(f"a:{tag}", ns)
        return str(node.text or "") if node is not None else ""

    def _normalize_atom_entries(self, text: str) -> list[dict[str, object]]:
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return []
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entries: list[dict[str, object]] = []
        for entry in root.findall("a:entry", ns):
            title = html_unescape(self._atom_text(entry, "title", ns))
            link = entry.find("a:link", ns)
            href = str(link.get("href", "")) if link is not None else ""
            updated_raw = self._atom_text(entry, "updated", ns)
            content = html_unescape(self._atom_text(entry, "content", ns))
            body = re.sub(r"<[^>]+>", "", content).strip()
            tag_match = re.search(r"/releases/tag/([^/?#]+)", href)
            version = ""
            if tag_match:
                version = urllib.parse.unquote(tag_match.group(1)).lstrip("v")
            if not version:
                title_match = re.match(r"\s*release\s+v?(.+?)\s*$", title, re.IGNORECASE)
                if title_match:
                    version = title_match.group(1).strip().lstrip("v")
            if not version:
                continue
            entries.append(
                {
                    "version": version,
                    "body": body[:4000],
                    "html_url": href or self.REPO_URL + "/releases",
                    "published_at": updated_raw,
                    "updated_at": updated_raw,
                    "payload": {"assets": []},
                }
            )
        entries.sort(key=lambda item: self._version_key(str(item["version"])), reverse=True)
        return entries

    def _is_certificate_error(self, error: Exception) -> bool:
        return "CERTIFICATE_VERIFY_FAILED" in str(error).upper()

    def _normalize_release_entries(self, payload: object, include_prerelease: bool = False) -> list[dict[str, object]]:
        if not isinstance(payload, list):
            return []
        entries: list[dict[str, object]] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            if bool(item.get("draft")):
                continue
            if not include_prerelease and bool(item.get("prerelease")):
                continue
            version = str(item.get("tag_name") or item.get("name") or "").strip().lstrip("v")
            if not version:
                continue
            entries.append(
                {
                    "version": version,
                    "body": str(item.get("body") or ""),
                    "html_url": str(item.get("html_url") or self.REPO_URL + "/releases"),
                    "published_at": str(item.get("published_at") or ""),
                    "updated_at": str(item.get("updated_at") or ""),
                    "payload": item,
                }
            )
        entries.sort(key=lambda item: self._version_key(str(item["version"])), reverse=True)
        return entries

    def _release_timestamp(self, release: dict[str, object], asset: dict[str, object] | None) -> datetime | None:
        if asset:
            candidates = [
                self._parse_github_datetime(str(asset.get("created_at") or "")),
                self._parse_github_datetime(str(asset.get("updated_at") or "")),
            ]
            valid = [item for item in candidates if item is not None]
            if valid:
                return max(valid)
        candidates = [
            self._parse_github_datetime(str(release.get("published_at") or "")),
            self._parse_github_datetime(str(release.get("updated_at") or "")),
        ]
        valid = [item for item in candidates if item is not None]
        return max(valid) if valid else None

    def _installed_build_timestamp(self) -> datetime | None:
        if is_packaged_runtime():
            try:
                stamp_path = packaged_install_root() / "cache" / _INSTALL_BUILD_STAMP_FILE
                if stamp_path.exists():
                    data = json.loads(stamp_path.read_text(encoding="utf-8"))
                    installed_at = str(data.get("installed_at", ""))
                    if installed_at:
                        parsed = self._parse_github_datetime(installed_at)
                        if parsed is not None:
                            return parsed
            except Exception:
                pass
        candidates: list[Path] = []
        try:
            candidates.append(Path(sys.executable))
        except Exception:
            pass
        try:
            candidates.append(Path(__file__))
        except Exception:
            pass
        stamps: list[datetime] = []
        for path in candidates:
            try:
                if path.exists():
                    stamps.append(datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc))
            except OSError:
                continue
        return max(stamps) if stamps else None

    def _parse_github_datetime(self, value: str) -> datetime | None:
        text = str(value or "").strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def prepare_update(
        self,
        release_info: dict[str, str],
        progress: Callable[[float | None, int, int, str, str], None] | None = None,
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, str]:
        context = self.install_context
        if context.managed_by_package_manager:
            raise UpdateManagedByPackageManager(context.block_reason)
        asset_url = str(release_info.get("asset_url") or "").strip()
        version = str(release_info.get("latest_version") or "").strip()
        asset_name = str(release_info.get("asset_name") or "").strip() or self._default_asset_name(version)
        asset_name = Path(asset_name).name
        if not asset_name:
            raise ValueError("No update asset is published for this installation method.")
        if not asset_url and not self._build_sourceforge_asset_url(asset_name):
            raise ValueError("No downloadable asset was found for this platform.")

        temp_root = Path(tempfile.mkdtemp(prefix="zapret_zen_update_"))
        try:
            package_path = temp_root / asset_name
            self._download_update_asset(release_info, package_path, progress, is_cancelled=is_cancelled)
            digest = self._release_checksum(release_info, asset_name, progress=progress)
            if digest:
                if progress is not None:
                    progress(None, 0, 0, "verify", asset_name)
                if not verify_sha256_file(package_path, digest):
                    raise UpdateIntegrityError(
                        f"The downloaded update failed SHA-256 verification: {asset_name}"
                    )
                self.logging.log("info", "Update checksum verified", asset=asset_name, sha256=digest)
            else:
                self.logging.log("warning", "No SHA256SUMS entry for the update asset", asset=asset_name)
            return self._prepare_downloaded_update(
                package_path,
                temp_root,
                release_info,
                digest,
                progress=progress,
                is_cancelled=is_cancelled,
            )
        except Exception:
            shutil.rmtree(temp_root, ignore_errors=True)
            raise

    def _release_checksum(
        self,
        release_info: dict[str, str],
        asset_name: str,
        *,
        progress: Callable[[float | None, int, int, str, str], None] | None = None,
    ) -> str:
        """Digest from the GitHub asset metadata or the release SHA256SUMS.txt."""
        digest = str(release_info.get("asset_digest") or "").strip().lower()
        if digest.startswith("sha256:"):
            digest = digest[7:]
        if len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
            return digest
        asset_url = str(release_info.get("asset_url") or "").strip()
        if not asset_url:
            return ""
        sums_url = asset_url.rsplit("/", 1)[0] + "/SHA256SUMS.txt"
        if progress is not None:
            progress(None, 0, 0, "checksums", "")
        try:
            data = self.github.github_bytes(
                sums_url,
                timeout=self._METADATA_TIMEOUT,
                purpose="app-update-checksums",
                retry=False,
            )
        except Exception as error:
            self.logging.log("warning", "Failed to fetch update checksums", url=sums_url, error=str(error))
            return ""
        return parse_sha256sums(data.decode("utf-8", errors="replace"), asset_name)

    def _prepare_downloaded_update(
        self,
        package_path: Path,
        temp_root: Path,
        release_info: dict[str, str],
        digest: str,
        *,
        progress: Callable[[float | None, int, int, str, str], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, str]:
        context = self.install_context
        version = str(release_info.get("latest_version", ""))
        if context.method is InstallMethod.WINDOWS:
            return self._extract_update_package(
                package_path,
                temp_root,
                release_info,
                progress=progress,
                is_cancelled=is_cancelled,
            )
        if context.method is InstallMethod.LINUX_TAR_GZ:
            if progress is not None:
                progress(0.0, 0, 0, "verify", package_path.name)
            linux_install.validate_tar_archive(package_path)
            if progress is not None:
                progress(1.0, 0, 0, "verify", package_path.name)
            return {
                "kind": "tar_gz",
                "install_method": context.method.value,
                "archive_path": str(package_path),
                "package_path": str(package_path),
                "temp_root": str(temp_root),
                "version": version,
                "asset_name": package_path.name,
                "sha256": digest,
            }
        if context.method in (InstallMethod.LINUX_DEB, InstallMethod.LINUX_RPM):
            return {
                "kind": "package",
                "install_method": context.method.value,
                "package_path": str(package_path),
                "temp_root": str(temp_root),
                "version": version,
                "asset_name": package_path.name,
                "sha256": digest,
            }
        raise ValueError(f"The in-app updater does not support {context.method.value}.")

    def _download_update_asset(
        self,
        release_info: dict[str, str],
        destination: Path,
        progress: Callable[[float | None, int, int, str, str], None] | None,
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> None:
        def _check_cancelled() -> None:
            if is_cancelled is not None and is_cancelled():
                raise DownloadCancelledError()

        asset_url = str(release_info.get("asset_url") or "").strip()
        asset_name = str(release_info.get("asset_name") or "").strip() or self._default_asset_name(str(release_info.get("latest_version") or ""))
        sf_url = self._build_sourceforge_asset_url(asset_name)
        github_domains = ("github.com", "api.github.com", "codeload.github.com")
        errors: list[str] = []
        prefer_sourceforge = str(release_info.get("source", "")) == "sourceforge"
        prefer_codeberg = str(release_info.get("source", "")) == "codeberg"

        if asset_url and not prefer_sourceforge and not prefer_codeberg:
            try:
                _check_cancelled()
                if progress is not None:
                    progress(None, 0, 0, "download-github", "")
                self._download_with_progress(asset_url, destination, progress, "download-github", is_cancelled=is_cancelled)
                return
            except DownloadCancelledError:
                raise
            except Exception as error:
                errors.append(f"github: {error}")
                self.logging.log("warning", "App update GitHub download failed", error=str(error))
            if self._domain_bypass is not None:
                try:
                    _check_cancelled()
                    if progress is not None:
                        progress(None, 0, 0, "download-zapret", ",".join(github_domains))
                    self._domain_bypass(
                        github_domains,
                        lambda: self._download_with_progress(asset_url, destination, progress, "download-github", is_cancelled=is_cancelled),
                        "app-update-download",
                    )
                    return
                except DownloadCancelledError:
                    raise
                except Exception as error:
                    errors.append(f"github-zapret: {error}")
                    self.logging.log("warning", "App update download via Zapret+GitHub failed", error=str(error))

        if sf_url:
            try:
                _check_cancelled()
                if progress is not None:
                    progress(None, 0, 0, "download-sourceforge", "")
                self._download_with_progress(sf_url, destination, progress, "download-sourceforge", is_cancelled=is_cancelled)
                return
            except DownloadCancelledError:
                raise
            except Exception as error:
                errors.append(f"sourceforge: {error}")
                self.logging.log("warning", "App update SourceForge download failed", error=str(error))
            if self._domain_bypass is not None:
                try:
                    _check_cancelled()
                    if progress is not None:
                        progress(None, 0, 0, "download-zapret", "sourceforge.net")
                    self._domain_bypass(
                        ("sourceforge.net",),
                        lambda: self._download_with_progress(sf_url, destination, progress, "download-sourceforge", is_cancelled=is_cancelled),
                        "app-update-download",
                    )
                    return
                except DownloadCancelledError:
                    raise
                except Exception as error:
                    errors.append(f"sourceforge-zapret: {error}")
                    self.logging.log("warning", "App update download via Zapret+SourceForge failed", error=str(error))

        codeberg_url = self._codeberg_asset_url(release_info, asset_name)
        if codeberg_url:
            try:
                _check_cancelled()
                if progress is not None:
                    progress(None, 0, 0, "download-codeberg", "")
                self._download_with_progress(codeberg_url, destination, progress, "download-codeberg", is_cancelled=is_cancelled)
                return
            except DownloadCancelledError:
                raise
            except Exception as error:
                errors.append(f"codeberg: {error}")
                self.logging.log("warning", "App update Codeberg download failed", error=str(error))
            if self._domain_bypass is not None:
                try:
                    _check_cancelled()
                    if progress is not None:
                        progress(None, 0, 0, "download-zapret", "codeberg.org")
                    self._domain_bypass(
                        ("codeberg.org",),
                        lambda: self._download_with_progress(codeberg_url, destination, progress, "download-codeberg", is_cancelled=is_cancelled),
                        "app-update-download",
                    )
                    return
                except DownloadCancelledError:
                    raise
                except Exception as error:
                    errors.append(f"codeberg-zapret: {error}")
                    self.logging.log("warning", "App update download via Zapret+Codeberg failed", error=str(error))

        raise RuntimeError(self._friendly_download_error(errors))

    def _download_with_progress(
        self,
        url: str,
        destination: Path,
        progress: Callable[[float | None, int, int, str, str], None] | None,
        status_token: str,
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> None:
        def on_bytes(received: int, total: int, fraction: float | None) -> None:
            if progress is not None:
                progress(fraction, received, total, status_token, "")

        self.github.download_stream(
            url,
            destination,
            connect_timeout=self._DOWNLOAD_CONNECT_TIMEOUT,
            read_timeout=self._DOWNLOAD_READ_TIMEOUT,
            total_timeout=self._DOWNLOAD_BUDGET,
            purpose="app-update-download",
            min_bytes=1,
            progress_cb=on_bytes if progress is not None else None,
            is_cancelled=is_cancelled,
        )

    def prepare_local_update(self, update_path: str) -> dict[str, str]:
        if self.install_context.managed_by_package_manager:
            raise UpdateManagedByPackageManager(self.install_context.block_reason)
        src = Path(update_path).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Update file not found: {update_path}")
        name = src.name.lower()
        if name.endswith(".deb"):
            file_method = InstallMethod.LINUX_DEB
        elif name.endswith(".rpm"):
            file_method = InstallMethod.LINUX_RPM
        elif name.endswith((".tar.gz", ".tgz")):
            file_method = InstallMethod.LINUX_TAR_GZ
        elif name.endswith(".zip"):
            file_method = InstallMethod.WINDOWS
        else:
            raise ValueError("Select a .deb, .rpm, .tar.gz or .zip update package.")
        if file_method is not self.install_context.method:
            raise ValueError(
                f"This build is installed as {self.install_context.method.value}; "
                f"the selected package is {file_method.value}."
            )

        temp_root = Path(tempfile.mkdtemp(prefix="zapret_zen_local_update_"))
        try:
            if file_method is InstallMethod.WINDOWS:
                return self._extract_update_package(src, temp_root, {"latest_version": ""})
            if file_method is InstallMethod.LINUX_TAR_GZ:
                linux_install.validate_tar_archive(src)
                return {
                    "kind": "tar_gz",
                    "install_method": file_method.value,
                    "archive_path": str(src),
                    "package_path": str(src),
                    "temp_root": str(temp_root),
                    "version": "",
                    "asset_name": src.name,
                    "sha256": "",
                }
            return {
                "kind": "package",
                "install_method": file_method.value,
                "package_path": str(src),
                "temp_root": str(temp_root),
                "version": "",
                "asset_name": src.name,
                "sha256": "",
            }
        except Exception:
            shutil.rmtree(temp_root, ignore_errors=True)
            raise

    def _extract_update_package(
        self,
        zip_path: Path,
        temp_root: Path,
        release_info: dict[str, str],
        progress: Callable[[float | None, int, int, str, str], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, str]:
        if is_cancelled is not None and is_cancelled():
            raise DownloadCancelledError()
        if progress is not None:
            progress(0.0, 0, 0, "extract", "")
        extract_root = temp_root / "payload"
        extract_root.mkdir(parents=True, exist_ok=True)
        root_resolved = extract_root.resolve()
        with zipfile.ZipFile(zip_path, "r") as archive:
            for member in archive.infolist():
                target = (extract_root / member.filename).resolve()
                if target != root_resolved and root_resolved not in target.parents:
                    raise ValueError(f"Unsafe path in the update archive: {member.filename}")
            archive.extractall(extract_root)

        payload_root = self._resolve_payload_root(extract_root)
        launch_exe = payload_root / "zapret_zen.exe"
        if not launch_exe.exists():
            raise FileNotFoundError("The update package does not contain zapret_zen.exe.")

        if progress is not None:
            progress(1.0, 0, 0, "extract", "")
        return {
            "kind": "windows_zip",
            "install_method": InstallMethod.WINDOWS.value,
            "temp_root": str(temp_root),
            "extract_root": str(payload_root),
            "launch_exe": str(launch_exe),
            "version": str(release_info.get("latest_version", "")),
            "asset_name": zip_path.name,
        }

    def _resolve_payload_root(self, extract_root: Path) -> Path:
        direct_exe = extract_root / "zapret_zen.exe"
        if direct_exe.exists():
            return extract_root
        named_root = extract_root / "zapret_zen"
        if (named_root / "zapret_zen.exe").exists():
            return named_root
        for candidate in extract_root.iterdir():
            if candidate.is_dir() and (candidate / "zapret_zen.exe").exists():
                return candidate
        return extract_root

    def launch_update(
        self,
        prepared_update: dict[str, object],
        progress: Callable[[float | None, int, int, str, str], None] | None = None,
    ) -> dict[str, object] | None:
        context = self.install_context
        if context.managed_by_package_manager:
            raise UpdateManagedByPackageManager(context.block_reason)
        kind = str(prepared_update.get("kind") or "")
        method = InstallMethod.parse(prepared_update.get("install_method") or context.method.value)
        if kind == "package" and method in (InstallMethod.LINUX_DEB, InstallMethod.LINUX_RPM):
            package_path = str(prepared_update.get("package_path") or "")
            result = linux_install.run_package_install(context, package_path, progress=progress)
            result["relaunch_pid"] = linux_install.spawn_relaunch(context)
            self.logging.log(
                "info",
                "Linux package update installed",
                method=method.value,
                package=package_path,
            )
            return result
        if kind == "tar_gz":
            archive_path = str(
                prepared_update.get("archive_path") or prepared_update.get("package_path") or ""
            )
            result = linux_install.spawn_tar_apply(context, archive_path)
            self.logging.log(
                "info",
                "Linux tar.gz update helper started",
                archive=archive_path,
                log=str(result.get("log", "")),
            )
            return result
        if not sys.platform.startswith("win"):
            raise RuntimeError(
                "This update package is for Windows and cannot be applied on this system."
            )
        return self._launch_windows_update(prepared_update)

    def _launch_windows_update(self, prepared_update: dict[str, object]) -> dict[str, object]:
        extract_root = Path(str(prepared_update["extract_root"]))
        install_root = self.storage.paths.install_root
        current_executable = Path(sys.executable).resolve()
        current_pid = os.getpid()
        script_root = Path(tempfile.gettempdir()) / "zapret_zen_updates"
        script_root.mkdir(parents=True, exist_ok=True)
        stamp = int(datetime.now(timezone.utc).timestamp() * 1000)
        script_path = script_root / f"apply_update_{stamp}.ps1"
        launcher_path = script_root / f"apply_update_{stamp}.cmd"
        log_path = script_root / f"apply_update_{stamp}.log"

        template = _PS1_TEMPLATE

        def _esc(val: str) -> str:
            return str(val).replace("'", "''")

        script = (
            template
            .replace("{{PID}}", str(current_pid))
            .replace("{{SRC}}", _esc(extract_root))
            .replace("{{DST}}", _esc(install_root))
            .replace("{{LAUNCH}}", _esc(current_executable))
            .replace("{{TEMP_ROOT}}", _esc(Path(str(prepared_update["temp_root"]))))
            .replace("{{LOG_PATH}}", _esc(log_path))
            .replace("{{SCRIPT_ROOT}}", _esc(script_root))
            .replace("{{SELF_DELETE}}", _esc(script_path))
        )
        script_path.write_text(script, encoding="utf-8")
        launcher = textwrap.dedent(
            f"""
            @echo off
            start "" /min powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{script_path}"
            exit /b 0
            """
        ).strip() + "\n"
        launcher_path.write_text(launcher, encoding="utf-8")

        launch_detached_cmd(launcher_path, cwd=str(install_root))
        self.logging.log(
            "info",
            "App update launched",
            target_version=prepared_update.get("version", ""),
            source=str(extract_root),
        )
        return {"mode": "detached", "helper": "powershell", "script": str(script_path)}

    # ── Background staging (silent auto-update) ─────────────────────────────
    # Фоновая загрузка складывает prepared-пакет в cache/pending_update/ и
    # устанавливается только на СЛЕДУЮЩЕМ запуске (ранний apply-хук в app.py).

    def _staging_dir(self) -> Path:
        return self.storage.paths.cache_dir / "pending_update"

    def stage_prepared_update(self, prepared_update: dict[str, str]) -> dict[str, str]:
        """Перемещает подготовленный пакет из temp в staging до следующего запуска."""
        if not self.supports_silent_staging:
            raise RuntimeError(
                "Background update staging is only supported for the Windows portable build."
            )
        if str(prepared_update.get("kind") or "windows_zip") != "windows_zip":
            raise RuntimeError("Only the Windows portable package can be staged for the next launch.")
        staging_root = self._staging_dir()
        if staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)
        staging_root.mkdir(parents=True, exist_ok=True)

        temp_root = Path(prepared_update["temp_root"])
        extract_root = Path(prepared_update["extract_root"])
        rel_extract = extract_root.relative_to(temp_root)

        staged_temp = staging_root / "payload"
        shutil.move(str(temp_root), str(staged_temp))
        staged_extract = staged_temp / rel_extract

        staged = {
            "temp_root": str(staged_temp),
            "extract_root": str(staged_extract),
            "launch_exe": str(staged_extract / "zapret_zen.exe"),
            "version": str(prepared_update.get("version", "")),
        }
        self.storage.write_json(staging_root / "pending_update.json", staged)
        # Новый пакет отменяет прежний failed/rolled_back: иначе после отката
        # следующий скачанный релиз был бы пропущен как «тот же битый». Фазы
        # installed/launching/healthy не трогаем — там может идти установка.
        clear_failed_update_state()
        self.logging.log("info", "App update staged for next launch", version=staged["version"], staging=str(staged_temp))
        return staged

    def staged_update_info(self) -> dict[str, str] | None:
        """Валидирует staged-пакет: метаданные + exe на месте."""
        if not self.supports_silent_staging:
            self.discard_staged_update()
            return None
        info = self.storage.read_json(self._staging_dir() / "pending_update.json", default=None)
        if not isinstance(info, dict):
            return None
        exe = Path(str(info.get("launch_exe", "") or ""))
        if not exe.is_file():
            return None
        return {str(k): str(v) for k, v in info.items()}

    def consume_staged_update(self) -> dict[str, str] | None:
        """Prepared-пакет для launch_update, если staged валиден; иначе чистит staging."""
        info = self.staged_update_info()
        if info is None:
            self.discard_staged_update()
            return None
        return info

    def discard_staged_update(self) -> None:
        staging_root = self._staging_dir()
        if staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)
            self.logging.log("info", "Staged app update discarded")

    def _pick_release_asset(self, assets: list[dict[str, object]]) -> dict[str, object] | None:
        return select_release_asset(
            assets,
            self.install_context.method,
            self.target_arch,
        )

    @staticmethod
    def _version_key(version: str) -> tuple[int, ...]:
        """Ключ сортировки версий: (major, minor, patch, build, вес, номер).

        База дополняется нулями до четырёх компонентов, а вес префикса идёт
        отдельным компонентом. Без этого ``3.0`` обрезалось до ``(3,)`` и
        получало вес на месте minor, из-за чего ``3.1`` и ``3.0.1`` считались
        старее ``3.0``.
        """
        m = re.match(r"(\d+(?:\.\d+)*)", version)
        if not m:
            return (0, 0, 0, 0, -1, 0)
        base_parts = [int(p) for p in m.group(1).split(".")][:4]
        base_parts += [0] * (4 - len(base_parts))
        remaining = version[m.end():]
        suffix_weights = {"": 0, "p": 1, "b": -1, "d": -2}
        suffix_letter = ""
        suffix_num = 0
        if remaining:
            suffix_match = re.match(r"([a-zA-Z])(\d*)", remaining)
            if suffix_match:
                suffix_letter = suffix_match.group(1)
                suffix_num = int(suffix_match.group(2)) if suffix_match.group(2) else 0
        weight = suffix_weights.get(suffix_letter, -3)
        return tuple(base_parts) + (weight, suffix_num)
