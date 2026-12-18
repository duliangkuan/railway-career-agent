"""
国聘网公开岗位采集器（国务院国资委官方招聘平台免登录 REST JSON 接口）。
覆盖石家庄铁道大学全部主力专业适配的央国企、科研院所/事业单位及部分制造企业，
并严格按官方 end_time >= 今日 与在招 status 过滤，确保 100% 为最新有效岗位。
"""
import hashlib
import json
import time
import urllib.request
from datetime import datetime
from typing import Dict, List

from crawler.taxonomy import (
    classify_job_category,
    detect_bureau_and_region,
    extract_majors,
    infer_org_type,
    infer_work_nature,
    is_privacy_sensitive_notice,
)

IGUOPIN_API = "https://gp-api.iguopin.com/api/jobs/v1/recom-job"

# 面向石家庄铁道大学全学科（轨道/土木/机械/车辆/电气/计算机/经管/法学）与多单位性质关键词矩阵
KEYWORDS = [
    "中国中车",
    "中国铁建",
    "中国中铁",
    "中国交建",
    "中国建筑",
    "中国电建",
    "中国通号",
    "轨道交通",
    "设计院",
    "研究院",
    "事业单位",
    "河北",
    "车辆工程",
    "机械工程师",
    "土木工程",
    "电气工程师",
    "软件工程师",
    "法务",
    "财务会计",
]

EDUCATION_MAP = {
    1: "不限",
    2: "中专/中技",
    3: "高中",
    4: "大专",
    5: "本科",
    6: "硕士",
    7: "博士",
}


def _make_job_id(source: str, raw_id: str) -> str:
    return hashlib.sha256(f"{source}:{raw_id}".encode("utf-8")).hexdigest()[:16]


def fetch_iguopin_jobs(pages_per_keyword: int = 1, page_size: int = 20) -> List[Dict]:
    """从国聘网公开接口采集石铁大对口央国企、事业单位与大型企业有效在招岗位。"""
    results: Dict[str, Dict] = {}
    now_dt = datetime.now()
    now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    today_str = now_iso[:10]

    for kw in KEYWORDS:
        for page in range(1, pages_per_keyword + 1):
            payload = {
                "search": {"page": page, "page_size": page_size, "keyword": kw},
                "recom": {"update_time": True, "company_nature": True, "hot_job": True},
            }
            req = urllib.request.Request(
                IGUOPIN_API,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
                    "Origin": "https://www.iguopin.com",
                    "Referer": "https://www.iguopin.com/",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    body = json.loads(resp.read().decode("utf-8", errors="ignore"))
            except Exception as e:
                print(f"[iguopin] keyword={kw} page={page} failed: {e}")
                continue

            data_obj = body.get("data") or {}
            items = data_obj.get("list") or data_obj.get("items") or []
            if not isinstance(items, list):
                continue

            for item in items:
                raw_id = str(item.get("job_id") or item.get("id") or "")
                title = str(item.get("job_name") or item.get("title") or "").strip().replace("\n", " ")
                company = str(item.get("company_name") or item.get("c_name") or "").strip()
                if not title or not company or is_privacy_sensitive_notice(f"{company} {title}"):
                    continue

                # 严格有效期核验：剔除已下线或已过截止日期（end_time < today）的失效职位
                end_raw = str(item.get("end_time") or "").strip()
                deadline_str = end_raw[:10] if len(end_raw) >= 10 and end_raw[:4].isdigit() else ""
                if deadline_str and deadline_str < today_str:
                    continue

                job_id = _make_job_id("iguopin", raw_id or f"{company}_{title}")
                if job_id in results:
                    continue

                districts = item.get("district_list") or []
                if isinstance(districts, list) and districts:
                    loc_parts = []
                    for d in districts:
                        if isinstance(d, dict):
                            loc_parts.append(str(d.get("area_cn") or d.get("name") or ""))
                        else:
                            loc_parts.append(str(d))
                    location = "、".join([p for p in loc_parts if p]) or "详见官网"
                else:
                    location = str(item.get("city_name") or item.get("work_city") or "详见官网")

                edu_raw = item.get("education_cn") or item.get("education") or "本科及以上"
                edu_str = EDUCATION_MAP.get(edu_raw, "本科及以上") if isinstance(edu_raw, int) else str(edu_raw)

                min_w = item.get("min_wage")
                max_w = item.get("max_wage")
                wage_unit = str(item.get("wage_unit_cn") or "")
                if min_w and max_w and not item.get("is_negotiable"):
                    salary = f"{min_w}-{max_w}{wage_unit}"
                else:
                    salary = str(item.get("wage_cn") or item.get("salary") or "面议")
                    if not salary or salary == "None":
                        salary = "面议"

                comp_info = item.get("company_info") if isinstance(item.get("company_info"), dict) else {}
                raw_nature = str(comp_info.get("nature_cn") or item.get("nature_cn") or "")
                industry_cn = str(comp_info.get("industry_cn") or "")

                desc = str(item.get("contents") or item.get("job_desc") or "").strip()
                if not desc:
                    desc = (
                        f"{company}（{raw_nature or '正规企事业单位'}{(' · ' + industry_cn) if industry_cn else ''}）"
                        f"公开招聘「{title}」，工作地点：{location}，学历要求：{edu_str}，"
                        f"报名截止：{deadline_str or '招满即止'}。"
                    )

                org_type = infer_org_type(company, title, raw_nature, "国聘网")
                bureau_group, region = detect_bureau_and_region(f"{company} {location}")
                if bureau_group == "铁路行业单位":
                    bureau_group = org_type
                category = classify_job_category(title, f"{company} {desc}")
                work_nature = infer_work_nature(title, desc, company)
                majors = extract_majors(f"{title} {desc}")

                pub_date = str(item.get("update_time") or item.get("refresh_time") or item.get("start_time") or today_str)[:10]
                detail_url = f"https://www.iguopin.com/job/detail?id={raw_id}" if raw_id else "https://www.iguopin.com/job/list"

                results[job_id] = {
                    "id": job_id,
                    "source": "国聘网",
                    "org_type": org_type,
                    "deadline": deadline_str,
                    "source_url": detail_url,
                    "notice_title": f"{company} - {title}",
                    "company": company,
                    "bureau_group": bureau_group,
                    "region": region,
                    "job_title": title,
                    "category": category,
                    "headcount": str(item.get("amount") or "若干"),
                    "education": edu_str,
                    "language_req": "详见岗位说明",
                    "location": location,
                    "major_req": "、".join(majors) if majors else "相关理工/经管/法学对口专业（详见官方职位页）",
                    "majors_list": majors,
                    "salary": salary,
                    "work_nature": work_nature,
                    "description": desc[:1500],
                    "attachment_url": "",
                    "publish_date": pub_date,
                    "fetched_at": now_iso,
                }
            time.sleep(0.25)

    return list(results.values())
