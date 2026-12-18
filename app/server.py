"""
Flask 后端主应用（RESTful API + 24小时定时自动刷新调度 + 体验口令限流保护）。
同时兼容本地常驻运行（带 APScheduler 每 24 小时自动刷新）与无状态公网部署（如 Vercel）。
"""
import os
import threading
import time
from collections import defaultdict
from datetime import datetime
from typing import Dict

from flask import Flask, jsonify, render_template, request

from app.agent_core import RailwayCareerAgent
from app.database import load_all_jobs, load_sync_logs
from app.resume_parser import parse_pdf_resume_bytes
from crawler.taxonomy import COMMON_MAJORS, RAILWAY_BUREAUS, RAILWAY_GLOSSARY

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_local_env() -> None:
    """加载项目根目录 .env（不覆盖已有系统环境变量），并确保密钥不硬编码。"""
    env_path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


_load_local_env()

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 限制 PDF 简历上传不超过 5MB

ACCESS_CODE = os.environ.get("ACCESS_CODE", "stdu2026").strip()
IS_SERVERLESS = bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))

# 全局知识库缓存与同步锁
_jobs_cache = load_all_jobs()
_agent = RailwayCareerAgent(_jobs_cache)
_sync_lock = threading.Lock()
_sync_running = False

# 单 IP 每日 AI 调用频控（防刷服务端额度）
_ip_daily_hits: Dict[str, Dict[str, int]] = defaultdict(dict)
DAILY_AI_LIMIT_PER_IP = int(os.environ.get("DAILY_AI_LIMIT_PER_IP", "30"))


def _check_ai_permission(data: Dict) -> tuple[bool, str, str, str]:
    """
    校验 AI 深度调用权限：
    1. 若访客自带 api_key，直接放行；
    2. 否则核验体验口令 ACCESS_CODE 与单 IP 每日频控；
    返回 (allowed, user_api_key, user_base_url, error_msg)
    """
    user_key = (data.get("api_key") or "").strip()
    user_base = (data.get("base_url") or "").strip()
    if user_key:
        return True, user_key, user_base, ""

    code = (data.get("access_code") or "").strip()
    if not code:
        return False, "", "", "未输入体验口令（默认未消耗 AI 额度，已为你展示基于知识库的规则匹配结果）。"
    if code != ACCESS_CODE:
        return False, "", "", "体验口令不正确，请核对口令或填入个人 DeepSeek API Key。"

    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "local").split(",")[0].strip()
    today = datetime.now().strftime("%Y-%m-%d")
    used = _ip_daily_hits[ip].get(today, 0)
    if used >= DAILY_AI_LIMIT_PER_IP:
        return False, "", "", f"今日体验口令 AI 额度已达上限（{DAILY_AI_LIMIT_PER_IP}次），可填入个人 API Key 继续无限使用。"
    _ip_daily_hits[ip][today] = used + 1
    return True, "", "", ""


def _reload_cache() -> int:
    global _jobs_cache
    _jobs_cache = load_all_jobs()
    _agent.reload(_jobs_cache)
    return len(_jobs_cache)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health")
def health():
    return jsonify(
        {
            "ok": True,
            "total_jobs": len(_jobs_cache),
            "serverless": IS_SERVERLESS,
            "server_ai_configured": bool(os.environ.get("DEEPSEEK_API_KEY", "").strip()),
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    )


@app.route("/api/meta")
def get_meta():
    """返回系统统计概览、路局分布、类别分布、术语词典与同步状态。"""
    source_counts: Dict[str, int] = defaultdict(int)
    category_counts: Dict[str, int] = defaultdict(int)
    bureau_counts: Dict[str, int] = defaultdict(int)
    region_counts: Dict[str, int] = defaultdict(int)

    for j in _jobs_cache:
        source_counts[j.get("source", "未知")] += 1
        category_counts[j.get("category", "其他")] += 1
        bureau_counts[j.get("bureau_group", "其他")] += 1
        region_counts[j.get("region", "全国")] += 1

    logs = load_sync_logs(8)
    last_sync = logs[0] if logs else None

    return jsonify(
        {
            "total_jobs": len(_jobs_cache),
            "sources": dict(source_counts),
            "categories": dict(sorted(category_counts.items(), key=lambda x: x[1], reverse=True)),
            "bureaus": dict(sorted(bureau_counts.items(), key=lambda x: x[1], reverse=True)),
            "regions": dict(sorted(region_counts.items(), key=lambda x: x[1], reverse=True)),
            "common_majors": COMMON_MAJORS,
            "railway_bureaus": list(RAILWAY_BUREAUS.keys()),
            "glossary": RAILWAY_GLOSSARY,
            "last_sync": last_sync,
            "sync_logs": logs,
            "sync_running": _sync_running,
            "serverless": IS_SERVERLESS,
            "server_ai_configured": bool(os.environ.get("DEEPSEEK_API_KEY", "").strip()),
        }
    )


@app.route("/api/jobs")
def list_jobs():
    """岗位库浏览、关键词检索与多维筛选。"""
    q = (request.args.get("q") or "").strip()
    source = (request.args.get("source") or "").strip()
    category = (request.args.get("category") or "").strip()
    region = (request.args.get("region") or "").strip()
    education = (request.args.get("education") or "").strip()
    page = max(1, int(request.args.get("page", 1)))
    page_size = min(50, max(6, int(request.args.get("page_size", 12))))

    if q:
        candidates = [j for j, _ in _agent.retriever.search(q, top_k=len(_jobs_cache))]
    else:
        candidates = list(_jobs_cache)

    filtered = []
    for j in candidates:
        if source and source != "全部" and j.get("source") != source:
            continue
        if category and category != "全部" and j.get("category") != category:
            continue
        if region and region != "全部" and region not in (j.get("region", "") + j.get("bureau_group", "") + j.get("location", "")):
            continue
        if education and education != "全部" and education not in (j.get("education") or ""):
            continue
        filtered.append(j)

    total = len(filtered)
    start = (page - 1) * page_size
    items = filtered[start : start + page_size]

    return jsonify(
        {
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": max(1, (total + page_size - 1) // page_size),
            "items": items,
        }
    )


@app.route("/api/parse-resume", methods=["POST"])
def parse_resume():
    """内存级解析上传的 PDF 简历，不落盘，符合隐私合规原则。"""
    if "file" not in request.files:
        return jsonify({"ok": False, "message": "未检测到上传文件"}), 400
    f = request.files["file"]
    if not f.filename or not f.filename.lower().endswith(".pdf"):
        return jsonify({"ok": False, "message": "仅支持文字版 PDF 简历文件"}), 400
    try:
        raw_bytes = f.read()
        result = parse_pdf_resume_bytes(raw_bytes)
        return jsonify(result)
    except Exception as e:
        return jsonify({"ok": False, "message": f"PDF 解析失败：{e}"}), 400


@app.route("/api/recommend", methods=["POST"])
def recommend():
    """智能匹配与可解释推荐接口。"""
    data = request.get_json(silent=True) or {}
    profile = data.get("profile") or data
    use_ai = bool(data.get("use_ai", False))
    top_k = min(15, max(3, int(data.get("top_k", 8))))

    user_key, user_base, auth_notice = "", "", ""
    if use_ai:
        allowed, user_key, user_base, err = _check_ai_permission(data)
        if not allowed:
            use_ai = False
            auth_notice = err

    res = _agent.recommend(
        profile=profile,
        top_k=top_k,
        use_ai=use_ai,
        user_api_key=user_key,
        user_base_url=user_base,
    )
    if auth_notice:
        res["auth_notice"] = auth_notice
    return jsonify(res)


@app.route("/api/chat", methods=["POST"])
def chat():
    """铁路行业就业 RAG 问答接口。"""
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    use_ai = bool(data.get("use_ai", True))

    user_key, user_base, auth_notice = "", "", ""
    if use_ai:
        allowed, user_key, user_base, err = _check_ai_permission(data)
        if not allowed:
            use_ai = False
            auth_notice = err

    res = _agent.answer_question(
        question=question,
        use_ai=use_ai,
        user_api_key=user_key,
        user_base_url=user_base,
    )
    if auth_notice:
        res["auth_notice"] = auth_notice
    return jsonify(res)


@app.route("/api/sync/trigger", methods=["POST"])
def trigger_sync():
    """手动触发实时数据刷新（本地/服务器模式下生效，公网 Serverless 由 GitHub Actions 每 24h 自动同步）。"""
    global _sync_running
    data = request.get_json(silent=True) or {}
    code = (data.get("access_code") or "").strip()
    if code != ACCESS_CODE:
        return jsonify({"ok": False, "message": "需要输入正确的体验/管理口令才能触发实时数据刷新。"}), 403

    if IS_SERVERLESS:
        return jsonify(
            {
                "ok": False,
                "message": "当前为公网无状态部署环境，数据由 GitHub Actions 每 24 小时自动抓取并更新快照；本地运行 Flask 时支持一键实时触发爬虫。",
            }
        ), 200

    if _sync_running:
        return jsonify({"ok": True, "message": "后台数据刷新任务正在运行中，请稍候查看同步日志。"})

    def _bg_sync():
        global _sync_running
        with _sync_lock:
            _sync_running = True
            try:
                from crawler.sync_runner import run_sync

                run_sync(trigger_type="manual_web", rczp_max_notices=18, iguopin_pages=2)
                _reload_cache()
            finally:
                _sync_running = False

    threading.Thread(target=_bg_sync, daemon=True).start()
    return jsonify({"ok": True, "message": "已启动双源实时采集任务（中国铁路人才招聘网 + 国聘网），预计 20-40 秒后自动刷新岗位库。"})


def start_scheduler() -> None:
    """本地/常驻服务器运行时启动 APScheduler 每 24 小时自动增量刷新。"""
    if IS_SERVERLESS:
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler

        scheduler = BackgroundScheduler(daemon=True)

        def _scheduled_job():
            global _sync_running
            if _sync_running:
                return
            with _sync_lock:
                _sync_running = True
                try:
                    from crawler.sync_runner import run_sync

                    run_sync(trigger_type="scheduled_24h", rczp_max_notices=20, iguopin_pages=2)
                    _reload_cache()
                finally:
                    _sync_running = False

        scheduler.add_job(_scheduled_job, "interval", hours=24, id="daily_railway_sync", replace_existing=True)
        scheduler.start()
        print("[scheduler] APScheduler started: auto-sync every 24 hours.")
    except Exception as e:
        print(f"[scheduler] Failed to start APScheduler: {e}")
