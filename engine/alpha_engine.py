#!/usr/bin/env python3
"""Multi-Factor Beta-Neutralized Residual Alpha & Immediate-Breakout Engine (盘中30分钟 + 盘后日结).

Core Guarantees:
  1. 100% Zero *ST / ST / ＳＴ / 退市 stocks across every tab and historical archive.
  2. Strict Stronger-Than-Market rule on every trading day (zero stocks weaker than market/index).
  3. Five Core Pools (Desktop & Mobile Synced):
     - 四象限强股 (CRASH / CHOP / SURGE / RALLY_DIVERGENCE): Dual-Track Right-Side + Bottom-Volume Ignition
     - 盘中 (Intraday Top 5 + 30-min dynamic cumulative additions of new Top-5 buyable leaders)
     - 精选 (Today's Top 10 most buyable immediate & sustained leaders based strictly on T-1 close setup)
     - 昨日 (Persisted Yesterday's Top 10 featured picks + post-entry max gain & cumulative return)
     - 前日 (Persisted Day-Before-Yesterday's Top 10 featured picks + post-entry max gain & cumulative return)
  4. Per-Stock Rich Institutional Profile:
     - Official Tonghuashun Industry / Sub-Industry / Leading Concept Boards
     - Market-wide O'Neil RPS (RPS20 / RPS60 / RPS120)
     - Latest Quarter Revenue & Deducted Non-Recurring Net Profit (扣非净利润) YoY & Single-Quarter QoQ
     - 2027E & 2028E Institutional Consensus Forward PE
     - Synthesized Core Resilience / Leadership Reason + 底部放量 Red Alert + 25d Candlestick K-Line with Unfilled Gaps
"""

from __future__ import annotations

import json
import math
import os
import sys
from datetime import datetime, time as dtime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import numpy as np
import pandas as pd

HUB_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = HUB_ROOT / "scripts"
ENGINE_DIR = Path(__file__).resolve().parent
DEFAULT_MARKET_DB = Path("/home/antigravity/Financial-API/data/market.duckdb")
DEFAULT_SPECIAL_DB = HUB_ROOT / "data" / "ths_special.duckdb"
DEFAULT_CACHE_DIR = HUB_ROOT / "data" / "cache"

for _cand in (
    str(ENGINE_DIR),
    str(SCRIPTS_DIR),
    os.environ.get("FUYAO_SCRIPTS_DIR", ""),
    "/tmp/Financial-API/python/toolkit/fuyao/scripts",
    "/home/antigravity/Financial-API/python/toolkit/fuyao/scripts",
):
    if _cand and Path(_cand).exists() and _cand not in sys.path:
        sys.path.insert(0, _cand)

import enrichment_provider as ep  # noqa: E402
import fuyao_client as fc  # noqa: E402
import regime_leader_engine as rle  # noqa: E402
import resilience_strategy as rs  # noqa: E402

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

REGIME_META: dict[str, dict[str, str]] = {
    "CRASH": {
        "code": "CRASH",
        "label": "大盘大跌 · 逆势真抗跌",
        "short_label": "大跌抗跌",
        "benchmark_desc": "严格只选强于大盘个股 · 双轨制：①右侧高弹性(β+≥0.85)真抗跌领涨股 ∪ ②半年底(≤25%分位)爆量(≥2x & ≥3亿)突破MA20反转股",
        "core_formula": "轨道A: R_i > R_m & ε_i ≥ +2.5% & β+ ≥ 0.85 | 轨道B(底部爆量): 半年分位≤25% & 量比2~6.5x(额≥3亿) & 破MA20 & CLV≥0.72",
    },
    "CHOP": {
        "code": "CHOP",
        "label": "大盘震荡 · 重心持续上移",
        "short_label": "震荡慢牛",
        "benchmark_desc": "严格只选强于大盘个股 · 锁定10日重心拟合度 R²≥0.72、低点持续抬升、RPS走强且零放量派发阴线的机构控盘慢牛",
        "core_formula": "R_i > R_m & CoG_R²(10d) ≥ 0.72 & 10日累计纯残差 Σέ_i ≥ +5.0%",
    },
    "SURGE": {
        "code": "SURGE",
        "label": "大盘大涨 · 启动前已抢跑",
        "short_label": "大涨先锋",
        "benchmark_desc": "严格只选强于大盘个股 · 剥离高Beta被动普涨跟风，锁定启动前5日已具正残差抢跑且当日继续超额领涨的主线先锋",
        "core_formula": "R_i > R_m & Pre5d_ε ≥ +3.5% & 当日纯残差 ε_i ≥ +2.0% & CLV ≥ 0.70",
    },
    "RALLY_DIVERGENCE": {
        "code": "RALLY_DIVERGENCE",
        "label": "连续大涨 · 分歧后率先新高",
        "short_label": "连涨分歧",
        "benchmark_desc": "严格只选强于大盘个股 · 锁定首次分歧浅回撤(≤7.5%)明显缩量(≤0.80x)且调整后率先反包突破20日新高的二波龙头",
        "core_formula": "R_i > R_m & MaxPullback_3d ≤ 7.5% & 分歧缩量比 ≤ 0.80x & 率先创20日新高",
    },
}


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def limit_up_cap_pct(thscode: str) -> float:
    if thscode.startswith(("30", "68")):
        return 19.45
    if thscode.endswith(".BJ") or thscode.startswith(("8", "4", "9")):
        return 28.80
    return 9.62


def trading_session_state(now: datetime | None = None) -> dict[str, Any]:
    """Return current A-share market session status and intraday U-curve volume completion fraction."""
    now = now or shanghai_now()
    is_weekday = now.weekday() < 5
    t = now.time()

    morning_start, morning_end = dtime(9, 30), dtime(11, 30)
    afternoon_start, afternoon_end = dtime(13, 0), dtime(15, 0)
    auction_start = dtime(9, 15)

    if not is_weekday:
        return {
            "phase": "WEEKEND_CLOSED",
            "phase_label": "周末休市 · 盘后日结模式",
            "is_intraday": False,
            "cadence_label": "盘后每日更新 (15:35 / 17:45)",
            "elapsed_minutes": 240,
            "expected_vol_fraction": 1.0,
        }

    if morning_start <= t <= morning_end:
        mins = max(1, min(120, (now.hour * 60 + now.minute) - (9 * 60 + 30)))
        phase = "INTRADAY_MORNING"
        phase_label = "盘中连续竞价(早盘) · 每30分钟更新"
    elif morning_end < t < afternoon_start:
        mins = 120
        phase = "MIDDAY_BREAK"
        phase_label = "午间休市 · 保持11:30截面"
    elif afternoon_start <= t <= afternoon_end:
        mins = max(121, min(240, 120 + (now.hour * 60 + now.minute) - (13 * 60)))
        phase = "INTRADAY_AFTERNOON"
        phase_label = "盘中连续竞价(午盘) · 每30分钟更新"
    elif auction_start <= t < morning_start:
        return {
            "phase": "PRE_MARKET_AUCTION",
            "phase_label": "盘前集合竞价 · 09:30启动30分钟轮询",
            "is_intraday": True,
            "cadence_label": "盘中每30分钟更新",
            "elapsed_minutes": 5,
            "expected_vol_fraction": 0.06,
        }
    else:
        return {
            "phase": "POST_CLOSE",
            "phase_label": "盘后休市 · 日结全量核算模式",
            "is_intraday": False,
            "cadence_label": "盘后每日更新 (15:35 初结 / 17:45 龙虎榜终结)",
            "elapsed_minutes": 240,
            "expected_vol_fraction": 1.0,
        }

    u = mins / 240.0
    vol_frac = max(0.08, min(1.0, 0.68 * u + 0.32 * math.pow(u, 0.58)))
    return {
        "phase": phase,
        "phase_label": phase_label,
        "is_intraday": True,
        "cadence_label": "盘中每30分钟自动更新 (:00 / :30)",
        "elapsed_minutes": mins,
        "expected_vol_fraction": round(vol_frac, 4),
    }


def compute_ols_beta_and_residuals(df: pd.DataFrame) -> pd.DataFrame:
    """Add 60-day OLS Dual-Beta, Residual Alpha, Market-Wide RPS (20/60/120), and Bottom-Volume factor."""
    if df.empty:
        return df
    out = df.copy()

    def _roll_mean(col: str, win: int, min_p: int) -> pd.Series:
        return out.groupby("thscode")[col].rolling(win, min_periods=min_p).mean().reset_index(level=0, drop=True)

    def _roll_sum(col: str, win: int, min_p: int) -> pd.Series:
        return out.groupby("thscode")[col].rolling(win, min_periods=min_p).sum().reset_index(level=0, drop=True)

    def _roll_min(col: str, win: int, min_p: int) -> pd.Series:
        return out.groupby("thscode")[col].rolling(win, min_periods=min_p).min().reset_index(level=0, drop=True)

    def _roll_max(col: str, win: int, min_p: int) -> pd.Series:
        return out.groupby("thscode")[col].rolling(win, min_periods=min_p).max().reset_index(level=0, drop=True)

    g = out.groupby("thscode", group_keys=False)
    out["_ri1"] = g["ret_pct"].shift(1)
    out["_rm1"] = g["mkt_median_pct"].shift(1)
    valid = out["_ri1"].notna() & out["_rm1"].notna()
    out["_ri1"] = np.where(valid, out["_ri1"], np.nan)
    out["_rm1"] = np.where(valid, out["_rm1"], np.nan)
    out["_rim1"] = out["_ri1"] * out["_rm1"]
    out["_rm1_sq"] = out["_rm1"] * out["_rm1"]

    m_ri = _roll_mean("_ri1", 60, 20)
    m_rm = _roll_mean("_rm1", 60, 20)
    m_rim = _roll_mean("_rim1", 60, 20)
    m_rm2 = _roll_mean("_rm1_sq", 60, 20)

    cov_im = m_rim - m_ri * m_rm
    var_m = (m_rm2 - m_rm * m_rm).replace(0, np.nan)
    out["ols_beta"] = (cov_im / var_m).clip(0.15, 2.50).fillna(1.0)

    dn_mask = out["_rm1"] < -0.2
    out["_dn_ri"] = np.where(dn_mask, out["_ri1"], np.nan)
    out["_dn_rm"] = np.where(dn_mask, out["_rm1"], np.nan)
    dn_b = (_roll_mean("_dn_ri", 60, 8) / _roll_mean("_dn_rm", 60, 8).replace(0, np.nan)).clip(0.15, 2.50)

    out["downside_beta"] = dn_b.fillna(out["ols_beta"])
    out["upside_beta"] = out["upside_beta"].fillna(out["ols_beta"]).clip(0.15, 2.60)
    out["asymmetry_ratio"] = (out["upside_beta"] / out["downside_beta"].clip(lower=0.35)).round(2)

    eff_beta = np.where(
        out["mkt_median_pct"] >= 0,
        np.maximum(out["ols_beta"], out["upside_beta"] * 0.92),
        out["ols_beta"],
    )
    out["beta_contribution_pct"] = (eff_beta * out["mkt_median_pct"]).round(3)

    out["board_group"] = np.select(
        [
            out["thscode"].str.startswith("30"),
            out["thscode"].str.startswith("68"),
            out["thscode"].str.endswith(".BJ"),
            out["thscode"].str.endswith(".SH"),
        ],
        ["创业板", "科创板", "北交所", "沪市主板"],
        default="深市主板",
    )
    board_med = out.groupby(["date", "board_group"])["ret_pct"].transform("median")
    out["sector_effect_pct"] = ((board_med - out["mkt_median_pct"]) * 0.55).round(3)
    out["residual_alpha_pct"] = (out["ret_pct"] - out["beta_contribution_pct"] - out["sector_effect_pct"]).round(3)

    out["_res_lag1"] = out.groupby("thscode")["residual_alpha_pct"].shift(1)
    out["cum10_residual_pct"] = _roll_sum("residual_alpha_pct", 10, 5).round(2)
    out["pre5_residual_pct"] = _roll_sum("_res_lag1", 5, 3).round(2)

    # Market-wide O'Neil RPS (20-day, 60-day, 120-day cross-sectional return percentile 0..99.9)
    g2 = out.groupby("thscode", group_keys=False)
    out["ret_20d_now"] = (out["close"] / g2["close"].shift(20) - 1.0) * 100.0
    out["ret_60d_now"] = (out["close"] / g2["close"].shift(60) - 1.0) * 100.0
    out["ret_120d_now"] = (out["close"] / g2["close"].shift(120) - 1.0) * 100.0
    out["rps_20"] = (out.groupby("date")["ret_20d_now"].rank(pct=True) * 99.9).round(1)
    out["rps_60"] = (out.groupby("date")["ret_60d_now"].rank(pct=True) * 99.9).round(1)
    out["rps_120"] = (out.groupby("date")["ret_120d_now"].rank(pct=True) * 99.9).round(1)

    out["ma10"] = _roll_mean("close", 10, 5)
    out["ma20_slope"] = (out["ma20"] / g2["ma20"].shift(5).replace(0, np.nan)) - 1.0

    out["_close_lag1"] = g2["close"].shift(1)
    out["_min_close_5d"] = _roll_min("_close_lag1", 5, 2)
    out["_low120"] = _roll_min("low", 120, 40)
    out["_high120"] = _roll_max("high", 120, 40)
    out["_low60"] = _roll_min("low", 60, 30)

    span120 = (out["_high120"] - out["_low120"]).replace(0, np.nan)
    out["base_pos_120"] = ((out["_min_close_5d"] - out["_low120"]) / span120).clip(0.0, 1.0)
    out["dist_from_low60_pct"] = ((out["_min_close_5d"] / out["_low60"].replace(0, np.nan) - 1.0) * 100.0).clip(lower=0.0)

    out["is_bottom_volume"] = (
        (out["vol_ratio"].fillna(0) >= 1.50)
        & (out["ret_pct"].fillna(0) > 0.0)
        & (out["clv"].fillna(0) >= 0.55)
        & (out["ret20_pre_pct"].fillna(99.0) <= 16.0)
        & ((out["base_pos_120"].fillna(1.0) <= 0.48) | (out["dist_from_low60_pct"].fillna(99.0) <= 22.0))
    )
    return out


def extract_kline_and_unfilled_gaps(
    grp: pd.DataFrame,
    *,
    lookback_bars: int = 25,
    gap_window: int = 20,
) -> dict[str, Any]:
    """Extract 25-bar qfq candlestick K-line series and detect unfilled upward gaps today or within 20 trading days."""
    if grp is None or grp.empty:
        return {
            "kline_25d": [],
            "unfilled_gaps_20d": [],
            "has_unfilled_gap": False,
            "has_today_gap": False,
            "gap_count_20d": 0,
            "gap_badge_label": None,
            "gap_note": None,
        }

    bars = grp.tail(lookback_bars).reset_index(drop=True)
    kline_25d: list[dict[str, Any]] = []
    for _, row in bars.iterrows():
        dt_obj = pd.to_datetime(row["date"])
        kline_25d.append(
            {
                "d": dt_obj.strftime("%m-%d"),
                "full_d": str(dt_obj.date()),
                "o": round(float(row["open"]), 2),
                "h": round(float(row["high"]), 2),
                "l": round(float(row["low"]), 2),
                "c": round(float(row["close"]), 2),
            }
        )

    n = len(bars)
    gaps: list[dict[str, Any]] = []
    if n >= 2:
        start_k = max(1, n - gap_window)
        for k in range(start_k, n):
            prev_hi = float(bars.loc[k - 1, "high"])
            cur_lo = float(bars.loc[k, "low"])
            if prev_hi > 0 and cur_lo > prev_hi and (cur_lo - prev_hi) / prev_hi >= 0.0015 and (cur_lo - prev_hi) >= 0.01:
                sub_min_lo = float(bars.loc[k + 1 :, "low"].min()) if (k + 1 < n) else cur_lo
                eff_top = min(cur_lo, sub_min_lo)
                if eff_top > prev_hi and (eff_top - prev_hi) / prev_hi >= 0.0012 and (eff_top - prev_hi) >= 0.01:
                    days_ago = (n - 1) - k
                    is_today = days_ago == 0
                    intact = sub_min_lo >= (cur_lo - 1e-6)
                    dt_obj = pd.to_datetime(bars.loc[k, "date"])
                    gaps.append(
                        {
                            "bar_idx": int(k),
                            "date": dt_obj.strftime("%m-%d"),
                            "full_date": str(dt_obj.date()),
                            "days_ago": int(days_ago),
                            "is_today": bool(is_today),
                            "gap_bottom": round(prev_hi, 2),
                            "gap_top": round(eff_top, 2),
                            "raw_top": round(cur_lo, 2),
                            "gap_pct": round((eff_top - prev_hi) / prev_hi * 100.0, 2),
                            "intact": bool(intact),
                        }
                    )

    has_gap = len(gaps) > 0
    has_today = any(g["is_today"] for g in gaps)
    badge_label = None
    gap_note = None
    if has_gap:
        latest_g = gaps[-1]
        if has_today:
            badge_label = "当日跳空缺口"
            prefix = f"当日跳空未补 [{latest_g['gap_bottom']:.2f}~{latest_g['gap_top']:.2f}] (+{latest_g['gap_pct']:.2f}%)"
        else:
            badge_label = f"{latest_g['days_ago']}日前未补缺口" if latest_g["days_ago"] <= 5 else "20日未补缺口"
            st_txt = "完全未补" if latest_g["intact"] else "回踩未补完"
            prefix = f"{latest_g['date']} 跳空{st_txt} [{latest_g['gap_bottom']:.2f}~{latest_g['gap_top']:.2f}]"
        suffix = f" · 20日内共{len(gaps)}个未补缺口" if len(gaps) > 1 else ""
        gap_note = prefix + suffix

    return {
        "kline_25d": kline_25d,
        "unfilled_gaps_20d": gaps,
        "has_unfilled_gap": has_gap,
        "has_today_gap": has_today,
        "gap_count_20d": len(gaps),
        "gap_badge_label": badge_label,
        "gap_note": gap_note,
    }


def ensure_snapshot_schema(special_db_path: Path = DEFAULT_SPECIAL_DB) -> None:
    special_db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(special_db_path))
    try:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS web_alpha_snapshots (
                snapshot_id VARCHAR PRIMARY KEY,
                snapshot_time TIMESTAMPTZ NOT NULL,
                trade_date VARCHAR NOT NULL,
                update_kind VARCHAR NOT NULL,
                detected_regime VARCHAR NOT NULL,
                mkt_median_pct DOUBLE,
                payload_json JSON NOT NULL
            );
            CREATE TABLE IF NOT EXISTS web_scheduler_logs (
                run_at TIMESTAMPTZ NOT NULL,
                job_type VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                detail VARCHAR
            );
            CREATE TABLE IF NOT EXISTS web_shared_watchlist (
                thscode VARCHAR PRIMARY KEY,
                name VARCHAR,
                regime VARCHAR,
                added_at TIMESTAMPTZ NOT NULL
            );
            """
        )
    finally:
        con.close()


def _load_symbol_names(market_db_path: Path, special_db_path: Path) -> dict[str, str]:
    names: dict[str, str] = {}
    if market_db_path.exists():
        con = duckdb.connect(str(market_db_path), read_only=True)
        try:
            for code, nm in con.execute("SELECT thscode, name FROM dim_symbol WHERE name IS NOT NULL").fetchall():
                names[code] = nm
        except Exception:
            pass
        finally:
            con.close()
    if special_db_path.exists():
        con = duckdb.connect(str(special_db_path), read_only=True)
        try:
            for tbl in ("fact_limit_pool", "fact_hot_list", "fact_dragon_tiger_stocks"):
                try:
                    for code, nm in con.execute(
                        f"SELECT DISTINCT thscode, name FROM {tbl} WHERE thscode IS NOT NULL AND name IS NOT NULL"
                    ).fetchall():
                        names.setdefault(code, nm)
                except Exception:
                    pass
        finally:
            con.close()
    return names


def screen_bottom_ignition_track(day_df: pd.DataFrame, regime: str) -> pd.DataFrame:
    """Track B: Bottom-Reversal Institutional Volume Ignition (底部爆量逆势起爆通道)."""
    if day_df is None or day_df.empty:
        return pd.DataFrame()
    min_alpha = 5.0 if regime == "CRASH" else 3.5
    cond = (
        (day_df["base_pos_120"].fillna(1.0) <= 0.25)
        & (day_df["dist_from_low60_pct"].fillna(99.0) <= 15.0)
        & (day_df["ret20_pre_pct"].fillna(99.0).between(-10.0, 12.0))
        & (day_df["close"] >= day_df["ma20"] * 1.015)
        & (day_df["vol_ratio"].fillna(0.0).between(2.00, 6.50))
        & (day_df["turnover"].fillna(0.0) >= 3.0e8)
        & (day_df["ret_pct"].fillna(0.0).between(2.5, 20.6))
        & (day_df["alpha_pct"].fillna(0.0) >= min_alpha)
        & (day_df["residual_alpha_pct"].fillna(0.0) >= 3.0)
        & (day_df["clv"].fillna(0.0) >= 0.72)
    )
    tb = day_df[cond].copy()
    if tb.empty:
        return tb
    tb["leader_score"] = (
        tb["alpha_pct"].clip(0, 14) * 2.8
        + tb["clv"] * 22.0
        + tb["vol_ratio"].clip(2.0, 5.0) * 4.5
        + (25.0 - (tb["base_pos_120"] * 100.0).clip(0, 25)) * 0.65
    ).round(2)
    tb["is_bottom_ignition"] = True
    tb["is_bottom_volume"] = True
    return tb


def _screen_buyable_immediate_upside_pool(
    day_df: pd.DataFrame,
    feat_up_to_day: pd.DataFrame,
    special_db_path: Path,
    top_n: int = 10,
    *,
    mode: str = "t1_featured",
) -> tuple[pd.DataFrame, dict[str, dict[str, Any]]]:
    """Select 100%-tradable stocks with highest immediate T+1 & multi-day sustained upside (anti-climax launchpad model)."""
    if day_df.empty:
        return pd.DataFrame(), {}

    mkt_med = float(day_df["mkt_median_pct"].iloc[0])
    mkt_mean = float(day_df["mkt_mean_pct"].iloc[0])
    bench = max(mkt_med, mkt_mean)
    caps = day_df["thscode"].astype(str).map(limit_up_cap_pct)
    ma10_col = day_df["ma10"] if "ma10" in day_df.columns else day_df["ma20"]
    slope_col = day_df["ma20_slope"].fillna(0.0) if "ma20_slope" in day_df.columns else pd.Series(0.0, index=day_df.index)

    if mode == "intraday":
        # Intraday Top 5 most buyable right now: strong breakout or bottom-ignition before limit-up seal
        cond = (
            (day_df["ret_pct"] > max(bench + 1.2, 0.8))
            & (day_df["ret_pct"] <= 7.8)
            & (day_df["ret_pct"] < caps - 0.50)
            & (day_df["residual_alpha_pct"].fillna(0.0) >= 1.2)
            & (day_df["clv"].fillna(0.0) >= 0.78)
            & (day_df["close"] >= ma10_col)
            & (day_df["close"] >= day_df["ma20"])
            & (day_df["adv20_pre"].fillna(0.0) >= 2.0e8)
            & (day_df["turnover"].fillna(0.0) >= 2.0e8)
            & (day_df["vol_ratio"].fillna(0.0).between(1.10, 4.50))
            & (day_df["ret20_pre_pct"].fillna(0.0).between(-6.0, 18.0))
            & (day_df["downside_beta"].fillna(1.0) <= 1.20)
            & (
                (day_df["rps_60"].fillna(50.0) >= 75.0)
                | (day_df["rps_20"].fillna(50.0) >= 80.0)
                | (day_df["is_bottom_volume"].fillna(False))
            )
        )
    else:
        # T-1 Featured Top 10: Anti-climax institutional trend-launchpad (empirically maximizes T+1 & 3d continuation)
        cond = (
            (day_df["ret_pct"] > max(bench + 0.8, 0.5))
            & (day_df["ret_pct"] <= 6.2)  # Reject overextended +7~9.8% climax spikes prone to T+1 profit-taking
            & (day_df["ret_pct"] < caps - 0.50)
            & (day_df["residual_alpha_pct"].fillna(0.0) >= 0.8)
            & (day_df["cum10_residual_pct"].fillna(0.0) >= 2.5)
            & (day_df["clv"].fillna(0.0) >= 0.75)
            & (day_df["close"] >= ma10_col)
            & (ma10_col >= day_df["ma20"] * 0.995)
            & (slope_col >= 0.0)
            & (day_df["adv20_pre"].fillna(0.0) >= 2.2e8)
            & (day_df["vol_ratio"].fillna(0.0).between(1.05, 2.65))
            & (day_df["ret20_pre_pct"].fillna(0.0).between(-3.0, 16.5))
            & (day_df["downside_beta"].fillna(1.0) <= 1.15)
            & (day_df["rps_60"].fillna(50.0) >= 72.0)
        )

    cand = day_df[cond].copy()
    if len(cand) < top_n:
        cond_fb = (
            (day_df["ret_pct"] > max(bench + 0.6, 0.3))
            & (day_df["ret_pct"] <= (7.8 if mode == "intraday" else 7.0))
            & (day_df["ret_pct"] < caps - 0.45)
            & (day_df["residual_alpha_pct"].fillna(0.0) >= 0.6)
            & (day_df["clv"].fillna(0.0) >= 0.68)
            & (day_df["close"] >= day_df["ma20"])
            & (day_df["adv20_pre"].fillna(0.0) >= 1.6e8)
            & (day_df["vol_ratio"].fillna(0.0).between(0.95, 3.5))
            & (day_df["ret20_pre_pct"].fillna(0.0).between(-6.0, 20.0))
        )
        cand = day_df[cond_fb].copy()
    if cand.empty:
        return pd.DataFrame(), {}

    d_str = str(pd.to_datetime(day_df["date"].iloc[0]).date())
    sweet_target = 4.0 if mode == "intraday" else 3.2
    cand["leader_score"] = (
        cand["clv"] * 28.0
        + cand["cog_r2_10"].fillna(0.55) * 22.0
        + cand["asymmetry_ratio"].clip(0.8, 2.5) * 10.0
        + cand["rps_60"].fillna(50.0) * 0.22
        + cand["cum10_residual_pct"].fillna(0.0).clip(0, 12) * 1.4
        + np.where(cand["is_bottom_volume"].fillna(False), 5.5, 0.0)
        - (cand["ret_pct"] - sweet_target).abs() * 2.2
        - cand["downside_beta"].fillna(1.0).clip(0.4, 1.5) * 8.0
    ).round(2)
    cand = rs.enrich_with_special_db(cand, d_str, special_db_path)
    if cand.empty:
        return pd.DataFrame(), {}

    cand = cand.sort_values("leader_score", ascending=False).head(max(top_n * 3, 30)).copy()
    c_codes = set(cand["thscode"].astype(str))
    c_hist = feat_up_to_day[feat_up_to_day["thscode"].isin(c_codes)].sort_values(["thscode", "date"])
    gap_map: dict[str, dict[str, Any]] = {
        str(cd): extract_kline_and_unfilled_gaps(grp) for cd, grp in c_hist.groupby("thscode")
    }
    gap_pts = cand["thscode"].astype(str).map(
        lambda c: 4.5 if gap_map.get(c, {}).get("has_today_gap") else (3.0 if gap_map.get(c, {}).get("has_unfilled_gap") else 0.0)
    )
    cand["final_alpha_score"] = (cand["leader_score"] + gap_pts).round(2)
    cand = cand.sort_values("final_alpha_score", ascending=False).head(top_n).copy()
    cand["is_bottom_ignition"] = (
        cand["is_bottom_volume"].fillna(False)
        & (cand["base_pos_120"].fillna(1.0) <= 0.25)
        & (cand["vol_ratio"].fillna(0.0) >= 2.0)
    )
    return cand, gap_map


def _serialize_stock_item(
    rank_idx: int,
    r: pd.Series,
    name_map: dict[str, str],
    g_info: dict[str, Any],
    board_maps: dict[str, Any],
    board_stats: dict[str, dict[str, Any]],
    fin_map: dict[str, dict[str, Any]],
    eps_map: dict[str, dict[str, Any]],
    raw_px_map: dict[str, float],
    cat_map: dict[str, dict[str, Any]],
    mkt_ret_pct: float,
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    code = str(r["thscode"])
    is_ign = bool(r.get("is_bottom_ignition", False))
    is_bvol = bool(r.get("is_bottom_volume", False)) or is_ign
    vr_val = round(float(r["vol_ratio"]), 2) if pd.notna(r.get("vol_ratio")) else 1.0
    turn_yi = round(float(r.get("turnover", 0.0)) / 1e8, 2) if pd.notna(r.get("turnover")) else 0.0
    bvol_note = None
    if is_bvol:
        d60 = round(float(r["dist_from_low60_pct"]), 1) if pd.notna(r.get("dist_from_low60_pct")) else 0.0
        b120 = int(round(float(r["base_pos_120"]) * 100)) if pd.notna(r.get("base_pos_120")) else 0
        if is_ign:
            bvol_note = f"底部爆量起爆通道 · 半年分位 {b120}% · 距60日底 +{d60}% · 爆量 {vr_val}x ({turn_yi}亿)"
        else:
            bvol_note = f"距60日底 +{d60}% · 半年分位 {b120}% · 放量 {vr_val}x"

    sec_info = ep.resolve_stock_ths_sector(code, board_maps, board_stats, fallback_board=str(r.get("board_group", "")))
    fin_info = fin_map.get(code) or {}
    pe_info = ep.compute_forward_pe_fields(raw_px_map.get(code) or float(r["close"]), eps_map.get(code))
    cat_info = cat_map.get(code) or {}

    rps20 = round(float(r["rps_20"]), 1) if pd.notna(r.get("rps_20")) else 50.0
    rps60 = round(float(r["rps_60"]), 1) if pd.notna(r.get("rps_60")) else 50.0
    rps120 = round(float(r["rps_120"]), 1) if pd.notna(r.get("rps_120")) else 50.0

    item: dict[str, Any] = {
        "rank": rank_idx,
        "thscode": code,
        "name": name_map.get(code, code),
        "board_group": str(r.get("board_group", "")),
        "ths_sector_label": sec_info["ths_sector_label"],
        "ths_industry": sec_info["ths_industry"],
        "ths_concepts": sec_info["ths_concepts"],
        "best_board_name": sec_info["best_board_name"],
        "best_board_ret_pct": sec_info["best_board_ret_pct"],
        "close": round(float(r["close"]), 2),
        "ret_pct": round(float(r["ret_pct"]), 2),
        "ols_beta": round(float(r["ols_beta"]), 2),
        "upside_beta": round(float(r["upside_beta"]), 2),
        "downside_beta": round(float(r["downside_beta"]), 2),
        "asymmetry_ratio": round(float(r["asymmetry_ratio"]), 2),
        "beta_contribution_pct": round(float(r["beta_contribution_pct"]), 2),
        "sector_effect_pct": round(float(r["sector_effect_pct"]), 2),
        "residual_alpha_pct": round(float(r["residual_alpha_pct"]), 2),
        "cum10_residual_pct": round(float(r["cum10_residual_pct"]), 2) if pd.notna(r.get("cum10_residual_pct")) else 0.0,
        "pre5_residual_pct": round(float(r["pre5_residual_pct"]), 2) if pd.notna(r.get("pre5_residual_pct")) else 0.0,
        "rps_20": rps20,
        "rps_60": rps60,
        "rps_120": rps120,
        "clv": round(float(r["clv"]), 2),
        "vol_ratio": vr_val,
        "turnover_yi": turn_yi,
        "adv20_yi": round(float(r["adv20_pre"]) / 1e8, 2) if pd.notna(r.get("adv20_pre")) else 0.0,
        "cog_r2_10": round(float(r["cog_r2_10"]), 2) if pd.notna(r.get("cog_r2_10")) else None,
        "max_pullback3_pct": round(float(r["max_pullback3_pct"]), 2) if pd.notna(r.get("max_pullback3_pct")) else None,
        "div_vol_shrink_ratio": round(float(r["div_vol_shrink_ratio"]), 2) if pd.notna(r.get("div_vol_shrink_ratio")) else None,
        "org_net_yi": cat_info.get("org_net_yi") if cat_info.get("org_net_yi") is not None else (round(float(r["org_net_value"]) / 1e8, 2) if pd.notna(r.get("org_net_value")) else None),
        "hot_rank": int(r["hot_rank"]) if pd.notna(r.get("hot_rank")) else None,
        "fin_report": fin_info.get("report_label") or "最新季",
        "rev_yoy_pct": fin_info.get("rev_yoy_pct"),
        "rev_qoq_pct": fin_info.get("rev_qoq_pct"),
        "deduct_yoy_pct": fin_info.get("deduct_yoy_pct"),
        "deduct_qoq_pct": fin_info.get("deduct_qoq_pct"),
        "pe_2027e": pe_info.get("pe_2027e"),
        "pe_2028e": pe_info.get("pe_2028e"),
        "pe_org_cnt": pe_info.get("pe_org_cnt", 0),
        "is_bottom_volume": is_bvol,
        "is_bottom_ignition": is_ign,
        "bottom_vol_note": bvol_note,
        "has_unfilled_gap": g_info["has_unfilled_gap"],
        "has_today_gap": g_info["has_today_gap"],
        "gap_count_20d": g_info["gap_count_20d"],
        "gap_badge_label": g_info["gap_badge_label"],
        "gap_note": g_info["gap_note"],
        "unfilled_gaps_20d": g_info["unfilled_gaps_20d"],
        "kline_25d": g_info["kline_25d"],
        "score": round(float(r.get("final_alpha_score", r.get("leader_score", 80.0))), 1),
    }
    item["core_resilience_reason"] = ep.synthesize_core_resilience_reason(
        item, sec_info, fin_info, pe_info, cat_info, mkt_ret_pct
    )
    if extra_fields:
        item.update(extra_fields)
    return item


def _update_intraday_top5_cumulative(
    cache_dir: Path,
    trade_date_str: str,
    live_top5_items: list[dict[str, Any]],
    latest_day_lookup: dict[str, pd.Series],
    is_intraday: bool,
) -> dict[str, Any]:
    """Maintain today's Top 5 most buyable stocks and cumulatively append new Top-5 entrants across 30-min updates."""
    state_file = cache_dir / "intraday_picks_state.json"
    now_hhmm = shanghai_now().strftime("%H:%M")
    slot_tag = now_hhmm if is_intraday else "收盘定格"

    saved_date = ""
    saved_entries: list[dict[str, Any]] = []
    if state_file.exists():
        try:
            doc = json.loads(state_file.read_text(encoding="utf-8"))
            saved_date = str(doc.get("trade_date") or "")
            saved_entries = doc.get("entries") or []
        except Exception:
            saved_entries = []

    if saved_date != trade_date_str:
        saved_entries = []

    live_top5_codes = {x["thscode"] for x in live_top5_items}
    live_by_code = {x["thscode"]: x for x in live_top5_items}
    existing_by_code = {x["thscode"]: x for x in saved_entries if x.get("thscode")}

    updated_entries: list[dict[str, Any]] = []
    is_first_init = len(existing_by_code) == 0

    # 1. Refresh existing entries from earlier 30m slots today
    for code, old_ent in existing_by_code.items():
        entry_px = float(old_ent.get("entry_price") or old_ent.get("close") or 0.0)
        added_slot = str(old_ent.get("added_slot") or "09:34 首发")
        is_init = bool(old_ent.get("is_initial_top5", True))
        if code in live_by_code:
            base = dict(live_by_code[code])
        else:
            row_now = latest_day_lookup.get(code)
            base = dict(old_ent)
            if row_now is not None:
                base["close"] = round(float(row_now["close"]), 2)
                base["ret_pct"] = round(float(row_now["ret_pct"]), 2)
        cur_px = float(base.get("close") or entry_px)
        since_pct = round(((cur_px / entry_px) - 1.0) * 100.0, 2) if entry_px > 0 else 0.0
        base.update(
            {
                "entry_price": round(entry_px, 2),
                "since_entry_pct": since_pct,
                "added_slot": added_slot,
                "is_initial_top5": is_init,
                "is_current_top5": code in live_top5_codes,
                "is_newly_added": not is_init,
            }
        )
        updated_entries.append(base)

    # 2. Append any brand-new Top 5 stocks discovered on this 30-min update
    newly_added_count = 0
    for item in live_top5_items:
        code = item["thscode"]
        if code not in existing_by_code:
            ent = dict(item)
            px = float(ent["close"])
            ent.update(
                {
                    "entry_price": round(px, 2),
                    "since_entry_pct": 0.0,
                    "added_slot": f"{slot_tag} 首发Top5" if is_first_init else f"{now_hhmm} 新增必买",
                    "is_initial_top5": is_first_init,
                    "is_current_top5": True,
                    "is_newly_added": not is_first_init,
                }
            )
            updated_entries.append(ent)
            if not is_first_init:
                newly_added_count += 1

    # Order: current active Top 5 first (by score desc), followed by earlier intraday additions (by score desc)
    updated_entries.sort(key=lambda x: (1 if x.get("is_current_top5") else 0, float(x.get("score", 0))), reverse=True)
    for idx, ent in enumerate(updated_entries, start=1):
        ent["rank"] = idx

    cache_dir.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(
            {
                "trade_date": trade_date_str,
                "updated_at": shanghai_now().strftime("%Y-%m-%d %H:%M:%S CST"),
                "entries": updated_entries,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return {
        "trade_date": trade_date_str,
        "current_top5_count": min(5, len(live_top5_items)),
        "total_cumulative_count": len(updated_entries),
        "newly_added_count": newly_added_count,
        "items": updated_entries,
    }


def _build_and_persist_featured_top10_archives(
    cache_dir: Path,
    feat: pd.DataFrame,
    sorted_trade_dates: list[pd.Timestamp],
    special_db_path: Path,
    name_map: dict[str, str],
    st_codes: set[str],
    board_maps: dict[str, Any],
    fin_map_getter: Any,
    eps_map: dict[str, dict[str, Any]],
    raw_px_map: dict[str, float],
) -> dict[str, dict[str, Any]]:
    """Build & persist 今日精选(10), 昨日精选(10), 前日精选(10), each selected strictly from its previous trading day (D_{k-1})."""
    archive_file = cache_dir / "featured_top10_archive.json"
    saved_archive: dict[str, dict[str, Any]] = {}
    if archive_file.exists():
        try:
            loaded = json.loads(archive_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                saved_archive = loaded
        except Exception:
            saved_archive = {}

    if len(sorted_trade_dates) < 4:
        return {"today": {"items": []}, "yesterday": {"items": []}, "day_before": {"items": []}}

    end_dt = sorted_trade_dates[-1]
    latest_df = feat[feat["date"] == end_dt].set_index("thscode")

    # Target slots: today = D[-1] (selected from D[-2]), yesterday = D[-2] (from D[-3]), day_before = D[-3] (from D[-4])
    slot_defs = [
        ("today", "今日精选", sorted_trade_dates[-1], sorted_trade_dates[-2]),
        ("yesterday", "昨日精选", sorted_trade_dates[-2], sorted_trade_dates[-3]),
        ("day_before", "前日精选", sorted_trade_dates[-3], sorted_trade_dates[-4]),
    ]

    result_buckets: dict[str, dict[str, Any]] = {}
    archive_dirty = False

    for slot_key, slot_title, target_dt, basis_dt in slot_defs:
        target_d_str = str(pd.to_datetime(target_dt).date())
        basis_d_str = str(pd.to_datetime(basis_dt).date())

        # Check if target_d_str was already permanently archived with schema_ver==2 (preserve yesterday/day_before picks!)
        archived_entry = saved_archive.get(target_d_str)
        if (
            archived_entry
            and archived_entry.get("schema_ver") == 2
            and isinstance(archived_entry.get("picks"), list)
            and len(archived_entry["picks"]) >= 5
        ):
            pick_records = archived_entry["picks"]
        else:
            # Select Top 10 strictly using data up through basis_dt (previous trading day!) — ZERO future leakage
            basis_day_df = feat[feat["date"] == basis_dt].copy()
            basis_day_df["stock_name"] = basis_day_df["thscode"].map(lambda c: name_map.get(str(c), str(c)))
            basis_non_st = basis_day_df[
                ~basis_day_df.apply(lambda r: ep.is_st_or_delisting(str(r["thscode"]), str(r["stock_name"]), st_codes), axis=1)
            ].copy()
            feat_up_to_basis = feat[feat["date"] <= basis_dt]
            picked_10, _ = _screen_buyable_immediate_upside_pool(
                basis_non_st, feat_up_to_basis, special_db_path, top_n=10, mode="t1_featured"
            )
            pick_records = [
                {
                    "thscode": str(r["thscode"]),
                    "entry_ref_close": round(float(r["close"]), 2),
                    "basis_ret_pct": round(float(r["ret_pct"]), 2),
                    "basis_score": round(float(r["final_alpha_score"]), 1),
                }
                for _, r in picked_10.iterrows()
            ]
            saved_archive[target_d_str] = {
                "schema_ver": 2,
                "target_date": target_d_str,
                "basis_date": basis_d_str,
                "picks": pick_records,
            }
            archive_dirty = True

        p_codes = [p["thscode"] for p in pick_records if not ep.is_st_or_delisting(p["thscode"], name_map.get(p["thscode"]), st_codes)]
        fin_sub = fin_map_getter(p_codes)

        basis_full_day = feat[feat["date"] == basis_dt]
        basis_slice = basis_full_day[basis_full_day["thscode"].isin(p_codes)].set_index("thscode")
        target_slice = feat[(feat["date"] == target_dt) & (feat["thscode"].isin(p_codes))].set_index("thscode")
        forward_slice = feat[(feat["date"] >= target_dt) & (feat["date"] <= end_dt) & (feat["thscode"].isin(p_codes))]
        max_high_by_code = forward_slice.groupby("thscode")["high"].max().to_dict() if not forward_slice.empty else {}

        # Compute board stats on basis_dt (T-1 selection day) so core_resilience_reason accurately explains T-1 selection
        basis_ret_map = {str(c): float(v) for c, v in basis_full_day.set_index("thscode")["ret_pct"].dropna().to_dict().items()}
        basis_b_stats = ep.compute_board_daily_returns(board_maps, basis_ret_map)
        cats = ep.load_special_catalysts(special_db_path, basis_d_str)
        mkt_med_basis = float(basis_full_day["mkt_median_pct"].iloc[0]) if not basis_full_day.empty else 0.0

        items_out: list[dict[str, Any]] = []
        for rk, rec in enumerate(pick_records, start=1):
            cd = rec["thscode"]
            if ep.is_st_or_delisting(cd, name_map.get(cd), st_codes):
                continue
            basis_row = basis_slice.loc[cd] if cd in basis_slice.index else (latest_df.loc[cd] if cd in latest_df.index else None)
            if basis_row is None:
                continue
            if isinstance(basis_row, pd.DataFrame):
                basis_row = basis_row.iloc[-1]
            row_series = basis_row.copy()
            row_series["thscode"] = cd
            row_series["final_alpha_score"] = rec.get("basis_score", 88.0)

            hist_grp = feat[(feat["date"] <= end_dt) & (feat["thscode"] == cd)].sort_values("date")
            g_info = extract_kline_and_unfilled_gaps(hist_grp)

            entry_px = float(rec["entry_ref_close"])
            latest_row = latest_df.loc[cd] if cd in latest_df.index else None
            if isinstance(latest_row, pd.DataFrame):
                latest_row = latest_row.iloc[-1]
            cur_px = float(latest_row["close"]) if latest_row is not None else entry_px
            today_ret = float(latest_row["ret_pct"]) if latest_row is not None else 0.0
            day1_ret = float(target_slice.loc[cd]["ret_pct"]) if cd in target_slice.index else 0.0
            max_hi = float(max_high_by_code.get(cd, cur_px))
            max_gain_pct = round(((max_hi / entry_px) - 1.0) * 100.0, 2) if entry_px > 0 else 0.0
            cum_hold_pct = round(((cur_px / entry_px) - 1.0) * 100.0, 2) if entry_px > 0 else 0.0

            extra = {
                "close": round(cur_px, 2),
                "ret_pct": round(today_ret, 2),
                "target_date": target_d_str,
                "basis_date": basis_d_str,
                "entry_ref_close": round(entry_px, 2),
                "basis_ret_pct": round(float(rec.get("basis_ret_pct", 0.0)), 2),
                "day1_ret_pct": round(day1_ret, 2),
                "max_gain_pct": max_gain_pct,
                "hold_cum_pct": cum_hold_pct,
            }
            items_out.append(
                _serialize_stock_item(
                    rk,
                    row_series,
                    name_map,
                    g_info,
                    board_maps,
                    basis_b_stats,
                    fin_sub,
                    eps_map,
                    raw_px_map,
                    cats,
                    mkt_med_basis,
                    extra_fields=extra,
                )
            )

        avg_cum = round(sum(x["hold_cum_pct"] for x in items_out) / len(items_out), 2) if items_out else 0.0
        avg_max = round(sum(x["max_gain_pct"] for x in items_out) / len(items_out), 2) if items_out else 0.0
        avg_day1 = round(sum(x["day1_ret_pct"] for x in items_out) / len(items_out), 2) if items_out else 0.0
        win_cnt = sum(1 for x in items_out if x["max_gain_pct"] > 0)
        result_buckets[slot_key] = {
            "slot_key": slot_key,
            "title": slot_title,
            "target_date": target_d_str,
            "basis_date": basis_d_str,
            "avg_day1_ret_pct": avg_day1,
            "avg_hold_cum_pct": avg_cum,
            "avg_max_gain_pct": avg_max,
            "positive_max_count": win_cnt,
            "total_count": len(items_out),
            "items": items_out,
        }

    if archive_dirty:
        # Keep rolling 15 trading days in archive
        recent_keys = sorted(saved_archive.keys())[-15:]
        trimmed = {k: saved_archive[k] for k in recent_keys}
        cache_dir.mkdir(parents=True, exist_ok=True)
        archive_file.write_text(json.dumps(trimmed, ensure_ascii=False, indent=2), encoding="utf-8")

    return result_buckets


def build_live_payload_from_duckdb(
    market_db_path: Path = DEFAULT_MARKET_DB,
    special_db_path: Path = DEFAULT_SPECIAL_DB,
    *,
    overlay_live_snapshot: bool = False,
    cache_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Compute 4-Regime Stronger-Than-Market pools + Intraday Top 5 (30m cumulative) + Featured/Yesterday/DayBefore Top 10."""
    if not market_db_path.exists():
        return None
    con = duckdb.connect(str(market_db_path), read_only=True)
    try:
        cnt, max_d = con.execute("SELECT COUNT(*), MAX(date) FROM v_daily_qfq").fetchone()
    finally:
        con.close()
    if not cnt or max_d is None:
        return None

    active_cache_dir = cache_dir or (market_db_path.parent / "cache" if not DEFAULT_CACHE_DIR.exists() else DEFAULT_CACHE_DIR)
    active_cache_dir.mkdir(parents=True, exist_ok=True)

    end_dt = pd.to_datetime(max_d)
    start_str = str((end_dt - pd.Timedelta(days=245)).date())
    panel = rs.load_panel_from_marketdb(market_db_path, start_str, str(end_dt.date()))
    if panel.empty:
        return None

    session = trading_session_state()
    update_kind = "POST_CLOSE_DAILY"
    live_raw_prices: dict[str, float] = {}

    if overlay_live_snapshot:
        try:
            snap = fc.prices_snapshot(fetch_all_market=True, limit=5000)
            items = snap if isinstance(snap, list) else (snap.get("item") or snap.get("items") or [])
            if items:
                today_dt = pd.to_datetime(shanghai_now().date())
                vol_frac = session["expected_vol_fraction"] if session.get("is_intraday") else 1.0
                base_panel = panel[panel["date"] < today_dt].copy()
                last_closes = base_panel.sort_values("date").groupby("thscode")["close"].last().to_dict()
                ex_div_scale: dict[str, float] = {}
                live_rows = []
                for it in items:
                    code = it.get("thscode")
                    lp = it.get("last_price") or it.get("close")
                    op = it.get("open_price") or it.get("open") or lp
                    hi = it.get("high_price") or it.get("high") or lp
                    lo = it.get("low_price") or it.get("low") or lp
                    prev_p = it.get("prev_price")
                    turn = it.get("turnover") or it.get("amount") or 0.0
                    if code and lp and float(lp) > 0:
                        live_raw_prices[str(code)] = float(lp)
                        if prev_p and float(prev_p) > 0 and code in last_closes and last_closes[code] > 0:
                            ratio = float(prev_p) / float(last_closes[code])
                            if abs(ratio - 1.0) > 0.004:
                                ex_div_scale[code] = ratio
                        live_rows.append(
                            {
                                "thscode": code,
                                "date": today_dt,
                                "open": float(op) if op else float(lp),
                                "high": float(hi) if hi else float(lp),
                                "low": float(lo) if lo else float(lp),
                                "close": float(lp),
                                "turnover": float(turn) / max(vol_frac, 0.1),
                            }
                        )
                if live_rows:
                    if ex_div_scale:
                        sc = base_panel["thscode"].map(ex_div_scale).fillna(1.0)
                        for col in ("open", "high", "low", "close"):
                            base_panel[col] = base_panel[col] * sc
                    panel = pd.concat([base_panel, pd.DataFrame(live_rows)], ignore_index=True)
                    end_dt = today_dt
                    update_kind = "INTRADAY_30M" if session.get("is_intraday") else "POST_CLOSE_SNAPSHOT"
        except Exception:
            pass

    name_map = _load_symbol_names(market_db_path, special_db_path)
    board_maps = ep.load_ths_board_maps(active_cache_dir / "ths_boards_cache.json")
    st_codes: set[str] = board_maps.get("st_codes") or set()

    # Pre-filter ALL *ST / ST / ＳＴ / 退市 stocks before regime screening so zero ST stocks can ever enter any pool
    all_unique_codes = panel["thscode"].unique().tolist()
    clean_codes = {
        str(c) for c in all_unique_codes if not ep.is_st_or_delisting(str(c), name_map.get(str(c), str(c)), st_codes)
    }

    feat = rle.compute_all_regime_features(panel)
    feat = compute_ols_beta_and_residuals(feat)
    latest_all_df = feat[feat["date"] == end_dt].copy()
    if latest_all_df.empty:
        return None

    detected_regime = str(latest_all_df["regime"].iloc[0])
    mkt_med = round(float(latest_all_df["mkt_median_pct"].iloc[0]), 2)
    mkt_mean = round(float(latest_all_df["mkt_mean_pct"].iloc[0]), 2)
    today_bench_ret = max(mkt_med, mkt_mean)
    adv_count = int((latest_all_df["ret_pct"] > 0).sum())
    dec_count = int((latest_all_df["ret_pct"] < 0).sum())
    stronger_today_codes = set(
        latest_all_df[latest_all_df["ret_pct"] > mkt_med]["thscode"].astype(str)
    )

    # Filter feat to 100% non-ST universe for all downstream candidate pools
    clean_feat = feat[feat["thscode"].astype(str).isin(clean_codes)].copy()

    all_dates = sorted(clean_feat["date"].unique())
    valid_dates = set(all_dates[60:]) if len(all_dates) > 65 else set(all_dates)
    daily_regimes = (
        clean_feat[clean_feat["date"].isin(valid_dates)][["date", "regime", "mkt_median_pct"]]
        .drop_duplicates()
        .sort_values("date")
    )

    # Stage 1: Gather candidate DataFrames across all 4 regimes + Intraday Top 5 so we batch-enrich financials & prices once
    staged_regimes: dict[str, tuple[pd.Timestamp, bool, float, pd.DataFrame, dict[str, dict[str, Any]]]] = {}
    all_candidate_codes: set[str] = set()

    for reg_key in ("CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"):
        if reg_key == detected_regime:
            reg_dt = end_dt
            is_today_regime = True
        else:
            matched_dates = daily_regimes[daily_regimes["regime"] == reg_key]["date"].tolist()
            reg_dt = matched_dates[-1] if matched_dates else end_dt
            is_today_regime = reg_dt == end_dt

        day_df = clean_feat[clean_feat["date"] == reg_dt].copy()
        if day_df.empty:
            staged_regimes[reg_key] = (reg_dt, is_today_regime, mkt_med, pd.DataFrame(), {})
            continue

        reg_mkt_med = round(float(day_df["mkt_median_pct"].iloc[0]), 2)
        reg_mkt_mean = round(float(day_df["mkt_mean_pct"].iloc[0]), 2)
        reg_bench = max(reg_mkt_med, reg_mkt_mean)

        # Enforce STRICT Stronger-Than-Market & Positive-Return rule on reg_dt (AND stronger than today's market!)
        strong_day_df = day_df[
            (day_df["ret_pct"] > max(reg_bench + 0.8, 0.05)) & (day_df["residual_alpha_pct"].fillna(0.0) > 0.5)
        ].copy()
        if not is_today_regime:
            strong_day_df = strong_day_df[strong_day_df["thscode"].astype(str).isin(stronger_today_codes)].copy()

        picked = rle.screen_by_regime(strong_day_df, reg_key)  # type: ignore[arg-type]
        if not picked.empty:
            picked = picked[picked["upside_beta"] >= 0.80].copy()
            if reg_key == "CHOP":
                picked = picked[picked["cum10_residual_pct"].fillna(0) >= 3.5]
            else:
                picked = picked[picked["residual_alpha_pct"].fillna(0) >= 1.0]
            picked["is_bottom_ignition"] = False

        track_b = screen_bottom_ignition_track(strong_day_df, reg_key)
        if not track_b.empty:
            if picked.empty:
                picked = track_b
            else:
                tb_codes = set(track_b["thscode"].astype(str))
                picked.loc[picked["thscode"].astype(str).isin(tb_codes), "is_bottom_ignition"] = True
                existing_codes = set(picked["thscode"].astype(str))
                new_tb = track_b[~track_b["thscode"].astype(str).isin(existing_codes)]
                if not new_tb.empty:
                    picked = pd.concat([picked, new_tb], ignore_index=True)

        picked = rs.enrich_with_special_db(picked, str(pd.to_datetime(reg_dt).date()), special_db_path)
        gap_lookup: dict[str, dict[str, Any]] = {}
        if not picked.empty:
            cand_codes = set(picked["thscode"].astype(str))
            cand_hist = clean_feat[(clean_feat["date"] <= reg_dt) & (clean_feat["thscode"].isin(cand_codes))].sort_values(
                ["thscode", "date"]
            )
            for cd, grp in cand_hist.groupby("thscode"):
                gap_lookup[str(cd)] = extract_kline_and_unfilled_gaps(grp)

            bvol_bonus = np.where(picked["is_bottom_volume"].fillna(False), 5.0, 0.0)
            ign_bonus = np.where(
                picked.get("is_bottom_ignition", pd.Series(False, index=picked.index)).fillna(False), 3.0, 0.0
            )
            rps_bonus = (np.maximum(picked["rps_20"].fillna(50), picked["rps_60"].fillna(50)) - 75.0).clip(0, 25) * 0.25
            gap_bonus = picked["thscode"].astype(str).map(
                lambda c: 4.5
                if gap_lookup.get(c, {}).get("has_today_gap")
                else (3.0 if gap_lookup.get(c, {}).get("has_unfilled_gap") else 0.0)
            )
            picked["final_alpha_score"] = (
                picked["leader_score"]
                + picked["residual_alpha_pct"].clip(-5, 10) * 2.5
                + bvol_bonus
                + ign_bonus
                + rps_bonus
                + gap_bonus
            ).round(2)
            picked = picked.sort_values("final_alpha_score", ascending=False).head(25).copy()
            all_candidate_codes.update(picked["thscode"].astype(str).tolist())

        staged_regimes[reg_key] = (reg_dt, is_today_regime, reg_mkt_med, picked, gap_lookup)

    # Stage 2: Intraday Most Buyable Top 5 on end_dt
    latest_clean_df = clean_feat[clean_feat["date"] == end_dt].copy()
    intraday_top5_df, intraday_gap_map = _screen_buyable_immediate_upside_pool(
        latest_clean_df, clean_feat[clean_feat["date"] <= end_dt], special_db_path, top_n=5, mode="intraday"
    )
    if not intraday_top5_df.empty:
        all_candidate_codes.update(intraday_top5_df["thscode"].astype(str).tolist())

    # Include any existing intraday cumulative codes from today's state file
    intraday_state_file = active_cache_dir / "intraday_picks_state.json"
    if intraday_state_file.exists():
        try:
            st_doc = json.loads(intraday_state_file.read_text(encoding="utf-8"))
            if st_doc.get("trade_date") == str(end_dt.date()):
                for ent in st_doc.get("entries") or []:
                    if ent.get("thscode"):
                        all_candidate_codes.add(str(ent["thscode"]))
        except Exception:
            pass

    # Stage 3: Load Consensus EPS, Latest Unadjusted Prices, and Quarterly Revenue & Deducted Profit YoY/QoQ
    eps_map = ep.load_or_refresh_consensus_eps(active_cache_dir / "forward_pe_cache.json")

    def _get_fin_for_codes(code_list: list[str]) -> dict[str, dict[str, Any]]:
        return ep.load_or_fetch_quarterly_fundamentals(
            code_list, active_cache_dir / "fundamentals_qoq_cache.json", fc_module=fc
        )

    fin_map = _get_fin_for_codes(sorted(all_candidate_codes))
    raw_px_map = ep.query_latest_unadjusted_prices(
        market_db_path, sorted(all_candidate_codes | set(latest_clean_df["thscode"].astype(str))), live_raw_prices
    )

    # Stage 4: Serialize 4 Regimes (Zero SML scatter_background, Zero weak/trap stocks)
    regimes_out: dict[str, Any] = {}
    for reg_key, (reg_dt, is_today_regime, reg_mkt_med, top_picked, gap_lookup) in staged_regimes.items():
        reg_date_str = str(pd.to_datetime(reg_dt).date())
        reg_slice = clean_feat[clean_feat["date"] == reg_dt]
        reg_ret_map = {str(c): float(v) for c, v in reg_slice.set_index("thscode")["ret_pct"].dropna().to_dict().items()}
        reg_board_stats = ep.compute_board_daily_returns(board_maps, reg_ret_map)
        reg_cats = ep.load_special_catalysts(special_db_path, reg_date_str)

        leaders_list = [
            _serialize_stock_item(
                rank_idx,
                r,
                name_map,
                gap_lookup.get(str(r["thscode"])) or extract_kline_and_unfilled_gaps(pd.DataFrame()),
                board_maps,
                reg_board_stats,
                fin_map,
                eps_map,
                raw_px_map,
                reg_cats,
                reg_mkt_med,
            )
            for rank_idx, (_, r) in enumerate(top_picked.iterrows(), start=1)
        ]

        note_prefix = (
            f"今日最新实盘截面 ({reg_date_str})"
            if is_today_regime
            else f"最近一次真实【{REGIME_META[reg_key]['short_label']}】交易日截面 ({reg_date_str}，且今日继续强于大盘)"
        )
        regimes_out[reg_key] = {
            "meta": REGIME_META[reg_key],
            "regime_trade_date": reg_date_str,
            "is_current_regime": is_today_regime,
            "scenario_note": f"{note_prefix} · 全A中位数 {reg_mkt_med:+.2f}% · {REGIME_META[reg_key]['benchmark_desc']}",
            "mkt_return_pct": reg_mkt_med,
            "leaders": leaders_list,
        }

    # Stage 5: Serialize Intraday Top 5 + 30-Minute Cumulative Additions
    today_date_str = str(end_dt.date())
    today_ret_map = {str(c): float(v) for c, v in latest_clean_df.set_index("thscode")["ret_pct"].dropna().to_dict().items()}
    today_board_stats = ep.compute_board_daily_returns(board_maps, today_ret_map)
    today_cats = ep.load_special_catalysts(special_db_path, today_date_str)

    live_top5_serialized = [
        _serialize_stock_item(
            idx,
            r,
            name_map,
            intraday_gap_map.get(str(r["thscode"])) or extract_kline_and_unfilled_gaps(pd.DataFrame()),
            board_maps,
            today_board_stats,
            fin_map,
            eps_map,
            raw_px_map,
            today_cats,
            mkt_med,
        )
        for idx, (_, r) in enumerate(intraday_top5_df.iterrows(), start=1)
    ]
    latest_lookup = {str(r["thscode"]): r for _, r in latest_clean_df.iterrows()}
    intraday_picks_bundle = _update_intraday_top5_cumulative(
        active_cache_dir, today_date_str, live_top5_serialized, latest_lookup, session.get("is_intraday", False)
    )

    # Stage 6: Build & Persist 今日精选(10), 昨日精选(10), 前日精选(10)
    featured_archives = _build_and_persist_featured_top10_archives(
        active_cache_dir,
        clean_feat,
        all_dates,
        special_db_path,
        name_map,
        st_codes,
        board_maps,
        _get_fin_for_codes,
        eps_map,
        raw_px_map,
    )

    return {
        "data_mode": "LIVE_DUCKDB",
        "is_sandbox_sample": False,
        "source_attribution": "同花顺金融数据 API + 本地复权数据仓 (前复权 qfq · 已彻底剔除全部*ST/ST与弱于大盘股)",
        "trade_date": today_date_str,
        "updated_at": shanghai_now().strftime("%Y-%m-%d %H:%M:%S CST"),
        "update_kind": update_kind,
        "session": session,
        "detected_regime": detected_regime,
        "market_breadth": {
            "mkt_median_pct": mkt_med,
            "mkt_mean_pct": mkt_mean,
            "benchmark_ret_pct": round(today_bench_ret, 2),
            "advancers": adv_count,
            "decliners": dec_count,
            "total_stocks": int(len(latest_clean_df)),
        },
        "regimes": regimes_out,
        "intraday_picks": intraday_picks_bundle,
        "featured_today": featured_archives["today"],
        "featured_yesterday": featured_archives["yesterday"],
        "featured_day_before": featured_archives["day_before"],
    }


def build_sandbox_demonstration_payload() -> dict[str, Any]:
    """Minimal sandbox fallback payload when local DuckDB is not yet hydrated."""
    session = trading_session_state()
    sample_item = {
        "rank": 1,
        "thscode": "000155.SZ",
        "name": "样本·川能动力",
        "board_group": "深市主板",
        "ths_sector_label": "电力·新能源发电 | 固废处理·锂电原料",
        "ths_industry": "电力·新能源发电",
        "ths_concepts": ["固废处理", "锂电原料"],
        "close": 8.61,
        "ret_pct": 4.11,
        "ols_beta": 0.65,
        "upside_beta": 0.88,
        "downside_beta": 0.42,
        "asymmetry_ratio": 2.1,
        "beta_contribution_pct": -1.58,
        "sector_effect_pct": 0.25,
        "residual_alpha_pct": 5.44,
        "cum10_residual_pct": 7.2,
        "pre5_residual_pct": 3.8,
        "rps_20": 88.5,
        "rps_60": 84.2,
        "rps_120": 79.0,
        "clv": 0.88,
        "vol_ratio": 4.18,
        "turnover_yi": 7.10,
        "adv20_yi": 1.70,
        "cog_r2_10": 0.82,
        "max_pullback3_pct": 2.4,
        "div_vol_shrink_ratio": 0.55,
        "org_net_yi": 0.65,
        "hot_rank": 28,
        "fin_report": "26三季",
        "rev_yoy_pct": 99.7,
        "rev_qoq_pct": 12.4,
        "deduct_yoy_pct": 67.6,
        "deduct_qoq_pct": 18.2,
        "pe_2027e": 9.8,
        "pe_2028e": 8.5,
        "pe_org_cnt": 3,
        "is_bottom_volume": True,
        "is_bottom_ignition": True,
        "bottom_vol_note": "底部爆量起爆通道 · 半年分位 8% · 距60日底 +5.2% · 爆量 4.18x (7.10亿)",
        "has_unfilled_gap": True,
        "has_today_gap": True,
        "gap_count_20d": 1,
        "gap_badge_label": "当日跳空缺口",
        "gap_note": "当日跳空未补 [8.12~8.18] (+0.74%)",
        "unfilled_gaps_20d": [
            {
                "bar_idx": 4,
                "date": "12-23",
                "full_date": "2026-12-23",
                "days_ago": 0,
                "is_today": True,
                "gap_bottom": 8.12,
                "gap_top": 8.18,
                "raw_top": 8.18,
                "gap_pct": 0.74,
                "intact": True,
            }
        ],
        "kline_25d": [
            {"d": "12-17", "full_d": "2026-12-17", "o": 8.02, "h": 8.10, "l": 7.95, "c": 8.03},
            {"d": "12-18", "full_d": "2026-12-18", "o": 8.01, "h": 8.08, "l": 7.92, "c": 7.98},
            {"d": "12-21", "full_d": "2026-12-21", "o": 7.96, "h": 8.05, "l": 7.93, "c": 8.02},
            {"d": "12-22", "full_d": "2026-12-22", "o": 8.04, "h": 8.12, "l": 8.01, "c": 8.10},
            {"d": "12-23", "full_d": "2026-12-23", "o": 8.20, "h": 8.69, "l": 8.18, "c": 8.61},
        ],
        "score": 96.4,
        "core_resilience_reason": "【新能源发电】逆势共振领涨；半年低位底座爆量4.2倍强势突破20日线主动建仓；26三季扣非净利同比+68%业绩高增托底",
        "entry_price": 8.61,
        "since_entry_pct": 0.0,
        "added_slot": "09:34 首发Top5",
        "is_current_top5": True,
        "entry_ref_close": 8.27,
        "day1_ret_pct": 4.11,
        "max_gain_pct": 5.08,
        "hold_cum_pct": 4.11,
    }
    regimes_out = {
        rk: {
            "meta": REGIME_META[rk],
            "regime_trade_date": "沙盘样本",
            "is_current_regime": rk == "CRASH",
            "scenario_note": f"沙盘推演 · {REGIME_META[rk]['benchmark_desc']}",
            "mkt_return_pct": -2.43 if rk == "CRASH" else 0.5,
            "leaders": [dict(sample_item)],
        }
        for rk in ("CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE")
    }
    return {
        "data_mode": "SANDBOX_REPLAY",
        "is_sandbox_sample": True,
        "source_attribution": "四象限剥离Beta策略沙盘样本",
        "trade_date": "沙盘推演样本",
        "updated_at": shanghai_now().strftime("%Y-%m-%d %H:%M:%S CST"),
        "update_kind": "SANDBOX_PREVIEW",
        "session": session,
        "detected_regime": "CRASH",
        "market_breadth": {"mkt_median_pct": -2.43, "advancers": 716, "decliners": 4815, "total_stocks": 5400},
        "regimes": regimes_out,
        "intraday_picks": {"trade_date": "沙盘样本", "current_top5_count": 1, "total_cumulative_count": 1, "newly_added_count": 0, "items": [dict(sample_item)]},
        "featured_today": {"slot_key": "today", "title": "今日精选", "target_date": "沙盘样本", "basis_date": "上一交易日", "avg_hold_cum_pct": 4.11, "avg_max_gain_pct": 5.08, "positive_max_count": 1, "total_count": 1, "items": [dict(sample_item)]},
        "featured_yesterday": {"slot_key": "yesterday", "title": "昨日精选", "target_date": "昨日样本", "basis_date": "前二交易日", "avg_hold_cum_pct": 6.20, "avg_max_gain_pct": 8.40, "positive_max_count": 1, "total_count": 1, "items": [dict(sample_item)]},
        "featured_day_before": {"slot_key": "day_before", "title": "前日精选", "target_date": "前日样本", "basis_date": "前三交易日", "avg_hold_cum_pct": 9.15, "avg_max_gain_pct": 11.30, "positive_max_count": 1, "total_count": 1, "items": [dict(sample_item)]},
    }
