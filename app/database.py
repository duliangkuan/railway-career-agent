"""
SQLite 持久化存储与 JSON 快照加载层。
支持：
1. 本地/服务器模式：读写 SQLite（data/railway_jobs.db），增量 upsert 岗位与同步日志；
2. Serverless 只读回退模式（如 Vercel）：若 SQLite 不可写，自动回退读取 data/jobs_snapshot.json。
"""
import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "railway_jobs.db")
SNAPSHOT_PATH = os.path.join(DATA_DIR, "jobs_snapshot.json")


def _get_conn() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = _get_conn()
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
            fetched_at TEXT
        )
        """
    )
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
    conn.close()


def upsert_jobs(jobs: List[Dict[str, Any]]) -> Tuple[int, int]:
    """增量写入岗位，返回 (新增条数, 更新条数)。"""
    init_db()
    conn = _get_conn()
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

        cur.execute(
            """
            INSERT INTO jobs (
                id, source, source_url, notice_title, company, bureau_group, region,
                job_title, category, headcount, education, language_req, location,
                major_req, majors_json, salary, work_nature_json, description,
                attachment_url, publish_date, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                fetched_at=excluded.fetched_at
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
            ),
        )
    conn.commit()
    conn.close()
    return new_count, updated_count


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
    init_db()
    conn = _get_conn()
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


def load_all_jobs() -> List[Dict[str, Any]]:
    """优先从 SQLite 读取，若无 SQLite（例如 Vercel 无状态部署）则从 JSON 快照加载。"""
    if os.path.exists(DB_PATH):
        try:
            conn = _get_conn()
            rows = conn.execute("SELECT * FROM jobs ORDER BY publish_date DESC, fetched_at DESC").fetchall()
            conn.close()
            if rows:
                return [_row_to_job(r) for r in rows]
        except Exception:
            pass
    if os.path.exists(SNAPSHOT_PATH):
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
            payload = json.load(f)
            return payload.get("jobs", [])
    return []


def load_sync_logs(limit: int = 10) -> List[Dict[str, Any]]:
    if os.path.exists(DB_PATH):
        try:
            conn = _get_conn()
            rows = conn.execute(
                "SELECT * FROM sync_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            conn.close()
            if rows:
                return [dict(r) for r in rows]
        except Exception:
            pass
    if os.path.exists(SNAPSHOT_PATH):
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
            payload = json.load(f)
            return payload.get("sync_logs", [])[:limit]
    return []


def export_snapshot() -> str:
    """将当前岗位库与最近同步日志导出为 JSON 快照，供 GitHub Actions / Serverless 公网端直接加载。"""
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
