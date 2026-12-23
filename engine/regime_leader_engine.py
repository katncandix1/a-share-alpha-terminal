#!/usr/bin/env python3
"""A-Share 4-Regime Dynamic Leader Engine (全天候四象限领涨股量化筛选与回测引擎).

Aligns stock selection strictly with the active Market Regime:
  1. CRASH (大跌期):          逆势抗跌 + 历史上行高弹性 (Active absorption + Upside Beta >= 0.85)
  2. CHOP (震荡横盘期):       大盘横盘 + 个股重心持续上移 (High R^2 log-price slope + Higher-Lows consistency)
  3. SURGE (大涨启动日):      启动前已提前走强 + 当日继续领涨 (Pre-surge T-5..T-1 Lead Alpha + Surge-day front-runner)
  4. RALLY_DIVERGENCE (连涨分歧期): 首次分歧回调浅且缩量 + 调整后率先创新高 (Shallow low-vol pullback + First to 20d/60d high)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Literal

import duckdb
import numpy as np
import pandas as pd

import resilience_strategy as rs

RegimeType = Literal["CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"]

DEFAULT_MARKET_DB = Path("/home/antigravity/Financial-API/data/market.duckdb")
DEFAULT_SPECIAL_DB = Path("/home/antigravity/ths-quant-hub/data/ths_special.duckdb")


def _rolling_r2_and_slope(series: pd.Series, window: int = 10) -> tuple[pd.Series, pd.Series]:
    """Vectorized rolling OLS slope (% per day) and R^2 on log-prices over `window` bars."""
    y = np.log(series.replace(0, np.nan).to_numpy(dtype=float))
    n = len(y)
    slopes = np.full(n, np.nan)
    r2s = np.full(n, np.nan)
    if n < window:
        return pd.Series(slopes, index=series.index), pd.Series(r2s, index=series.index)

    x = np.arange(window, dtype=float)
    x_mean = x.mean()
    x_centered = x - x_mean
    s_xx = float(np.dot(x_centered, x_centered))

    windows = np.lib.stride_tricks.sliding_window_view(y, window_shape=window)
    y_means = windows.mean(axis=1, keepdims=True)
    y_centered = windows - y_means
    cov_xy = np.dot(y_centered, x_centered)
    slope_arr = cov_xy / s_xx
    s_yy = np.sum(y_centered * y_centered, axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        r2_arr = np.where(s_yy > 1e-12, (cov_xy * cov_xy) / (s_xx * s_yy), 0.0)

    slopes[window - 1 :] = slope_arr * 100.0
    r2s[window - 1 :] = np.clip(r2_arr, 0.0, 1.0)
    return pd.Series(slopes, index=series.index), pd.Series(r2s, index=series.index)


def classify_market_regime(mkt_df: pd.DataFrame) -> pd.DataFrame:
    """Classify each trading day into CRASH, SURGE, RALLY_DIVERGENCE, or CHOP.

    Input columns: ['date', 'mkt_median_pct'] sorted by date ascending.
    """
    m = mkt_df.sort_values("date").copy().reset_index(drop=True)
    m["mkt_cum5_pct"] = m["mkt_median_pct"].rolling(5, min_periods=3).sum()
    m["mkt_cum10_pct"] = m["mkt_median_pct"].rolling(10, min_periods=5).sum()
    m["mkt_pre5_cum_pct"] = m["mkt_median_pct"].shift(1).rolling(5, min_periods=3).sum()
    m["mkt_pos_days5"] = (m["mkt_median_pct"] > 0.3).rolling(5, min_periods=3).sum()

    regimes: list[str] = []
    for _, row in m.iterrows():
        r1 = float(row["mkt_median_pct"]) if pd.notna(row["mkt_median_pct"]) else 0.0
        cum5 = float(row["mkt_cum5_pct"]) if pd.notna(row["mkt_cum5_pct"]) else 0.0
        pre5 = float(row["mkt_pre5_cum_pct"]) if pd.notna(row["mkt_pre5_cum_pct"]) else 0.0
        pos5 = float(row["mkt_pos_days5"]) if pd.notna(row["mkt_pos_days5"]) else 0.0

        if r1 <= -2.0:
            regimes.append("CRASH")
        elif (pre5 >= 3.5 or cum5 >= 4.0) and (pos5 >= 3 or pre5 >= 4.5):
            # Market is in a multi-day sustained rally or its first divergence pause after rallying
            regimes.append("RALLY_DIVERGENCE")
        elif r1 >= 1.5:
            # Fresh market breakout / surge day
            regimes.append("SURGE")
        else:
            regimes.append("CHOP")

    m["regime"] = regimes
    return m


def compute_all_regime_features(panel: pd.DataFrame) -> pd.DataFrame:
    """Extend base features with C-vectorized Center-of-Gravity R^2, Lead-in Alpha, and First-Divergence metrics."""
    df = rs.compute_features(panel)
    if df.empty:
        return df

    def _roll_mean(col: str, win: int, min_p: int) -> pd.Series:
        return df.groupby("thscode")[col].rolling(win, min_periods=min_p).mean().reset_index(level=0, drop=True)

    def _roll_sum(col: str, win: int, min_p: int) -> pd.Series:
        return df.groupby("thscode")[col].rolling(win, min_periods=min_p).sum().reset_index(level=0, drop=True)

    def _roll_max(col: str, win: int, min_p: int) -> pd.Series:
        return df.groupby("thscode")[col].rolling(win, min_periods=min_p).max().reset_index(level=0, drop=True)

    def _roll_min(col: str, win: int, min_p: int) -> pd.Series:
        return df.groupby("thscode")[col].rolling(win, min_periods=min_p).min().reset_index(level=0, drop=True)

    # Classify market regime per date
    mkt_daily = df[["date", "mkt_median_pct"]].drop_duplicates().sort_values("date")
    mkt_reg = classify_market_regime(mkt_daily)
    df = df.merge(mkt_reg[["date", "regime", "mkt_cum5_pct", "mkt_cum10_pct", "mkt_pre5_cum_pct"]], on="date", how="left")

    # Daily Center of Gravity (Typical Price = (H + L + C) / 3)
    df["cog"] = (df["high"] + df["low"] + df["close"]) / 3.0
    df["log_cog"] = np.log(df["cog"].replace(0, np.nan))

    g = df.groupby("thscode", group_keys=False)
    df["high_lag1"] = g["high"].shift(1)
    df["close_lag1"] = g["close"].shift(1)
    df["ma5"] = _roll_mean("close", 5, 5)
    df["ma10"] = _roll_mean("close", 10, 10)
    df["high20_pre"] = _roll_max("high_lag1", 20, 10)

    # 1) Vectorized 10-day CoG log-linear OLS slope & R^2 using 10 shifted columns (0.01s for 1M rows!)
    g = df.groupby("thscode", group_keys=False)
    lag_cols = [g["log_cog"].shift(9 - k).to_numpy(dtype=float) for k in range(10)]
    y_mat = np.column_stack(lag_cols)  # shape (N, 10), chronological t-9 .. t
    x = np.arange(10, dtype=float)
    x_c = x - x.mean()
    s_xx = float(np.dot(x_c, x_c))
    y_mean = np.mean(y_mat, axis=1, keepdims=True)
    y_c = y_mat - y_mean
    cov_xy = np.dot(y_c, x_c)
    s_yy = np.sum(y_c * y_c, axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        df["cog_slope10_pct"] = (cov_xy / s_xx) * 100.0
        df["cog_r2_10"] = np.where(s_yy > 1e-12, np.clip((cov_xy * cov_xy) / (s_xx * s_yy), 0.0, 1.0), 0.0)
        nan_row = np.isnan(y_mat).any(axis=1)
        df.loc[nan_row, ["cog_slope10_pct", "cog_r2_10"]] = np.nan

    g = df.groupby("thscode", group_keys=False)
    df["higher_low"] = (df["low"] >= g["low"].shift(1) * 0.997).astype(float)
    df["higher_low_ratio10"] = _roll_mean("higher_low", 10, 8)
    df["ret10_pct"] = (df["close"] / g["close"].shift(10) - 1.0) * 100.0
    df["alpha10_pct"] = df["ret10_pct"] - df["mkt_cum10_pct"]

    df["ugly_distribution_day"] = ((df["ret_pct"] <= -4.0) & (df["vol_ratio"] >= 1.4)).astype(float)
    df["ugly_days10"] = _roll_sum("ugly_distribution_day", 10, 5)

    # 2) SURGE features: Pre-surge 5-day Lead Alpha (T-5 .. T-1)
    g = df.groupby("thscode", group_keys=False)
    df["pre5_ret_pct"] = (df["close_lag1"] / g["close"].shift(6) - 1.0) * 100.0
    df["pre5_alpha_pct"] = df["pre5_ret_pct"] - df["mkt_pre5_cum_pct"]
    df["pre1_above_ma20"] = df["close_lag1"] >= g["ma20"].shift(1)

    # 3) RALLY_DIVERGENCE features
    df["ret12_pre_pct"] = (df["close_lag1"] / g["close"].shift(13) - 1.0) * 100.0
    df["peak10_close"] = _roll_max("close_lag1", 10, 5)
    df["peak10_high"] = _roll_max("high_lag1", 10, 5)

    df["is_div_bar"] = (df["ret_pct"] < 0.3).astype(float)
    df["is_div_lag1"] = df.groupby("thscode")["is_div_bar"].shift(1)
    df["up_bar_turn_lag1"] = df.groupby("thscode")["turnover"].shift(1).where(df.groupby("thscode")["ret_pct"].shift(1) >= 1.0)
    df["div_bar_turn"] = np.where(df["ret_pct"] < 0.3, df["turnover"], np.nan)

    df["recent_up_peak_turn"] = _roll_max("up_bar_turn_lag1", 10, 2)
    df["recent_div_max_turn"] = _roll_max("div_bar_turn", 4, 1)
    df["div_vol_shrink_ratio"] = df["recent_div_max_turn"] / df["recent_up_peak_turn"].replace(0, np.nan)

    df["min_low3"] = _roll_min("low", 3, 1)
    df["max_pullback3_pct"] = (1.0 - df["min_low3"] / df["peak10_high"].replace(0, np.nan)) * 100.0
    df["had_recent_divergence"] = _roll_sum("is_div_lag1", 3, 1) >= 1.0
    df["breaks_new_high20"] = df["close"] >= df["high20_pre"] * 0.998

    return df


def screen_by_regime(
    df_day: pd.DataFrame,
    regime: RegimeType,
    *,
    min_adv20_yuan: float = 1.5e8,
) -> pd.DataFrame:
    """Screen a single day's cross-section using the exact rules of the active Market Regime."""
    if df_day.empty:
        return df_day

    if regime == "CRASH":
        params = rs.FilterParams(min_adv20_yuan=min_adv20_yuan)
        return rs.apply_true_leader_filters(df_day, params)

    if regime == "CHOP":
        # 大盘横盘震荡：个股重心持续上移（高 R^2 趋势斜率 + 低点不断抬升 + 无放量大阴线派发）
        cond = (
            (df_day["adv20_pre"] >= min_adv20_yuan)
            & (df_day["cog_slope10_pct"] >= 0.65)
            & (df_day["cog_r2_10"] >= 0.72)
            & (df_day["higher_low_ratio10"] >= 0.60)
            & (df_day["alpha10_pct"] >= 5.0)
            & (df_day["ugly_days10"].fillna(0) == 0)
            & (df_day["close"] >= df_day["ma10"])
            & (df_day["ma20"] >= df_day["ma60"] * 0.98)
            & (df_day["dd_from_high60_pct"] <= 12.0)
        )
        passed = df_day[cond].copy()
        if passed.empty:
            return passed
        passed["leader_score"] = (
            passed["cog_r2_10"] * 35.0
            + passed["cog_slope10_pct"].clip(0, 3.5) * 12.0
            + passed["higher_low_ratio10"] * 20.0
            + passed["alpha10_pct"].clip(0, 20) * 0.8
        ).round(2)
        return passed.sort_values("leader_score", ascending=False)

    if regime == "SURGE":
        # 大盘大涨启动日：启动前已提前走强（Pre-5d Lead Alpha） + 当天继续放量领涨（拒绝兑现阴线与后排跟风）
        cond = (
            (df_day["adv20_pre"] >= min_adv20_yuan)
            & (df_day["pre5_alpha_pct"] >= 3.5)
            & (df_day["pre5_ret_pct"] <= 35.0)
            & (df_day["pre1_above_ma20"].fillna(False))
            & (df_day["alpha_pct"] >= 2.5)
            & (df_day["ret_pct"] >= 3.5)
            & (df_day["clv"] >= 0.70)
            & (df_day["vol_ratio"] >= 1.0)
            & (df_day["vol_ratio"] <= 3.2)
            & (df_day["upside_beta"] >= 0.90)
        )
        passed = df_day[cond].copy()
        if passed.empty:
            return passed
        passed["leader_score"] = (
            passed["pre5_alpha_pct"].clip(0, 18) * 2.2
            + passed["alpha_pct"].clip(0, 10) * 3.2
            + passed["clv"] * 20.0
            + passed["upside_beta"].clip(0.9, 2.2) * 8.0
        ).round(2)
        return passed.sort_values("leader_score", ascending=False)

    if regime == "RALLY_DIVERGENCE":
        # 连续大涨与首次分歧：前期领涨 + 首次分歧回调幅度小且明显缩量 + 率先反包创阶段新高（或强承接不破MA10）
        cond = (
            (df_day["adv20_pre"] >= min_adv20_yuan)
            & (df_day["ret12_pre_pct"] >= 10.0)
            & (df_day["ret12_pre_pct"] <= 55.0)
            & (df_day["had_recent_divergence"].fillna(False))
            & (df_day["max_pullback3_pct"] <= 7.5)
            & (df_day["div_vol_shrink_ratio"].fillna(1.0) <= 0.80)
            & (df_day["close"] >= df_day["ma10"])
            & (df_day["breaks_new_high20"].fillna(False))
            & (df_day["clv"] >= 0.65)
        )
        passed = df_day[cond].copy()
        if passed.empty:
            return passed
        passed["leader_score"] = (
            (8.0 - passed["max_pullback3_pct"].clip(0, 8.0)) * 4.0
            + (1.0 - passed["div_vol_shrink_ratio"].clip(0.2, 1.0)) * 30.0
            + passed["ret_pct"].clip(0, 10.5) * 2.5
            + passed["clv"] * 15.0
        ).round(2)
        return passed.sort_values("leader_score", ascending=False)

    raise ValueError(f"Unsupported regime: {regime}")


def main() -> None:
    parser = argparse.ArgumentParser(description="A-Share 4-Regime Dynamic Leader Engine")
    parser.add_argument("--market-db", type=Path, default=DEFAULT_MARKET_DB)
    parser.add_argument("--special-db", type=Path, default=DEFAULT_SPECIAL_DB)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sc = sub.add_parser("screen", help="Auto-detect market regime (or override) and screen top leaders")
    p_sc.add_argument("--date", default=None, help="Target date YYYY-MM-DD (defaults to latest in market.duckdb)")
    p_sc.add_argument(
        "--regime",
        choices=["AUTO", "CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"],
        default="AUTO",
        help="Override market regime or AUTO-detect from market breadth",
    )
    p_sc.add_argument("--top", type=int, default=25)
    p_sc.add_argument("--output", type=Path, default=Path("/tmp/regime_leaders.json"))

    p_bt = sub.add_parser("backtest", help="Backtest all 4 regimes across historical market cycles")
    p_bt.add_argument("--start", default="2023-01-01")
    p_bt.add_argument("--end", default=None)
    p_bt.add_argument("--output", type=Path, default=Path("/tmp/regime_backtest.json"))

    args = parser.parse_args()
    if args.cmd == "screen":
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

        target_dt = pd.to_datetime(args.date) if args.date else pd.to_datetime(max_d)
        start_str = str((target_dt - pd.Timedelta(days=140)).date())
        panel = rs.load_panel_from_marketdb(args.market_db, start_str, str(target_dt.date()))
        feat = compute_all_regime_features(panel)
        day_slice = feat[feat["date"] == target_dt]
        if day_slice.empty:
            print(json.dumps({"ok": False, "error": f"No rows on {target_dt.date()}"}, ensure_ascii=False))
            raise SystemExit(2)

        detected_regime = str(day_slice["regime"].iloc[0])
        active_regime: RegimeType = detected_regime if args.regime == "AUTO" else args.regime  # type: ignore[assignment]
        candidates = screen_by_regime(day_slice, active_regime)
        candidates = rs.enrich_with_special_db(candidates, str(target_dt.date()), args.special_db)

        cols = [
            c
            for c in [
                "thscode",
                "ret_pct",
                "alpha_pct",
                "cog_slope10_pct",
                "cog_r2_10",
                "higher_low_ratio10",
                "pre5_alpha_pct",
                "max_pullback3_pct",
                "div_vol_shrink_ratio",
                "upside_beta",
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
                    "date": str(target_dt.date()),
                    "detected_regime": detected_regime,
                    "active_regime": active_regime,
                    "mkt_median_pct": round(float(day_slice["mkt_median_pct"].iloc[0]), 2),
                    "total_passed": int(len(candidates)),
                    "output": str(args.output),
                    "top_candidates": json.loads(top_df.head(10).to_json(orient="records", force_ascii=False)),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.cmd == "backtest":
        panel = rs.load_panel_from_marketdb(args.market_db, args.start, args.end)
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

        feat = compute_all_regime_features(panel)
        by_regime: dict[str, list[pd.DataFrame]] = {
            "CRASH": [],
            "CHOP": [],
            "SURGE": [],
            "RALLY_DIVERGENCE": [],
        }
        regime_day_counts: dict[str, int] = {k: 0 for k in by_regime}
        for dt, day_slice in feat.groupby("date"):
            reg = str(day_slice["regime"].iloc[0])
            if reg in by_regime:
                regime_day_counts[reg] += 1
                picked = screen_by_regime(day_slice, reg)  # type: ignore[arg-type]
                if not picked.empty:
                    by_regime[reg].append(picked)

        summary: dict[str, Any] = {}
        for reg, chunks in by_regime.items():
            if not chunks:
                summary[reg] = {"trading_days": regime_day_counts[reg], "signals": 0, "fwd_10d_mean_pct": None}
                continue
            cat = pd.concat(chunks, ignore_index=True).dropna(subset=["fwd_10d_pct"])
            summary[reg] = {
                "trading_days": regime_day_counts[reg],
                "signals": int(len(cat)),
                "fwd_10d_mean_pct": round(float(cat["fwd_10d_pct"].mean()), 2) if not cat.empty else None,
                "fwd_10d_win_rate_pct": round(float((cat["fwd_10d_pct"] > 0).mean() * 100.0), 2) if not cat.empty else None,
            }

        report = {"ok": True, "regimes": summary, "saved_to": str(args.output)}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
