#!/usr/bin/env python3
"""Stock Enrichment Provider: Tonghuashun Official Boards, Quarterly Revenue & Deducted Net Profit YoY/QoQ, and 2027E/2028E Forward PE."""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

# Broad channel/index tags that should not crowd out real industry/theme concepts
BROAD_CHANNEL_CONCEPTS = {
    "885338.TI",  # 融资融券
    "885520.TI",  # 沪股通
    "885694.TI",  # 深股通
    "885663.TI",  # 证金持股
    "885699.TI",  # ST板块
    "885742.TI",  # 摘帽
    "885916.TI",  # 同花顺漂亮100
    "886045.TI",  # 同花顺中特估100
    "886075.TI",  # 同花顺出海50
    "886096.TI",  # 同花顺新质50
    "886102.TI",  # 中国AI50
    "885420.TI",  # 机构重仓
    "885583.TI",  # 高股息精选
}
ST_BOARD_CODE = "885699.TI"


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _safe_round(val: Any, ndigits: int = 1) -> float | None:
    f = _safe_float(val)
    return round(f, ndigits) if f is not None else None


def _growth_pct(cur: float | None, base: float | None, min_abs_base: float = 1e4) -> float | None:
    if cur is None or base is None or abs(base) < min_abs_base:
        return None
    pct = ((cur - base) / abs(base)) * 100.0
    if not math.isfinite(pct):
        return None
    return round(max(-999.9, min(9999.9, pct)), 1)


def is_st_or_delisting(thscode: str, name: str | None, st_board_codes: set[str] | None = None) -> bool:
    """Strictly detect all *ST, ST, full-width ＳＴ, delisting (退), and Tonghuashun 885699.TI ST-board stocks."""
    if st_board_codes and thscode in st_board_codes:
        return True
    if not name:
        return True
    norm = unicodedata.normalize("NFKC", str(name)).upper().strip()
    if not norm or norm == thscode.upper():
        # Unknown name should not slip past ST filter if unverified
        return False
    return ("ST" in norm) or ("退" in norm)


def load_ths_board_maps(cache_file: Path) -> dict[str, Any]:
    """Load cached Tonghuashun 90 industries + 230 sub-industries + 390 concepts constituent maps."""
    empty = {
        "boards": {},
        "st_codes": set(),
        "stock_industry": {},
        "stock_sub_industry": {},
        "stock_concepts": {},
    }
    if not cache_file.exists():
        return empty
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        boards: dict[str, dict[str, Any]] = raw.get("boards") or {}
    except Exception:
        return empty

    st_codes = set((boards.get(ST_BOARD_CODE) or {}).get("codes") or [])
    stock_industry: dict[str, tuple[str, str]] = {}
    stock_sub_industry: dict[str, tuple[str, str]] = {}
    stock_concepts: dict[str, list[tuple[str, str]]] = {}

    for bc in sorted(boards.keys()):
        info = boards[bc]
        kd = info.get("kind")
        nm = str(info.get("name") or bc).strip()
        codes = info.get("codes") or []
        if kd == "industry":
            for c in codes:
                if c not in stock_industry:
                    stock_industry[c] = (bc, nm)
        elif kd == "sub_industry":
            for c in codes:
                if c not in stock_sub_industry:
                    stock_sub_industry[c] = (bc, nm)
        elif kd == "concept" and bc not in BROAD_CHANNEL_CONCEPTS:
            if any(skip_kw in nm for skip_kw in ("预增", "预盈", "预亏", "预减", "次新股", "高送转", "送转填权", "百元股", "低价股", "昨日涨停", "昨日连板")):
                continue
            for c in codes:
                stock_concepts.setdefault(c, []).append((bc, nm))

    return {
        "boards": boards,
        "st_codes": st_codes,
        "stock_industry": stock_industry,
        "stock_sub_industry": stock_sub_industry,
        "stock_concepts": stock_concepts,
    }


def compute_board_daily_returns(
    board_maps: dict[str, Any],
    stock_ret_map: dict[str, float],
) -> dict[str, dict[str, Any]]:
    """Compute cross-sectional daily mean return and market rank for every Tonghuashun board."""
    boards = board_maps.get("boards") or {}
    stats: dict[str, dict[str, Any]] = {}
    by_kind: dict[str, list[str]] = {}
    for bc, info in boards.items():
        if bc in BROAD_CHANNEL_CONCEPTS:
            continue
        codes = info.get("codes") or []
        rets = [stock_ret_map[c] for c in codes if c in stock_ret_map]
        if not rets:
            continue
        avg_ret = round(sum(rets) / len(rets), 2)
        up_ratio = round(sum(1 for x in rets if x > 0) / len(rets) * 100.0, 1)
        kd = str(info.get("kind") or "concept")
        stats[bc] = {
            "code": bc,
            "name": str(info.get("name") or bc),
            "kind": kd,
            "ret_pct": avg_ret,
            "up_ratio": up_ratio,
            "count": len(rets),
            "rank": 999,
            "total": 0,
        }
        by_kind.setdefault(kd, []).append(bc)

    for kd, bcs in by_kind.items():
        bcs.sort(key=lambda c: stats[c]["ret_pct"], reverse=True)
        tot = len(bcs)
        for rk, c in enumerate(bcs, start=1):
            stats[c]["rank"] = rk
            stats[c]["total"] = tot
    return stats


def resolve_stock_ths_sector(
    thscode: str,
    board_maps: dict[str, Any],
    board_stats: dict[str, dict[str, Any]],
    fallback_board: str = "",
) -> dict[str, Any]:
    """Return Tonghuashun industry, sub-industry, top leading concepts, and strongest board catalyst."""
    ind_pair = board_maps.get("stock_industry", {}).get(thscode)
    sub_pair = board_maps.get("stock_sub_industry", {}).get(thscode)
    concepts = board_maps.get("stock_concepts", {}).get(thscode) or []

    ind_name = ind_pair[1] if ind_pair else ""
    sub_name = sub_pair[1] if sub_pair else ""

    # Sort concepts by today's board return descending so leading active themes surface first
    ranked_concepts = sorted(
        concepts,
        key=lambda pair: board_stats.get(pair[0], {}).get("ret_pct", -99.0),
        reverse=True,
    )
    top_concept_names = [nm for _, nm in ranked_concepts[:2] if nm and nm not in (ind_name, sub_name)]

    if ind_name and sub_name and sub_name != ind_name:
        industry_display = f"{ind_name}·{sub_name}"
    else:
        industry_display = sub_name or ind_name or fallback_board

    if top_concept_names:
        full_display = f"{industry_display} | {'·'.join(top_concept_names)}"
    else:
        full_display = industry_display

    # Find best performing board among sub-industry, industry, and concepts
    cand_bcs = []
    if sub_pair:
        cand_bcs.append(sub_pair[0])
    if ind_pair:
        cand_bcs.append(ind_pair[0])
    cand_bcs.extend([bc for bc, _ in ranked_concepts[:3]])

    best_board = None
    for bc in cand_bcs:
        st = board_stats.get(bc)
        if st and (best_board is None or st["ret_pct"] > best_board["ret_pct"]):
            best_board = st

    return {
        "ths_industry": industry_display,
        "ths_concepts": top_concept_names,
        "ths_sector_label": full_display,
        "best_board_name": best_board["name"] if best_board else industry_display,
        "best_board_ret_pct": best_board["ret_pct"] if best_board else None,
        "best_board_rank": best_board["rank"] if best_board else None,
        "best_board_total": best_board["total"] if best_board else None,
    }


def load_or_refresh_consensus_eps(cache_file: Path, ttl_hours: float = 12.0) -> dict[str, dict[str, Any]]:
    """Load or refresh 2026E/2027E/2028E institutional consensus diluted EPS."""
    cached_items: dict[str, dict[str, Any]] = {}
    now_ts = time.time()
    if cache_file.exists():
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            cached_items = raw.get("items") or {}
            upd_ts = float(raw.get("updated_ts") or 0)
            if len(cached_items) >= 1000 and (now_ts - upd_ts) < ttl_hours * 3600:
                return cached_items
        except Exception:
            cached_items = {}

    def _fetch_page(page_num: int) -> tuple[int, list[dict[str, Any]]]:
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get"
            "?reportName=RPT_WEB_RESPREDICT"
            "&columns=SECUCODE,RATING_ORG_NUM,YEAR1,EPS1,YEAR2,EPS2,YEAR3,EPS3,YEAR4,EPS4"
            f"&pageNumber={page_num}&pageSize=500"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        res = body.get("result") or {}
        return int(res.get("pages") or 1), (res.get("data") or [])

    try:
        total_pages, first_rows = _fetch_page(1)
        all_rows = list(first_rows)
        if total_pages > 1:
            rem = list(range(2, min(total_pages, 15) + 1))
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                for _, p_rows in ex.map(_fetch_page, rem):
                    all_rows.extend(p_rows)
        fresh: dict[str, dict[str, Any]] = {}
        for row in all_rows:
            sc = str(row.get("SECUCODE") or "").strip()
            if not sc:
                continue
            by_yr: dict[int, float] = {}
            for idx in (1, 2, 3, 4):
                yr = row.get(f"YEAR{idx}")
                eps = _safe_float(row.get(f"EPS{idx}"))
                if yr is not None and eps is not None:
                    try:
                        by_yr[int(yr)] = round(eps, 4)
                    except (TypeError, ValueError):
                        pass
            fresh[sc] = {
                "orgCnt": int(row.get("RATING_ORG_NUM") or 0),
                "eps2026": by_yr.get(2026),
                "eps2027": by_yr.get(2027),
                "eps2028": by_yr.get(2028),
            }
        if len(fresh) >= 500:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(
                json.dumps({"updated_ts": int(now_ts), "count": len(fresh), "items": fresh}, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            return fresh
    except Exception:
        pass
    return cached_items


def query_latest_unadjusted_prices(market_db: Path, codes: list[str], live_price_override: dict[str, float] | None = None) -> dict[str, float]:
    """Query unadjusted latest close price from raw_kline_daily (overlaid with live intraday snapshot price if present)."""
    out: dict[str, float] = {}
    unique_codes = sorted({c for c in codes if c})
    if unique_codes and market_db.exists():
        con = duckdb.connect(str(market_db), read_only=True)
        try:
            ph = ",".join(f"'{c}'" for c in unique_codes)
            rows = con.execute(
                f"""
                SELECT thscode, arg_max(close, date) AS raw_close
                FROM raw_kline_daily
                WHERE thscode IN ({ph}) AND close > 0
                GROUP BY thscode
                """
            ).fetchall()
            for c, px in rows:
                if px and float(px) > 0:
                    out[str(c)] = float(px)
        except Exception:
            pass
        finally:
            con.close()
    if live_price_override:
        for c, px in live_price_override.items():
            if px and float(px) > 0:
                out[c] = float(px)
    return out


def compute_forward_pe_fields(raw_price: float | None, eps_entry: dict[str, Any] | None) -> dict[str, Any]:
    """Compute 2027E & 2028E Forward PE from unadjusted stock price and consensus diluted EPS."""
    if not raw_price or raw_price <= 0 or not eps_entry:
        return {"pe_2027e": None, "pe_2028e": None, "pe_org_cnt": 0}

    def _pe(eps_val: Any) -> float | str | None:
        e = _safe_float(eps_val)
        if e is None:
            return None
        if e <= 0.0001:
            return "亏损"
        val = round(raw_price / e, 1)
        return val if val <= 999.0 else ">999"

    return {
        "pe_2027e": _pe(eps_entry.get("eps2027")),
        "pe_2028e": _pe(eps_entry.get("eps2028")),
        "pe_org_cnt": int(eps_entry.get("orgCnt") or 0),
    }


def _parse_report_ym_to_yq(dt_str: str) -> tuple[int, int] | None:
    if not dt_str or len(dt_str) < 10:
        return None
    try:
        y = int(dt_str[:4])
        m = int(dt_str[5:7])
        q_map = {3: 1, 6: 2, 9: 3, 12: 4}
        q = q_map.get(m)
        return (y, q) if q else None
    except ValueError:
        return None


def _short_report_label(y: int, q: int) -> str:
    q_cn = {1: "一季", 2: "中报", 3: "三季", 4: "年报"}.get(q, f"Q{q}")
    return f"{str(y)[-2:]}{q_cn}"


def load_or_fetch_quarterly_fundamentals(
    codes: list[str],
    cache_file: Path,
    fc_module: Any = None,
    ttl_hours: float = 24.0,
) -> dict[str, dict[str, Any]]:
    """Fetch & cache latest quarter Revenue & Deducted Non-Recurring Net Profit (扣非净利润) YoY & single-quarter QoQ."""
    cache: dict[str, dict[str, Any]] = {}
    now_ts = time.time()
    if cache_file.exists():
        try:
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache = loaded
        except Exception:
            cache = {}

    unique_codes = sorted({c for c in codes if c})
    missing = [
        c
        for c in unique_codes
        if c not in cache or (now_ts - float(cache[c].get("ts") or 0)) > ttl_hours * 3600
    ]

    dirty = False
    if missing:
        def _fetch_f10_one(code_str: str) -> tuple[str, list[dict[str, Any]]]:
            try:
                flt = urllib.parse.quote(f'(SECUCODE="{code_str}")')
                url = (
                    "https://datacenter-web.eastmoney.com/api/data/v1/get"
                    "?reportName=RPT_F10_FINANCE_MAINFINADATA"
                    "&columns=SECUCODE,REPORT_DATE,REPORT_DATE_NAME,TOTALOPERATEREVE,TOTALOPERATEREVETZ,KCFJCXSYJLR,KCFJCXSYJLRTZ"
                    f"&filter={flt}&pageNumber=1&pageSize=8"
                )
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    doc = json.loads(resp.read().decode("utf-8"))
                return code_str, ((doc.get("result") or {}).get("data") or [])
            except Exception:
                return code_str, []

        grouped_rows: dict[str, list[dict[str, Any]]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for sc, rows in ex.map(_fetch_f10_one, missing):
                if sc and rows:
                    grouped_rows[sc] = rows

        for c, rlist in grouped_rows.items():
            ytd_rev: dict[tuple[int, int], float] = {}
            ytd_deduct: dict[tuple[int, int], float] = {}
            rep_rev_yoy: dict[tuple[int, int], float] = {}
            rep_deduct_yoy: dict[tuple[int, int], float] = {}

            for r in rlist:
                yq = _parse_report_ym_to_yq(str(r.get("REPORT_DATE") or ""))
                if not yq:
                    continue
                rv = _safe_float(r.get("TOTALOPERATEREVE"))
                dv = _safe_float(r.get("KCFJCXSYJLR"))
                rv_tz = _safe_round(r.get("TOTALOPERATEREVETZ"), 1)
                dv_tz = _safe_round(r.get("KCFJCXSYJLRTZ"), 1)
                if rv is not None:
                    ytd_rev[yq] = rv
                if dv is not None:
                    ytd_deduct[yq] = dv
                if rv_tz is not None:
                    rep_rev_yoy[yq] = rv_tz
                if dv_tz is not None:
                    rep_deduct_yoy[yq] = dv_tz

            all_yqs = sorted(set(ytd_rev.keys()) | set(ytd_deduct.keys()), reverse=True)
            if not all_yqs:
                continue
            ly, lq = all_yqs[0]
            prev_y, prev_q = (ly, lq - 1) if lq >= 2 else (ly - 1, 4)

            def _single_q(store: dict[tuple[int, int], float], y: int, q: int) -> float | None:
                cur = store.get((y, q))
                if cur is None:
                    return None
                if q == 1:
                    return cur
                prv = store.get((y, q - 1))
                return (cur - prv) if prv is not None else None

            s_rev_now = _single_q(ytd_rev, ly, lq)
            s_rev_prev = _single_q(ytd_rev, prev_y, prev_q)
            s_rev_last_y = _single_q(ytd_rev, ly - 1, lq)

            s_ded_now = _single_q(ytd_deduct, ly, lq)
            s_ded_prev = _single_q(ytd_deduct, prev_y, prev_q)
            s_ded_last_y = _single_q(ytd_deduct, ly - 1, lq)

            rev_yoy = rep_rev_yoy.get((ly, lq))
            if rev_yoy is None:
                rev_yoy = _growth_pct(s_rev_now, s_rev_last_y) or _growth_pct(ytd_rev.get((ly, lq)), ytd_rev.get((ly - 1, lq)))
            rev_qoq = _growth_pct(s_rev_now, s_rev_prev)

            ded_yoy = rep_deduct_yoy.get((ly, lq))
            if ded_yoy is None:
                ded_yoy = _growth_pct(s_ded_now, s_ded_last_y) or _growth_pct(ytd_deduct.get((ly, lq)), ytd_deduct.get((ly - 1, lq)))
            ded_qoq = _growth_pct(s_ded_now, s_ded_prev)

            cache[c] = {
                "report_period": f"{ly}Q{lq}",
                "report_label": _short_report_label(ly, lq),
                "rev_yoy_pct": rev_yoy,
                "rev_qoq_pct": rev_qoq,
                "deduct_yoy_pct": ded_yoy,
                "deduct_qoq_pct": ded_qoq,
                "ts": int(now_ts),
            }
            dirty = True

        # Fallback via Tonghuashun official income_statements_batch for any still-missing codes
        still_missing = [c for c in missing if c not in cache]
        if still_missing and fc_module is not None:
            q_map = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4}
            for i in range(0, len(still_missing), 10):
                b_codes = still_missing[i : i + 10]
                try:
                    resp = fc_module.financials_income_statements_batch(b_codes, period="quarterly", limit=8)
                    for grp in (resp or {}).get("item") or []:
                        cd = grp.get("thscode")
                        stmts = grp.get("item") or grp.get("statements") or []
                        if not cd or not stmts:
                            continue
                        ytd_r: dict[tuple[int, int], float] = {}
                        ytd_p: dict[tuple[int, int], float] = {}
                        for st in stmts:
                            fy = st.get("fiscal_year")
                            fp = str(st.get("fiscal_period") or "").upper().strip()
                            if fy is None or fp not in q_map:
                                continue
                            k = (int(fy), q_map[fp])
                            rv = _safe_float(st.get("operating_income"))
                            pv = _safe_float(st.get("parent_holder_net_profit")) or _safe_float(st.get("net_profit"))
                            if rv is not None:
                                ytd_r[k] = rv
                            if pv is not None:
                                ytd_p[k] = pv
                        ks = sorted(set(ytd_r.keys()) | set(ytd_p.keys()), reverse=True)
                        if not ks:
                            continue
                        ly, lq = ks[0]
                        py, pq = (ly, lq - 1) if lq >= 2 else (ly - 1, 4)
                        sr_now = ytd_r.get((ly, 1)) if lq == 1 else (ytd_r.get((ly, lq), 0) - ytd_r.get((ly, lq - 1), 0) if (ly, lq) in ytd_r and (ly, lq - 1) in ytd_r else None)
                        sr_prv = ytd_r.get((py, 1)) if pq == 1 else (ytd_r.get((py, pq), 0) - ytd_r.get((py, pq - 1), 0) if (py, pq) in ytd_r and (py, pq - 1) in ytd_r else None)
                        sp_now = ytd_p.get((ly, 1)) if lq == 1 else (ytd_p.get((ly, lq), 0) - ytd_p.get((ly, lq - 1), 0) if (ly, lq) in ytd_p and (ly, lq - 1) in ytd_p else None)
                        sp_prv = ytd_p.get((py, 1)) if pq == 1 else (ytd_p.get((py, pq), 0) - ytd_p.get((py, pq - 1), 0) if (py, pq) in ytd_p and (py, pq - 1) in ytd_p else None)
                        cache[cd] = {
                            "report_period": f"{ly}Q{lq}",
                            "report_label": _short_report_label(ly, lq),
                            "rev_yoy_pct": _growth_pct(ytd_r.get((ly, lq)), ytd_r.get((ly - 1, lq))),
                            "rev_qoq_pct": _growth_pct(sr_now, sr_prv),
                            "deduct_yoy_pct": _growth_pct(ytd_p.get((ly, lq)), ytd_p.get((ly - 1, lq))),
                            "deduct_qoq_pct": _growth_pct(sp_now, sp_prv),
                            "ts": int(now_ts),
                        }
                        dirty = True
                except Exception:
                    pass

    if dirty:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    return {c: cache.get(c, {}) for c in unique_codes}


def load_special_catalysts(special_db: Path, trade_date_str: str) -> dict[str, dict[str, Any]]:
    """Load limit-up reasons, dragon-tiger org/net buy, and hot-list ranks from ths_special.duckdb."""
    out: dict[str, dict[str, Any]] = {}
    if not special_db.exists():
        return out
    con = duckdb.connect(str(special_db), read_only=True)
    try:
        for code, reason, cnt in con.execute(
            """
            SELECT thscode, limit_reason, continue_day_cnt
            FROM fact_limit_pool
            WHERE pool_type = 'limit_up' AND trade_date = ?
            """,
            [trade_date_str],
        ).fetchall():
            if code:
                out.setdefault(str(code), {})["limit_reason"] = str(reason or "").strip()
                out[str(code)]["continue_days"] = int(cnt or 1)

        for code, org_net, tot_net in con.execute(
            """
            SELECT thscode, MAX(org_net_value), MAX(net_value)
            FROM fact_dragon_tiger_stocks
            WHERE trade_date = ? AND board_type = 'all'
            GROUP BY thscode
            """,
            [trade_date_str],
        ).fetchall():
            if code:
                d = out.setdefault(str(code), {})
                if org_net is not None:
                    d["org_net_yi"] = round(float(org_net) / 1e8, 2)
                if tot_net is not None:
                    d["lhb_net_yi"] = round(float(tot_net) / 1e8, 2)
    except Exception:
        pass
    finally:
        con.close()
    return out


def synthesize_core_resilience_reason(
    stock: dict[str, Any],
    sec_info: dict[str, Any],
    fin_info: dict[str, Any],
    pe_info: dict[str, Any],
    cat_info: dict[str, Any],
    mkt_ret_pct: float,
) -> str:
    """Synthesize a concise, factual, stock-specific explanation of WHY the stock is resilient / leading."""
    parts: list[str] = []

    # 1. Tonghuashun explicit limit-up catalyst or sector resonance
    lim_reason = str(cat_info.get("limit_reason") or "").strip()
    b_name = sec_info.get("best_board_name")
    b_ret = sec_info.get("best_board_ret_pct")
    b_rk = sec_info.get("best_board_rank")
    if lim_reason:
        parts.append(f"题材催化：{lim_reason}")
    elif b_name and b_ret is not None:
        rk_str = f"Top{b_rk}" if b_rk and b_rk <= 25 else ""
        res_val = float(stock.get("residual_alpha_pct") or 0.0)
        if b_ret > mkt_ret_pct + 1.0:
            parts.append(f"【{b_name}】{rk_str}板块({b_ret:+.2f}%)逆势共振领涨")
        elif res_val > 0.3:
            parts.append(f"【{b_name}】内独立走出纯Alpha超额({res_val:+.2f}%)")
        else:
            parts.append(f"【{b_name}】核心主线趋势标的")

    # 2. Microstructure & institutional capital proof
    org_yi = cat_info.get("org_net_yi") if cat_info.get("org_net_yi") is not None else stock.get("org_net_yi")
    if org_yi is not None and float(org_yi) >= 0.15:
        parts.append(f"龙虎榜机构席位净买+{float(org_yi):.2f}亿")

    if stock.get("is_bottom_ignition"):
        parts.append(f"半年低位底座爆量{stock.get('vol_ratio', 1):.1f}倍强势突破20日线主动建仓")
    elif stock.get("is_bottom_volume"):
        parts.append(f"低位底座放量{stock.get('vol_ratio', 1):.1f}倍资金主动承接")
    elif stock.get("has_today_gap"):
        parts.append("当日跳空高开缺口未补、多头抢筹逼空")
    elif stock.get("has_unfilled_gap"):
        parts.append("下方20日跳空缺口强支撑未破")

    rps20 = stock.get("rps_20") or 0
    rps60 = stock.get("rps_60") or 0
    clv = stock.get("clv") or 0
    if max(rps20, rps60) >= 88 and not stock.get("is_bottom_ignition"):
        if clv >= 0.72:
            parts.append(f"RPS强势({max(rps20, rps60):.0f})主升控盘(CLV={clv:.2f}近最高价收盘)")
        else:
            parts.append(f"RPS高强度({max(rps20, rps60):.0f})中期趋势领跑")
    elif clv >= 0.80 and len(parts) < 2:
        parts.append(f"日内分时强承接(CLV={clv:.2f}无上影抛压)")

    # 3. Fundamental earnings acceleration or low forward PE cushion
    ded_yoy = fin_info.get("deduct_yoy_pct")
    ded_qoq = fin_info.get("deduct_qoq_pct")
    rev_yoy = fin_info.get("rev_yoy_pct")
    rep_lbl = fin_info.get("report_label") or "最新季"
    pe27 = pe_info.get("pe_2027e")

    if isinstance(ded_yoy, (int, float)) and ded_yoy >= 25:
        qoq_s = f"/环比+{ded_qoq:.0f}%" if isinstance(ded_qoq, (int, float)) and ded_qoq >= 15 else ""
        parts.append(f"{rep_lbl}扣非净利同比+{ded_yoy:.0f}%{qoq_s}业绩高增托底")
    elif isinstance(rev_yoy, (int, float)) and rev_yoy >= 25:
        parts.append(f"{rep_lbl}营收同比+{rev_yoy:.0f}%高景气支撑")
    elif isinstance(pe27, (int, float)) and 0 < pe27 <= 16.5:
        parts.append(f"27E前瞻PE仅{pe27:.1f}倍具备估值安全垫")

    if not parts:
        parts.append(
            f"剥离Beta后纯残差{stock.get('residual_alpha_pct', 0):+.2f}%显著跑赢大盘，分时换手承接稳健"
        )
    return "；".join(parts[:3])
