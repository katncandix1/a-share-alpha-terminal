#!/usr/bin/env python3
"""Cloud & Local Static Publisher for A-Share 4-Regime Beta-Stripped Alpha Terminal.

Hydrates DuckDB from rolling 250-day ZSTD Parquet seeds on cold runners, performs
incremental 30-minute intraday snapshot overlays or post-close daily settlement via
Tonghuashun Financial-API, and publishes synchronized Desktop + Mobile Browser artifacts:
  - index.html (zero-XHR instant SSR first paint + static mode flag)
  - data/dashboard.json (full 4-regime Beta-stripped Residual Alpha payload)
  - data/version.json (~200B revision beacon polled every 30s & on mobile screen wake)
  - data/seed/*.parquet (rolling 250d self-healing Parquet seed cache)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb

REPO_ROOT = Path(__file__).resolve().parent
ENGINE_DIR = REPO_ROOT / "engine"
STATIC_DIR = REPO_ROOT / "static"
DATA_DIR = REPO_ROOT / "data"
SEED_DIR = DATA_DIR / "seed"
LOGS_JSON = DATA_DIR / "update_logs.json"

# Discover fuyao_client.py from either GitHub Actions clone (/tmp/Financial-API) or local workspace
for cand in (
    os.environ.get("FUYAO_SCRIPTS_DIR", ""),
    "/tmp/Financial-API/python/toolkit/fuyao/scripts",
    "/home/antigravity/Financial-API/python/toolkit/fuyao/scripts",
):
    if cand and Path(cand).exists() and cand not in sys.path:
        sys.path.insert(0, cand)

if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def export_seeds_from_dbs(market_db: Path, special_db: Path, seed_dir: Path) -> dict[str, float]:
    """Export rolling 250-day ZSTD-compressed Parquet seeds (<20 MB total) for cold-start Actions runners."""
    seed_dir.mkdir(parents=True, exist_ok=True)
    sizes_mb: dict[str, float] = {}

    con = duckdb.connect(str(market_db), read_only=True)
    try:
        max_d = con.execute("SELECT MAX(date) FROM raw_kline_daily").fetchone()[0]
        if max_d is None:
            raise RuntimeError(f"No rows in raw_kline_daily at {market_db}")
        kline_out = seed_dir / "raw_kline_250d.parquet"
        events_out = seed_dir / "raw_adjustment_events.parquet"
        sym_out = seed_dir / "dim_symbol.parquet"

        con.execute(
            f"""
            COPY (
                SELECT * FROM raw_kline_daily
                WHERE date >= CAST('{max_d}' AS DATE) - INTERVAL '250 days'
                ORDER BY date, thscode
            ) TO '{kline_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
        con.execute(
            f"COPY (SELECT * FROM raw_adjustment_events) TO '{events_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        con.execute(
            f"COPY (SELECT * FROM dim_symbol) TO '{sym_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        con.close()

    if special_db.exists():
        scon = duckdb.connect(str(special_db), read_only=True)
        try:
            for tbl, date_col in (
                ("fact_limit_pool", "trade_date"),
                ("fact_dragon_tiger_stocks", "trade_date"),
                ("fact_hot_list", "snapshot_date"),
            ):
                out_p = seed_dir / f"{tbl}.parquet"
                try:
                    scon.execute(
                        f"""
                        COPY (
                            SELECT * FROM {tbl}
                            WHERE {date_col} >= strftime(CURRENT_DATE - INTERVAL '30 days', '%Y-%m-%d')
                        ) TO '{out_p.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
                        """
                    )
                except Exception:
                    pass
        finally:
            scon.close()

    for p in sorted(seed_dir.glob("*.parquet")):
        sizes_mb[p.name] = round(p.stat().st_size / (1024 * 1024), 2)
    return sizes_mb


def hydrate_market_db_if_cold(market_db: Path, seed_dir: Path) -> bool:
    """Hydrate market.duckdb in <1s from data/seed/*.parquet when GitHub Actions cache misses."""
    needs_hydrate = not market_db.exists()
    if not needs_hydrate:
        try:
            con = duckdb.connect(str(market_db), read_only=True)
            cnt = con.execute("SELECT COUNT(*) FROM raw_kline_daily").fetchone()[0]
            con.close()
            needs_hydrate = cnt == 0
        except Exception:
            needs_hydrate = True

    if not needs_hydrate:
        return False

    kline_p = seed_dir / "raw_kline_250d.parquet"
    events_p = seed_dir / "raw_adjustment_events.parquet"
    sym_p = seed_dir / "dim_symbol.parquet"
    if not kline_p.exists():
        raise FileNotFoundError(f"Missing seed parquet: {kline_p}")

    market_db.parent.mkdir(parents=True, exist_ok=True)
    from marketdb.calculations.adjustment import rebuild_adjustment_factors
    from marketdb.db import connect
    from marketdb.schema import init_schema, rebuild_views

    con = connect(market_db)
    try:
        init_schema(con, data_root=str(market_db.parent))
        if sym_p.exists():
            con.execute(f"INSERT OR REPLACE INTO dim_symbol SELECT * FROM read_parquet('{sym_p.as_posix()}')")
        if events_p.exists():
            con.execute(
                f"INSERT OR REPLACE INTO raw_adjustment_events SELECT * FROM read_parquet('{events_p.as_posix()}')"
            )
        con.execute(f"INSERT OR REPLACE INTO raw_kline_daily SELECT * FROM read_parquet('{kline_p.as_posix()}')")
        rebuild_adjustment_factors(con)
        rebuild_views(con)
    finally:
        con.close()
    return True


def hydrate_special_db_if_cold(special_db: Path, seed_dir: Path) -> bool:
    """Hydrate ths_special.duckdb from data/seed/fact_*.parquet when cold."""
    import special_warehouse as sw

    special_db.parent.mkdir(parents=True, exist_ok=True)
    con = sw.open_db(special_db, read_only=False)
    hydrated = False
    try:
        for tbl in ("fact_limit_pool", "fact_dragon_tiger_stocks", "fact_hot_list"):
            p = seed_dir / f"{tbl}.parquet"
            if p.exists():
                cnt = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                if cnt == 0:
                    con.execute(f"INSERT OR REPLACE INTO {tbl} SELECT * FROM read_parquet('{p.as_posix()}')")
                    hydrated = True
    finally:
        con.close()
    return hydrated


def append_log_entry(job_type: str, status: str, detail: str) -> list[dict[str, str]]:
    LOGS_JSON.parent.mkdir(parents=True, exist_ok=True)
    logs: list[dict[str, str]] = []
    if LOGS_JSON.exists():
        try:
            loaded = json.loads(LOGS_JSON.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                logs = loaded
        except Exception:
            logs = []
    entry = {
        "time": shanghai_now().strftime("%m-%d %H:%M:%S"),
        "job_type": job_type,
        "status": status,
        "detail": detail[:240],
    }
    logs.insert(0, entry)
    logs = logs[:20]
    LOGS_JSON.write_text(json.dumps(logs, ensure_ascii=False, indent=2), encoding="utf-8")
    return logs


def sync_live_data(market_db: Path, special_db: Path, mode: str) -> tuple[bool, str]:
    """Perform live API sync according to mode ('intraday' vs 'post-close'). Returns (overlay_intraday, summary)."""
    has_key = bool((os.environ.get("HITHINK_FINANCE_API_KEY") or "").strip())
    cred_env = Path.home() / ".config" / "hithink-finance" / "credentials.env"
    if not has_key and cred_env.exists():
        for ln in cred_env.read_text(encoding="utf-8").splitlines():
            if ln.strip().startswith("HITHINK_FINANCE_API_KEY=") and ln.split("=", 1)[1].strip():
                has_key = True
                break

    if not has_key or mode == "offline":
        return False, "使用本地已同步的 250 日前复权截面种子生成"

    import special_warehouse as sw

    now_cst = shanghai_now()
    today_str = now_cst.strftime("%Y-%m-%d")
    hm = now_cst.hour * 100 + now_cst.minute

    effective_mode = mode
    if effective_mode == "auto":
        if 915 <= hm <= 1515 and now_cst.weekday() < 5:
            effective_mode = "intraday"
        else:
            effective_mode = "post-close"

    notes: list[str] = []
    if effective_mode == "post-close":
        # 1. Incremental daily K-line & adjustment events sync via official marketdb CLI
        rc_sym = subprocess.run(
            ["marketdb", "sync-symbols", "--db", str(market_db)],
            capture_output=True,
            text=True,
        )
        rc_auto = subprocess.run(
            ["marketdb", "auto-sync", "--db", str(market_db)],
            capture_output=True,
            text=True,
        )
        if rc_auto.returncode == 0:
            notes.append("marketdb增量复权日结完成")
        else:
            # Dump for today might not be ready at 15:36 CST yet (ready ~17:30); overlay live close snapshot if so
            notes.append(f"日线Dump待就绪(rc={rc_auto.returncode})，叠加收盘实时快照")

        # 2. Sync special pools, dragon-tiger list, and hot list
        con = sw.open_db(special_db, read_only=False)
        try:
            try:
                lp = sw.sync_limit_pools_for_date(con, today_str, pace_sec=0.35)
                notes.append(f"涨跌停池({lp.get('limit_up', 0)}/{lp.get('limit_break', 0)})")
            except Exception as exc:
                notes.append(f"涨跌停池跳过:{type(exc).__name__}")
            try:
                lhb = sw.sync_dragon_tiger_for_date(con, today_str, pace_sec=0.35)
                notes.append(f"龙虎榜({lhb.get('lhb_all', 0)})")
            except Exception as exc:
                notes.append(f"龙虎榜待披露:{type(exc).__name__}")
            try:
                hot_n = sw.sync_hot_list_history_for_date(con, today_str, pace_sec=0.35)
                notes.append(f"热榜({hot_n})")
            except Exception:
                pass
        finally:
            con.close()

        # Check whether market_db already includes today's closed bar; if not (e.g. 15:06 / 15:36 CST), overlay live snapshot
        mcon = duckdb.connect(str(market_db), read_only=True)
        max_d = str(mcon.execute("SELECT MAX(date) FROM raw_kline_daily").fetchone()[0])
        mcon.close()
        need_overlay = now_cst.weekday() < 5 and hm >= 1500 and max_d < today_str
        return need_overlay, " · ".join(notes)

    # Intraday 30m mode
    con = sw.open_db(special_db, read_only=False)
    try:
        try:
            lp = sw.sync_limit_pools_for_date(con, today_str, pace_sec=0.35)
            notes.append(f"实时涨停/炸板({lp.get('limit_up', 0)}/{lp.get('limit_break', 0)})")
        except Exception:
            pass
        try:
            hot_rt = sw.sync_hot_lists_realtime(con, pace_sec=0.35)
            notes.append(f"盘中热榜({hot_rt.get('hot_stock_day', 0)})")
        except Exception:
            pass
    finally:
        con.close()
    notes.append("全市场实时快照U型量比校准与双Beta剥离")
    return True, " · ".join(notes)


def write_static_site_outputs(payload: dict[str, Any], logs: list[dict[str, str]]) -> dict[str, Any]:
    """Write data/dashboard.json, data/version.json, and SSR-hydrated index.html."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    rev = int(time.time())

    # Preserve existing default watchlist if dashboard.json already exists
    watchlist: list[dict[str, str]] = []
    dash_path = DATA_DIR / "dashboard.json"
    if dash_path.exists():
        try:
            prev = json.loads(dash_path.read_text(encoding="utf-8"))
            if isinstance(prev.get("watchlist"), list):
                watchlist = prev["watchlist"]
        except Exception:
            pass

    payload["ok"] = True
    payload["snapshot_rev"] = rev
    payload["watchlist"] = watchlist
    payload["logs"] = logs
    payload["source_attribution"] = "同花顺金融数据 API + GitHub Actions 云端双端同步 (前复权 qfq)"

    dash_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    version_doc = {
        "ok": True,
        "snapshot_rev": rev,
        "updated_at": payload.get("updated_at"),
        "trade_date": payload.get("trade_date"),
        "detected_regime": payload.get("detected_regime"),
        "update_kind": payload.get("update_kind"),
    }
    (DATA_DIR / "version.json").write_text(
        json.dumps(version_doc, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    tpl_html = (STATIC_DIR / "template.html").read_text(encoding="utf-8")
    ssr_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    inject = (
        f"<script>window.__STATIC_PAGES_MODE__ = true; window.__INITIAL_DASHBOARD__ = {ssr_json};</script>\n"
        f'  <script src="./static/app.js"></script>'
    )
    rendered_html = tpl_html.replace('<script src="./static/app.js"></script>', inject, 1)
    (REPO_ROOT / "index.html").write_text(rendered_html, encoding="utf-8")
    return version_doc


def main() -> None:
    parser = argparse.ArgumentParser(description="Build & sync A-Share Beta-Stripped Alpha static site")
    parser.add_argument("--market-db", type=Path, default=DATA_DIR / "market.duckdb")
    parser.add_argument("--special-db", type=Path, default=DATA_DIR / "ths_special.duckdb")
    parser.add_argument("--seed-dir", type=Path, default=SEED_DIR)
    parser.add_argument(
        "--mode",
        choices=("auto", "intraday", "post-close", "offline"),
        default="auto",
        help="Sync mode: auto detects intraday vs post-close by Asia/Shanghai clock",
    )
    parser.add_argument(
        "--export-seed",
        action="store_true",
        help="Export rolling 250-day ZSTD Parquet seeds into --seed-dir",
    )
    args = parser.parse_args()

    if args.export_seed and args.market_db.exists():
        # When seeding from an already-populated local DuckDB before hydration check
        pass

    hyd_m = hydrate_market_db_if_cold(args.market_db, args.seed_dir)
    hyd_s = hydrate_special_db_if_cold(args.special_db, args.seed_dir)
    if hyd_m or hyd_s:
        print(f"[seed] Hydrated cold DuckDBs (market={hyd_m}, special={hyd_s})")

    overlay_live, sync_note = sync_live_data(args.market_db, args.special_db, args.mode)

    import alpha_engine as ae

    payload = ae.build_live_payload_from_duckdb(
        market_db_path=args.market_db,
        special_db_path=args.special_db,
        overlay_live_snapshot=overlay_live,
        cache_dir=DATA_DIR / "cache",
    )
    if payload is None:
        raise RuntimeError("Failed to build live alpha payload from DuckDB")

    job_label = "INTRADAY_30M" if payload.get("update_kind") == "INTRADAY_30M" else "POST_CLOSE_DAILY"
    detail = (
        f"交易日 {payload['trade_date']} · 识别环境={payload['detected_regime']} "
        f"(全A中位数 {payload['market_breadth']['mkt_median_pct']:+.2f}%) · {sync_note}"
    )
    logs = append_log_entry(job_label, "OK", detail)
    ver = write_static_site_outputs(payload, logs)
    print(f"[published] rev={ver['snapshot_rev']} trade_date={ver['trade_date']} regime={ver['detected_regime']}")

    if args.export_seed:
        sizes = export_seeds_from_dbs(args.market_db, args.special_db, args.seed_dir)
        print(f"[seed-exported] {sizes}")


if __name__ == "__main__":
    main()
