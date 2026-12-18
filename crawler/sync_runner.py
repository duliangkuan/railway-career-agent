"""
五大权威公开数据源同步与 24 小时过期自动淘汰调度引擎：
1. 中国铁路人才招聘网（国铁 18 局校招公告明细）
2. 国聘网（央国企、科研院所/事业单位、制造企业，带 end_time 有效期校验）
3. 教育部 24365 国家大学生就业服务平台（选调/事业/央国企/比亚迪长城等优质私企）
4. 高校选调生与行业校招网（各省选调生、公务员招考与地铁交投专场公告）
5. 名企官网直招（腾讯等头部科技企业在线岗位）
同步后自动运行 purge_expired_jobs() 清退过期与超期陈旧岗位，并刷新 data/jobs_snapshot.json。
"""
import argparse
import json
import os
from datetime import datetime
from typing import Any, Dict

from app.database import (
    BASE_DIR,
    export_snapshot,
    load_all_jobs,
    load_sync_logs,
    purge_expired_jobs,
    record_sync_log,
    upsert_jobs,
)
from crawler.campus_gov_crawler import fetch_campus_gov_jobs
from crawler.iguopin_crawler import fetch_iguopin_jobs
from crawler.ncss_crawler import fetch_ncss_jobs
from crawler.rczp_crawler import fetch_rczp_jobs
from crawler.taxonomy import COMMON_MAJORS, ORG_TYPES, RAILWAY_BUREAUS, RAILWAY_GLOSSARY
from crawler.tech_private_crawler import fetch_tech_private_jobs


def _export_qoder_function_data() -> None:
    """若存在 qoder_functions 目录，自动同步最新快照到 jobs_data.ts。"""
    qoder_dir = os.path.join(BASE_DIR, "qoder_functions")
    if not os.path.isdir(qoder_dir):
        return
    jobs = load_all_jobs()
    logs = load_sync_logs(8)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ts_content = (
        "// Auto-generated snapshot data for Qoder Sites Edge Function (CN domestic runtime)\n"
        f"export const SNAPSHOT_UPDATED_AT: string = {json.dumps(now_str, ensure_ascii=False)};\n"
        f"export const ORG_TYPES: string[] = {json.dumps(ORG_TYPES, ensure_ascii=False)};\n"
        f"export const COMMON_MAJORS: string[] = {json.dumps(COMMON_MAJORS, ensure_ascii=False)};\n"
        f"export const RAILWAY_BUREAUS: Record<string, {{full: string; region: string; province: string}}> = {json.dumps(RAILWAY_BUREAUS, ensure_ascii=False)};\n"
        f"export const RAILWAY_GLOSSARY: Record<string, {{category: string; meaning: string; aliases: string}}> = {json.dumps(RAILWAY_GLOSSARY, ensure_ascii=False)};\n"
        f"export const SYNC_LOGS: any[] = {json.dumps(logs, ensure_ascii=False)};\n"
        f"export const JOBS_DATA: any[] = {json.dumps(jobs, ensure_ascii=False)};\n"
    )
    with open(os.path.join(qoder_dir, "jobs_data.ts"), "w", encoding="utf-8") as f:
        f.write(ts_content)


def run_sync(
    trigger_type: str = "manual",
    rczp_max_notices: int = 22,
    iguopin_pages: int = 1,
    ncss_limit: int = 12,
    tech_limit: int = 8,
) -> Dict[str, Any]:
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    counts: Dict[str, int] = {
        "rczp": 0,
        "iguopin": 0,
        "ncss": 0,
        "campus_gov": 0,
        "tech_private": 0,
    }
    all_fetched = []
    errors = []

    sources_plan = [
        ("rczp", lambda: fetch_rczp_jobs(max_notices=rczp_max_notices)),
        ("iguopin", lambda: fetch_iguopin_jobs(pages_per_keyword=iguopin_pages, page_size=18)),
        ("ncss", lambda: fetch_ncss_jobs(limit_per_keyword=ncss_limit, max_age_days=75)),
        ("campus_gov", lambda: fetch_campus_gov_jobs()),
        ("tech_private", lambda: fetch_tech_private_jobs(page_size=tech_limit)),
    ]

    for name, fn in sources_plan:
        try:
            batch = fn()
            counts[name] = len(batch)
            all_fetched.extend(batch)
            print(f"[sync] {name}: fetched {len(batch)} active jobs.")
        except Exception as e:
            errors.append(f"{name}: {e}")
            print(f"[sync] {name} error: {e}")

    new_jobs, updated_jobs = upsert_jobs(all_fetched) if all_fetched else (0, 0)
    purged_jobs = purge_expired_jobs(max_stale_days=90)
    total_jobs = len(load_all_jobs())
    finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    status = "success" if not errors else ("partial" if all_fetched else "failed")
    msg = (
        f"五源同步完成：国铁招聘网 {counts['rczp']} 条、国聘网 {counts['iguopin']} 条、"
        f"教育部24365 {counts['ncss']} 条、高校选调公考网 {counts['campus_gov']} 条、名企直招 {counts['tech_private']} 条；"
        f"新增 {new_jobs} 条，更新 {updated_jobs} 条，自动清退过期失效 {purged_jobs} 条，当前有效在招总计 {total_jobs} 条。"
    )
    if errors:
        msg += " 部分源告警：" + "; ".join(errors)

    record_sync_log(
        started_at=started_at,
        finished_at=finished_at,
        trigger_type=trigger_type,
        rczp_count=counts["rczp"],
        iguopin_count=counts["iguopin"] + counts["ncss"] + counts["campus_gov"] + counts["tech_private"],
        total_jobs=total_jobs,
        new_jobs=new_jobs,
        status=status,
        message=msg,
    )
    snapshot_path = export_snapshot()
    _export_qoder_function_data()

    return {
        "status": status,
        "started_at": started_at,
        "finished_at": finished_at,
        "counts": counts,
        "new_jobs": new_jobs,
        "updated_jobs": updated_jobs,
        "purged_jobs": purged_jobs,
        "total_jobs": total_jobs,
        "snapshot_path": snapshot_path,
        "message": msg,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="同步五大权威公开招聘源并自动清退过期岗位")
    parser.add_argument("--trigger", default="cli", help="触发方式：cli / manual / scheduled_24h / github-actions")
    parser.add_argument("--rczp-notices", type=int, default=22, help="国铁招聘网最大解析公告数")
    parser.add_argument("--iguopin-pages", type=int, default=1, help="国聘网每个关键词翻页数")
    parser.add_argument("--ncss-limit", type=int, default=12, help="24365每个关键词抓取数")
    parser.add_argument("--tech-limit", type=int, default=8, help="名企直招每个关键词抓取数")
    args = parser.parse_args()

    res = run_sync(
        trigger_type=args.trigger,
        rczp_max_notices=args.rczp_notices,
        iguopin_pages=args.iguopin_pages,
        ncss_limit=args.ncss_limit,
        tech_limit=args.tech_limit,
    )
    print(res["message"])
