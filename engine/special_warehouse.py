#!/usr/bin/env python3
"""Local DuckDB warehouse for Tonghuashun A-share short-term special data.

Persists high-frequency short-term strategy datasets (涨跌停池、炸板池、连板天梯、
涨停强度统计、龙虎榜全部/机构/游资席位、同花顺热股榜/飙升榜/历史热榜、集合竞价机会、
当日异动原因) into `ths_special.duckdb` with rate-limit (`code=4001`) protection
and automatic cross-DB attachment to `market.duckdb` (`mdb`).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb

import os

HUB_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SPECIAL_DB = HUB_ROOT / "data" / "ths_special.duckdb"
DEFAULT_MARKET_DB = HUB_ROOT / "data" / "market.duckdb"

for _cand in (
    os.environ.get("FUYAO_SCRIPTS_DIR", ""),
    "/tmp/Financial-API/python/toolkit/fuyao/scripts",
    "/home/antigravity/Financial-API/python/toolkit/fuyao/scripts",
):
    if _cand and Path(_cand).exists() and _cand not in sys.path:
        sys.path.insert(0, _cand)

import fuyao_client as fc  # noqa: E402

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS raw_api_snapshots (
    dataset VARCHAR NOT NULL,
    trade_date VARCHAR NOT NULL,
    scope_key VARCHAR NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    item_count INTEGER NOT NULL,
    payload_json JSON NOT NULL,
    PRIMARY KEY (dataset, trade_date, scope_key)
);

CREATE TABLE IF NOT EXISTS fact_limit_pool (
    pool_type VARCHAR NOT NULL,
    trade_date VARCHAR NOT NULL,
    thscode VARCHAR NOT NULL,
    ticker VARCHAR,
    name VARCHAR,
    is_st BOOLEAN,
    is_new BOOLEAN,
    last_price DOUBLE,
    price_change_ratio_pct DOUBLE,
    turnover DOUBLE,
    turnover_ratio_pct DOUBLE,
    seal_money DOUBLE,
    max_seal_money DOUBLE,
    continue_day_cnt INTEGER,
    continue_day_text VARCHAR,
    open_times INTEGER,
    first_limit_time VARCHAR,
    last_limit_time VARCHAR,
    limit_reason VARCHAR,
    payload_json JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (pool_type, trade_date, thscode)
);

CREATE TABLE IF NOT EXISTS fact_limit_up_statistics (
    trade_date VARCHAR PRIMARY KEY,
    payload_json JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_limit_up_ladder (
    snapshot_date VARCHAR NOT NULL,
    row_idx INTEGER NOT NULL,
    payload_json JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (snapshot_date, row_idx)
);

CREATE TABLE IF NOT EXISTS fact_dragon_tiger_stocks (
    trade_date VARCHAR NOT NULL,
    board_type VARCHAR NOT NULL,
    thscode VARCHAR NOT NULL,
    range_days INTEGER NOT NULL,
    row_idx INTEGER NOT NULL,
    ticker VARCHAR,
    name VARCHAR,
    change_ratio DOUBLE,
    net_value DOUBLE,
    net_rate DOUBLE,
    buy_value DOUBLE,
    sell_value DOUBLE,
    amount DOUBLE,
    hot_rank INTEGER,
    limit_reason VARCHAR,
    org_net_value DOUBLE,
    org_buy_num INTEGER,
    org_sell_num INTEGER,
    hot_money_net_value DOUBLE,
    payload_json JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (trade_date, board_type, thscode, range_days, row_idx)
);

CREATE TABLE IF NOT EXISTS fact_dragon_tiger_hot_money (
    trade_date VARCHAR NOT NULL,
    seat_name VARCHAR NOT NULL,
    row_idx INTEGER NOT NULL,
    total_net_buying DOUBLE,
    thscode VARCHAR NOT NULL,
    stock_name VARCHAR,
    range_days INTEGER,
    item_net_value DOUBLE,
    change_ratio DOUBLE,
    limit_reason VARCHAR,
    payload_json JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (trade_date, seat_name, row_idx)
);

CREATE TABLE IF NOT EXISTS fact_hot_list (
    list_type VARCHAR NOT NULL,
    snapshot_date VARCHAR NOT NULL,
    period VARCHAR NOT NULL,
    rank INTEGER NOT NULL,
    thscode VARCHAR,
    ticker VARCHAR,
    name VARCHAR,
    heat_raw VARCHAR,
    heat_num DOUBLE,
    rank_change INTEGER,
    rank_trend VARCHAR,
    payload_json JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (list_type, snapshot_date, period, rank)
);

CREATE TABLE IF NOT EXISTS fact_anomaly_analysis (
    snapshot_date VARCHAR NOT NULL,
    row_idx INTEGER NOT NULL,
    thscode VARCHAR,
    name VARCHAR,
    payload_json JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (snapshot_date, row_idx)
);

CREATE TABLE IF NOT EXISTS fact_auction_opportunities (
    trade_date VARCHAR NOT NULL,
    page INTEGER NOT NULL,
    row_idx INTEGER NOT NULL,
    thscode VARCHAR,
    name VARCHAR,
    warn_time VARCHAR,
    warn_type VARCHAR,
    payload_json JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (trade_date, page, row_idx)
);

CREATE OR REPLACE VIEW v_limit_up_daily AS
SELECT
    trade_date,
    thscode,
    name,
    continue_day_cnt,
    continue_day_text,
    first_limit_time AS limit_up_time,
    ROUND(seal_money / 1e8, 4) AS seal_yi,
    ROUND(max_seal_money / 1e8, 4) AS max_seal_yi,
    price_change_ratio_pct,
    last_price,
    limit_reason,
    is_st,
    is_new
FROM fact_limit_pool
WHERE pool_type = 'limit_up'
ORDER BY trade_date DESC, continue_day_cnt DESC NULLS LAST, seal_money DESC NULLS LAST;

CREATE OR REPLACE VIEW v_daily_sentiment AS
SELECT
    trade_date,
    COUNT(*) FILTER (WHERE pool_type = 'limit_up' AND NOT COALESCE(is_st, FALSE)) AS limit_up_non_st_cnt,
    COUNT(*) FILTER (WHERE pool_type = 'limit_up') AS limit_up_total_cnt,
    COUNT(*) FILTER (WHERE pool_type = 'limit_down') AS limit_down_cnt,
    COUNT(*) FILTER (WHERE pool_type = 'limit_break') AS limit_break_cnt,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE pool_type = 'limit_break')
        / NULLIF(
            COUNT(*) FILTER (WHERE pool_type = 'limit_up')
            + COUNT(*) FILTER (WHERE pool_type = 'limit_break'),
            0
        ),
        2
    ) AS break_rate_pct,
    MAX(continue_day_cnt) FILTER (WHERE pool_type = 'limit_up' AND NOT COALESCE(is_st, FALSE)) AS max_board_height,
    COUNT(*) FILTER (WHERE pool_type = 'limit_up' AND COALESCE(continue_day_cnt, 0) >= 2) AS multi_board_cnt,
    ROUND(SUM(seal_money) FILTER (WHERE pool_type = 'limit_up') / 1e8, 2) AS total_seal_yi
FROM fact_limit_pool
GROUP BY trade_date
ORDER BY trade_date DESC;

CREATE OR REPLACE VIEW v_hot_money_seats AS
SELECT
    trade_date,
    seat_name,
    ROUND(MAX(total_net_buying) / 1e8, 4) AS seat_total_net_buy_yi,
    COUNT(DISTINCT thscode) AS stock_cnt,
    STRING_AGG(DISTINCT COALESCE(stock_name, thscode), ', ') AS stocks
FROM fact_dragon_tiger_hot_money
GROUP BY trade_date, seat_name
ORDER BY trade_date DESC, seat_total_net_buy_yi DESC NULLS LAST;

CREATE OR REPLACE VIEW v_triple_resonance AS
SELECT
    lp.trade_date,
    lp.thscode,
    lp.name,
    lp.continue_day_cnt,
    lp.continue_day_text,
    lp.first_limit_time AS limit_up_time,
    ROUND(lp.seal_money / 1e8, 3) AS seal_yi,
    lp.limit_reason,
    ROUND(dt.net_value / 1e8, 3) AS lhb_net_buy_yi,
    ROUND(dt.org_net_value / 1e8, 3) AS org_net_buy_yi,
    ROUND(dt.hot_money_net_value / 1e8, 3) AS hot_money_net_buy_yi,
    hl.rank AS hot_stock_rank,
    hl.rank_change AS hot_rank_change
FROM fact_limit_pool lp
LEFT JOIN (
    SELECT
        trade_date,
        thscode,
        MAX(net_value) AS net_value,
        MAX(org_net_value) AS org_net_value,
        MAX(hot_money_net_value) AS hot_money_net_value
    FROM fact_dragon_tiger_stocks
    WHERE board_type = 'all'
    GROUP BY trade_date, thscode
) dt ON lp.trade_date = dt.trade_date AND lp.thscode = dt.thscode
LEFT JOIN (
    SELECT snapshot_date, thscode, MIN(rank) AS rank, MAX(rank_change) AS rank_change
    FROM fact_hot_list
    WHERE list_type IN ('hot_stock', 'hot_stock_history') AND period = 'day'
    GROUP BY snapshot_date, thscode
) hl ON lp.trade_date = hl.snapshot_date AND lp.thscode = hl.thscode
WHERE lp.pool_type = 'limit_up'
  AND (dt.net_value IS NOT NULL OR hl.rank IS NOT NULL)
ORDER BY lp.trade_date DESC, lp.continue_day_cnt DESC NULLS LAST, dt.net_value DESC NULLS LAST;
"""


class DailyQuotaExhausted(RuntimeError):
    """Raised when code=4001 daily_limited is hit so already-saved data is preserved."""


def shanghai_date_to_ms(date_str: str) -> int:
    d = date.fromisoformat(date_str)
    dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=SHANGHAI_TZ)
    return int(dt.timestamp() * 1000)


def shanghai_today_str() -> str:
    return datetime.now(SHANGHAI_TZ).date().isoformat()


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _to_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def call_with_rate_guard(fn, *args, pace_sec: float = 0.35, max_retries: int = 3, **kwargs):
    delay = 1.5
    for attempt in range(max_retries + 1):
        try:
            res = fn(*args, **kwargs)
            if pace_sec > 0:
                time.sleep(pace_sec)
            return res
        except fc.FuyaoApiError as exc:
            msg = str(getattr(exc, "message", "") or exc).lower()
            code = getattr(exc, "code", None)
            if code == 4001 and "daily" in msg:
                raise DailyQuotaExhausted(
                    f"Account daily API quota reached (code=4001: {exc}). Halting further remote calls cleanly."
                ) from exc
            if code == 4001 and attempt < max_retries:
                time.sleep(delay)
                delay *= 2
                continue
            raise


def open_db(db_path: Path = DEFAULT_SPECIAL_DB, *, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path), read_only=read_only)
    if not read_only:
        con.execute(SCHEMA_SQL)
    return con


def _save_raw_snapshot(
    con: duckdb.DuckDBPyConnection,
    dataset: str,
    trade_date: str,
    scope_key: str,
    item_count: int,
    payload: Any,
) -> None:
    now = datetime.now(timezone.utc)
    con.execute(
        """
        INSERT OR REPLACE INTO raw_api_snapshots
        (dataset, trade_date, scope_key, fetched_at, item_count, payload_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [dataset, trade_date, scope_key, now, item_count, json.dumps(payload, ensure_ascii=False)],
    )


def sync_limit_pools_for_date(
    con: duckdb.DuckDBPyConnection, trade_date: str, *, pace_sec: float = 0.35
) -> dict[str, int]:
    date_ms = shanghai_date_to_ms(trade_date)
    now = datetime.now(timezone.utc)
    counts: dict[str, int] = {}

    pool_specs = [
        ("limit_up", fc.special_data_limit_up_pool, "last_price"),
        ("limit_down", fc.special_data_limit_down_pool, "last_limit_time"),
        ("limit_break", fc.special_data_limit_break_pool, "price_change_ratio_pct"),
    ]

    for pool_type, fn, sort_field in pool_specs:
        page = 1
        all_items: list[dict[str, Any]] = []
        while True:
            resp = call_with_rate_guard(
                fn,
                date_ms=date_ms,
                page=page,
                size=200,
                sort_field=sort_field,
                sort_dir="desc",
                pace_sec=pace_sec,
            )
            items = resp.get("item") or []
            all_items.extend(items)
            pagination = resp.get("pagination") or {}
            total_pages = _to_int(pagination.get("pages")) or 1
            if page >= total_pages or not items:
                break
            page += 1

        _save_raw_snapshot(con, f"pool_{pool_type}", trade_date, "all_pages", len(all_items), all_items)
        con.execute(
            "DELETE FROM fact_limit_pool WHERE pool_type = ? AND trade_date = ?",
            [pool_type, trade_date],
        )
        rows = []
        for item in all_items:
            thscode = item.get("thscode") or item.get("ticker")
            if not thscode:
                continue
            first_time = item.get("limit_up_time") or item.get("first_limit_time")
            last_time = item.get("last_limit_time") or item.get("limit_up_time")
            reason = item.get("limit_up_reason") or item.get("limit_reason")
            rows.append(
                [
                    pool_type,
                    trade_date,
                    thscode,
                    item.get("ticker"),
                    item.get("name"),
                    item.get("is_st"),
                    item.get("is_new"),
                    _to_float(item.get("last_price")),
                    _to_float(item.get("price_change_ratio_pct")),
                    _to_float(item.get("turnover")),
                    _to_float(item.get("turnover_ratio_pct")),
                    _to_float(item.get("seal_money")),
                    _to_float(item.get("max_seal_money")),
                    _to_int(item.get("continue_day_cnt")),
                    item.get("continue_day_text"),
                    _to_int(item.get("open_times")),
                    first_time,
                    last_time,
                    reason,
                    json.dumps(item, ensure_ascii=False),
                    now,
                ]
            )
        if rows:
            con.executemany(
                """
                INSERT OR REPLACE INTO fact_limit_pool VALUES
                (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        counts[pool_type] = len(rows)

    return counts


def sync_limit_up_stats_for_date(
    con: duckdb.DuckDBPyConnection, trade_date: str, *, pace_sec: float = 0.35
) -> bool:
    resp = call_with_rate_guard(fc.special_data_limit_up_statistics, date=trade_date, pace_sec=pace_sec)
    now = datetime.now(timezone.utc)
    _save_raw_snapshot(con, "limit_up_statistics", trade_date, "summary", 1, resp)
    con.execute(
        "INSERT OR REPLACE INTO fact_limit_up_statistics VALUES (?, ?, ?)",
        [trade_date, json.dumps(resp, ensure_ascii=False), now],
    )
    return True


def sync_dragon_tiger_for_date(
    con: duckdb.DuckDBPyConnection, trade_date: str | None, *, pace_sec: float = 0.35
) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    summary: dict[str, int] = {}

    for board_type in ("all", "org", "hot_money"):
        resp = call_with_rate_guard(
            fc.special_data_dragon_tiger_list,
            board_type=board_type,
            date=trade_date,
            pace_sec=pace_sec,
        )
        effective_date = resp.get("trade_date") or trade_date or shanghai_today_str()
        if board_type in ("all", "org"):
            items = resp.get("stock_items") or []
            _save_raw_snapshot(con, "dragon_tiger_list", effective_date, board_type, len(items), resp)
            con.execute(
                "DELETE FROM fact_dragon_tiger_stocks WHERE trade_date = ? AND board_type = ?",
                [effective_date, board_type],
            )
            rows = []
            for idx, it in enumerate(items):
                thscode = it.get("thscode") or it.get("ticker") or f"UNKNOWN_{idx}"
                rows.append(
                    [
                        effective_date,
                        board_type,
                        thscode,
                        _to_int(it.get("range_days")) or 1,
                        idx,
                        it.get("ticker"),
                        it.get("name"),
                        _to_float(it.get("change")),
                        _to_float(it.get("net_value")),
                        _to_float(it.get("net_rate")),
                        _to_float(it.get("buy_value")),
                        _to_float(it.get("sell_value")),
                        _to_float(it.get("amount")),
                        _to_int(it.get("hot_rank")),
                        it.get("limit_reason"),
                        _to_float(it.get("org_net_value")),
                        _to_int(it.get("org_buy_num")),
                        _to_int(it.get("org_sell_num")),
                        _to_float(it.get("hot_money_net_value")),
                        json.dumps(it, ensure_ascii=False),
                        now,
                    ]
                )
            if rows:
                con.executemany(
                    """
                    INSERT OR REPLACE INTO fact_dragon_tiger_stocks VALUES
                    (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
            summary[f"lhb_{board_type}"] = len(rows)
        else:
            hm_items = resp.get("hot_money_items") or []
            _save_raw_snapshot(con, "dragon_tiger_list", effective_date, "hot_money", len(hm_items), resp)
            con.execute(
                "DELETE FROM fact_dragon_tiger_hot_money WHERE trade_date = ?",
                [effective_date],
            )
            rows = []
            row_idx = 0
            for seat in hm_items:
                seat_name = seat.get("name") or "未知游资"
                total_buying = _to_float(seat.get("buying"))
                for st in seat.get("rows") or []:
                    row_idx += 1
                    rows.append(
                        [
                            effective_date,
                            seat_name,
                            row_idx,
                            total_buying,
                            st.get("thscode") or st.get("ticker") or f"UNKNOWN_{row_idx}",
                            st.get("name"),
                            _to_int(st.get("range_days")),
                            _to_float(st.get("hot_money_item_net_value") or st.get("net_value")),
                            _to_float(st.get("change")),
                            st.get("limit_reason"),
                            json.dumps({"seat": seat_name, "buying": total_buying, "stock": st}, ensure_ascii=False),
                            now,
                        ]
                    )
            if rows:
                con.executemany(
                    """
                    INSERT OR REPLACE INTO fact_dragon_tiger_hot_money VALUES
                    (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
            summary["lhb_hot_money_rows"] = len(rows)
    return summary


def sync_hot_lists_live(
    con: duckdb.DuckDBPyConnection, snapshot_date: str, *, pace_sec: float = 0.35
) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    out: dict[str, int] = {}
    specs = [
        ("hot_stock", "day", lambda: fc.special_data_hot_stock_list(period="day", limit=100)),
        ("hot_stock", "hour", lambda: fc.special_data_hot_stock_list(period="hour", limit=100)),
        ("skyrocket", "day", lambda: fc.special_data_skyrocket_list(period="day", limit=100)),
        ("skyrocket", "hour", lambda: fc.special_data_skyrocket_list(period="hour", limit=100)),
    ]
    for list_type, period, thunk in specs:
        resp = call_with_rate_guard(thunk, pace_sec=pace_sec)
        items = resp.get("item") or []
        _save_raw_snapshot(con, f"hot_{list_type}", snapshot_date, period, len(items), resp)
        con.execute(
            "DELETE FROM fact_hot_list WHERE list_type = ? AND snapshot_date = ? AND period = ?",
            [list_type, snapshot_date, period],
        )
        rows = []
        for idx, it in enumerate(items, start=1):
            rank = _to_int(it.get("rank")) or idx
            heat_raw = str(it.get("heat")) if it.get("heat") is not None else None
            rows.append(
                [
                    list_type,
                    snapshot_date,
                    period,
                    rank,
                    it.get("thscode"),
                    it.get("ticker"),
                    it.get("name"),
                    heat_raw,
                    _to_float(heat_raw),
                    _to_int(it.get("rank_change")),
                    it.get("rank_trend"),
                    json.dumps(it, ensure_ascii=False),
                    now,
                ]
            )
        if rows:
            con.executemany(
                "INSERT OR REPLACE INTO fact_hot_list VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        out[f"{list_type}_{period}"] = len(rows)
    return out


def sync_hot_list_history_for_date(
    con: duckdb.DuckDBPyConnection, target_date: str, *, pace_sec: float = 0.35
) -> int:
    now = datetime.now(timezone.utc)
    resp = call_with_rate_guard(fc.special_data_hot_stock_list_history, target_date, pace_sec=pace_sec)
    items = resp.get("item") or []
    _save_raw_snapshot(con, "hot_stock_history", target_date, "day", len(items), resp)
    con.execute(
        "DELETE FROM fact_hot_list WHERE list_type = 'hot_stock_history' AND snapshot_date = ? AND period = 'day'",
        [target_date],
    )
    rows = []
    for idx, it in enumerate(items, start=1):
        rank = _to_int(it.get("rank")) or idx
        heat_raw = str(it.get("heat")) if it.get("heat") is not None else None
        rows.append(
            [
                "hot_stock_history",
                target_date,
                "day",
                rank,
                it.get("thscode"),
                it.get("ticker"),
                it.get("name"),
                heat_raw,
                _to_float(heat_raw),
                _to_int(it.get("rank_change")),
                it.get("rank_trend"),
                json.dumps(it, ensure_ascii=False),
                now,
            ]
        )
    if rows:
        con.executemany(
            "INSERT OR REPLACE INTO fact_hot_list VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return len(rows)


def sync_anomaly_and_ladder_live(
    con: duckdb.DuckDBPyConnection, snapshot_date: str, *, pace_sec: float = 0.35
) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    out: dict[str, int] = {}

    ladder_resp = call_with_rate_guard(fc.special_data_limit_up_ladder, pace_sec=pace_sec)
    ladder_items = ladder_resp.get("item") or []
    _save_raw_snapshot(con, "limit_up_ladder", snapshot_date, "window_30d", len(ladder_items), ladder_resp)
    con.execute("DELETE FROM fact_limit_up_ladder WHERE snapshot_date = ?", [snapshot_date])
    if ladder_items:
        con.executemany(
            "INSERT OR REPLACE INTO fact_limit_up_ladder VALUES (?, ?, ?, ?)",
            [[snapshot_date, idx, json.dumps(it, ensure_ascii=False), now] for idx, it in enumerate(ladder_items)],
        )
    out["limit_up_ladder_rows"] = len(ladder_items)

    anom_resp = call_with_rate_guard(fc.special_data_anomaly_analysis_list, pace_sec=pace_sec)
    anom_items = anom_resp.get("item") or anom_resp.get("items") or []
    _save_raw_snapshot(con, "anomaly_analysis_list", snapshot_date, "all", len(anom_items), anom_resp)
    con.execute("DELETE FROM fact_anomaly_analysis WHERE snapshot_date = ?", [snapshot_date])
    if anom_items:
        con.executemany(
            "INSERT OR REPLACE INTO fact_anomaly_analysis VALUES (?, ?, ?, ?, ?, ?)",
            [
                [
                    snapshot_date,
                    idx,
                    it.get("thscode"),
                    it.get("name"),
                    json.dumps(it, ensure_ascii=False),
                    now,
                ]
                for idx, it in enumerate(anom_items)
            ],
        )
    out["anomaly_rows"] = len(anom_items)
    return out


def get_status(db_path: Path = DEFAULT_SPECIAL_DB) -> dict[str, Any]:
    if not db_path.exists():
        return {"exists": False, "db_path": str(db_path)}
    con = open_db(db_path, read_only=True)
    tables = [
        ("raw_api_snapshots", "trade_date"),
        ("fact_limit_pool", "trade_date"),
        ("fact_limit_up_statistics", "trade_date"),
        ("fact_limit_up_ladder", "snapshot_date"),
        ("fact_dragon_tiger_stocks", "trade_date"),
        ("fact_dragon_tiger_hot_money", "trade_date"),
        ("fact_hot_list", "snapshot_date"),
        ("fact_anomaly_analysis", "snapshot_date"),
        ("fact_auction_opportunities", "trade_date"),
    ]
    table_stats = {}
    for tbl, date_col in tables:
        cnt, min_d, max_d = con.execute(
            f"SELECT COUNT(*), MIN({date_col}), MAX({date_col}) FROM {tbl}"
        ).fetchone()
        table_stats[tbl] = {"rows": cnt, "min_date": min_d, "max_date": max_d}
    views = [
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.views WHERE table_catalog = current_database() AND table_schema = 'main' ORDER BY table_name"
        ).fetchall()
    ]
    con.close()
    return {
        "exists": True,
        "db_path": str(db_path),
        "size_bytes": db_path.stat().st_size,
        "tables": table_stats,
        "views": views,
    }


def run_query(
    sql: str,
    *,
    db_path: Path = DEFAULT_SPECIAL_DB,
    market_db_path: Path = DEFAULT_MARKET_DB,
    output_path: Path | None = None,
) -> dict[str, Any]:
    if not db_path.exists():
        con = open_db(db_path, read_only=False)
        con.close()
    con = open_db(db_path, read_only=True)
    attached_mdb = False
    if market_db_path.exists():
        con.execute(f"ATTACH '{market_db_path}' AS mdb (READ_ONLY)")
        attached_mdb = True

    df = con.execute(sql).df()
    con.close()

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        suffix = output_path.suffix.lower()
        if suffix == ".parquet":
            df.to_parquet(output_path, index=False)
        elif suffix == ".csv":
            df.to_csv(output_path, index=False)
        else:
            output_path.write_text(
                df.to_json(orient="records", force_ascii=False, date_format="iso", indent=2),
                encoding="utf-8",
            )
        return {
            "ok": True,
            "attached_market_db_as_mdb": attached_mdb,
            "rows": len(df),
            "columns": list(df.columns),
            "output": str(output_path),
        }

    records = json.loads(df.head(200).to_json(orient="records", force_ascii=False, date_format="iso"))
    return {
        "ok": True,
        "attached_market_db_as_mdb": attached_mdb,
        "total_rows": len(df),
        "truncated": len(df) > 200,
        "columns": list(df.columns),
        "rows": records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Tonghuashun A-Share Short-Term Special Data DuckDB Warehouse")
    parser.add_argument("--db", type=Path, default=DEFAULT_SPECIAL_DB, help="Path to ths_special.duckdb")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Initialize ths_special.duckdb tables and strategy views")
    sub.add_parser("status", help="Show table row counts, date ranges, and views")

    p_sync = sub.add_parser("sync", help="Sync live/single-day special datasets into ths_special.duckdb")
    p_sync.add_argument("--date", help="Target trading date YYYY-MM-DD (defaults to today Asia/Shanghai)")
    p_sync.add_argument("--pace-ms", type=int, default=350, help="Delay between API calls in ms")

    p_backfill = sub.add_parser("backfill", help="Backfill recent N trading days of special data into DuckDB")
    p_backfill.add_argument("--days", type=int, default=5, help="Number of recent trading days to backfill")
    p_backfill.add_argument("--pace-ms", type=int, default=400, help="Delay between API calls in ms")
    p_backfill.add_argument("--force", action="store_true", help="Re-fetch dates already stored")

    p_query = sub.add_parser("query", help="Run SQL on ths_special.duckdb (auto-attaches market.duckdb as mdb)")
    p_query.add_argument("--sql", required=True, help="SQL query string")
    p_query.add_argument("--output", type=Path, help="Optional output file (.parquet, .csv, .json)")

    args = parser.parse_args()
    if args.cmd == "init":
        con = open_db(args.db, read_only=False)
        con.close()
        print(json.dumps(get_status(args.db), ensure_ascii=False, indent=2))
    elif args.cmd == "status":
        print(json.dumps(get_status(args.db), ensure_ascii=False, indent=2))
    elif args.cmd == "sync":
        pace = max(args.pace_ms, 0) / 1000.0
        target_date = args.date or shanghai_today_str()
        con = open_db(args.db, read_only=False)
        report: dict[str, Any] = {"target_date": target_date, "datasets": {}}
        try:
            report["datasets"]["pools"] = sync_limit_pools_for_date(con, target_date, pace_sec=pace)
            try:
                sync_limit_up_stats_for_date(con, target_date, pace_sec=pace)
                report["datasets"]["limit_up_statistics"] = "ok"
            except fc.FuyaoApiError as e:
                report["datasets"]["limit_up_statistics"] = f"skipped ({e})"
            report["datasets"]["dragon_tiger"] = sync_dragon_tiger_for_date(
                con, args.date, pace_sec=pace
            )
            if args.date is None or args.date == shanghai_today_str():
                report["datasets"]["hot_lists"] = sync_hot_lists_live(con, target_date, pace_sec=pace)
                report["datasets"]["live_extras"] = sync_anomaly_and_ladder_live(con, target_date, pace_sec=pace)
            else:
                report["datasets"]["hot_stock_history"] = sync_hot_list_history_for_date(
                    con, target_date, pace_sec=pace
                )
            report["ok"] = True
        except DailyQuotaExhausted as exc:
            report["ok"] = False
            report["quota_halted"] = str(exc)
        finally:
            con.close()
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.cmd == "backfill":
        pace = max(args.pace_ms, 0) / 1000.0
        cal = call_with_rate_guard(fc.calendar_trading_days, pace_sec=pace)
        raw_days = cal if isinstance(cal, list) else (cal.get("trading_days") or cal.get("item") or cal.get("items") or [])
        today = shanghai_today_str()
        valid_days = sorted([str(d)[:10] for d in raw_days if str(d)[:10] <= today])
        target_days = valid_days[-args.days :] if args.days > 0 else []

        con = open_db(args.db, read_only=False)
        existing_dates = {
            r[0]
            for r in con.execute("SELECT DISTINCT trade_date FROM fact_limit_pool WHERE pool_type = 'limit_up'").fetchall()
        }
        completed = []
        skipped = []
        halted_reason = None
        try:
            for d_str in target_days:
                if d_str in existing_dates and not args.force:
                    skipped.append(d_str)
                    continue
                day_res = {
                    "date": d_str,
                    "pools": sync_limit_pools_for_date(con, d_str, pace_sec=pace),
                    "dragon_tiger": sync_dragon_tiger_for_date(con, d_str, pace_sec=pace),
                }
                try:
                    sync_limit_up_stats_for_date(con, d_str, pace_sec=pace)
                    day_res["stats"] = "ok"
                except fc.FuyaoApiError:
                    day_res["stats"] = "skipped"
                try:
                    day_res["hot_history"] = sync_hot_list_history_for_date(con, d_str, pace_sec=pace)
                except fc.FuyaoApiError:
                    day_res["hot_history"] = 0
                completed.append(day_res)
        except DailyQuotaExhausted as exc:
            halted_reason = str(exc)
        finally:
            con.close()
        print(
            json.dumps(
                {
                    "ok": halted_reason is None,
                    "requested_days": target_days,
                    "skipped_existing": skipped,
                    "synced": completed,
                    "halted_reason": halted_reason,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.cmd == "query":
        res = run_query(args.sql, db_path=args.db, output_path=args.output)
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
