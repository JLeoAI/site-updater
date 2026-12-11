"""Automated privacy & secret linter for ZeroSpace Stats API workspace and outputs.

Checks target directories/files (default: stats_api/) for:
  1. Zero leaked tokens / secrets:
     - JWTs (eyJ...)
     - Literal AccessToken / RefreshToken / Authorization Bearer token values
     - S3 presigned query signatures (X-Amz-Signature, X-Amz-Security-Token, X-Amz-Credential)
  2. Zero raw 64-char `player_key` leaks in public JSON / HTML outputs.
  3. Zero cross-matching of anonymous `player_key` with public player usernames/handles
     (in JSON objects, CSV headers, or SQL/code joins against public ladder/replay tables).
  4. Optional `--strict-public` mode for external/site publishes: also blocks local
     local Windows user-home paths and raw SteamID64 values.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

DEFAULT_TARGET = Path(__file__).resolve().parent

SKIP_DIRS = frozenset({
    "parquet",
    "__pycache__",
    ".git",
    "node_modules",
    ".mlvenv",
    ".ruff_cache",
})

SKIP_EXTS = frozenset({
    ".parquet",
    ".pyc",
    ".pyo",
    ".db",
    ".db-wal",
    ".db-shm",
    ".sqlite",
    ".sqlite3",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".gz",
    ".zip",
    ".pak",
    ".pdf",
    ".exe",
    ".dll",
})

# Internal manifest/probe cache files that legitimately store manifest SHA-256 hashes or
# offline Round 1 probe snapshots (still ALWAYS scanned for secrets & cross-matching!).
INTERNAL_NON_PUBLIC_RELPATHS = frozenset({
    "cache/zs_api_manifest.json",
    "cache/zs_api_catalog.json",
    "plans/round1_live_probes.json",
})

# JSON keys that legitimately carry 64-char SHA-256 or match_key hashes (never player_key).
SAFE_HEX64_JSON_KEYS = frozenset({
    "snapshot_version",
    "version",
    "sha256",
    "file_sha256",
    "x-stats-snapshot",
    "match_key",
    "sample_match_in_unit_stats",
    "download",
})

PLAYER_KEY_FIELDS = frozenset({
    "player_key",
    "killer_player_key",
    "victim_player_key",
    "decisive_player_key",
    "top_player_key",
})

USERNAME_FIELDS = frozenset({
    "username",
    "player_name",
    "handle",
    "p1_name",
    "p2_name",
    "steam_name",
    "display_name",
    "battletag",
    "ladder_name",
    "nickname",
    "gamertag",
})

HEX64_EXACT_RE = re.compile(r"^[0-9a-fA-F]{64}$")
HEX64_WORD_RE = re.compile(r"\b[0-9a-fA-F]{64}\b")
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}")
AMZ_SIG_RE = re.compile(
    r"X-Amz-(?:Signature=[0-9a-fA-F]{16,}|Security-Token=[A-Za-z0-9%+/=_-]{16,}|Credential=[A-Za-z0-9%/_-]{16,})",
    re.IGNORECASE,
)
TOKEN_ASSIGN_RE = re.compile(
    r"""(?:"AccessToken"|"RefreshToken"|AccessToken|RefreshToken)\s*[:=]\s*["']([A-Za-z0-9._~+/=-]{20,})["']"""
)
BEARER_LITERAL_RE = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{24,}")
LOCAL_USER_PATH_RE = re.compile(r"[A-Za-z]:[/\\]Users[/\\]", re.IGNORECASE)
STEAMID64_RE = re.compile(r"\b7656119[0-9]{10}\b")

# SQL/code anti-pattern: joining anonymous player_key with public named ladder/games tables
CROSS_MATCH_CODE_PATTERNS = [
    re.compile(
        r"player_key.{0,120}(?:p1_name|p2_name|steam_name|ladder\.name|FROM\s+ladder|JOIN\s+ladder|matches\.db)",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"(?:p1_name|p2_name|steam_name|ladder\.name).{0,120}player_key",
        re.IGNORECASE | re.DOTALL,
    ),
]


def _rel_posix(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.name


def _scan_secrets(text: str, rel: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    if JWT_RE.search(text):
        violations.append({"file": rel, "rule": "SECRET_JWT", "detail": "Found JWT token string"})
    if AMZ_SIG_RE.search(text):
        violations.append({
            "file": rel,
            "rule": "SECRET_S3_PRESIGNED",
            "detail": "Found S3 presigned URL signature/credential parameter",
        })
    if TOKEN_ASSIGN_RE.search(text):
        violations.append({
            "file": rel,
            "rule": "SECRET_TOKEN_VALUE",
            "detail": "Found literal AccessToken/RefreshToken value",
        })
    if BEARER_LITERAL_RE.search(text):
        violations.append({
            "file": rel,
            "rule": "SECRET_BEARER_HEADER",
            "detail": "Found literal Authorization Bearer token",
        })
    return violations


def _walk_json(
    obj: Any,
    rel: str,
    *,
    is_public: bool,
    parent_key: str = "",
    path_prefix: str = "$",
    violations: list[dict[str, Any]],
) -> None:
    if isinstance(obj, dict):
        lower_keys = {str(k).lower(): k for k in obj.keys()}

        # Check cross-matching: same JSON object has both player_key AND username/handle
        pk_present = [lower_keys[k] for k in PLAYER_KEY_FIELDS if k in lower_keys]
        un_present = [lower_keys[k] for k in USERNAME_FIELDS if k in lower_keys]
        if pk_present and un_present:
            # Verify at least one player_key field looks non-empty/non-null
            for pk_k in pk_present:
                val = obj.get(pk_k)
                if val is not None and str(val).strip():
                    violations.append({
                        "file": rel,
                        "rule": "PRIVACY_CROSS_MATCH",
                        "detail": (
                            f"Object at {path_prefix} pairs anonymous {pk_k!r} with "
                            f"named field(s) {un_present!r}"
                        ),
                    })
                    break

        for k, v in obj.items():
            kl = str(k).lower()
            child_path = f"{path_prefix}.{k}"
            if is_public:
                if kl in PLAYER_KEY_FIELDS and isinstance(v, str) and HEX64_EXACT_RE.match(v.strip()):
                    violations.append({
                        "file": rel,
                        "rule": "PRIVACY_PLAYER_KEY_LEAK",
                        "detail": f"Raw 64-char {k!r} leaked at {child_path}",
                    })
                elif (
                    kl not in SAFE_HEX64_JSON_KEYS
                    and isinstance(v, str)
                    and HEX64_EXACT_RE.match(v.strip())
                ):
                    violations.append({
                        "file": rel,
                        "rule": "PRIVACY_UNEXPECTED_HEX64",
                        "detail": f"Unexpected 64-char hash under key {k!r} at {child_path}",
                    })
            _walk_json(
                v,
                rel,
                is_public=is_public,
                parent_key=kl,
                path_prefix=child_path,
                violations=violations,
            )
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            if (
                is_public
                and isinstance(item, str)
                and HEX64_EXACT_RE.match(item.strip())
                and parent_key not in SAFE_HEX64_JSON_KEYS
            ):
                violations.append({
                    "file": rel,
                    "rule": "PRIVACY_UNEXPECTED_HEX64",
                    "detail": f"Unexpected 64-char hash in list at {path_prefix}[{idx}]",
                })
            elif isinstance(item, (dict, list)):
                _walk_json(
                    item,
                    rel,
                    is_public=is_public,
                    parent_key=parent_key,
                    path_prefix=f"{path_prefix}[{idx}]",
                    violations=violations,
                )


def _strip_comments_for_code_scan(text: str, suffix: str) -> str:
    """Remove pure comment lines so explanatory doc comments don't trigger false positives."""
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if suffix == ".py" and s.startswith("#"):
            continue
        if suffix == ".sql" and s.startswith("--"):
            continue
        if suffix in (".js", ".ts") and s.startswith("//"):
            continue
        out.append(line)
    return "\n".join(out)


def scan_paths(
    targets: list[Path],
    *,
    strict_public: bool = False,
) -> dict[str, Any]:
    files_scanned = 0
    violations: list[dict[str, Any]] = []
    self_path = Path(__file__).resolve()

    for target in targets:
        base = target.resolve() if target.is_dir() else target.resolve().parent
        candidates = (
            [target]
            if target.is_file()
            else sorted(p for p in target.rglob("*") if p.is_file())
        )
        for fpath in candidates:
            resolved = fpath.resolve()
            if any(part in SKIP_DIRS for part in resolved.parts):
                continue
            if resolved.suffix.lower() in SKIP_EXTS:
                continue

            rel = _rel_posix(resolved, base)
            try:
                text = resolved.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                violations.append({"file": rel, "rule": "READ_ERROR", "detail": str(exc)})
                continue

            files_scanned += 1

            # 1) Secret scan on EVERY file (except self regex definitions for TOKEN_ASSIGN_RE/etc. —
            #    none of our regexes match literal secret values anyway!)
            violations.extend(_scan_secrets(text, rel))

            is_internal = (rel in INTERNAL_NON_PUBLIC_RELPATHS) and not strict_public
            ext = resolved.suffix.lower()

            # 2) JSON structured privacy & cross-match checks
            if ext == ".json":
                try:
                    parsed = json.loads(text)
                    _walk_json(
                        parsed,
                        rel,
                        is_public=(not is_internal),
                        violations=violations,
                    )
                except json.JSONDecodeError:
                    # Fallback regex check if malformed JSON
                    if not is_internal and HEX64_WORD_RE.search(text):
                        violations.append({
                            "file": rel,
                            "rule": "PRIVACY_HEX64_IN_MALFORMED_JSON",
                            "detail": "Found 64-char hex hash in non-parseable JSON",
                        })

            # 3) HTML public output checks
            elif ext in (".html", ".htm"):
                if not is_internal:
                    for m in HEX64_WORD_RE.finditer(text):
                        start = max(0, m.start() - 60)
                        ctx = text[start : m.start()].lower()
                        if not any(safe in ctx for safe in ("snapshot", "sha256", "version", "integrity")):
                            violations.append({
                                "file": rel,
                                "rule": "PRIVACY_PLAYER_KEY_IN_HTML",
                                "detail": f"Found raw 64-char hash in HTML ({m.group(0)[:12]}...)",
                            })
                            break

            # 4) CSV header cross-match check
            elif ext == ".csv":
                first_line = text.splitlines()[0].lower() if text else ""
                cols = {c.strip().strip('"') for c in first_line.split(",")}
                if (cols & PLAYER_KEY_FIELDS) and (cols & USERNAME_FIELDS):
                    violations.append({
                        "file": rel,
                        "rule": "PRIVACY_CSV_CROSS_MATCH",
                        "detail": "CSV header contains both player_key and username column",
                    })

            # 5) Code/SQL cross-matching check (skip assert_clean.py itself)
            elif ext in (".py", ".sql", ".js", ".ts") and resolved != self_path:
                code_only = _strip_comments_for_code_scan(text, ext)
                for pat in CROSS_MATCH_CODE_PATTERNS:
                    if pat.search(code_only):
                        # Only flag if the file does not explicitly firewall or if actual SQL join appears
                        if re.search(r"\bJOIN\b|\bATTACH\b|sqlite3\.connect", code_only, re.IGNORECASE):
                            # Check whether same statement/window combines player_key with named table
                            for line in code_only.splitlines():
                                low = line.lower()
                                if "player_key" in low and any(
                                    u in low for u in ("p1_name", "p2_name", "steam_name", "ladder.name", "matches.db")
                                ):
                                    violations.append({
                                        "file": rel,
                                        "rule": "PRIVACY_CODE_CROSS_MATCH",
                                        "detail": f"Line combines player_key with public named field: {line.strip()[:120]}",
                                    })
                                    break

            # 6) Strict-public checks (local paths + SteamID64)
            if strict_public and ext in (".json", ".html", ".htm", ".js", ".css", ".csv", ".txt", ".md"):
                if LOCAL_USER_PATH_RE.search(text):
                    violations.append({
                        "file": rel,
                        "rule": "STRICT_LOCAL_PATH_LEAK",
                        "detail": "Found local Windows user-home path in public output",
                    })
                if STEAMID64_RE.search(text):
                    violations.append({
                        "file": rel,
                        "rule": "STRICT_STEAMID64_LEAK",
                        "detail": "Found raw SteamID64 in public output",
                    })

    return {
        "targets": [str(t) for t in targets],
        "strict_public": strict_public,
        "files_scanned": files_scanned,
        "violation_count": len(violations),
        "passed": len(violations) == 0,
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="assert_clean.py",
        description="Automated privacy & secret linter for ZeroSpace Stats API files.",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        default=[DEFAULT_TARGET],
        help="File(s) or directory(ies) to scan (default: stats_api/).",
    )
    parser.add_argument(
        "--strict-public",
        action="store_true",
        help="Strict mode for external/site publishes (blocks Windows user-home paths, SteamID64, and disables internal cache exceptions).",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON report.")
    args = parser.parse_args(argv)

    result = scan_paths(args.paths, strict_public=args.strict_public)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        status = "PASS" if result["passed"] else "FAIL"
        print(
            f"[assert_clean] {status} | scanned={result['files_scanned']} files | "
            f"violations={result['violation_count']}"
        )
        for v in result["violations"]:
            print(f"  [{v['rule']}] {v['file']}: {v['detail']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
