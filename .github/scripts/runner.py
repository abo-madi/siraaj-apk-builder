#!/usr/bin/env python3
"""GitHub Actions bridge. The URL and app metadata stay in protected Worker KV, never in workflow inputs or artifacts."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from builder import InvalidProject, normalize_site_url, safe_app_name, validate_package_id, write_android_project

MAX_APK_BYTES = 20 * 1024 * 1024
ID_RE = re.compile(r"^[a-f0-9]{32}$")


class RunnerFailure(Exception):
    pass


class WorkerHTTPError(RunnerFailure):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"worker_http_{status}")


def worker_request(base: str, token: str, path: str, method: str = "GET", data: bytes | None = None, content_type: str | None = None):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Length"] = str(len(data))
        if content_type:
            headers["Content-Type"] = content_type
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            body = response.read(MAX_APK_BYTES + 1)
            if len(body) > MAX_APK_BYTES:
                raise RunnerFailure("response_too_large")
            return response.headers, body
    except urllib.error.HTTPError as exc:
        raise WorkerHTTPError(exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RunnerFailure("worker_request_failed") from None


def worker_request_retry(base: str, token: str, path: str, method: str = "GET", data: bytes | None = None, content_type: str | None = None, attempts: int = 22):
    """Retry only 404 responses that can result from KV propagation lag; keep retries bounded."""
    for attempt in range(attempts):
        try:
            return worker_request(base, token, path, method, data, content_type)
        except WorkerHTTPError as exc:
            if exc.status != 404 or attempt + 1 == attempts:
                raise
            time.sleep(min(0.5 * (2 ** attempt), 4.0))


def require_environment() -> tuple[str, str, str]:
    base = os.environ.get("SIRAAJ_WORKER_URL", "").rstrip("/")
    token = os.environ.get("SIRAAJ_RUNNER_TOKEN", "")
    build_id = os.environ.get("BUILD_ID", "")
    try:
        parsed = urllib.parse.urlsplit(base)
        valid_url = parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password and parsed.path in ("", "/") and not parsed.query and not parsed.fragment
    except ValueError:
        valid_url = False
    if not valid_url or not token or not ID_RE.fullmatch(build_id):
        raise RunnerFailure("missing_configuration")
    return base, token, build_id


def post_failure(base: str, token: str, build_id: str) -> None:
    try:
        worker_request_retry(base, token, f"/runner/jobs/{build_id}/fail", "POST", b"{}", "application/json")
    except Exception:
        pass


def run() -> int:
    try:
        base, token, build_id = require_environment()
    except RunnerFailure:
        print("Siraaj build stopped: required configuration is missing.")
        return 2

    try:
        worker_request_retry(base, token, "/runner/jobs/start", "POST", json.dumps({"build_id": build_id}).encode(), "application/json")
        _, raw_config = worker_request_retry(base, token, f"/runner/jobs/{build_id}/config")
        try:
            config = json.loads(raw_config)
            site_url = normalize_site_url(config["site_url"])
            app_name = safe_app_name(config["app_name"])
            package_id = validate_package_id(config["package_id"])
        except (InvalidProject, KeyError, TypeError, ValueError, json.JSONDecodeError):
            raise RunnerFailure("invalid_build_config") from None

        sdk = Path(os.environ.get("ANDROID_HOME", os.environ.get("ANDROID_SDK_ROOT", "")))
        if not sdk.is_dir() or not (sdk / "platforms/android-35/android.jar").is_file() or not (sdk / "build-tools/35.0.0/aapt").exists():
            raise RunnerFailure("preinstalled_android_sdk_missing")
        java_home = os.environ.get("JAVA_HOME", "")
        if not java_home or not (Path(java_home) / "bin/java").is_file():
            raise RunnerFailure("java_missing")
        repo_root = Path(__file__).resolve().parents[2]
        wrapper_root = repo_root / "builder"
        with tempfile.TemporaryDirectory(prefix="siraaj-") as temp:
            temp_root = Path(temp)
            project = temp_root / "project"
            project.mkdir()
            write_android_project(project, app_name, package_id, site_url, wrapper_root)
            env = os.environ.copy()
            env["ANDROID_HOME"] = str(sdk)
            env["ANDROID_SDK_ROOT"] = str(sdk)
            env["GRADLE_USER_HOME"] = str(temp_root / "gradle-home")
            env["PATH"] = f"{sdk / 'platform-tools'}:{env.get('PATH', '')}"
            result = subprocess.run(
                ["./gradlew", "--no-daemon", "--console=plain", "--max-workers=1", "assembleDebug"],
                cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=600, check=False,
            )
            if result.returncode != 0:
                raise RunnerFailure("gradle_failed")
            apk_path = project / "app/build/outputs/apk/debug/app-debug.apk"
            if not apk_path.is_file() or apk_path.stat().st_size < 10_000 or apk_path.stat().st_size > MAX_APK_BYTES:
                raise RunnerFailure("apk_missing_or_large")
            apk = apk_path.read_bytes()
            worker_request_retry(base, token, f"/runner/jobs/{build_id}/complete", "POST", apk, "application/vnd.android.package-archive")
        print("Siraaj build completed. No user project or APK artifact was uploaded to GitHub.")
        return 0
    except (RunnerFailure, InvalidProject, subprocess.TimeoutExpired, OSError, ValueError):
        post_failure(base, token, build_id)
        print("Siraaj build failed. Input and build diagnostics were withheld from public logs.")
        return 1


if __name__ == "__main__":
    sys.exit(run())
