"""
国聘网公开岗位采集器（免登录 REST JSON 接口）。
仅采集中国中车、中国铁建、中国中铁等轨道交通重点央企的公开招聘岗位，不涉及个人隐私数据。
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
    infer_work_nature,
)

IGUOPIN_API = "https://gp-api.iguopin.com/api/jobs/v1/recom-job"
KEYWORDS = ["中国中车", "中国铁建", "中国中铁", "轨道交通"]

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
    """从国聘网公开推荐/搜索接口采集轨道交通相关央企岗位。"""
    results: Dict[str, Dict] = {}
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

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
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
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
                title = str(item.get("job_name") or item.get("title") or "").strip()
                company = str(item.get("company_name") or item.get("c_name") or "").strip()
                if not title or not company:
                    continue

                # 只保留与铁路/轨道交通/中车/中铁/铁建强相关的企业或岗位
                combined_check = f"{company} {title}"
                if not any(
                    k in combined_check
                    for k in ["中车", "铁路", "铁道", "轨道", "中铁", "铁建", "机车", "动车", "通号", "交控"]
                ):
                    continue

                job_id = _make_job_id("iguopin", raw_id or f"{company}_{title}")
                if job_id in results:
                    continue

                # 解析城市/地点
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
                if isinstance(edu_raw, int):
                    edu_str = EDUCATION_MAP.get(edu_raw, "本科及以上")
                else:
                    edu_str = str(edu_raw)

                salary = str(item.get("wage_cn") or item.get("salary") or "面议")
                if not salary or salary == "None":
                    salary = "面议"

                tags_raw = item.get("tag_list") or item.get("tags") or []
                tag_texts = []
                if isinstance(tags_raw, list):
                    for t in tags_raw:
                        if isinstance(t, dict):
                            tag_texts.append(str(t.get("name") or t.get("label") or ""))
                        else:
                            tag_texts.append(str(t))

                desc = str(item.get("contents") or item.get("job_desc") or item.get("description") or "").strip()
                if not desc:
                    desc = f"{company}公开招聘{title}，工作地点：{location}，学历要求：{edu_str}，标签：{'/'.join([x for x in tag_texts if x])}。"

                bureau_group, region = detect_bureau_and_region(f"{company} {location}")
                category = classify_job_category(title, f"{company} {desc}")
                work_nature = infer_work_nature(title, desc, company)
                majors = extract_majors(f"{title} {desc} {' '.join(tag_texts)}")

                pub_date = str(item.get("update_time") or item.get("create_time") or now_iso[:10])[:10]
                detail_url = f"https://www.iguopin.com/job/detail?id={raw_id}" if raw_id else "https://www.iguopin.com/job/list"

                results[job_id] = {
                    "id": job_id,
                    "source": "国聘网",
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
                    "major_req": "、".join(majors) if majors else "机械/车辆/电气/土木/计算机等相近专业（详见官网）",
                    "majors_list": majors,
                    "salary": salary,
                    "work_nature": work_nature,
                    "description": desc[:1500],
                    "attachment_url": "",
                    "publish_date": pub_date,
                    "fetched_at": now_iso,
                }
            time.sleep(0.4)

    return list(results.values())


if __name__ == "__main__":
    jobs = fetch_iguopin_jobs(pages_per_keyword=1, page_size=15)
    print(f"Fetched {len(jobs)} iguopin railway-sector jobs.")
    for j in jobs[:5]:
        print(" -", j["company"], "|", j["job_title"], "|", j["location"], "|", j["education"], "|", j["category"])
