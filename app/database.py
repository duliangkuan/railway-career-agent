"""
SQLite 持久化存储与 JSON 快照加载层。
支持：
1. 本地/服务器模式：读路径以只读 URI 打开 SQLite（data/railway_jobs.db），写路径增量 upsert 岗位与同步日志；
2. Serverless 只读回退模式（如 Vercel）：直接读取 data/jobs_snapshot.json，并显式拒绝写操作。
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Tuple

from crawler.taxonomy import (
    NON_JOB_FILTER_EXTRA,
    infer_org_type,
    is_privacy_sensitive_notice,
    is_unrelated_discipline,
)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "railway_jobs.db")
SNAPSHOT_PATH = os.path.join(DATA_DIR, "jobs_snapshot.json")

IS_SERVERLESS = bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))


def _is_serverless() -> bool:
    return bool(IS_SERVERLESS or os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))


def _require_writable() -> None:
    if _is_serverless():
        raise RuntimeError("Serverless environment is read-only")


def _get_rw_conn() -> sqlite3.Connection:
    _require_writable()
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _get_ro_conn() -> sqlite3.Connection:
    uri = f"{Path(DB_PATH).resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    _require_writable()
    conn = _get_rw_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                source_url TEXT,
                notice_title TEXT,
                company TEXT NOT NULL,
                bureau_group TEXT,
                region TEXT,
                job_title TEXT NOT NULL,
                category TEXT,
                headcount TEXT,
                education TEXT,
                language_req TEXT,
                location TEXT,
                major_req TEXT,
                majors_json TEXT,
                salary TEXT,
                work_nature_json TEXT,
                description TEXT,
                attachment_url TEXT,
                publish_date TEXT,
                fetched_at TEXT,
                org_type TEXT DEFAULT '',
                deadline TEXT DEFAULT ''
            )
            """
        )
        existing_cols = {row[1] for row in cur.execute("PRAGMA table_info(jobs)").fetchall()}
        if "org_type" not in existing_cols:
            cur.execute("ALTER TABLE jobs ADD COLUMN org_type TEXT DEFAULT ''")
        if "deadline" not in existing_cols:
            cur.execute("ALTER TABLE jobs ADD COLUMN deadline TEXT DEFAULT ''")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT,
                finished_at TEXT,
                trigger_type TEXT,
                rczp_count INTEGER DEFAULT 0,
                iguopin_count INTEGER DEFAULT 0,
                total_jobs INTEGER DEFAULT 0,
                new_jobs INTEGER DEFAULT 0,
                status TEXT,
                message TEXT
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_category ON jobs(category)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_bureau ON jobs(bureau_group)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source)")
        conn.commit()
    finally:
        conn.close()


def upsert_jobs(jobs: List[Dict[str, Any]]) -> Tuple[int, int]:
    """增量写入岗位，返回 (新增条数, 更新条数)。"""
    _require_writable()
    init_db()
    conn = _get_rw_conn()
    try:
        cur = conn.cursor()
        existing_ids = {row[0] for row in cur.execute("SELECT id FROM jobs").fetchall()}
        new_count = 0
        updated_count = 0

        for j in jobs:
            jid = j["id"]
            if jid in existing_ids:
                updated_count += 1
            else:
                new_count += 1
                existing_ids.add(jid)

            org_type = j.get("org_type") or infer_org_type(
                j.get("company", ""), j.get("job_title", ""), "", j.get("source", "")
            )
            deadline = str(j.get("deadline") or "").strip()[:10]

            cur.execute(
                """
                INSERT INTO jobs (
                    id, source, source_url, notice_title, company, bureau_group, region,
                    job_title, category, headcount, education, language_req, location,
                    major_req, majors_json, salary, work_nature_json, description,
                    attachment_url, publish_date, fetched_at, org_type, deadline
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source=excluded.source,
                    source_url=excluded.source_url,
                    notice_title=excluded.notice_title,
                    company=excluded.company,
                    bureau_group=excluded.bureau_group,
                    region=excluded.region,
                    job_title=excluded.job_title,
                    category=excluded.category,
                    headcount=excluded.headcount,
                    education=excluded.education,
                    language_req=excluded.language_req,
                    location=excluded.location,
                    major_req=excluded.major_req,
                    majors_json=excluded.majors_json,
                    salary=excluded.salary,
                    work_nature_json=excluded.work_nature_json,
                    description=excluded.description,
                    attachment_url=excluded.attachment_url,
                    publish_date=excluded.publish_date,
                    fetched_at=excluded.fetched_at,
                    org_type=excluded.org_type,
                    deadline=excluded.deadline
                """,
                (
                    jid,
                    j.get("source", ""),
                    j.get("source_url", ""),
                    j.get("notice_title", ""),
                    j.get("company", ""),
                    j.get("bureau_group", ""),
                    j.get("region", ""),
                    j.get("job_title", ""),
                    j.get("category", ""),
                    j.get("headcount", ""),
                    j.get("education", ""),
                    j.get("language_req", ""),
                    j.get("location", ""),
                    j.get("major_req", ""),
                    json.dumps(j.get("majors_list") or [], ensure_ascii=False),
                    j.get("salary", ""),
                    json.dumps(j.get("work_nature") or [], ensure_ascii=False),
                    j.get("description", ""),
                    j.get("attachment_url", ""),
                    j.get("publish_date", ""),
                    j.get("fetched_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                    org_type,
                    deadline,
                ),
            )
        conn.commit()
        return new_count, updated_count
    finally:
        conn.close()


def record_sync_log(
    started_at: str,
    finished_at: str,
    trigger_type: str,
    rczp_count: int,
    iguopin_count: int,
    total_jobs: int,
    new_jobs: int,
    status: str,
    message: str,
) -> None:
    _require_writable()
    init_db()
    conn = _get_rw_conn()
    try:
        conn.execute(
            """
            INSERT INTO sync_logs (
                started_at, finished_at, trigger_type, rczp_count, iguopin_count,
                total_jobs, new_jobs, status, message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (started_at, finished_at, trigger_type, rczp_count, iguopin_count, total_jobs, new_jobs, status, message),
        )
        conn.commit()
    finally:
        conn.close()


def _row_to_job(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["majors_list"] = json.loads(d.pop("majors_json") or "[]")
    except Exception:
        d["majors_list"] = []
    try:
        d["work_nature"] = json.loads(d.pop("work_nature_json") or "[]")
    except Exception:
        d["work_nature"] = []
    return d


def purge_expired_jobs(max_stale_days: int = 90) -> int:
    """
    每次 24 小时自动刷新后执行：
    1. 自动物理清退明确报名截止日期已过（deadline < today）的失效岗位；
    2. 自动清退无截止日期但发布超过 max_stale_days 天未再更新的陈旧岗位；
    3. 为历史存量空 org_type 记录补齐标准五大单位性质标签。
    返回本次清退的过期岗位条数。
    """
    _require_writable()
    init_db()
    today_str = datetime.now().strftime("%Y-%m-%d")
    stale_cutoff = (datetime.now() - timedelta(days=max_stale_days)).strftime("%Y-%m-%d")

    conn = _get_rw_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            DELETE FROM jobs
            WHERE (deadline IS NOT NULL AND deadline != '' AND deadline < ?)
               OR ((deadline IS NULL OR deadline = '') AND publish_date IS NOT NULL AND publish_date != '' AND publish_date < ?)
            """,
            (today_str, stale_cutoff),
        )
        purged = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

        # 清理非石铁大相关学科（纯临床医护/幼教等）与非招聘成绩通知，并重新校准全部记录的 org_type 与分类名
        all_rows = cur.execute(
            "SELECT id, company, job_title, notice_title, source, org_type, category FROM jobs"
        ).fetchall()
        for r in all_rows:
            full_txt = f"{r['company'] or ''} {r['job_title'] or ''} {r['notice_title'] or ''}"
            if (
                is_privacy_sensitive_notice(full_txt)
                or is_unrelated_discipline(full_txt)
                or any(bad in full_txt for bad in NON_JOB_FILTER_EXTRA)
            ):
                cur.execute("DELETE FROM jobs WHERE id = ?", (r["id"],))
                purged += 1
                continue
            raw_hint = "机关/事业单位" if (r["source"] == "高校选调与行业校招网" and any(k in full_txt for k in ["选调", "事业", "公务员"])) else ""
            # 若原记录已有来自国聘/24365 API 的明确事业单位/央国企判定则保留或校准
            new_ot = infer_org_type(r["company"], r["job_title"], raw_hint, r["source"])
            if r["org_type"] in ("事业单位/科研院所", "公务员/选调生") and new_ot == "私企/民企":
                # 只要不是公司后缀，保留 API 原始机关事业属性
                if not any(k in (r["company"] or "") for k in ["有限公司", "股份", "集团", "企业"]):
                    new_ot = r["org_type"]
            new_cat = r["category"] or "行业综合岗位"
            if new_cat == "轨道装备研发与制造":
                new_cat = "轨道与制造研发"
            elif new_cat == "铁路综合岗位":
                new_cat = "行业综合岗位"
            if new_ot != r["org_type"] or new_cat != r["category"]:
                cur.execute("UPDATE jobs SET org_type = ?, category = ? WHERE id = ?", (new_ot, new_cat, r["id"]))

        conn.commit()
        return purged
    finally:
        conn.close()


def _is_safe_job(job: Any) -> bool:
    if not isinstance(job, dict):
        return False
    notice = str(job.get("notice_title") or "")
    title = str(job.get("job_title") or "")
    comp = str(job.get("company") or "")
    full_txt = f"{comp} {notice} {title}"
    if is_privacy_sensitive_notice(full_txt) or is_unrelated_discipline(full_txt):
        return False
    if any(bad in full_txt for bad in NON_JOB_FILTER_EXTRA):
        return False
    # 读路径实时拦截已过截止日期的岗位，确保前端展示 100% 有效
    dl = str(job.get("deadline") or "").strip()[:10]
    if len(dl) == 10 and dl[:4].isdigit():
        if dl < datetime.now().strftime("%Y-%m-%d"):
            return False
    if not job.get("org_type"):
        job["org_type"] = infer_org_type(
            comp,
            title,
            "",
            str(job.get("source") or ""),
        )
    return True


def _read_snapshot_payload() -> Dict[str, Any]:
    if not os.path.exists(SNAPSHOT_PATH):
        return {}
    try:
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
            payload = json.load(f)
            return payload if isinstance(payload, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def load_all_jobs() -> List[Dict[str, Any]]:
    """优先从只读 SQLite 读取，若为 Serverless 或无 SQLite 则从 JSON 快照加载，并做隐私合规过滤。"""
    raw_jobs: List[Dict[str, Any]] = []
    if not _is_serverless() and os.path.exists(DB_PATH):
        conn = None
        try:
            conn = _get_ro_conn()
            rows = conn.execute("SELECT * FROM jobs ORDER BY publish_date DESC, fetched_at DESC").fetchall()
            if rows:
                raw_jobs = [_row_to_job(r) for r in rows]
        except Exception:
            raw_jobs = []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    if not raw_jobs:
        payload = _read_snapshot_payload()
        jobs_list = payload.get("jobs", [])
        if isinstance(jobs_list, list):
            raw_jobs = jobs_list

    return [j for j in raw_jobs if _is_safe_job(j)]


def load_sync_logs(limit: int = 10) -> List[Dict[str, Any]]:
    safe_limit = max(1, min(100, int(limit))) if isinstance(limit, int) and not isinstance(limit, bool) else 10
    if not _is_serverless() and os.path.exists(DB_PATH):
        conn = None
        try:
            conn = _get_ro_conn()
            rows = conn.execute(
                "SELECT * FROM sync_logs ORDER BY id DESC LIMIT ?", (safe_limit,)
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    payload = _read_snapshot_payload()
    logs = payload.get("sync_logs", [])
    if isinstance(logs, list):
        return [item for item in logs if isinstance(item, dict)][:safe_limit]
    return []


def load_snapshot_metadata() -> Dict[str, Any]:
    """安全读取快照更新时间与条数元数据。"""
    payload = _read_snapshot_payload()
    updated_at = str(payload.get("updated_at") or "").strip()
    total_jobs = payload.get("total_jobs")
    if not isinstance(total_jobs, int) or isinstance(total_jobs, bool):
        jobs = payload.get("jobs")
        total_jobs = len(jobs) if isinstance(jobs, list) else 0
    if not updated_at:
        logs = load_sync_logs(1)
        if logs:
            updated_at = str(logs[0].get("finished_at") or logs[0].get("started_at") or "").strip()
    return {
        "updated_at": updated_at,
        "total_jobs": total_jobs,
    }


def export_snapshot() -> str:
    """将当前岗位库与最近同步日志导出为 JSON 快照，供 GitHub Actions / Serverless 公网端直接加载。"""
    _require_writable()
    jobs = load_all_jobs()
    logs = load_sync_logs(10)
    os.makedirs(DATA_DIR, exist_ok=True)
    payload = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_jobs": len(jobs),
        "sync_logs": logs,
        "jobs": jobs,
    }
    with open(SNAPSHOT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return SNAPSHOT_PATH
