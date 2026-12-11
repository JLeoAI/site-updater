"""Local DuckDB helper for the ZeroSpace Stats API Parquet mirror.

Enforces strict local PC guardrails:
  - SET memory_limit='1500MB';
  - SET threads=4;
  - Registers every locally synced Parquet table as `raw_<table>` (skipping tables
    with zero local .parquet parts cleanly).
  - Registers dimension Parquet tables (`dim_units`, `dim_unit_aliases`,
    `dim_factions`, `dim_subfactions`, `dim_commanders`).
  - Loads curated views from `views.sql`, gracefully skipping views whose source
    raw tables are not yet synced locally (e.g. `v_unit_stats_clean` /
    `v_unit_kills_clean` before `--tier full`).
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any

import duckdb

THIS_DIR = Path(__file__).resolve().parent
DEFAULT_PARQUET_DIR = THIS_DIR / "parquet"
DEFAULT_VIEWS_SQL = THIS_DIR / "views.sql"
DEFAULT_TMP_DIR = THIS_DIR / "cache" / "duckdb_tmp"

DIMENSION_FILES: dict[str, str] = {
    "dim_units": "dim_units.parquet",
    "dim_unit_aliases": "dim_unit_aliases.parquet",
    "dim_factions": "dim_factions.parquet",
    "dim_subfactions": "dim_subfactions.parquet",
    "dim_commanders": "dim_commanders.parquet",
}

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _sql_path(p: Path) -> str:
    return p.resolve().as_posix().replace("'", "''")


def _parse_view_blocks(sql_text: str) -> list[dict[str, Any]]:
    """Parse annotated view blocks from views.sql."""
    blocks: list[dict[str, Any]] = []
    cur_name: str | None = None
    cur_requires: list[str] = []
    cur_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur_name, cur_requires, cur_lines
        stmt = "\n".join(cur_lines).strip()
        if cur_name and stmt:
            blocks.append({
                "name": cur_name,
                "requires": list(cur_requires),
                "sql": stmt,
            })
        cur_name = None
        cur_requires = []
        cur_lines = []

    for line in sql_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("-- @view:"):
            _flush()
            cur_name = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("-- @requires:"):
            raw_reqs = stripped.split(":", 1)[1]
            cur_requires = [r.strip() for r in raw_reqs.split(",") if r.strip()]
            continue
        if cur_name is not None:
            cur_lines.append(line)

    _flush()
    return blocks


def connect(
    *,
    db_path: str | Path = ":memory:",
    parquet_dir: Path = DEFAULT_PARQUET_DIR,
    dim_dir: Path = THIS_DIR,
    views_sql_path: Path = DEFAULT_VIEWS_SQL,
    memory_limit: str = "1500MB",
    threads: int = 4,
    temp_dir: Path | None = DEFAULT_TMP_DIR,
    load_views: bool = True,
) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection with memory/thread caps and all local views registered."""
    con = duckdb.connect(str(db_path))
    con.execute(f"SET memory_limit='{memory_limit}';")
    con.execute(f"SET threads={int(threads)};")
    if temp_dir is not None:
        temp_dir.mkdir(parents=True, exist_ok=True)
        con.execute(f"SET temp_directory='{_sql_path(temp_dir)}';")

    registered: set[str] = set()

    # 1) Register dimension Parquet files
    for view_name, filename in DIMENSION_FILES.items():
        fpath = dim_dir / filename
        if fpath.is_file():
            con.execute(
                f"CREATE OR REPLACE VIEW {view_name} AS "
                f"SELECT * FROM read_parquet('{_sql_path(fpath)}');"
            )
            registered.add(view_name)

    # 2) Register locally synced Parquet tables as raw_<table>
    if parquet_dir.is_dir():
        for tdir in sorted(parquet_dir.iterdir()):
            if not tdir.is_dir():
                continue
            tname = tdir.name
            if not _IDENT_RE.match(tname):
                continue
            if not any(tdir.glob("*.parquet")):
                continue
            view_name = f"raw_{tname}"
            glob_sql = _sql_path(tdir) + "/*.parquet"
            con.execute(
                f"CREATE OR REPLACE VIEW {view_name} AS "
                f"SELECT * FROM read_parquet('{glob_sql}', union_by_name=true);"
            )
            registered.add(view_name)

    # 3) Register curated views whose dependencies are present
    if load_views and views_sql_path.is_file():
        blocks = _parse_view_blocks(views_sql_path.read_text(encoding="utf-8"))
        for blk in blocks:
            reqs = blk["requires"]
            if all(r in registered for r in reqs):
                con.execute(blk["sql"])
                registered.add(blk["name"])

    return con


def list_views(con: duckdb.DuckDBPyConnection) -> dict[str, list[str]]:
    rows = con.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_type = 'VIEW' "
        "ORDER BY table_name"
    ).fetchall()
    names = [r[0] for r in rows]
    return {
        "dim": [n for n in names if n.startswith("dim_")],
        "raw": [n for n in names if n.startswith("raw_")],
        "curated": [n for n in names if n.startswith("v_")],
    }


def query(
    sql: str,
    params: list[Any] | tuple[Any, ...] | None = None,
    *,
    parquet_dir: Path = DEFAULT_PARQUET_DIR,
) -> tuple[list[str], list[tuple[Any, ...]]]:
    con = connect(parquet_dir=parquet_dir)
    try:
        cur = con.execute(sql, params or [])
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchall()
        return cols, rows
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="db.py",
        description="Local DuckDB engine over synced ZeroSpace Stats API Parquet files.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show registered dim/raw/curated views and DuckDB settings.")
    p_q = sub.add_parser("query", help="Run a SQL query against the local views.")
    p_q.add_argument("sql", help="SQL query to run.")
    p_q.add_argument("--json", action="store_true", help="Output rows as JSON.")
    p_q.add_argument("--limit", type=int, default=50, help="Max printed rows (table mode).")

    args = parser.parse_args(argv)
    t0 = time.monotonic()
    con = connect()
    try:
        if args.cmd == "status":
            views = list_views(con)
            mem = con.execute("SELECT current_setting('memory_limit')").fetchone()[0]
            thr = con.execute("SELECT current_setting('threads')").fetchone()[0]
            print(json.dumps({
                "memory_limit": mem,
                "threads": thr,
                "init_ms": round((time.monotonic() - t0) * 1000, 1),
                "counts": {k: len(v) for k, v in views.items()},
                "views": views,
            }, indent=2))
            return 0

        if args.cmd == "query":
            cur = con.execute(args.sql)
            cols = [d[0] for d in (cur.description or [])]
            rows = cur.fetchall()
            elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
            if args.json:
                print(json.dumps({
                    "columns": cols,
                    "rows": [list(r) for r in rows],
                    "row_count": len(rows),
                    "elapsed_ms": elapsed_ms,
                }, indent=2, default=str))
            else:
                print(" | ".join(cols))
                print("-" * max(10, sum(len(c) + 3 for c in cols)))
                for r in rows[: args.limit]:
                    print(" | ".join("NULL" if v is None else str(v) for v in r))
                if len(rows) > args.limit:
                    print(f"... ({len(rows) - args.limit} more rows)")
                print(f"({len(rows)} rows in {elapsed_ms} ms)")
            return 0
    finally:
        con.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
