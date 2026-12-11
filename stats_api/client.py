"""File-locked, stdlib-only client for Marv's official ZeroSpace Stats API.

Security & concurrency guarantees:
- Reads/writes tokens ONLY at the path set in ZEROSPACE_STATS_TOKEN_FILE (default /tmp/zs_stats_token.json).
  (overrideable via ZEROSPACE_STATS_TOKEN_FILE for isolated testing).
- Uses an OS-level exclusive lockfile (msvcrt on Windows, fcntl on POSIX) around
  every token read/refresh/write cycle so concurrent processes never race the
  rotating RefreshToken.
- Writes updated tokens atomically via a sibling temp file + os.replace().
- NEVER prints, logs, or embeds AccessToken or RefreshToken in exceptions or CLI output.
- Never forwards the Authorization Bearer header across redirects to storage buckets.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator

API_BASE = "https://stats.playzerospace.com/stats/v1"
USER_AGENT = "ArrivalOfTheReplays-bot/1.0"
DEFAULT_TOKEN_PATH = Path("/tmp/zs_stats_token.json")
TOKEN_PATH = Path(os.environ.get("ZEROSPACE_STATS_TOKEN_FILE", str(DEFAULT_TOKEN_PATH)))

# AccessToken lasts 15 minutes (900s); proactively refresh once age > 12 minutes (720s).
REFRESH_AFTER_SECONDS = 12 * 60
LOCK_TIMEOUT_SECONDS = 30.0
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class StatsAPIError(RuntimeError):
    """Error raised when a ZeroSpace Stats API call fails."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        headers: dict[str, str] | None = None,
        body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.headers = headers or {}
        self.body = body


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevents urllib from auto-following 3xx redirects (so Bearer headers never leak)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _token_file_path(token_path: Path | str | None = None) -> Path:
    if token_path is not None:
        return Path(token_path)
    return Path(os.environ.get("ZEROSPACE_STATS_TOKEN_FILE", str(DEFAULT_TOKEN_PATH)))


@contextlib.contextmanager
def _acquire_lock(lock_path: Path, timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Acquire an exclusive OS file lock on lock_path with timeout."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    deadline = time.monotonic() + timeout
    locked = False
    try:
        # Ensure the lock file has at least 1 byte so msvcrt.locking locks byte 0 reliably.
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"0")
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out after {timeout:.1f}s waiting for token lockfile {lock_path.name}"
                    )
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _read_token_store_unlocked(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(
            f"ZeroSpace Stats API token file not found at {path}. "
            "Complete device login first."
        )
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("Token store JSON must be an object.")
    return data


def _write_token_store_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".zs_tok_", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def _headers_to_dict(hdrs: Any) -> dict[str, str]:
    if hdrs is None:
        return {}
    out: dict[str, str] = {}
    for k, v in hdrs.items():
        if k in out:
            out[k] = f"{out[k]}, {v}"
        else:
            out[k] = v
    return out


def _refresh_tokens_network(refresh_token: str, timeout: int = 20) -> dict[str, Any]:
    url = f"{API_BASE}/auth/token"
    body_bytes = json.dumps({"RefreshToken": refresh_token}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body_bytes,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if resp.status != 200:
                raise StatsAPIError(
                    f"Token refresh returned unexpected HTTP {resp.status}",
                    status=resp.status,
                    headers=_headers_to_dict(resp.headers),
                )
            parsed = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_headers = _headers_to_dict(exc.headers)
        # Do not expose any token string in error text.
        raise StatsAPIError(
            f"Token refresh failed with HTTP {exc.code}",
            status=exc.code,
            headers=err_headers,
        ) from None
    except urllib.error.URLError as exc:
        raise StatsAPIError(f"Token refresh network error: {exc.reason}") from None

    if not isinstance(parsed, dict) or not parsed.get("AccessToken"):
        raise StatsAPIError("Token refresh response did not contain AccessToken.")
    return parsed


def get_access_token(
    *,
    force_refresh: bool = False,
    stale_token: str | None = None,
    max_age_seconds: int = REFRESH_AFTER_SECONDS,
    token_path: Path | str | None = None,
) -> str:
    """Return a valid AccessToken, refreshing and rotating RefreshToken atomically if needed.

    Args:
        force_refresh: Refresh even if age <= max_age_seconds (e.g., after an HTTP 401).
        stale_token: If provided with force_refresh=True and the token on disk has already
            been rotated by another process, returns the newly stored AccessToken without
            making a duplicate refresh request.
        max_age_seconds: Proactive refresh threshold in seconds (default 720s = 12 min).
        token_path: Optional override path for the token store JSON.
    """
    path = _token_file_path(token_path)
    lock_path = Path(str(path) + ".lock")
    with _acquire_lock(lock_path):
        store = _read_token_store_unlocked(path)
        current_access = store.get("AccessToken")
        current_refresh = store.get("RefreshToken")
        saved_at = store.get("saved_at_unix")
        now = time.time()
        age = (now - float(saved_at)) if saved_at is not None else float("inf")

        if not force_refresh and current_access and age <= max_age_seconds:
            return str(current_access)

        if (
            force_refresh
            and stale_token is not None
            and current_access
            and str(current_access) != stale_token
            and age <= max_age_seconds
        ):
            # Another process already refreshed while we waited for the lock.
            return str(current_access)

        if not current_refresh:
            raise StatsAPIError(
                "No RefreshToken available in token store; re-run Steam device login."
            )

        refreshed = _refresh_tokens_network(str(current_refresh))
        new_access = str(refreshed["AccessToken"])
        new_refresh = str(refreshed.get("RefreshToken") or current_refresh)
        extra_keys = sorted(
            k for k in refreshed.keys() if k not in ("AccessToken", "RefreshToken")
        )
        updated_store: dict[str, Any] = {
            "AccessToken": new_access,
            "RefreshToken": new_refresh,
            "saved_at_unix": int(time.time()),
            "extra_keys": extra_keys,
        }
        if "ExpiresIn" in refreshed:
            updated_store["ExpiresIn"] = refreshed["ExpiresIn"]
        _write_token_store_atomic(path, updated_store)
        return new_access


def get_token_metadata(token_path: Path | str | None = None) -> dict[str, Any]:
    """Return safe, non-secret metadata about the stored token file."""
    path = _token_file_path(token_path)
    lock_path = Path(str(path) + ".lock")
    with _acquire_lock(lock_path):
        store = _read_token_store_unlocked(path)
    saved_at = store.get("saved_at_unix")
    age = round(time.time() - float(saved_at), 1) if saved_at is not None else None
    return {
        "token_file_exists": True,
        "has_access_token": bool(store.get("AccessToken")),
        "has_refresh_token": bool(store.get("RefreshToken")),
        "saved_at_unix": saved_at,
        "age_seconds": age,
        "needs_proactive_refresh": (age is None or age > REFRESH_AFTER_SECONDS),
        "extra_keys": store.get("extra_keys", []),
    }


def _request_json(
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    return_headers: bool = False,
    timeout: int = 30,
    token_path: Path | str | None = None,
) -> Any:
    if not path.startswith("/"):
        path = "/" + path
    url = f"{API_BASE}{path}"
    data_bytes = json.dumps(body).encode("utf-8") if body is not None else None

    for attempt in range(2):
        token = get_access_token(
            force_refresh=(attempt == 1),
            stale_token=(prev_token if attempt == 1 else None),  # type: ignore[name-defined]
            token_path=token_path,
        )
        prev_token = token
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if data_bytes is not None:
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data_bytes, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                resp_headers = _headers_to_dict(resp.headers)
                parsed = json.loads(raw.decode("utf-8")) if raw else {}
                if return_headers:
                    return parsed, resp_headers, resp.status
                return parsed
        except urllib.error.HTTPError as exc:
            err_headers = _headers_to_dict(exc.headers)
            err_body = ""
            with contextlib.suppress(Exception):
                err_body = exc.read().decode("utf-8", errors="replace").strip()
            if exc.code == 401 and attempt == 0:
                continue
            raise StatsAPIError(
                f"{method} {path} failed with HTTP {exc.code}: {err_body[:300]}",
                status=exc.code,
                headers=err_headers,
                body=err_body,
            ) from None
        except urllib.error.URLError as exc:
            raise StatsAPIError(f"{method} {path} network error: {exc.reason}") from None

    raise StatsAPIError(f"{method} {path} failed after token refresh retry.")


def get_catalog(
    *,
    return_headers: bool = False,
    timeout: int = 30,
    token_path: Path | str | None = None,
) -> Any:
    """Fetch GET /catalog (tables, columns, and snapshot parts)."""
    return _request_json(
        "GET",
        "/catalog",
        return_headers=return_headers,
        timeout=timeout,
        token_path=token_path,
    )


def get_manifest(
    *,
    return_headers: bool = False,
    timeout: int = 30,
    token_path: Path | str | None = None,
) -> Any:
    """Fetch GET /snapshots/latest/manifest (current Parquet dataset manifest)."""
    return _request_json(
        "GET",
        "/snapshots/latest/manifest",
        return_headers=return_headers,
        timeout=timeout,
        token_path=token_path,
    )


def run_query(
    sql: str,
    params: list[Any] | tuple[Any, ...] | None = None,
    *,
    return_headers: bool = False,
    timeout: int = 30,
    token_path: Path | str | None = None,
) -> Any:
    """Run a single SELECT query via POST /query.

    Hosted limits: 1 SELECT, <= 1,000 rows, <= 1 MiB response, <= 15s runtime (HTTP 408).
    """
    payload = {"SQL": sql, "Params": list(params) if params is not None else []}
    return _request_json(
        "POST",
        "/query",
        body=payload,
        return_headers=return_headers,
        timeout=timeout,
        token_path=token_path,
    )


def _normalize_part_sha_and_path(sha256_or_path: str) -> tuple[str | None, str]:
    s = sha256_or_path.strip()
    if SHA256_RE.match(s):
        sha = s.lower()
        return sha, f"/files/{sha}"
    if s.startswith("https://") or s.startswith("http://"):
        parsed = urllib.parse.urlparse(s)
        s = parsed.path
    if s.startswith("/stats/v1/"):
        s = s[len("/stats/v1") :]
    if not s.startswith("/files/"):
        raise ValueError(
            f"Expected a 64-hex SHA256 or /files/<sha256> path, got: {sha256_or_path!r}"
        )
    candidate = s.rsplit("/", 1)[-1]
    sha = candidate.lower() if SHA256_RE.match(candidate) else None
    return sha, s


def download_part(
    sha256_or_path: str,
    dest_path: Path | str,
    *,
    verify_sha256: bool = True,
    return_headers: bool = False,
    timeout: int = 60,
    token_path: Path | str | None = None,
) -> Path | dict[str, Any]:
    """Download a Parquet part from GET /files/<sha256> safely and atomically.

    Handles 3xx redirects to presigned object-storage URLs WITHOUT forwarding the
    Bearer token to the storage host. Verifies SHA-256 checksum before moving into place.
    """
    expected_sha, rel_path = _normalize_part_sha_and_path(sha256_or_path)
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"{API_BASE}{rel_path}"

    initial_status: int | None = None
    initial_headers: dict[str, str] = {}
    redirect_info: dict[str, Any] | None = None
    final_status: int | None = None
    final_headers: dict[str, str] = {}

    prev_token: str | None = None
    resp_obj = None
    for attempt in range(2):
        token = get_access_token(
            force_refresh=(attempt == 1),
            stale_token=prev_token if attempt == 1 else None,
            token_path=token_path,
        )
        prev_token = token
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            resp_obj = _NO_REDIRECT_OPENER.open(req, timeout=timeout)
            initial_status = resp_obj.status
            initial_headers = _headers_to_dict(resp_obj.headers)
            break
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                initial_status = exc.code
                initial_headers = _headers_to_dict(exc.headers)
                location = exc.headers.get("Location")
                if not location:
                    raise StatsAPIError(
                        f"GET {rel_path} returned HTTP {exc.code} without Location header",
                        status=exc.code,
                        headers=initial_headers,
                    ) from None
                resolved_url = urllib.parse.urljoin(url, location)
                parsed_redir = urllib.parse.urlparse(resolved_url)
                query_keys = sorted(urllib.parse.parse_qs(parsed_redir.query).keys())
                redirect_info = {
                    "scheme": parsed_redir.scheme,
                    "host": parsed_redir.netloc,
                    "path_prefix": "/".join(parsed_redir.path.split("/")[:3]),
                    "query_param_names": query_keys,
                }
                # Fetch presigned URL WITHOUT Authorization header.
                redir_req = urllib.request.Request(
                    resolved_url,
                    method="GET",
                    headers={"User-Agent": USER_AGENT},
                )
                try:
                    resp_obj = urllib.request.urlopen(redir_req, timeout=timeout)
                except urllib.error.HTTPError as redir_exc:
                    raise StatsAPIError(
                        f"Presigned download for {rel_path} failed with HTTP {redir_exc.code}",
                        status=redir_exc.code,
                        headers=_headers_to_dict(redir_exc.headers),
                    ) from None
                except urllib.error.URLError as redir_exc:
                    raise StatsAPIError(
                        f"Presigned download network error: {redir_exc.reason}"
                    ) from None
                break
            if exc.code == 401 and attempt == 0:
                continue
            err_body = ""
            with contextlib.suppress(Exception):
                err_body = exc.read().decode("utf-8", errors="replace").strip()
            raise StatsAPIError(
                f"GET {rel_path} failed with HTTP {exc.code}: {err_body[:300]}",
                status=exc.code,
                headers=_headers_to_dict(exc.headers),
                body=err_body,
            ) from None
        except urllib.error.URLError as exc:
            raise StatsAPIError(f"GET {rel_path} network error: {exc.reason}") from None

    assert resp_obj is not None
    final_status = resp_obj.status
    final_headers = _headers_to_dict(resp_obj.headers)

    fd, tmp_name = tempfile.mkstemp(prefix=".zs_part_", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with resp_obj, os.fdopen(fd, "wb") as out:
            while True:
                chunk = resp_obj.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                hasher.update(chunk)
                total_bytes += len(chunk)
        actual_sha = hasher.hexdigest()
        if verify_sha256 and expected_sha and actual_sha != expected_sha:
            raise StatsAPIError(
                f"SHA-256 mismatch for {rel_path}: expected {expected_sha}, got {actual_sha}"
            )
        os.replace(str(tmp_path), str(dest))
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise

    if return_headers:
        # Sanitize Location header so signed query tokens are never written to logs/docs.
        safe_initial_headers = dict(initial_headers)
        for k in list(safe_initial_headers.keys()):
            if k.lower() == "location":
                p = urllib.parse.urlparse(safe_initial_headers[k])
                q_keys = sorted(urllib.parse.parse_qs(p.query).keys())
                safe_initial_headers[k] = (
                    f"{p.scheme}://{p.netloc}{p.path}?<redacted_presigned_params:{','.join(q_keys)}>"
                    if p.query
                    else f"{p.scheme}://{p.netloc}{p.path}"
                )
        return {
            "dest_path": str(dest),
            "bytes": total_bytes,
            "sha256": actual_sha,
            "sha256_verified": bool(verify_sha256 and expected_sha),
            "initial_status": initial_status,
            "initial_headers": safe_initial_headers,
            "redirect": redirect_info,
            "final_status": final_status,
            "final_headers": final_headers,
        }
    return dest


def _print_table(columns: list[dict[str, Any]], rows: list[list[Any]], limit: int = 50) -> None:
    names = [str(c.get("Name", "")) for c in columns]
    shown = rows[:limit]
    widths = [len(n) for n in names]
    str_rows: list[list[str]] = []
    for r in shown:
        sr = ["NULL" if v is None else str(v) for v in r]
        str_rows.append(sr)
        for i, val in enumerate(sr):
            if i < len(widths):
                widths[i] = min(60, max(widths[i], len(val)))
    header = " | ".join(n.ljust(widths[i]) for i, n in enumerate(names))
    sep = "-+-".join("-" * widths[i] for i in range(len(names)))
    print(header)
    print(sep)
    for sr in str_rows:
        print(" | ".join(sr[i][:60].ljust(widths[i]) for i in range(len(names))))
    if len(rows) > limit:
        print(f"... ({len(rows) - limit} more rows omitted; pass --json for all)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="client.py",
        description="ZeroSpace Stats API client (file-locked rotating token manager).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show non-secret token store metadata.")

    p_cat = sub.add_parser("catalog", help="Fetch GET /catalog.")
    p_cat.add_argument("--json", action="store_true", help="Output raw JSON.")
    p_cat.add_argument("--headers", action="store_true", help="Include HTTP headers.")

    p_man = sub.add_parser("manifest", help="Fetch GET /snapshots/latest/manifest.")
    p_man.add_argument("--json", action="store_true", help="Output raw JSON.")
    p_man.add_argument("--headers", action="store_true", help="Include HTTP headers.")

    p_q = sub.add_parser("query", help="Run a SELECT query via POST /query.")
    p_q.add_argument("sql", help="SQL SELECT statement.")
    p_q.add_argument("--param", action="append", default=[], help="Positional ? parameter.")
    p_q.add_argument("--json", action="store_true", help="Output raw JSON.")
    p_q.add_argument("--headers", action="store_true", help="Include HTTP headers.")

    p_dl = sub.add_parser("download", help="Download a Parquet part by SHA256 or path.")
    p_dl.add_argument("part", help="64-hex SHA256 or /files/<sha256> path.")
    p_dl.add_argument("dest", help="Destination file path.")
    p_dl.add_argument("--headers", action="store_true", help="Print sanitized HTTP headers.")

    args = parser.parse_args(argv)

    if args.cmd == "status":
        print(json.dumps(get_token_metadata(), indent=2))
        return 0

    if args.cmd in ("catalog", "manifest"):
        fn = get_catalog if args.cmd == "catalog" else get_manifest
        if args.headers:
            data, hdrs, status = fn(return_headers=True)
            print(json.dumps({"status": status, "headers": hdrs}, indent=2))
        else:
            data = fn()
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            tables = data.get("Tables", [])
            parts = sum(len(t.get("Parts", [])) for t in tables)
            total_b = sum(int(p["Bytes"]) for t in tables for p in t.get("Parts", []))
            print(
                f"Version={data.get('Version')} WindowUnix={data.get('WindowUnix')} "
                f"Tables={len(tables)} Parts={parts} Size={total_b / (1024 * 1024):.2f} MiB"
            )
        return 0

    if args.cmd == "query":
        if args.headers:
            res, hdrs, status = run_query(args.sql, args.param, return_headers=True)
            print(json.dumps({"status": status, "headers": hdrs}, indent=2))
        else:
            res = run_query(args.sql, args.param)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            cols = res.get("Columns", [])
            rows = res.get("Rows", [])
            _print_table(cols, rows)
            print(f"Rows: {len(rows)} | Truncated: {res.get('Truncated')}")
        return 0

    if args.cmd == "download":
        res = download_part(args.part, args.dest, return_headers=args.headers)
        if args.headers:
            print(json.dumps(res, indent=2))
        else:
            print(f"Downloaded to {res}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
