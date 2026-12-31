"""Talks to The Daily Precinct Creative Studio (a separate GitHub repo that renders and quality-checks media).

Security design:
  * The ONLY secret used here is STUDIO_DISPATCH_TOKEN, a fine-grained GitHub token limited to the studio
    repo (Actions: read/write). It cannot touch this repo, Meta, Groq, Google or Unsplash.
  * The studio repo address is a constant, never read from the environment, so the token can't be redirected.
  * The token is sent only to api.github.com and never printed or logged.
  * Downloaded zips are unpacked by hand: no path tricks (zip-slip), allowed file types only, size and count caps,
    and every file is checked against the size and SHA-256 the studio reported, plus its real file signature.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

STUDIO_REPO = "saadk208/daily-precinct-studio"
WORKFLOW_FILE = "render.yml"
API = "https://api.github.com"
TIMEOUT = 60

MAX_PACKAGE_CHARS = 60000  # GitHub limits a workflow input to 65,535 characters
MAX_ZIP_BYTES = 150 * 1024 * 1024
MAX_FILES = 60
ALLOWED_EXT = {".jpg", ".mp4", ".srt", ".json"}


class StudioError(RuntimeError):
    """Base class: the studio could not deliver."""


class StudioRejected(StudioError):
    """The studio's quality checks rejected the package (reasons attached). Nothing was produced."""

    def __init__(self, reasons):
        super().__init__("Studio rejected the content: " + " | ".join(reasons)[:1500])
        self.reasons = reasons


class StudioNotPublishable(StudioError):
    """Rendered fine but flagged not publishable (for example a test voice)."""


def _token() -> str:
    t = os.environ.get("STUDIO_DISPATCH_TOKEN", "").strip()
    if not t:
        raise StudioError("STUDIO_DISPATCH_TOKEN is not set")
    return t


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {_token()}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _api_error(r, what):
    # Never include headers (they hold the token); only a short body.
    return StudioError(f"{what} failed: HTTP {r.status_code} {r.text[:200]}")


def run_name(story_id: str, version: int) -> str:
    return f"render {story_id} v{version}"


def artifact_name(story_id: str, version: int) -> str:
    return f"delivery-{story_id}-v{version}"


def dispatch(package: dict) -> datetime:
    """Start a render. Returns the time just before the request (used to find the run)."""
    body = json.dumps(package, separators=(",", ":"))
    if len(body) > MAX_PACKAGE_CHARS:
        raise StudioError(f"Package is {len(body)} characters; the limit is {MAX_PACKAGE_CHARS}")
    started = datetime.now(timezone.utc) - timedelta(seconds=30)
    r = requests.post(
        f"{API}/repos/{STUDIO_REPO}/actions/workflows/{WORKFLOW_FILE}/dispatches",
        headers=_headers(),
        json={"ref": "main", "inputs": {"package_json": body, "story_id": package["story_id"], "version": str(package["version"])}},
        timeout=TIMEOUT,
    )
    if r.status_code != 204:
        raise _api_error(r, "Starting the studio render")
    return started


def find_run(story_id: str, version: int, since: datetime, wait_s: int = 180, poll_s: int = 10, sleep=time.sleep):
    """GitHub returns no run id for a dispatch, so find the run by its name and start time."""
    want = run_name(story_id, version)
    deadline = time.monotonic() + wait_s
    while True:
        r = requests.get(
            f"{API}/repos/{STUDIO_REPO}/actions/workflows/{WORKFLOW_FILE}/runs",
            headers=_headers(), params={"event": "workflow_dispatch", "per_page": 30}, timeout=TIMEOUT,
        )
        if not r.ok:
            raise _api_error(r, "Listing studio runs")
        for run in r.json().get("workflow_runs", []):
            created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
            if run.get("display_title") == want and created >= since:
                return run["id"]
        if time.monotonic() >= deadline:
            raise StudioError(f"The studio run '{want}' did not appear within {wait_s}s")
        sleep(poll_s)


def wait_for_completion(run_id: int, timeout_s: int, poll_s: int = 20, sleep=time.sleep) -> str:
    deadline = time.monotonic() + timeout_s
    while True:
        r = requests.get(f"{API}/repos/{STUDIO_REPO}/actions/runs/{run_id}", headers=_headers(), timeout=TIMEOUT)
        if not r.ok:
            raise _api_error(r, "Checking the studio run")
        data = r.json()
        if data.get("status") == "completed":
            return data.get("conclusion") or "unknown"
        if time.monotonic() >= deadline:
            raise StudioError(f"The studio run {run_id} did not finish within {timeout_s}s")
        sleep(poll_s)


def download_artifact(run_id: int, name: str) -> bytes:
    r = requests.get(f"{API}/repos/{STUDIO_REPO}/actions/runs/{run_id}/artifacts", headers=_headers(), params={"name": name}, timeout=TIMEOUT)
    if not r.ok:
        raise _api_error(r, "Listing studio artifacts")
    arts = [a for a in r.json().get("artifacts", []) if a.get("name") == name and not a.get("expired")]
    if not arts:
        return b""
    # requests drops the Authorization header on the redirect to GitHub's storage host (different host), which is what we want.
    z = requests.get(f"{API}/repos/{STUDIO_REPO}/actions/artifacts/{arts[0]['id']}/zip", headers=_headers(), timeout=300, stream=True)
    if not z.ok:
        raise _api_error(z, "Downloading the studio files")
    buf = io.BytesIO()
    for chunk in z.iter_content(1 << 20):
        buf.write(chunk)
        if buf.tell() > MAX_ZIP_BYTES:
            raise StudioError("Studio download is larger than the safety limit")
    return buf.getvalue()


def unpack(zip_bytes: bytes) -> dict:
    """Safely read the zip into {name: bytes}. Refuses unsafe names, odd types, and oversize archives."""
    files = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise StudioError("Studio download has too many files")
        for info in infos:
            name = info.filename
            parts = name.split("/")
            if name.startswith("/") or "\\" in name or ".." in parts or "" in parts or ":" in parts[0]:
                raise StudioError(f"Unsafe file name in studio download: {name!r}")
            if Path(name).suffix.lower() not in ALLOWED_EXT:
                raise StudioError(f"Unexpected file type in studio download: {name!r}")
            total += info.file_size
            if total > MAX_ZIP_BYTES:
                raise StudioError("Studio download is larger than the safety limit")
            files[name] = zf.read(info)
    return files


def _find_result(files: dict, story_id: str, version: int):
    suffix = f"{story_id}/v{version}/result.json"
    for name, data in files.items():
        if name == suffix or name.endswith("/" + suffix):
            return name[: -len(suffix)], json.loads(data)
    return None, None


def _signature_ok(path: str, data: bytes) -> bool:
    ext = Path(path).suffix.lower()
    if ext == ".jpg":
        return data[:3] == b"\xff\xd8\xff"
    if ext == ".mp4":
        return data[4:8] == b"ftyp"
    return True


def verify_delivery(files: dict, story_id: str, version: int) -> dict:
    """Returns {asset_key: bytes} for every listed file after strict checks, or raises."""
    prefix, result = _find_result(files, story_id, version)
    if result is None:
        raise StudioError("The studio download has no result.json (the run probably failed before rendering; see its log)")
    if result.get("story_id") != story_id or result.get("version") != version:
        raise StudioError("result.json belongs to a different story or version")
    state = result.get("state")
    if state == "rejected":
        raise StudioRejected(result.get("reasons") or ["rejected by the studio's quality checks"])
    if state != "completed":
        raise StudioError("Studio failed: " + " | ".join(result.get("reasons") or ["unknown error"])[:500])
    if result.get("publishable") is not True:
        raise StudioNotPublishable("Studio marked this content not publishable: " + "; ".join(result.get("publish_blockers") or ["unknown"]))
    out = {}
    for a in result.get("assets", []):
        key = a["key"]
        if not re.fullmatch(r"[A-Za-z0-9._\-/]+", key) or ".." in key.split("/"):
            raise StudioError(f"Unsafe asset key {key!r}")
        data = files.get(prefix + key)
        if data is None:
            raise StudioError(f"Listed file is missing from the download: {key}")
        if len(data) != a["bytes"] or hashlib.sha256(data).hexdigest() != a["sha256"]:
            raise StudioError(f"File does not match the studio's size/checksum: {key}")
        if not _signature_ok(key, data):
            raise StudioError(f"File content does not look like its type: {key}")
        out[key] = (a, data)
    result["_files"] = out
    return result


def install(result: dict, kind: str, content_id: str, root: Path) -> list:
    """Write the verified files where publish_due.py expects them. Returns the written paths."""
    assets = [(a, d) for a, d in result["_files"].values() if a["content_id"] == content_id]
    written = []

    def put(rel: str, data: bytes):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        written.append(p)

    if kind == "image":
        imgs = [(a, d) for a, d in assets if a["type"] == "image" and a.get("ratio") == "4:5"]
        if len(imgs) != 1:
            raise StudioError(f"Expected exactly one 4:5 image, got {len(imgs)}")
        put(f"output/images/{content_id}.jpg", imgs[0][1])
    elif kind == "carousel":
        slides = sorted([(a["index"], d) for a, d in assets if a["type"] == "carousel_slide"])
        if len(slides) < 3 or [i for i, _ in slides] != list(range(1, len(slides) + 1)):
            raise StudioError("Carousel slides are incomplete")
        for i, d in slides:
            put(f"output/carousels/{content_id}/slide-{i}.jpg", d)
    elif kind == "reel":
        vids = [d for a, d in assets if a["type"] == "reel"]
        if len(vids) != 1:
            raise StudioError(f"Expected exactly one reel, got {len(vids)}")
        put(f"output/reels/{content_id}.mp4", vids[0])
    else:
        raise StudioError(f"Unknown content kind {kind}")
    return written


def qc_summary(result: dict, content_id: str) -> str:
    for q in result.get("qc", []):
        if q.get("content_id", "").split(" ")[0] == content_id:
            return f"studio: passed (errors {q['errors']}, warnings {q['warnings']}, retries {q['retries']})"
    return "studio: passed"


def render(package: dict, kind: str, content_id: str, root: Path, timeout_s: int = 1800, sleep=time.sleep) -> dict:
    """Whole round trip. Raises StudioRejected / StudioNotPublishable / StudioError; on success the files are installed."""
    sid, ver = package["story_id"], package["version"]
    started = dispatch(package)
    run_id = find_run(sid, ver, started, sleep=sleep)
    conclusion = wait_for_completion(run_id, timeout_s, sleep=sleep)
    blob = download_artifact(run_id, artifact_name(sid, ver))
    if not blob:
        raise StudioError(f"The studio run finished ({conclusion}) without delivering files; see https://github.com/{STUDIO_REPO}/actions/runs/{run_id}")
    result = verify_delivery(unpack(blob), sid, ver)
    install(result, kind, content_id, root)
    return result
