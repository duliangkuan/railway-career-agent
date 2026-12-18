// Qoder Sites Domestic Edge Function Backend (100% self-contained, zero external npm dependencies)
import {
  COMMON_MAJORS,
  JOBS_DATA,
  ORG_TYPES,
  RAILWAY_BUREAUS,
  RAILWAY_GLOSSARY,
  SNAPSHOT_UPDATED_AT,
  SYNC_LOGS,
} from "./jobs_data.ts";
import { createCloudAgentsClient } from "./cloud-agents.mjs";
import { readSSE } from "./sse.mjs";

const DEFAULT_BASE_URL = "https://api.deepseek.com";
const DEFAULT_MODEL = "deepseek-chat";
const QODER_CLOUD_ORIGIN = "https://gateway.qoder.com.cn";
const DEFAULT_ACCESS_CODE = "stdu2026";
const DAILY_AI_LIMIT = 30;

// In-memory rate limit & cached QCA resource binding per isolate
const dailyUsage = new Map<string, { day: string; count: number }>();
let cachedQcaBinding: { agentId: string; agentVersion: number; envId: string } | null = null;
let qcaInitPromise: Promise<{ agentId: string; agentVersion: number; envId: string }> | null = null;

function jsonResp(payload: unknown, status = 200): Response {
  return Response.json(payload, {
    status,
    headers: { "Cache-Control": "no-store" },
  });
}

function getServerKey(): string {
  try {
    return (Deno.env.get("DEEPSEEK_API_KEY") || "").trim().replace(/^["']|["']$/g, "");
  } catch {
    return "";
  }
}

function getQoderPat(): string {
  try {
    return (Deno.env.get("QODER_PAT") || "").trim();
  } catch {
    return "";
  }
}

async function ensureQcaResources(cloud: any): Promise<{ agentId: string; agentVersion: number; envId: string }> {
  if (cachedQcaBinding) return cachedQcaBinding;
  if (qcaInitPromise) return await qcaInitPromise;

  qcaInitPromise = (async () => {
    const envMeta = { app: "railway-career-agent", role: "qa-env-v1" };
    const agentMeta = { app: "railway-career-agent", role: "qa-agent-v1" };

    // 1. Reuse or create Cloud Environment
    const envs = await cloud.findResources("environments", envMeta, 5);
    let envId = envs?.[0]?.id || "";
    if (!envId) {
      const createdEnv = await cloud.request("/api/v1/cloud/environments", {
        method: "POST",
        body: {
          name: "Railway Career QA Env",
          config: { type: "cloud" },
          metadata: envMeta,
        },
      });
      envId = createdEnv.id;
    }

    // 2. Reuse or create pure-QA Agent (no sandbox tools needed -> fastest response)
    const agents = await cloud.findResources("agents", agentMeta, 5);
    let agentId = agents?.[0]?.id || "";
    let agentVersion = Number(agents?.[0]?.version || 1);
    if (!agentId) {
      const modelsResp = await cloud.request("/api/v1/cloud/models");
      const modelsList = Array.isArray(modelsResp?.data) ? modelsResp.data : [];
      const chosen = modelsList.find((m: any) => m && m.id && m.enabled !== false) || modelsList[0];
      if (!chosen?.id) throw new Error("未找到可用的云端模型");

      const createdAgent = await cloud.request("/api/v1/cloud/agents", {
        method: "POST",
        idempotencyKey: "railway-career-agent-qa-v1",
        body: {
          name: "铁轨智荐·铁路就业参谋",
          model: chosen.id,
          system:
            "你是石家庄铁道大学「铁轨智荐」铁路行业就业智能参谋。请仅依据提问中附带的【铁路术语词典】与【最新真实在招岗位证据】直接用简洁清晰的中文 Markdown（可配合表格与分点加粗）作答，绝不调用外部工具，绝不编造不存在的公告或薪资。",
          tools: [],
          metadata: agentMeta,
        },
      });
      agentId = createdAgent.id;
      agentVersion = Number(createdAgent.version || 1);
    }

    const binding = { agentId, agentVersion, envId };
    cachedQcaBinding = binding;
    return binding;
  })();

  try {
    return await qcaInitPromise;
  } finally {
    qcaInitPromise = null;
  }
}

function extractAgentTextFromEvents(events: any[]): string {
  const parts: string[] = [];
  for (const ev of events) {
    if (!ev || typeof ev !== "object") continue;
    const target = ev.type === "agent.message" ? ev : ev.event?.type === "agent.message" ? ev.event : null;
    if (target && Array.isArray(target.content)) {
      const txt = target.content
        .filter((b: any) => b && (b.type === "text" || typeof b.text === "string"))
        .map((b: any) => String(b.text || ""))
        .join("");
      if (txt.trim()) parts.push(txt.trim());
    }
  }
  return parts.join("\n\n").trim();
}

async function callQoderCloudAgent(systemPrompt: string, userPrompt: string): Promise<string> {
  const cloud = createCloudAgentsClient({ origin: QODER_CLOUD_ORIGIN, timeoutMs: 18000 });
  const binding = await ensureQcaResources(cloud);

  const sess = await cloud.request("/api/v1/cloud/sessions", {
    method: "POST",
    body: {
      agent: { type: "agent", id: binding.agentId, version: binding.agentVersion },
      environment_id: binding.envId,
      title: "铁路就业在线咨询",
    },
  });
  const sessionId = String(sess?.id || "");
  if (!sessionId.startsWith("sess_")) {
    throw new Error("云端会话初始化异常");
  }

  const fullPrompt = `${systemPrompt}\n\n${userPrompt}`;
  const lifetime = new AbortController();
  const timer = setTimeout(() => lifetime.abort(), 38000);

  let streamHandle: { body: ReadableStream; close: () => void } | null = null;
  const deltaChunks: string[] = [];
  const bufferedMessages: string[] = [];

  try {
    streamHandle = await cloud.openStream(sessionId, { signal: lifetime.signal });

    // Dispatch user prompt once stream is connected
    await cloud.request(`/api/v1/cloud/sessions/${sessionId}/events`, {
      method: "POST",
      body: {
        events: [{ type: "user.message", content: [{ type: "text", text: fullPrompt.slice(0, 3900) }] }],
      },
    });

    for await (const frame of readSSE(streamHandle.body, { signal: lifetime.signal })) {
      let ev: any;
      try {
        ev = JSON.parse(frame.data);
      } catch {
        continue;
      }
      const evType = String(ev?.type || frame.event || "");

      if (evType === "event_delta" || ev?.delta?.type === "content_delta") {
        const piece = ev?.delta?.content?.text;
        if (typeof piece === "string" && piece) deltaChunks.push(piece);
      } else if (evType === "agent.message" || ev?.event?.type === "agent.message") {
        const msgTxt = extractAgentTextFromEvents([ev]);
        if (msgTxt) bufferedMessages.push(msgTxt);
      }

      const statusVal = String(ev?.status || ev?.state || "");
      const isIdle =
        evType.includes("idle") ||
        evType === "turn.completed" ||
        evType === "session.idle" ||
        statusVal === "idle" ||
        statusVal === "completed";
      const isFailed = evType.includes("error") || evType.includes("failed") || statusVal === "failed";

      if (isIdle && (bufferedMessages.length > 0 || deltaChunks.length > 0)) {
        break;
      }
      if (isFailed) {
        break;
      }
    }
  } catch {
    // Fall back to history query below if stream closes early
  } finally {
    clearTimeout(timer);
    streamHandle?.close();
  }

  if (bufferedMessages.length > 0) {
    return bufferedMessages.join("\n\n").trim();
  }
  if (deltaChunks.length > 0) {
    return deltaChunks.join("").trim();
  }

  // Reconcile from history endpoint
  const hist = await cloud.request(`/api/v1/cloud/sessions/${sessionId}/events?order=asc&limit=50`);
  const histText = extractAgentTextFromEvents(Array.isArray(hist?.data) ? hist.data : []);
  if (histText) return histText;

  throw new Error("云端模型暂未返回文本");
}

function expandGlossary(query: string): string[] {
  const q = (query || "").trim();
  const extra: string[] = [];
  for (const [term, info] of Object.entries(RAILWAY_GLOSSARY)) {
    const aliases = (info.aliases || "").split(",").map((s) => s.trim()).filter(Boolean);
    if (q.includes(term) || aliases.some((a) => q.includes(a))) {
      extra.push(term, ...aliases.slice(0, 3));
    }
  }
  return Array.from(new Set(extra));
}

// Bi-gram + keyword tokenizer for fast Chinese/English hybrid retrieval without external native modules
function tokenize(text: string): string[] {
  const s = String(text || "").toLowerCase();
  const tokens: string[] = [];
  // Extract known railway domain terms & majors first
  for (const m of COMMON_MAJORS) {
    if (s.includes(m.toLowerCase())) tokens.push(m.toLowerCase());
  }
  for (const term of Object.keys(RAILWAY_GLOSSARY)) {
    if (s.includes(term.toLowerCase())) tokens.push(term.toLowerCase());
  }
  // Extract alphanumeric words and Chinese bigrams
  const words = s.match(/[a-z0-9+#.-]{2,}|[\u4e00-\u9fa5]{2,}/g) || [];
  for (const w of words) {
    if (/^[\u4e00-\u9fa5]+$/.test(w)) {
      if (w.length <= 4) tokens.push(w);
      for (let i = 0; i < w.length - 1; i++) {
        tokens.push(w.slice(i, i + 2));
      }
    } else {
      tokens.push(w);
    }
  }
  return tokens;
}

function getActiveJobs(): any[] {
  const today = new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);
  return JOBS_DATA.filter((j) => {
    const dl = String(j?.deadline || "").trim().slice(0, 10);
    if (dl.length === 10 && /^\d{4}-\d{2}-\d{2}$/.test(dl) && dl < today) {
      return false;
    }
    return true;
  });
}

function searchJobs(query: string, topK = 20): Array<{ job: any; score: number }> {
  const activePool = getActiveJobs();
  const q = (query || "").trim();
  if (!q) return activePool.slice(0, topK).map((job) => ({ job, score: 0 }));

  const expanded = expandGlossary(q);
  const qTokens = Array.from(new Set(tokenize(`${q} ${expanded.join(" ")}`)));
  if (!qTokens.length) return activePool.slice(0, topK).map((job) => ({ job, score: 0 }));

  const qLower = q.toLowerCase();
  const scored: Array<{ job: any; score: number }> = [];

  for (const job of activePool) {
    const titleComp = `${job.job_title || ""} ${job.company || ""} ${job.org_type || ""} ${job.bureau_group || ""}`.toLowerCase();
    const fullBlob = `${titleComp} ${job.category || ""} ${job.education || ""} ${job.location || ""} ${job.major_req || ""} ${job.description || ""}`.toLowerCase();
    let hits = 0;
    let titleHits = 0;
    for (const tk of qTokens) {
      if (titleComp.includes(tk)) titleHits += 2;
      if (fullBlob.includes(tk)) hits += 1;
    }
    const exactBonus = titleComp.includes(qLower) ? 0.45 : fullBlob.includes(qLower) ? 0.2 : 0;
    const score = (hits / Math.max(1, qTokens.length)) * 0.65 + (titleHits / Math.max(1, qTokens.length * 2)) * 0.35 + exactBonus;
    if (score > 0.04) {
      scored.push({ job, score: Number(score.toFixed(4)) });
    }
  }

  scored.sort((a, b) => b.score - a.score);
  return scored.slice(0, topK);
}

function scoreProfileAgainstJob(profile: any, job: any) {
  const p = profile && typeof profile === "object" ? profile : {};
  const major = String(p.major || "").trim();
  const education = String(p.education || "本科").trim() || "本科";
  const english = String(p.english || "四级").trim() || "四级";
  const targetRegion = String(p.target_region || "不限").trim() || "不限";
  const targetSector = String(p.target_sector || "不限").trim() || "不限";
  const acceptShift = p.accept_shift !== false;
  const acceptOutdoor = p.accept_outdoor !== false;
  const skillsText = `${p.skills || ""} ${p.resume_text || ""}`.trim();

  const reasons: string[] = [];
  const warnings: string[] = [];

  // 1. 专业匹配 (40)
  let majorScore = 12;
  const majorReqText = `${job.major_req || ""} ${(job.majors_list || []).join(" ")}`;
  if (major) {
    if (majorReqText.includes(major)) {
      majorScore = 40;
      reasons.push(`专业高度对口：岗位要求明确包含「${major}」`);
    } else {
      const groups = [
        ["车辆工程", "机械工程", "机械设计制造及其自动化", "机械电子工程", "能源与动力工程", "智能制造工程", "材料"],
        ["电气工程", "自动化", "轨道交通信号", "轨道交通电气", "电子信息", "通信工程", "测控"],
        ["土木工程", "道路桥梁", "铁道工程", "城市地下空间", "测绘", "勘查", "地质", "水利", "工程力学", "安全工程"],
        ["交通运输", "交通工程", "物流", "供应链"],
        ["计算机", "软件工程", "人工智能", "数据科学", "网络工程", "信息安全", "信息管理", "数学"],
        ["法学", "会计", "财务管理", "金融", "经济", "国际经济与贸易", "工商管理", "工程管理", "工程造价"],
        ["英语", "汉语言文学", "建筑学", "城乡规划", "视觉传达", "环境设计", "工业设计"],
      ];
      let matched = false;
      for (const grp of groups) {
        if (grp.some((g) => major.includes(g)) && grp.some((g) => majorReqText.includes(g))) {
          majorScore = 31;
          matched = true;
          reasons.push(`相近工科大类匹配：岗位面向与「${major}」同大类专业`);
          break;
        }
      }
      if (!matched) {
        if (majorReqText.includes("不限") || majorReqText.includes("相近") || majorReqText.includes("详见")) {
          majorScore = 22;
          reasons.push("专业门槛较宽泛，需以官方附表具体专业目录为准");
        } else {
          majorScore = 8;
          warnings.push(`专业要求中未直接出现「${major}」，投递前请核对官方附表`);
        }
      }
    }
  }

  // 2. 学历与外语 (20)
  const eduReq = String(job.education || "");
  const eduRank: Record<string, number> = { "大专": 1, "专科": 1, "本科": 2, "硕士": 3, "研究生": 3, "博士": 4 };
  const userRank = eduRank[education] || 2;
  let eduScore = 16;
  if (eduReq.includes("博士") && userRank < 4) {
    eduScore = 4;
    warnings.push(`学历要求为「${eduReq}」，当前画像为${education}`);
  } else if ((eduReq.includes("硕士") || eduReq.includes("研究生")) && !eduReq.includes("本科") && userRank < 3) {
    eduScore = 6;
    warnings.push(`岗位优先/限定「${eduReq}」，本科生竞争力或资格受限`);
  } else if ((eduReq.includes("大专") || eduReq.includes("专科")) && !eduReq.includes("本科") && userRank >= 2) {
    eduScore = 10;
    warnings.push("该公告主要面向专科/大专学历批次，本科生建议优先关注本科及以上批次");
  } else {
    eduScore = 20;
    reasons.push(`学历符合要求（岗位：${eduReq || "本科及以上"}）`);
  }

  const langReq = String(job.language_req || "");
  if (langReq.includes("六级") && !english.includes("六级") && !english.includes("雅思")) {
    eduScore = Math.max(4, eduScore - 5);
    warnings.push(`外语要求「${langReq}」，需核对个人外语证书`);
  }

  // 3. 地区/路局与单位类型 (20)
  let locScore = 16;
  const jobLoc = `${job.bureau_group || ""} ${job.region || ""} ${job.location || ""} ${job.company || ""}`;
  if (targetRegion && targetRegion !== "不限") {
    if (jobLoc.includes(targetRegion)) {
      locScore = 20;
      reasons.push(`地域/路局契合：匹配意向「${targetRegion}」`);
    } else {
      locScore = 7;
    }
  }
  const jobOt = String(job.org_type || "").trim() || (job.source === "中国铁路人才招聘网" ? "国铁铁路局" : "央国企");
  const normSector = targetSector === "中车/中铁等央企" ? "央国企" : targetSector;
  if (normSector && normSector !== "不限") {
    if (jobOt === normSector) {
      locScore = Math.min(20, locScore + 2);
      reasons.push(`单位性质契合：属于意向「${jobOt}」`);
    } else {
      locScore = Math.max(4, locScore - 8);
    }
  }

  // 4. 工作性质 (10)
  let natureScore = 10;
  const workNature: string[] = Array.isArray(job.work_nature) ? job.work_nature : [];
  if (!acceptShift && workNature.includes("可能倒班")) {
    natureScore -= 6;
    warnings.push("该岗位涉及轮班/值乘，与你不接受倒班的偏好存在冲突");
  }
  if (!acceptOutdoor && workNature.includes("含外勤作业")) {
    natureScore -= 5;
    warnings.push("该岗位包含现场/外勤作业，需提前评估工作环境");
  }
  if (natureScore >= 9 && workNature.length) {
    reasons.push(`工作性质匹配：${workNature.slice(0, 2).join(" / ")}`);
  }

  // 5. 技能补充 (10)
  let skillScore = 5;
  if (skillsText) {
    const jobBlob = `${job.job_title || ""} ${job.category || ""} ${job.major_req || ""} ${job.description || ""}`.toLowerCase();
    const kws = Array.from(new Set(skillsText.toLowerCase().match(/[a-z0-9+#.-]{2,}|[\u4e00-\u9fa5]{2,4}/g) || []));
    const hits = kws.filter((w) => jobBlob.includes(w));
    if (hits.length) {
      skillScore = Math.min(10, 5 + hits.length);
      reasons.push(`个人技能/经历命中关键词：${hits.slice(0, 4).join("、")}`);
    }
  }

  const cleanNature = Math.max(0, natureScore);
  const total = Math.max(0, Math.min(100, majorScore + eduScore + locScore + cleanNature + skillScore));
  return {
    score: total,
    breakdown: {
      major: majorScore,
      education: eduScore,
      location: locScore,
      work_nature: cleanNature,
      skills: skillScore,
    },
    reasons,
    warnings,
  };
}

function buildRuleSummary(profile: any, topItems: any[], totalCount: number): string {
  const major = profile?.major || "相关专业";
  const edu = profile?.education || "本科";
  const lines = [`基于你的画像（**${major}** / **${edu}**），系统已完成全库 **${totalCount}** 条有效在招岗位量化匹配，排名前 ${topItems.length} 的高契合岗位如下：`];
  topItems.slice(0, 3).forEach((item, idx) => {
    const j = item.job;
    const r = (item.reasons || []).slice(0, 2).join("；") || "专业与学历条件匹配";
    lines.push(`${idx + 1}. **${j.company} · ${j.job_title}**（匹配度 **${item.score} 分**）：${r}。`);
  });
  return lines.join("\n");
}

function buildRuleQa(glossaryHits: any[], jobHits: Array<{ job: any; score: number }>): string {
  const parts: string[] = [];
  if (glossaryHits.length) {
    parts.push("### 相关铁路术语解释");
    for (const g of glossaryHits) {
      parts.push(`- **${g.term}**（${g.category}）：${g.meaning}`);
    }
  }
  if (jobHits.length) {
    parts.push("### 岗位知识库检索到的相关真实在招岗位");
    parts.push("| 招聘单位 | 岗位名称 | 学历要求 | 招录人数 | 来源 |");
    parts.push("|---|---|---|---|---|");
    for (const { job: j } of jobHits.slice(0, 5)) {
      parts.push(`| ${j.company} | **${j.job_title}** | ${j.education} | ${j.headcount} | ${j.source} |`);
    }
  }
  if (!parts.length) {
    parts.push("暂未在当前岗位库中直接命中该关键词，建议换用具体专业名（如车辆工程、土木工程）或站段术语（如动车组、机务段、中车）提问。");
  }
  return parts.join("\n");
}

async function callDeepSeek(
  apiKey: string,
  baseUrl: string,
  systemPrompt: string,
  userPrompt: string,
): Promise<string> {
  const cleanBase = (baseUrl || DEFAULT_BASE_URL).trim().replace(/\/+$/, "");
  if (!cleanBase.startsWith("https://")) {
    throw new Error("API Base URL 必须使用 HTTPS 协议");
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 24000);
  try {
    const resp = await fetch(`${cleanBase}/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${apiKey}`,
      },
      body: JSON.stringify({
        model: DEFAULT_MODEL,
        messages: [
          { role: "system", content: systemPrompt },
          { role: "user", content: userPrompt },
        ],
        temperature: 0.3,
        max_tokens: 700,
      }),
      redirect: "error",
      signal: controller.signal,
    });
    if (!resp.ok) {
      throw new Error(`上游模型接口返回 HTTP ${resp.status}`);
    }
    const data = await resp.json();
    return String(data?.choices?.[0]?.message?.content || "").trim();
  } finally {
    clearTimeout(timer);
  }
}

function consumeDailyQuota(req: Request): boolean {
  const ip = (req.headers.get("x-forwarded-for") || req.headers.get("x-real-ip") || "visitor").split(",")[0].trim();
  const today = new Date().toISOString().slice(0, 10);
  const rec = dailyUsage.get(ip);
  const used = rec && rec.day === today ? rec.count : 0;
  if (used >= DAILY_AI_LIMIT) return false;
  dailyUsage.set(ip, { day: today, count: used + 1 });
  if (dailyUsage.size > 2048) {
    const firstKey = dailyUsage.keys().next().value;
    if (firstKey) dailyUsage.delete(firstKey);
  }
  return true;
}

// Pure in-memory PDF text extractor (supports uncompressed & FlateDecode PDF streams without disk writes)
async function extractPdfTextInMemory(bytes: Uint8Array): Promise<string> {
  const header = new TextDecoder("latin1").decode(bytes.subarray(0, 16));
  if (!header.trimStart().startsWith("%PDF-")) {
    throw new Error("文件内容不是合法的 PDF 文档");
  }
  const latin = new TextDecoder("latin1").decode(bytes);
  const utf8Pieces: string[] = [];

  const extractStringsFromContent = (content: string) => {
    // Literal strings (...)
    const litMatches = content.match(/\((?:\\.|[^\\()])*\)/g) || [];
    for (const m of litMatches) {
      const inner = m.slice(1, -1).replace(/\\([()\\])/g, "$1");
      if (inner.length >= 2) utf8Pieces.push(inner);
    }
    // UTF-16BE hex strings <FEFF...>
    const hexMatches = content.match(/<[0-9A-Fa-f\s]{4,}>/g) || [];
    for (const hm of hexMatches) {
      const hex = hm.slice(1, -1).replace(/\s+/g, "");
      if (hex.toUpperCase().startsWith("FEFF") && hex.length % 4 === 0) {
        let out = "";
        for (let i = 4; i < hex.length; i += 4) {
          const code = parseInt(hex.slice(i, i + 4), 16);
          if (!Number.isNaN(code) && code >= 0x20) out += String.fromCharCode(code);
        }
        if (out) utf8Pieces.push(out);
      }
    }
  };

  // Decompress FlateDecode streams using Web standard DecompressionStream
  const streamRe = /stream\r?\n([\s\S]*?)\r?\nendstream/g;
  let match: RegExpExecArray | null;
  let count = 0;
  while ((match = streamRe.exec(latin)) !== null && count < 45) {
    count++;
    const rawStr = match[1];
    const buf = new Uint8Array(rawStr.length);
    for (let i = 0; i < rawStr.length; i++) buf[i] = rawStr.charCodeAt(i) & 0xff;

    let decoded = "";
    for (const fmt of ["deflate", "deflate-raw"] as const) {
      try {
        const ds = new DecompressionStream(fmt);
        const writer = ds.writable.getWriter();
        writer.write(buf).catch(() => {});
        writer.close().catch(() => {});
        const outBuf = await new Response(ds.readable).arrayBuffer();
        decoded = new TextDecoder("latin1").decode(outBuf);
        if (decoded) break;
      } catch {
        // try next
      }
    }
    extractStringsFromContent(decoded || rawStr);
  }

  return utf8Pieces.join(" ").replace(/\s+/g, " ").trim();
}

export async function handler(request: Request): Promise<Response> {
  const url = new URL(request.url);
  const action = (url.searchParams.get("action") || "").trim();
  const serverKey = getServerKey();
  const qoderPat = getQoderPat();
  const serverAiConfigured = Boolean(serverKey);
  const activeJobs = getActiveJobs();

  // 1. Health
  if (action === "health" || (!action && request.method === "GET")) {
    return jsonResp({
      ok: true,
      status: "healthy",
      runtime: "qoder-sites-cn-edge",
      total_jobs: activeJobs.length,
      data_updated_at: SNAPSHOT_UPDATED_AT,
      serverless: true,
      server_ai_configured: serverAiConfigured,
      public_ai_enabled: serverAiConfigured,
      passcode_enabled: true,
      daily_ai_limit_per_ip: DAILY_AI_LIMIT,
      time: new Date().toISOString().replace("T", " ").slice(0, 19),
    });
  }

  // 2. Meta
  if (action === "meta" && request.method === "GET") {
    const sources: Record<string, number> = {};
    const orgTypes: Record<string, number> = {};
    const categories: Record<string, number> = {};
    const bureaus: Record<string, number> = {};
    const regions: Record<string, number> = {};
    const educations: Record<string, number> = {};

    for (const j of activeJobs) {
      sources[j.source || "未知"] = (sources[j.source || "未知"] || 0) + 1;
      orgTypes[j.org_type || "央国企"] = (orgTypes[j.org_type || "央国企"] || 0) + 1;
      categories[j.category || "其他"] = (categories[j.category || "其他"] || 0) + 1;
      bureaus[j.bureau_group || "其他"] = (bureaus[j.bureau_group || "其他"] || 0) + 1;
      regions[j.region || "全国"] = (regions[j.region || "全国"] || 0) + 1;
      educations[j.education || "详见公告"] = (educations[j.education || "详见公告"] || 0) + 1;
    }

    const sortObj = (o: Record<string, number>) =>
      Object.fromEntries(Object.entries(o).sort((a, b) => b[1] - a[1]));

    return jsonResp({
      ok: true,
      total_jobs: activeJobs.length,
      data_updated_at: SNAPSHOT_UPDATED_AT,
      sources: sortObj(sources),
      org_types: sortObj(orgTypes),
      org_type_list: ORG_TYPES,
      categories: sortObj(categories),
      bureaus: sortObj(bureaus),
      regions: sortObj(regions),
      educations: sortObj(educations),
      common_majors: COMMON_MAJORS,
      railway_bureaus: Object.keys(RAILWAY_BUREAUS),
      glossary: RAILWAY_GLOSSARY,
      last_sync: SYNC_LOGS[0] || null,
      sync_logs: SYNC_LOGS,
      sync_running: false,
      serverless: true,
      server_ai_configured: serverAiConfigured,
      public_ai_enabled: serverAiConfigured,
      passcode_enabled: true,
    });
  }

  // 3. Jobs list & search
  if (action === "jobs" && request.method === "GET") {
    const q = (url.searchParams.get("q") || "").trim();
    const source = (url.searchParams.get("source") || "").trim();
    const orgType = (url.searchParams.get("org_type") || "").trim();
    const category = (url.searchParams.get("category") || "").trim();
    const region = (url.searchParams.get("region") || "").trim();
    const education = (url.searchParams.get("education") || "").trim();
    const page = Math.max(1, parseInt(url.searchParams.get("page") || "1", 10) || 1);
    const pageSize = Math.min(50, Math.max(1, parseInt(url.searchParams.get("page_size") || "12", 10) || 12));

    const candidates = q ? searchJobs(q, activeJobs.length).map((x) => x.job) : activeJobs;
    const filtered = candidates.filter((j) => {
      if (source && source !== "全部" && j.source !== source) return false;
      if (orgType && orgType !== "全部" && j.org_type !== orgType) return false;
      if (category && category !== "全部" && j.category !== category) return false;
      if (region && region !== "全部") {
        const blob = `${j.region || ""} ${j.bureau_group || ""} ${j.location || ""} ${j.company || ""}`;
        if (!blob.includes(region)) return false;
      }
      if (education && education !== "全部") {
        const edu = String(j.education || "");
        if (education === "大专" || education === "专科") {
          if (!edu.includes("大专") && !edu.includes("专科")) return false;
        } else if (education === "硕士") {
          if (!edu.includes("硕士") && !edu.includes("研究生")) return false;
        } else if (!edu.includes(education)) {
          return false;
        }
      }
      return true;
    });

    const total = filtered.length;
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const items = filtered.slice((page - 1) * pageSize, page * pageSize);

    return jsonResp({
      ok: true,
      total,
      page,
      page_size: pageSize,
      total_pages: totalPages,
      items,
    });
  }

  // 4. Parse PDF Resume in memory
  if (action === "parse-resume" && request.method === "POST") {
    try {
      const form = await request.formData();
      const file = form.get("file");
      if (!(file instanceof File)) {
        return jsonResp({ ok: false, message: "未检测到上传文件。" }, 400);
      }
      if (!file.name.toLowerCase().endsWith(".pdf")) {
        return jsonResp({ ok: false, message: "仅支持上传 .pdf 格式的文字版简历。" }, 400);
      }
      if (file.size > 5 * 1024 * 1024) {
        return jsonResp({ ok: false, message: "上传文件超过 5MB 大小限制。" }, 413);
      }
      const bytes = new Uint8Array(await file.arrayBuffer());
      const text = await extractPdfTextInMemory(bytes);
      if (text.length < 15) {
        return jsonResp({
          ok: false,
          message: "未能从该 PDF 中提取出文字（可能为图片扫描件或特殊字体编码），请直接在下方技能栏粘贴简历摘要或勾选画像。",
          text: "",
          extracted: {},
          persisted: false,
        });
      }
      const extracted: Record<string, string> = {};
      for (const m of COMMON_MAJORS) {
        if (text.includes(m)) {
          extracted.major = m;
          break;
        }
      }
      if (/博士|PhD/i.test(text)) extracted.education = "博士";
      else if (/硕士|研究生|Master/i.test(text)) extracted.education = "硕士";
      else if (/本科|学士|石家庄铁道大学/i.test(text)) extracted.education = "本科";
      else if (/大专|专科/.test(text)) extracted.education = "大专";

      if (/CET-?6|六级/i.test(text)) extracted.english = "六级";
      else if (/CET-?4|四级/i.test(text)) extracted.english = "四级";

      return jsonResp({
        ok: true,
        message: `已在国内云函数内存中解析 PDF 文本（提取 ${text.length} 字符），简历未落盘保存。`,
        text: text.slice(0, 3000),
        extracted,
        persisted: false,
      });
    } catch (e) {
      return jsonResp({ ok: false, message: `PDF 解析失败：${e instanceof Error ? e.message : "格式不支持"}` }, 400);
    }
  }

  // Parse JSON body for remaining POST actions
  if (request.method !== "POST") {
    return jsonResp({ ok: false, message: "不支持的请求方法或未知路由。" }, 404);
  }

  let body: any = {};
  try {
    body = await request.json();
  } catch {
    return jsonResp({ ok: false, message: "请求体必须为合法的 JSON 对象。" }, 400);
  }

  const userKey = String(body.api_key || "").trim();
  const userBase = String(body.base_url || "").trim();
  const accessCode = String(body.access_code || "").trim();

  // 5. Auth Verify
  if (action === "auth-verify") {
    if (userKey) {
      return jsonResp({
        ok: true,
        mode: "user_key",
        server_ai_configured: serverAiConfigured,
        message: "个人 API Key 已保存，AI 深度解读与问答将通过国内节点直连调用。",
      });
    }
    if (accessCode === DEFAULT_ACCESS_CODE) {
      return jsonResp({
        ok: true,
        mode: "passcode",
        server_ai_configured: serverAiConfigured,
        message: serverAiConfigured
          ? "体验口令校验通过，已启用服务端 DeepSeek AI。"
          : "口令校验通过（提示：站点后台尚未填入 DEEPSEEK_API_KEY Secret，也可直接填个人 API Key 即刻使用）。",
      });
    }
    return jsonResp({ ok: false, message: "体验口令不正确，或可直接填写个人 DeepSeek API Key。" }, 403);
  }

  // 6. Sync Trigger
  if (action === "sync-trigger") {
    return jsonResp({
      ok: false,
      serverless: true,
      message: "当前为 Qoder Sites 国内云端环境，岗位快照每 24 小时自动同步；本地运行可一键实时触发爬虫。",
    });
  }

  // Resolve active AI provider for AI actions ("user_key" | "deepseek_server" | "qoder_cloud" | "rule_only")
  const resolveActiveProvider = (): { provider: string; key: string; base: string; mode: string; notice: string } => {
    if (userKey) return { provider: "deepseek", key: userKey, base: userBase || DEFAULT_BASE_URL, mode: "user_key", notice: "" };
    if (accessCode && accessCode !== DEFAULT_ACCESS_CODE) {
      return { provider: "none", key: "", base: "", mode: "rule_only", notice: "体验口令不正确，已回退为本地知识库规则结果。" };
    }
    if (serverKey) {
      if (!consumeDailyQuota(request)) {
        return { provider: "none", key: "", base: "", mode: "rule_only", notice: `今日免费 AI 额度已达上限（${DAILY_AI_LIMIT} 次），可右上角填入个人 API Key 继续使用。` };
      }
      return { provider: "deepseek", key: serverKey, base: DEFAULT_BASE_URL, mode: "server_key", notice: "" };
    }
    if (qoderPat) {
      if (!consumeDailyQuota(request)) {
        return { provider: "none", key: "", base: "", mode: "rule_only", notice: `今日免费 AI 额度已达上限（${DAILY_AI_LIMIT} 次），可右上角填入个人 API Key 继续使用。` };
      }
      return { provider: "qoder", key: "", base: "", mode: "server_key", notice: "" };
    }
    return {
      provider: "none",
      key: "",
      base: "",
      mode: "rule_only",
      notice: "提示：当前展示知识库规则检索结果；在右上角「AI 口令 / Key」填入 DeepSeek API Key 即可开启大模型深度回答。",
    };
  };

  const invokeResolvedAi = async (resolved: { provider: string; key: string; base: string }, sysPrompt: string, usrPrompt: string): Promise<string> => {
    if (resolved.provider === "deepseek") {
      return await callDeepSeek(resolved.key, resolved.base, sysPrompt, usrPrompt);
    }
    if (resolved.provider === "qoder") {
      return await callQoderCloudAgent(sysPrompt, usrPrompt);
    }
    throw new Error("未配置可用模型");
  };

  // 7. Recommend
  if (action === "recommend") {
    const profile = body.profile && typeof body.profile === "object" ? body.profile : body;
    const useAi = Boolean(body.use_ai);
    const topK = Math.min(20, Math.max(1, Number(body.top_k) || 8));
    const targetCat = String(profile.target_category || "不限").trim();

    const query = [profile.major, profile.education, profile.target_region, profile.skills]
      .filter((x) => x && x !== "不限")
      .join(" ");
    const rMap = new Map<string, number>();
    if (query) {
      for (const { job, score } of searchJobs(query, 60)) {
        rMap.set(job.id, score);
      }
    }

    const ranked = [];
    for (const job of activeJobs) {
      if (targetCat && targetCat !== "不限" && job.category !== targetCat) continue;
      const ev = scoreProfileAgainstJob(profile, job);
      const bonus = Math.min(8, (rMap.get(job.id) || 0) * 10);
      const finalScore = Math.min(100, Math.round(ev.score * 0.92 + bonus));
      ranked.push({
        job,
        score: finalScore,
        breakdown: ev.breakdown,
        reasons: ev.reasons,
        warnings: ev.warnings,
      });
    }
    ranked.sort((a, b) => b.score - a.score);
    const topItems = ranked.slice(0, topK);

    let summary = buildRuleSummary(profile, topItems.slice(0, 5), activeJobs.length);
    let aiMode = "rule_only";
    let authNotice = "";

    if (useAi && topItems.length) {
      const resolved = resolveActiveProvider();
      authNotice = resolved.notice;
      if (resolved.provider !== "none") {
        const evidence = topItems.slice(0, 5).map((it, i) => {
          const j = it.job;
          return `[${i + 1}] 单位：${j.company} | 岗位：${j.job_title} | 类别：${j.category} | 招录：${j.headcount} | 学历：${j.education} | 地点：${String(j.location || "").slice(0, 100)} | 专业：${String(j.major_req || "").slice(0, 160)} | 匹配分：${it.score}`;
        }).join("\n");
        const prompt =
          `请严格基于以下真实在招铁路行业岗位证据，为该同学（专业：${profile.major || "未填"}，学历：${profile.education || "本科"}，外语：${profile.english || "四级"}，意向：${profile.target_region || "不限"}）用 Markdown 输出 3 点简洁建议（1. 最优先冲刺的 2-3 个岗位及理由；2. 倒班/站段/专业核对等现实注意事项；3. 近 30 天网申与体检准备），严禁编造库外岗位：\n\n${evidence}`;
        try {
          summary = await invokeResolvedAi(
            resolved,
            "你是严谨务实的铁路行业就业推荐 Agent，只依据给定真实岗位证据作答。",
            prompt,
          );
          aiMode = resolved.mode;
        } catch (e) {
          const msg = e instanceof Error ? e.message : "";
          if (!msg.includes("ai_access_denied")) {
            authNotice = `AI 深度解读调用异常（${msg || "超时"}），已自动展示规则量化解读。`;
          }
          aiMode = "rule_fallback";
        }
      }
    }

    return jsonResp({
      ok: true,
      protected: false,
      total_evaluated: ranked.length,
      recommendations: topItems,
      summary,
      ai_mode: aiMode,
      auth_notice: authNotice,
    });
  }

  // 8. Chat RAG Q&A
  if (action === "chat") {
    const question = String(body.question || "").trim();
    if (!question) {
      return jsonResp({ ok: false, message: "请输入提问内容。" }, 400);
    }
    const useAi = body.use_ai !== false;

    const glossaryHits = [];
    for (const [term, info] of Object.entries(RAILWAY_GLOSSARY)) {
      const aliases = (info.aliases || "").split(",").map((s) => s.trim()).filter(Boolean);
      if (question.includes(term) || aliases.some((a) => question.includes(a))) {
        glossaryHits.push({ term, meaning: info.meaning, category: info.category });
      }
    }

    const jobHits = searchJobs(question, 5);
    const sources = jobHits.map(({ job: j, score }) => ({
      id: j.id,
      company: j.company,
      job_title: j.job_title,
      education: j.education,
      headcount: j.headcount,
      source: j.source,
      source_url: j.source_url,
      score,
    }));

    let answer = buildRuleQa(glossaryHits, jobHits);
    let aiMode = "rule_only";
    let authNotice = "";

    if (useAi) {
      const resolved = resolveActiveProvider();
      authNotice = resolved.notice;
      if (resolved.provider !== "none") {
        const ctxLines: string[] = [];
        if (glossaryHits.length) {
          ctxLines.push("【铁路术语词典】");
          for (const g of glossaryHits) ctxLines.push(`- ${g.term}（${g.category}）：${g.meaning}`);
        }
        if (jobHits.length) {
          ctxLines.push("【最新真实在招岗位证据】");
          for (const { job: j } of jobHits) {
            ctxLines.push(`- ${j.company} · ${j.job_title}（学历：${j.education}，外语：${j.language_req}，招录：${j.headcount}，地点：${String(j.location || "").slice(0, 100)}，专业：${String(j.major_req || "").slice(0, 160)}）`);
          }
        }
        const prompt =
          `请结合下方【铁路术语词典】与【最新真实在招岗位证据】，用清晰的 Markdown（可配合简短表格或分点加粗）回答同学的铁路就业问题。不编造不存在的公告或薪资。\n\n${ctxLines.join("\n")}\n\n【同学提问】${question}`;
        try {
          answer = await invokeResolvedAi(
            resolved,
            "你是石家庄铁道大学铁路行业就业智能问答助手，回答严格基于检索到的真实证据。",
            prompt,
          );
          aiMode = resolved.mode;
        } catch (e) {
          const msg = e instanceof Error ? e.message : "";
          if (!msg.includes("ai_access_denied")) {
            authNotice = `AI 问答调用异常（${msg || "超时"}），已回退展示知识库检索结果。`;
          }
          aiMode = "rule_fallback";
        }
      }
    }

    return jsonResp({
      ok: true,
      protected: false,
      answer,
      glossary_hits: glossaryHits,
      sources,
      ai_mode: aiMode,
      auth_notice: authNotice,
    });
  }

  return jsonResp({ ok: false, message: `未知的接口动作: ${action}` }, 404);
}
