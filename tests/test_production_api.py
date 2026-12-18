"""生产级 API、合规红线、安全边界与 Serverless 兼容自动化测试。"""
import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from werkzeug.datastructures import FileStorage
from werkzeug.test import stream_encode_multipart

import app.agent_core as agent_core
import app.database as db_mod
import app.server as server_mod
from crawler.taxonomy import is_privacy_sensitive_notice

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_text_pdf(lines: List[str]) -> bytes:
    """在内存中构造合法最小 PDF 1.4 字节流（无磁盘写入）。"""
    stream_lines = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
    for i, line in enumerate(lines):
        esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if i == 0:
            stream_lines.append(f"({esc}) Tj")
        else:
            stream_lines.append(f"T* ({esc}) Tj")
    stream_lines.append("ET")
    stream = "\n".join(stream_lines).encode("latin-1")

    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("latin-1") + stream + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1"))
    return bytes(out)


class _DummyChoice:
    def __init__(self, content: str):
        self.message = type("Msg", (), {"content": content})()


class _DummyCompletions:
    def __init__(self, recorder: Dict[str, Any], content: str = "1. 建议优先投递北京局。\n2. 注意倒班。\n3. 准备成绩单。", error: Exception = None):
        self._recorder = recorder
        self._content = content
        self._error = error

    def create(self, **kwargs):
        self._recorder["create_kwargs"] = kwargs
        if self._error is not None:
            raise self._error
        return type("Resp", (), {"choices": [_DummyChoice(self._content)]})()


class _DummyOpenAI:
    def __init__(self, recorder: Dict[str, Any], content: str = "AI 模拟分析结论", error: Exception = None, **init_kwargs):
        recorder["init_kwargs"] = init_kwargs
        self.chat = type("Chat", (), {"completions": _DummyCompletions(recorder, content=content, error=error)})()


_ip_counter = 0


def _next_test_ip() -> str:
    global _ip_counter
    _ip_counter += 1
    octet3 = (_ip_counter // 250) % 250 + 1
    octet4 = (_ip_counter % 250) + 1
    return f"198.51.{octet3}.{octet4}"


@pytest.fixture
def client():
    ip = _next_test_ip()
    c = server_mod.app.test_client()
    c.environ_base["REMOTE_ADDR"] = ip
    return c


def _set_passcode(monkeypatch, code: str) -> None:
    monkeypatch.setattr(server_mod, "ACCESS_CODE", code, raising=False)
    monkeypatch.setattr(server_mod, "PASSCODE_ENABLED", bool(code), raising=False)


# ---------------------------------------------------------------------------
# 1. 数据集完整性与隐私红线
# ---------------------------------------------------------------------------

def test_dataset_integrity_and_zero_privacy_hits():
    jobs = db_mod.load_all_jobs()
    assert len(jobs) >= 269
    for j in jobs:
        combined = f"{j.get('notice_title', '')} {j.get('job_title', '')}"
        assert not is_privacy_sensitive_notice(combined), f"违规公示记录未过滤: {combined}"


# ---------------------------------------------------------------------------
# 2. /api/health & /api/meta
# ---------------------------------------------------------------------------

def test_health_and_meta_contracts_and_no_secret_leak(client, monkeypatch):
    _set_passcode(monkeypatch, "secret_code_999")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-secret-do-not-leak-12345")

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    health = r_health.get_json()
    assert health["ok"] is True
    assert health["status"] == "healthy"
    assert health["total_jobs"] >= 269
    assert health["passcode_enabled"] is True
    assert health["server_ai_configured"] is True
    assert "data_updated_at" in health

    r_meta = client.get("/api/meta")
    assert r_meta.status_code == 200
    meta = r_meta.get_json()
    assert meta["ok"] is True
    assert meta["total_jobs"] >= 269
    assert meta["passcode_enabled"] is True
    assert meta["server_ai_configured"] is True
    assert "educations" in meta
    assert "中国铁路人才招聘网" in meta["sources"]
    assert "国聘网" in meta["sources"]

    raw_dump = json.dumps(health, ensure_ascii=False) + json.dumps(meta, ensure_ascii=False)
    for forbidden in ("secret_code_999", "sk-secret-do-not-leak-12345", "D:\\Dev", str(REPO_ROOT)):
        assert forbidden not in raw_dump


# ---------------------------------------------------------------------------
# 3. /api/jobs 检索、筛选与严格分页校验
# ---------------------------------------------------------------------------

def test_jobs_search_glossary_and_filters(client):
    r_q = client.get("/api/jobs?q=车辆工程&page_size=10")
    assert r_q.status_code == 200
    d_q = r_q.get_json()
    assert d_q["ok"] is True
    assert d_q["total"] > 0
    assert len(d_q["items"]) <= 10

    # 术语同义扩展检索
    r_alias = client.get("/api/jobs?q=地勤机械师&page_size=10")
    assert r_alias.status_code == 200
    assert r_alias.get_json()["total"] > 0

    # 来源 / 类别 / 地区筛选
    r_src = client.get("/api/jobs?source=国聘网&page_size=10")
    assert r_src.status_code == 200
    items_src = r_src.get_json()["items"]
    assert items_src and all(j["source"] == "国聘网" for j in items_src)

    r_cat = client.get("/api/jobs?category=供电与电务信号&page_size=10")
    assert r_cat.status_code == 200
    items_cat = r_cat.get_json()["items"]
    assert items_cat and all(j["category"] == "供电与电务信号" for j in items_cat)

    r_reg = client.get("/api/jobs?region=华北&page_size=10")
    assert r_reg.status_code == 200
    assert r_reg.get_json()["total"] > 0


def test_jobs_education_dazhuan_matches_zhuanke(client):
    r_dz = client.get("/api/jobs?education=大专&page_size=50")
    assert r_dz.status_code == 200
    d_dz = r_dz.get_json()
    assert d_dz["total"] >= 27
    edus = {j.get("education", "") for j in d_dz["items"]}
    assert any("专科" in e or "大专" in e for e in edus)
    assert any("专科" in e for e in edus)

    r_zk = client.get("/api/jobs?education=专科&page_size=50")
    assert r_zk.status_code == 200
    assert r_zk.get_json()["total"] == d_dz["total"]


def test_jobs_pagination_clamping_and_validation(client):
    r_clamp = client.get("/api/jobs?page=1&page_size=999")
    assert r_clamp.status_code == 200
    assert r_clamp.get_json()["page_size"] == 50

    r_one = client.get("/api/jobs?page=1&page_size=1")
    assert r_one.status_code == 200
    assert r_one.get_json()["page_size"] == 1
    assert len(r_one.get_json()["items"]) == 1


@pytest.mark.parametrize(
    "query",
    [
        "page=abc",
        "page=0",
        "page=-2",
        "page=true",
        "page_size=abc",
        "page_size=0",
        "page_size=-1",
        "page_size=false",
        f"q={'a' * 201}",
    ],
)
def test_jobs_invalid_params_return_400_json(client, query):
    r = client.get(f"/api/jobs?{query}")
    assert r.status_code == 400
    data = r.get_json()
    assert data["ok"] is False
    assert data["error"]["code"] == "INVALID_INPUT"


# ---------------------------------------------------------------------------
# 4. /api/parse-resume 内存解析、金丝雀零落盘验证与恶意输入拦截
# ---------------------------------------------------------------------------

def _scan_dir_for_token(root: Path, token_bytes: bytes, skip_dirs: set) -> List[Path]:
    hits: List[Path] = []
    for cur_root, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fname in files:
            fpath = Path(cur_root) / fname
            try:
                if fpath.stat().st_size > 20 * 1024 * 1024:
                    continue
                if token_bytes in fpath.read_bytes():
                    hits.append(fpath)
            except OSError:
                continue
    return hits


def test_parse_resume_canary_zero_persistence(client):
    canary = f"CANARY_RESUME_TOKEN_9F3A7C_{uuid.uuid4().hex[:8].upper()}"
    pdf_bytes = _build_text_pdf(
        [
            canary,
            "Education: Bachelor Degree CET-6 GPA: 3.75",
            "Major: Railway Vehicle Engineering Rolling Stock Maintenance",
        ]
    )

    db_path = REPO_ROOT / "data" / "railway_jobs.db"
    db_mtime_before = db_path.stat().st_mtime if db_path.exists() else None
    db_counts_before = None
    if db_path.exists():
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        db_counts_before = (
            conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM sync_logs").fetchone()[0],
        )
        conn.close()

    resp = client.post(
        "/api/parse-resume",
        data={"file": (io.BytesIO(pdf_bytes), "resume_test.pdf")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["persisted"] is False
    assert data["page_count"] == 1
    assert canary in data["text"]
    assert data["extracted"].get("education") == "本科"
    assert data["extracted"].get("english") == "六级"
    assert data["extracted"].get("gpa") == "3.75"

    # 校验项目目录与系统临时目录均无金丝雀落盘痕迹
    token_b = canary.encode("utf-8")
    repo_hits = _scan_dir_for_token(REPO_ROOT, token_b, {".git", "__pycache__", ".pytest_cache"})
    assert repo_hits == [], f"检测到简历内容疑似落盘在仓库目录: {repo_hits}"

    tmp_hits = _scan_dir_for_token(Path(tempfile.gettempdir()), token_b, set())
    assert tmp_hits == [], f"检测到简历内容疑似落盘在临时目录: {tmp_hits}"

    if db_path.exists():
        assert db_path.stat().st_mtime == db_mtime_before
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        db_counts_after = (
            conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM sync_logs").fetchone()[0],
        )
        conn.close()
        assert db_counts_after == db_counts_before


def test_parse_resume_rejections(client):
    # 1. 缺少文件
    r1 = client.post("/api/parse-resume", data={}, content_type="multipart/form-data")
    assert r1.status_code == 400
    assert r1.get_json()["ok"] is False

    # 2. 非 .pdf 后缀
    r2 = client.post(
        "/api/parse-resume",
        data={"file": (io.BytesIO(b"hello"), "resume.txt")},
        content_type="multipart/form-data",
    )
    assert r2.status_code == 400
    assert r2.get_json()["error"]["code"] == "INVALID_PDF"

    # 3. 伪装 .pdf（缺少 %PDF- 魔数头）
    r3 = client.post(
        "/api/parse-resume",
        data={"file": (io.BytesIO(b"<html>not a pdf</html>"), "fake.pdf")},
        content_type="multipart/form-data",
    )
    assert r3.status_code == 400
    assert r3.get_json()["error"]["code"] == "INVALID_PDF"

    # 4. 损坏的 PDF 内容（不泄露 raw traceback）
    r4 = client.post(
        "/api/parse-resume",
        data={"file": (io.BytesIO(b"%PDF-1.4\ncorrupt_stream_eof"), "corrupt.pdf")},
        content_type="multipart/form-data",
    )
    assert r4.status_code == 400
    d4 = r4.get_json()
    assert d4["ok"] is False
    assert d4["error"]["code"] == "INVALID_PDF"
    assert "Traceback" not in d4["message"]

    # 5. 超过 5MB 返回 JSON 413
    oversized = b"%PDF-1.4\n" + b"0" * (5 * 1024 * 1024 + 1024)
    r5 = client.post(
        "/api/parse-resume",
        data={"file": (io.BytesIO(oversized), "big.pdf")},
        content_type="multipart/form-data",
    )
    assert r5.status_code == 413
    d5 = r5.get_json()
    assert d5["ok"] is False
    assert d5["error"]["code"] == "PAYLOAD_TOO_LARGE"


# ---------------------------------------------------------------------------
# 5. /api/recommend & /api/chat：免口令规则模式、AI 门控优雅降级、Mock AI、SSRF、校验与限流
# ---------------------------------------------------------------------------

def test_recommend_and_chat_rule_only_open_without_passcode(client):
    r_rec = client.post(
        "/api/recommend",
        json={"profile": {"major": "车辆工程", "education": "本科"}, "use_ai": False, "top_k": 5},
    )
    assert r_rec.status_code == 200
    d_rec = r_rec.get_json()
    assert d_rec["ok"] is True
    assert d_rec["ai_mode"] == "rule_only"
    assert d_rec["protected"] is False
    assert d_rec["auth_status"] == "rule_only"
    assert len(d_rec["recommendations"]) == 5

    r_chat = client.post(
        "/api/chat",
        json={"question": "动车组机械师是做什么的？", "use_ai": False},
    )
    assert r_chat.status_code == 200
    d_chat = r_chat.get_json()
    assert d_chat["ok"] is True
    assert d_chat["ai_mode"] == "rule_only"
    assert d_chat["protected"] is False
    assert d_chat["auth_status"] == "rule_only"
    assert "动车组" in d_chat["answer"]


def test_ai_missing_and_invalid_credentials_graceful_fallback(client, monkeypatch):
    _set_passcode(monkeypatch, "demo_pass_2026")
    monkeypatch.setattr(server_mod, "PUBLIC_AI_ENABLED", False)

    # 1. 缺少凭证 -> 200 优雅降级 + protected=True + AI_AUTH_REQUIRED
    for endpoint, payload in [
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "use_ai": True, "top_k": 4}),
        ("/api/chat", {"question": "车辆段和机务段有什么区别？", "use_ai": True}),
    ]:
        r = client.post(endpoint, json=payload)
        assert r.status_code == 200
        d = r.get_json()
        assert d["ok"] is True
        assert d["ai_mode"] == "rule_only"
        assert d["protected"] is True
        assert d["auth_status"] == "required"
        assert d["auth_error_code"] == "AI_AUTH_REQUIRED"
        assert d["error"]["code"] == "AI_AUTH_REQUIRED"
        assert d["degradation_guidance"]

    # 2. 错误口令 -> 200 优雅降级 + protected=True + AI_AUTH_INVALID
    for endpoint, payload in [
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "use_ai": True, "access_code": "wrong_code"}),
        ("/api/chat", {"question": "车辆段和机务段有什么区别？", "use_ai": True, "access_code": "wrong_code"}),
    ]:
        r = client.post(endpoint, json=payload)
        assert r.status_code == 200
        d = r.get_json()
        assert d["ok"] is True
        assert d["ai_mode"] == "rule_only"
        assert d["protected"] is True
        assert d["auth_status"] == "invalid"
        assert d["auth_error_code"] == "AI_AUTH_INVALID"
        assert d["degradation_guidance"]

    # 3. ACCESS_CODE="" 关闭口令时，任何口令都不应绕过
    _set_passcode(monkeypatch, "")
    r_disabled_empty = client.post("/api/chat", json={"question": "中车有哪些单位？", "use_ai": True, "access_code": ""})
    assert r_disabled_empty.status_code == 200
    assert r_disabled_empty.get_json()["auth_error_code"] == "AI_AUTH_REQUIRED"

    r_disabled_any = client.post("/api/chat", json={"question": "中车有哪些单位？", "use_ai": True, "access_code": "anything"})
    assert r_disabled_any.status_code == 200
    assert r_disabled_any.get_json()["auth_error_code"] == "AI_AUTH_INVALID"


def test_ai_mocked_server_key_isolation_and_user_key_and_upstream_fallback(client, monkeypatch):
    _set_passcode(monkeypatch, "valid_pass_2026")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-server-test-key")
    monkeypatch.setattr(
        agent_core.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
    )

    recorded: Dict[str, Any] = {}
    monkeypatch.setattr(agent_core, "OpenAI", lambda **kw: _DummyOpenAI(recorded, content="Mock AI 推荐解读完成", **kw))

    # server_key 模式必须忽略客户端传入的合法公网 base_url 和 model
    r_srv = client.post(
        "/api/recommend",
        json={
            "profile": {"major": "车辆工程", "education": "本科"},
            "use_ai": True,
            "access_code": "valid_pass_2026",
            "base_url": "https://attacker.example.com/v1",
            "model": "gpt-4o-hijack",
            "top_k": 4,
        },
    )
    assert r_srv.status_code == 200
    d_srv = r_srv.get_json()
    assert d_srv["ok"] is True
    assert d_srv["ai_mode"] == "server_key"
    assert d_srv["protected"] is False
    assert d_srv["auth_status"] == "authorized"
    assert "Mock AI 推荐解读完成" in d_srv["summary"]
    assert recorded["init_kwargs"]["api_key"] == "sk-server-test-key"
    assert recorded["init_kwargs"]["base_url"] == agent_core.DEFAULT_BASE_URL
    assert recorded["create_kwargs"]["model"] == agent_core.DEFAULT_MODEL

    # user_key 模式允许使用用户自带公网 base_url 和 model
    recorded.clear()
    r_usr = client.post(
        "/api/chat",
        json={
            "question": "动车组机械师发展路径？",
            "use_ai": True,
            "api_key": "sk-user-owned-key",
            "base_url": "https://api.openai.com/v1",
            "model": "deepseek-reasoner",
        },
    )
    assert r_usr.status_code == 200
    d_usr = r_usr.get_json()
    assert d_usr["ok"] is True
    assert d_usr["ai_mode"] == "user_key"
    assert recorded["init_kwargs"]["api_key"] == "sk-user-owned-key"
    assert recorded["init_kwargs"]["base_url"] == "https://api.openai.com/v1"
    assert recorded["create_kwargs"]["model"] == "deepseek-reasoner"

    # 上游 LLM 异常时应优雅降级为 rule_fallback 且不泄露原始异常或密钥
    monkeypatch.setattr(
        agent_core,
        "OpenAI",
        lambda **kw: _DummyOpenAI(recorded, error=RuntimeError("upstream failure sk-leak-999"), **kw),
    )
    r_err = client.post(
        "/api/chat",
        json={"question": "动车组机械师是做什么的？", "use_ai": True, "api_key": "sk-user-owned-key"},
    )
    assert r_err.status_code == 200
    d_err = r_err.get_json()
    assert d_err["ok"] is True
    assert d_err["ai_mode"] == "rule_fallback"
    assert "sk-leak-999" not in d_err["answer"]
    assert "upstream failure" not in d_err["answer"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080/v1",
        "https://127.0.0.1/v1",
        "http://169.254.169.254/latest/meta-data",
        "https://169.254.169.254/v1",
        "https://[::ffff:127.0.0.1]/v1",
        "https://100.64.0.1/v1",
        "https://10.0.0.1/v1",
        "https://localhost/v1",
        "https://meta.internal/v1",
        "file:///etc/passwd",
        "https://user:pass@api.deepseek.com/v1",
        "https://api.deepseek.com/v1?q=1",
        "https://api.deepseek.com/v1#frag",
    ],
)
def test_ssrf_base_url_rejected_across_endpoints(client, bad_url):
    for endpoint, payload in [
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "use_ai": True, "api_key": "sk-u", "base_url": bad_url}),
        ("/api/chat", {"question": "铁路局校招时间？", "use_ai": True, "base_url": bad_url}),
        ("/api/auth/verify", {"api_key": "sk-u", "base_url": bad_url}),
    ]:
        r = client.post(endpoint, json=payload)
        assert r.status_code == 400, f"{endpoint} should reject {bad_url}"
        d = r.get_json()
        assert d["ok"] is False
        assert d["error"]["code"] == "INVALID_BASE_URL"


@pytest.mark.parametrize(
    "resolved_ip,family",
    [
        ("198.18.0.1", socket.AF_INET),
        ("127.0.0.1", socket.AF_INET),
        ("64:ff9b::127.0.0.1", socket.AF_INET6),
    ],
)
def test_ssrf_rejects_resolved_private_fakeip_nat64(client, monkeypatch, resolved_ip, family):
    sockaddr = (resolved_ip, 443, 0, 0) if family == socket.AF_INET6 else (resolved_ip, 443)
    monkeypatch.setattr(
        agent_core.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(family, socket.SOCK_STREAM, 6, "", sockaddr)],
    )
    for endpoint, payload in [
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "use_ai": True, "api_key": "sk-u", "base_url": "https://public-domain.example/v1"}),
        ("/api/chat", {"question": "铁路局校招时间？", "use_ai": True, "base_url": "https://public-domain.example/v1"}),
        ("/api/auth/verify", {"api_key": "sk-u", "base_url": "https://public-domain.example/v1"}),
    ]:
        r = client.post(endpoint, json=payload)
        assert r.status_code == 400, f"{endpoint} should reject resolved IP {resolved_ip}"
        d = r.get_json()
        assert d["ok"] is False
        assert d["error"]["code"] == "INVALID_BASE_URL"


@pytest.mark.parametrize(
    "single_label_url",
    [
        "https://metadata/v1",
        "https://redis/v1",
        "https://intranet:8080/v1",
    ],
)
def test_ssrf_rejects_single_label_hostnames(client, single_label_url):
    for endpoint, payload in [
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "use_ai": True, "api_key": "sk-u", "base_url": single_label_url}),
        ("/api/chat", {"question": "铁路局校招时间？", "use_ai": True, "base_url": single_label_url}),
        ("/api/auth/verify", {"api_key": "sk-u", "base_url": single_label_url}),
    ]:
        r = client.post(endpoint, json=payload)
        assert r.status_code == 400
        d = r.get_json()
        assert d["ok"] is False
        assert d["error"]["code"] == "INVALID_BASE_URL"


def test_build_llm_client_disables_http_redirects(monkeypatch):
    monkeypatch.setattr(
        agent_core.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
    )
    captured_clients: List[Any] = []

    def _fake_openai(**kw):
        captured_clients.append(kw.get("http_client"))
        return type("StubOpenAI", (), {"init_kwargs": kw})()

    monkeypatch.setattr(agent_core, "OpenAI", _fake_openai)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-server-redirect-check")

    try:
        # 1. server_key 模式
        _, _, mode_srv = agent_core._build_llm_client()
        assert mode_srv == "server_key"
        # 2. user_key 模式
        _, _, mode_usr = agent_core._build_llm_client(
            user_api_key="sk-user-redirect-check",
            user_base_url="https://api.openai.com/v1",
        )
        assert mode_usr == "user_key"

        assert len(captured_clients) == 2
        for hc in captured_clients:
            assert isinstance(hc, httpx.Client)
            assert hc.follow_redirects is False
    finally:
        for hc in captured_clients:
            if isinstance(hc, httpx.Client):
                hc.close()


def test_parse_resume_large_pdf_over_600kb_canary_zero_persistence(client):
    canary = f"CANARY_LARGE_PDF_{uuid.uuid4().hex[:12].upper()}"
    # 构造 >700 KB 合法 PDF（超过 Werkzeug 默认 500 KB 内存阈值，验证 InMemoryRequest 不落盘）
    padding_lines = [f"Skill Line {i}: SolidWorks Python Railway Rolling Stock" for i in range(11500)]
    pdf_bytes = _build_text_pdf(
        [
            canary,
            "Education: Bachelor Degree CET-6 GPA: 3.82",
            *padding_lines,
        ]
    )
    assert len(pdf_bytes) > 650 * 1024

    tmp_dir = Path(tempfile.gettempdir())
    before_tmp = set(os.listdir(tmp_dir))

    db_path = REPO_ROOT / "data" / "railway_jobs.db"
    db_mtime_before = db_path.stat().st_mtime if db_path.exists() else None
    db_counts_before = None
    if db_path.exists():
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        db_counts_before = (
            conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM sync_logs").fetchone()[0],
        )
        conn.close()

    # 使用 use_tempfile=False 纯内存构造 multipart 请求体（避免测试客户端自身落盘，严格验证服务端 InMemoryRequest 零落盘）
    multipart_stream, _, boundary = stream_encode_multipart(
        {
            "file": FileStorage(
                stream=io.BytesIO(pdf_bytes),
                filename="large_resume_test.pdf",
                content_type="application/pdf",
            )
        },
        use_tempfile=False,
    )
    raw_multipart = multipart_stream.read()

    resp = client.post(
        "/api/parse-resume",
        data=raw_multipart,
        content_type=f"multipart/form-data; boundary={boundary}",
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["persisted"] is False
    assert canary in data["text"]

    after_tmp = set(os.listdir(tmp_dir))
    new_tmp_entries = after_tmp - before_tmp
    assert not [name for name in new_tmp_entries if (tmp_dir / name).is_file() and (tmp_dir / name).stat().st_size >= 500 * 1024], (
        f"检测到超过 500KB 的临时落盘文件: {new_tmp_entries}"
    )

    token_b = canary.encode("utf-8")
    repo_hits = _scan_dir_for_token(REPO_ROOT, token_b, {".git", "__pycache__", ".pytest_cache"})
    assert repo_hits == [], f"检测到大文件简历内容落盘在仓库目录: {repo_hits}"

    tmp_hits = _scan_dir_for_token(tmp_dir, token_b, set())
    assert tmp_hits == [], f"检测到大文件简历内容落盘在临时目录: {tmp_hits}"

    if db_path.exists():
        assert db_path.stat().st_mtime == db_mtime_before
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        db_counts_after = (
            conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM sync_logs").fetchone()[0],
        )
        conn.close()
        assert db_counts_after == db_counts_before


@pytest.mark.parametrize(
    "endpoint,payload",
    [
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "top_k": True}),
        ("/api/recommend", {"profile": {"major": []}, "use_ai": False}),
        ("/api/recommend", {"profile": "not_a_dict", "use_ai": False}),
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "use_ai": "invalid"}),
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "accept_shift": "maybe"}),
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "model": "bad model!"}),
        ("/api/chat", {"question": "   ", "use_ai": False}),
        ("/api/chat", {"question": "x" * 501, "use_ai": False}),
        ("/api/chat", {"question": 123, "use_ai": False}),
        ("/api/chat", {"question": "动车组", "use_ai": "not_bool"}),
    ],
)
def test_strict_input_validation_returns_400(client, endpoint, payload):
    r = client.post(endpoint, json=payload)
    assert r.status_code == 400
    d = r.get_json()
    assert d["ok"] is False
    assert d["error"]["code"] == "INVALID_INPUT"


def test_malformed_json_and_404_and_405_return_json_envelopes(client):
    r_arr = client.post("/api/recommend", json=["not", "an", "object"])
    assert r_arr.status_code == 400
    assert r_arr.get_json()["error"]["code"] == "INVALID_JSON"

    r_bad = client.post("/api/chat", data="{broken json", content_type="application/json")
    assert r_bad.status_code == 400
    assert r_bad.get_json()["error"]["code"] == "INVALID_JSON"

    r_404 = client.get("/api/nonexistent_endpoint")
    assert r_404.status_code == 404
    d_404 = r_404.get_json()
    assert d_404["ok"] is False
    assert d_404["error"]["code"] == "NOT_FOUND"

    r_405 = client.get("/api/recommend")
    assert r_405.status_code == 405
    d_405 = r_405.get_json()
    assert d_405["ok"] is False
    assert d_405["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_rate_limiting_and_local_spoofed_xff_ignored(client, monkeypatch):
    _set_passcode(monkeypatch, "rate_pass_2026")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-rate-test")
    monkeypatch.setattr(server_mod, "IS_SERVERLESS", False, raising=False)
    monkeypatch.delenv("TRUST_PROXY", raising=False)
    monkeypatch.setattr(server_mod, "DAILY_AI_LIMIT_PER_IP", 50, raising=False)

    recorded: Dict[str, Any] = {}
    monkeypatch.setattr(agent_core, "OpenAI", lambda **kw: _DummyOpenAI(recorded, content="OK", **kw))

    # 12 次/分钟突发上限：即使每次伪造不同 X-Forwarded-For，本地模式下仍应命中同一桶并触发 429
    for i in range(12):
        r = client.post(
            "/api/chat",
            json={"question": "动车组机械师是做什么的？", "use_ai": True, "access_code": "rate_pass_2026"},
            headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
        )
        assert r.status_code == 200
        assert "X-RateLimit-Limit" in r.headers
        assert "X-RateLimit-Remaining" in r.headers
        assert "X-RateLimit-Reset" in r.headers

    r_13 = client.post(
        "/api/chat",
        json={"question": "动车组机械师是做什么的？", "use_ai": True, "access_code": "rate_pass_2026"},
        headers={"X-Forwarded-For": "203.0.113.200"},
    )
    assert r_13.status_code == 429
    assert "Retry-After" in r_13.headers
    d_13 = r_13.get_json()
    assert d_13["ok"] is False
    assert d_13["error"]["code"] == "RATE_LIMITED"
    assert d_13["fallback"]["ai_mode"] == "rule_only"


def test_daily_passcode_quota_and_user_key_bypass(monkeypatch):
    _set_passcode(monkeypatch, "quota_pass_2026")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-quota-test")
    monkeypatch.setattr(server_mod, "DAILY_AI_LIMIT_PER_IP", 2, raising=False)

    recorded: Dict[str, Any] = {}
    monkeypatch.setattr(agent_core, "OpenAI", lambda **kw: _DummyOpenAI(recorded, content="OK", **kw))

    c = server_mod.app.test_client()
    c.environ_base["REMOTE_ADDR"] = _next_test_ip()

    for _ in range(2):
        r = c.post(
            "/api/recommend",
            json={"profile": {"major": "车辆工程"}, "use_ai": True, "access_code": "quota_pass_2026"},
        )
        assert r.status_code == 200

    # 第 3 次口令调用触发 DAILY_AI_QUOTA_EXCEEDED
    r_over = c.post(
        "/api/recommend",
        json={"profile": {"major": "车辆工程"}, "use_ai": True, "access_code": "quota_pass_2026"},
    )
    assert r_over.status_code == 429
    assert "Retry-After" in r_over.headers
    d_over = r_over.get_json()
    assert d_over["ok"] is False
    assert d_over["error"]["code"] == "DAILY_AI_QUOTA_EXCEEDED"
    assert d_over["fallback"]["ai_mode"] == "rule_only"
    assert len(d_over["fallback"]["recommendations"]) > 0

    # 用户自带 api_key 不受每日口令额度限制
    r_user = c.post(
        "/api/recommend",
        json={"profile": {"major": "车辆工程"}, "use_ai": True, "api_key": "sk-user-bypass"},
    )
    assert r_user.status_code == 200
    assert r_user.get_json()["ai_mode"] == "user_key"


# ---------------------------------------------------------------------------
# 6. /api/auth/verify & /api/sync/trigger
# ---------------------------------------------------------------------------

def test_auth_verify_and_quota_preservation(client, monkeypatch):
    _set_passcode(monkeypatch, "verify_pass_2026")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-verify-test")
    monkeypatch.setattr(server_mod, "DAILY_AI_LIMIT_PER_IP", 2, raising=False)

    # 400 非法参数校验
    r_400 = client.post("/api/auth/verify", json={"access_code": ["not-a-str"]})
    assert r_400.status_code == 400
    assert r_400.get_json()["error"]["code"] == "INVALID_INPUT"

    # 401 缺少凭证
    r_401 = client.post("/api/auth/verify", json={})
    assert r_401.status_code == 401
    assert r_401.get_json()["error"]["code"] == "AI_AUTH_REQUIRED"

    # 403 错误口令
    r_403 = client.post("/api/auth/verify", json={"access_code": "bad"})
    assert r_403.status_code == 403
    assert r_403.get_json()["error"]["code"] == "AI_AUTH_INVALID"

    # 200 正确口令，且不消耗每日 AI 额度
    r_200_a = client.post("/api/auth/verify", json={"access_code": "verify_pass_2026"})
    assert r_200_a.status_code == 200
    d_a = r_200_a.get_json()
    assert d_a["ok"] is True
    assert d_a["mode"] == "passcode"
    assert d_a["daily_remaining"] == 2

    r_200_b = client.post("/api/auth/verify", json={"access_code": "verify_pass_2026"})
    assert r_200_b.status_code == 200
    assert r_200_b.get_json()["daily_remaining"] == 2

    # 200 用户自带 Key
    r_uk = client.post("/api/auth/verify", json={"api_key": "sk-user-only"})
    assert r_uk.status_code == 200
    assert r_uk.get_json()["mode"] == "user_key"


def test_sync_trigger_auth_and_serverless_behavior(client, monkeypatch):
    _set_passcode(monkeypatch, "sync_pass_2026")
    monkeypatch.setattr(server_mod, "IS_SERVERLESS", True, raising=False)

    r_401 = client.post("/api/sync/trigger", json={})
    assert r_401.status_code == 401
    assert r_401.get_json()["error"]["code"] == "AUTH_REQUIRED"

    r_403 = client.post("/api/sync/trigger", json={"access_code": "wrong"})
    assert r_403.status_code == 403
    assert r_403.get_json()["error"]["code"] == "AUTH_INVALID"

    r_sl = client.post("/api/sync/trigger", json={"access_code": "sync_pass_2026"})
    assert r_sl.status_code == 200
    d_sl = r_sl.get_json()
    assert d_sl["ok"] is False
    assert d_sl["serverless"] is True
    assert d_sl["code"] == "SERVERLESS_READONLY"


# ---------------------------------------------------------------------------
# 7. Vercel Serverless (api/index.py) WSGI 导入与只读/jieba 缓存烟雾测试
# ---------------------------------------------------------------------------

def test_vercel_wsgi_import_and_readonly_safety():
    env = os.environ.copy()
    env["VERCEL"] = "1"
    index_path = str(REPO_ROOT / "api" / "index.py")
    script = """
import importlib.util, tempfile
spec = importlib.util.spec_from_file_location("vercel_index", %r)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
app = mod.app

import jieba
import app.database as db

assert jieba.dt.tmp_dir is not None
try:
    db.init_db()
    raise AssertionError("init_db must fail in serverless mode")
except RuntimeError:
    pass

client = app.test_client()
r1 = client.get("/api/health")
assert r1.status_code == 200
h = r1.get_json()
assert h["serverless"] is True
assert h["total_jobs"] >= 269

r2 = client.get("/api/jobs?q=车辆工程&page_size=5")
assert r2.status_code == 200
j = r2.get_json()
assert j["total"] > 0
print("VERCEL_WSGI_OK")
""" % index_path

    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tempfile.gettempdir(),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Vercel WSGI 子进程失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "VERCEL_WSGI_OK" in proc.stdout


# ---------------------------------------------------------------------------
# 8. 安全响应头、CSS overflow-x 规范与静态密钥卫生检查
# ---------------------------------------------------------------------------

def test_security_headers_on_pages_and_api(client):
    r_page = client.get("/")
    assert r_page.status_code == 200
    assert r_page.headers.get("X-Content-Type-Options") == "nosniff"
    assert r_page.headers.get("X-Frame-Options") == "DENY"
    assert r_page.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    csp = r_page.headers.get("Content-Security-Policy", "")
    assert "script-src 'self'" in csp

    r_api = client.get("/api/health")
    assert r_api.status_code == 200
    assert "no-store" in (r_api.headers.get("Cache-Control") or "")
    assert r_api.headers.get("X-Content-Type-Options") == "nosniff"


def test_css_forbids_root_overflow_x_hidden():
    css_path = REPO_ROOT / "static" / "styles.css"
    css = re.sub(r"/\*.*?\*/", "", css_path.read_text(encoding="utf-8"), flags=re.S)
    # 检查 html / body 选择器块中禁止出现 overflow-x: hidden
    for match in re.finditer(r"([^{}]+)\{([^{}]+)\}", css):
        selectors = [s.strip().lower() for s in match.group(1).split(",")]
        body_block = match.group(2).lower()
        if any(sel in ("html", "body") for sel in selectors):
            assert not re.search(r"overflow-x\s*:\s*hidden", body_block), (
                f"禁止在 html/body 设置 overflow-x: hidden: {match.group(0)}"
            )


def test_static_secret_hygiene_and_csp_compliance():
    # .env 与 .vercel 不应被 Git 跟踪
    ls_proc = subprocess.run(
        ["git", "ls-files"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
    )
    if ls_proc.returncode == 0:
        tracked = set(ls_proc.stdout.splitlines())
        assert ".env" not in tracked
        assert ".vercel" not in tracked
        assert "data/railway_jobs.db" not in tracked

    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore
    assert ".vercel" in gitignore

    html = (REPO_ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    js = (REPO_ROOT / "static" / "app.js").read_text(encoding="utf-8")
    css = (REPO_ROOT / "static" / "styles.css").read_text(encoding="utf-8")

    for asset_text in (html, js, css):
        assert "stdu2026" not in asset_text
        assert not re.search(r"\bsk-[A-Za-z0-9]{12,}", asset_text)

    assert not re.search(r"\sonclick\s*=", html, re.I)
    assert not re.search(r"\sonclick\s*=", js, re.I)
