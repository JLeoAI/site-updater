"""Polite, stdlib-only incremental Parquet mirror for Marv's ZeroSpace Stats API.

Guarantees:
- Sequential 1-file-at-a-time downloads (NO parallel bursts) with a polite delay
  (default 0.35s) between /files/<sha256> redirect requests.
- Content-addressed SHA-256 deduplication: existing files whose byte size matches
  the manifest are skipped without touching the API.
- Atomic .tmp -> os.replace() writes and SHA-256 verification via client.download_part().
- Stale parts (no longer in the latest manifest) are pruned ONLY after every new
  part for that table succeeds cleanly.
- Writes non-secret sync_state.json atomically (ZERO tokens, ZERO presigned URLs).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# Support both `python stats_api/sync.py` and `python -m stats_api.sync`
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

try:
    from . import client  # type: ignore[no-redef]
except ImportError:
    import client  # type: ignore[no-redef]

DEFAULT_PARQUET_DIR = _THIS_DIR / "parquet"
DEFAULT_STATE_PATH = _THIS_DIR / "sync_state.json"
DEFAULT_MANIFEST_CACHE = _THIS_DIR / "cache" / "zs_api_manifest.json"

CORE_EXCLUDED_TABLES = frozenset({
    "unit_stats",
    "unit_kill_totals",
    "skirmish_starts",
})

COOP_TIER_TABLES = frozenset({
    # Co-op (7 tables)
    "coop_items",
    "coop_items_history",
    "coop_item_instances",
    "coop_item_instances_history",
    "coop_loadout_items",
    "coop_loadout_items_history",
    "mission_records",
    # Galactic War & Alliances (19 tables)
    "planet_influence",
    "planet_influence_seasons",
    "planet_influence_history",
    "world_player_stats",
    "world_player_breakdowns",
    "world_player_stats_history",
    "planet_shop_offers",
    "planet_shop",
    "planet_shop_offers_history",
    "relic_progress",
    "player_alliances",
    "planet_ownership_events",
    "alliance_rank_samples",
    "alliance_war_scores_daily",
    "war_seasons",
    "war_season_alliances",
    "planet_season_leaderboards",
    "planet_season_flips",
    "planet_season_big_gains",
    # Leaderboards (1 table)
    "leaderboard_snapshots",
})

RETRYABLE_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unix_to_utc_iso(ts: Any) -> str | None:
    if ts is None:
        return None
    try:
        return dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (ValueError, TypeError, OSError):
        return None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".zs_json_", suffix=".tmp", dir=str(path.parent))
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


def select_tables(
    manifest_tables: list[dict[str, Any]],
    *,
    tier: str | None,
    explicit_tables: list[str] | None,
) -> list[dict[str, Any]]:
    by_name = {t["Name"]: t for t in manifest_tables}
    if explicit_tables:
        missing = [name for name in explicit_tables if name not in by_name]
        if missing:
            raise ValueError(f"Unknown table(s) in manifest: {', '.join(missing)}")
        seen: set[str] = set()
        selected: list[dict[str, Any]] = []
        for name in explicit_tables:
            if name not in seen:
                seen.add(name)
                selected.append(by_name[name])
        return selected

    effective_tier = tier or "core"
    if effective_tier == "full":
        return list(manifest_tables)
    if effective_tier == "core":
        return [t for t in manifest_tables if t["Name"] not in CORE_EXCLUDED_TABLES]
    if effective_tier == "coop":
        return [t for t in manifest_tables if t["Name"] in COOP_TIER_TABLES]
    raise ValueError(f"Unsupported tier: {effective_tier!r}")


def _is_part_present(dest: Path, expected_bytes: int | None) -> bool:
    if not dest.is_file():
        return False
    size = dest.stat().st_size
    if expected_bytes is not None and expected_bytes > 0:
        return size == expected_bytes
    return size > 0


def _download_with_retries(
    sha256: str,
    dest: Path,
    *,
    retries: int = 3,
    timeout: int = 90,
) -> int:
    """Download one part sequentially with bounded backoff on transient errors."""
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            client.download_part(sha256, dest, verify_sha256=True, timeout=timeout)
            return dest.stat().st_size
        except client.StatsAPIError as exc:
            last_exc = exc
            retryable = exc.status in RETRYABLE_HTTP_STATUSES or exc.status is None
            if not retryable or attempt >= retries:
                raise
            backoff = min(15.0, 1.5 * (2 ** (attempt - 1)))
            print(
                f"  [retry {attempt}/{retries}] {sha256[:12]} failed ({exc}); sleeping {backoff:.1f}s...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(backoff)
        except Exception as exc:
            last_exc = exc
            if attempt >= retries:
                raise
            backoff = min(15.0, 1.5 * (2 ** (attempt - 1)))
            print(
                f"  [retry {attempt}/{retries}] {sha256[:12]} error ({exc}); sleeping {backoff:.1f}s...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(backoff)
    assert last_exc is not None
    raise last_exc


def _prune_stale_parts(table_dir: Path, valid_shas: set[str]) -> int:
    if not table_dir.is_dir():
        return 0
    removed = 0
    for entry in table_dir.iterdir():
        if not entry.is_file():
            continue
        if entry.suffix.lower() != ".parquet":
            continue
        if entry.stem.lower() not in valid_shas:
            with contextlib.suppress(OSError):
                entry.unlink()
                removed += 1
    return removed


def _build_sync_state(
    manifest: dict[str, Any],
    parquet_dir: Path,
    prev_state: dict[str, Any] | None,
    run_summary: dict[str, Any],
    touched_complete: set[str],
) -> dict[str, Any]:
    prev_tables = (prev_state or {}).get("tables", {}) if isinstance(prev_state, dict) else {}
    now_iso = _utc_now_iso()
    tables_state: dict[str, Any] = {}

    total_manifest_parts = 0
    total_manifest_bytes = 0
    total_local_parts = 0
    total_local_bytes = 0

    for t in manifest.get("Tables", []):
        tname = t["Name"]
        parts = t.get("Parts", [])
        table_dir = parquet_dir / tname
        m_parts = len(parts)
        m_bytes = sum(int(p.get("Bytes", 0)) for p in parts)

        l_parts = 0
        l_bytes = 0
        for p in parts:
            sha = str(p["SHA256"]).lower()
            expected_b = int(p.get("Bytes", 0))
            dest = table_dir / f"{sha}.parquet"
            if _is_part_present(dest, expected_b):
                l_parts += 1
                l_bytes += dest.stat().st_size

        complete = l_parts == m_parts
        prev_synced = prev_tables.get(tname, {}).get("last_synced_utc")
        synced_utc = now_iso if (tname in touched_complete and complete) else prev_synced

        tables_state[tname] = {
            "downloaded_parts": l_parts,
            "total_parts": m_parts,
            "downloaded_mb": round(l_bytes / 1_000_000, 3),
            "total_mb": round(m_bytes / 1_000_000, 3),
            "downloaded_bytes": l_bytes,
            "total_bytes": m_bytes,
            "complete": complete,
            "last_synced_utc": synced_utc,
        }

        total_manifest_parts += m_parts
        total_manifest_bytes += m_bytes
        total_local_parts += l_parts
        total_local_bytes += l_bytes

    return {
        "snapshot_version": manifest.get("Version"),
        "window_unix": manifest.get("WindowUnix"),
        "window_utc": _unix_to_utc_iso(manifest.get("WindowUnix")),
        "last_sync_utc": now_iso,
        "summary": {
            "tables_in_manifest": len(tables_state),
            "tables_complete": sum(1 for v in tables_state.values() if v["complete"]),
            "local_parts": total_local_parts,
            "manifest_parts": total_manifest_parts,
            "local_mb": round(total_local_bytes / 1_000_000, 3),
            "manifest_mb": round(total_manifest_bytes / 1_000_000, 3),
        },
        "last_run": run_summary,
        "tables": tables_state,
    }


def sync_dataset(
    *,
    tier: str | None = "core",
    tables: list[str] | None = None,
    delay: float = 0.35,
    max_files: int | None = None,
    parquet_dir: Path = DEFAULT_PARQUET_DIR,
    state_path: Path = DEFAULT_STATE_PATH,
    manifest_cache_path: Path = DEFAULT_MANIFEST_CACHE,
    use_cached_manifest: bool = False,
    dry_run: bool = False,
    retries: int = 3,
    timeout: int = 90,
) -> dict[str, Any]:
    if delay < 0:
        raise ValueError("--delay must be >= 0")

    t0 = time.monotonic()

    if use_cached_manifest and manifest_cache_path.is_file():
        manifest = json.loads(manifest_cache_path.read_text(encoding="utf-8"))
    else:
        manifest = client.get_manifest(timeout=30)
        _write_json_atomic(manifest_cache_path, manifest)

    manifest_tables = manifest.get("Tables", [])
    selected = select_tables(manifest_tables, tier=tier, explicit_tables=tables)

    prev_state: dict[str, Any] | None = None
    if state_path.is_file():
        with contextlib.suppress(Exception):
            prev_state = json.loads(state_path.read_text(encoding="utf-8"))

    # Compute plan before starting
    plan_parts = 0
    plan_bytes = 0
    need_parts = 0
    need_bytes = 0
    for t in selected:
        tdir = parquet_dir / t["Name"]
        for p in t.get("Parts", []):
            sha = str(p["SHA256"]).lower()
            b = int(p.get("Bytes", 0))
            plan_parts += 1
            plan_bytes += b
            if not _is_part_present(tdir / f"{sha}.parquet", b):
                need_parts += 1
                need_bytes += b

    mode_label = f"table={','.join(tables)}" if tables else f"tier={tier or 'core'}"
    print(
        f"[sync] snapshot={str(manifest.get('Version', ''))[:16]}... "
        f"window={_unix_to_utc_iso(manifest.get('WindowUnix'))} | {mode_label} | "
        f"tables={len(selected)} parts={plan_parts} ({plan_bytes/1e6:.2f} MB) | "
        f"to_download={need_parts} ({need_bytes/1e6:.2f} MB) | delay={delay:.2f}s",
        flush=True,
    )

    if dry_run:
        return {
            "dry_run": True,
            "mode": mode_label,
            "selected_tables": len(selected),
            "plan_parts": plan_parts,
            "plan_mb": round(plan_bytes / 1_000_000, 3),
            "need_parts": need_parts,
            "need_mb": round(need_bytes / 1_000_000, 3),
        }

    downloaded_files = 0
    downloaded_bytes = 0
    skipped_files = 0
    failed_files = 0
    removed_stale = 0
    failures: list[dict[str, str]] = []
    touched_complete: set[str] = set()
    budget_exhausted = False
    made_network_request = False

    for t_idx, t in enumerate(selected, start=1):
        tname = t["Name"]
        parts = t.get("Parts", [])
        table_dir = parquet_dir / tname
        table_dir.mkdir(parents=True, exist_ok=True)
        valid_shas = {str(p["SHA256"]).lower() for p in parts}

        t_dl = 0
        t_skip = 0
        t_fail = 0
        t_stopped_early = False

        for p_idx, p in enumerate(parts, start=1):
            sha = str(p["SHA256"]).lower()
            expected_b = int(p.get("Bytes", 0))
            dest = table_dir / f"{sha}.parquet"

            if _is_part_present(dest, expected_b):
                skipped_files += 1
                t_skip += 1
                continue

            if max_files is not None and downloaded_files >= max_files:
                budget_exhausted = True
                t_stopped_early = True
                break

            if made_network_request and delay > 0:
                time.sleep(delay)

            made_network_request = True
            try:
                written_b = _download_with_retries(
                    sha, dest, retries=retries, timeout=timeout
                )
                downloaded_files += 1
                downloaded_bytes += written_b
                t_dl += 1
            except Exception as exc:
                failed_files += 1
                t_fail += 1
                failures.append({"table": tname, "sha256": sha, "error": str(exc)[:240]})
                print(
                    f"  [ERROR] {tname} part {p_idx}/{len(parts)} ({sha[:12]}): {exc}",
                    file=sys.stderr,
                    flush=True,
                )

            if len(parts) >= 25 and (t_dl + t_skip) % 25 == 0:
                elapsed = time.monotonic() - t0
                print(
                    f"  [{tname}] {t_dl + t_skip}/{len(parts)} parts "
                    f"(total dl={downloaded_files}/{need_parts}, "
                    f"{downloaded_bytes/1e6:.1f} MB, {elapsed:.0f}s)",
                    flush=True,
                )

        if t_fail == 0 and not t_stopped_early:
            pruned = _prune_stale_parts(table_dir, valid_shas)
            removed_stale += pruned
            touched_complete.add(tname)
            if t_dl > 0 or pruned > 0 or len(parts) == 0:
                print(
                    f"[sync {t_idx}/{len(selected)}] {tname}: "
                    f"dl={t_dl} skip={t_skip} total={len(parts)}"
                    + (f" pruned={pruned}" if pruned else ""),
                    flush=True,
                )
        else:
            print(
                f"[sync {t_idx}/{len(selected)}] {tname}: incomplete "
                f"(dl={t_dl} skip={t_skip} fail={t_fail} stopped_early={t_stopped_early}) — stale prune skipped",
                flush=True,
            )

        if budget_exhausted:
            print(f"[sync] Reached --max-files {max_files}; stopping cleanly.", flush=True)
            break

    elapsed = round(time.monotonic() - t0, 2)
    run_summary: dict[str, Any] = {
        "mode": mode_label,
        "selected_tables": len(selected),
        "plan_parts": plan_parts,
        "downloaded_files": downloaded_files,
        "skipped_files": skipped_files,
        "failed_files": failed_files,
        "removed_stale_files": removed_stale,
        "downloaded_mb": round(downloaded_bytes / 1_000_000, 3),
        "elapsed_seconds": elapsed,
        "delay_seconds": delay,
        "max_files": max_files,
        "failures": failures[:50],
    }

    state = _build_sync_state(
        manifest=manifest,
        parquet_dir=parquet_dir,
        prev_state=prev_state,
        run_summary=run_summary,
        touched_complete=touched_complete,
    )
    _write_json_atomic(state_path, state)

    print(
        f"[sync] DONE in {elapsed:.1f}s | dl={downloaded_files} ({downloaded_bytes/1e6:.2f} MB) | "
        f"skip={skipped_files} | fail={failed_files} | pruned={removed_stale} | "
        f"state={state_path}",
        flush=True,
    )
    return run_summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sync.py",
        description="Polite incremental Parquet mirror for the ZeroSpace Stats API.",
    )
    parser.add_argument(
        "--tier",
        choices=("core", "coop", "full"),
        default=None,
        help="Table tier to sync: core (36 tables, 1.01 GB), coop (27 tables, 65.6 MB), full (all 39 tables, 2.54 GB).",
    )
    parser.add_argument(
        "--table",
        action="append",
        dest="tables",
        default=None,
        help="Sync a specific table by name (repeatable; overrides --tier).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.35,
        help="Polite sleep in seconds between /files/<sha256> requests (default: 0.35).",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="Optional cap on newly downloaded files in this run.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_PARQUET_DIR,
        help="Root directory for Parquet files (default: stats_api/parquet).",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=DEFAULT_STATE_PATH,
        help="Path to write sync_state.json (default: stats_api/sync_state.json).",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Max attempts per file on transient errors (default: 3).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print sync plan without downloading any files.",
    )
    parser.add_argument(
        "--use-cached-manifest",
        action="store_true",
        help="Use cached manifest JSON instead of fetching /snapshots/latest/manifest (for dry-run/offline checks).",
    )

    args = parser.parse_args(argv)
    if not args.tables and not args.tier:
        args.tier = "core"

    res = sync_dataset(
        tier=args.tier,
        tables=args.tables,
        delay=args.delay,
        max_files=args.max_files,
        parquet_dir=args.out_dir,
        state_path=args.state_file,
        use_cached_manifest=args.use_cached_manifest,
        dry_run=args.dry_run,
        retries=args.retries,
    )
    return 1 if res.get("failed_files", 0) > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
