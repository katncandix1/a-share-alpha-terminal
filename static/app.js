/* Synchronized Desktop Web & Mobile Touch Browser Client (5 Core Pools · Zero ST · Zero SML Scatter)
   Dual Runtime: Local SSE (/api/stream) + GitHub Pages Cloud Sync (./data/version.json) */
(() => {
  const IS_STATIC_PAGES = Boolean(
    window.__STATIC_PAGES_MODE__ ||
      (typeof window.location !== "undefined" &&
        (window.location.hostname.endsWith("github.io") ||
          window.location.protocol === "file:"))
  );

  const initialUrlView = (() => {
    try {
      const v = new URLSearchParams(window.location.search).get("view");
      return v === "mobile" || v === "desktop" || v === "auto" ? v : "auto";
    } catch (e) {
      return "auto";
    }
  })();

  const initialPool = (() => {
    try {
      const p = new URLSearchParams(window.location.search).get("pool");
      if (["regime", "intraday", "featured_today", "featured_yesterday", "featured_day_before"].includes(p)) {
        return p;
      }
      return "regime";
    } catch (e) {
      return "regime";
    }
  })();

  const POOL_KEYS = [
    "regime",
    "intraday",
    "featured_today",
    "featured_yesterday",
    "featured_day_before",
  ];

  const state = {
    payload: null,
    snapshotRev: 0,
    poolMode: initialPool, // "regime" | "intraday" | "featured_today" | "featured_yesterday" | "featured_day_before"
    activeRegime: "CRASH",
    deviceMode: initialUrlView, // "auto" | "desktop" | "mobile"
    mobileFiltersOpen: false,
    minAlpha: 0.5,
    minUpBeta: 0.8,
    boardFilter: "ALL",
    onlyBottomVol: false,
    onlyUnfilledGap: false,
    searchQuery: "",
    selectedCode: null,
    nextRunEpochMs: null,
    nextRunLabel: "",
    sseConnected: false,
  };

  const el = (id) => document.getElementById(id);

  function isDefensiveNonSt(item) {
    if (!item) return false;
    const nm = String(item.name || "")
      .normalize("NFKC")
      .toUpperCase()
      .replace(/\s+/g, "");
    if (!nm) return true;
    if (nm.includes("ST") || nm.includes("退")) return false;
    return true;
  }

  function computeLiveBeijingSchedule() {
    const nowMs = Date.now();
    const cstDate = new Date(nowMs + 8 * 3600 * 1000);
    const dow = cstDate.getUTCDay();
    const hm = cstDate.getUTCHours() * 60 + cstDate.getUTCMinutes();
    const isWeekday = dow >= 1 && dow <= 5;

    let isIntraday = false;
    let phaseLabel = "盘后休市 · 云端每日复权日结与精选归档";
    if (!isWeekday) {
      phaseLabel = "周末休市 · 保持最新周五收盘截面与精选归档";
    } else if (hm >= 9 * 60 + 15 && hm < 9 * 60 + 30) {
      isIntraday = true;
      phaseLabel = "盘前集合竞价 · 09:34启动首轮Top5同步";
    } else if (hm >= 9 * 60 + 30 && hm <= 11 * 60 + 35) {
      isIntraday = true;
      phaseLabel = "盘中连续竞价(早盘) · 每30分钟动态更新必买Top5";
    } else if (hm > 11 * 60 + 35 && hm < 13 * 60) {
      isIntraday = true;
      phaseLabel = "午间休市 · 保持11:30盘中Top5截面";
    } else if (hm >= 13 * 60 && hm <= 15 * 60 + 6) {
      isIntraday = true;
      phaseLabel = "盘中连续竞价(午盘) · 每30分钟动态更新必买Top5";
    }

    const slots = [
      [9, 34, "盘中30m截面 (09:34)"],
      [10, 4, "盘中30m截面 (10:04)"],
      [10, 34, "盘中30m截面 (10:34)"],
      [11, 4, "盘中30m截面 (11:04)"],
      [11, 34, "午盘收盘截面 (11:34)"],
      [13, 4, "盘中30m截面 (13:04)"],
      [13, 34, "盘中30m截面 (13:34)"],
      [14, 4, "盘中30m截面 (14:04)"],
      [14, 34, "盘中30m截面 (14:34)"],
      [15, 6, "收盘定格截面 (15:06)"],
      [15, 36, "盘后精选初结 (15:36)"],
      [17, 42, "盘后龙虎榜终结 (17:42)"],
    ];

    for (let addDays = 0; addDays < 8; addDays++) {
      const candBase = new Date(nowMs + 8 * 3600 * 1000 + addDays * 86400 * 1000);
      const cdow = candBase.getUTCDay();
      if (cdow === 0 || cdow === 6) continue;
      const y = candBase.getUTCFullYear();
      const m = candBase.getUTCMonth();
      const d = candBase.getUTCDate();
      for (const [sh, sm, slabel] of slots) {
        const slotEpochMs = Date.UTC(y, m, d, sh, sm, 0) - 8 * 3600 * 1000;
        if (slotEpochMs > nowMs + 2000) {
          return {
            isIntraday,
            phaseLabel,
            nextRunEpochMs: slotEpochMs,
            label: slabel,
          };
        }
      }
    }
    return {
      isIntraday,
      phaseLabel,
      nextRunEpochMs: nowMs + 1800 * 1000,
      label: "云端定时同步",
    };
  }

  function isEffectiveMobile() {
    if (state.deviceMode === "mobile") return true;
    if (state.deviceMode === "desktop") return false;
    return window.innerWidth < 768;
  }

  function applyLayoutClasses() {
    const mobile = isEffectiveMobile();
    document.body.classList.toggle("layout-mobile", mobile);
    document.body.classList.toggle(
      "force-mobile-preview",
      state.deviceMode === "mobile" && window.innerWidth >= 768
    );
    ["auto", "desktop", "mobile"].forEach((m) => {
      const b = el(`btn-mode-${m}`);
      if (b) b.classList.toggle("active", state.deviceMode === m);
    });
  }

  function fmtPct(v, signed = true, digits = 2) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v);
    const prefix = signed && n > 0 ? "+" : "";
    return `${prefix}${n.toFixed(digits)}%`;
  }

  function fmtGrowth(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) {
      return `<span style="color:var(--ink-tertiary);">--</span>`;
    }
    const n = Number(v);
    const cls = n > 0 ? "val-up" : n < 0 ? "val-down" : "";
    const pfx = n > 0 ? "+" : "";
    const str = Math.abs(n) >= 100 ? `${pfx}${n.toFixed(0)}%` : `${pfx}${n.toFixed(1)}%`;
    return `<span class="${cls}" style="font-weight:700;">${str}</span>`;
  }

  function fmtPe(v) {
    if (v === null || v === undefined || v === "") return "--";
    if (v === "亏损") return `<span style="color:var(--cn-down); font-weight:600;">亏损</span>`;
    const n = Number(v);
    if (Number.isNaN(n) || n <= 0) return "--";
    const hi = n <= 18 ? `style="color:var(--navy-accent); font-weight:800;"` : `style="font-weight:700;"`;
    return `<span ${hi}>${n.toFixed(1)}x</span>`;
  }

  function fmtRpsVal(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v);
    const cls = n >= 85 ? "val-up" : "";
    const wt = n >= 85 ? "font-weight:800;" : "font-weight:600;";
    return `<span class="${cls}" style="${wt}">${n.toFixed(0)}</span>`;
  }

  function colorClass(v) {
    const n = Number(v);
    if (Number.isNaN(n) || n === 0) return "";
    return n > 0 ? "val-up" : "val-down";
  }

  function flashSyncIndicator(label) {
    const pill = el("sync-live-pill");
    const txt = el("sync-pill-text");
    if (!pill || !txt) return;
    const revShort = String(state.snapshotRev).slice(-4);
    txt.textContent = label || `双端已同步 · #${revShort}`;
    pill.classList.add("flash");
    setTimeout(() => pill.classList.remove("flash"), 900);
  }

  function applyPayload(data) {
    if (!data || !data.regimes) return;
    const firstLoad = state.payload === null;
    state.payload = data;
    if (data.snapshot_rev) {
      state.snapshotRev = data.snapshot_rev;
    }
    if (IS_STATIC_PAGES) {
      const liveSched = computeLiveBeijingSchedule();
      state.nextRunEpochMs = liveSched.nextRunEpochMs;
      state.nextRunLabel = liveSched.label;
      data.session = {
        ...(data.session || {}),
        is_intraday: liveSched.isIntraday,
        phase_label: liveSched.phaseLabel,
      };
      data.schedule = {
        ...(data.schedule || {}),
        next_run_epoch_ms: liveSched.nextRunEpochMs,
        label: liveSched.label,
      };
    } else if (data.schedule && data.schedule.next_run_epoch_ms) {
      state.nextRunEpochMs = data.schedule.next_run_epoch_ms;
      state.nextRunLabel = data.schedule.label || "";
    }
    if (firstLoad && data.detected_regime && data.regimes[data.detected_regime]) {
      state.activeRegime = data.detected_regime;
    }
    const revShort = String(state.snapshotRev || "").slice(-4);
    el("sync-pill-text").textContent = revShort
      ? `双端实时同步 · #${revShort}`
      : "双端实时同步在线";
    renderAll();
  }

  async function fetchDashboard() {
    try {
      const url = IS_STATIC_PAGES
        ? `./data/dashboard.json?v=${Date.now()}`
        : "/api/dashboard";
      const res = await fetch(url, { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      const changed = data.snapshot_rev && data.snapshot_rev !== state.snapshotRev;
      applyPayload(data);
      if (changed) flashSyncIndicator();
    } catch (e) {
      // Preserve active SSR/cached payload
    }
  }

  async function checkSyncVersion() {
    try {
      const url = IS_STATIC_PAGES
        ? `./data/version.json?t=${Date.now()}`
        : "/api/sync-version";
      const res = await fetch(url, { cache: "no-store" });
      if (!res.ok) return;
      const doc = await res.json();
      if (!IS_STATIC_PAGES && doc.next_schedule && doc.next_schedule.next_run_epoch_ms) {
        state.nextRunEpochMs = doc.next_schedule.next_run_epoch_ms;
      }
      if (doc.snapshot_rev && doc.snapshot_rev !== state.snapshotRev) {
        await fetchDashboard();
      }
    } catch (e) {
      // Ignore transient network errors
    }
  }

  function connectSseStream() {
    if (IS_STATIC_PAGES || typeof EventSource === "undefined") return;
    try {
      const es = new EventSource("/api/stream");
      es.addEventListener("sync", (ev) => {
        state.sseConnected = true;
        try {
          const msg = JSON.parse(ev.data);
          if (msg.snapshot_rev && msg.snapshot_rev !== state.snapshotRev) {
            fetchDashboard();
          }
        } catch (err) {
          // Ignore malformed SSE frame
        }
      });
      es.onerror = () => {
        state.sseConnected = false;
      };
    } catch (e) {
      state.sseConnected = false;
    }
  }

  function renderLogsList(logs) {
    const box = el("scheduler-log-list");
    if (!logs || logs.length === 0) {
      box.textContent = "暂无调度记录";
      return;
    }
    box.innerHTML = logs
      .map(
        (l) =>
          `<div style="padding:3px 0; border-bottom:1px dashed var(--border-hairline);">` +
          `<span style="color:var(--ink-tertiary);">[${l.time}]</span> ` +
          `<strong>${l.job_type}</strong> (${l.status}) — ${l.detail}</div>`
      )
      .join("");
  }

  async function fetchLogs() {
    if (state.payload && Array.isArray(state.payload.logs)) {
      renderLogsList(state.payload.logs);
    }
    if (IS_STATIC_PAGES) return;
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      if (!res.ok) return;
      const doc = await res.json();
      if (Array.isArray(doc.logs)) renderLogsList(doc.logs);
    } catch (e) {
      if (!state.payload || !Array.isArray(state.payload.logs)) {
        el("scheduler-log-list").textContent = "日志读取失败";
      }
    }
  }

  function getRawPoolList(p) {
    if (!p) return [];
    if (state.poolMode === "intraday") {
      return (p.intraday_picks?.items || []).filter(isDefensiveNonSt);
    }
    if (state.poolMode === "featured_today") {
      return (p.featured_today?.items || []).filter(isDefensiveNonSt);
    }
    if (state.poolMode === "featured_yesterday") {
      return (p.featured_yesterday?.items || []).filter(isDefensiveNonSt);
    }
    if (state.poolMode === "featured_day_before") {
      return (p.featured_day_before?.items || []).filter(isDefensiveNonSt);
    }
    const regObj = p.regimes?.[state.activeRegime];
    return ((regObj && regObj.leaders) || []).filter(isDefensiveNonSt);
  }

  function getFilteredPoolRows(p) {
    const raw = getRawPoolList(p);
    const q = state.searchQuery.trim().toLowerCase();
    const isRegimeMode = state.poolMode === "regime";
    return raw.filter((item) => {
      if (state.onlyBottomVol && !item.is_bottom_volume) return false;
      if (state.onlyUnfilledGap && !item.has_unfilled_gap) return false;
      if (isRegimeMode) {
        const alphaMetric =
          state.activeRegime === "CHOP" ? item.cum10_residual_pct : item.residual_alpha_pct;
        if (alphaMetric < state.minAlpha) return false;
        if (
          !(item.is_bottom_ignition && state.minUpBeta <= 0.8) &&
          item.upside_beta < state.minUpBeta
        ) {
          return false;
        }
      }
      if (state.boardFilter !== "ALL") {
        if (state.boardFilter === "主板") {
          if (!String(item.board_group).includes("主板")) return false;
        } else if (!String(item.board_group).includes(state.boardFilter)) {
          return false;
        }
      }
      if (q) {
        const hay = `${item.thscode} ${item.name} ${item.board_group} ${item.ths_sector_label || ""} ${item.core_resilience_reason || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function findStockInActiveOrAnyPool(code) {
    const p = state.payload;
    if (!p || !code) return null;
    const activeRaw = getRawPoolList(p);
    const hitActive = activeRaw.find((x) => x.thscode === code);
    if (hitActive) return hitActive;

    for (const pk of ["intraday_picks", "featured_today", "featured_yesterday", "featured_day_before"]) {
      const hit = (p[pk]?.items || []).find((x) => x.thscode === code);
      if (hit) return hit;
    }
    for (const rk of ["CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"]) {
      const hit = (p.regimes?.[rk]?.leaders || []).find((x) => x.thscode === code);
      if (hit) return hit;
    }
    return null;
  }

  function updatePoolBadges(p) {
    const regObj = p.regimes?.[state.activeRegime];
    const regCount = ((regObj && regObj.leaders) || []).filter(isDefensiveNonSt).length;
    const intra = p.intraday_picks || {};
    const intraItems = (intra.items || []).filter(isDefensiveNonSt);
    const newCnt = Number(intra.newly_added_count || 0);
    const intraTxt = newCnt > 0 ? `5+${newCnt}` : String(intraItems.length || 5);

    const ftCnt = ((p.featured_today && p.featured_today.items) || []).length;
    const fyCnt = ((p.featured_yesterday && p.featured_yesterday.items) || []).length;
    const fdCnt = ((p.featured_day_before && p.featured_day_before.items) || []).length;

    el("badge-pool-regime").textContent = `${regCount}只`;
    el("badge-pool-intraday").textContent = `${intraTxt}只`;
    el("badge-pool-featured_today").textContent = `${ftCnt}只`;
    el("badge-pool-featured_yesterday").textContent = `${fyCnt}只`;
    el("badge-pool-featured_day_before").textContent = `${fdCnt}只`;

    el("m-badge-regime").textContent = `${regCount}只`;
    el("m-badge-intraday").textContent = newCnt > 0 ? `5+${newCnt}只` : `Top${intraItems.length || 5}`;
    el("m-badge-featured_today").textContent = `${ftCnt}只`;
    el("m-badge-featured_yesterday").textContent = `${fyCnt}只`;
    el("m-badge-featured_day_before").textContent = `${fdCnt}只`;

    POOL_KEYS.forEach((pk) => {
      const topBtn = el(`pool-btn-${pk}`);
      if (topBtn) topBtn.classList.toggle("active", state.poolMode === pk);
      const mBtn = el(`m-nav-${pk}`);
      if (mBtn) mBtn.classList.toggle("active", state.poolMode === pk);
    });
  }

  function updateSummaryStripAndTitles(p, rawPool, filteredRows) {
    const regObj = p.regimes?.[state.activeRegime];
    const bvolCnt = rawPool.filter((x) => x.is_bottom_volume).length;
    const gapCnt = rawPool.filter((x) => x.has_unfilled_gap).length;
    el("bvol-count-badge").textContent = String(bvolCnt);
    el("gap-count-badge").textContent = String(gapCnt);

    const regimeNav = el("regime-sub-nav");
    regimeNav.style.display = state.poolMode === "regime" ? "" : "none";

    document.querySelectorAll(".regime-only-filter").forEach((node) => {
      node.style.display = state.poolMode === "regime" ? "" : "none";
    });

    const k1L = el("kpi-1-label");
    const k1V = el("kpi-1-val");
    const k2L = el("kpi-2-label");
    const k2V = el("kpi-2-val");
    const k3L = el("kpi-3-label");
    const k3V = el("kpi-3-val");
    const k4L = el("kpi-4-label");
    const k4V = el("kpi-4-val");

    if (state.poolMode === "regime" && regObj) {
      el("active-regime-desc").textContent = regObj.scenario_note || regObj.meta.benchmark_desc;
      el("active-regime-formula").textContent = regObj.meta.core_formula;
      el("table-panel-title").textContent = `${regObj.meta.label} — 严选强于大盘领涨股 (${filteredRows.length}只，0只ST)`;

      const mktRet = regObj.mkt_return_pct;
      k1L.textContent = "该环境全A中位数 (R_m)";
      k1V.textContent = fmtPct(mktRet);
      k1V.className = `kpi-val tabular ${colorClass(mktRet)}`;

      k2L.textContent = "强于大盘入选股";
      k2V.textContent = `${filteredRows.length} 只`;
      k2V.className = "kpi-val tabular val-up";

      k3L.textContent = "底部放量 / 未补缺口";
      k3V.textContent = `${bvolCnt} / ${gapCnt} 只`;
      k3V.className = "kpi-val tabular";

      const ftAvg = p.featured_today?.avg_max_gain_pct;
      k4L.textContent = "今日精选冲高胜率";
      k4V.textContent = p.featured_today
        ? `${p.featured_today.positive_max_count}/${p.featured_today.total_count} (${fmtPct(ftAvg)})`
        : "--";
      k4V.className = "kpi-val tabular val-up";
      return;
    }

    if (state.poolMode === "intraday") {
      const intra = p.intraday_picks || {};
      const newCnt = Number(intra.newly_added_count || 0);
      el("active-regime-desc").textContent =
        `盘中最值得买入 Top 5 动态池 (${intra.trade_date || p.trade_date}) · 严选未封死涨停100%可买、分时强承接(CLV≥0.78)且具备立马上攻与持续领涨潜力的核心票；每 30 分钟行情更新若有新晋 Top5 自动追加并跟踪入选后涨跌`;
      el("active-regime-formula").textContent =
        "标准: 100%可买(未封板) & R_i > R_m+1.2% & CLV ≥ 0.78 & 站稳10/20日线 & 成交额 ≥ 2亿 · 每30分钟动态追加新晋必买股";
      el("table-panel-title").textContent =
        `盘中最值得买入 Top 5 实时追踪池（当前共 ${filteredRows.length} 只${newCnt > 0 ? `，含盘中新增 ${newCnt} 只` : ""}）`;

      const mktMed = p.market_breadth?.mkt_median_pct ?? 0;
      k1L.textContent = "今日全A中位数";
      k1V.textContent = fmtPct(mktMed);
      k1V.className = `kpi-val tabular ${colorClass(mktMed)}`;

      k2L.textContent = "当前在榜必买 Top5";
      k2V.textContent = `${intra.current_top5_count || Math.min(5, filteredRows.length)} 只`;
      k2V.className = "kpi-val tabular val-up";

      k3L.textContent = "30分钟动态新增";
      k3V.textContent = `+${newCnt} 只`;
      k3V.className = "kpi-val tabular val-up";

      const avgRet =
        filteredRows.length > 0
          ? filteredRows.reduce((s, x) => s + Number(x.ret_pct || 0), 0) / filteredRows.length
          : 0;
      k4L.textContent = "盘中池当日平均涨幅";
      k4V.textContent = fmtPct(avgRet);
      k4V.className = `kpi-val tabular ${colorClass(avgRet)}`;
      return;
    }

    // Featured Today / Yesterday / Day-Before
    const bucket =
      state.poolMode === "featured_today"
        ? p.featured_today
        : state.poolMode === "featured_yesterday"
        ? p.featured_yesterday
        : p.featured_day_before;
    const labelMap = {
      featured_today: "今日精选 Top 10（基于上一交易日表现挑出今日最值得买入 10 股）",
      featured_yesterday: "昨日精选 Top 10 实盘归档（保存昨日精选并持续跟踪买入后表现）",
      featured_day_before: "前日精选 Top 10 实盘归档（保存前日精选并持续跟踪买入后表现）",
    };
    const bTitle = labelMap[state.poolMode] || "精选 Top 10";
    const tDate = bucket?.target_date || "--";
    const bDate = bucket?.basis_date || "--";

    el("active-regime-desc").textContent =
      `${bTitle} · 严格依据 ${bDate} 收盘机构趋势起爆模型选出，用于 ${tDate} 实盘买入跟踪（剔除高位放量高潮股，锁定买后立马上攻、持续性强的趋势起跳点）`;
    el("active-regime-formula").textContent =
      `选股基准日: ${bDate} → 实盘目标日: ${tDate} | 反高潮趋势起跳模型: 10日累残差≥+2.5% & CLV≥0.75 & MA10≥MA20上行 & RPS60≥72`;
    el("table-panel-title").textContent = `${bucket?.title || "精选"} Top 10（目标日 ${tDate} ← 依据 ${bDate} 选出）`;

    const avgD1 = bucket?.avg_day1_ret_pct ?? 0;
    const avgMax = bucket?.avg_max_gain_pct ?? 0;
    const avgCum = bucket?.avg_hold_cum_pct ?? 0;
    const winCnt = bucket?.positive_max_count ?? 0;
    const totCnt = bucket?.total_count ?? filteredRows.length;

    k1L.textContent = "入选首日平均表现";
    k1V.textContent = fmtPct(avgD1);
    k1V.className = `kpi-val tabular ${colorClass(avgD1)}`;

    k2L.textContent = "入选后平均最高涨幅";
    k2V.textContent = fmtPct(avgMax);
    k2V.className = `kpi-val tabular ${colorClass(avgMax)}`;

    k3L.textContent = "买后冲高盈利胜率";
    k3V.textContent = `${winCnt} / ${totCnt} 只`;
    k3V.className = "kpi-val tabular val-up";

    k4L.textContent = "持有至今累计均收益";
    k4V.textContent = fmtPct(avgCum);
    k4V.className = `kpi-val tabular ${colorClass(avgCum)}`;
  }

  function renderAll() {
    applyLayoutClasses();
    if (!state.payload) return;
    const p = state.payload;
    const regObj = p.regimes?.[state.activeRegime];
    if (!regObj) return;

    const sess = p.session || {};
    el("session-dot").className = "status-dot" + (sess.is_intraday ? " intraday" : "");
    el("session-phase-text").textContent = sess.phase_label || "市场时钟就绪";
    if (p.schedule) {
      el("next-run-label").textContent = `· ${p.schedule.label || ""}`;
    }

    const banner = el("data-mode-banner");
    if (p.is_sandbox_sample) {
      banner.className = "notice-banner sandbox";
      el("data-mode-text").innerHTML =
        `<strong>[沙盘推演样本 · 非实时行情]</strong> 尚未检测到 <code>HITHINK_FINANCE_API_KEY</code>，点击右上角「调度与同步状态」接入同花顺实盘。`;
    } else {
      banner.className = "notice-banner live";
      const kindText = p.update_kind === "INTRADAY_30M" ? "盘中30分钟实时截面" : "盘后全市场复权日结";
      el("data-mode-text").innerHTML =
        `<strong>[同花顺实盘双端同步]</strong> 最新交易日 <strong>${p.trade_date}</strong> · ${kindText} · 非ST池 ${p.market_breadth?.total_stocks || "--"} 只 A 股（前复权 qfq · 全A中位数 ${fmtPct(p.market_breadth?.mkt_median_pct)}）`;
    }
    el("updated-at-label").textContent = `更新于 ${p.updated_at || ""}`;
    el("footer-source-text").textContent = `数据源：${p.source_attribution}（非投资建议）`;

    ["CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"].forEach((rk) => {
      const tab = el(`regime-tab-${rk}`);
      if (tab) tab.classList.toggle("active", rk === state.activeRegime);
      const bdg = el(`detected-badge-${rk}`);
      if (bdg) bdg.style.display = p.detected_regime === rk ? "inline-block" : "none";
    });

    updatePoolBadges(p);

    const rawPool = getRawPoolList(p);
    const filteredRows = getFilteredPoolRows(p);
    updateSummaryStripAndTitles(p, rawPool, filteredRows);

    const filterBar = el("leaders-filter-bar");
    filterBar.classList.toggle("mobile-expanded", state.mobileFiltersOpen);

    if (!state.selectedCode || !filteredRows.some((x) => x.thscode === state.selectedCode)) {
      state.selectedCode = filteredRows[0]?.thscode || rawPool[0]?.thscode || null;
    }

    renderDesktopTable(filteredRows);
    renderMobileCards(filteredRows);

    const selectedItem =
      filteredRows.find((x) => x.thscode === state.selectedCode) ||
      findStockInActiveOrAnyPool(state.selectedCode) ||
      filteredRows[0] ||
      null;
    renderInspector(selectedItem, regObj, "stock-inspector-body", "inspector-score-badge");
  }

  function renderDesktopTable(rows) {
    const isFeatured = state.poolMode.startsWith("featured_");
    const isIntraday = state.poolMode === "intraday";

    const priceColTitle = isFeatured
      ? "基准价→现价 / 入选表现"
      : isIntraday
      ? "现价 / 今日&入选后涨跌"
      : "现价 / 当日涨跌";

    el("quant-table-head").innerHTML = `
      <tr>
        <th>标的 / 同花顺所属板块</th>
        <th>${priceColTitle}</th>
        <th>剥离纯残差 ε_i</th>
        <th>RPS (20/60/120)</th>
        <th>最新季营收 (同/环)</th>
        <th>扣非净利 (同/环)</th>
        <th>前瞻PE (27E/28E)</th>
        <th class="col-reason">为什么抗跌 / 领涨最核心原因</th>
      </tr>
    `;

    if (rows.length === 0) {
      el("quant-table-body").innerHTML = `
        <tr><td colspan="8" style="text-align:center; padding:26px; color:var(--ink-tertiary);">当前筛选条件下暂无匹配标的，可放宽上方过滤条件或清空搜索词。</td></tr>`;
      return;
    }

    el("quant-table-body").innerHTML = rows
      .map((r, idx) => {
        const rk = r.rank || idx + 1;
        const selClass = r.thscode === state.selectedCode ? "selected" : "";
        const bvolRowClass = r.is_bottom_volume ? "has-bottom-vol" : "";
        const bvolStampHtml = r.is_bottom_volume
          ? `<span class="bottom-vol-stamp" title="${r.bottom_vol_note || "低位底座显著放量主动上攻"}">底部放量</span>`
          : "";
        const gapStampHtml = r.has_unfilled_gap
          ? `<span class="gap-alert-stamp ${r.has_today_gap ? "is-today" : ""}" title="${r.gap_note || "存在未回补跳空上涨缺口"}">▲${r.gap_badge_label || "未补缺口"}</span>`
          : "";
        const slotHtml =
          isIntraday && r.added_slot
            ? `<span class="slot-pill ${r.is_newly_added ? "is-new" : ""}">${r.added_slot}</span>`
            : "";

        let priceCellHtml = "";
        if (isFeatured) {
          const refPx = Number(r.entry_ref_close || r.close).toFixed(2);
          const curPx = Number(r.close).toFixed(2);
          priceCellHtml = `
            <div class="tabular" style="font-weight:700;">${refPx} → ${curPx}</div>
            <div class="tabular" style="font-size:11.5px; margin-top:2px;">
              最高 <strong class="${colorClass(r.max_gain_pct)}">${fmtPct(r.max_gain_pct)}</strong>
              · 累计 <span class="${colorClass(r.hold_cum_pct)}" style="font-weight:700;">${fmtPct(r.hold_cum_pct)}</span>
            </div>
          `;
        } else if (isIntraday) {
          const sincePct = Number(r.since_entry_pct || 0);
          priceCellHtml = `
            <div class="tabular">
              <span style="font-weight:700;">${Number(r.close).toFixed(2)}</span>
              <span class="${colorClass(r.ret_pct)}" style="font-weight:800; margin-left:4px;">${fmtPct(r.ret_pct)}</span>
            </div>
            <div class="sub-metric-line tabular">
              入选价 ${Number(r.entry_price || r.close).toFixed(2)} · 入选后 <span class="${colorClass(sincePct)}" style="font-weight:700;">${fmtPct(sincePct)}</span>
            </div>
          `;
        } else {
          priceCellHtml = `
            <div class="tabular ${colorClass(r.ret_pct)}" style="font-weight:800; font-size:13px;">${fmtPct(r.ret_pct)}</div>
            <div class="sub-metric-line tabular">现价 ${Number(r.close).toFixed(2)}</div>
          `;
        }

        const resClass = r.residual_alpha_pct >= 0 ? "pos" : "neg";
        const repLbl = r.fin_report || "最新季";

        return `
          <tr class="${selClass} ${bvolRowClass}" data-code="${r.thscode}">
            <td>
              <div style="display:flex; align-items:center; flex-wrap:wrap; gap:2px;">
                <span class="rank-num tabular ${rk <= 3 ? "top3" : ""}">${rk}</span>
                <span class="stock-cell-name">${r.name}</span>
                ${slotHtml}
                ${bvolStampHtml}
                ${gapStampHtml}
              </div>
              <div class="stock-cell-meta tabular">${r.thscode} · ${r.board_group}</div>
              <div class="ths-sector-tag">${r.ths_sector_label || r.board_group}</div>
            </td>
            <td>${priceCellHtml}</td>
            <td class="tabular">
              <span class="alpha-badge ${resClass}">${fmtPct(r.residual_alpha_pct)}</span>
              <div class="sub-metric-line">β+ ${Number(r.upside_beta).toFixed(2)} / 量比 ${Number(r.vol_ratio).toFixed(1)}x</div>
            </td>
            <td class="tabular">
              <div>${fmtRpsVal(r.rps_20)} / ${fmtRpsVal(r.rps_60)} / ${fmtRpsVal(r.rps_120)}</div>
              <div class="sub-metric-line">CLV ${Number(r.clv).toFixed(2)}</div>
            </td>
            <td class="tabular">
              <div><span class="fin-period-chip">${repLbl}</span> 同 ${fmtGrowth(r.rev_yoy_pct)}</div>
              <div class="sub-metric-line">单季环 ${fmtGrowth(r.rev_qoq_pct)}</div>
            </td>
            <td class="tabular">
              <div><span class="fin-period-chip">${repLbl}</span> 同 ${fmtGrowth(r.deduct_yoy_pct)}</div>
              <div class="sub-metric-line">单季环 ${fmtGrowth(r.deduct_qoq_pct)}</div>
            </td>
            <td class="tabular">
              <div>27E ${fmtPe(r.pe_2027e)}</div>
              <div class="sub-metric-line">28E ${fmtPe(r.pe_2028e)}</div>
            </td>
            <td class="col-reason">${r.core_resilience_reason || "--"}</td>
          </tr>
        `;
      })
      .join("");
  }

  function renderMobileCards(rows) {
    const box = el("mobile-cards-list");
    if (!box) return;
    if (rows.length === 0) {
      box.innerHTML = `<div style="padding:26px 16px; text-align:center; color:var(--ink-tertiary); font-size:12.5px;">当前筛选条件下暂无匹配标的。</div>`;
      return;
    }

    const isFeatured = state.poolMode.startsWith("featured_");
    const isIntraday = state.poolMode === "intraday";

    box.innerHTML = rows
      .map((r, idx) => {
        const rk = r.rank || idx + 1;
        const resClass = r.residual_alpha_pct >= 0 ? "pos" : "neg";
        const bvolCardClass = r.is_bottom_volume ? "has-bottom-vol" : "";
        const bvolMobileStamp = r.is_bottom_volume
          ? `<span class="bottom-vol-stamp mobile">底部放量</span>`
          : "";
        const gapMobileStamp = r.has_unfilled_gap
          ? `<span class="gap-alert-stamp mobile ${r.has_today_gap ? "is-today" : ""}">▲${r.gap_badge_label || "未补缺口"}</span>`
          : "";
        const slotHtml =
          isIntraday && r.added_slot
            ? `<span class="slot-pill ${r.is_newly_added ? "is-new" : ""}">${r.added_slot}</span>`
            : "";

        let rightQuoteHtml = "";
        if (isFeatured) {
          rightQuoteHtml = `
            <div class="tabular ${colorClass(r.max_gain_pct)}" style="font-size:14.5px; font-weight:800;">最高 ${fmtPct(r.max_gain_pct)}</div>
            <div class="tabular" style="font-size:11px; color:var(--ink-secondary);">
              累计 <span class="${colorClass(r.hold_cum_pct)}" style="font-weight:700;">${fmtPct(r.hold_cum_pct)}</span> · 现 ${Number(r.close).toFixed(2)}
            </div>
          `;
        } else if (isIntraday) {
          const sincePct = Number(r.since_entry_pct || 0);
          rightQuoteHtml = `
            <div class="tabular ${colorClass(r.ret_pct)}" style="font-size:15px; font-weight:800;">${fmtPct(r.ret_pct)}</div>
            <div class="tabular" style="font-size:11px; color:var(--ink-secondary);">
              现 ${Number(r.close).toFixed(2)} · 入选后 <span class="${colorClass(sincePct)}" style="font-weight:700;">${fmtPct(sincePct)}</span>
            </div>
          `;
        } else {
          rightQuoteHtml = `
            <div class="tabular ${colorClass(r.ret_pct)}" style="font-size:15.5px; font-weight:800;">${fmtPct(r.ret_pct)}</div>
            <div class="tabular" style="font-size:11.5px; color:var(--ink-tertiary);">现价 ${Number(r.close).toFixed(2)}</div>
          `;
        }

        const repLbl = r.fin_report || "最新季";
        const bvolSubNote =
          r.is_bottom_volume && r.bottom_vol_note
            ? `<div class="m-bvol-subnote tabular">重点提醒 · ${r.bottom_vol_note}</div>`
            : "";
        const gapSubNote =
          r.has_unfilled_gap && r.gap_note
            ? `<div class="m-gap-subnote tabular">跳空缺口提醒 · ${r.gap_note}</div>`
            : "";

        return `
          <div class="m-stock-card ${bvolCardClass}" data-mcard="${r.thscode}">
            <div class="m-card-top">
              <div style="min-width:0; flex:1;">
                <div style="display:flex; align-items:center; flex-wrap:wrap; gap:2px;">
                  <span class="rank-num tabular ${rk <= 3 ? "top3" : ""}">${rk}</span>
                  <span class="stock-cell-name" style="font-size:15px;">${r.name}</span>
                  ${slotHtml}
                  ${bvolMobileStamp}
                  ${gapMobileStamp}
                </div>
                <div class="stock-cell-meta tabular">${r.thscode} · ${r.board_group}</div>
                <div class="ths-sector-tag">${r.ths_sector_label || r.board_group}</div>
              </div>
              <div style="text-align:right; flex-shrink:0;">
                ${rightQuoteHtml}
              </div>
            </div>

            <div class="m-fund-grid tabular">
              <div class="m-fund-cell">
                <span class="m-fund-lbl">纯残差 ε_i / RPS(20/60/120)</span>
                <span class="m-fund-val">
                  <span class="alpha-badge ${resClass}" style="padding:0 4px;">${fmtPct(r.residual_alpha_pct)}</span>
                  · ${fmtRpsVal(r.rps_20)}/${fmtRpsVal(r.rps_60)}/${fmtRpsVal(r.rps_120)}
                </span>
              </div>
              <div class="m-fund-cell">
                <span class="m-fund-lbl">前瞻 PE (2027E / 2028E)</span>
                <span class="m-fund-val">27E ${fmtPe(r.pe_2027e)} · 28E ${fmtPe(r.pe_2028e)}</span>
              </div>
              <div class="m-fund-cell">
                <span class="m-fund-lbl">${repLbl}营业收入 (同比 / 环比)</span>
                <span class="m-fund-val">同 ${fmtGrowth(r.rev_yoy_pct)} · 环 ${fmtGrowth(r.rev_qoq_pct)}</span>
              </div>
              <div class="m-fund-cell">
                <span class="m-fund-lbl">${repLbl}扣非净利 (同比 / 环比)</span>
                <span class="m-fund-val">同 ${fmtGrowth(r.deduct_yoy_pct)} · 环 ${fmtGrowth(r.deduct_qoq_pct)}</span>
              </div>
            </div>

            <div class="m-reason-box">
              <span class="m-reason-prefix">核心原因：</span>${r.core_resilience_reason || "--"}
            </div>
            ${bvolSubNote}
            ${gapSubNote}
          </div>
        `;
      })
      .join("");
  }

  function buildInspectorHtml(item) {
    const maxBar = Math.max(
      8,
      Math.abs(item.ret_pct || 0),
      Math.abs(item.beta_contribution_pct || 0),
      Math.abs(item.residual_alpha_pct || 0)
    );
    const barRow = (label, val) => {
      const pctW = Math.min(100, (Math.abs(val || 0) / maxBar) * 100);
      const col = (val || 0) >= 0 ? "var(--cn-up)" : "var(--cn-down)";
      return `
        <div class="decomp-row">
          <span style="color:var(--ink-secondary);">${label}</span>
          <div class="decomp-bar-track">
            <div class="decomp-bar-fill" style="width:${pctW}%; background:${col};"></div>
          </div>
          <span class="tabular ${colorClass(val)}" style="text-align:right; font-weight:700;">${fmtPct(val)}</span>
        </div>
      `;
    };

    let klineHtml = "";
    const bars = Array.isArray(item.kline_25d) ? item.kline_25d : [];
    const gaps = Array.isArray(item.unfilled_gaps_20d) ? item.unfilled_gaps_20d : [];
    if (bars.length >= 3) {
      const W = 360;
      const H = 162;
      const pad = { l: 8, r: 48, t: 14, b: 20 };
      const pw = W - pad.l - pad.r;
      const ph = H - pad.t - pad.b;

      const lowVals = [...bars.map((b) => Number(b.l)), ...gaps.map((g) => Number(g.gap_bottom))];
      const highVals = [...bars.map((b) => Number(b.h)), ...gaps.map((g) => Number(g.gap_top))];
      const rawMin = Math.min(...lowVals);
      const rawMax = Math.max(...highVals);
      const span = Math.max(0.05, rawMax - rawMin);
      const pMin = rawMin - span * 0.08;
      const pMax = rawMax + span * 0.1;

      const yOf = (p) => pad.t + (1 - (p - pMin) / (pMax - pMin)) * ph;
      const stepX = pw / bars.length;
      const xCenter = (idx) => pad.l + (idx + 0.5) * stepX;
      const candleW = Math.max(3.8, Math.min(9.2, stepX * 0.62));

      const gridSvg = [rawMax, (rawMax + rawMin) / 2, rawMin]
        .map((pv) => {
          const gy = yOf(pv).toFixed(1);
          return (
            `<line x1="${pad.l}" y1="${gy}" x2="${pad.l + pw}" y2="${gy}" stroke="hsl(216,16%,91%)" stroke-width="1" />` +
            `<text x="${pad.l + pw + 4}" y="${(Number(gy) + 3.5).toFixed(1)}" fill="hsl(216,12%,48%)" font-size="9.5" font-family="monospace">${pv.toFixed(2)}</text>`
          );
        })
        .join("");

      const dateIdxs = Array.from(
        new Set([0, Math.floor(bars.length / 3), Math.floor((bars.length * 2) / 3), bars.length - 1])
      );
      const xAxisSvg = dateIdxs
        .map((di) => {
          const anchor = di === 0 ? "start" : di === bars.length - 1 ? "end" : "middle";
          const dx = di === 0 ? pad.l + 2 : di === bars.length - 1 ? pad.l + pw - 2 : xCenter(di);
          return `<text x="${dx.toFixed(1)}" y="${H - 4}" text-anchor="${anchor}" fill="hsl(216,12%,50%)" font-size="9.5" font-family="monospace">${bars[di].d}</text>`;
        })
        .join("");

      const gapBandsSvg = gaps
        .map((g) => {
          const idx = Math.min(bars.length - 1, Math.max(1, Number(g.bar_idx)));
          const xStart = xCenter(idx - 1);
          const xEnd = pad.l + pw;
          const yTop = yOf(Number(g.gap_top));
          const yBot = yOf(Number(g.gap_bottom));
          const bandH = Math.max(3.8, Math.abs(yBot - yTop));
          const bandTop = Math.min(yTop, yBot - bandH);
          const strokeCol = g.is_today ? "#dc2626" : "#d97706";
          const fillCol = g.is_today ? "rgba(220, 38, 38, 0.19)" : "rgba(234, 88, 12, 0.16)";
          const ax = xCenter(idx);
          const ay = Math.min(pad.t + ph - 3, yBot + 7);
          return (
            `<rect x="${xStart.toFixed(1)}" y="${bandTop.toFixed(1)}" width="${(xEnd - xStart).toFixed(1)}" height="${bandH.toFixed(1)}" fill="${fillCol}" />` +
            `<line x1="${xStart.toFixed(1)}" y1="${yTop.toFixed(1)}" x2="${xEnd.toFixed(1)}" y2="${yTop.toFixed(1)}" stroke="${strokeCol}" stroke-width="1.15" stroke-dasharray="3.5,2" />` +
            `<line x1="${xStart.toFixed(1)}" y1="${yBot.toFixed(1)}" x2="${xEnd.toFixed(1)}" y2="${yBot.toFixed(1)}" stroke="${strokeCol}" stroke-width="1.15" stroke-dasharray="3.5,2" />` +
            `<polygon points="${ax.toFixed(1)},${(yBot + 1.5).toFixed(1)} ${(ax - 3.6).toFixed(1)},${ay.toFixed(1)} ${(ax + 3.6).toFixed(1)},${ay.toFixed(1)}" fill="${strokeCol}" />`
          );
        })
        .join("");

      const candlesSvg = bars
        .map((b, i) => {
          const isUp = Number(b.c) >= Number(b.o);
          const col = isUp ? "#d92d20" : "#16794f";
          const cx = xCenter(i);
          const yh = yOf(Number(b.h));
          const yl = yOf(Number(b.l));
          const yo = yOf(Number(b.o));
          const yc = yOf(Number(b.c));
          const bTop = Math.min(yo, yc);
          const bH = Math.max(1.6, Math.abs(yc - yo));
          const bodyFill = isUp && bH > 2.4 ? "#fff6f5" : col;
          return (
            `<line x1="${cx.toFixed(1)}" y1="${yh.toFixed(1)}" x2="${cx.toFixed(1)}" y2="${yl.toFixed(1)}" stroke="${col}" stroke-width="1.15" />` +
            `<rect x="${(cx - candleW / 2).toFixed(1)}" y="${bTop.toFixed(1)}" width="${candleW.toFixed(1)}" height="${bH.toFixed(1)}" fill="${bodyFill}" stroke="${col}" stroke-width="1.1" rx="0.5" />`
          );
        })
        .join("");

      const placedYs = [];
      const gapLabelsSvg = [...gaps]
        .reverse()
        .slice(0, 2)
        .map((g) => {
          const idx = Math.min(bars.length - 1, Math.max(1, Number(g.bar_idx)));
          const xStart = xCenter(idx - 1);
          const yMid = (yOf(Number(g.gap_top)) + yOf(Number(g.gap_bottom))) / 2;
          let py = Math.min(pad.t + ph - 18, Math.max(pad.t + 2, yMid - 8.5));
          for (const prevY of placedYs) {
            if (Math.abs(py - prevY) < 19) {
              py = prevY > pad.t + ph / 2 ? Math.max(pad.t + 2, prevY - 20) : Math.min(pad.t + ph - 18, prevY + 20);
            }
          }
          placedYs.push(py);
          const tagTxt = `${g.is_today ? "▲当日缺口" : "▲未补缺口"} ${Number(g.gap_bottom).toFixed(2)}~${Number(g.gap_top).toFixed(2)}`;
          const pillW = Math.min(164, Math.max(114, tagTxt.length * 6.5 + 12));
          const pillH = 16.5;
          let px = xStart + 5;
          let leaderLine = "";
          if (px + pillW > pad.l + pw - 2) {
            px = Math.max(pad.l + 3, xStart - pillW - 7);
            const lx1 = px + pillW;
            const ly1 = py + pillH / 2;
            leaderLine = `<line x1="${lx1.toFixed(1)}" y1="${ly1.toFixed(1)}" x2="${xStart.toFixed(1)}" y2="${yMid.toFixed(1)}" stroke="${g.is_today ? "#dc2626" : "#d97706"}" stroke-width="1.1" stroke-dasharray="2,2" />`;
          }
          const borderCol = g.is_today ? "#dc2626" : "#d97706";
          const txtCol = g.is_today ? "#c81e1e" : "#9a3412";
          return (
            leaderLine +
            `<rect x="${px.toFixed(1)}" y="${py.toFixed(1)}" width="${pillW.toFixed(1)}" height="${pillH}" rx="3.5" fill="rgba(255,250,242,0.95)" stroke="${borderCol}" stroke-width="1.25" />` +
            `<text x="${(px + 5.5).toFixed(1)}" y="${(py + 11.8).toFixed(1)}" fill="${txtCol}" font-size="9.6" font-weight="800" font-family="monospace">${tagTxt}</text>`
          );
        })
        .join("");

      const gapHeaderHint =
        gaps.length > 0
          ? `<span style="color:#c81e1e; font-weight:800;">橙红阴影带 = 未回补跳空支撑 (${gaps.length}处)</span>`
          : `<span class="tabular" style="color:var(--ink-tertiary);">近20日无未补跳空缺口</span>`;

      klineHtml = `
        <div class="kline-chart-box">
          <div class="kline-chart-head">
            <span style="font-weight:700;">近 ${bars.length} 日前复权 K 线图 & 跳空缺口监测</span>
            ${gapHeaderHint}
          </div>
          <svg viewBox="0 0 ${W} ${H}" style="width:100%; height:auto; display:block;" role="img" aria-label="25日前复权蜡烛K线与未补跳空缺口标注图">
            ${gridSvg}
            ${gapBandsSvg}
            ${candlesSvg}
            ${gapLabelsSvg}
            ${xAxisSvg}
          </svg>
        </div>
      `;
    }

    let trackBarHtml = "";
    if (state.poolMode.startsWith("featured_") && item.entry_ref_close) {
      trackBarHtml = `
        <div class="entry-track-bar tabular">
          <span>基准(${item.basis_date || "昨收"}) <strong>${Number(item.entry_ref_close).toFixed(2)}</strong></span>
          <span>首日 <strong class="${colorClass(item.day1_ret_pct)}">${fmtPct(item.day1_ret_pct)}</strong></span>
          <span>最高 <strong class="${colorClass(item.max_gain_pct)}">${fmtPct(item.max_gain_pct)}</strong></span>
          <span>累计 <strong class="${colorClass(item.hold_cum_pct)}">${fmtPct(item.hold_cum_pct)}</strong></span>
        </div>
      `;
    } else if (state.poolMode === "intraday" && item.entry_price) {
      trackBarHtml = `
        <div class="entry-track-bar tabular">
          <span>${item.added_slot || "盘中入选"}</span>
          <span>入选价 <strong>${Number(item.entry_price).toFixed(2)}</strong></span>
          <span>入选后涨跌 <strong class="${colorClass(item.since_entry_pct)}">${fmtPct(item.since_entry_pct)}</strong></span>
        </div>
      `;
    }

    const bvolBanner = item.is_bottom_volume
      ? `<div class="bottom-vol-banner">
           <span class="bottom-vol-banner-big">底部放量</span>
           <span class="tabular" style="font-size:11.5px; font-weight:700; color:#b91c1c;">
             ${item.bottom_vol_note || "低位起涨底座显著放量主动上攻"}
           </span>
         </div>`
      : "";

    const gapBanner = item.has_unfilled_gap
      ? `<div class="gap-alert-banner ${item.has_today_gap ? "is-today" : ""}">
           <span class="gap-alert-banner-title">▲ ${item.has_today_gap ? "当日跳空上涨缺口未回补" : "20日内跳空上涨缺口未回补"}</span>
           <span class="tabular" style="font-size:11.5px; font-weight:700; color:#9a3412;">
             ${item.gap_note || ""}
           </span>
         </div>`
      : "";

    const repLbl = item.fin_report || "最新季";
    const orgNote = item.pe_org_cnt ? ` (${item.pe_org_cnt}家机构)` : "";

    return `
      <div class="inspector-top">
        <div>
          <div>
            <span class="inspector-name">${item.name}</span>
            <span class="inspector-code tabular">${item.thscode} · ${item.board_group}</span>
          </div>
          <div class="ths-sector-tag" style="margin-top:4px;">${item.ths_sector_label || item.board_group}</div>
        </div>
        <div style="text-align:right;">
          <div class="tabular ${colorClass(item.ret_pct)}" style="font-size:18px; font-weight:800;">
            ${fmtPct(item.ret_pct)}
          </div>
          <div class="tabular" style="font-size:11.5px; color:var(--ink-tertiary);">现价 ${Number(item.close).toFixed(2)}</div>
        </div>
      </div>

      ${trackBarHtml}

      <div class="core-reason-callout">
        <div class="core-reason-title">为什么抗跌 / 领涨最核心原因</div>
        <div>${item.core_resilience_reason || "--"}</div>
      </div>

      ${bvolBanner}
      ${gapBanner}
      ${klineHtml}

      <div class="metrics-mini-grid">
        <div class="mini-stat">
          <div class="mini-stat-label">RPS 相对强度 (20 / 60 / 120日)</div>
          <div class="mini-stat-val tabular">${fmtRpsVal(item.rps_20)} / ${fmtRpsVal(item.rps_60)} / ${fmtRpsVal(item.rps_120)}</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">前瞻 PE (2027E / 2028E)${orgNote}</div>
          <div class="mini-stat-val tabular">${fmtPe(item.pe_2027e)} / ${fmtPe(item.pe_2028e)}</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">${repLbl}营业收入 (同比 / 单季环比)</div>
          <div class="mini-stat-val tabular">同 ${fmtGrowth(item.rev_yoy_pct)} · 环 ${fmtGrowth(item.rev_qoq_pct)}</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">${repLbl}扣非净利润 (同比 / 单季环比)</div>
          <div class="mini-stat-val tabular">同 ${fmtGrowth(item.deduct_yoy_pct)} · 环 ${fmtGrowth(item.deduct_qoq_pct)}</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">不对称弹性 (β+ / β-)</div>
          <div class="mini-stat-val tabular">${Number(item.upside_beta).toFixed(2)} / ${Number(item.downside_beta).toFixed(2)} (${item.asymmetry_ratio}x)</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">日内承接 CLV / 量比 / 成交额</div>
          <div class="mini-stat-val tabular">CLV ${Number(item.clv).toFixed(2)} · ${Number(item.vol_ratio).toFixed(1)}x · ${item.turnover_yi ?? "--"}亿</div>
        </div>
      </div>

      <div class="decomp-list">
        ${barRow("原始涨跌幅 (R_i)", item.ret_pct)}
        ${barRow("大盘 Beta 水位项", item.beta_contribution_pct)}
        ${barRow("板块风格联动项", item.sector_effect_pct)}
        ${barRow("剥离后纯残差 ε_i", item.residual_alpha_pct)}
      </div>
    `;
  }

  function renderInspector(item, regObj, targetBodyId, targetBadgeId) {
    const body = el(targetBodyId);
    const badge = el(targetBadgeId);
    if (!body) return;
    if (!item) {
      if (badge) badge.textContent = "";
      body.innerHTML = `<div style="color:var(--ink-tertiary);">暂无选中标的</div>`;
      return;
    }
    if (badge) {
      badge.textContent = `综合领涨分 ${Number(item.score || 0).toFixed(1)}`;
      badge.style.color = "var(--navy-accent)";
    }
    body.innerHTML = buildInspectorHtml(item, regObj);
  }

  function openMobileDetailSheet(code) {
    state.selectedCode = code;
    const regObj = state.payload?.regimes?.[state.activeRegime];
    const item = findStockInActiveOrAnyPool(code);
    if (!item) return;
    renderInspector(item, regObj, "mobile-sheet-body", "mobile-sheet-badge");
    el("mobile-sheet-backdrop").classList.add("open");
  }

  function tickCountdown() {
    if (IS_STATIC_PAGES && (!state.nextRunEpochMs || state.nextRunEpochMs <= Date.now())) {
      const liveSched = computeLiveBeijingSchedule();
      state.nextRunEpochMs = liveSched.nextRunEpochMs;
      state.nextRunLabel = liveSched.label;
      el("session-dot").className = "status-dot" + (liveSched.isIntraday ? " intraday" : "");
      el("session-phase-text").textContent = liveSched.phaseLabel;
      el("next-run-label").textContent = `· ${liveSched.label}`;
      checkSyncVersion();
    }
    if (!state.nextRunEpochMs) return;
    const diffSec = Math.max(0, Math.floor((state.nextRunEpochMs - Date.now()) / 1000));
    const hrs = Math.floor(diffSec / 3600);
    const mins = Math.floor((diffSec % 3600) / 60);
    const secs = diffSec % 60;
    el("next-run-countdown").textContent =
      hrs > 0
        ? `${String(hrs).padStart(2, "0")}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`
        : `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    if (diffSec === 0) {
      if (IS_STATIC_PAGES) {
        checkSyncVersion();
      } else {
        fetchDashboard();
      }
    }
  }

  function switchPool(pk) {
    if (!POOL_KEYS.includes(pk)) return;
    state.poolMode = pk;
    state.selectedCode = null;
    renderAll();
  }

  function bindEvents() {
    const localAuthBox = el("local-auth-box");
    const staticSyncBox = el("static-sync-box");
    if (localAuthBox && staticSyncBox) {
      localAuthBox.style.display = IS_STATIC_PAGES ? "none" : "block";
      staticSyncBox.style.display = IS_STATIC_PAGES ? "block" : "none";
    }

    ["auto", "desktop", "mobile"].forEach((dm) => {
      el(`btn-mode-${dm}`).addEventListener("click", () => {
        state.deviceMode = dm;
        renderAll();
      });
    });

    POOL_KEYS.forEach((pk) => {
      const topBtn = el(`pool-btn-${pk}`);
      if (topBtn) topBtn.addEventListener("click", () => switchPool(pk));
      const mBtn = el(`m-nav-${pk}`);
      if (mBtn) mBtn.addEventListener("click", () => switchPool(pk));
    });

    ["CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"].forEach((rk) => {
      el(`regime-tab-${rk}`).addEventListener("click", () => {
        state.poolMode = "regime";
        state.activeRegime = rk;
        state.selectedCode = null;
        renderAll();
      });
    });

    el("btn-mobile-filter-toggle").addEventListener("click", () => {
      state.mobileFiltersOpen = !state.mobileFiltersOpen;
      renderAll();
    });

    el("filter-min-alpha").addEventListener("input", (e) => {
      state.minAlpha = Number(e.target.value);
      el("readout-min-alpha").textContent = `${state.minAlpha >= 0 ? "+" : ""}${state.minAlpha.toFixed(1)}%`;
      renderAll();
    });

    el("filter-min-upbeta").addEventListener("input", (e) => {
      state.minUpBeta = Number(e.target.value);
      el("readout-min-upbeta").textContent = state.minUpBeta.toFixed(2);
      renderAll();
    });

    el("filter-board").addEventListener("change", (e) => {
      state.boardFilter = e.target.value;
      renderAll();
    });

    const bvolChk = el("filter-only-bottom-vol");
    if (bvolChk) {
      bvolChk.addEventListener("change", (e) => {
        state.onlyBottomVol = Boolean(e.target.checked);
        renderAll();
      });
    }

    const gapChk = el("filter-only-gap");
    if (gapChk) {
      gapChk.addEventListener("change", (e) => {
        state.onlyUnfilledGap = Boolean(e.target.checked);
        renderAll();
      });
    }

    el("search-stock-input").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      renderAll();
    });

    document.body.addEventListener("click", (e) => {
      const mcard = e.target.closest("[data-mcard]");
      if (mcard) {
        openMobileDetailSheet(mcard.getAttribute("data-mcard"));
        return;
      }

      const tr = e.target.closest("tr[data-code]");
      if (tr) {
        state.selectedCode = tr.getAttribute("data-code");
        renderAll();
      }
    });

    el("btn-close-mobile-sheet").addEventListener("click", () => {
      el("mobile-sheet-backdrop").classList.remove("open");
    });
    el("mobile-sheet-backdrop").addEventListener("click", (e) => {
      if (e.target === el("mobile-sheet-backdrop")) {
        el("mobile-sheet-backdrop").classList.remove("open");
      }
    });

    window.addEventListener("resize", () => {
      if (state.payload) renderAll();
    });

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        checkSyncVersion();
      }
    });

    el("btn-refresh-now").addEventListener("click", async () => {
      const btn = el("btn-refresh-now");
      btn.disabled = true;
      btn.textContent = "双端同步中...";
      try {
        if (!IS_STATIC_PAGES) {
          await fetch("/api/refresh", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ mode: "intraday" }),
          });
        }
        await fetchDashboard();
        flashSyncIndicator();
      } finally {
        btn.disabled = false;
        btn.textContent = "立即同步更新";
      }
    });

    const modal = el("settings-modal");
    el("btn-open-settings").addEventListener("click", () => {
      modal.classList.add("open");
      fetchLogs();
    });
    el("btn-close-modal").addEventListener("click", () => {
      modal.classList.remove("open");
    });
    modal.addEventListener("click", (e) => {
      if (e.target === modal) modal.classList.remove("open");
    });

    const saveKeyBtn = el("btn-save-api-key");
    if (saveKeyBtn) {
      saveKeyBtn.addEventListener("click", async () => {
        if (IS_STATIC_PAGES) return;
        const keyInput = el("input-api-key");
        const msg = el("auth-feedback-msg");
        const val = keyInput.value.trim();
        if (!val) {
          msg.style.color = "var(--cn-up)";
          msg.textContent = "请先粘贴同花顺 API Key";
          return;
        }
        msg.style.color = "var(--navy-accent)";
        msg.textContent = "正在验证并同步...";
        const res = await fetch("/api/auth/configure", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ api_key: val, auto_sync: true }),
        });
        const doc = await res.json();
        keyInput.value = "";
        msg.style.color = doc.ok ? "var(--cn-down)" : "var(--cn-up)";
        msg.textContent = doc.ok ? doc.message : doc.error || "验证未通过";
        if (doc.ok) {
          await fetchLogs();
          await fetchDashboard();
        }
      });
    }

    const dailySyncBtn = el("btn-trigger-daily-sync");
    if (dailySyncBtn) {
      dailySyncBtn.addEventListener("click", async () => {
        if (IS_STATIC_PAGES) return;
        const msg = el("auth-feedback-msg");
        const res = await fetch("/api/refresh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode: "daily_sync" }),
        });
        const doc = await res.json();
        msg.style.color = "var(--navy-accent)";
        msg.textContent = doc.message || "已触发后台同步";
        setTimeout(fetchLogs, 1200);
      });
    }
  }

  bindEvents();
  if (window.__INITIAL_DASHBOARD__) {
    applyPayload(window.__INITIAL_DASHBOARD__);
  }
  fetchDashboard();
  connectSseStream();
  setInterval(tickCountdown, 1000);
  setInterval(checkSyncVersion, IS_STATIC_PAGES ? 30000 : 20000);
})();
