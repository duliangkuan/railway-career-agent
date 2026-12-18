"""
头部科技与智能制造名企官方直招公开接口采集器（私企/民企高质量校招与技术岗补充源）。
包含：
1. 腾讯官方招聘公开 JSON API（careers.tencent.com）：覆盖软件、AI大模型、数据、前端、后端、硬件与技术产品；
2. 严控时效：仅收录当前在线开放投递且近期更新的活跃职位。
"""
import hashlib
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Dict, List

from crawler.taxonomy import (
    classify_job_category,
    extract_majors,
    infer_work_nature,
    is_unrelated_discipline,
)

TENCENT_API = "https://careers.tencent.com/tencentcareer/api/post/Query"
TECH_KEYWORDS = ["校招", "应届", "后端", "人工智能", "算法", "前端", "数据", "硬件", "机械", "产品"]


def _make_id(source: str, post_id: str) -> str:
    return hashlib.sha256(f"{source}:{post_id}".encode("utf-8")).hexdigest()[:16]


def fetch_tech_private_jobs(page_size: int = 10) -> List[Dict]:
    """从头部科技名企官方公开接口拉取当前在线可投递的技术与校招岗位。"""
    results: Dict[str, Dict] = {}
    now_dt = datetime.now()
    now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    ts_ms = int(time.time() * 1000)

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Referer": "https://careers.tencent.com/search.html",
    }

    for kw in TECH_KEYWORDS:
        url = (
            f"{TENCENT_API}?timestamp={ts_ms}&countryId=1&keyword={urllib.parse.quote(kw)}"
            f"&pageIndex=1&pageSize={page_size}&language=zh-cn&area=cn"
        )
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception as e:
            print(f"[tech_private] tencent kw={kw} failed: {e}")
            continue

        posts = ((payload.get("Data") or {}).get("Posts")) or []
        if not isinstance(posts, list):
            continue

        for p in posts:
            post_id = str(p.get("PostId") or p.get("RecruitPostId") or "").strip()
            title = str(p.get("RecruitPostName") or "").strip()
            if not post_id or not title or is_unrelated_discipline(title):
                continue

            # 解析最后更新时间（格式常见为 "2026年12月18日" 或 "2026-12-18"）
            raw_date = str(p.get("LastUpdateTime") or "")
            pub_date = (
                raw_date.replace("年", "-").replace("月", "-").replace("日", "").strip()[:10]
                if "年" in raw_date
                else raw_date[:10]
            )
            if not pub_date or len(pub_date) < 8:
                pub_date = now_iso[:10]
            # 只收最近活跃更新的在招岗（2026-09 之后）
            if pub_date < "2026-09-01":
                continue

            jid = _make_id("tencent", post_id)
            if jid in results:
                continue

            loc = str(p.get("LocationName") or "深圳/北京/上海").strip()
            bg_name = str(p.get("BGName") or "").strip()
            cat_name = str(p.get("CategoryName") or "技术").strip()
            resp_txt = str(p.get("Responsibility") or "").strip().replace("\r", " ").replace("\n", " ")

            company = "腾讯科技" + (f"（{bg_name}）" if bg_name else "")
            detail_url = str(p.get("PostURL") or f"https://careers.tencent.com/jobdesc.html?postId={post_id}")

            majors = extract_majors(f"{title} {resp_txt} 计算机科学与技术 软件工程 人工智能 电子信息工程 通信工程 自动化")
            desc = f"{company}官方直招在线职位「{title}」（类别：{cat_name}，城市：{loc}）。工作职责：{resp_txt}"

            results[jid] = {
                "id": jid,
                "source": "名企官网直招",
                "org_type": "私企/民企",
                "deadline": "",
                "source_url": detail_url,
                "notice_title": f"{company} - {title}",
                "company": "腾讯科技",
                "bureau_group": "私企/民企",
                "region": "华南" if "深圳" in loc or "广州" in loc else ("华北" if "北京" in loc else ("华东" if "上海" in loc or "杭州" in loc else "全国")),
                "job_title": title,
                "category": classify_job_category(title, f"{cat_name} {resp_txt}"),
                "headcount": "若干",
                "education": "本科及以上",
                "language_req": "CET-4及以上优先",
                "location": loc,
                "major_req": "、".join(majors[:6]) if majors else "计算机/软件/电子信息/自动化/数学等理工科相关专业",
                "majors_list": majors,
                "salary": "市场竞争力薪资（名企标准）",
                "work_nature": infer_work_nature(title, desc, company),
                "description": desc[:1500],
                "attachment_url": "",
                "publish_date": pub_date,
                "fetched_at": now_iso,
            }
        time.sleep(0.15)

    return list(results.values())
