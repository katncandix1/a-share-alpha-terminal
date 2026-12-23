#!/usr/bin/env python3
"""A-Share 'Crash Resilience -> Rebound Leader' (大跌抗跌 -> 转强领涨) Quant Screener & Backtester.

Separates genuine institutional/main-line leaders from the 4 classic 'Fake Resilience' traps:
  1. Low-Beta defensive shelters (utilities/banks that lag as soon as Risk-On returns)
  2. Illiquid zombie/manipulated stocks (low turnover, no institutional capacity)
  3. Late-cycle exhausted flyers (high 20d/60d extension + huge volume churning / broken limit-up)
  4. Failed rebound confirmation (stocks that fail to hold or break crash-day highs when index rebounds)

Uses local `market.duckdb` (`v_daily_qfq` forward-adjusted daily bars) and enriches with
`ths_special.duckdb` (炸板池剔除、龙虎榜机构净买入加分、同花顺热榜拥挤度识别) when available.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

DEFAULT_MARKET_DB = Path("/home/antigravity/Financial-API/data/market.duckdb")
DEFAULT_SPECIAL_DB = Path("/home/antigravity/ths-quant-hub/data/ths_special.duckdb")


@dataclass
class FilterParams:
    crash_median_threshold_pct: float = -2.5   # 全市场中位数跌幅 <= -2.5% 判定为大跌压力日
    min_crash_alpha_pct: float = 3.0           # 大跌日相对市场中位数超额收益 >= +3.0%
    max_crash_return_pct: float = 10.5         # 覆盖主板/双创强势抗跌及首板（排除异常极端值）
    min_clv: float = 0.60                      # 日内收盘位置 (Close-Low)/(High-Low) >= 0.60，拒绝冲高回落长上影
    min_adv20_yuan: float = 1.5e8              # 20日日均成交额 >= 1.5亿元，剔除流动性枯竭庄股
    min_vol_ratio: float = 0.75                # 大跌日成交额/20日均额 >= 0.75（有真实换手承接）
    max_vol_ratio: float = 2.80                # 大跌日成交额/20日均额 <= 2.80（剔除高位巨量出货）
    min_ret20_pre_pct: float = -2.0            # 大跌前20日累计涨跌幅 >= -2%（拒绝长期阴跌弱势股）
    max_ret20_pre_pct: float = 38.0            # 大跌前20日累计涨跌幅 <= +38%（剔除老周期末端透支妖股）
    min_upside_beta: float = 0.85              # 过去60日上行Beta >= 0.85（一刀剔除水电/银行等纯避险防守股）
    max_dd_from_high60_pct: float = 15.0       # 距60日最高价回撤 <= 15%（处于右侧蓄势/突破结构）


def compute_features(panel: pd.DataFrame) -> pd.DataFrame:
    """Compute vectorized pre-crash trend, upside beta, liquidity, and forward returns on qfq panel.

    Expected columns in `panel`: ['thscode', 'date', 'open', 'high', 'low', 'close', 'turnover']
    """
    if panel.empty:
        return panel

    df = panel.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values(["thscode", "date"]).reset_index(drop=True)

    g = df.groupby("thscode", group_keys=False)
    df["prev_close"] = g["close"].shift(1)
    df["ret_pct"] = (df["close"] / df["prev_close"] - 1.0) * 100.0

    # Cross-sectional market equal-weight / median benchmark per day
    mkt = (
        df.groupby("date")["ret_pct"]
        .agg(mkt_median_pct="median", mkt_mean_pct="mean", stock_count="count")
        .reset_index()
    )
    df = df.merge(mkt, on="date", how="left")
    df["alpha_pct"] = df["ret_pct"] - df["mkt_median_pct"]

    # Pre-crash trend & liquidity metrics (100% C-vectorized groupby rolling, zero Python lambdas)
    def _roll_mean(col: str, win: int, min_p: int) -> pd.Series:
        return df.groupby("thscode")[col].rolling(win, min_periods=min_p).mean().reset_index(level=0, drop=True)

    def _roll_max(col: str, win: int, min_p: int) -> pd.Series:
        return df.groupby("thscode")[col].rolling(win, min_periods=min_p).max().reset_index(level=0, drop=True)

    g = df.groupby("thscode", group_keys=False)
    df["ret_lag1"] = g["ret_pct"].shift(1)
    df["mkt_lag1"] = g["mkt_median_pct"].shift(1)
    df["turn_lag1"] = g["turnover"].shift(1)

    df["ma20"] = _roll_mean("close", 20, 20)
    df["ma60"] = _roll_mean("close", 60, 40)
    df["high60"] = _roll_max("high", 60, 30)
    df["adv20_pre"] = _roll_mean("turn_lag1", 20, 15)
    df["vol_ratio"] = df["turnover"] / df["adv20_pre"].replace(0, np.nan)

    # Pre-crash 20-day return ending at T-1: close(T-1) / close(T-21) - 1
    df["close_t1"] = g["close"].shift(1)
    df["close_t21"] = g["close"].shift(21)
    df["ret20_pre_pct"] = (df["close_t1"] / df["close_t21"] - 1.0) * 100.0

    # Close Location Value (CLV) on day T
    hl_range = df["high"] - df["low"]
    df["clv"] = np.where(
        hl_range > 1e-9,
        (df["close"] - df["low"]) / hl_range,
        np.where(df["ret_pct"] >= 0, 1.0, 0.0),
    )
    df["dd_from_high60_pct"] = (1.0 - df["close"] / df["high60"]) * 100.0

    # Upside Beta (60-day rolling sensitivity on days when market median > 0.2% up to T-1)
    up_mask_lag = df["mkt_lag1"] > 0.2
    df["up_stock_lag"] = np.where(up_mask_lag, df["ret_lag1"], np.nan)
    df["up_mkt_lag"] = np.where(up_mask_lag, df["mkt_lag1"], np.nan)
    up_stock_sum = _roll_mean("up_stock_lag", 60, 10)
    up_mkt_sum = _roll_mean("up_mkt_lag", 60, 10)
    df["upside_beta"] = up_stock_sum / up_mkt_sum.replace(0, np.nan)

    # T+1 Rebound Confirmation & Forward 5d / 10d / 20d returns
    g = df.groupby("thscode", group_keys=False)
    df["next_mkt_median_pct"] = g["mkt_median_pct"].shift(-1)
    df["next_ret_pct"] = g["ret_pct"].shift(-1)
    df["next_close"] = g["close"].shift(-1)
    df["rebound_confirmed_t1"] = (df["next_close"] >= df["close"]) & (df["next_ret_pct"] > df["next_mkt_median_pct"])

    for h in (5, 10, 20):
        df[f"fwd_{h}d_pct"] = (g["close"].shift(-h) / df["close"] - 1.0) * 100.0
        df[f"fwd_t1_{h}d_pct"] = (g["close"].shift(-(h + 1)) / df["next_close"] - 1.0) * 100.0

    return df


def apply_true_leader_filters(df_day: pd.DataFrame, params: FilterParams) -> pd.DataFrame:
    """Filter crash-day candidates through the 4 pre/on-crash quantitative gates and compute composite score."""
    cond = (
        (df_day["alpha_pct"] >= params.min_crash_alpha_pct)
        & (df_day["ret_pct"] <= params.max_crash_return_pct)
        & (df_day["clv"] >= params.min_clv)
        & (df_day["adv20_pre"] >= params.min_adv20_yuan)
        & (df_day["vol_ratio"] >= params.min_vol_ratio)
        & (df_day["vol_ratio"] <= params.max_vol_ratio)
        & (df_day["close"] >= df_day["ma20"])
        & (df_day["ma20"] >= df_day["ma60"] * 0.98)
        & (df_day["ret20_pre_pct"] >= params.min_ret20_pre_pct)
        & (df_day["ret20_pre_pct"] <= params.max_ret20_pre_pct)
        & (df_day["upside_beta"] >= params.min_upside_beta)
        & (df_day["dd_from_high60_pct"] <= params.max_dd_from_high60_pct)
    )
    passed = df_day[cond].copy()
    if passed.empty:
        return passed

    # Composite True-Leader Score (0-100 scale components)
    passed["leader_score"] = (
        passed["alpha_pct"].clip(0, 12) * 3.0
        + passed["clv"] * 20.0
        + passed["upside_beta"].clip(0.8, 2.2) * 12.0
        + (15.0 - passed["dd_from_high60_pct"].clip(0, 15)) * 1.2
        - (passed["vol_ratio"] - 1.4).abs() * 5.0
    ).round(2)
    return passed.sort_values("leader_score", ascending=False)


def enrich_with_special_db(
    candidates: pd.DataFrame, trade_date_str: str, special_db_path: Path = DEFAULT_SPECIAL_DB
) -> pd.DataFrame:
    """Enrich candidates with 炸板池剔除、龙虎榜机构席位净买入、同花顺热榜排名 from ths_special.duckdb."""
    if candidates.empty or not special_db_path.exists():
        return candidates

    con = duckdb.connect(str(special_db_path), read_only=True)
    try:
        broken = {
            r[0]
            for r in con.execute(
                "SELECT thscode FROM fact_limit_pool WHERE pool_type = 'limit_break' AND trade_date = ?",
                [trade_date_str],
            ).fetchall()
        }
        org_df = con.execute(
            """
            SELECT thscode, MAX(org_net_value) AS org_net_value, MAX(net_value) AS lhb_net_value
            FROM fact_dragon_tiger_stocks
            WHERE trade_date = ? AND board_type = 'all'
            GROUP BY thscode
            """,
            [trade_date_str],
        ).df()
        hot_df = con.execute(
            """
            SELECT thscode, MIN(rank) AS hot_rank
            FROM fact_hot_list
            WHERE snapshot_date = ? AND period = 'day'
            GROUP BY thscode
            """,
            [trade_date_str],
        ).df()
    finally:
        con.close()

    out = candidates[~candidates["thscode"].isin(broken)].copy()
    if not org_df.empty:
        out = out.merge(org_df, on="thscode", how="left")
        out["leader_score"] = (
            out["leader_score"] + np.where(out["org_net_value"].fillna(0) > 0, 8.0, 0.0)
        ).round(2)
    if not hot_df.empty:
        out = out.merge(hot_df, on="thscode", how="left")
        # Penalize extreme top-3 retail overcrowding, reward moderate rising attention (rank 10..80)
        out["leader_score"] = (
            out["leader_score"]
            + np.where(out["hot_rank"].between(10, 80), 4.0, 0.0)
            - np.where(out["hot_rank"] <= 3, 6.0, 0.0)
        ).round(2)

    return out.sort_values("leader_score", ascending=False)


def run_backtest_on_panel(panel: pd.DataFrame, params: FilterParams | None = None) -> dict[str, Any]:
    """Compare Naive Crash-Resilience vs 5-Gate True-Leader Strategy (+ T+1 Confirmation) across all crash days."""
    params = params or FilterParams()
    feat = compute_features(panel)
    if feat.empty:
        return {"ok": False, "reason": "Empty panel data"}

    daily_mkt = feat[["date", "mkt_median_pct", "stock_count"]].drop_duplicates().sort_values("date")
    crash_dates = daily_mkt[
        (daily_mkt["mkt_median_pct"] <= params.crash_median_threshold_pct) & (daily_mkt["stock_count"] >= 10)
    ]["date"].tolist()

    naive_records = []
    filtered_records = []
    confirmed_records = []

    for d in crash_dates:
        day_slice = feat[feat["date"] == d]
        # Baseline: naive pick of all stocks with alpha >= min_crash_alpha_pct
        naive = day_slice[day_slice["alpha_pct"] >= params.min_crash_alpha_pct]
        filtered = apply_true_leader_filters(day_slice, params)
        confirmed = filtered[filtered["rebound_confirmed_t1"].fillna(False)]

        if not naive.empty:
            naive_records.append(naive)
        if not filtered.empty:
            filtered_records.append(filtered)
        if not confirmed.empty:
            confirmed_records.append(confirmed)

    def _summarize(chunks: list[pd.DataFrame], col: str) -> dict[str, Any]:
        if not chunks:
            return {"sample_signals": 0, "mean_ret_pct": None, "median_ret_pct": None, "pos_rate_pct": None}
        cat = pd.concat(chunks, ignore_index=True).dropna(subset=[col])
        if cat.empty:
            return {"sample_signals": 0, "mean_ret_pct": None, "median_ret_pct": None, "pos_rate_pct": None}
        return {
            "sample_signals": int(len(cat)),
            "mean_ret_pct": round(float(cat[col].mean()), 2),
            "median_ret_pct": round(float(cat[col].median()), 2),
            "pos_rate_pct": round(float((cat[col] > 0).mean() * 100.0), 2),
        }

    return {
        "ok": True,
        "params": asdict(params),
        "crash_day_count": len(crash_dates),
        "crash_dates_sample": [str(d.date()) for d in crash_dates[-10:]],
        "comparison_10d_forward": {
            "naive_all_resilient": _summarize(naive_records, "fwd_10d_pct"),
            "five_gate_true_leader": _summarize(filtered_records, "fwd_10d_pct"),
            "five_gate_plus_t1_confirm": _summarize(confirmed_records, "fwd_t1_10d_pct"),
        },
    }


def load_panel_from_marketdb(market_db_path: Path, start_date: str, end_date: str | None = None) -> pd.DataFrame:
    if not market_db_path.exists():
        raise FileNotFoundError(f"market.duckdb not found at {market_db_path}")
    con = duckdb.connect(str(market_db_path), read_only=True)
    try:
        cnt = con.execute("SELECT COUNT(*) FROM v_daily_qfq").fetchone()[0]
        if cnt == 0:
            return pd.DataFrame()
        if end_date:
            return con.execute(
                """
                SELECT thscode, date, open, high, low, close, turnover
                FROM v_daily_qfq
                WHERE date >= ? AND date <= ?
                """,
                [start_date, end_date],
            ).df()
        return con.execute(
            """
            SELECT thscode, date, open, high, low, close, turnover
            FROM v_daily_qfq
            WHERE date >= ?
            """,
            [start_date],
        ).df()
    finally:
        con.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="A-Share Crash-Resilience -> Rebound-Leader Screener & Backtester"
    )
    parser.add_argument("--market-db", type=Path, default=DEFAULT_MARKET_DB)
    parser.add_argument("--special-db", type=Path, default=DEFAULT_SPECIAL_DB)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bt = sub.add_parser("backtest", help="Backtest Naive Resilience vs 5-Gate True-Leader across crash days")
    p_bt.add_argument("--start", default="2023-01-01", help="Backtest start date YYYY-MM-DD")
    p_bt.add_argument("--end", default=None, help="Optional backtest end date YYYY-MM-DD")
    p_bt.add_argument("--crash-threshold", type=float, default=-2.5)
    p_bt.add_argument("--output", type=Path, default=Path("/tmp/rs_backtest_report.json"))

    p_sc = sub.add_parser("screen", help="Screen True-Leader resilient stocks on a specific crash date")
    p_sc.add_argument("--crash-date", default=None, help="Target crash date YYYY-MM-DD (auto-detects latest if omitted)")
    p_sc.add_argument("--lookback-days", type=int, default=130)
    p_sc.add_argument("--top", type=int, default=30)
    p_sc.add_argument("--output", type=Path, default=Path("/tmp/rs_candidates.json"))

    args = parser.parse_args()
    if args.cmd == "backtest":
        panel = load_panel_from_marketdb(args.market_db, args.start, args.end)
        if panel.empty:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": "market.duckdb has 0 rows. Configure HITHINK_FINANCE_API_KEY and run `ths-hub sync-all` first.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            raise SystemExit(3)
        params = FilterParams(crash_median_threshold_pct=args.crash_threshold)
        report = run_backtest_on_panel(panel, params)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["saved_to"] = str(args.output)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.cmd == "screen":
        con = duckdb.connect(str(args.market_db), read_only=True)
        max_d = con.execute("SELECT MAX(date) FROM v_daily_qfq").fetchone()[0]
        con.close()
        if max_d is None:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": "market.duckdb has 0 rows. Configure HITHINK_FINANCE_API_KEY and run `ths-hub sync-all` first.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            raise SystemExit(3)
        end_dt = pd.to_datetime(args.crash_date) if args.crash_date else pd.to_datetime(max_d)
        start_str = str((end_dt - pd.Timedelta(days=args.lookback_days)).date())
        panel = load_panel_from_marketdb(args.market_db, start_str, str(end_dt.date()))
        feat = compute_features(panel)
        params = FilterParams()

        if args.crash_date:
            target_dt = pd.to_datetime(args.crash_date)
        else:
            daily_mkt = feat[["date", "mkt_median_pct"]].drop_duplicates().sort_values("date")
            crashes = daily_mkt[daily_mkt["mkt_median_pct"] <= params.crash_median_threshold_pct]
            target_dt = crashes["date"].iloc[-1] if not crashes.empty else feat["date"].max()

        day_slice = feat[feat["date"] == target_dt]
        candidates = apply_true_leader_filters(day_slice, params)
        candidates = enrich_with_special_db(candidates, str(target_dt.date()), args.special_db)

        cols = [
            c
            for c in [
                "thscode",
                "ret_pct",
                "alpha_pct",
                "clv",
                "vol_ratio",
                "upside_beta",
                "ret20_pre_pct",
                "dd_from_high60_pct",
                "org_net_value",
                "hot_rank",
                "leader_score",
            ]
            if c in candidates.columns
        ]
        top_df = candidates[cols].head(args.top)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        top_df.to_json(args.output, orient="records", force_ascii=False, indent=2)
        print(
            json.dumps(
                {
                    "ok": True,
                    "crash_date": str(target_dt.date()),
                    "mkt_median_pct": round(float(day_slice["mkt_median_pct"].iloc[0]), 2) if not day_slice.empty else None,
                    "total_passed": int(len(candidates)),
                    "output": str(args.output),
                    "top_candidates": json.loads(top_df.head(10).to_json(orient="records", force_ascii=False)),
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
