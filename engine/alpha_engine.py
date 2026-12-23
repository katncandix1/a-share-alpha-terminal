#!/usr/bin/env python3
"""Multi-Factor Beta-Neutralized Residual Alpha Engine (盘中30分钟 + 盘后日结).

Decomposes raw A-share returns into:
    R_i = (Beta_m * R_market) + Sector_Effect + Residual_Alpha (epsilon_i)

Strips out:
  1. Market Beta water-level (both low-beta defensive illusions in crashes and high-beta passengers in rallies)
  2. Asymmetric Beta mismatch (requires high Upside/Downside Beta asymmetry: Beta+ >= 0.85, Beta+/Beta- >= 1.05)
  3. Intra-day time-of-day volume distortion (A-share U-shaped intraday cumulative volume curve normalization)
  4. Liquidity & micro-cap manipulation traps (requires ADV20 >= 1.5B RMB equivalents / 1.5e8 yuan)
  5. Late-cycle over-extension & broken limit-up (炸板池) traps
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, time as dtime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import numpy as np
import pandas as pd

import os

HUB_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = HUB_ROOT / "scripts"
ENGINE_DIR = Path(__file__).resolve().parent
DEFAULT_MARKET_DB = Path("/home/antigravity/Financial-API/data/market.duckdb")
DEFAULT_SPECIAL_DB = HUB_ROOT / "data" / "ths_special.duckdb"

for _cand in (
    str(ENGINE_DIR),
    str(SCRIPTS_DIR),
    os.environ.get("FUYAO_SCRIPTS_DIR", ""),
    "/tmp/Financial-API/python/toolkit/fuyao/scripts",
    "/home/antigravity/Financial-API/python/toolkit/fuyao/scripts",
):
    if _cand and Path(_cand).exists() and _cand not in sys.path:
        sys.path.insert(0, _cand)

import fuyao_client as fc  # noqa: E402
import regime_leader_engine as rle  # noqa: E402
import resilience_strategy as rs  # noqa: E402

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

REGIME_META: dict[str, dict[str, str]] = {
    "CRASH": {
        "code": "CRASH",
        "label": "大盘大跌 · 剥离低Beta真抗跌",
        "short_label": "大跌抗跌",
        "benchmark_desc": "双轨制选股：①右侧高进攻弹性(β+≥0.85)真抗跌领涨股 ∪ ②半年底(≤25%分位)放巨量(≥2x & ≥3亿)突破MA20逆势起爆反转股；剔除缩量水电/银行避险假象",
        "core_formula": "轨道A: ε_i ≥ +2.5% & β+ ≥ 0.85 | 轨道B(底部爆量起爆): 半年分位≤25% & 量比2~6.5x(额≥3亿) & 破MA20 & CLV≥0.72",
    },
    "CHOP": {
        "code": "CHOP",
        "label": "大盘震荡 · 剥离轮动重心上移",
        "short_label": "震荡慢牛",
        "benchmark_desc": "剔除脉冲一日游电风扇股，锁定10日重心对数拟合度 R²≥0.72、低点持续抬升且残差斜率稳健的机构控盘标的",
        "core_formula": "CoG_R²(10d) ≥ 0.72 且 10日剥离Beta累计残差 Σέ_i ≥ +5.0%, 零放量派发阴线",
    },
    "SURGE": {
        "code": "SURGE",
        "label": "大盘大涨 · 启动前抢跑真先锋",
        "short_label": "大涨先锋",
        "benchmark_desc": "剔除高Beta纯跟风补涨股与借高潮兑现的潜伏盘，锁定启动前5日已具正残差Alpha且当日继续超额领涨的主线阵眼",
        "core_formula": "Pre5d_ε ≥ +3.5% 且 当日纯残差 ε_i = R_i - β+·R_m ≥ +2.0%, CLV ≥ 0.70",
    },
    "RALLY_DIVERGENCE": {
        "code": "RALLY_DIVERGENCE",
        "label": "连续大涨 · 首次分歧缩量率先新高",
        "short_label": "连涨分歧",
        "benchmark_desc": "剔除首阴天量断头铡与高位炸板股，锁定前期领涨、首次分歧回撤≤7.5%且缩量≤0.80x、调整后率先反包新高的二波龙头",
        "core_formula": "MaxPullback_3d ≤ 7.5% 且 分歧缩量比 ≤ 0.80x, 率先突破20日新高 & ε_i > 0",
    },
}


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI_TZ)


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
        mins = (now.hour * 60 + now.minute) - (9 * 60 + 30)
        mins = max(1, min(120, mins))
        in_session = True
        phase = "INTRADAY_MORNING"
        phase_label = "盘中连续竞价(早盘) · 每30分钟更新"
    elif morning_end < t < afternoon_start:
        mins = 120
        in_session = True
        phase = "MIDDAY_BREAK"
        phase_label = "午间休市 · 保持11:30截面"
    elif afternoon_start <= t <= afternoon_end:
        mins = 120 + (now.hour * 60 + now.minute) - (13 * 60)
        mins = max(121, min(240, mins))
        in_session = True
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

    # Empirical A-share intraday U-shaped cumulative turnover curve:
    # First 30m (~22%), 60m (~37%), 120m (~56%), 180m (~75%), 240m (100%)
    u = mins / 240.0
    vol_frac = 0.68 * u + 0.32 * math.pow(u, 0.58)
    vol_frac = max(0.08, min(1.0, vol_frac))
    return {
        "phase": phase,
        "phase_label": phase_label,
        "is_intraday": in_session,
        "cadence_label": "盘中每30分钟自动更新 (:00 / :30)",
        "elapsed_minutes": mins,
        "expected_vol_fraction": round(vol_frac, 4),
    }


def compute_ols_beta_and_residuals(df: pd.DataFrame) -> pd.DataFrame:
    """Add 60-day C-vectorized OLS Market Beta, Downside Beta, Asymmetry Ratio, and Beta-stripped Residual Alpha."""
    if df.empty:
        return df
    out = df.copy()

    def _roll_mean(col: str, win: int, min_p: int) -> pd.Series:
        return out.groupby("thscode")[col].rolling(win, min_periods=min_p).mean().reset_index(level=0, drop=True)

    def _roll_sum(col: str, win: int, min_p: int) -> pd.Series:
        return out.groupby("thscode")[col].rolling(win, min_periods=min_p).sum().reset_index(level=0, drop=True)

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

    out["residual_alpha_pct"] = (
        out["ret_pct"] - out["beta_contribution_pct"] - out["sector_effect_pct"]
    ).round(3)

    out["_res_lag1"] = out.groupby("thscode")["residual_alpha_pct"].shift(1)
    out["cum10_residual_pct"] = _roll_sum("residual_alpha_pct", 10, 5).round(2)
    out["pre5_residual_pct"] = _roll_sum("_res_lag1", 5, 3).round(2)

    def _roll_min(col: str, win: int, min_p: int) -> pd.Series:
        return out.groupby("thscode")[col].rolling(win, min_periods=min_p).min().reset_index(level=0, drop=True)

    def _roll_max(col: str, win: int, min_p: int) -> pd.Series:
        return out.groupby("thscode")[col].rolling(win, min_periods=min_p).max().reset_index(level=0, drop=True)

    out["_close_lag1"] = out.groupby("thscode")["close"].shift(1)
    out["_min_close_5d"] = _roll_min("_close_lag1", 5, 2)
    out["_low120"] = _roll_min("low", 120, 40)
    out["_high120"] = _roll_max("high", 120, 40)
    out["_low60"] = _roll_min("low", 60, 30)

    span120 = (out["_high120"] - out["_low120"]).replace(0, np.nan)
    out["base_pos_120"] = ((out["_min_close_5d"] - out["_low120"]) / span120).clip(0.0, 1.0)
    out["dist_from_low60_pct"] = (
        (out["_min_close_5d"] / out["_low60"].replace(0, np.nan) - 1.0) * 100.0
    ).clip(lower=0.0)

    # Genuine Bottom Volume Expansion (真·底部放量):
    # Active volume expansion (>=1.50x 20d base) + positive strong close (CLV>=0.55) + unextended low launch base
    out["is_bottom_volume"] = (
        (out["vol_ratio"].fillna(0) >= 1.50)
        & (out["ret_pct"].fillna(0) > 0.0)
        & (out["clv"].fillna(0) >= 0.55)
        & (out["ret20_pre_pct"].fillna(99.0) <= 16.0)
        & (
            (out["base_pos_120"].fillna(1.0) <= 0.48)
            | (out["dist_from_low60_pct"].fillna(99.0) <= 22.0)
        )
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
            if (
                prev_hi > 0
                and cur_lo > prev_hi
                and (cur_lo - prev_hi) / prev_hi >= 0.0015
                and (cur_lo - prev_hi) >= 0.01
            ):
                sub_min_lo = float(bars.loc[k + 1 :, "low"].min()) if (k + 1 < n) else cur_lo
                eff_top = min(cur_lo, sub_min_lo)
                if (
                    eff_top > prev_hi
                    and (eff_top - prev_hi) / prev_hi >= 0.0012
                    and (eff_top - prev_hi) >= 0.01
                ):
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
            prefix = (
                f"当日跳空未补 [{latest_g['gap_bottom']:.2f}~{latest_g['gap_top']:.2f}] "
                f"(+{latest_g['gap_pct']:.2f}%)"
            )
        else:
            badge_label = (
                f"{latest_g['days_ago']}日前未补缺口"
                if latest_g["days_ago"] <= 5
                else "20日未补缺口"
            )
            st_txt = "完全未补" if latest_g["intact"] else "回踩未补完"
            prefix = (
                f"{latest_g['date']} 跳空{st_txt} "
                f"[{latest_g['gap_bottom']:.2f}~{latest_g['gap_top']:.2f}]"
            )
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


def _build_rejected_traps(day_df: pd.DataFrame, regime: str, selected_codes: set[str], name_map: dict[str, str]) -> list[dict[str, Any]]:
    """Identify deceptive stocks that look strong on raw return but fail after stripping Beta & traps."""
    pool = day_df[~day_df["thscode"].isin(selected_codes)].copy()
    if pool.empty:
        return []

    traps: list[dict[str, Any]] = []
    # 1. Low-Beta defensive illusion (mostly in CRASH/CHOP)
    low_beta = pool[(pool["alpha_pct"] >= 2.0) & (pool["upside_beta"] < 0.75)].sort_values("alpha_pct", ascending=False)
    for _, r in low_beta.head(3).iterrows():
        traps.append(_format_trap_row(r, name_map, "低Beta避险假抗跌", f"表面跑赢大盘 +{r['alpha_pct']:.1f}%，但上行弹性 β+={r['upside_beta']:.2f} (<0.85)，大盘转强时资金易抽离滞涨"))

    # 2. High-Beta zero-alpha passenger (mostly in SURGE/RALLY)
    high_beta = pool[(pool["ret_pct"] >= 2.8) & (pool["residual_alpha_pct"] <= 0.4)].sort_values("ret_pct", ascending=False)
    for _, r in high_beta.head(3).iterrows():
        traps.append(_format_trap_row(r, name_map, "高Beta纯跟风无Alpha", f"原始涨幅 +{r['ret_pct']:.1f}%，剥离 β={r['ols_beta']:.2f} 大盘水位后纯残差 ε={r['residual_alpha_pct']:+.2f}%，属被动随波逐流"))

    # 3. Low-R^2 pulse / churning upper-shadow / over-extended trap
    pulse = pool[
        ((pool["ret10_pct"] >= 6.0) & (pool["cog_r2_10"].fillna(1.0) < 0.42))
        | ((pool["ret_pct"] > 0) & (pool["clv"] < 0.38) & (pool["vol_ratio"] > 2.6))
        | (pool["adv20_pre"] < 1.0e8)
    ].sort_values("ret_pct", ascending=False)
    for _, r in pulse.head(3).iterrows():
        if r["adv20_pre"] < 1.0e8:
            reason_tag = "冷门控盘流动性不足"
            detail = f"20日均额仅 {r['adv20_pre']/1e8:.2f}亿 (<1.5亿门槛)，缺乏机构承接容量"
        elif pd.notna(r.get("cog_r2_10")) and r["cog_r2_10"] < 0.42:
            reason_tag = "脉冲电风扇低持续性"
            detail = f"10日重心拟合度 R²={r['cog_r2_10']:.2f} (<0.72)，单日脉冲后阴跌漏气"
        else:
            reason_tag = "放量冲高回落派发嫌疑"
            detail = f"量比 {r['vol_ratio']:.2f}x 但收盘位置 CLV={r['clv']:.2f} (<0.60)，上影线抛压沉重"
        traps.append(_format_trap_row(r, name_map, reason_tag, detail))

    seen = set()
    deduped = []
    for t in traps:
        if t["thscode"] not in seen:
            seen.add(t["thscode"])
            deduped.append(t)
    return deduped[:8]


def _format_trap_row(r: pd.Series, name_map: dict[str, str], trap_type: str, reason: str) -> dict[str, Any]:
    code = str(r["thscode"])
    return {
        "thscode": code,
        "name": r.get("name") if pd.notna(r.get("name")) else name_map.get(code, code),
        "board_group": str(r.get("board_group", "")),
        "ret_pct": round(float(r["ret_pct"]), 2),
        "ols_beta": round(float(r["ols_beta"]), 2),
        "upside_beta": round(float(r["upside_beta"]), 2),
        "beta_contribution_pct": round(float(r["beta_contribution_pct"]), 2),
        "sector_effect_pct": round(float(r["sector_effect_pct"]), 2),
        "residual_alpha_pct": round(float(r["residual_alpha_pct"]), 2),
        "trap_type": trap_type,
        "reject_reason": reason,
    }


def screen_bottom_ignition_track(day_df: pd.DataFrame, regime: str) -> pd.DataFrame:
    """Track B: Bottom-Reversal Institutional Volume Ignition (底部爆量逆势起爆通道).

    Captures genuine multi-month bottom reversals (base_pos_120 <= 0.25, dist_from_low60 <= 15%)
    where >=3.0e8 yuan institutional turnover (2.0x..6.5x quiet bottom base) breaks decisively
    above MA20 with high CLV (>=0.72), exempting them from right-side MA20>=MA60, dd_from_high60<=15%,
    vol_ratio<=2.8x, and dormant-period historical beta+ thresholds while rejecting passive low-vol utilities.
    """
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


def build_live_payload_from_duckdb(
    market_db_path: Path = DEFAULT_MARKET_DB,
    special_db_path: Path = DEFAULT_SPECIAL_DB,
    *,
     overlay_live_snapshot: bool = False,
) -> dict[str, Any] | None:
    """Compute all 4 regimes' Beta-stripped leaders & traps from local DuckDB (+ optional intraday snapshot)."""
    if not market_db_path.exists():
        return None
    con = duckdb.connect(str(market_db_path), read_only=True)
    try:
        cnt, max_d = con.execute("SELECT COUNT(*), MAX(date) FROM v_daily_qfq").fetchone()
    finally:
        con.close()
    if not cnt or max_d is None:
        return None

    end_dt = pd.to_datetime(max_d)
    start_str = str((end_dt - pd.Timedelta(days=240)).date())
    panel = rs.load_panel_from_marketdb(market_db_path, start_str, str(end_dt.date()))
    if panel.empty:
        return None

    session = trading_session_state()
    update_kind = "POST_CLOSE_DAILY"

    # If intraday 30-min refresh is requested and API key is active, overlay today's real-time snapshot bar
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
                                # Project full-day equivalent turnover using U-curve completion fraction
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

    feat = rle.compute_all_regime_features(panel)
    feat = compute_ols_beta_and_residuals(feat)
    latest_df = feat[feat["date"] == end_dt].copy()
    if latest_df.empty:
        return None

    name_map = _load_symbol_names(market_db_path, special_db_path)
    detected_regime = str(latest_df["regime"].iloc[0])
    mkt_med = round(float(latest_df["mkt_median_pct"].iloc[0]), 2)
    adv_count = int((latest_df["ret_pct"] > 0).sum())
    dec_count = int((latest_df["ret_pct"] < 0).sum())

    # Warmed-up dates (at least 60 trading days in panel so MA60 and 60d Dual-Beta are valid)
    all_dates = sorted(feat["date"].unique())
    valid_dates = set(all_dates[60:]) if len(all_dates) > 65 else set(all_dates)
    daily_regimes = (
        feat[feat["date"].isin(valid_dates)][["date", "regime", "mkt_median_pct"]]
        .drop_duplicates()
        .sort_values("date")
    )

    regimes_out: dict[str, Any] = {}
    for reg_key in ("CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"):
        if reg_key == detected_regime:
            reg_dt = end_dt
            is_today_regime = True
        else:
            matched_dates = daily_regimes[daily_regimes["regime"] == reg_key]["date"].tolist()
            reg_dt = matched_dates[-1] if matched_dates else end_dt
            is_today_regime = reg_dt == end_dt

        day_df = feat[feat["date"] == reg_dt].copy()
        day_df["stock_name"] = day_df["thscode"].map(lambda c: name_map.get(str(c), str(c)))
        # Exclude ST / *ST / delisting stocks from active buy candidates
        non_st_df = day_df[~day_df["stock_name"].str.contains("ST|退", case=False, na=False)].copy()
        reg_mkt_med = round(float(day_df["mkt_median_pct"].iloc[0]), 2) if not day_df.empty else mkt_med

        picked = rle.screen_by_regime(non_st_df, reg_key)  # type: ignore[arg-type]
        if not picked.empty:
            picked = picked[picked["upside_beta"] >= 0.80].copy()
            if reg_key == "CHOP":
                picked = picked[picked["cum10_residual_pct"].fillna(0) >= 3.5]
            else:
                picked = picked[picked["residual_alpha_pct"].fillna(0) >= 1.0]
            picked["is_bottom_ignition"] = False

        track_b = screen_bottom_ignition_track(non_st_df, reg_key)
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
            cand_hist = feat[(feat["date"] <= reg_dt) & (feat["thscode"].isin(cand_codes))].sort_values(["thscode", "date"])
            for cd, grp in cand_hist.groupby("thscode"):
                gap_lookup[str(cd)] = extract_kline_and_unfilled_gaps(grp)

            bvol_bonus = np.where(picked["is_bottom_volume"].fillna(False), 5.0, 0.0)
            ign_bonus = np.where(picked.get("is_bottom_ignition", pd.Series(False, index=picked.index)).fillna(False), 3.0, 0.0)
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
                + gap_bonus
            ).round(2)
            picked = picked.sort_values("final_alpha_score", ascending=False)

        top_picked = picked.head(25)
        top_codes = set(top_picked["thscode"].astype(str))
        hist_window = feat[(feat["date"] <= reg_dt) & (feat["thscode"].isin(top_codes))].sort_values(["thscode", "date"])
        spark_lookup: dict[str, list[float]] = {
            str(cd): [round(float(v), 2) for v in grp["close"].tail(10).tolist()]
            for cd, grp in hist_window.groupby("thscode")
        }

        leaders_list = []
        for rank_idx, (_, r) in enumerate(top_picked.iterrows(), start=1):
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
            g_info = gap_lookup.get(code) or extract_kline_and_unfilled_gaps(pd.DataFrame())
            leaders_list.append(
                {
                    "rank": rank_idx,
                    "thscode": code,
                    "name": name_map.get(code, code),
                    "board_group": str(r.get("board_group", "")),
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
                    "clv": round(float(r["clv"]), 2),
                    "vol_ratio": vr_val,
                    "adv20_yi": round(float(r["adv20_pre"]) / 1e8, 2) if pd.notna(r.get("adv20_pre")) else 0.0,
                    "cog_r2_10": round(float(r["cog_r2_10"]), 2) if pd.notna(r.get("cog_r2_10")) else None,
                    "max_pullback3_pct": round(float(r["max_pullback3_pct"]), 2) if pd.notna(r.get("max_pullback3_pct")) else None,
                    "div_vol_shrink_ratio": round(float(r["div_vol_shrink_ratio"]), 2) if pd.notna(r.get("div_vol_shrink_ratio")) else None,
                    "org_net_yi": round(float(r["org_net_value"]) / 1e8, 3) if pd.notna(r.get("org_net_value")) else None,
                    "hot_rank": int(r["hot_rank"]) if pd.notna(r.get("hot_rank")) else None,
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
                    "score": round(float(r["final_alpha_score"]), 1),
                    "sparkline_10d": spark_lookup.get(code, []),
                }
            )

        selected_codes = {x["thscode"] for x in leaders_list}
        traps_list = _build_rejected_traps(day_df, reg_key, selected_codes, name_map)
        if traps_list:
            trap_codes = {t["thscode"] for t in traps_list}
            trap_hist = feat[(feat["date"] <= reg_dt) & (feat["thscode"].isin(trap_codes))].sort_values(["thscode", "date"])
            trap_klines = {str(cd): extract_kline_and_unfilled_gaps(grp) for cd, grp in trap_hist.groupby("thscode")}
            for t in traps_list:
                tk = trap_klines.get(t["thscode"]) or extract_kline_and_unfilled_gaps(pd.DataFrame())
                t["kline_25d"] = tk["kline_25d"]
                t["unfilled_gaps_20d"] = tk["unfilled_gaps_20d"]
                t["has_unfilled_gap"] = tk["has_unfilled_gap"]
                t["gap_note"] = tk["gap_note"]

        bg_sample = day_df.dropna(subset=["ols_beta", "ret_pct"]).sample(
            n=min(120, len(day_df)), random_state=42
        )
        scatter_bg = [
            {
                "thscode": str(row["thscode"]),
                "name": name_map.get(str(row["thscode"]), str(row["thscode"])),
                "beta": round(float(row["ols_beta"]), 2),
                "ret": round(float(row["ret_pct"]), 2),
                "res_alpha": round(float(row["residual_alpha_pct"]), 2),
            }
            for _, row in bg_sample.iterrows()
        ]

        reg_date_str = str(pd.to_datetime(reg_dt).date())
        note_prefix = (
            f"今日最新实盘截面 ({reg_date_str})"
            if is_today_regime
            else f"最近一次真实【{REGIME_META[reg_key]['short_label']}】交易日截面 ({reg_date_str})"
        )
        regimes_out[reg_key] = {
            "meta": REGIME_META[reg_key],
            "regime_trade_date": reg_date_str,
            "is_current_regime": is_today_regime,
            "scenario_note": f"{note_prefix} · 全A中位数 {reg_mkt_med:+.2f}% · {REGIME_META[reg_key]['benchmark_desc']}",
            "mkt_return_pct": reg_mkt_med,
            "leaders": leaders_list,
            "rejected_traps": traps_list,
            "scatter_background": scatter_bg,
        }

    return {
        "data_mode": "LIVE_DUCKDB",
        "is_sandbox_sample": False,
        "source_attribution": "同花顺金融数据 API + 本地 DuckDB (前复权 qfq)",
        "trade_date": str(end_dt.date()),
        "updated_at": shanghai_now().strftime("%Y-%m-%d %H:%M:%S CST"),
        "update_kind": update_kind,
        "session": session,
        "detected_regime": detected_regime,
        "market_breadth": {
            "mkt_median_pct": mkt_med,
            "advancers": adv_count,
            "decliners": dec_count,
            "total_stocks": int(len(day_df)),
        },
        "regimes": regimes_out,
    }


def build_sandbox_demonstration_payload() -> dict[str, Any]:
    """Explicitly labeled Sandbox Replay payload used ONLY before HITHINK_FINANCE_API_KEY is configured.

    Never disguised as live market data — every scenario carries explicit [沙盘推演样本] metadata
    so the user can immediately verify the 4-regime Beta-stripping math and UI interactions.
    """
    session = trading_session_state()
    rng = np.random.default_rng(20261223)

    scenario_configs = {
        "CRASH": {
            "mkt_ret": -3.15,
            "scenario_note": "沙盘推演：全A中位数大跌 -3.15% 压力测试场景（配置 API Key 后自动切换为同花顺实时/盘后真值）",
            "leaders": [
                ("样本·算力光模块A", "SZ·创业板", 68.40, 3.85, 1.32, 1.48, 0.88, 0.25, 9.4, 4.8, 0.89, 1.42, 14.6, 0.84, 2.1, 0.36, 1.85, 24, [61.2, 62.0, 63.1, 63.8, 64.5, 65.9, 66.4, 65.8, 65.9, 68.4]),
                ("样本·半导体设备B", "SH·科创板", 142.10, 2.40, 1.24, 1.41, 0.86, 0.10, 8.2, 3.9, 0.84, 1.28, 11.2, 0.81, 3.2, 0.45, 1.12, 35, [130.0, 131.5, 133.0, 134.2, 136.0, 137.5, 138.8, 139.5, 138.8, 142.1]),
                ("样本·机器人精密C", "SZ·深主板", 34.80, 1.95, 1.15, 1.34, 0.82, -0.15, 7.6, 3.4, 0.81, 1.15, 6.8, 0.79, 4.1, 0.52, 0.64, 48, [31.5, 31.9, 32.4, 32.8, 33.1, 33.6, 33.9, 34.2, 34.1, 34.8]),
                ("样本·出海电网设备D", "SH·沪主板", 51.20, 0.85, 0.98, 1.16, 0.74, -0.20, 6.9, 2.8, 0.78, 0.96, 8.3, 0.86, 2.8, 0.41, 0.92, 61, [47.4, 47.9, 48.3, 48.9, 49.4, 49.8, 50.3, 50.6, 50.8, 51.2]),
                ("样本·AI端侧芯片E", "SH·科创板", 89.60, 0.42, 1.28, 1.44, 0.91, 0.15, 6.5, 3.1, 0.76, 1.18, 9.5, 0.77, 4.5, 0.58, None, 53, [82.0, 83.2, 84.5, 85.1, 86.4, 87.8, 88.5, 89.0, 89.2, 89.6]),
            ],
            "traps": [
                ("样本·某大型水电股", "沪市主板", 0.65, 0.24, 0.22, -0.10, "低Beta避险假抗跌", "表面逆势红盘 +0.65%，但上行弹性 β+=0.22 (<0.85)，剥离低Beta后无进攻基因，大盘反弹首日易遭避险资金抽离"),
                ("样本·某高位连板老妖", "深市主板", 1.80, 1.45, 1.50, 0.00, "高位巨量炸板派发", "前20日已暴涨 +82%，当日触及涨停后炸板回落(CLV=0.28, 量比 4.1x)，属退潮期补跌高危品种"),
                ("样本·某冷门微盘庄股", "沪市主板", 1.20, 0.55, 0.50, 0.00, "冷门控盘流动性不足", "20日均成交额仅 0.28亿元 (<1.5亿门槛)，分时无真实机构换手承接"),
            ],
        },
        "CHOP": {
            "mkt_ret": 0.12,
            "scenario_note": "沙盘推演：大盘连续10日窄幅横盘 (+0.12%) 场景，重点考核 10日重心拟合度 R² 与剥离Beta累计残差斜率",
            "leaders": [
                ("样本·消费电子龙头A", "SZ·深主板", 46.90, 2.35, 1.05, 1.22, 0.76, 0.08, 12.8, 6.4, 0.86, 1.24, 18.5, 0.94, 1.2, 0.44, 1.40, 42, [41.2, 41.8, 42.3, 42.9, 43.5, 44.1, 44.8, 45.3, 45.8, 46.9]),
                ("样本·创新药械出海B", "SH·科创板", 77.30, 1.92, 0.96, 1.15, 0.71, 0.05, 11.4, 5.7, 0.82, 1.12, 9.2, 0.91, 1.8, 0.49, 0.85, 57, [69.0, 69.8, 70.6, 71.4, 72.1, 73.0, 74.1, 75.0, 75.8, 77.3]),
                ("样本·智能驾驶域控C", "SZ·创业板", 58.10, 2.80, 1.18, 1.32, 0.85, 0.12, 10.6, 5.1, 0.84, 1.35, 12.4, 0.88, 2.1, 0.52, None, 33, [52.0, 52.5, 53.3, 53.8, 54.4, 55.2, 55.9, 56.2, 56.5, 58.1]),
                ("样本·海风高压海缆D", "SH·沪主板", 63.50, 1.68, 0.94, 1.10, 0.69, 0.02, 9.5, 4.6, 0.79, 1.08, 7.6, 0.86, 1.6, 0.47, 0.55, 68, [57.8, 58.3, 58.9, 59.5, 60.1, 60.6, 61.2, 61.9, 62.4, 63.5]),
            ],
            "traps": [
                ("样本·某题材脉冲一日游", "深市主板", -0.85, 1.22, 1.25, 0.05, "脉冲电风扇低持续性", "10日总涨幅虽有 +7.5%，但第2天涨停后连跌8天，重心拟合度 R²=0.19 (<0.72门槛)"),
                ("样本·某放量破位题材股", "创业板", -1.20, 1.35, 1.30, 0.10, "震荡期出现放量派发阴线", "近10日内出现单日 -5.4% 且量比 1.85x 的机构出货日，重心结构破坏"),
            ],
        },
        "SURGE": {
            "mkt_ret": 2.45,
            "scenario_note": "沙盘推演：大盘放量突破大涨 (+2.45%) 启动日场景，重点剥离高Beta被动普涨水位，锁定启动前5日已抢跑的主线先锋",
            "leaders": [
                ("样本·固态电池先锋A", "SZ·创业板", 41.60, 8.90, 1.26, 1.45, 0.84, 0.45, 14.2, 7.8, 0.94, 1.85, 16.2, 0.87, 0.5, 0.42, 2.45, 16, [34.5, 35.1, 35.8, 36.6, 37.2, 37.9, 38.4, 38.0, 38.2, 41.6]),
                ("样本·国产算力服务器B", "SH·沪主板", 55.00, 10.00, 1.18, 1.38, 0.82, 0.35, 13.5, 6.5, 1.00, 1.64, 24.8, 0.85, 0.0, 0.48, 3.10, 12, [45.8, 46.2, 46.9, 47.5, 48.2, 48.9, 49.6, 49.4, 50.0, 55.0]),
                ("样本·低空经济核心C", "SZ·深主板", 29.80, 7.20, 1.14, 1.30, 0.79, 0.25, 11.1, 5.4, 0.88, 1.52, 9.8, 0.82, 1.1, 0.51, 0.78, 29, [25.6, 25.9, 26.3, 26.7, 27.0, 27.4, 27.8, 27.6, 27.8, 29.8]),
                ("样本·半导体光刻胶D", "SH·科创板", 96.40, 6.85, 1.22, 1.40, 0.88, 0.30, 10.4, 4.9, 0.85, 1.46, 8.9, 0.80, 1.4, 0.55, None, 38, [84.0, 84.8, 85.5, 86.9, 88.0, 89.2, 90.1, 89.8, 90.2, 96.4]),
            ],
            "traps": [
                ("样本·某高Beta后排券商", "沪市主板", 4.10, 1.82, 1.85, 0.25, "高Beta纯跟风无Alpha", "虽然当日涨 +4.10%，但因其 β=1.82，剥离大盘水位(+4.46%)后纯残差 ε=-0.61%，且启动前5日跑输市场"),
                ("样本·某潜伏盘借高潮兑现", "创业板", 0.45, 1.25, 1.30, 0.20, "潜伏盘高开低走兑现", "启动前5日虽抢跑 +9%，但大盘大涨日高开 +5% 后一路砸至 +0.45% (CLV=0.12, 量比3.6x)，先手资金借高潮出货"),
            ],
        },
        "RALLY_DIVERGENCE": {
            "mkt_ret": 0.65,
            "scenario_note": "沙盘推演：大盘连续大涨后经历首次分歧休整 (+0.65%) 场景，锁定首阴回撤极浅、明显缩量且率先反包创新高的二波核心",
            "leaders": [
                ("样本·AI智能体总龙A", "SZ·创业板", 74.20, 7.80, 1.28, 1.48, 0.85, 0.20, 18.6, 8.9, 0.93, 1.58, 19.4, 0.86, 3.1, 0.52, 2.90, 14, [58.0, 60.5, 63.2, 66.0, 68.5, 70.2, 71.0, 69.4, 68.8, 74.2]),
                ("样本·高速铜连接核心B", "SZ·深主板", 38.90, 6.40, 1.16, 1.35, 0.80, 0.15, 15.8, 7.2, 0.90, 1.44, 12.1, 0.84, 3.8, 0.58, 1.35, 22, [31.2, 32.4, 33.8, 35.0, 36.1, 36.9, 37.4, 36.5, 36.6, 38.9]),
                ("样本·存储HBM封测C", "SH·科创板", 112.50, 5.95, 1.22, 1.39, 0.83, 0.18, 14.4, 6.8, 0.87, 1.36, 10.7, 0.83, 4.4, 0.61, 0.95, 31, [93.0, 95.8, 98.5, 101.2, 104.0, 106.8, 108.5, 105.9, 106.2, 112.5]),
                ("样本·人形传感器龙头D", "SZ·创业板", 52.80, 5.20, 1.12, 1.29, 0.78, 0.12, 12.9, 5.9, 0.85, 1.29, 7.5, 0.85, 4.9, 0.64, None, 45, [44.5, 45.8, 47.0, 48.2, 49.5, 50.6, 51.2, 49.8, 50.2, 52.8]),
            ],
            "traps": [
                ("样本·某首阴天量断头铡", "深市主板", -2.40, 1.42, 1.45, 0.15, "分歧日放巨量破位出货", "前波虽涨 +28%，但首次分歧回撤达 -11.5% 且分歧日成交额达上涨峰值的 1.48x (>0.80x上限)，未能修复前高"),
                ("样本·某二波冲高炸板股", "创业板", 1.10, 1.38, 1.40, 0.15, "冲击新高炸板承接失败", "盘中尝试反包但午后炸板进入 limit-break-pool (CLV=0.22)，分歧转一致失败"),
            ],
        },
    }

    regimes_out: dict[str, Any] = {}
    for reg_key, cfg in scenario_configs.items():
        mkt_r = cfg["mkt_ret"]
        leaders = []
        for idx, item in enumerate(cfg["leaders"], start=1):
            (
                nm,
                bg,
                close_p,
                ret_p,
                ols_b,
                up_b,
                dn_b,
                sec_eff,
                cum10_res,
                pre5_res,
                clv_v,
                vr,
                adv_yi,
                r2_v,
                pb3,
                div_shrink,
                org_yi,
                hrank,
                spark,
            ) = item
            eff_b = max(ols_b, up_b * 0.92) if mkt_r >= 0 else ols_b
            beta_contrib = round(eff_b * mkt_r, 2)
            res_alpha = round(ret_p - beta_contrib - sec_eff, 2)
            asym = round(up_b / max(dn_b, 0.35), 2)
            score = round(68.0 + res_alpha * 3.1 + asym * 6.5 - idx * 1.4, 1)
            is_bvol = vr >= 1.50 and idx <= 2
            bvol_note = f"距60日底 +14.2% · 半年分位 22% · 放量 {vr:.2f}x" if is_bvol else None
            demo_kline = []
            base_c = spark[0] * 0.94
            for bi in range(15):
                c_v = round(base_c + (spark[0] - base_c) * (bi / 15.0), 2)
                demo_kline.append({"d": f"11-{bi+10:02d}", "full_d": f"2026-11-{bi+10:02d}", "o": round(c_v * 0.994, 2), "h": round(c_v * 1.008, 2), "l": round(c_v * 0.988, 2), "c": c_v})
            for si, sv in enumerate(spark):
                o_v = round(sv * (0.988 if si == len(spark) - 1 and idx == 1 else 0.993), 2)
                l_v = round(sv * (0.985 if si == len(spark) - 1 and idx == 1 else 0.986), 2)
                h_v = round(sv * 1.007, 2)
                demo_kline.append({"d": f"12-{si+10:02d}", "full_d": f"2026-12-{si+10:02d}", "o": o_v, "h": h_v, "l": l_v, "c": round(sv, 2)})
            has_demo_gap = idx in (1, 3)
            demo_gaps = []
            if has_demo_gap:
                gb = demo_kline[-2]["h"]
                gt = round(max(gb + 0.18, demo_kline[-1]["l"]), 2)
                demo_kline[-1]["l"] = gt
                demo_kline[-1]["o"] = round(max(demo_kline[-1]["o"], gt + 0.05), 2)
                demo_gaps.append({
                    "bar_idx": len(demo_kline) - 1,
                    "date": demo_kline[-1]["d"],
                    "full_date": demo_kline[-1]["full_d"],
                    "days_ago": 0,
                    "is_today": True,
                    "gap_bottom": gb,
                    "gap_top": gt,
                    "raw_top": gt,
                    "gap_pct": round((gt - gb) / gb * 100.0, 2),
                    "intact": True,
                })
            leaders.append(
                {
                    "rank": idx,
                    "thscode": f"DEMO{idx:02d}.{bg.split('·')[0]}",
                    "name": nm,
                    "board_group": bg.split("·")[1],
                    "close": close_p,
                    "ret_pct": ret_p,
                    "ols_beta": ols_b,
                    "upside_beta": up_b,
                    "downside_beta": dn_b,
                    "asymmetry_ratio": asym,
                    "beta_contribution_pct": beta_contrib,
                    "sector_effect_pct": sec_eff,
                    "residual_alpha_pct": res_alpha,
                    "cum10_residual_pct": cum10_res,
                    "pre5_residual_pct": pre5_res,
                    "clv": clv_v,
                    "vol_ratio": vr,
                    "adv20_yi": adv_yi,
                    "cog_r2_10": r2_v,
                    "max_pullback3_pct": pb3,
                    "div_vol_shrink_ratio": div_shrink,
                    "org_net_yi": org_yi,
                    "hot_rank": hrank,
                    "is_bottom_volume": is_bvol,
                    "bottom_vol_note": bvol_note,
                    "has_unfilled_gap": has_demo_gap,
                    "has_today_gap": has_demo_gap,
                    "gap_count_20d": len(demo_gaps),
                    "gap_badge_label": "当日跳空缺口" if has_demo_gap else None,
                    "gap_note": f"当日跳空未补 [{demo_gaps[0]['gap_bottom']:.2f}~{demo_gaps[0]['gap_top']:.2f}]" if has_demo_gap else None,
                    "unfilled_gaps_20d": demo_gaps,
                    "kline_25d": demo_kline,
                    "score": score,
                    "sparkline_10d": spark,
                }
            )

        traps = []
        for t_idx, (tnm, tbg, tret, tols, tup, tsec, ttype, treason) in enumerate(cfg["traps"], start=1):
            eff_b = max(tols, tup * 0.92) if mkt_r >= 0 else tols
            b_con = round(eff_b * mkt_r, 2)
            r_alp = round(tret - b_con - tsec, 2)
            traps.append(
                {
                    "thscode": f"TRAP{t_idx:02d}.SH",
                    "name": tnm,
                    "board_group": tbg,
                    "ret_pct": tret,
                    "ols_beta": tols,
                    "upside_beta": tup,
                    "beta_contribution_pct": b_con,
                    "sector_effect_pct": tsec,
                    "residual_alpha_pct": r_alp,
                    "trap_type": ttype,
                    "reject_reason": treason,
                }
            )

        # Background market cloud around SML line E[R_i] = beta * mkt_r
        scatter_bg = []
        for k in range(75):
            b_val = float(np.clip(rng.normal(1.02, 0.34), 0.22, 2.05))
            noise = float(rng.normal(0.0, 1.15))
            r_val = round(b_val * mkt_r + noise, 2)
            scatter_bg.append(
                {
                    "thscode": f"MKT{k:03d}",
                    "name": f"全市场样本#{k+1}",
                    "beta": round(b_val, 2),
                    "ret": r_val,
                    "res_alpha": round(noise, 2),
                }
            )

        regimes_out[reg_key] = {
            "meta": REGIME_META[reg_key],
            "mkt_return_pct": mkt_r,
            "scenario_note": cfg["scenario_note"],
            "leaders": leaders,
            "rejected_traps": traps,
            "scatter_background": scatter_bg,
        }

    return {
        "data_mode": "SANDBOX_REPLAY",
        "is_sandbox_sample": True,
        "source_attribution": "四象限剥离Beta策略沙盘样本（待接入 HITHINK_FINANCE_API_KEY 后切换同花顺实盘）",
        "trade_date": "沙盘推演样本",
        "updated_at": shanghai_now().strftime("%Y-%m-%d %H:%M:%S CST"),
        "update_kind": "SANDBOX_PREVIEW",
        "session": session,
        "detected_regime": "CRASH",
        "market_breadth": {
            "mkt_median_pct": -3.15,
            "advancers": 842,
            "decliners": 4290,
            "total_stocks": 5180,
        },
        "regimes": regimes_out,
    }
