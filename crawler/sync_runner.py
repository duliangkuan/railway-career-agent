"""
双源数据同步调度脚本：
依次执行中国铁路人才招聘网（rczp）+ 国聘网（iguopin）采集，
增量写入 SQLite 并导出 data/jobs_snapshot.json。
"""
import argparse
from datetime import datetime
from typing import Dict, Any

from app.database import export_snapshot, load_all_jobs, record_sync_log, upsert_jobs
from crawler.iguopin_crawler import fetch_iguopin_jobs
from crawler.rczp_crawler import fetch_rczp_jobs


def run_sync(
    trigger_type: str = "manual",
    rczp_max_notices: int = 20,
    iguopin_pages: int = 2,
) -> Dict[str, Any]:
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rczp_jobs = []
    iguopin_jobs = []
    errors = []

    try:
        rczp_jobs = fetch_rczp_jobs(max_notices=rczp_max_notices)
    except Exception as e:
        errors.append(f"rczp error: {e}")

    try:
        iguopin_jobs = fetch_iguopin_jobs(pages_per_keyword=iguopin_pages, page_size=20)
    except Exception as e:
        errors.append(f"iguopin error: {e}")

    all_fetched = rczp_jobs + iguopin_jobs
    new_jobs, updated_jobs = upsert_jobs(all_fetched) if all_fetched else (0, 0)
    total_jobs = len(load_all_jobs())
    finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    status = "success" if not errors else ("partial" if all_fetched else "failed")
    msg = (
        f"采集完成：国铁招聘网 {len(rczp_jobs)} 条，国聘网 {len(iguopin_jobs)} 条；"
        f"新增 {new_jobs} 条，更新 {updated_jobs} 条，当前总计 {total_jobs} 条。"
    )
    if errors:
        msg += " 异常：" + "; ".join(errors)

    record_sync_log(
        started_at=started_at,
        finished_at=finished_at,
        trigger_type=trigger_type,
        rczp_count=len(rczp_jobs),
        iguopin_count=len(iguopin_jobs),
        total_jobs=total_jobs,
        new_jobs=new_jobs,
        status=status,
        message=msg,
    )
    snapshot_path = export_snapshot()
    return {
        "status": status,
        "started_at": started_at,
        "finished_at": finished_at,
        "rczp_count": len(rczp_jobs),
        "iguopin_count": len(iguopin_jobs),
        "new_jobs": new_jobs,
        "updated_jobs": updated_jobs,
        "total_jobs": total_jobs,
        "snapshot_path": snapshot_path,
        "message": msg,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="同步中国铁路人才招聘网与国聘网公开岗位数据")
    parser.add_argument("--trigger", default="cli", help="触发方式：cli / manual / scheduled / github-actions")
    parser.add_argument("--rczp-notices", type=int, default=20, help="国铁招聘网最大解析公告数")
    parser.add_argument("--iguopin-pages", type=int, default=2, help="国聘网每个关键词翻页数")
    args = parser.parse_args()

    res = run_sync(
        trigger_type=args.trigger,
        rczp_max_notices=args.rczp_notices,
        iguopin_pages=args.iguopin_pages,
    )
    print(res["message"])
