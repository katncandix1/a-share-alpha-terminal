/* Synchronized Desktop Web & Mobile Touch Browser Client
   Dual Runtime: Local SSE (/api/stream) + GitHub Pages Cloud Sync (./data/version.json) */
(() => {
  const IS_STATIC_PAGES = Boolean(
    window.__STATIC_PAGES_MODE__ ||
      (typeof window.location !== "undefined" &&
        (window.location.hostname.endsWith("github.io") ||
          window.location.protocol === "file:"))
  );
  const STATIC_WL_KEY = "ths_alpha_watchlist_v1";

  const initialUrlView = (() => {
    try {
      const v = new URLSearchParams(window.location.search).get("view");
      return v === "mobile" || v === "desktop" || v === "auto" ? v : "auto";
    } catch (e) {
      return "auto";
    }
  })();

  const state = {
    payload: null,
    snapshotRev: 0,
    watchlist: [],
    activeRegime: "CRASH",
    viewMode: "leaders", // "leaders" | "traps" | "watchlist"
    mobileTab: "leaders", // "leaders" | "traps" | "scatter" | "watchlist"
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
    scatterHitPoints: [],
    sseConnected: false,
  };

  const el = (id) => document.getElementById(id);

  function loadStaticWatchlist() {
    try {
      const raw = localStorage.getItem(STATIC_WL_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : null;
    } catch (e) {
      return null;
    }
  }

  function saveStaticWatchlist(list) {
    try {
      localStorage.setItem(STATIC_WL_KEY, JSON.stringify(list));
    } catch (e) {
      // Ignore storage quota errors in private mode
    }
  }

  function computeLiveBeijingSchedule() {
    // Compute exact Asia/Shanghai (UTC+8) market session & next scheduled GitHub Actions slot
    const nowMs = Date.now();
    const cstDate = new Date(nowMs + 8 * 3600 * 1000);
    const dow = cstDate.getUTCDay(); // 0=Sun .. 6=Sat
    const hm = cstDate.getUTCHours() * 60 + cstDate.getUTCMinutes();
    const isWeekday = dow >= 1 && dow <= 5;

    let isIntraday = false;
    let phaseLabel = "盘后休市 · 云端每日复权日结";
    if (!isWeekday) {
      phaseLabel = "周末休市 · 保持最新周五收盘截面";
    } else if (hm >= 9 * 60 + 15 && hm < 9 * 60 + 30) {
      isIntraday = true;
      phaseLabel = "盘前集合竞价 · 09:34启动首轮同步";
    } else if (hm >= 9 * 60 + 30 && hm <= 11 * 60 + 35) {
      isIntraday = true;
      phaseLabel = "盘中连续竞价(早盘) · 每30分钟自动同步";
    } else if (hm > 11 * 60 + 35 && hm < 13 * 60) {
      isIntraday = true;
      phaseLabel = "午间休市 · 保持11:30截面";
    } else if (hm >= 13 * 60 && hm <= 15 * 60 + 6) {
      isIntraday = true;
      phaseLabel = "盘中连续竞价(午盘) · 每30分钟自动同步";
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
      [15, 36, "盘后复权初结 (15:36)"],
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
    document.body.classList.toggle(
      "mobile-tab-scatter",
      mobile && state.mobileTab === "scatter"
    );
    ["auto", "desktop", "mobile"].forEach((m) => {
      const b = el(`btn-mode-${m}`);
      if (b) b.classList.toggle("active", state.deviceMode === m);
    });
  }

  function fmtPct(v, signed = true) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v);
    const prefix = signed && n > 0 ? "+" : "";
    return `${prefix}${n.toFixed(2)}%`;
  }

  function colorClass(v) {
    const n = Number(v);
    if (Number.isNaN(n) || n === 0) return "";
    return n > 0 ? "val-up" : "val-down";
  }

  function isStarred(code) {
    return state.watchlist.some((w) => w.thscode === code);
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

  function importUrlWatchlistIfPresent() {
    try {
      const params = new URLSearchParams(window.location.search);
      const wlParam = params.get("wl");
      if (!wlParam) return false;
      const codes = wlParam
        .split(",")
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      if (!codes.length) return false;
      const existing = new Map(state.watchlist.map((w) => [w.thscode, w]));
      for (const c of codes) {
        if (!existing.has(c)) {
          const hit = findStockAcrossRegimes(c);
          existing.set(c, {
            thscode: c,
            name: hit?.name || c,
            regime: state.activeRegime,
          });
        }
      }
      state.watchlist = Array.from(existing.values());
      saveStaticWatchlist(state.watchlist);
      flashSyncIndicator(`已导入跨端自选 (${state.watchlist.length})`);
      return true;
    } catch (e) {
      return false;
    }
  }

  function applyPayload(data) {
    if (!data || !data.regimes) return;
    const firstLoad = state.payload === null;
    state.payload = data;
    if (data.snapshot_rev) {
      state.snapshotRev = data.snapshot_rev;
    }
    if (IS_STATIC_PAGES) {
      const localWl = loadStaticWatchlist();
      if (localWl !== null) {
        state.watchlist = localWl;
      } else if (Array.isArray(data.watchlist) && data.watchlist.length > 0) {
        state.watchlist = data.watchlist;
      }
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
    } else {
      if (Array.isArray(data.watchlist)) {
        state.watchlist = data.watchlist;
      }
      if (data.schedule && data.schedule.next_run_epoch_ms) {
        state.nextRunEpochMs = data.schedule.next_run_epoch_ms;
        state.nextRunLabel = data.schedule.label || "";
      }
    }
    if (firstLoad && data.detected_regime && data.regimes[data.detected_regime]) {
      state.activeRegime = data.detected_regime;
    }
    if (firstLoad && IS_STATIC_PAGES) {
      importUrlWatchlistIfPresent();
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
      if (!IS_STATIC_PAGES) {
        if (doc.next_schedule && doc.next_schedule.next_run_epoch_ms) {
          state.nextRunEpochMs = doc.next_schedule.next_run_epoch_ms;
        }
        if (Array.isArray(doc.watchlist)) {
          state.watchlist = doc.watchlist;
        }
      }
      if (doc.snapshot_rev && doc.snapshot_rev !== state.snapshotRev) {
        await fetchDashboard();
      } else {
        updateWatchlistBadges();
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
          if (Array.isArray(msg.watchlist)) {
            state.watchlist = msg.watchlist;
          }
          if (msg.event === "snapshot_updated" && msg.snapshot_rev !== state.snapshotRev) {
            fetchDashboard();
          } else if (msg.event === "watchlist_updated") {
            state.snapshotRev = msg.snapshot_rev || state.snapshotRev;
            flashSyncIndicator("跨端自选已同步");
            renderAll();
          } else if (msg.snapshot_rev && msg.snapshot_rev !== state.snapshotRev) {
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

  async function toggleWatchlistStock(code, name) {
    if (!IS_STATIC_PAGES) {
      try {
        const res = await fetch("/api/watchlist/toggle", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            thscode: code,
            name: name || code,
            regime: state.activeRegime,
          }),
        });
        if (res.ok) {
          const doc = await res.json();
          if (Array.isArray(doc.watchlist)) {
            state.watchlist = doc.watchlist;
          }
          if (doc.snapshot_rev) state.snapshotRev = doc.snapshot_rev;
          flashSyncIndicator("跨端自选已同步");
          renderAll();
          return;
        }
      } catch (e) {
        // Fall through to local persistence
      }
    }
    if (isStarred(code)) {
      state.watchlist = state.watchlist.filter((w) => w.thscode !== code);
    } else {
      state.watchlist = [
        { thscode: code, name: name || code, regime: state.activeRegime },
        ...state.watchlist,
      ];
    }
    saveStaticWatchlist(state.watchlist);
    flashSyncIndicator("自选已更新");
    renderAll();
  }

  function updateWatchlistBadges() {
    const n = state.watchlist.length;
    el("kpi-watchlist-count").textContent = `${n} 只`;
    el("desktop-wl-badge").textContent = String(n);
    el("mobile-wl-badge").textContent = String(n);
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

  function findStockAcrossRegimes(code) {
    if (!state.payload || !state.payload.regimes) return null;
    const cur = state.payload.regimes[state.activeRegime];
    if (cur) {
      const hit =
        (cur.leaders || []).find((x) => x.thscode === code) ||
        (cur.rejected_traps || []).find((x) => x.thscode === code);
      if (hit) return hit;
    }
    for (const rk of ["CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"]) {
      const ro = state.payload.regimes[rk];
      if (!ro) continue;
      const hit =
        (ro.leaders || []).find((x) => x.thscode === code) ||
        (ro.rejected_traps || []).find((x) => x.thscode === code);
      if (hit) return hit;
    }
    return null;
  }

  function getFilteredLeaders(regObj) {
    const list = (regObj && regObj.leaders) || [];
    const q = state.searchQuery.trim().toLowerCase();
    return list.filter((item) => {
      if (state.onlyBottomVol && !item.is_bottom_volume) return false;
      if (state.onlyUnfilledGap && !item.has_unfilled_gap) return false;
      const alphaMetric =
        state.activeRegime === "CHOP" ? item.cum10_residual_pct : item.residual_alpha_pct;
      if (alphaMetric < state.minAlpha) return false;
      if (!(item.is_bottom_ignition && state.minUpBeta <= 0.80) && item.upside_beta < state.minUpBeta) {
        return false;
      }
      if (state.boardFilter !== "ALL") {
        if (state.boardFilter === "主板") {
          if (!String(item.board_group).includes("主板")) return false;
        } else if (!String(item.board_group).includes(state.boardFilter)) {
          return false;
        }
      }
      if (q) {
        const hay = `${item.thscode} ${item.name} ${item.board_group}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function getWatchlistResolvedRows() {
    return state.watchlist.map((w, idx) => {
      const found = findStockAcrossRegimes(w.thscode);
      if (found && !found.trap_type) return found;
      return {
        rank: idx + 1,
        thscode: w.thscode,
        name: w.name || w.thscode,
        board_group: w.regime || "",
        close: found?.close || 0,
        ret_pct: found?.ret_pct || 0,
        ols_beta: found?.ols_beta || 1.0,
        upside_beta: found?.upside_beta || 1.0,
        downside_beta: found?.downside_beta || 1.0,
        asymmetry_ratio: found?.asymmetry_ratio || 1.0,
        beta_contribution_pct: found?.beta_contribution_pct || 0,
        sector_effect_pct: found?.sector_effect_pct || 0,
        residual_alpha_pct: found?.residual_alpha_pct || 0,
        cum10_residual_pct: found?.cum10_residual_pct || 0,
        pre5_residual_pct: found?.pre5_residual_pct || 0,
        clv: found?.clv || 0,
        vol_ratio: found?.vol_ratio || 1.0,
        adv20_yi: found?.adv20_yi || 0,
        is_bottom_volume: Boolean(found?.is_bottom_volume),
        is_bottom_ignition: Boolean(found?.is_bottom_ignition),
        bottom_vol_note: found?.bottom_vol_note || null,
        has_unfilled_gap: Boolean(found?.has_unfilled_gap),
        has_today_gap: Boolean(found?.has_today_gap),
        gap_count_20d: found?.gap_count_20d || 0,
        gap_badge_label: found?.gap_badge_label || null,
        gap_note: found?.gap_note || null,
        unfilled_gaps_20d: found?.unfilled_gaps_20d || [],
        kline_25d: found?.kline_25d || [],
        score: found?.score || 0,
        sparkline_10d: found?.sparkline_10d || [],
      };
    });
  }

  function renderAll() {
    applyLayoutClasses();
    if (!state.payload) return;
    const p = state.payload;
    const regObj = p.regimes[state.activeRegime];
    if (!regObj) return;

    updateWatchlistBadges();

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
        `<strong>[同花顺实盘双端同步中]</strong> 最新交易日 <strong>${p.trade_date}</strong> · ${kindText} · 全市场 ${p.market_breadth?.total_stocks || "--"} 只 A 股（前复权 qfq）`;
    }
    el("updated-at-label").textContent = `更新于 ${p.updated_at || ""}`;
    el("footer-source-text").textContent = `数据源：${p.source_attribution}`;

    ["CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"].forEach((rk) => {
      el(`regime-tab-${rk}`).classList.toggle("active", rk === state.activeRegime);
      el(`detected-badge-${rk}`).style.display = p.detected_regime === rk ? "inline-block" : "none";
    });

    el("active-regime-desc").textContent = regObj.scenario_note || regObj.meta.benchmark_desc;
    el("active-regime-formula").textContent = regObj.meta.core_formula;

    const mktRet = regObj.mkt_return_pct;
    const kpiMkt = el("kpi-mkt-ret");
    kpiMkt.textContent = fmtPct(mktRet);
    kpiMkt.className = `kpi-val tabular ${colorClass(mktRet)}`;

    const allRegimeLeaders = (regObj && regObj.leaders) || [];
    const totalBvolInRegime = allRegimeLeaders.filter((x) => x.is_bottom_volume).length;
    const totalGapInRegime = allRegimeLeaders.filter((x) => x.has_unfilled_gap).length;
    const bvolBadge = el("bvol-count-badge");
    if (bvolBadge) bvolBadge.textContent = String(totalBvolInRegime);
    const gapBadge = el("gap-count-badge");
    if (gapBadge) gapBadge.textContent = String(totalGapInRegime);

    const filteredLeaders = getFilteredLeaders(regObj);
    const traps = regObj.rejected_traps || [];
    const wlRows = getWatchlistResolvedRows();

    el("kpi-leader-count").textContent = `${filteredLeaders.length} 只`;
    el("kpi-trap-count").textContent = `${traps.length} 只`;

    ["leaders", "traps", "watchlist"].forEach((vm) => {
      const btn = el(`view-toggle-${vm}`);
      if (btn) btn.classList.toggle("active", state.viewMode === vm);
    });
    ["leaders", "traps", "scatter", "watchlist"].forEach((mt) => {
      const mbtn = el(`m-nav-${mt}`);
      if (mbtn) mbtn.classList.toggle("active", state.mobileTab === mt);
    });

    const filterBar = el("leaders-filter-bar");
    filterBar.classList.toggle("mobile-expanded", state.mobileFiltersOpen && state.viewMode === "leaders");
    if (!isEffectiveMobile()) {
      filterBar.style.display = state.viewMode === "leaders" ? "flex" : "none";
    } else {
      filterBar.style.display = "";
    }

    const activePool =
      state.viewMode === "leaders"
        ? filteredLeaders
        : state.viewMode === "traps"
        ? traps
        : wlRows;

    if (!state.selectedCode || !activePool.some((x) => x.thscode === state.selectedCode)) {
      state.selectedCode = activePool[0]?.thscode || filteredLeaders[0]?.thscode || null;
    }

    if (state.viewMode === "leaders") {
      el("table-panel-title").textContent = `${regObj.meta.label} — 入选纯残差 Alpha 候选池`;
      renderLeadersTable(filteredLeaders);
      renderMobileCards(filteredLeaders, "leaders");
    } else if (state.viewMode === "traps") {
      el("table-panel-title").textContent = `${regObj.meta.label} — 剥离 Beta 与量价后被剔除的伪强势对照池`;
      renderTrapsTable(traps);
      renderMobileCards(traps, "traps");
    } else {
      el("table-panel-title").textContent = `手机与电脑跨端同步自选池 (${wlRows.length} 只)`;
      renderLeadersTable(wlRows);
      renderMobileCards(wlRows, "watchlist");
    }

    drawSmlScatter(regObj, filteredLeaders, traps);
    const selectedItem =
      findStockAcrossRegimes(state.selectedCode) || filteredLeaders[0] || traps[0] || null;
    renderInspector(selectedItem, regObj, "stock-inspector-body", "inspector-score-badge");
  }

  function renderLeadersTable(rows) {
    const regimeSpecificCol =
      state.activeRegime === "CHOP"
        ? "10日重心 R² / 累残差"
        : state.activeRegime === "SURGE"
        ? "前5日抢跑残差"
        : state.activeRegime === "RALLY_DIVERGENCE"
        ? "分歧回撤 / 缩量比"
        : "日内承接 CLV / 量比";

    el("quant-table-head").innerHTML = `
      <tr>
        <th>标的 / 板块</th>
        <th>最新价</th>
        <th>原始涨跌 R_i</th>
        <th>剥离Beta项</th>
        <th>纯残差 ε_i</th>
        <th>进攻β+ / 防守β-</th>
        <th>${regimeSpecificCol}</th>
        <th>综合得分</th>
      </tr>
    `;

    if (rows.length === 0) {
      const emptyMsg =
        state.viewMode === "watchlist"
          ? "跨端自选池为空：点击任意股票左侧「☆」即可在手机浏览器与电脑网页间实时同步跟踪。"
          : "当前过滤阈值下暂无匹配标的，可适当调低上方滑块或取消快捷过滤勾选项。";
      el("quant-table-body").innerHTML = `
        <tr><td colspan="8" style="text-align:center; padding:26px; color:var(--ink-tertiary);">${emptyMsg}</td></tr>`;
      return;
    }

    el("quant-table-body").innerHTML = rows
      .map((r) => {
        let specHtml = "";
        if (state.activeRegime === "CHOP") {
          specHtml = `R²=${r.cog_r2_10 ?? "--"} · <span class="val-up">${fmtPct(r.cum10_residual_pct)}</span>`;
        } else if (state.activeRegime === "SURGE") {
          specHtml = `<span class="val-up">${fmtPct(r.pre5_residual_pct)}</span> · CLV ${r.clv}`;
        } else if (state.activeRegime === "RALLY_DIVERGENCE") {
          specHtml = `-${r.max_pullback3_pct ?? "--"}% · ${r.div_vol_shrink_ratio ?? "--"}x`;
        } else {
          specHtml = `CLV ${r.clv} · ${r.vol_ratio}x`;
        }

        const selClass = r.thscode === state.selectedCode ? "selected" : "";
        const bvolRowClass = r.is_bottom_volume ? "has-bottom-vol" : "";
        const bvolStampHtml = r.is_bottom_volume
          ? `<span class="bottom-vol-stamp" title="${r.bottom_vol_note || "低位底座显著放量主动上攻"}">底部放量</span>`
          : "";
        const gapStampHtml = r.has_unfilled_gap
          ? `<span class="gap-alert-stamp ${r.has_today_gap ? "is-today" : ""}" title="${r.gap_note || "存在未回补跳空上涨缺口"}">▲${r.gap_badge_label || "未补缺口"}</span>`
          : "";
        const resClass = r.residual_alpha_pct >= 0 ? "pos" : "neg";
        const starred = isStarred(r.thscode);
        return `
          <tr class="${selClass} ${bvolRowClass}" data-code="${r.thscode}">
            <td>
              <div style="display:flex; align-items:center; gap:4px;">
                <button type="button" class="star-btn ${starred ? "starred" : ""}" data-star="${r.thscode}" data-name="${r.name}" title="加入/移出手机与电脑同步自选">${starred ? "★" : "☆"}</button>
                <div>
                  <div style="display:flex; align-items:center; flex-wrap:wrap; gap:2px;">
                    <span class="stock-cell-name">${r.name}</span>
                    ${bvolStampHtml}
                    ${gapStampHtml}
                  </div>
                  <div class="stock-cell-meta tabular">${r.thscode} · ${r.board_group}</div>
                </div>
              </div>
            </td>
            <td class="tabular">${Number(r.close).toFixed(2)}</td>
            <td class="tabular ${colorClass(r.ret_pct)}" style="font-weight:700;">${fmtPct(r.ret_pct)}</td>
            <td class="tabular" style="color:var(--ink-secondary);">${fmtPct(r.beta_contribution_pct)}</td>
            <td class="tabular"><span class="alpha-badge ${resClass}">${fmtPct(r.residual_alpha_pct)}</span></td>
            <td class="tabular">${r.upside_beta.toFixed(2)} / ${r.downside_beta.toFixed(2)}</td>
            <td class="tabular">${specHtml}</td>
            <td class="tabular" style="font-weight:700; color:var(--navy-accent);">${r.score.toFixed(1)}</td>
          </tr>
        `;
      })
      .join("");
  }

  function renderTrapsTable(traps) {
    el("quant-table-head").innerHTML = `
      <tr>
        <th>被剔除标的</th>
        <th>表面涨跌 R_i</th>
        <th>Beta / 进攻β+</th>
        <th>剥离后纯残差 ε_i</th>
        <th>识别陷阱类型</th>
        <th style="text-align:left;">剥离剔除原因诊断</th>
      </tr>
    `;

    if (traps.length === 0) {
      el("quant-table-body").innerHTML = `
        <tr><td colspan="6" style="text-align:center; padding:24px; color:var(--ink-tertiary);">当前截面未检出典型伪强势陷阱样本。</td></tr>`;
      return;
    }

    el("quant-table-body").innerHTML = traps
      .map((t) => {
        const selClass = t.thscode === state.selectedCode ? "selected" : "";
        return `
          <tr class="${selClass}" data-code="${t.thscode}">
            <td>
              <div class="stock-cell-name">${t.name}</div>
              <div class="stock-cell-meta tabular">${t.thscode} · ${t.board_group}</div>
            </td>
            <td class="tabular ${colorClass(t.ret_pct)}" style="font-weight:600;">${fmtPct(t.ret_pct)}</td>
            <td class="tabular">${t.ols_beta.toFixed(2)} / ${t.upside_beta.toFixed(2)}</td>
            <td class="tabular ${colorClass(t.residual_alpha_pct)}">${fmtPct(t.residual_alpha_pct)}</td>
            <td><span class="trap-tag">${t.trap_type}</span></td>
            <td style="text-align:left; white-space:normal; min-width:220px; color:var(--ink-secondary); font-size:11.5px;">
              ${t.reject_reason}
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function renderMobileCards(rows, mode) {
    const box = el("mobile-cards-list");
    if (!box) return;
    if (rows.length === 0) {
      const msg =
        mode === "watchlist"
          ? "暂无跨端自选股票，点击任意股票右上角「☆」即可与电脑网页同步跟踪。"
          : "当前筛选条件下暂无标的。";
      box.innerHTML = `<div style="padding:26px 16px; text-align:center; color:var(--ink-tertiary); font-size:12.5px;">${msg}</div>`;
      return;
    }

    if (mode === "traps") {
      box.innerHTML = rows
        .map(
          (t) => `
          <div class="m-stock-card" data-mcard="${t.thscode}">
            <div class="m-card-top">
              <div>
                <span class="stock-cell-name" style="font-size:14.5px;">${t.name}</span>
                <div class="stock-cell-meta tabular">${t.thscode} · ${t.board_group}</div>
              </div>
              <div style="text-align:right;">
                <span class="trap-tag">${t.trap_type}</span>
                <div class="tabular ${colorClass(t.ret_pct)}" style="font-weight:700; margin-top:2px;">表面 ${fmtPct(t.ret_pct)}</div>
              </div>
            </div>
            <div style="font-size:12px; color:var(--ink-secondary); line-height:1.45;">
              ${t.reject_reason}
            </div>
          </div>
        `
        )
        .join("");
      return;
    }

    box.innerHTML = rows
      .map((r) => {
        const starred = isStarred(r.thscode);
        const resClass = r.residual_alpha_pct >= 0 ? "pos" : "neg";
        const bvolCardClass = r.is_bottom_volume ? "has-bottom-vol" : "";
        const bvolMobileStamp = r.is_bottom_volume
          ? `<span class="bottom-vol-stamp mobile">底部放量</span>`
          : "";
        const gapMobileStamp = r.has_unfilled_gap
          ? `<span class="gap-alert-stamp mobile ${r.has_today_gap ? "is-today" : ""}">▲${r.gap_badge_label || "未补缺口"}</span>`
          : "";
        const bvolSubNote = r.is_bottom_volume && r.bottom_vol_note
          ? `<div class="m-bvol-subnote tabular">重点提醒 · ${r.bottom_vol_note}</div>`
          : "";
        const gapSubNote = r.has_unfilled_gap && r.gap_note
          ? `<div class="m-gap-subnote tabular">跳空缺口提醒 · ${r.gap_note}</div>`
          : "";
        return `
          <div class="m-stock-card ${bvolCardClass}" data-mcard="${r.thscode}">
            <div class="m-card-top">
              <div style="display:flex; align-items:center; gap:6px;">
                <button type="button" class="star-btn ${starred ? "starred" : ""}" data-star="${r.thscode}" data-name="${r.name}" style="font-size:17px;">${starred ? "★" : "☆"}</button>
                <div>
                  <div style="display:flex; align-items:center; flex-wrap:wrap; gap:2px;">
                    <span class="stock-cell-name" style="font-size:15px;">${r.name}</span>
                    ${bvolMobileStamp}
                    ${gapMobileStamp}
                  </div>
                  <div class="stock-cell-meta tabular">${r.thscode} · ${r.board_group}</div>
                </div>
              </div>
              <div style="text-align:right;">
                <div class="tabular ${colorClass(r.ret_pct)}" style="font-size:15px; font-weight:700;">${fmtPct(r.ret_pct)}</div>
                <div class="tabular" style="font-size:11.5px; color:var(--ink-tertiary);">现价 ${Number(r.close).toFixed(2)}</div>
              </div>
            </div>
            <div class="m-card-metrics tabular">
              <span>纯残差 <span class="alpha-badge ${resClass}">${fmtPct(r.residual_alpha_pct)}</span></span>
              <span>β+ ${r.upside_beta.toFixed(2)} / β- ${r.downside_beta.toFixed(2)}</span>
              <span style="font-weight:700; color:var(--navy-accent);">得分 ${r.score.toFixed(1)}</span>
            </div>
            ${bvolSubNote}
            ${gapSubNote}
          </div>
        `;
      })
      .join("");
  }

  function drawSmlScatter(regObj, leaders, traps) {
    const canvas = el("sml-scatter-canvas");
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 20) return;
    const w = Math.max(280, rect.width);
    const h = 245;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const pad = { l: 44, r: 16, t: 16, b: 30 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;

    const allPts = [
      ...(regObj.scatter_background || []).map((p) => ({ beta: p.beta, ret: p.ret })),
      ...leaders.map((p) => ({ beta: p.ols_beta, ret: p.ret_pct })),
      ...traps.map((p) => ({ beta: p.ols_beta, ret: p.ret_pct })),
    ];
    const minBeta = 0.15;
    const maxBeta = 2.65;
    let minRet = Math.min(-5, ...allPts.map((p) => p.ret));
    let maxRet = Math.max(6, ...allPts.map((p) => p.ret));
    const span = Math.max(4, maxRet - minRet);
    minRet -= span * 0.1;
    maxRet += span * 0.12;

    const xOf = (b) => pad.l + ((Math.min(maxBeta, Math.max(minBeta, b)) - minBeta) / (maxBeta - minBeta)) * pw;
    const yOf = (r) => pad.t + (1 - (r - minRet) / (maxRet - minRet)) * ph;

    ctx.strokeStyle = "hsl(216, 16%, 90%)";
    ctx.lineWidth = 1;
    [0.5, 1.0, 1.5, 2.0, 2.5].forEach((b) => {
      const x = xOf(b);
      ctx.beginPath();
      ctx.moveTo(x, pad.t);
      ctx.lineTo(x, pad.t + ph);
      ctx.stroke();
      ctx.fillStyle = "hsl(216, 12%, 52%)";
      ctx.font = "10.5px monospace";
      ctx.textAlign = "center";
      ctx.fillText(`β=${b.toFixed(1)}`, x, h - 9);
    });

    if (minRet < 0 && maxRet > 0) {
      const y0 = yOf(0);
      ctx.strokeStyle = "hsl(216, 18%, 80%)";
      ctx.beginPath();
      ctx.moveTo(pad.l, y0);
      ctx.lineTo(pad.l + pw, y0);
      ctx.stroke();
    }

    [minRet + span * 0.15, (minRet + maxRet) / 2, maxRet - span * 0.15].forEach((rv) => {
      const y = yOf(rv);
      ctx.fillStyle = "hsl(216, 12%, 52%)";
      ctx.font = "10.5px monospace";
      ctx.textAlign = "right";
      ctx.fillText(`${rv > 0 ? "+" : ""}${rv.toFixed(1)}%`, pad.l - 5, y + 4);
    });

    const mktR = regObj.mkt_return_pct || 0;
    ctx.save();
    ctx.setLineDash([6, 4]);
    ctx.strokeStyle = "hsl(216, 52%, 28%)";
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.moveTo(xOf(minBeta), yOf(minBeta * mktR));
    ctx.lineTo(xOf(maxBeta), yOf(maxBeta * mktR));
    ctx.stroke();
    ctx.restore();

    (regObj.scatter_background || []).forEach((pt) => {
      ctx.fillStyle = "hsla(216, 16%, 72%, 0.52)";
      ctx.beginPath();
      ctx.arc(xOf(pt.beta), yOf(pt.ret), 2.8, 0, Math.PI * 2);
      ctx.fill();
    });

    const hitPoints = [];
    traps.forEach((t) => {
      const cx = xOf(t.ols_beta);
      const cy = yOf(t.ret_pct);
      const isSel = t.thscode === state.selectedCode;
      ctx.fillStyle = "hsl(34, 84%, 44%)";
      ctx.beginPath();
      ctx.arc(cx, cy, isSel ? 7 : 5, 0, Math.PI * 2);
      ctx.fill();
      hitPoints.push({ x: cx, y: cy, code: t.thscode, mode: "traps" });
    });

    leaders.forEach((l) => {
      const cx = xOf(l.ols_beta);
      const cy = yOf(l.ret_pct);
      const isSel = l.thscode === state.selectedCode;
      ctx.fillStyle = "hsl(4, 74%, 46%)";
      ctx.beginPath();
      ctx.arc(cx, cy, isSel ? 7.5 : 5.5, 0, Math.PI * 2);
      ctx.fill();
      if (isSel) {
        ctx.strokeStyle = "hsl(220, 34%, 12%)";
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.fillStyle = "hsl(220, 34%, 14%)";
        ctx.font = "bold 11.5px sans-serif";
        ctx.textAlign = cx > w - 105 ? "right" : "left";
        ctx.fillText(l.name, cx + (cx > w - 105 ? -10 : 10), cy + 4);
      }
      hitPoints.push({ x: cx, y: cy, code: l.thscode, mode: "leaders" });
    });

    state.scatterHitPoints = hitPoints;
  }

  function buildInspectorHtml(item, regObj) {
    const isTrap = Boolean(item.trap_type);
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
      const H = 164;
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

      // Render high-contrast callout pill(s) inside K-line chart for unfilled upward gaps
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
          ? `<span style="color:#c81e1e; font-weight:800;">橙红阴影带 = 未回补跳空支撑区 (${gaps.length}处)</span>`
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
    } else if (Array.isArray(item.sparkline_10d) && item.sparkline_10d.length > 2) {
      const arr = item.sparkline_10d;
      const mn = Math.min(...arr);
      const mx = Math.max(...arr);
      const sp = Math.max(0.01, mx - mn);
      const pts = arr
        .map((v, i) => {
          const x = (i / (arr.length - 1)) * 280;
          const y = 38 - ((v - mn) / sp) * 30;
          return `${x.toFixed(1)},${y.toFixed(1)}`;
        })
        .join(" ");
      klineHtml = `
        <div class="sparkline-box">
          <div style="display:flex; justify-content:space-between; font-size:11px; color:var(--ink-tertiary); margin-bottom:4px;">
            <span>近 10 个交易日价格重心轨迹 (前复权)</span>
            <span class="tabular">${mn.toFixed(2)} → ${arr[arr.length - 1].toFixed(2)}</span>
          </div>
          <svg viewBox="0 0 280 42" style="width:100%; height:42px; overflow:visible;">
            <polyline fill="none" stroke="hsl(4, 74%, 45%)" stroke-width="2.2" points="${pts}" />
          </svg>
        </div>
      `;
    }

    const trapAlert = isTrap
      ? `<div style="margin-top:11px; padding:9px 11px; background:var(--amber-soft); border:1px solid var(--amber-border); border-radius:6px; font-size:12px; color:hsl(32,80%,24%);">
           <strong>排雷诊断：</strong>${item.reject_reason}
         </div>`
      : "";

    const starred = isStarred(item.thscode);
    const starBtnHtml = isTrap
      ? ""
      : `<button type="button" class="btn" data-sheet-star="${item.thscode}" data-name="${item.name}" style="margin-top:10px; width:100%;">
           ${starred ? "★ 已在跨端同步自选池（点击移出）" : "☆ 加入手机与电脑跨端同步自选"}
         </button>`;

    const extraStats = isTrap
      ? `
        <div class="mini-stat">
          <div class="mini-stat-label">60日市场 Beta / 进攻 β+</div>
          <div class="mini-stat-val tabular">${item.ols_beta.toFixed(2)} / ${item.upside_beta.toFixed(2)}</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">基准大盘涨跌 (R_m)</div>
          <div class="mini-stat-val tabular ${colorClass(regObj.mkt_return_pct)}">${fmtPct(regObj.mkt_return_pct)}</div>
        </div>
      `
      : `
        <div class="mini-stat">
          <div class="mini-stat-label">不对称弹性 (β+ / β-)</div>
          <div class="mini-stat-val tabular">${item.upside_beta.toFixed(2)} / ${item.downside_beta.toFixed(2)} (${item.asymmetry_ratio}x)</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">日内承接 CLV / 校准量比</div>
          <div class="mini-stat-val tabular">CLV ${item.clv} · ${item.vol_ratio}x</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">10日重心拟合 R² / 20日均额</div>
          <div class="mini-stat-val tabular">R²=${item.cog_r2_10 ?? "--"} · ${item.adv20_yi}亿</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">龙虎榜机构净买 / 热榜排名</div>
          <div class="mini-stat-val tabular">${item.org_net_yi != null ? "+" + item.org_net_yi + "亿" : "未上榜"} · 热榜#${item.hot_rank ?? "--"}</div>
        </div>
      `;

    const bvolBanner = item.is_bottom_volume
      ? `<div class="bottom-vol-banner">
           <span class="bottom-vol-banner-big">底部放量</span>
           <span class="tabular" style="font-size:12px; font-weight:700; color:#b91c1c;">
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

    return `
      <div class="inspector-top">
        <div>
          <span class="inspector-name">${item.name}</span>
          <span class="inspector-code tabular">${item.thscode} · ${item.board_group}</span>
        </div>
        <div class="tabular ${colorClass(item.ret_pct)}" style="font-size:18px; font-weight:700;">
          ${fmtPct(item.ret_pct)}
        </div>
      </div>
      ${bvolBanner}
      ${gapBanner}
      <div class="decomp-list">
        ${barRow("原始涨跌幅 (R_i)", item.ret_pct)}
        ${barRow("大盘 Beta 水位项", item.beta_contribution_pct)}
        ${barRow("板块风格联动项", item.sector_effect_pct)}
        ${barRow("剥离后纯残差 ε_i", item.residual_alpha_pct)}
      </div>
      ${trapAlert}
      ${klineHtml}
      <div class="metrics-mini-grid">${extraStats}</div>
      ${starBtnHtml}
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
    const isTrap = Boolean(item.trap_type);
    if (badge) {
      badge.textContent = isTrap ? `已剔除陷阱 · ${item.trap_type}` : `纯Alpha综合分 ${item.score.toFixed(1)}`;
      badge.style.color = isTrap ? "var(--amber-warn)" : "var(--navy-accent)";
    }
    body.innerHTML = buildInspectorHtml(item, regObj);
  }

  function openMobileDetailSheet(code) {
    state.selectedCode = code;
    const regObj = state.payload?.regimes?.[state.activeRegime];
    const item = findStockAcrossRegimes(code);
    if (!item || !regObj) return;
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

    ["CRASH", "CHOP", "SURGE", "RALLY_DIVERGENCE"].forEach((rk) => {
      el(`regime-tab-${rk}`).addEventListener("click", () => {
        state.activeRegime = rk;
        state.selectedCode = null;
        renderAll();
      });
    });

    ["leaders", "traps", "watchlist"].forEach((vm) => {
      el(`view-toggle-${vm}`).addEventListener("click", () => {
        state.viewMode = vm;
        state.mobileTab = vm;
        state.selectedCode = null;
        renderAll();
      });
    });

    ["leaders", "traps", "scatter", "watchlist"].forEach((mt) => {
      el(`m-nav-${mt}`).addEventListener("click", () => {
        state.mobileTab = mt;
        if (mt !== "scatter") {
          state.viewMode = mt;
        }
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
      const starBtn = e.target.closest("[data-star]");
      if (starBtn) {
        e.stopPropagation();
        toggleWatchlistStock(
          starBtn.getAttribute("data-star"),
          starBtn.getAttribute("data-name")
        );
        return;
      }

      const sheetStar = e.target.closest("[data-sheet-star]");
      if (sheetStar) {
        e.stopPropagation();
        const code = sheetStar.getAttribute("data-sheet-star");
        toggleWatchlistStock(code, sheetStar.getAttribute("data-name")).then(() => {
          const regObj = state.payload?.regimes?.[state.activeRegime];
          const item = findStockAcrossRegimes(code);
          if (item && regObj) {
            renderInspector(item, regObj, "mobile-sheet-body", "mobile-sheet-badge");
          }
        });
        return;
      }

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

    el("sml-scatter-canvas").addEventListener("click", (e) => {
      const rect = e.target.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      let best = null;
      let bestDist = 18;
      for (const pt of state.scatterHitPoints) {
        const d = Math.hypot(pt.x - mx, pt.y - my);
        if (d < bestDist) {
          bestDist = d;
          best = pt;
        }
      }
      if (best) {
        state.viewMode = best.mode;
        state.selectedCode = best.code;
        renderAll();
        if (isEffectiveMobile()) {
          openMobileDetailSheet(best.code);
        }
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

    const copyWlBtn = el("btn-copy-wl-link");
    if (copyWlBtn) {
      copyWlBtn.addEventListener("click", async () => {
        const msg = el("auth-feedback-msg");
        const codes = state.watchlist.map((w) => w.thscode).join(",");
        const baseUrl = `${window.location.origin}${window.location.pathname}`;
        const shareUrl = codes ? `${baseUrl}?wl=${encodeURIComponent(codes)}` : baseUrl;
        try {
          await navigator.clipboard.writeText(shareUrl);
          msg.style.color = "var(--navy-accent)";
          msg.textContent = codes
            ? `已复制自选同步链接（含 ${state.watchlist.length} 只自选股），发送到手机或电脑浏览器打开即可同步！`
            : "已复制终端网址（当前自选为空，先点击标的前的 ☆ 加入自选即可生成带股同步链接）";
        } catch (e) {
          msg.style.color = "var(--navy-accent)";
          msg.textContent = `自选同步链接：${shareUrl}`;
        }
      });
    }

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

    el("btn-save-api-key").addEventListener("click", async () => {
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

    el("btn-trigger-daily-sync").addEventListener("click", async () => {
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

  bindEvents();
  if (window.__INITIAL_DASHBOARD__) {
    applyPayload(window.__INITIAL_DASHBOARD__);
  }
  fetchDashboard();
  connectSseStream();
  setInterval(tickCountdown, 1000);
  // Lightweight revision reconciliation for mobile browsers & static GitHub Pages
  setInterval(checkSyncVersion, IS_STATIC_PAGES ? 30000 : 20000);
})();
