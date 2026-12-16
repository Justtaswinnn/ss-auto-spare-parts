"""Private GitHub Gist cloud synchronization for SS AUTO SPARE PARTS."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from app.database import DatabaseManager
from app.updater import _get_ssl_context

SYNC_GIST_FILENAME = "ss_auto_parts_sync.json"
SYNC_GIST_DESCRIPTION = "SS AUTO SPARE PARTS - Private Store Cloud Sync"
GITHUB_GISTS_API = "https://api.github.com/gists"


@dataclass
class SyncGistSummary:
    """Metadata describing a private store sync Gist."""

    gist_id: str
    description: str
    public: bool
    updated_at: str
    html_url: str = ""


@dataclass
class SyncOutcome:
    """Result summary after a pull/merge/push cloud sync cycle."""

    gist_id: str
    status_text: str
    pushed: bool
    pulled_changes: bool
    stats: dict[str, Any]
    synced_at: str
    remote_updated_at: str
    summary_line: str


def _build_headers(
    token: str,
    accept: str = "application/vnd.github+json",
    extra_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    clean_token = (token or "").strip()
    if not clean_token:
        raise ValueError("Please enter your GitHub Token first (needs 'gist' permission).")
    headers = {
        "User-Agent": "SS-Auto-Spare-Parts-Sync/1.0",
        "Accept": accept,
        "Authorization": f"Bearer {clean_token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if extra_headers:
        headers.update(extra_headers)
    return headers


def _github_request_meta(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    timeout: float = 25.0,
) -> tuple[Any, dict[str, str], int]:
    headers = _build_headers(token, extra_headers=extra_headers)
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp:
            raw = resp.read().decode("utf-8")
            raw_hdrs = getattr(resp, "headers", None)
            resp_headers = (
                {str(k).lower(): str(v) for k, v in raw_hdrs.items()}
                if raw_hdrs is not None
                else {}
            )
            return (json.loads(raw) if raw.strip() else {}), resp_headers, 200
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, {}, 304
        if exc.code == 401:
            raise ValueError(
                "GitHub rejected the token (401 Unauthorized). Check that your token is valid and not expired."
            ) from exc
        if exc.code == 403:
            raise ValueError(
                "GitHub denied access (403 Forbidden). Make sure your token includes 'Gists' permission."
            ) from exc
        if exc.code == 404:
            raise ValueError(
                "Sync Gist not found (404). Verify the Sync Gist ID and make sure both PCs use the same GitHub account token."
            ) from exc
        raise ValueError(f"GitHub Sync API error (HTTP {exc.code}): {exc.reason}") from exc


def _github_request(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 25.0,
) -> Any:
    data, _, _ = _github_request_meta(url, token=token, method=method, payload=payload, timeout=timeout)
    return data


_ALLOWED_RAW_HOSTS = frozenset(
    {"gist.githubusercontent.com", "raw.githubusercontent.com", "api.github.com"}
)


def _fetch_raw_url(raw_url: str, token: str, timeout: float = 30.0) -> str:
    parsed = urllib.parse.urlparse(raw_url or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _ALLOWED_RAW_HOSTS:
        raise ValueError("Blocked unsafe remote Gist raw_url host.")
    req = urllib.request.Request(raw_url, headers=_build_headers(token, accept="text/plain"), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise ValueError(
                "GitHub rejected the token (401 Unauthorized). Check that your token is valid and not expired."
            ) from exc
        if exc.code == 403:
            raise ValueError(
                "GitHub denied access (403 Forbidden). Make sure your token includes 'Gists' permission."
            ) from exc
        if exc.code == 404:
            raise ValueError(
                "Sync Gist raw payload not found (404)."
            ) from exc
        raise ValueError(f"GitHub Sync download error (HTTP {exc.code}): {exc.reason}") from exc


_COLLISION_INV_RE = re.compile(r"^(SS-\d{8}-\d+)-[A-Za-z0-9]{1,8}$")


def _convergence_digest(snapshot: dict[str, Any]) -> str:
    """Compute a convergence digest ignoring local-only invoice collision suffix tags."""
    normalized = dict(snapshot)
    norm_invs: list[dict[str, Any]] = []
    for inv in snapshot.get("invoices") or []:
        inv_copy = dict(inv)
        inv_no = str(inv_copy.get("invoice_number") or "")
        m = _COLLISION_INV_RE.match(inv_no)
        if m:
            inv_copy["invoice_number"] = m.group(1)
        norm_invs.append(inv_copy)
    normalized["invoices"] = norm_invs
    return snapshot_digest(normalized)


def snapshot_digest(snapshot: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest of meaningful synced store data."""
    parts = sorted(
        (snapshot.get("parts") or []),
        key=lambda item: str(item.get("sync_uuid") or ""),
    )
    movements = sorted(
        (snapshot.get("stock_movements") or []),
        key=lambda item: str(item.get("sync_uuid") or ""),
    )
    invoices = []
    for inv in sorted((snapshot.get("invoices") or []), key=lambda item: str(item.get("sync_uuid") or "")):
        inv_copy = dict(inv)
        inv_copy["items"] = sorted(
            (inv.get("items") or []),
            key=lambda line: (
                str(line.get("part_sync_uuid") or ""),
                str(line.get("barcode") or ""),
                str(line.get("part_name") or ""),
                int(line.get("quantity") or 0),
                float(line.get("line_total") or 0.0),
            ),
        )
        invoices.append(inv_copy)
    resets = sorted(
        (snapshot.get("profit_resets") or []),
        key=lambda item: str(item.get("sync_uuid") or ""),
    )
    tombstones = sorted(
        (snapshot.get("tombstones") or []),
        key=lambda item: (str(item.get("entity_type") or ""), str(item.get("sync_uuid") or "")),
    )

    canonical = {
        "schema_version": int(snapshot.get("schema_version") or 1),
        "parts": parts,
        "stock_movements": movements,
        "invoices": invoices,
        "profit_resets": resets,
        "profit_reset_state": snapshot.get("profit_reset_state") or {},
        "tombstones": tombstones,
        "store_settings": snapshot.get("store_settings") or {},
        "store_settings_updated_at": snapshot.get("store_settings_updated_at") or "",
        "synced_settings": snapshot.get("synced_settings") or {},
        "synced_settings_timestamps": snapshot.get("synced_settings_timestamps") or {},
    }
    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def list_sync_gists(token: str, timeout: float = 25.0) -> list[SyncGistSummary]:
    """List Private GitHub Gists on the account containing ss_auto_parts_sync.json."""
    gists = _github_request(f"{GITHUB_GISTS_API}?per_page=100", token=token, method="GET", timeout=timeout)
    matches: list[SyncGistSummary] = []
    for gist in gists if isinstance(gists, list) else []:
        files = gist.get("files") or {}
        if gist.get("public", True):
            continue
        if SYNC_GIST_FILENAME not in files:
            continue
        matches.append(
            SyncGistSummary(
                gist_id=str(gist.get("id") or ""),
                description=str(gist.get("description") or ""),
                public=bool(gist.get("public", False)),
                updated_at=str(gist.get("updated_at") or ""),
                html_url=str(gist.get("html_url") or ""),
            )
        )
    matches.sort(key=lambda g: g.updated_at, reverse=True)
    return matches


def create_private_sync_gist(
    token: str,
    snapshot: dict[str, Any],
    store_name: str = "",
    timeout: float = 30.0,
) -> SyncGistSummary:
    """Create a brand-new Private (Secret) GitHub Gist initialized with the store snapshot."""
    desc = f"{store_name.strip()} - Cloud Sync (Private)" if store_name.strip() else SYNC_GIST_DESCRIPTION
    content = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    payload = {
        "description": desc,
        "public": False,
        "files": {
            SYNC_GIST_FILENAME: {
                "content": content,
            }
        },
    }
    created = _github_request(GITHUB_GISTS_API, token=token, method="POST", payload=payload, timeout=timeout)
    gist_id = str(created.get("id") or "").strip()
    if not gist_id:
        raise ValueError("GitHub did not return a valid Sync Gist ID.")
    return SyncGistSummary(
        gist_id=gist_id,
        description=str(created.get("description") or desc),
        public=bool(created.get("public", False)),
        updated_at=str(created.get("updated_at") or ""),
        html_url=str(created.get("html_url") or ""),
    )


def _normalize_gist_id(gist_id_or_url: str) -> str:
    """Extract a GitHub Gist ID from either a raw ID or a full gist.github.com URL."""
    raw = (gist_id_or_url or "").strip().rstrip("/")
    if not raw:
        return ""
    if "/" in raw:
        return raw.split("/")[-1].strip()
    return raw


def fetch_gist_snapshot_conditional(
    token: str,
    gist_id: str,
    if_none_match: str = "",
    timeout: float = 30.0,
    allow_public: bool = True,
) -> tuple[dict[str, Any] | None, str, bool, str, bool]:
    """
    Download ss_auto_parts_sync.json with optional HTTP ETag conditional check.

    Returns (snapshot, updated_at, is_public, etag, not_modified).
    """
    clean_id = _normalize_gist_id(gist_id)
    if not clean_id:
        raise ValueError("Sync Gist ID is required.")
    extra = {"If-None-Match": if_none_match.strip()} if if_none_match.strip() else None
    gist, resp_headers, status_code = _github_request_meta(
        f"{GITHUB_GISTS_API}/{clean_id}",
        token=token,
        method="GET",
        extra_headers=extra,
        timeout=timeout,
    )
    if status_code == 304:
        return None, "", False, if_none_match.strip(), True

    is_public = bool(gist.get("public", False))
    if not allow_public and is_public:
        raise ValueError(
            "Security check blocked sync because that Gist is Public. "
            "Use a Secret (Private) Gist so parts, costs, and sales stay private."
        )

    files = gist.get("files") or {}
    file_obj = files.get(SYNC_GIST_FILENAME)
    if not isinstance(file_obj, dict):
        raise ValueError(
            f"Gist '{clean_id}' does not contain '{SYNC_GIST_FILENAME}'. Check the Sync Gist ID."
        )

    raw_text = str(file_obj.get("content") or "")
    if file_obj.get("truncated") and file_obj.get("raw_url"):
        raw_text = _fetch_raw_url(str(file_obj["raw_url"]), token=token, timeout=timeout)

    if not raw_text.strip():
        raise ValueError("Remote sync file is empty.")
    try:
        snapshot = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Remote sync data is not valid JSON: {exc}") from exc
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("parts"), list):
        raise ValueError("Remote sync JSON is missing expected store data fields.")
    return (
        snapshot,
        str(gist.get("updated_at") or ""),
        bool(gist.get("public", False)),
        resp_headers.get("etag", ""),
        False,
    )


def fetch_gist_snapshot(
    token: str,
    gist_id: str,
    timeout: float = 30.0,
) -> tuple[dict[str, Any], str, bool]:
    """Download and parse ss_auto_parts_sync.json from a GitHub Gist."""
    snapshot, updated_at, is_public, _, _ = fetch_gist_snapshot_conditional(
        token=token,
        gist_id=gist_id,
        timeout=timeout,
    )
    assert snapshot is not None
    return snapshot, updated_at, is_public


def _push_gist_with_etag(
    token: str,
    gist_id: str,
    snapshot: dict[str, Any],
    timeout: float = 35.0,
) -> tuple[str, str]:
    """Upload the merged snapshot and return (updated_at, new_etag)."""
    clean_id = _normalize_gist_id(gist_id)
    if not clean_id:
        raise ValueError("Sync Gist ID is required.")
    payload = {
        "files": {
            SYNC_GIST_FILENAME: {
                "content": json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
            }
        }
    }
    updated, resp_headers, _ = _github_request_meta(
        f"{GITHUB_GISTS_API}/{clean_id}",
        token=token,
        method="PATCH",
        payload=payload,
        timeout=timeout,
    )
    return str(updated.get("updated_at") or ""), resp_headers.get("etag", "")


def push_gist_snapshot(
    token: str,
    gist_id: str,
    snapshot: dict[str, Any],
    timeout: float = 35.0,
) -> str:
    """Upload the merged snapshot to the Private GitHub Gist and return new updated_at."""
    updated_at, _ = _push_gist_with_etag(token, gist_id, snapshot, timeout=timeout)
    return updated_at


def _empty_sync_stats() -> dict[str, Any]:
    return {
        "parts_added": 0,
        "parts_updated": 0,
        "parts_deleted": 0,
        "invoices_added": 0,
        "invoices_deleted": 0,
        "movements_added": 0,
        "resets_added": 0,
        "settings_updated": 0,
        "profit_state_updated": False,
        "changed": False,
    }


def _format_sync_summary(stats: dict[str, Any], pushed: bool, created: bool = False) -> str:
    if created:
        return "Created Private Cloud Sync & uploaded local store data"
    fragments: list[str] = []
    if stats.get("parts_added"):
        fragments.append(f"+{stats['parts_added']} parts")
    if stats.get("parts_updated"):
        fragments.append(f"{stats['parts_updated']} parts updated")
    if stats.get("parts_deleted"):
        fragments.append(f"-{stats['parts_deleted']} parts removed")
    if stats.get("invoices_added"):
        fragments.append(f"+{stats['invoices_added']} invoices")
    if stats.get("invoices_deleted"):
        fragments.append(f"-{stats['invoices_deleted']} invoices removed")
    if stats.get("resets_added") or stats.get("profit_state_updated"):
        fragments.append("profit reset")
    if stats.get("settings_updated"):
        fragments.append(f"{stats['settings_updated']} setting(s)")
    if not fragments and pushed:
        return "Uploaded local updates to Cloud Sync"
    if not fragments:
        return "Up to date"
    detail = ", ".join(fragments)
    return f"Pulled {detail}" + (" & pushed local changes" if pushed else "")


def sync_database_with_gist(
    db: DatabaseManager,
    token: str,
    gist_id: str = "",
    create_if_missing: bool = False,
    timeout: float = 30.0,
    force_new: bool = False,
) -> SyncOutcome:
    """
    Synchronize this PC's store database with a Private GitHub Gist.

    Workflow:
      1. If no gist_id is configured, search private gists on this token (or create one if requested).
      2. Pull the remote snapshot and refuse public gists to protect store pricing & sales data.
      3. Smart-merge remote changes into SQLite atomically (taking a safety backup before overwrites/deletes).
      4. Push the merged snapshot back only if local holds newer or additional changes.
    """
    clean_token = (token or "").strip()
    clean_id = _normalize_gist_id(gist_id)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    epoch_before = getattr(db, "write_epoch", None)
    local_before = db.export_sync_snapshot()
    before_digest = snapshot_digest(local_before)
    if not clean_id:
        existing = [] if (force_new and create_if_missing) else list_sync_gists(clean_token, timeout=timeout)
        if existing:
            clean_id = existing[0].gist_id
            db.update_settings({"sync_gist_id": clean_id})
        elif create_if_missing:
            summary = create_private_sync_gist(
                clean_token,
                local_before,
                store_name=db.get_setting("store_name", ""),
                timeout=timeout,
            )
            msg = _format_sync_summary({}, pushed=True, created=True)
            db.update_settings(
                {
                    "sync_gist_id": summary.gist_id,
                    "sync_last_at": now_str,
                    "sync_last_status": msg,
                    "sync_last_etag": "",
                    "sync_last_digest": before_digest,
                }
            )
            return SyncOutcome(
                gist_id=summary.gist_id,
                status_text=msg,
                pushed=True,
                pulled_changes=False,
                stats=_empty_sync_stats(),
                synced_at=now_str,
                remote_updated_at=summary.updated_at,
                summary_line=msg,
            )
        else:
            raise ValueError(
                "No Private Sync Gist found on this GitHub account yet. "
                "On your main Store PC, click 'Create & Upload Private Sync' first."
            )

    cached_etag = db.get_setting("sync_last_etag", "").strip()
    cached_digest = db.get_setting("sync_last_digest", "").strip()
    use_etag = cached_etag if (cached_etag and cached_digest == before_digest) else ""

    remote_snap, remote_updated_at, is_public, remote_etag, not_modified = fetch_gist_snapshot_conditional(
        clean_token,
        clean_id,
        if_none_match=use_etag,
        timeout=timeout,
        allow_public=False,
    )
    if not_modified:
        # Check whether local DB changed concurrently while the GET was in flight (TOCTOU guard)
        epoch_now = getattr(db, "write_epoch", None)
        unchanged_locally = (
            epoch_before is not None and epoch_now == epoch_before
        )
        if not unchanged_locally:
            unchanged_locally = (
                snapshot_digest(db.export_sync_snapshot()) == before_digest
            )
        if unchanged_locally:
            msg = "Up to date"
            if db.get_setting("sync_last_status", "") != msg or db.get_setting("sync_gist_id", "") != clean_id:
                db.update_settings(
                    {
                        "sync_gist_id": clean_id,
                        "sync_last_at": now_str,
                        "sync_last_status": msg,
                    }
                )
            return SyncOutcome(
                gist_id=clean_id,
                status_text=msg,
                pushed=False,
                pulled_changes=False,
                stats=_empty_sync_stats(),
                synced_at=now_str,
                remote_updated_at="",
                summary_line=msg,
            )
        # Local edits occurred during 304 check; fetch remote snapshot unconditionally so merge/push isn't skipped
        remote_snap, remote_updated_at, is_public, remote_etag, _ = fetch_gist_snapshot_conditional(
            clean_token,
            clean_id,
            if_none_match="",
            timeout=timeout,
            allow_public=False,
        )
        local_before = db.export_sync_snapshot()
        before_digest = snapshot_digest(local_before)

    assert remote_snap is not None
    if is_public:
        raise ValueError(
            "Security check blocked sync because that Gist is Public. "
            "Use a Secret (Private) Gist so parts, costs, and sales stay private."
        )

    remote_digest = snapshot_digest(remote_snap)

    if before_digest == remote_digest:
        epoch_after_get = getattr(db, "write_epoch", None)
        still_clean = (
            epoch_before is not None and epoch_after_get == epoch_before
        )
        if not still_clean:
            still_clean = (
                snapshot_digest(db.export_sync_snapshot()) == before_digest
            )
        if still_clean:
            msg = "Up to date"
            settings_update = {
                "sync_gist_id": clean_id,
                "sync_last_at": now_str,
                "sync_last_status": msg,
                "sync_last_digest": before_digest,
            }
            if remote_etag:
                settings_update["sync_last_etag"] = remote_etag
            if (
                db.get_setting("sync_last_status", "") != msg
                or db.get_setting("sync_last_etag", "") != remote_etag
                or db.get_setting("sync_last_digest", "") != before_digest
            ):
                db.update_settings(settings_update)
            return SyncOutcome(
                gist_id=clean_id,
                status_text=msg,
                pushed=False,
                pulled_changes=False,
                stats=_empty_sync_stats(),
                synced_at=now_str,
                remote_updated_at=remote_updated_at,
                summary_line=msg,
            )

    stats = db.merge_sync_snapshot(remote_snap, create_backup=True)
    local_after = db.export_sync_snapshot()
    after_digest = snapshot_digest(local_after)

    pushed = False
    final_etag = remote_etag
    if _convergence_digest(local_after) != _convergence_digest(remote_snap):
        remote_updated_at, pushed_etag = _push_gist_with_etag(
            clean_token,
            clean_id,
            local_after,
            timeout=timeout,
        )
        pushed = True
        if pushed_etag:
            final_etag = pushed_etag

    msg = _format_sync_summary(stats, pushed=pushed)
    db.update_settings(
        {
            "sync_gist_id": clean_id,
            "sync_last_at": now_str,
            "sync_last_status": msg,
            "sync_last_etag": final_etag,
            "sync_last_digest": after_digest,
        }
    )
    return SyncOutcome(
        gist_id=clean_id,
        status_text=msg,
        pushed=pushed,
        pulled_changes=bool(stats.get("changed")),
        stats=stats,
        synced_at=now_str,
        remote_updated_at=remote_updated_at,
        summary_line=msg,
    )
