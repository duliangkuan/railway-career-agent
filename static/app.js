const state = {
  meta: null,
  resumeText: "",
  jobsPage: 1,
  accessCode: localStorage.getItem("rail_access_code") || "",
  apiKey: localStorage.getItem("rail_api_key") || "",
  baseUrl: localStorage.getItem("rail_base_url") || "",
};

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function getAuthPayload() {
  return {
    access_code: state.accessCode,
    api_key: state.apiKey,
    base_url: state.baseUrl,
  };
}

// Tabs
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
  });
});

// Modals
function bindModal(openBtnId, modalId, closeBtnId) {
  const modal = document.getElementById(modalId);
  if (openBtnId) {
    document.getElementById(openBtnId).addEventListener("click", () => {
      modal.hidden = false;
    });
  }
  document.getElementById(closeBtnId).addEventListener("click", () => {
    modal.hidden = true;
  });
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

// Load saved auth values into inputs
document.getElementById("accessCodeInput").value = state.accessCode;
document.getElementById("userApiKeyInput").value = state.apiKey;
document.getElementById("userBaseUrlInput").value = state.baseUrl;

document.getElementById("saveAuthBtn").addEventListener("click", () => {
  state.accessCode = document.getElementById("accessCodeInput").value.trim();
  state.apiKey = document.getElementById("userApiKeyInput").value.trim();
  state.baseUrl = document.getElementById("userBaseUrlInput").value.trim();
  localStorage.setItem("rail_access_code", state.accessCode);
  localStorage.setItem("rail_api_key", state.apiKey);
  localStorage.setItem("rail_base_url", state.baseUrl);
  document.getElementById("authModal").hidden = true;
  alert("已保存在当前浏览器本地，接下来可直接点击「AI 深度解读与规划」或提问。");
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
});

// Meta & Stats
async function loadMeta() {
  const res = await fetch("/api/meta");
  const data = await res.json();
  state.meta = data;

  document.getElementById("headerJobCount").textContent = `在库真实岗位 ${data.total_jobs} 条`;

  // Populate major datalist
  const dl = document.getElementById("majorOptions");
  dl.innerHTML = (data.common_majors || []).map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");

  // Populate category filter
  const catSel = document.getElementById("filterCategory");
  const currentCat = catSel.value;
  catSel.innerHTML =
    `<option value="全部">全部岗位类别</option>` +
    Object.keys(data.categories || {})
      .map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)} (${data.categories[c]})</option>`)
      .join("");
  if (currentCat) catSel.value = currentCat;

  // Render glossary
  const gList = document.getElementById("glossaryList");
  gList.innerHTML = Object.entries(data.glossary || {})
    .map(
      ([term, info]) => `
      <div class="glossary-item">
        <strong>${escapeHtml(term)}</strong> <span class="badge">${escapeHtml(info.category)}</span>
        <p>${escapeHtml(info.meaning)}</p>
      </div>`
    )
    .join("");

  // Render stats cards
  const rczpCount = (data.sources && data.sources["中国铁路人才招聘网"]) || 0;
  const igCount = (data.sources && data.sources["国聘网"]) || 0;
  const bureauNum = Object.keys(data.bureaus || {}).length;
  document.getElementById("statsCards").innerHTML = `
    <div class="stat-card"><div class="stat-value">${data.total_jobs}</div><div class="stat-label">累计真实结构化岗位</div></div>
    <div class="stat-card"><div class="stat-value">${rczpCount}</div><div class="stat-label">中国铁路人才招聘网</div></div>
    <div class="stat-card"><div class="stat-value">${igCount}</div><div class="stat-label">国聘网（中车/中铁/铁建）</div></div>
    <div class="stat-card"><div class="stat-value">${bureauNum}</div><div class="stat-label">覆盖路局与铁路集团数</div></div>
  `;

  // Render category chart
  const maxCat = Math.max(1, ...Object.values(data.categories || { a: 1 }));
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

  // Render sync logs
  const logs = data.sync_logs || [];
  document.getElementById("syncLogList").innerHTML = logs.length
    ? logs
        .map(
          (l) => `
          <div class="sync-log-item">
            <div><strong>${escapeHtml(l.finished_at || l.started_at)}</strong> · <span class="badge">${escapeHtml(l.trigger_type)}</span> · <span class="badge badge-green">${escapeHtml(l.status)}</span></div>
            <div style="margin-top:4px;color:#55667a">${escapeHtml(l.message)}</div>
          </div>`
        )
        .join("")
    : `<div class="sync-log-item">暂无同步日志记录。</div>`;
}

// Resume PDF Upload
document.getElementById("resumeFileInput").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const statusEl = document.getElementById("uploadStatusText");
  statusEl.textContent = "正在内存中解析 PDF 简历...";

  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await fetch("/api/parse-resume", { method: "POST", body: fd });
    const data = await res.json();
    if (!data.ok) {
      statusEl.textContent = data.message || "解析失败";
      return;
    }
    state.resumeText = data.text || "";
    statusEl.textContent = data.message;
    const ext = data.extracted || {};
    if (ext.major) document.getElementById("majorInput").value = ext.major;
    if (ext.education) document.getElementById("eduSelect").value = ext.education;
    if (ext.english) document.getElementById("englishSelect").value = ext.english;
    const skillsBox = document.getElementById("skillsInput");
    if (!skillsBox.value.trim()) {
      skillsBox.value = (data.text || "").slice(0, 260);
    }
  } catch (err) {
    statusEl.textContent = "上传解析出错：" + err;
  }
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

async function runRecommend(useAi) {
  const summaryEl = document.getElementById("recommendSummaryBody");
  const badgeEl = document.getElementById("recommendModeBadge");
  const listEl = document.getElementById("recommendList");

  badgeEl.textContent = useAi ? "AI 深度分析中..." : "匹配计算中...";
  summaryEl.textContent = useAi
    ? "正在调用铁路推荐 Agent 结合真实岗位库生成可解释推荐报告..."
    : "正在执行多维度量化匹配...";

  const payload = {
    profile: collectProfile(),
    top_k: 8,
    use_ai: useAi,
    ...getAuthPayload(),
  };

  try {
    const res = await fetch("/api/recommend", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();

    const modeMap = {
      server_key: "DeepSeek AI 深度解读",
      user_key: "个人 Key · AI 深度解读",
      rule_only: "规则引擎多维量化匹配",
      rule_fallback: "规则引擎解读（未开启 AI）",
    };
    badgeEl.textContent = modeMap[data.ai_mode] || "已完成";

    let summaryText = data.summary || "";
    if (data.auth_notice) {
      summaryText = `【提示】${data.auth_notice}\n\n` + summaryText;
    }
    summaryEl.textContent = summaryText;

    const recs = data.recommendations || [];
    if (!recs.length) {
      listEl.innerHTML = `<div class="card">当前筛选条件下暂无匹配岗位，请放宽岗位方向或意向地区后重试。</div>`;
      return;
    }

    listEl.innerHTML = recs
      .map((item) => {
        const j = item.job;
        const reasonsHtml = (item.reasons || []).map((r) => `<li>${escapeHtml(r)}</li>`).join("");
        const warnsHtml = (item.warnings || []).map((w) => `<li>${escapeHtml(w)}</li>`).join("");
        const natTags = (j.work_nature || []).map((t) => `<span class="meta-tag">${escapeHtml(t)}</span>`).join("");
        return `
          <article class="rec-card">
            <div class="rec-top">
              <div>
                <h3 class="rec-title">${escapeHtml(j.job_title)}</h3>
                <div class="rec-company">${escapeHtml(j.company)} · ${escapeHtml(j.category)}</div>
              </div>
              <div class="score-box">
                <div class="score-num">${item.score}</div>
                <div class="score-label">综合匹配分</div>
              </div>
            </div>
            <div class="meta-tags">
              <span class="meta-tag">来源：${escapeHtml(j.source)}</span>
              <span class="meta-tag">学历：${escapeHtml(j.education)}</span>
              <span class="meta-tag">招录：${escapeHtml(j.headcount)}</span>
              <span class="meta-tag">地区/站段：${escapeHtml((j.location || "").slice(0, 32))}</span>
              ${natTags}
            </div>
            ${reasonsHtml ? `<ul class="reason-list">${reasonsHtml}</ul>` : ""}
            ${warnsHtml ? `<ul class="warn-list">${warnsHtml}</ul>` : ""}
            <div class="rec-footer">
              <span>发布/更新：${escapeHtml(j.publish_date)}</span>
              <div>
                <button class="link-btn" type="button" onclick='openJobDetail(${JSON.stringify(j).replace(/'/g, "&#39;")})'>查看完整要求</button>
                &nbsp;·&nbsp;
                <a class="link-btn" href="${escapeHtml(j.source_url)}" target="_blank" rel="noopener">官方原文 ↗</a>
                ${j.attachment_url ? `&nbsp;·&nbsp;<a class="link-btn" href="${escapeHtml(j.attachment_url)}" target="_blank" rel="noopener">官方附表PDF ↗</a>` : ""}
              </div>
            </div>
          </article>`;
      })
      .join("");
  } catch (err) {
    summaryEl.textContent = "匹配请求失败：" + err;
  }
}

document.getElementById("profileForm").addEventListener("submit", (e) => {
  e.preventDefault();
  runRecommend(false);
});

document.getElementById("btnAiRecommend").addEventListener("click", () => {
  if (!state.accessCode && !state.apiKey) {
    document.getElementById("authModal").hidden = false;
    return;
  }
  runRecommend(true);
});

// Job Detail Modal
window.openJobDetail = function (job) {
  document.getElementById("modalJobTitle").textContent = `${job.company} · ${job.job_title}`;
  document.getElementById("modalJobBody").innerHTML = `
    <div class="meta-tags">
      <span class="badge">${escapeHtml(job.source)}</span>
      <span class="badge">${escapeHtml(job.category)}</span>
      <span class="badge badge-amber">招录：${escapeHtml(job.headcount)}</span>
      <span class="badge badge-green">学历：${escapeHtml(job.education)}</span>
    </div>
    <p><strong>公告标题：</strong>${escapeHtml(job.notice_title)}</p>
    <p><strong>外语要求：</strong>${escapeHtml(job.language_req || "详见公告")}</p>
    <p><strong>工作地点/站段：</strong>${escapeHtml(job.location)}</p>
    <p><strong>专业要求：</strong>${escapeHtml(job.major_req)}</p>
    <p><strong>岗位摘要：</strong>${escapeHtml(job.description)}</p>
    <p><strong>采集时间：</strong>${escapeHtml(job.fetched_at)}</p>
    <div class="form-actions">
      <a class="btn btn-primary btn-sm" href="${escapeHtml(job.source_url)}" target="_blank" rel="noopener">打开官方原文链接</a>
      ${job.attachment_url ? `<a class="btn btn-accent btn-sm" href="${escapeHtml(job.attachment_url)}" target="_blank" rel="noopener">下载官方附表 PDF</a>` : ""}
    </div>
  `;
  document.getElementById("jobDetailModal").hidden = false;
};

// Jobs Explorer
async function loadJobs(page = 1) {
  state.jobsPage = page;
  const params = new URLSearchParams({
    q: document.getElementById("jobSearchInput").value.trim(),
    source: document.getElementById("filterSource").value,
    category: document.getElementById("filterCategory").value,
    education: document.getElementById("filterEducation").value,
    page: String(page),
    page_size: "12",
  });
  const res = await fetch("/api/jobs?" + params.toString());
  const data = await res.json();

  document.getElementById("jobsCountLabel").textContent = `命中 ${data.total} 条真实岗位（第 ${data.page} / ${data.total_pages} 页）`;
  const grid = document.getElementById("jobsGrid");
  if (!data.items.length) {
    grid.innerHTML = `<div class="card">未检索到符合条件的岗位。</div>`;
  } else {
    grid.innerHTML = data.items
      .map(
        (j) => `
        <article class="job-card">
          <div>
            <div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start;">
              <h3>${escapeHtml(j.job_title)}</h3>
              <span class="badge">${escapeHtml(j.source === "中国铁路人才招聘网" ? "国铁官方" : "国聘网")}</span>
            </div>
            <div class="rec-company">${escapeHtml(j.company)}</div>
            <div class="meta-tags">
              <span class="meta-tag">${escapeHtml(j.category)}</span>
              <span class="meta-tag">${escapeHtml(j.education)}</span>
              <span class="meta-tag">${escapeHtml(j.headcount)}</span>
            </div>
            <p class="job-snippet">地点：${escapeHtml((j.location || "").slice(0, 56))}</p>
            <p class="job-snippet">专业：${escapeHtml((j.major_req || "").slice(0, 72))}</p>
          </div>
          <div class="rec-footer">
            <span>${escapeHtml(j.publish_date)}</span>
            <div>
              <button class="link-btn" type="button" onclick='openJobDetail(${JSON.stringify(j).replace(/'/g, "&#39;")})'>详情</button>
              &nbsp;·&nbsp;
              <a class="link-btn" href="${escapeHtml(j.source_url)}" target="_blank" rel="noopener">官网 ↗</a>
            </div>
          </div>
        </article>`
      )
      .join("");
  }

  const pag = document.getElementById("jobsPagination");
  pag.innerHTML = `
    <button class="btn btn-outline btn-sm" type="button" ${data.page <= 1 ? "disabled" : ""} id="prevPageBtn">上一页</button>
    <span class="hint">${data.page} / ${data.total_pages}</span>
    <button class="btn btn-outline btn-sm" type="button" ${data.page >= data.total_pages ? "disabled" : ""} id="nextPageBtn">下一页</button>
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
["filterSource", "filterCategory", "filterEducation"].forEach((id) => {
  document.getElementById(id).addEventListener("change", () => loadJobs(1));
});
document.querySelectorAll(".quick-tags .chip").forEach((c) => {
  c.addEventListener("click", () => {
    document.getElementById("jobSearchInput").value = c.dataset.q;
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
        .map(
          (s) =>
            `<div>• <a class="link-btn" href="${escapeHtml(s.source_url)}" target="_blank" rel="noopener">${escapeHtml(s.company)} - ${escapeHtml(s.job_title)}</a>（${escapeHtml(s.education)} / ${escapeHtml(s.headcount)}）</div>`
        )
        .join("") +
      `</div>`;
  }
  div.innerHTML = `<div class="chat-bubble">${escapeHtml(text)}${srcHtml}</div>`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

async function sendQuestion(q) {
  if (!q.trim()) return;
  appendChatMessage("user", q);
  const btn = document.getElementById("qaSubmitBtn");
  btn.disabled = true;
  btn.textContent = "检索中...";
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question: q,
        use_ai: Boolean(state.accessCode || state.apiKey),
        ...getAuthPayload(),
      }),
    });
    const data = await res.json();
    let ans = data.answer || "暂无回答";
    if (data.auth_notice) {
      ans = `【提示】${data.auth_notice}\n\n` + ans;
    }
    appendChatMessage("bot", ans, data.sources || []);
  } catch (err) {
    appendChatMessage("bot", "请求失败：" + err);
  } finally {
    btn.disabled = false;
    btn.textContent = "提问";
  }
}

document.getElementById("qaForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = document.getElementById("qaInput");
  const q = input.value.trim();
  input.value = "";
  sendQuestion(q);
});

document.querySelectorAll(".qa-sample").forEach((btn) => {
  btn.addEventListener("click", () => sendQuestion(btn.textContent));
});

// Manual sync trigger
document.getElementById("triggerSyncBtn").addEventListener("click", async () => {
  if (!state.accessCode) {
    document.getElementById("authModal").hidden = false;
    return;
  }
  const res = await fetch("/api/sync/trigger", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ access_code: state.accessCode }),
  });
  const data = await res.json();
  alert(data.message || "已提交同步请求");
  setTimeout(() => {
    loadMeta();
    loadJobs(1);
  }, 5000);
});

// Init
(async function init() {
  await loadMeta();
  await loadJobs(1);
  await runRecommend(false);
})();
