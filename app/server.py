"""
Flask 后端主应用（RESTful API + 24小时定时自动刷新调度 + 体验口令与多级限流保护）。
同时兼容本地常驻运行（带 APScheduler 每 24 小时自动刷新）与无状态公网部署（如 Vercel）。
"""
from collections import OrderedDict, defaultdict, deque
from datetime import datetime
import hmac
import io
import ipaddress
import math
import os
import threading
import time
from typing import IO, Any, Dict, List, Optional, Tuple

from flask import Flask, Request, g, jsonify, render_template, request

from app.agent_core import (
    RailwayCareerAgent,
    validate_base_url,
    validate_model_name,
)
from app.database import load_all_jobs, load_snapshot_metadata, load_sync_logs
from app.resume_parser import InvalidPdfError, parse_pdf_resume_bytes
from crawler.taxonomy import COMMON_MAJORS, ORG_TYPES, RAILWAY_BUREAUS, RAILWAY_GLOSSARY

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


def _env_int(name: str, default: int, min_val: int, max_val: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return max(min_val, min(max_val, val))


_load_local_env()

class InMemoryRequest(Request):
    """确保所有 multipart 上传流（最大 5MB）严格保留在内存 BytesIO 中，绝不落盘到临时文件。"""

    def _get_file_stream(
        self,
        total_content_length: Optional[int],
        content_type: Optional[str],
        filename: Optional[str] = None,
        content_length: Optional[int] = None,
    ) -> IO[bytes]:
        return io.BytesIO()


app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)
app.request_class = InMemoryRequest
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 限制 PDF 简历上传不超过 5MB

ACCESS_CODE = os.environ.get("ACCESS_CODE", "stdu2026").strip()
PASSCODE_ENABLED = bool(ACCESS_CODE)
PUBLIC_AI_ENABLED = os.environ.get("PUBLIC_AI_ENABLED", "1").strip() == "1"
IS_SERVERLESS = bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))
DAILY_AI_LIMIT_PER_IP = _env_int("DAILY_AI_LIMIT_PER_IP", 30, 1, 10000)

# 全局知识库缓存与并发锁
_cache_lock = threading.Lock()
_jobs_cache: List[Dict[str, Any]] = load_all_jobs()
_agent: RailwayCareerAgent = RailwayCareerAgent(_jobs_cache)
_sync_lock = threading.Lock()
_sync_running = False


class _InputValidationError(ValueError):
    def __init__(self, message: str, code: str = "INVALID_INPUT"):
        super().__init__(message)
        self.code = code
        self.message = message


class BoundedRateLimiter:
    """线程安全、内存有界的滑动/固定窗口与单日配额限流器（兼容 Serverless 与本地模式）。"""

    MAX_TRACKED_IPS = 4096
    TIERS: Dict[str, Tuple[int, int]] = {
        "public_read": (120, 60),
        "compute": (30, 60),
        "ai_burst": (12, 60),
        "auth_and_sync": (10, 60),
    }

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: "OrderedDict[Tuple[str, str], deque]" = OrderedDict()
        self._daily: "OrderedDict[str, Tuple[str, int]]" = OrderedDict()

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._daily.clear()

    def _prune_buckets(self, now: float) -> None:
        stale_keys = []
        for k, ts_deque in self._buckets.items():
            tier = k[0]
            window_sec = self.TIERS.get(tier, (60, 60))[1]
            while ts_deque and now - ts_deque[0] >= window_sec:
                ts_deque.popleft()
            if not ts_deque:
                stale_keys.append(k)
        for k in stale_keys:
            self._buckets.pop(k, None)
        while len(self._buckets) > self.MAX_TRACKED_IPS:
            self._buckets.popitem(last=False)

    def _prune_daily(self, today: str) -> None:
        stale_ips = [ip for ip, (day, _) in self._daily.items() if day != today]
        for ip in stale_ips:
            self._daily.pop(ip, None)
        while len(self._daily) > self.MAX_TRACKED_IPS:
            self._daily.popitem(last=False)

    def check_tier(self, tier: str, ip: str) -> Tuple[bool, int, int, int, int]:
        """基于滑动时间窗的限流检查，返回 (allowed, limit, remaining, reset_epoch, retry_after_sec)。"""
        limit, window_sec = self.TIERS[tier]
        now = time.time()
        key = (tier, ip)

        with self._lock:
            if len(self._buckets) >= self.MAX_TRACKED_IPS:
                self._prune_buckets(now)
            ts_deque = self._buckets.get(key)
            if ts_deque is None:
                ts_deque = deque()
                self._buckets[key] = ts_deque
            while ts_deque and now - ts_deque[0] >= window_sec:
                ts_deque.popleft()

            if len(ts_deque) >= limit:
                self._buckets.move_to_end(key, last=True)
                oldest = ts_deque[0]
                retry_after = max(1, int(math.ceil(oldest + window_sec - now)))
                reset_epoch = int(math.ceil(oldest + window_sec))
                return False, limit, 0, reset_epoch, retry_after

            ts_deque.append(now)
            self._buckets.move_to_end(key, last=True)
            if len(self._buckets) > self.MAX_TRACKED_IPS:
                self._buckets.popitem(last=False)
            remaining = max(0, limit - len(ts_deque))
            reset_epoch = int(math.ceil(ts_deque[0] + window_sec))
            return True, limit, remaining, reset_epoch, 0

    def check_and_consume_daily(self, ip: str, limit: int) -> Tuple[bool, int, int, int, int]:
        """校验并扣减口令单日 AI 配额。"""
        now_dt = datetime.now()
        today = now_dt.strftime("%Y-%m-%d")
        now_ts = int(time.time())
        seconds_elapsed = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
        retry_after = max(1, 86400 - seconds_elapsed)
        reset_epoch = now_ts + retry_after

        with self._lock:
            if len(self._daily) >= self.MAX_TRACKED_IPS:
                self._prune_daily(today)
            entry = self._daily.get(ip)
            used = entry[1] if (entry is not None and entry[0] == today) else 0
            if used >= limit:
                if ip in self._daily:
                    self._daily.move_to_end(ip, last=True)
                return False, limit, 0, reset_epoch, retry_after

            new_used = used + 1
            self._daily[ip] = (today, new_used)
            self._daily.move_to_end(ip, last=True)
            if len(self._daily) > self.MAX_TRACKED_IPS:
                self._daily.popitem(last=False)
            remaining = max(0, limit - new_used)
            return True, limit, remaining, reset_epoch, 0

    def get_daily_remaining(self, ip: str, limit: int) -> int:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            entry = self._daily.get(ip)
            used = entry[1] if (entry is not None and entry[0] == today) else 0
            return max(0, limit - used)


_rate_limiter = BoundedRateLimiter()


def _is_serverless() -> bool:
    return bool(IS_SERVERLESS or os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))


def _extract_valid_ip(header_value: Optional[str]) -> str:
    if not header_value:
        return ""
    for part in header_value.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        try:
            ipaddress.ip_address(candidate)
            return candidate
        except ValueError:
            continue
    return ""


def _get_client_ip() -> str:
    """
    代理感知客户端 IP 提取：
    - Serverless 环境（Vercel）：优先信任 X-Vercel-Forwarded-For / X-Real-IP / X-Forwarded-For 首个合法 IP；
    - 本地/直连环境（TRUST_PROXY != 1）：严格忽略客户端伪造的 X-Forwarded-For，仅使用 remote_addr。
    """
    if _is_serverless():
        for h in ("X-Vercel-Forwarded-For", "X-Real-IP", "X-Forwarded-For"):
            ip = _extract_valid_ip(request.headers.get(h))
            if ip:
                return ip
        return request.remote_addr or "local"

    if os.environ.get("TRUST_PROXY", "").strip() == "1":
        for h in ("X-Real-IP", "X-Forwarded-For"):
            ip = _extract_valid_ip(request.headers.get(h))
            if ip:
                return ip

    return request.remote_addr or "local"


def _set_rate_headers(limit: int, remaining: int, reset_epoch: int, retry_after: Optional[int] = None) -> None:
    headers = {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(remaining),
        "X-RateLimit-Reset": str(reset_epoch),
    }
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    g._rate_limit_headers = headers


def _enforce_tier(tier: str) -> Optional[Any]:
    ip = _get_client_ip()
    allowed, limit, remaining, reset_epoch, retry_after = _rate_limiter.check_tier(tier, ip)
    _set_rate_headers(limit, remaining, reset_epoch, retry_after if not allowed else None)
    if not allowed:
        return api_error(
            429,
            "RATE_LIMITED",
            f"请求过于频繁，请在 {retry_after} 秒后再试。",
        )
    return None


def api_error(
    status: int,
    code: str,
    message: str,
    extra: Optional[Dict[str, Any]] = None,
) -> Any:
    payload: Dict[str, Any] = {
        "ok": False,
        "message": message,
        "error": {
            "code": code,
            "message": message,
        },
    }
    if extra:
        payload.update(extra)
    resp = jsonify(payload)
    resp.status_code = status
    return resp


def _get_snapshot_state() -> Tuple[List[Dict[str, Any]], RailwayCareerAgent]:
    with _cache_lock:
        return _jobs_cache, _agent


def _reload_cache() -> int:
    global _jobs_cache, _agent
    new_jobs = load_all_jobs()
    new_agent = RailwayCareerAgent(new_jobs)
    with _cache_lock:
        _jobs_cache = new_jobs
        _agent = new_agent
    return len(new_jobs)


def _is_passcode_valid(code: str) -> bool:
    expected = (ACCESS_CODE or "").strip()
    if not PASSCODE_ENABLED or not expected or not code:
        return False
    return hmac.compare_digest(code, expected)


def _is_server_ai_configured() -> bool:
    return bool((os.environ.get("DEEPSEEK_API_KEY", "") or "").strip())


def _parse_json_object() -> Dict[str, Any]:
    raw = request.get_data(cache=True)
    if not raw or not raw.strip():
        raise _InputValidationError("请求体必须为非空 JSON 对象。", code="INVALID_JSON")
    parsed = request.get_json(silent=True)
    if not isinstance(parsed, dict):
        raise _InputValidationError("请求体必须为合法的 JSON 对象。", code="INVALID_JSON")
    return parsed


def _parse_strict_bool(val: Any, field_name: str, default: bool) -> bool:
    if val is None:
        return default
    if type(val) is bool:
        return val
    if isinstance(val, str):
        norm = val.strip().lower()
        if norm in {"true", "1"}:
            return True
        if norm in {"false", "0"}:
            return False
    raise _InputValidationError(f"参数 {field_name} 必须为布尔值。")


def _parse_strict_int(
    val: Any,
    field_name: str,
    default: int,
    min_val: int,
    clamp_max: Optional[int] = None,
    allow_empty_str: bool = False,
) -> int:
    if val is None:
        return default
    if allow_empty_str and isinstance(val, str) and not val.strip():
        return default
    if isinstance(val, bool) or isinstance(val, float):
        raise _InputValidationError(f"参数 {field_name} 必须为整数。")
    if isinstance(val, int):
        parsed = val
    elif isinstance(val, str):
        s = val.strip()
        if not s.lstrip("+-").isdigit() or (s[0] in "+-" and len(s) == 1):
            raise _InputValidationError(f"参数 {field_name} 必须为整数。")
        try:
            parsed = int(s)
        except ValueError as exc:
            raise _InputValidationError(f"参数 {field_name} 必须为整数。") from exc
    else:
        raise _InputValidationError(f"参数 {field_name} 必须为整数。")

    if parsed < min_val:
        raise _InputValidationError(f"参数 {field_name} 不能小于 {min_val}。")
    if clamp_max is not None and parsed > clamp_max:
        return clamp_max
    return parsed


def _parse_strict_str(
    val: Any,
    field_name: str,
    max_len: int,
    default: str = "",
    required: bool = False,
) -> str:
    if val is None:
        if required:
            raise _InputValidationError(f"缺少必填参数 {field_name}。")
        return default
    if not isinstance(val, str):
        raise _InputValidationError(f"参数 {field_name} 必须为字符串。")
    if len(val) > max_len:
        raise _InputValidationError(f"参数 {field_name} 长度不能超过 {max_len} 个字符。")
    cleaned = val.strip()
    if required and not cleaned:
        raise _InputValidationError(f"参数 {field_name} 不能为空。")
    return cleaned


def _validate_auth_fields(data: Dict[str, Any]) -> Tuple[str, str, str, str]:
    access_code = _parse_strict_str(data.get("access_code"), "access_code", 128)
    api_key = _parse_strict_str(data.get("api_key"), "api_key", 256)
    base_url = _parse_strict_str(data.get("base_url"), "base_url", 512)
    model = _parse_strict_str(data.get("model"), "model", 64)

    if base_url:
        ok_url, norm_url, err_url = validate_base_url(base_url)
        if not ok_url:
            raise _InputValidationError(err_url, code="INVALID_BASE_URL")
        base_url = norm_url

    if model:
        ok_model, norm_model, err_model = validate_model_name(model)
        if not ok_model:
            raise _InputValidationError(err_model, code="INVALID_INPUT")
        model = norm_model

    return access_code, api_key, base_url, model


def _validate_profile_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    if "profile" in data:
        raw_profile = data["profile"]
        if not isinstance(raw_profile, dict):
            raise _InputValidationError("参数 profile 必须为对象。")
    else:
        raw_profile = data

    short_fields = [
        ("major", 100, ""),
        ("education", 100, "本科"),
        ("english", 100, "四级"),
        ("target_region", 100, "不限"),
        ("target_sector", 100, "不限"),
        ("target_category", 100, "不限"),
    ]
    clean_profile: Dict[str, Any] = {}
    for fname, max_len, default_val in short_fields:
        clean_profile[fname] = _parse_strict_str(raw_profile.get(fname), f"profile.{fname}", max_len, default=default_val) or default_val

    clean_profile["skills"] = _parse_strict_str(raw_profile.get("skills"), "profile.skills", 1000, default="")
    clean_profile["resume_text"] = _parse_strict_str(raw_profile.get("resume_text"), "profile.resume_text", 5000, default="")
    if "accept_shift" in data:
        _parse_strict_bool(data.get("accept_shift"), "accept_shift", True)
    if "accept_outdoor" in data:
        _parse_strict_bool(data.get("accept_outdoor"), "accept_outdoor", True)
    shift_raw = raw_profile["accept_shift"] if "accept_shift" in raw_profile else data.get("accept_shift")
    outdoor_raw = raw_profile["accept_outdoor"] if "accept_outdoor" in raw_profile else data.get("accept_outdoor")
    clean_profile["accept_shift"] = _parse_strict_bool(shift_raw, "profile.accept_shift", True)
    clean_profile["accept_outdoor"] = _parse_strict_bool(outdoor_raw, "profile.accept_outdoor", True)
    return clean_profile


def _match_education_filter(filter_val: str, job_edu: str) -> bool:
    if not filter_val or filter_val == "全部":
        return True
    edu = job_edu or ""
    if filter_val in {"大专", "专科"}:
        return ("大专" in edu) or ("专科" in edu)
    if filter_val == "硕士":
        return ("硕士" in edu) or ("研究生" in edu)
    if filter_val == "本科":
        return "本科" in edu
    return filter_val in edu


def _allowed_cors_origin(origin: str) -> bool:
    o = (origin or "").strip().lower()
    if not o:
        return False
    if o == "https://rail.dufengyun.xyz":
        return True
    if o.startswith("https://") and o.endswith(".qoder.zone") and "/" not in o[8:]:
        return True
    return False


@app.before_request
def handle_cors_preflight():
    if request.method == "OPTIONS" and request.path.startswith("/api/"):
        origin = request.headers.get("Origin", "")
        if _allowed_cors_origin(origin):
            resp = app.make_response(("", 204))
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
            resp.headers["Access-Control-Max-Age"] = "600"
            return resp
    return None


@app.after_request
def apply_security_and_rate_headers(response):
    origin = request.headers.get("Origin", "")
    if request.path.startswith("/api/") and _allowed_cors_origin(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"

    rl_headers = getattr(g, "_rate_limit_headers", None)
    if isinstance(rl_headers, dict):
        for hk, hv in rl_headers.items():
            response.headers[hk] = hv
    return response


@app.errorhandler(400)
def handle_400(_err):
    return api_error(400, "BAD_REQUEST", "请求参数格式不正确。")


@app.errorhandler(404)
def handle_404(_err):
    if request.path.startswith("/api/"):
        return api_error(404, "NOT_FOUND", "请求的接口不存在。")
    return "Not Found", 404


@app.errorhandler(405)
def handle_405(_err):
    return api_error(405, "METHOD_NOT_ALLOWED", "当前接口不支持该请求方法。")


@app.errorhandler(413)
def handle_413(_err):
    return api_error(413, "PAYLOAD_TOO_LARGE", "上传内容超过 5MB 大小限制。")


@app.errorhandler(429)
def handle_429(_err):
    return api_error(429, "RATE_LIMITED", "请求过于频繁，请稍后再试。")


@app.errorhandler(Exception)
def handle_unexpected_error(err):
    app.logger.exception("Unhandled server exception: %s", type(err).__name__)
    return api_error(500, "INTERNAL_ERROR", "服务内部异常，请稍后重试。")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health")
def health():
    limited = _enforce_tier("public_read")
    if limited is not None:
        return limited

    jobs, _ = _get_snapshot_state()
    meta = load_snapshot_metadata()
    return jsonify(
        {
            "ok": True,
            "status": "healthy",
            "total_jobs": len(jobs),
            "data_updated_at": meta.get("updated_at") or "",
            "serverless": _is_serverless(),
            "server_ai_configured": _is_server_ai_configured(),
            "public_ai_enabled": bool(PUBLIC_AI_ENABLED and _is_server_ai_configured()),
            "passcode_enabled": bool(PASSCODE_ENABLED and ACCESS_CODE),
            "daily_ai_limit_per_ip": DAILY_AI_LIMIT_PER_IP,
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    )


@app.route("/api/meta")
def get_meta():
    """返回系统统计概览、路局分布、类别分布、术语词典与同步状态。"""
    limited = _enforce_tier("public_read")
    if limited is not None:
        return limited

    jobs, _ = _get_snapshot_state()
    source_counts: Dict[str, int] = defaultdict(int)
    org_type_counts: Dict[str, int] = defaultdict(int)
    category_counts: Dict[str, int] = defaultdict(int)
    bureau_counts: Dict[str, int] = defaultdict(int)
    region_counts: Dict[str, int] = defaultdict(int)
    education_counts: Dict[str, int] = defaultdict(int)

    for j in jobs:
        source_counts[j.get("source") or "未知"] += 1
        org_type_counts[j.get("org_type") or "央国企"] += 1
        category_counts[j.get("category") or "其他"] += 1
        bureau_counts[j.get("bureau_group") or "其他"] += 1
        region_counts[j.get("region") or "全国"] += 1
        education_counts[j.get("education") or "详见公告"] += 1

    logs = load_sync_logs(8)
    last_sync = logs[0] if logs else None
    meta = load_snapshot_metadata()
    updated_at = meta.get("updated_at") or (last_sync.get("finished_at") if last_sync else "") or ""

    with _sync_lock:
        sync_running_now = _sync_running

    return jsonify(
        {
            "ok": True,
            "total_jobs": len(jobs),
            "data_updated_at": updated_at,
            "sources": dict(sorted(source_counts.items(), key=lambda x: x[1], reverse=True)),
            "org_types": dict(sorted(org_type_counts.items(), key=lambda x: x[1], reverse=True)),
            "org_type_list": ORG_TYPES,
            "categories": dict(sorted(category_counts.items(), key=lambda x: x[1], reverse=True)),
            "bureaus": dict(sorted(bureau_counts.items(), key=lambda x: x[1], reverse=True)),
            "regions": dict(sorted(region_counts.items(), key=lambda x: x[1], reverse=True)),
            "educations": dict(sorted(education_counts.items(), key=lambda x: x[1], reverse=True)),
            "common_majors": COMMON_MAJORS,
            "railway_bureaus": list(RAILWAY_BUREAUS.keys()),
            "glossary": RAILWAY_GLOSSARY,
            "last_sync": last_sync,
            "sync_logs": logs,
            "sync_running": sync_running_now,
            "serverless": _is_serverless(),
            "server_ai_configured": _is_server_ai_configured(),
            "public_ai_enabled": bool(PUBLIC_AI_ENABLED and _is_server_ai_configured()),
            "passcode_enabled": bool(PASSCODE_ENABLED and ACCESS_CODE),
        }
    )


@app.route("/api/jobs")
def list_jobs():
    """岗位库浏览、关键词检索与多维筛选。"""
    limited = _enforce_tier("public_read")
    if limited is not None:
        return limited

    try:
        q = _parse_strict_str(request.args.get("q"), "q", 200)
        source = _parse_strict_str(request.args.get("source"), "source", 80)
        org_type = _parse_strict_str(request.args.get("org_type"), "org_type", 60)
        category = _parse_strict_str(request.args.get("category"), "category", 80)
        region = _parse_strict_str(request.args.get("region"), "region", 80)
        education = _parse_strict_str(request.args.get("education"), "education", 40)
        work_nature = _parse_strict_str(request.args.get("work_nature"), "work_nature", 40)
        page = _parse_strict_int(request.args.get("page"), "page", default=1, min_val=1, allow_empty_str=True)
        page_size = _parse_strict_int(
            request.args.get("page_size"), "page_size", default=12, min_val=1, clamp_max=50, allow_empty_str=True
        )
    except _InputValidationError as exc:
        return api_error(400, exc.code, exc.message)

    jobs, agent = _get_snapshot_state()
    if q:
        candidates = [j for j, _ in agent.retriever.search(q, top_k=len(jobs))]
    else:
        candidates = list(jobs)

    filtered = []
    for j in candidates:
        if source and source != "全部" and j.get("source") != source:
            continue
        if org_type and org_type != "全部" and j.get("org_type") != org_type:
            continue
        if category and category != "全部" and j.get("category") != category:
            continue
        if region and region != "全部":
            loc_blob = f"{j.get('region', '')} {j.get('bureau_group', '')} {j.get('location', '')} {j.get('company', '')}"
            if region not in loc_blob:
                continue
        if not _match_education_filter(education, j.get("education") or ""):
            continue
        if work_nature and work_nature != "全部":
            wn = [str(x) for x in (j.get("work_nature") or [])]
            if work_nature not in wn and work_nature not in " ".join(wn):
                continue
        filtered.append(j)

    total = len(filtered)
    total_pages = max(1, (total + page_size - 1) // page_size)
    start = (page - 1) * page_size
    items = filtered[start : start + page_size]

    return jsonify(
        {
            "ok": True,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "items": items,
        }
    )


@app.route("/api/parse-resume", methods=["POST"])
def parse_resume():
    """内存级解析上传的 PDF 简历，不落盘、不入库，符合隐私合规原则。"""
    limited = _enforce_tier("compute")
    if limited is not None:
        return limited

    if "file" not in request.files:
        return api_error(400, "BAD_REQUEST", "未检测到上传文件。")
    f = request.files["file"]
    filename = (f.filename or "").strip()
    if not filename:
        return api_error(400, "BAD_REQUEST", "未选择有效文件。")
    if not filename.lower().endswith(".pdf"):
        return api_error(400, "INVALID_PDF", "仅支持上传 .pdf 格式的文字版简历文件。")

    max_bytes = app.config["MAX_CONTENT_LENGTH"]
    raw_bytes = f.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        return api_error(413, "PAYLOAD_TOO_LARGE", "上传文件超过 5MB 大小限制。")

    try:
        result = parse_pdf_resume_bytes(raw_bytes)
        return jsonify(result)
    except InvalidPdfError as exc:
        return api_error(400, "INVALID_PDF", str(exc))
    except Exception:
        return api_error(400, "INVALID_PDF", "PDF 文件解析失败，请确认文件未损坏或直接粘贴简历摘要。")


def _evaluate_ai_access(
    access_code: str,
    api_key: str,
) -> Tuple[str, str, Optional[Dict[str, Any]], Optional[Tuple[int, str, str]]]:
    """
    评估 AI 鉴权状态，返回 (status, notice, error_obj, quota_429_tuple)：
    - status: "user_key" | "server_key" | "required" | "invalid" | "daily_exceeded"
    """
    if api_key:
        return "user_key", "", None, None

    if not access_code:
        if PUBLIC_AI_ENABLED and _is_server_ai_configured():
            ip = _get_client_ip()
            allowed, limit, remaining, reset_epoch, retry_after = _rate_limiter.check_and_consume_daily(
                ip, DAILY_AI_LIMIT_PER_IP
            )
            _set_rate_headers(limit, remaining, reset_epoch, retry_after if not allowed else None)
            if not allowed:
                msg = f"今日免费 AI 体验额度已达上限（{limit} 次），可填写个人 API Key 继续使用，或查看下方规则引擎结果。"
                return "daily_exceeded", msg, None, (429, "DAILY_AI_QUOTA_EXCEEDED", msg)
            return "server_key", "", None, None

        msg = "未提供体验口令或个人 API Key，已保留免口令规则匹配/知识库检索结果。"
        return (
            "required",
            msg,
            {"code": "AI_AUTH_REQUIRED", "message": msg},
            None,
        )

    if not _is_passcode_valid(access_code):
        msg = "体验口令无效或已停用，已自动回退为规则引擎结果。"
        return (
            "invalid",
            msg,
            {"code": "AI_AUTH_INVALID", "message": msg},
            None,
        )

    ip = _get_client_ip()
    allowed, limit, remaining, reset_epoch, retry_after = _rate_limiter.check_and_consume_daily(
        ip, DAILY_AI_LIMIT_PER_IP
    )
    _set_rate_headers(limit, remaining, reset_epoch, retry_after if not allowed else None)
    if not allowed:
        msg = f"今日体验口令 AI 额度已达上限（{limit} 次），可填写个人 API Key 继续使用，或查看下方规则引擎结果。"
        return "daily_exceeded", msg, None, (429, "DAILY_AI_QUOTA_EXCEEDED", msg)

    return "server_key", "", None, None


@app.route("/api/recommend", methods=["POST"])
def recommend():
    """智能匹配与可解释推荐接口。"""
    try:
        data = _parse_json_object()
        use_ai = _parse_strict_bool(data.get("use_ai"), "use_ai", False)
        top_k = _parse_strict_int(data.get("top_k"), "top_k", default=8, min_val=1, clamp_max=20)
        profile = _validate_profile_payload(data)
        access_code, api_key, base_url, model = _validate_auth_fields(data)
    except _InputValidationError as exc:
        return api_error(400, exc.code, exc.message)

    _, agent = _get_snapshot_state()

    if not use_ai:
        limited = _enforce_tier("compute")
        if limited is not None:
            return limited
        res = agent.recommend(profile=profile, top_k=top_k, use_ai=False)
        res.update({"ok": True, "protected": False, "auth_status": "rule_only"})
        return jsonify(res)

    limited = _enforce_tier("ai_burst")
    if limited is not None:
        fallback = agent.recommend(profile=profile, top_k=top_k, use_ai=False)
        return api_error(
            429,
            "RATE_LIMITED",
            "AI 深度分析请求过于频繁，请稍后再试；已附带规则引擎推荐结果。",
            extra={"fallback": fallback},
        )

    status, auth_notice, err_obj, quota_err = _evaluate_ai_access(access_code, api_key)
    if quota_err is not None:
        fallback = agent.recommend(profile=profile, top_k=top_k, use_ai=False)
        return api_error(quota_err[0], quota_err[1], quota_err[2], extra={"fallback": fallback})

    if status in {"required", "invalid"}:
        res = agent.recommend(profile=profile, top_k=top_k, use_ai=False)
        res.update(
            {
                "ok": True,
                "protected": True,
                "auth_status": status,
                "auth_error_code": err_obj["code"],
                "auth_notice": auth_notice,
                "degradation_guidance": "请输入有效的体验口令，或配置个人 DeepSeek/OpenAI 兼容 API Key 解锁 AI 深度解读。",
                "error": err_obj,
            }
        )
        return jsonify(res)

    # 严格隔离：仅 user_key 模式允许传递 base_url 与 model
    if status == "user_key":
        res = agent.recommend(
            profile=profile,
            top_k=top_k,
            use_ai=True,
            user_api_key=api_key,
            user_base_url=base_url,
            user_model=model,
        )
    else:
        res = agent.recommend(
            profile=profile,
            top_k=top_k,
            use_ai=True,
            user_api_key="",
            user_base_url="",
            user_model="",
        )

    res.update({"ok": True, "protected": False, "auth_status": "authorized"})
    return jsonify(res)


@app.route("/api/chat", methods=["POST"])
def chat():
    """铁路行业就业 RAG 问答接口。"""
    try:
        data = _parse_json_object()
        question = _parse_strict_str(data.get("question"), "question", 500, required=True)
        use_ai = _parse_strict_bool(data.get("use_ai"), "use_ai", True)
        access_code, api_key, base_url, model = _validate_auth_fields(data)
    except _InputValidationError as exc:
        return api_error(400, exc.code, exc.message)

    _, agent = _get_snapshot_state()

    if not use_ai:
        limited = _enforce_tier("compute")
        if limited is not None:
            return limited
        res = agent.answer_question(question=question, use_ai=False)
        res.update({"ok": True, "protected": False, "auth_status": "rule_only"})
        return jsonify(res)

    limited = _enforce_tier("ai_burst")
    if limited is not None:
        fallback = agent.answer_question(question=question, use_ai=False)
        return api_error(
            429,
            "RATE_LIMITED",
            "AI 问答请求过于频繁，请稍后再试；已附带知识库检索结果。",
            extra={"fallback": fallback},
        )

    status, auth_notice, err_obj, quota_err = _evaluate_ai_access(access_code, api_key)
    if quota_err is not None:
        fallback = agent.answer_question(question=question, use_ai=False)
        return api_error(quota_err[0], quota_err[1], quota_err[2], extra={"fallback": fallback})

    if status in {"required", "invalid"}:
        res = agent.answer_question(question=question, use_ai=False)
        res.update(
            {
                "ok": True,
                "protected": True,
                "auth_status": status,
                "auth_error_code": err_obj["code"],
                "auth_notice": auth_notice,
                "degradation_guidance": "请输入有效的体验口令，或配置个人 DeepSeek/OpenAI 兼容 API Key 开启大模型深度问答。",
                "error": err_obj,
            }
        )
        return jsonify(res)

    if status == "user_key":
        res = agent.answer_question(
            question=question,
            use_ai=True,
            user_api_key=api_key,
            user_base_url=base_url,
            user_model=model,
        )
    else:
        res = agent.answer_question(
            question=question,
            use_ai=True,
            user_api_key="",
            user_base_url="",
            user_model="",
        )

    res.update({"ok": True, "protected": False, "auth_status": "authorized"})
    return jsonify(res)


@app.route("/api/auth/verify", methods=["POST"])
def verify_auth():
    """校验体验口令或个人 API Key / Base URL 配置（不消耗每日 AI 配额，不发起外部 LLM 请求）。"""
    limited = _enforce_tier("auth_and_sync")
    if limited is not None:
        return limited

    try:
        data = _parse_json_object()
        access_code, api_key, _base_url, _model = _validate_auth_fields(data)
    except _InputValidationError as exc:
        return api_error(400, exc.code, exc.message)

    if not api_key and not access_code:
        return api_error(401, "AI_AUTH_REQUIRED", "请输入体验口令或个人 API Key。")

    ip = _get_client_ip()
    daily_remaining = _rate_limiter.get_daily_remaining(ip, DAILY_AI_LIMIT_PER_IP)
    server_ai = _is_server_ai_configured()

    if api_key:
        return jsonify(
            {
                "ok": True,
                "mode": "user_key",
                "server_ai_configured": server_ai,
                "daily_remaining": daily_remaining,
                "message": "个人 API Key 配置校验通过，已解锁 AI 深度解读与问答。",
            }
        )

    if not _is_passcode_valid(access_code):
        return api_error(403, "AI_AUTH_INVALID", "体验口令不正确或当前未开启口令模式。")

    return jsonify(
        {
            "ok": True,
            "mode": "passcode",
            "server_ai_configured": server_ai,
            "daily_remaining": daily_remaining,
            "message": "口令校验通过，已解锁 AI 深度解读与问答。",
        }
    )


@app.route("/api/sync/trigger", methods=["POST"])
def trigger_sync():
    """手动触发实时数据刷新（本地/服务器模式下生效，公网 Serverless 由 GitHub Actions 每 24h 自动同步）。"""
    global _sync_running

    limited = _enforce_tier("auth_and_sync")
    if limited is not None:
        return limited

    try:
        data = _parse_json_object()
        code = _parse_strict_str(data.get("access_code"), "access_code", 128)
    except _InputValidationError as exc:
        return api_error(400, exc.code, exc.message)

    if not code:
        return api_error(401, "AUTH_REQUIRED", "需要输入体验/管理口令才能触发实时数据刷新。")
    if not _is_passcode_valid(code):
        return api_error(403, "AUTH_INVALID", "体验/管理口令不正确或未开启口令授权。")

    if _is_serverless():
        return jsonify(
            {
                "ok": False,
                "serverless": True,
                "code": "SERVERLESS_READONLY",
                "message": "当前为公网无状态部署环境，数据由 GitHub Actions 每 24 小时自动抓取并更新快照；本地运行 Flask 时支持一键实时触发爬虫。",
            }
        ), 200

    with _sync_lock:
        if _sync_running:
            return jsonify(
                {
                    "ok": True,
                    "running": True,
                    "message": "后台数据刷新任务正在运行中，请稍候查看同步日志。",
                }
            )
        _sync_running = True

    def _bg_sync() -> None:
        global _sync_running
        try:
            from crawler.sync_runner import run_sync

            run_sync(trigger_type="manual_web", rczp_max_notices=20, iguopin_pages=1, ncss_limit=12, tech_limit=8)
            _reload_cache()
        except Exception:
            app.logger.exception("Background sync failed")
        finally:
            with _sync_lock:
                _sync_running = False

    threading.Thread(target=_bg_sync, daemon=True).start()
    return jsonify(
        {
            "ok": True,
            "running": True,
            "message": "已启动五源实时增量采集与过期自动清退任务（国铁招聘网 + 国聘网 + 教育部24365 + 高校选调公考网 + 名企直招），稍候自动刷新全库。",
        }
    )


def start_scheduler() -> None:
    """本地/常驻服务器运行时启动 APScheduler 每 24 小时自动增量刷新并清退过期失效职位。"""
    if _is_serverless():
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler

        scheduler = BackgroundScheduler(daemon=True)

        def _scheduled_job() -> None:
            global _sync_running
            with _sync_lock:
                if _sync_running:
                    return
                _sync_running = True
            try:
                from crawler.sync_runner import run_sync

                run_sync(trigger_type="scheduled_24h", rczp_max_notices=22, iguopin_pages=1, ncss_limit=12, tech_limit=8)
                _reload_cache()
            except Exception:
                app.logger.exception("Scheduled 24h sync failed")
            finally:
                with _sync_lock:
                    _sync_running = False

        scheduler.add_job(_scheduled_job, "interval", hours=24, id="daily_railway_sync", replace_existing=True)
        scheduler.start()
        print("[scheduler] APScheduler started: auto-sync every 24 hours.")
    except Exception as exc:
        print(f"[scheduler] Failed to start APScheduler: {type(exc).__name__}")
