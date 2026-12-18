"""
教育部 24365 国家大学生就业服务平台（www.ncss.cn）公开校招岗位采集器。
覆盖面向应届生的选调生/机关事业单位、科研院所、大型央国企及比亚迪/长城汽车等优质私企。
有效性与鲜活度保障：仅收录最近 75 天内更新发布的活跃在招职位，并严格校验单位性质防止标题党误导。
"""
import hashlib
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Dict, List

from crawler.taxonomy import (
    classify_job_category,
    detect_bureau_and_region,
    extract_majors,
    infer_org_type,
    infer_work_nature,
    is_privacy_sensitive_notice,
    is_unrelated_discipline,
)

NCSS_AJAX_URL = "https://www.ncss.cn/student/jobs/jobslist/ajax/"

# 覆盖石铁大全专业与四类就业方向的精准检索词
NCSS_KEYWORDS = [
    "选调生",
    "公务员",
    "税务局",
    "海关",
    "铁路公安",
    "勘察设计院",
    "科学研究院",
    "工程研究所",
    "事业单位 工程",
    "地铁",
    "交通投资",
    "中国中铁",
    "中国铁建",
    "中国建筑",
    "比亚迪",
    "长城汽车",
    "吉利",
    "车辆工程",
    "机械研发",
    "土木工程",
    "电气自动化",
    "轨道交通",
    "嵌入式",
    "软件开发",
    "人工智能",
    "工程造价",
    "法务",
    "财务管理",
]


def _make_job_id(raw_id: str) -> str:
    return hashlib.sha256(f"ncss24365:{raw_id}".encode("utf-8")).hexdigest()[:16]


def fetch_ncss_jobs(limit_per_keyword: int = 12, max_age_days: int = 75) -> List[Dict]:
    """从教育部 24365 平台采集最新活跃应届生校招职位。"""
    results: Dict[str, Dict] = {}
    now_dt = datetime.now()
    now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    cutoff_dt = now_dt - timedelta(days=max_age_days)
    cutoff_str = cutoff_dt.strftime("%Y-%m-%d")

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://www.ncss.cn/student/jobs/index.html",
        "Accept": "application/json",
    }

    for kw in NCSS_KEYWORDS:
        url = f"{NCSS_AJAX_URL}?jobType=&areaCode=&jobName={urllib.parse.quote(kw)}&offset=1&limit={limit_per_keyword}"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception as e:
            print(f"[ncss24365] kw={kw} failed: {e}")
            continue

        items = (payload.get("data") or {}).get("list") or []
        if not isinstance(items, list):
            continue

        for it in items:
            raw_id = str(it.get("jobId") or "").strip()
            title = str(it.get("jobName") or "").strip()
            company = str(it.get("recName") or "").strip()
            if not raw_id or not title or not company:
                continue
            if is_privacy_sensitive_notice(f"{company} {title}") or is_unrelated_discipline(f"{company} {title}"):
                continue
            # 拦截明显标题党（如教培机构写“公务员一般的岗”）
            if "公务员一般" in title or "免笔试" in title:
                continue

            # 解析毫秒级更新时间，严格剔除超过 max_age_days 的陈旧岗位
            ts_ms = it.get("updateDate") or it.get("publishDate")
            if isinstance(ts_ms, (int, float)) and ts_ms > 0:
                pub_date = datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d")
                # 防止部分测试时间戳漂移到未来太远，夹逼到合理显示但保留在招判定
                if pub_date < cutoff_str:
                    continue
                if pub_date > now_iso[:10]:
                    pub_date = now_iso[:10]
            else:
                pub_date = now_iso[:10]

            job_id = _make_job_id(raw_id)
            if job_id in results:
                continue

            raw_prop = str(it.get("recProperty") or "").strip()
            degree = str(it.get("degreeName") or "本科及以上").strip()
            location = str(it.get("areaCodeName") or "全国").strip()
            hc = it.get("headCount")
            headcount = f"{hc}人" if hc else "若干"

            low_pay = it.get("lowMonthPay")
            high_pay = it.get("highMonthPay")
            if low_pay and high_pay and float(high_pay) > 0:
                salary = f"{low_pay:g}-{high_pay:g}K/月"
            else:
                salary = "按单位薪酬标准"

            major_raw = str(it.get("major") or "").strip()
            source_school = str(it.get("sourcesNameCh") or "").strip()

            org_type = infer_org_type(company, title, raw_prop, "国家24365大学生就业平台")
            bureau_group, region = detect_bureau_and_region(f"{company} {location}")
            if bureau_group == "铁路行业单位":
                bureau_group = org_type

            majors = extract_majors(f"{title} {major_raw} {kw}")
            major_req = major_raw if major_raw else ("、".join(majors) if majors else f"{kw}及理工/经管相关专业（详见官方页）")

            desc = (
                f"教育部24365国家大学生就业服务平台在招职位：{company}（{org_type}）公开招聘「{title}」，"
                f"工作地点：{location}，学历要求：{degree}，招聘人数：{headcount}，参考薪资：{salary}。"
                + (f" 联办/信息高校源：{source_school}。" if source_school else "")
            )

            detail_url = f"https://www.ncss.cn/student/jobs/{raw_id}/detail.html"

            results[job_id] = {
                "id": job_id,
                "source": "教育部24365就业平台",
                "org_type": org_type,
                "deadline": "",
                "source_url": detail_url,
                "notice_title": f"{company} - {title}",
                "company": company,
                "bureau_group": bureau_group,
                "region": region,
                "job_title": title,
                "category": classify_job_category(title, f"{company} {desc}"),
                "headcount": headcount,
                "education": degree,
                "language_req": "详见职位详情",
                "location": location,
                "major_req": major_req,
                "majors_list": majors,
                "salary": salary,
                "work_nature": infer_work_nature(title, desc, company),
                "description": desc[:1500],
                "attachment_url": "",
                "publish_date": pub_date,
                "fetched_at": now_iso,
            }
        time.sleep(0.2)

    return list(results.values())
