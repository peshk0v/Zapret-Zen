#!/usr/bin/env python3
"""Sign, notarize and staple a Zapret-Zen macOS .app bundle.

Modes:
  adhoc         - nested ad-hoc signing for local/CI smoke tests (never notarized)
  developer-id  - require a Developer ID Application identity (or import the
                  certificate from MACOS_CERTIFICATE_P12[_BASE64]) and sign with
                  Hardened Runtime + amp;packaging/macos/entitlements.plist
  auto          - use Developer ID when a certificate/identity is available,
                  otherwise fall back to ad-hoc and record that honestly

Notarization is only attempted for a Developer ID signed bundle when notary
credentials are present. Missing credentials never cause a fake "signed" or
"notarized" claim; the JSON status records the real outcome.
"""

from __future__ import annotations

import argparse
import base64
import datetime as _dt
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from package_macos import (  # noqa: E402
    ENTITLEMENTS_PATH,
    EXECUTABLE_NAME,
    macos_build_version,
    macho_architectures,
    normalize_arch,
)

Runner = Callable[..., Any]

SIGN_IDENTITY_ENV = "MACOS_SIGN_IDENTITY"
P12_BASE64_ENV = "MACOS_CERTIFICATE_P12_BASE64"
P12_PATH_ENV = "MACOS_CERTIFICATE_P12"
P12_PASSWORD_ENV = "MACOS_CERTIFICATE_PASSWORD"
KEYCHAIN_PASSWORD_ENV = "MACOS_KEYCHAIN_PASSWORD"
NOTARY_KEY_ID_ENV = "MACOS_NOTARY_KEY_ID"
NOTARY_ISSUER_ID_ENV = "MACOS_NOTARY_ISSUER_ID"
NOTARY_KEY_PATH_ENV = "MACOS_NOTARY_KEY_PATH"
NOTARY_KEY_P8_BASE64_ENV = "MACOS_NOTARY_KEY_P8_BASE64"
NOTARY_APPLE_ID_ENV = "MACOS_NOTARY_APPLE_ID"
NOTARY_PASSWORD_ENV = "MACOS_NOTARY_PASSWORD"
NOTARY_TEAM_ID_ENV = "MACOS_NOTARY_TEAM_ID"


_SECRET_ARG_FLAGS = {"-p", "-P", "--password"}


def _display_command(command: Sequence[str]) -> str:
    parts: list[str] = []
    redact_next = False
    for part in command:
        text = str(part)
        if redact_next:
            parts.append("***")
            redact_next = False
            continue
        parts.append(text)
        if text in _SECRET_ARG_FLAGS:
            redact_next = True
    return " ".join(parts)


def _run(
    command: Sequence[str],
    *,
    runner: Runner = subprocess.run,
    check: bool = False,
) -> Any:
    result = runner(
        [str(part) for part in command],
        capture_output=True,
        text=True,
        check=False,
    )
    if check and getattr(result, "returncode", 1) != 0:
        raise RuntimeError(
            f"command failed ({result.returncode}): {_display_command(command)}\n"
            f"{getattr(result, 'stdout', '')}{getattr(result, 'stderr', '')}"
        )
    return result


def _iter_regular_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(directory)
        for filename in filenames:
            path = base / filename
            if path.is_symlink() or not path.is_file():
                continue
            files.append(path)
    return sorted(files, key=lambda item: len(item.parts), reverse=True)


def _iter_framework_dirs(root: Path) -> list[Path]:
    frameworks: list[Path] = []
    for directory, dirnames, _filenames in os.walk(root, followlinks=False):
        for dirname in dirnames:
            if dirname.endswith(".framework"):
                frameworks.append(Path(directory) / dirname)
    return sorted(set(frameworks), key=lambda item: len(item.parts), reverse=True)


def macho_paths_in_bundle(app: Path) -> list[Path]:
    return [path for path in _iter_regular_files(app) if macho_architectures(path)]


def verify_entitlements(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise RuntimeError(f"entitlements file is missing: {path}")
    payload = plistlib.loads(path.read_bytes())
    if not isinstance(payload, dict):
        raise RuntimeError("entitlements plist is not a dictionary")
    if payload.get("com.apple.security.get-task-allow") is True:
        raise RuntimeError("release entitlements must not enable get-task-allow")
    return payload


def sign_nested_bundle(
    app: Path,
    *,
    identity: str,
    hardened_runtime: bool,
    entitlements_path: Path = ENTITLEMENTS_PATH,
    runner: Runner = subprocess.run,
) -> None:
    """Sign every nested Mach-O, framework and the app bundle, inner to outer."""
    adhoc = identity in {"-", "adhoc"}
    entitlements: dict[str, Any] = {}
    if hardened_runtime:
        entitlements = verify_entitlements(entitlements_path)
    base_flags = ["--force", "--sign", identity]
    if hardened_runtime and not adhoc:
        base_flags += ["--options", "runtime", "--timestamp"]
    macho_files = macho_paths_in_bundle(app)
    if not macho_files:
        raise RuntimeError(f"no Mach-O files found in bundle: {app}")
    main_executable = app / "Contents" / "MacOS" / EXECUTABLE_NAME
    main_is_macho = main_executable in macho_files
    for path in macho_files:
        if main_is_macho and path == main_executable:
            continue
        _run(["codesign", *base_flags, str(path)], runner=runner, check=True)
    for framework in _iter_framework_dirs(app):
        _run(["codesign", *base_flags, str(framework)], runner=runner, check=True)
    if main_is_macho:
        # Sign the main executable after all nested Mach-O code it embeds or
        # references (notably zapret-zen-core); otherwise codesign rejects the
        # executable with "In subcomponent: ... is not signed at all".
        _run(["codesign", *base_flags, str(main_executable)], runner=runner, check=True)
    app_flags = [*base_flags]
    if hardened_runtime and not adhoc:
        app_flags += ["--entitlements", str(entitlements_path)]
    _run(["codesign", *app_flags, str(app)], runner=runner, check=True)
    del entitlements


def describe_signature(app: Path, *, runner: Runner = subprocess.run) -> dict[str, Any]:
    verify = _run(
        ["codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app)],
        runner=runner,
    )
    if getattr(verify, "returncode", 1) != 0:
        raise RuntimeError(
            f"codesign --verify failed: {(verify.stderr or verify.stdout).strip()}"
        )
    details = _run(
        ["codesign", "-dv", "--verbose=4", str(app)],
        runner=runner,
    )
    text = (getattr(details, "stderr", "") or "") + "\n" + (getattr(details, "stdout", "") or "")
    authority = ""
    team_id = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Authority="):
            authority = authority or stripped.split("=", 1)[1].strip()
        elif stripped.startswith("TeamIdentifier="):
            team_id = stripped.split("=", 1)[1].strip()
    adhoc = "Signature=adhoc" in text or authority in {"-", "adhoc"}
    return {
        "verified": True,
        "mode": "adhoc" if adhoc else "developer-id",
        "authority": authority,
        "team_identifier": team_id,
    }


def _find_codesigning_identities(runner: Runner) -> list[str]:
    result = _run(["security", "find-identity", "-v", "-p", "codesigning"], runner=runner)
    if getattr(result, "returncode", 1) != 0:
        return []
    identities: list[str] = []
    for line in (getattr(result, "stdout", "") or "").splitlines():
        if '"' not in line:
            continue
        name = line.split('"', 1)[1].rsplit('"', 1)[0].strip()
        if name:
            identities.append(name)
    return identities


def _import_certificate(
    env: Mapping[str, str],
    work_dir: Path,
    runner: Runner,
) -> tuple[str, Path, list[str]]:
    """Create a temporary keychain, import the p12 and return identity info.

    Returns ``(identity, keychain_path, original_keychains)``. The caller
    removes the temporary keychain after signing.
    """
    encoded = str(env.get(P12_BASE64_ENV, "") or "").strip()
    p12_path_value = str(env.get(P12_PATH_ENV, "") or "").strip()
    if not encoded and not p12_path_value:
        raise RuntimeError(
            "no signing certificate configured: set "
            f"{P12_BASE64_ENV} or {P12_PATH_ENV} (and {P12_PASSWORD_ENV})"
        )
    p12_password = str(env.get(P12_PASSWORD_ENV, "") or "")
    if not p12_password:
        raise RuntimeError(f"{P12_PASSWORD_ENV} is required for the signing certificate")
    keychain_password = str(env.get(KEYCHAIN_PASSWORD_ENV, "") or "zapret-zen-ci-keychain")
    work_dir.mkdir(parents=True, exist_ok=True)
    decoded_p12: Path | None = None
    if encoded:
        p12_path = work_dir / "certificate.p12"
        try:
            p12_path.write_bytes(base64.b64decode(encoded))
        except Exception as error:  # noqa: BLE001
            raise RuntimeError(f"invalid {P12_BASE64_ENV}: {error}") from error
        p12_path.chmod(0o600)
        decoded_p12 = p12_path
    else:
        p12_path = Path(p12_path_value)
        if not p12_path.is_file():
            raise RuntimeError(f"signing certificate file not found: {p12_path}")

    keychain = work_dir / "zapret-zen-signing.keychain-db"
    keychain.unlink(missing_ok=True)
    original = _run(["security", "list-keychains", "-d", "user"], runner=runner)
    original_paths = []
    if getattr(original, "returncode", 0) == 0:
        for line in (getattr(original, "stdout", "") or "").splitlines():
            value = line.strip().strip('"')
            if value:
                original_paths.append(value)

    keychain_created = False
    try:
        _run(["security", "create-keychain", "-p", keychain_password, str(keychain)], runner=runner, check=True)
        keychain_created = True
        _run(["security", "set-keychain-settings", "-lut", "21600", str(keychain)], runner=runner, check=True)
        _run(["security", "unlock-keychain", "-p", keychain_password, str(keychain)], runner=runner, check=True)
        import_result = _run(
            [
                "security",
                "import",
                str(p12_path),
                "-k",
                str(keychain),
                "-P",
                p12_password,
                "-T",
                "/usr/bin/codesign",
                "-T",
                "/usr/bin/security",
            ],
            runner=runner,
        )
        if getattr(import_result, "returncode", 1) != 0:
            raise RuntimeError(
                "security import failed: "
                + ((import_result.stderr or import_result.stdout or "").strip())
            )
        _run(
            [
                "security",
                "set-key-partition-list",
                "-S",
                "apple-tool:,apple:",
                "-s",
                "-k",
                keychain_password,
                str(keychain),
            ],
            runner=runner,
        )
        _run(
            ["security", "list-keychains", "-d", "user", "-s", str(keychain), *original_paths],
            runner=runner,
        )
        identities_result = _run(
            ["security", "find-identity", "-v", "-p", "codesigning", str(keychain)],
            runner=runner,
        )
        identities: list[str] = []
        for line in (getattr(identities_result, "stdout", "") or "").splitlines():
            if '"' not in line:
                continue
            name = line.split('"', 1)[1].rsplit('"', 1)[0].strip()
            if name:
                identities.append(name)
        requested = str(env.get(SIGN_IDENTITY_ENV, "") or "").strip()
        if requested:
            if identities and requested not in identities:
                raise RuntimeError(
                    f"{SIGN_IDENTITY_ENV}={requested!r} was not found in the imported keychain"
                )
            identity = requested
        else:
            developer_ids = [name for name in identities if "Developer ID Application" in name]
            if not developer_ids:
                raise RuntimeError(
                    "no Developer ID Application identity found in the imported certificate"
                )
            identity = developer_ids[0]
        return identity, keychain, original_paths
    except Exception:
        if keychain_created:
            try:
                _cleanup_keychain(keychain, original_paths, runner)
            except Exception:
                pass
        raise
    finally:
        if decoded_p12 is not None:
            decoded_p12.unlink(missing_ok=True)


def _cleanup_keychain(keychain: Path, original: list[str], runner: Runner) -> None:
    if original:
        _run(["security", "list-keychains", "-d", "user", "-s", *original], runner=runner)
    _run(["security", "delete-keychain", str(keychain)], runner=runner)
    keychain.unlink(missing_ok=True)


def resolve_signing_identity(
    env: Mapping[str, str],
    work_dir: Path,
    mode: str,
    runner: Runner = subprocess.run,
) -> tuple[str, str, Path | None, list[str]]:
    """Return ``(signing_mode, identity, temp_keychain, original_keychains)``."""
    requested_mode = str(mode or "auto").strip().lower()
    if requested_mode not in {"auto", "adhoc", "developer-id"}:
        raise RuntimeError(f"unsupported signing mode: {mode}")
    if requested_mode == "adhoc":
        return "adhoc", "-", None, []

    has_certificate = bool(
        str(env.get(P12_BASE64_ENV, "") or "").strip()
        or str(env.get(P12_PATH_ENV, "") or "").strip()
    )
    if has_certificate:
        identity, keychain, original = _import_certificate(env, work_dir, runner)
        return "developer-id", identity, keychain, original

    configured = str(env.get(SIGN_IDENTITY_ENV, "") or "").strip()
    available = _find_codesigning_identities(runner)
    if configured:
        if available and configured not in available:
            if requested_mode == "developer-id":
                raise RuntimeError(
                    f"{SIGN_IDENTITY_ENV}={configured!r} is not available in any keychain"
                )
            # auto mode: unavailable configured identity -> ad-hoc fallback
        else:
            return "developer-id", configured, None, []
    developer_ids = [name for name in available if "Developer ID Application" in name]
    if developer_ids:
        return "developer-id", developer_ids[0], None, []
    if requested_mode == "auto":
        return "adhoc", "-", None, []

    raise RuntimeError(
        "Developer ID signing was requested but no certificate/identity is available. "
        f"Set {P12_BASE64_ENV} + {P12_PASSWORD_ENV} (or {P12_PATH_ENV}), or "
        f"{SIGN_IDENTITY_ENV} for an installed identity."
    )


def notarization_credentials(env: Mapping[str, str]) -> dict[str, str] | None:
    key_id = str(env.get(NOTARY_KEY_ID_ENV, "") or "").strip()
    issuer_id = str(env.get(NOTARY_ISSUER_ID_ENV, "") or "").strip()
    key_b64 = str(env.get(NOTARY_KEY_P8_BASE64_ENV, "") or "").strip()
    key_path = str(env.get(NOTARY_KEY_PATH_ENV, "") or "").strip()
    if key_id and issuer_id and (key_b64 or key_path):
        return {
            "kind": "api-key",
            "key_id": key_id,
            "issuer_id": issuer_id,
            "key_b64": key_b64,
            "key_path": key_path,
        }
    apple_id = str(env.get(NOTARY_APPLE_ID_ENV, "") or "").strip()
    password = str(env.get(NOTARY_PASSWORD_ENV, "") or "").strip()
    team_id = str(env.get(NOTARY_TEAM_ID_ENV, "") or "").strip()
    if apple_id and password and team_id:
        return {
            "kind": "apple-id",
            "apple_id": apple_id,
            "password": password,
            "team_id": team_id,
        }
    return None


def _notarytool_log(
    credentials: Mapping[str, str],
    submission_id: str,
    work_dir: Path,
    runner: Runner,
) -> str:
    if not submission_id:
        return ""
    args = ["xcrun", "notarytool", "log", submission_id]
    key_file: Path | None = None
    try:
        if credentials["kind"] == "api-key":
            if credentials.get("key_b64"):
                key_file = work_dir / "notary-key.p8"
                key_file.write_bytes(base64.b64decode(str(credentials["key_b64"])))
                key_file.chmod(0o600)
            args += [
                "--key",
                str(key_file or credentials.get("key_path", "")),
                "--key-id",
                credentials["key_id"],
                "--issuer",
                credentials["issuer_id"],
            ]
        else:
            args += [
                "--apple-id",
                credentials["apple_id"],
                "--password",
                credentials["password"],
                "--team-id",
                credentials["team_id"],
            ]
        result = _run(args, runner=runner)
        return ((getattr(result, "stdout", "") or "") + (getattr(result, "stderr", "") or ""))[:4000]
    except Exception:
        return ""
    finally:
        if key_file is not None:
            key_file.unlink(missing_ok=True)


def notarize_app(
    app: Path,
    *,
    arch: str,
    work_dir: Path,
    env: Mapping[str, str] | None = None,
    runner: Runner = subprocess.run,
    requirement: str = "auto",
) -> dict[str, Any]:
    environment = os.environ if env is None else env
    status: dict[str, Any] = {
        "requested": str(requirement),
        "notarized": False,
        "stapled": False,
        "gatekeeper_accepted": False,
        "message": "",
    }
    if str(requirement).lower() == "off":
        status["message"] = "notarization disabled"
        return status
    credentials = notarization_credentials(environment)
    if credentials is None:
        status["message"] = (
            "notary credentials are not configured "
            f"({NOTARY_KEY_ID_ENV}/{NOTARY_ISSUER_ID_ENV}/{NOTARY_KEY_P8_BASE64_ENV} "
            f"or {NOTARY_APPLE_ID_ENV}/{NOTARY_PASSWORD_ENV}/{NOTARY_TEAM_ID_ENV})"
        )
        if str(requirement).lower() == "required":
            raise RuntimeError(status["message"])
        return status
    ditto = shutil.which("ditto")
    if not ditto:
        raise RuntimeError("ditto is required to prepare the notarization archive")
    work_dir.mkdir(parents=True, exist_ok=True)
    archive = work_dir / f"notarize-{normalize_arch(arch)}.zip"
    archive.unlink(missing_ok=True)
    created = _run(
        [ditto, "-c", "-k", "--sequesterRsrc", "--keepParent", str(app), str(archive)],
        runner=runner,
    )
    if getattr(created, "returncode", 1) != 0:
        raise RuntimeError(f"ditto failed to create notarization archive: {created.stderr}")
    args = ["xcrun", "notarytool", "submit", str(archive), "--wait", "--output-format", "json"]
    key_file: Path | None = None
    try:
        if credentials["kind"] == "api-key":
            if credentials.get("key_b64"):
                key_file = work_dir / "notary-key.p8"
                key_file.write_bytes(base64.b64decode(str(credentials["key_b64"])))
                key_file.chmod(0o600)
            key_path = key_file or Path(str(credentials.get("key_path", "")))
            if not key_path.is_file():
                raise RuntimeError("notary API key file is missing")
            args += [
                "--key",
                str(key_path),
                "--key-id",
                credentials["key_id"],
                "--issuer",
                credentials["issuer_id"],
            ]
        else:
            args += [
                "--apple-id",
                credentials["apple_id"],
                "--password",
                credentials["password"],
                "--team-id",
                credentials["team_id"],
            ]
        submit = _run(args, runner=runner)
    finally:
        if key_file is not None:
            key_file.unlink(missing_ok=True)
    raw = (getattr(submit, "stdout", "") or "").strip()
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        payload = {}
    status_value = str(payload.get("status", "") or payload.get("message", "") or "")
    submission_id = str(payload.get("id", "") or "")
    if getattr(submit, "returncode", 1) != 0 or status_value.lower() != "accepted":
        log = ""
        if submission_id:
            log = _notarytool_log(credentials, submission_id, work_dir, runner)
        detail = status_value or (getattr(submit, "stderr", "") or "").strip()
        if log:
            detail = f"{detail}; log: {log}"
        raise RuntimeError(f"notarization failed: {detail or 'notarytool returned no status'}")
    status["submission_id"] = submission_id
    stapler_cmd = ["xcrun", "stapler", "staple", str(app)]
    staple = _run(stapler_cmd, runner=runner)
    if getattr(staple, "returncode", 1) != 0:
        raise RuntimeError(
            f"stapler staple failed: {(staple.stderr or staple.stdout).strip()}"
        )
    status["stapled"] = True
    status["notarized"] = True
    validate = _run(["xcrun", "stapler", "validate", str(app)], runner=runner)
    if getattr(validate, "returncode", 1) != 0:
        raise RuntimeError(
            f"stapler validate failed: {(validate.stderr or validate.stdout).strip()}"
        )
    spctl = shutil.which("spctl") or (
        "/usr/sbin/spctl" if Path("/usr/sbin/spctl").is_file() else None
    )
    if spctl:
        assess = _run(
            [spctl, "--assess", "--type", "execute", "--verbose=4", str(app)],
            runner=runner,
        )
        if getattr(assess, "returncode", 1) != 0:
            raise RuntimeError(
                f"Gatekeeper rejected notarized app: {(assess.stderr or assess.stdout).strip()}"
            )
        status["gatekeeper_accepted"] = True
    status["message"] = "notarized and stapled"
    return status


def sign_and_notarize(
    app_dir: str | Path,
    *,
    arch: str,
    mode: str = "auto",
    notarize: str = "auto",
    status_path: str | Path | None = None,
    entitlements_path: Path = ENTITLEMENTS_PATH,
    work_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    runner: Runner = subprocess.run,
) -> dict[str, Any]:
    app = Path(app_dir)
    environment = os.environ if env is None else env
    temp_work = None
    if work_dir is None:
        temp_work = tempfile.TemporaryDirectory(prefix="zapret-zen-sign-")
        work = Path(temp_work.name)
    else:
        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)
    keychain: Path | None = None
    original_keychains: list[str] = []
    status: dict[str, Any] = {
        "arch": normalize_arch(arch),
        "app": str(app),
        "signing_mode": "none",
        "identity": "",
        "authority": "",
        "team_identifier": "",
        "hardened_runtime": False,
        "entitlements": str(entitlements_path),
        "codesign_verified": False,
        "notarization_requested": str(notarize),
        "notarized": False,
        "stapled": False,
        "gatekeeper_accepted": False,
        "errors": [],
        "warnings": [],
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }
    try:
        signing_mode, identity, keychain, original_keychains = resolve_signing_identity(
            environment, work, mode, runner
        )
        status["signing_mode"] = signing_mode
        status["identity"] = identity if signing_mode == "developer-id" else "ad-hoc"
        hardened = signing_mode == "developer-id"
        status["hardened_runtime"] = hardened
        if signing_mode == "adhoc":
            status["warnings"].append(
                "ad-hoc signed build: not Developer ID signed and not notarized"
            )
        sign_nested_bundle(
            app,
            identity=identity,
            hardened_runtime=hardened,
            entitlements_path=entitlements_path,
            runner=runner,
        )
        signature = describe_signature(app, runner=runner)
        status["codesign_verified"] = True
        status["authority"] = signature.get("authority", "")
        status["team_identifier"] = signature.get("team_identifier", "")
        if signature.get("mode") != signing_mode:
            status["signing_mode"] = signature.get("mode", signing_mode)
        if signing_mode == "developer-id":
            notary_status = notarize_app(
                app,
                arch=arch,
                work_dir=work / "notarize",
                env=environment,
                runner=runner,
                requirement=notarize,
            )
            status.update(
                {
                    "notarized": bool(notary_status.get("notarized")),
                    "stapled": bool(notary_status.get("stapled")),
                    "gatekeeper_accepted": bool(
                        notary_status.get("gatekeeper_accepted")
                    ),
                    "notarization_message": notary_status.get("message", ""),
                }
            )
            if notary_status.get("submission_id"):
                status["notarization_submission_id"] = notary_status["submission_id"]
            if notary_status.get("message") and not notary_status.get("notarized"):
                status["warnings"].append(str(notary_status["message"]))
        else:
            status["notarization_message"] = "not attempted for ad-hoc signed build"
            if str(notarize).lower() == "required":
                raise RuntimeError("notarization was required but the bundle is ad-hoc signed")
            status["warnings"].append("notarization skipped: ad-hoc signed build")
    except Exception as error:  # noqa: BLE001 - write honest status then fail
        status["errors"].append(str(error))
        if status_path:
            _write_status(status_path, status)
        raise
    finally:
        if keychain is not None:
            try:
                _cleanup_keychain(keychain, original_keychains, runner)
            except Exception:
                pass
        if temp_work is not None:
            temp_work.cleanup()
    if status_path:
        _write_status(status_path, status)
    return status


def _write_status(status_path: str | Path, status: Mapping[str, Any]) -> None:
    target = Path(status_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(status, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True)
    parser.add_argument("--arch", required=True)
    parser.add_argument(
        "--mode",
        choices=("auto", "adhoc", "developer-id"),
        default="auto",
    )
    parser.add_argument(
        "--notarize",
        choices=("auto", "off", "required"),
        default="auto",
    )
    parser.add_argument("--status", default="")
    parser.add_argument("--entitlements", default=str(ENTITLEMENTS_PATH))
    parser.add_argument("--work-dir", default="")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    work_dir = Path(args.work_dir) if args.work_dir else None
    try:
        status = sign_and_notarize(
            args.app,
            arch=args.arch,
            mode=args.mode,
            notarize=args.notarize,
            status_path=args.status or None,
            entitlements_path=Path(args.entitlements),
            work_dir=work_dir,
        )
    except Exception as error:  # noqa: BLE001
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(status, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
