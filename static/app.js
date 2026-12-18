const state = {
  meta: null,
  resumeText: "",
  jobsPage: 1,
  glossaryEntries: [],
  jobRegistry: new Map(),
  jobBreakdownRegistry: new Map(),
  theme: localStorage.getItem("rail_theme") === "dark" ? "dark" : "light",
  accessCode: localStorage.getItem("rail_access_code") || "",
  apiKey: localStorage.getItem("rail_api_key") || "",
  baseUrl: localStorage.getItem("rail_base_url") || "",
  isServerless: false,
  publicAiEnabled: false,
};

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function sanitizeUrl(url) {
  const raw = String(url ?? "").trim();
  return /^https?:\/\//i.test(raw) ? raw : "";
}

/**
 * 轻量安全 Markdown 渲染器（参考概率论复习浮窗 mdLite 方案）：
 * 先做全量 HTML 转义防 XSS，再渲染代码块、行内代码、表格、标题、列表、引用与加粗/斜体。
 */
function renderMarkdown(rawText) {
  let t = escapeHtml(String(rawText ?? "")).replace(/\r\n?/g, "\n");
  const keep = [];
  const hold = (html) => {
    const token = `\u0000MDK${keep.length}\u0000`;
    keep.push(html);
    return token;
  };

  // 保护围栏代码块与行内代码
  t = t.replace(/```[a-zA-Z0-9_-]*\n?([\s\S]*?)```/g, (_, code) => {
    return hold(`<pre class="md-pre"><code>${code.replace(/^\n+|\n+$/g, "")}</code></pre>`);
  });
  t = t.replace(/`([^`\n]+)`/g, (_, code) => hold(`<code class="md-code">${code}</code>`));

  const lines = t.split("\n");
  const out = [];
  let inUl = false;
  let inOl = false;

  const closeLists = () => {
    if (inUl) {
      out.push("</ul>");
      inUl = false;
    }
    if (inOl) {
      out.push("</ol>");
      inOl = false;
    }
  };

  const splitTableRow = (row) =>
    row
      .trim()
      .replace(/^\|/, "")
      .replace(/\|$/, "")
      .split("|")
      .map((cell) => cell.trim());

  const formatInline = (s) => {
    let r = s;
    // 兼容大模型偶发在 **...** 内侧多打空格的情况（如 **结论：...。 **）
    r = r.replace(/\*\*([^\n*]+?)\*\*/g, (_, inner) => `<strong>${inner.trim()}</strong>`);
    r = r.replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, (_, pre, inner) => `${pre}<em>${inner.trim()}</em>`);
    return r;
  };

  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];

    // 1. Markdown 表格检测：当前行含 | 且下一行为 |---|---| 分隔行
    if (
      ln.includes("|") &&
      i + 1 < lines.length &&
      lines[i + 1].includes("|") &&
      /^[\s|:\-]+$/.test(lines[i + 1]) &&
      lines[i + 1].includes("-")
    ) {
      closeLists();
      const headers = splitTableRow(ln);
      let tb = '<div class="md-table-wrap"><table class="md-table"><thead><tr>';
      for (let c = 0; c < headers.length; c++) {
        tb += `<th>${formatInline(headers[c])}</th>`;
      }
      tb += "</tr></thead><tbody>";
      i += 2;
      while (i < lines.length && lines[i].includes("|") && lines[i].trim() !== "") {
        const cells = splitTableRow(lines[i]);
        tb += "<tr>";
        const colCount = Math.max(headers.length, cells.length);
        for (let c = 0; c < colCount; c++) {
          tb += `<td>${formatInline(cells[c] || "")}</td>`;
        }
        tb += "</tr>";
        i++;
      }
      i--;
      tb += "</tbody></table></div>";
      out.push(tb);
      continue;
    }

    // 2. 标题（# ~ ####）
    const hm = ln.match(/^\s*(#{1,4})\s+(.*)$/);
    if (hm) {
      closeLists();
      out.push(`<div class="md-h md-h${hm[1].length}">${formatInline(hm[2])}</div>`);
      continue;
    }

    // 3. 引用块（>）
    const bm = ln.match(/^\s*&gt;\s?(.*)$/);
    if (bm) {
      closeLists();
      out.push(`<blockquote class="md-quote">${formatInline(bm[1])}</blockquote>`);
      continue;
    }

    // 4. 分割线
    if (/^\s*([-*_])\1{2,}\s*$/.test(ln)) {
      closeLists();
      out.push('<hr class="md-hr" />');
      continue;
    }

    // 5. 无序列表
    const um = ln.match(/^\s*[-*+•]\s+(.*)$/);
    if (um) {
      if (inOl) {
        out.push("</ol>");
        inOl = false;
      }
      if (!inUl) {
        out.push('<ul class="md-list">');
        inUl = true;
      }
      out.push(`<li>${formatInline(um[1])}</li>`);
      continue;
    }

    // 6. 有序列表
    const om = ln.match(/^\s*\d+[.)、]\s+(.*)$/);
    if (om) {
      if (inUl) {
        out.push("</ul>");
        inUl = false;
      }
      if (!inOl) {
        out.push('<ol class="md-list">');
        inOl = true;
      }
      out.push(`<li>${formatInline(om[1])}</li>`);
      continue;
    }

    // 7. 空行 / 普通段落
    closeLists();
    if (!ln.trim()) {
      out.push("");
    } else {
      out.push(`<p class="md-p">${formatInline(ln)}</p>`);
    }
  }
  closeLists();

  let html = out.filter((item) => item !== "").join("\n");
  html = html.replace(/\u0000MDK(\d+)\u0000/g, (_, idx) => keep[Number(idx)] || "");
  return html;
}

function hasAiCredentials() {
  return Boolean(state.accessCode || state.apiKey);
}

function getAuthPayload() {
  return {
    access_code: state.accessCode,
    api_key: state.apiKey,
    base_url: state.baseUrl,
  };
}

function showToast(message, type = "info", durationMs = 3600) {
  const container = document.getElementById("toastContainer");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    if (el.parentNode) el.parentNode.removeChild(el);
  }, durationMs);
}

const IS_QODER_SITE = window.location.hostname.endsWith(".qoder.zone");

function apiUrl(path) {
  if (window.RAIL_API_BASE) {
    return `${window.RAIL_API_BASE}${path}`;
  }
  if (!IS_QODER_SITE || typeof path !== "string" || !path.startsWith("/api/")) {
    return path;
  }
  const qIdx = path.indexOf("?");
  const pathname = qIdx >= 0 ? path.slice(0, qIdx) : path;
  const search = qIdx >= 0 ? path.slice(qIdx + 1) : "";
  const actionMap = {
    "/api/health": "health",
    "/api/meta": "meta",
    "/api/jobs": "jobs",
    "/api/parse-resume": "parse-resume",
    "/api/recommend": "recommend",
    "/api/chat": "chat",
    "/api/auth/verify": "auth-verify",
    "/api/sync/trigger": "sync-trigger",
  };
  const action = actionMap[pathname];
  if (!action) return path;
  return `/functions/v1/app?action=${action}${search ? `&${search}` : ""}`;
}

async function safeFetchJson(url, options = {}) {
  const targetUrl = typeof url === "string" && url.startsWith("/api/") ? apiUrl(url) : url;
  try {
    const res = await fetch(targetUrl, options);
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    const errMsg =
      (data && ((data.error && data.error.message) || data.message)) ||
      `请求失败（HTTP ${res.status}）`;
    const errCode = (data && ((data.error && data.error.code) || data.code)) || "";
    return { ok: res.ok, status: res.status, data, errMsg, errCode };
  } catch {
    return {
      ok: false,
      status: 0,
      data: null,
      errMsg: "网络连接异常，请检查服务是否正常运行后重试。",
      errCode: "NETWORK_ERROR",
    };
  }
}

function applyTheme(theme) {
  const next = theme === "dark" ? "dark" : "light";
  state.theme = next;
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("rail_theme", next);
  const icon = document.getElementById("themeToggleIcon");
  const label = document.getElementById("themeToggleLabel");
  if (icon) icon.textContent = next === "dark" ? "☾" : "☀";
  if (label) label.textContent = next === "dark" ? "CTC 调度暗屏" : "复兴号瓷白";
}

const themeToggleBtn = document.getElementById("themeToggleBtn");
if (themeToggleBtn) {
  themeToggleBtn.addEventListener("click", () => {
    applyTheme(state.theme === "dark" ? "light" : "dark");
  });
}
applyTheme(state.theme);

function renderScoreRing(score) {
  const s = Math.max(0, Math.min(100, Number(score || 0)));
  const r = 24;
  const c = 2 * Math.PI * r;
  const dash = ((100 - s) / 100) * c;
  const tierClass = s >= 80 ? "ring-high" : s >= 60 ? "ring-mid" : "ring-low";
  return `
    <div class="score-ring-box ${tierClass}" aria-label="综合匹配分 ${s} 分">
      <svg class="score-ring-svg" viewBox="0 0 60 60" width="60" height="60" aria-hidden="true">
        <circle class="score-ring-bg" cx="30" cy="30" r="${r}" />
        <circle class="score-ring-fg" cx="30" cy="30" r="${r}" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${dash.toFixed(1)}" />
      </svg>
      <div class="score-ring-center">
        <span class="score-num">${s}</span>
        <span class="score-label">匹配分</span>
      </div>
    </div>`;
}

function renderRadarSvg(bd) {
  if (!bd || typeof bd !== "object") return "";
  const dims = [
    { label: "专业", val: Number(bd.major || 0), max: 40 },
    { label: "学历外语", val: Number(bd.education || 0), max: 20 },
    { label: "路局地域", val: Number(bd.location || 0), max: 20 },
    { label: "工作性质", val: Number(bd.work_nature || 0), max: 10 },
    { label: "技能", val: Number(bd.skills || 0), max: 10 },
  ];
  const cx = 130;
  const cy = 112;
  const maxR = 72;
  const pt = (idx, ratio) => {
    const ang = -Math.PI / 2 + (idx * 2 * Math.PI) / dims.length;
    return [cx + Math.cos(ang) * maxR * ratio, cy + Math.sin(ang) * maxR * ratio];
  };
  const gridPolys = [0.33, 0.66, 1]
    .map((ratio) => {
      const pts = dims.map((_, i) => pt(i, ratio).map((n) => n.toFixed(1)).join(",")).join(" ");
      return `<polygon class="radar-grid" points="${pts}" />`;
    })
    .join("");
  const axes = dims
    .map((d, i) => {
      const [x, y] = pt(i, 1);
      const [lx, ly] = pt(i, 1.24);
      const pct = Math.round((d.val / d.max) * 100);
      return `
        <line class="radar-axis" x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" />
        <text class="radar-label" x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" dominant-baseline="middle">${d.label} ${pct}%</text>`;
    })
    .join("");
  const dataPts = dims
    .map((d, i) => pt(i, Math.max(0.08, Math.min(1, d.val / d.max))).map((n) => n.toFixed(1)).join(","))
    .join(" ");
  const dots = dims
    .map((d, i) => {
      const [x, y] = pt(i, Math.max(0.08, Math.min(1, d.val / d.max)));
      return `<circle class="radar-dot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.4" />`;
    })
    .join("");

  return `
    <div class="radar-panel">
      <div class="radar-panel-title">五维量化匹配雷达图</div>
      <svg class="radar-svg" viewBox="0 0 260 226" width="260" height="226" role="img" aria-label="五维量化匹配雷达图">
        ${gridPolys}
        ${axes}
        <polygon class="radar-area" points="${dataPts}" />
        ${dots}
      </svg>
    </div>`;
}

function registerJob(job) {
  if (!job || typeof job !== "object") return "";
  const id = String(job.id || `${job.company || ""}_${job.job_title || ""}_${state.jobRegistry.size}`);
  state.jobRegistry.set(id, job);
  return id;
}

function updateAuthUi() {
  const btn = document.getElementById("openAuthModalBtn");
  const label = document.getElementById("headerAuthLabel");
  const qaBanner = document.getElementById("qaProtectedBanner");
  const qaBadge = document.getElementById("qaModeBadge");

  if (state.apiKey) {
    btn.classList.add("unlocked");
    label.textContent = "AI 已解锁（个人 Key）";
    qaBanner.hidden = true;
    qaBadge.textContent = "个人 Key · AI 问答";
  } else if (state.accessCode) {
    btn.classList.add("unlocked");
    label.textContent = "AI 已解锁（体验口令）";
    qaBanner.hidden = true;
    qaBadge.textContent = "AI 深度问答";
  } else if (state.publicAiEnabled) {
    btn.classList.add("unlocked");
    label.textContent = "AI 问答已就绪";
    qaBanner.hidden = true;
    qaBadge.textContent = "DeepSeek AI 问答";
  } else {
    btn.classList.remove("unlocked");
    label.textContent = "规则免口令";
    qaBanner.hidden = false;
    qaBadge.textContent = "知识库规则问答";
  }
}

// Tabs
function switchTab(tabName) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    const active = b.dataset.tab === tabName;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    const active = p.id === "tab-" + tabName;
    p.classList.toggle("active", active);
    p.hidden = !active;
  });
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// Modals
function closeAllModals() {
  document.querySelectorAll(".modal-backdrop").forEach((m) => {
    m.hidden = true;
  });
}

function openModal(modalId) {
  const modal = document.getElementById(modalId);
  if (!modal) return;
  modal.hidden = false;
  const closeBtn = modal.querySelector(".modal-close");
  if (closeBtn) closeBtn.focus();
}

function bindModal(openBtnId, modalId, closeBtnId) {
  const modal = document.getElementById(modalId);
  if (!modal) return;
  if (openBtnId) {
    const openBtn = document.getElementById(openBtnId);
    if (openBtn) openBtn.addEventListener("click", () => openModal(modalId));
  }
  const closeBtn = document.getElementById(closeBtnId);
  if (closeBtn) {
    closeBtn.addEventListener("click", () => {
      modal.hidden = true;
    });
  }
  modal.addEventListener("click", (e) => {
    if (e.target === modal) modal.hidden = true;
  });
}

bindModal("openAuthModalBtn", "authModal", "closeAuthModal");
bindModal("openPrivacyModalBtn", "privacyModal", "closePrivacyModal");
bindModal(null, "jobDetailModal", "closeJobModal");

document.getElementById("ackPrivacyBtn").addEventListener("click", () => {
  document.getElementById("privacyModal").hidden = true;
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeAllModals();
});

// Delegated triggers (open auth modal & job detail modal)
document.addEventListener("click", (e) => {
  const authTrigger = e.target.closest("[data-open-auth]");
  if (authTrigger) {
    openModal("authModal");
    return;
  }
  const jobTrigger = e.target.closest('[data-action="job-detail"]');
  if (jobTrigger) {
    const job = state.jobRegistry.get(jobTrigger.dataset.jobId);
    if (job) openJobDetail(job);
    return;
  }
  const askJobTrigger = e.target.closest('[data-action="ask-ai-job"]');
  if (askJobTrigger) {
    const job = state.jobRegistry.get(askJobTrigger.dataset.jobId);
    if (job) {
      openAiFloatAndAsk(
        `请帮我解读「${job.company}」的「${job.job_title}」（学历：${job.education}，招录：${job.headcount}）：主要工作内容是什么？车辆/机械等相关专业匹配度如何？需要注意哪些倒班或现场条件？`
      );
    }
  }
});

// Auth Modal Logic
document.getElementById("accessCodeInput").value = state.accessCode;
document.getElementById("userApiKeyInput").value = state.apiKey;
document.getElementById("userBaseUrlInput").value = state.baseUrl;

function setAuthFeedback(message, isOk) {
  const box = document.getElementById("authVerifyFeedback");
  if (!message) {
    box.hidden = true;
    box.textContent = "";
    box.className = "auth-feedback";
    return;
  }
  box.hidden = false;
  box.textContent = message;
  box.className = `auth-feedback ${isOk ? "ok" : "err"}`;
}

document.getElementById("saveAuthBtn").addEventListener("click", async () => {
  const accessCode = document.getElementById("accessCodeInput").value.trim();
  const apiKey = document.getElementById("userApiKeyInput").value.trim();
  const baseUrl = document.getElementById("userBaseUrlInput").value.trim();

  if (!accessCode && !apiKey) {
    setAuthFeedback("请输入体验口令或个人 API Key，或点击「清除凭据」保持免口令规则模式。", false);
    return;
  }

  const btn = document.getElementById("saveAuthBtn");
  btn.disabled = true;
  btn.textContent = "正在校验...";
  setAuthFeedback("", true);

  const res = await safeFetchJson("/api/auth/verify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      access_code: accessCode,
      api_key: apiKey,
      base_url: baseUrl,
    }),
  });

  btn.disabled = false;
  btn.textContent = "校验并保存凭据";

  if (!res.ok || !res.data || res.data.ok === false) {
    setAuthFeedback(res.errMsg || "凭据校验未通过，请核对后重试。", false);
    return;
  }

  state.accessCode = accessCode;
  state.apiKey = apiKey;
  state.baseUrl = baseUrl;
  localStorage.setItem("rail_access_code", accessCode);
  localStorage.setItem("rail_api_key", apiKey);
  localStorage.setItem("rail_base_url", baseUrl);

  updateAuthUi();
  setAuthFeedback(res.data.message || "校验通过，已解锁 AI 深度分析功能。", true);
  showToast(res.data.message || "AI 凭据校验通过并已保存在当前浏览器本地。", "success");
  setTimeout(() => {
    document.getElementById("authModal").hidden = true;
    setAuthFeedback("", true);
  }, 500);
});

document.getElementById("clearAuthBtn").addEventListener("click", () => {
  state.accessCode = "";
  state.apiKey = "";
  state.baseUrl = "";
  localStorage.removeItem("rail_access_code");
  localStorage.removeItem("rail_api_key");
  localStorage.removeItem("rail_base_url");
  document.getElementById("accessCodeInput").value = "";
  document.getElementById("userApiKeyInput").value = "";
  document.getElementById("userBaseUrlInput").value = "";
  setAuthFeedback("", true);
  updateAuthUi();
  showToast("已清除本地保存的口令与 Key，已切回免口令规则模式。", "info");
});

// Glossary Rendering & Filter
function renderGlossary(filterText = "") {
  const gList = document.getElementById("glossaryList");
  const countHint = document.getElementById("glossaryCountHint");
  const kw = filterText.trim().toLowerCase();
  const matched = state.glossaryEntries.filter(([term, info]) => {
    if (!kw) return true;
    const blob = `${term} ${info.category || ""} ${info.meaning || ""} ${info.aliases || ""}`.toLowerCase();
    return blob.includes(kw);
  });

  countHint.textContent = `${matched.length} / ${state.glossaryEntries.length} 条`;
  if (!matched.length) {
    gList.innerHTML = `<div class="glossary-item"><p>未找到匹配的铁路术语词条。</p></div>`;
    return;
  }
  gList.innerHTML = matched
    .map(
      ([term, info]) => `
      <div class="glossary-item">
        <div class="glossary-item-head">
          <strong>${escapeHtml(term)}</strong>
          <span class="badge">${escapeHtml(info.category || "铁路术语")}</span>
        </div>
        <p>${escapeHtml(info.meaning || "")}</p>
      </div>`
    )
    .join("");
}

document.getElementById("glossarySearchInput").addEventListener("input", (e) => {
  renderGlossary(e.target.value);
});

// Meta & Stats
async function loadMeta() {
  const res = await safeFetchJson("/api/meta");
  if (!res.ok || !res.data) {
    showToast(res.errMsg || "加载系统概览失败", "warn");
    return;
  }
  const data = res.data;
  state.meta = data;
  state.isServerless = Boolean(data.serverless);
  state.publicAiEnabled = Boolean(data.public_ai_enabled);
  updateAuthUi();

  const totalJobs = Number(data.total_jobs || 0);
  document.getElementById("headerJobCount").textContent = `在库有效岗位 ${totalJobs} 条`;

  // Populate major datalist
  const dl = document.getElementById("majorOptions");
  dl.innerHTML = (data.common_majors || [])
    .map((m) => `<option value="${escapeHtml(m)}"></option>`)
    .join("");

  // Populate org_type filter dynamically with live counts
  const orgSel = document.getElementById("filterOrgType");
  if (orgSel && data.org_types) {
    const currentOrg = orgSel.value;
    const orderedTypes = data.org_type_list || ["国铁铁路局", "央国企", "事业单位/科研院所", "公务员/选调生", "私企/民企"];
    orgSel.innerHTML =
      `<option value="全部">全部单位性质 (${totalJobs})</option>` +
      orderedTypes
        .map((ot) => `<option value="${escapeHtml(ot)}">${escapeHtml(ot)} (${Number(data.org_types[ot] || 0)})</option>`)
        .join("");
    if (currentOrg) orgSel.value = currentOrg;
  }

  // Populate source filter dynamically with live counts
  const srcSel = document.getElementById("filterSource");
  if (srcSel && data.sources) {
    const currentSrc = srcSel.value;
    srcSel.innerHTML =
      `<option value="全部">全部五大权威来源</option>` +
      Object.entries(data.sources)
        .map(([s, cnt]) => `<option value="${escapeHtml(s)}">${escapeHtml(s)} (${Number(cnt || 0)})</option>`)
        .join("");
    if (currentSrc) srcSel.value = currentSrc;
  }

  // Populate category filter
  const catSel = document.getElementById("filterCategory");
  const currentCat = catSel.value;
  catSel.innerHTML =
    `<option value="全部">全部岗位类别</option>` +
    Object.keys(data.categories || {})
      .map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)} (${Number(data.categories[c] || 0)})</option>`)
      .join("");
  if (currentCat) catSel.value = currentCat;

  // Enrich region filter with railway bureaus
  const regionSel = document.getElementById("filterRegion");
  const currentReg = regionSel.value;
  const baseRegions = ["华北", "华东", "华中", "华南", "东北", "西北", "西南", "全国"];
  const bureaus = (data.railway_bureaus || []).slice(0, 18);
  regionSel.innerHTML =
    `<option value="全部">全部地区 / 路局</option>` +
    baseRegions.map((r) => `<option value="${escapeHtml(r)}">${escapeHtml(r)}地区</option>`).join("") +
    bureaus.map((b) => `<option value="${escapeHtml(b)}">${escapeHtml(b)}</option>`).join("");
  if (currentReg) regionSel.value = currentReg;

  // Glossary
  state.glossaryEntries = Object.entries(data.glossary || {});
  renderGlossary(document.getElementById("glossarySearchInput").value);

  // KPI cards (展示全库有效在招总数 + 五大就业去向实时在招分布)
  const otMap = data.org_types || {};
  const railCnt = otMap["国铁铁路局"] || 0;
  const soeCnt = otMap["央国企"] || 0;
  const instCnt = otMap["事业单位/科研院所"] || 0;
  const govCnt = otMap["公务员/选调生"] || 0;
  const privCnt = otMap["私企/民企"] || 0;
  document.getElementById("statsCards").innerHTML = `
    <div class="stat-card"><div class="stat-value">${totalJobs}</div><div class="stat-label">当前有效在招总岗位（5大源）</div></div>
    <div class="stat-card"><div class="stat-value">${railCnt}</div><div class="stat-label">国铁 18 个铁路局</div></div>
    <div class="stat-card"><div class="stat-value">${soeCnt}</div><div class="stat-label">央国企（中车/中铁/铁建/交投）</div></div>
    <div class="stat-card"><div class="stat-value">${instCnt}</div><div class="stat-label">事业单位 / 科研院所</div></div>
    <div class="stat-card"><div class="stat-value">${govCnt}</div><div class="stat-label">公务员 / 选调生招考</div></div>
    <div class="stat-card"><div class="stat-value">${privCnt}</div><div class="stat-label">优质私企 / 民企直招</div></div>
  `;

  if (data.data_updated_at) {
    document.getElementById("dataUpdatedHint").textContent = `最近快照：${data.data_updated_at}`;
  }

  // Category chart
  const catValues = Object.values(data.categories || {});
  const maxCat = Math.max(1, ...(catValues.length ? catValues : [1]));
  document.getElementById("categoryChart").innerHTML = Object.entries(data.categories || {})
    .map(([name, cnt]) => {
      const pct = Math.round((cnt / maxCat) * 100);
      return `
        <div class="bar-row">
          <div class="bar-row-head"><span>${escapeHtml(name)}</span><strong>${cnt} 条</strong></div>
          <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
        </div>`;
    })
    .join("");

  // Sync environment status
  const envBadge = document.getElementById("syncEnvBadge");
  const envDesc = document.getElementById("syncEnvDesc");
  const syncBtn = document.getElementById("triggerSyncBtn");
  if (state.isServerless) {
    envBadge.textContent = "云端 24h 自动刷新模式";
    envBadge.className = "badge badge-amber";
    syncBtn.textContent = "云端每 24h 自动同步 & 清退过期";
    envDesc.textContent = "当前为云端托管环境，由定时任务每 24 小时自动抓取五大权威源最新在招岗位，并自动剔除已过报名截止日期的失效岗位；本地运行支持口令一键即时触发爬虫。";
  } else {
    envBadge.textContent = "本地常驻模式（24h 调度）";
    envBadge.className = "badge badge-green";
    syncBtn.textContent = "立即刷新五源数据";
    envDesc.textContent = "本地常驻运行时通过 APScheduler 每 24 小时自动增量同步五大权威数据源并清退过期失效岗位；输入体验口令后也可手动实时触发。";
  }

  // Sync logs
  const logs = data.sync_logs || [];
  document.getElementById("syncLogList").innerHTML = logs.length
    ? logs
        .map(
          (l) => `
          <div class="sync-log-item">
            <div><strong>${escapeHtml(l.finished_at || l.started_at)}</strong> · <span class="badge">${escapeHtml(l.trigger_type)}</span> · <span class="badge badge-green">${escapeHtml(l.status)}</span></div>
            <div class="sync-log-msg">${escapeHtml(l.message)}</div>
          </div>`
        )
        .join("")
    : `<div class="sync-log-item">暂无同步日志记录。</div>`;
}

// Resume PDF Upload (with .pdf + 5MB client check, drag-drop, and clear reset)
const MAX_RESUME_BYTES = 5 * 1024 * 1024;
const uploadBox = document.getElementById("resumeUploadBox");
const resumeInput = document.getElementById("resumeFileInput");
const uploadStatusEl = document.getElementById("uploadStatusText");
const resumeActionsRow = document.getElementById("resumeActionsRow");
const resumeFileNameEl = document.getElementById("resumeFileName");

function resetResumeState() {
  state.resumeText = "";
  resumeInput.value = "";
  resumeFileNameEl.textContent = "";
  resumeActionsRow.hidden = true;
  uploadStatusEl.textContent = "拖拽或点击选择 .pdf 文件（≤ 5MB），自动提取专业、学历与外语";
}

document.getElementById("clearResumeBtn").addEventListener("click", () => {
  resetResumeState();
  showToast("已清除已上传的简历文本。", "info");
});

async function handleResumeFile(file) {
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".pdf")) {
    showToast("仅支持 .pdf 格式简历文件。", "warn");
    uploadStatusEl.textContent = "格式不支持：仅支持文字版 .pdf 文件。";
    resumeInput.value = "";
    return;
  }
  if (file.size > MAX_RESUME_BYTES) {
    showToast("PDF 文件超过 5MB 限制，请压缩后重试。", "warn");
    uploadStatusEl.textContent = "文件过大：请上传不超过 5MB 的 PDF 简历。";
    resumeInput.value = "";
    return;
  }

  uploadStatusEl.textContent = "正在内存中解析 PDF 简历，绝不写入磁盘...";
  const fd = new FormData();
  fd.append("file", file);

  const res = await safeFetchJson("/api/parse-resume", { method: "POST", body: fd });
  if (!res.ok || !res.data) {
    state.resumeText = "";
    resumeActionsRow.hidden = true;
    resumeInput.value = "";
    uploadStatusEl.textContent = res.errMsg || "PDF 解析失败";
    showToast(res.errMsg || "PDF 解析失败", "error");
    return;
  }

  const data = res.data;
  if (!data.ok) {
    state.resumeText = "";
    resumeActionsRow.hidden = true;
    resumeInput.value = "";
    uploadStatusEl.textContent = data.message || "未能提取足够文字";
    showToast(data.message || "未能提取足够文字", "warn");
    return;
  }

  state.resumeText = data.text || "";
  uploadStatusEl.textContent = data.message || "内存解析完成，未落盘保存。";
  resumeFileNameEl.textContent = `已解析：${file.name}`;
  resumeActionsRow.hidden = false;

  const ext = data.extracted || {};
  if (ext.major) document.getElementById("majorInput").value = ext.major;
  if (ext.education && ["本科", "硕士", "博士", "大专"].includes(ext.education)) {
    document.getElementById("eduSelect").value = ext.education;
  }
  if (ext.english && ["四级", "六级", "无"].includes(ext.english)) {
    document.getElementById("englishSelect").value = ext.english;
  }
  const skillsBox = document.getElementById("skillsInput");
  if (!skillsBox.value.trim() && data.text) {
    skillsBox.value = data.text.slice(0, 260);
  }
  showToast("简历内存解析成功，已自动回填识别到的画像字段。", "success");
}

resumeInput.addEventListener("change", (e) => {
  handleResumeFile(e.target.files[0]);
});

uploadBox.addEventListener("dragover", (e) => {
  e.preventDefault();
  uploadBox.classList.add("drag-over");
});

uploadBox.addEventListener("dragleave", () => {
  uploadBox.classList.remove("drag-over");
});

uploadBox.addEventListener("drop", (e) => {
  e.preventDefault();
  uploadBox.classList.remove("drag-over");
  const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
  if (file) handleResumeFile(file);
});

// Recommend
function collectProfile() {
  return {
    major: document.getElementById("majorInput").value.trim(),
    education: document.getElementById("eduSelect").value,
    english: document.getElementById("englishSelect").value,
    target_region: document.getElementById("regionSelect").value,
    target_sector: document.getElementById("sectorSelect").value,
    target_category: document.getElementById("categorySelect").value,
    accept_shift: document.getElementById("acceptShift").checked,
    accept_outdoor: document.getElementById("acceptOutdoor").checked,
    skills: document.getElementById("skillsInput").value.trim(),
    resume_text: state.resumeText,
  };
}

function renderBreakdownBars(bd = {}) {
  const dims = [
    { label: "专业", val: Number(bd.major || 0), max: 40 },
    { label: "学历外语", val: Number(bd.education || 0), max: 20 },
    { label: "路局地域", val: Number(bd.location || 0), max: 20 },
    { label: "工作性质", val: Number(bd.work_nature || 0), max: 10 },
    { label: "技能", val: Number(bd.skills || 0), max: 10 },
  ];
  return `
    <div class="breakdown-grid">
      ${dims
        .map((d) => {
          const pct = Math.max(0, Math.min(100, Math.round((d.val / d.max) * 100)));
          return `
            <div class="bd-item">
              <div class="bd-head"><span>${d.label}</span><strong>${d.val}/${d.max}</strong></div>
              <div class="bd-track"><div class="bd-fill" style="width:${pct}%"></div></div>
            </div>`;
        })
        .join("")}
    </div>`;
}

function renderRecommendPayload(data) {
  const summaryEl = document.getElementById("recommendSummaryBody");
  const badgeEl = document.getElementById("recommendModeBadge");
  const evalEl = document.getElementById("recommendEvalCount");
  const listEl = document.getElementById("recommendList");
  const banner = document.getElementById("recommendProtectedBanner");
  const bannerTitle = document.getElementById("recommendProtectedTitle");
  const bannerDesc = document.getElementById("recommendProtectedDesc");

  const modeMap = {
    server_key: "DeepSeek AI 深度解读",
    user_key: "个人 Key · AI 深度解读",
    rule_only: "规则引擎 5 维量化匹配",
    rule_fallback: "规则引擎解读（降级兜底）",
  };
  badgeEl.textContent = modeMap[data.ai_mode] || "已完成";
  badgeEl.className = data.ai_mode === "server_key" || data.ai_mode === "user_key" ? "badge badge-green" : "badge";

  if (data.protected) {
    banner.hidden = false;
    bannerTitle.textContent = data.auth_status === "invalid" ? "体验口令校验未通过，已回退为免费规则匹配" : "未开启 AI 深度解读，已展示免费规则量化匹配";
    bannerDesc.textContent = [data.auth_notice, data.degradation_guidance].filter(Boolean).join(" ");
  } else if (data.auth_notice) {
    banner.hidden = false;
    bannerTitle.textContent = "系统提示";
    bannerDesc.textContent = data.auth_notice;
  } else {
    banner.hidden = true;
  }

  evalEl.textContent = `已评估 ${Number(data.total_evaluated || 0)} 条真实在招岗位`;
  summaryEl.classList.add("md-content");
  summaryEl.innerHTML = renderMarkdown(data.summary || "已完成匹配计算。");

  const recs = data.recommendations || [];
  if (!recs.length) {
    listEl.innerHTML = `<div class="card">当前筛选条件下暂无匹配岗位，请放宽岗位方向或意向地区后重试。</div>`;
    return;
  }

  listEl.innerHTML = recs
    .map((item, idx) => {
      const j = item.job || {};
      const jobId = registerJob(j);
      if (item.breakdown) {
        state.jobBreakdownRegistry.set(jobId, { score: item.score, breakdown: item.breakdown });
      }
      const reasonsHtml = (item.reasons || []).map((r) => `<li>${escapeHtml(r)}</li>`).join("");
      const warnsHtml = (item.warnings || []).map((w) => `<li>${escapeHtml(w)}</li>`).join("");
      const natTags = (j.work_nature || []).map((t) => `<span class="meta-tag">${escapeHtml(t)}</span>`).join("");
      const safeSourceUrl = sanitizeUrl(j.source_url);
      const safeAttachUrl = sanitizeUrl(j.attachment_url);

      return `
        <article class="rec-card">
          <div class="rec-top">
            <div class="rec-title-wrap">
              <div class="rec-rank-row">
                <span class="rank-pill">TOP ${idx + 1}</span>
                <h3 class="rec-title">${escapeHtml(j.job_title)}</h3>
              </div>
              <div class="rec-company">${escapeHtml(j.company)} · ${escapeHtml(j.category)}</div>
            </div>
            ${renderScoreRing(item.score)}
          </div>

          <div class="meta-tags">
            ${j.org_type ? `<span class="meta-tag"><strong>${escapeHtml(j.org_type)}</strong></span>` : ""}
            <span class="meta-tag">来源：${escapeHtml(j.source)}</span>
            <span class="meta-tag">学历：${escapeHtml(j.education)}</span>
            <span class="meta-tag">招录：${escapeHtml(j.headcount)}</span>
            <span class="meta-tag">地区/站段：${escapeHtml((j.location || "").slice(0, 36))}</span>
            ${j.deadline ? `<span class="meta-tag">截止：${escapeHtml(j.deadline)}</span>` : ""}
            ${natTags}
          </div>

          ${renderBreakdownBars(item.breakdown)}

          ${reasonsHtml ? `<ul class="reason-list">${reasonsHtml}</ul>` : ""}
          ${warnsHtml ? `<ul class="warn-list">${warnsHtml}</ul>` : ""}

          <div class="rec-footer">
            <span>发布/更新：${escapeHtml(j.publish_date || "详见公告")}</span>
            <div class="footer-links">
              <button class="link-btn" type="button" data-action="ask-ai-job" data-job-id="${escapeHtml(jobId)}">问 AI 参谋</button>
              <button class="link-btn" type="button" data-action="job-detail" data-job-id="${escapeHtml(jobId)}">查看完整要求</button>
              ${safeSourceUrl ? `<a class="link-btn" href="${escapeHtml(safeSourceUrl)}" target="_blank" rel="noopener noreferrer">官方原文 ↗</a>` : ""}
              ${safeAttachUrl ? `<a class="link-btn" href="${escapeHtml(safeAttachUrl)}" target="_blank" rel="noopener noreferrer">官方附表 PDF ↗</a>` : ""}
            </div>
          </div>
        </article>`;
    })
    .join("");
}

async function runRecommend(useAi) {
  const summaryEl = document.getElementById("recommendSummaryBody");
  const badgeEl = document.getElementById("recommendModeBadge");
  const ruleBtn = document.getElementById("btnRuleRecommend");
  const aiBtn = document.getElementById("btnAiRecommend");

  ruleBtn.disabled = true;
  aiBtn.disabled = true;
  badgeEl.textContent = useAi ? "AI 分析中..." : "规则计算中...";
  summaryEl.textContent = useAi
    ? "正在结合真实岗位库生成可解释 AI 推荐综述..."
    : "正在执行 5 维量化匹配评分...";

  const res = await safeFetchJson("/api/recommend", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      profile: collectProfile(),
      top_k: 8,
      use_ai: useAi,
      ...getAuthPayload(),
    }),
  });

  ruleBtn.disabled = false;
  aiBtn.disabled = false;

  if (!res.ok) {
    if (res.status === 429 && res.data && res.data.fallback) {
      renderRecommendPayload({
        ...res.data.fallback,
        protected: true,
        auth_notice: res.errMsg,
      });
      showToast(res.errMsg, "warn");
      return;
    }
    badgeEl.textContent = "请求受限";
    badgeEl.className = "badge badge-amber";
    summaryEl.textContent = res.errMsg;
    showToast(res.errMsg, "error");
    return;
  }

  renderRecommendPayload(res.data || {});
}

document.getElementById("profileForm").addEventListener("submit", (e) => {
  e.preventDefault();
  runRecommend(false);
});

document.getElementById("btnAiRecommend").addEventListener("click", () => {
  runRecommend(true);
});

// Job Detail Modal
function openJobDetail(job) {
  const safeSourceUrl = sanitizeUrl(job.source_url);
  const safeAttachUrl = sanitizeUrl(job.attachment_url);
  const jobId = String(job.id || "");
  const matchInfo = state.jobBreakdownRegistry.get(jobId);
  const radarHtml = matchInfo ? renderRadarSvg(matchInfo.breakdown) : "";
  document.getElementById("modalJobTitle").textContent = `${job.company || ""} · ${job.job_title || ""}`;
  document.getElementById("modalJobBody").innerHTML = `
    <div class="meta-tags">
      ${job.org_type ? `<span class="badge badge-green">${escapeHtml(job.org_type)}</span>` : ""}
      <span class="badge">${escapeHtml(job.source)}</span>
      <span class="badge">${escapeHtml(job.category)}</span>
      <span class="badge badge-amber">招录：${escapeHtml(job.headcount)}</span>
      <span class="badge">学历：${escapeHtml(job.education)}</span>
      ${job.deadline ? `<span class="badge badge-amber">报名截止：${escapeHtml(job.deadline)}</span>` : ""}
    </div>
    ${radarHtml}
    <p><strong>公告标题：</strong>${escapeHtml(job.notice_title || "详见官方公告")}</p>
    <p><strong>外语要求：</strong>${escapeHtml(job.language_req || "详见公告")}</p>
    <p><strong>工作地点/站段：</strong>${escapeHtml(job.location || "详见公告")}</p>
    <p><strong>专业要求：</strong>${escapeHtml(job.major_req || "详见公告")}</p>
    <p><strong>岗位摘要：</strong>${escapeHtml(job.description || "详见官方公告")}</p>
    <p><strong>采集时间：</strong>${escapeHtml(job.fetched_at || "-")}</p>
    <div class="form-actions">
      ${safeSourceUrl ? `<a class="btn btn-primary btn-sm" href="${escapeHtml(safeSourceUrl)}" target="_blank" rel="noopener noreferrer">打开官方原文链接 ↗</a>` : ""}
      ${safeAttachUrl ? `<a class="btn btn-accent btn-sm" href="${escapeHtml(safeAttachUrl)}" target="_blank" rel="noopener noreferrer">下载官方附表 PDF ↗</a>` : ""}
    </div>
  `;
  openModal("jobDetailModal");
}

// Jobs Explorer
async function loadJobs(page = 1) {
  state.jobsPage = page;
  const grid = document.getElementById("jobsGrid");
  const pag = document.getElementById("jobsPagination");
  const countLabel = document.getElementById("jobsCountLabel");

  grid.innerHTML = `<div class="card state-card"><p>正在检索真实岗位库...</p></div>`;

  const orgEl = document.getElementById("filterOrgType");
  const params = new URLSearchParams({
    q: document.getElementById("jobSearchInput").value.trim(),
    source: document.getElementById("filterSource").value,
    org_type: orgEl ? orgEl.value : "全部",
    category: document.getElementById("filterCategory").value,
    region: document.getElementById("filterRegion").value,
    education: document.getElementById("filterEducation").value,
    page: String(page),
    page_size: "12",
  });

  const res = await safeFetchJson("/api/jobs?" + params.toString());
  if (!res.ok || !res.data) {
    countLabel.textContent = "岗位检索失败";
    grid.innerHTML = `
      <div class="card state-card">
        <p>${escapeHtml(res.errMsg || "加载岗位列表失败")}</p>
        <button class="btn btn-primary btn-sm" id="retryJobsBtn" type="button">重新加载</button>
      </div>`;
    pag.innerHTML = "";
    const retryBtn = document.getElementById("retryJobsBtn");
    if (retryBtn) retryBtn.addEventListener("click", () => loadJobs(page));
    return;
  }

  const data = res.data;
  const items = data.items || [];
  countLabel.textContent = `命中 ${Number(data.total || 0)} 条真实岗位（第 ${data.page} / ${data.total_pages} 页）`;

  if (!items.length) {
    grid.innerHTML = `<div class="card state-card"><p>未检索到符合条件的岗位，可点击「重置筛选」查看全部岗位。</p></div>`;
  } else {
    grid.innerHTML = items
      .map((j) => {
        const jobId = registerJob(j);
        const safeSourceUrl = sanitizeUrl(j.source_url);
        const sourceShortMap = {
          "中国铁路人才招聘网": "国铁官方",
          "国聘网": "国聘网",
          "教育部24365就业平台": "教育部24365",
          "高校选调与行业校招网": "选调/校招网",
          "名企官网直招": "名企直招",
        };
        const badgeLabel = j.org_type || sourceShortMap[j.source] || j.source;
        return `
        <article class="job-card">
          <div>
            <div class="job-card-head">
              <h3>${escapeHtml(j.job_title)}</h3>
              <span class="badge">${escapeHtml(badgeLabel)}</span>
            </div>
            <div class="rec-company">${escapeHtml(j.company)} · <span class="hint">${escapeHtml(sourceShortMap[j.source] || j.source)}</span></div>
            <div class="meta-tags">
              <span class="meta-tag">${escapeHtml(j.category)}</span>
              <span class="meta-tag">${escapeHtml(j.education)}</span>
              <span class="meta-tag">${escapeHtml(j.headcount)}</span>
              ${j.deadline ? `<span class="meta-tag">截止 ${escapeHtml(j.deadline)}</span>` : ""}
            </div>
            <p class="job-snippet">地点：${escapeHtml((j.location || "详见公告").slice(0, 60))}</p>
            <p class="job-snippet">专业：${escapeHtml((j.major_req || "详见公告").slice(0, 76))}</p>
          </div>
          <div class="rec-footer">
            <span>${escapeHtml(j.publish_date || "")}</span>
            <div class="footer-links">
              <button class="link-btn" type="button" data-action="ask-ai-job" data-job-id="${escapeHtml(jobId)}">问 AI</button>
              <button class="link-btn" type="button" data-action="job-detail" data-job-id="${escapeHtml(jobId)}">查看详情</button>
              ${safeSourceUrl ? `<a class="link-btn" href="${escapeHtml(safeSourceUrl)}" target="_blank" rel="noopener noreferrer">官网 ↗</a>` : ""}
            </div>
          </div>
        </article>`;
      })
      .join("");
  }

  pag.innerHTML = `
    <button class="btn btn-outline-dark btn-sm" type="button" ${data.page <= 1 ? "disabled" : ""} id="prevPageBtn">上一页</button>
    <span class="hint">第 ${data.page} / ${data.total_pages} 页</span>
    <button class="btn btn-outline-dark btn-sm" type="button" ${data.page >= data.total_pages ? "disabled" : ""} id="nextPageBtn">下一页</button>
  `;
  const prevBtn = document.getElementById("prevPageBtn");
  const nextBtn = document.getElementById("nextPageBtn");
  if (prevBtn) prevBtn.addEventListener("click", () => loadJobs(data.page - 1));
  if (nextBtn) nextBtn.addEventListener("click", () => loadJobs(data.page + 1));
}

document.getElementById("jobSearchBtn").addEventListener("click", () => loadJobs(1));
document.getElementById("jobSearchInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") loadJobs(1);
});

document.getElementById("resetJobsFilterBtn").addEventListener("click", () => {
  document.getElementById("jobSearchInput").value = "";
  const orgEl = document.getElementById("filterOrgType");
  if (orgEl) orgEl.value = "全部";
  document.getElementById("filterSource").value = "全部";
  document.getElementById("filterCategory").value = "全部";
  document.getElementById("filterRegion").value = "全部";
  document.getElementById("filterEducation").value = "全部";
  loadJobs(1);
});

["filterOrgType", "filterSource", "filterCategory", "filterRegion", "filterEducation"].forEach((id) => {
  const el = document.getElementById(id);
  if (el) el.addEventListener("change", () => loadJobs(1));
});

document.querySelectorAll(".quick-tags .chip").forEach((c) => {
  c.addEventListener("click", () => {
    document.getElementById("jobSearchInput").value = c.dataset.q || "";
    loadJobs(1);
  });
});

// QA Chat
function appendChatMessage(role, text, sources = []) {
  const box = document.getElementById("chatHistory");
  const div = document.createElement("div");
  div.className = "chat-msg " + role;

  let srcHtml = "";
  if (sources && sources.length) {
    srcHtml =
      `<div class="chat-sources"><strong>引用真实岗位证据：</strong>` +
      sources
        .slice(0, 4)
        .map((s) => {
          const safeUrl = sanitizeUrl(s.source_url);
          const title = `${escapeHtml(s.company)} - ${escapeHtml(s.job_title)}`;
          const linkPart = safeUrl
            ? `<a class="link-btn" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">${title} ↗</a>`
            : `<span>${title}</span>`;
          return `<div class="chat-source-card">${linkPart}（${escapeHtml(s.education)} / ${escapeHtml(s.headcount)}）</div>`;
        })
        .join("") +
      `</div>`;
  }

  const bodyHtml =
    role === "bot"
      ? `<div class="md-content">${renderMarkdown(text)}</div>`
      : escapeHtml(text);

  div.innerHTML = `<div class="chat-bubble">${bodyHtml}${srcHtml}</div>`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

async function sendQuestion(q) {
  const question = (q || "").trim();
  if (!question) return;
  appendChatMessage("user", question);

  const btn = document.getElementById("qaSubmitBtn");
  const input = document.getElementById("qaInput");
  const qaBanner = document.getElementById("qaProtectedBanner");
  const qaTitle = document.getElementById("qaProtectedTitle");
  const qaDesc = document.getElementById("qaProtectedDesc");

  btn.disabled = true;
  input.disabled = true;
  btn.textContent = "检索解答中...";

  const res = await safeFetchJson("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      question,
      use_ai: hasAiCredentials() || state.publicAiEnabled,
      ...getAuthPayload(),
    }),
  });

  btn.disabled = false;
  input.disabled = false;
  btn.textContent = "发送提问";

  if (!res.ok) {
    if (res.status === 429 && res.data && res.data.fallback) {
      appendChatMessage("bot", `【限流提示】${res.errMsg}\n\n${res.data.fallback.answer || ""}`, res.data.fallback.sources || []);
      showToast(res.errMsg, "warn");
      return;
    }
    appendChatMessage("bot", res.errMsg || "问答请求失败，请稍后重试。");
    showToast(res.errMsg || "问答请求失败", "error");
    return;
  }

  const data = res.data || {};
  if (data.protected) {
    qaBanner.hidden = false;
    qaTitle.textContent = data.auth_status === "invalid" ? "体验口令校验未通过，已回退为知识库检索" : "当前处于知识库规则问答模式";
    qaDesc.textContent = [data.auth_notice, data.degradation_guidance].filter(Boolean).join(" ");
  }

  let ans = data.answer || "暂无回答";
  if (data.auth_notice && !data.protected) {
    ans = `【提示】${data.auth_notice}\n\n` + ans;
  }
  appendChatMessage("bot", ans, data.sources || []);
}

document.getElementById("qaForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = document.getElementById("qaInput");
  const q = input.value.trim();
  if (!q) return;
  input.value = "";
  sendQuestion(q);
});

document.querySelectorAll(".qa-sample").forEach((btn) => {
  btn.addEventListener("click", () => sendQuestion(btn.textContent));
});

// Floating Companion AI Drawer (随行 AI 就业参谋浮窗)
const aiFloatFab = document.getElementById("aiFloatFab");
const aiFloatPanel = document.getElementById("aiFloatPanel");
const closeAiFloatBtn = document.getElementById("closeAiFloatBtn");

function toggleAiFloat(forceOpen) {
  if (!aiFloatPanel || !aiFloatFab) return;
  const willOpen = typeof forceOpen === "boolean" ? forceOpen : aiFloatPanel.hidden;
  aiFloatPanel.hidden = !willOpen;
  aiFloatFab.setAttribute("aria-expanded", willOpen ? "true" : "false");
  if (willOpen) {
    const inp = document.getElementById("aiFloatInput");
    if (inp) inp.focus();
  }
}

if (aiFloatFab) aiFloatFab.addEventListener("click", () => toggleAiFloat());
if (closeAiFloatBtn) closeAiFloatBtn.addEventListener("click", () => toggleAiFloat(false));

function appendFloatMessage(role, text, sources = []) {
  const box = document.getElementById("aiFloatHistory");
  if (!box) return;
  const div = document.createElement("div");
  div.className = "chat-msg " + role;
  let srcHtml = "";
  if (sources && sources.length) {
    srcHtml =
      `<div class="chat-sources"><strong>引用在招岗位：</strong>` +
      sources
        .slice(0, 3)
        .map((s) => {
          const safeUrl = sanitizeUrl(s.source_url);
          const title = `${escapeHtml(s.company)} · ${escapeHtml(s.job_title)}`;
          return safeUrl
            ? `<div class="chat-source-card"><a class="link-btn" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">${title} ↗</a></div>`
            : `<div class="chat-source-card"><span>${title}</span></div>`;
        })
        .join("") +
      `</div>`;
  }
  const bodyHtml =
    role === "bot"
      ? `<div class="md-content">${renderMarkdown(text)}</div>`
      : escapeHtml(text);
  div.innerHTML = `<div class="chat-bubble">${bodyHtml}${srcHtml}</div>`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

async function sendFloatQuestion(q) {
  const question = (q || "").trim();
  if (!question) return;
  toggleAiFloat(true);
  appendFloatMessage("user", question);

  const btn = document.getElementById("aiFloatSubmitBtn");
  const input = document.getElementById("aiFloatInput");
  const badge = document.getElementById("aiFloatBadge");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "思考中...";
  }
  if (input) input.disabled = true;
  if (badge) badge.textContent = "检索推理中...";

  const res = await safeFetchJson("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      question,
      use_ai: true,
      ...getAuthPayload(),
    }),
  });

  if (btn) {
    btn.disabled = false;
    btn.textContent = "发送";
  }
  if (input) input.disabled = false;

  if (!res.ok || !res.data) {
    if (badge) badge.textContent = "请求受限";
    appendFloatMessage("bot", res.errMsg || "问答请求失败，请稍后重试。");
    return;
  }

  const data = res.data;
  if (badge) {
    badge.textContent =
      data.ai_mode === "server_key" || data.ai_mode === "user_key"
        ? "大模型 AI 回答"
        : "知识库检索";
  }
  let ans = data.answer || "暂无回答";
  if (data.auth_notice && !data.protected && data.ai_mode === "rule_only") {
    ans += `\n\n> ${data.auth_notice}`;
  }
  appendFloatMessage("bot", ans, data.sources || []);
}

function openAiFloatAndAsk(question) {
  sendFloatQuestion(question);
}

const aiFloatForm = document.getElementById("aiFloatForm");
if (aiFloatForm) {
  aiFloatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const input = document.getElementById("aiFloatInput");
    const q = input.value.trim();
    if (!q) return;
    input.value = "";
    sendFloatQuestion(q);
  });
}

document.querySelectorAll(".float-qa-sample").forEach((btn) => {
  btn.addEventListener("click", () => sendFloatQuestion(btn.textContent));
});

// Manual sync trigger
document.getElementById("triggerSyncBtn").addEventListener("click", async () => {
  if (state.isServerless) {
    showToast("当前为公网只读快照模式，数据由 GitHub Actions 每 24 小时自动更新。", "info");
    return;
  }
  if (!state.accessCode) {
    openModal("authModal");
    showToast("请先输入并校验体验口令后再触发本地数据同步。", "warn");
    return;
  }
  const btn = document.getElementById("triggerSyncBtn");
  btn.disabled = true;
  const res = await safeFetchJson("/api/sync/trigger", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ access_code: state.accessCode }),
  });
  btn.disabled = false;

  if (!res.ok) {
    showToast(res.errMsg || "同步请求失败", "error");
    return;
  }
  const data = res.data || {};
  showToast(data.message || "已处理同步请求", data.ok ? "success" : "info");
  if (data.ok) {
    setTimeout(() => {
      loadMeta();
      loadJobs(1);
    }, 5000);
  }
});

// Init
(async function init() {
  updateAuthUi();
  await Promise.all([loadMeta(), loadJobs(1), runRecommend(false)]);
})();
