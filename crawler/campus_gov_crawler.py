"""
交通特色工科高校公开就业资讯采集器（北京交通大学就业资讯网公开招考与选调生/事业单位/地铁央企公告）。
同为交通/铁道行业重点高校，其公开审核发布的各省选调生、公务员、事业单位与轨道交投专场公告高度适配石家庄铁道大学应届生。
严格过滤往年旧活动报道与任何涉及个人姓名的公示名单。
"""
import hashlib
import re
from datetime import datetime
from typing import Dict, List

from playwright.sync_api import sync_playwright

from crawler.taxonomy import (
    classify_job_category,
    detect_bureau_and_region,
    extract_majors,
    infer_org_type,
    infer_work_nature,
    is_privacy_sensitive_notice,
    is_unrelated_discipline,
)

BJTU_HOME = "https://job.bjtu.edu.cn/"
BJTU_RECRUIT_LIST = "https://job.bjtu.edu.cn/f/recruitmentinfo/frontRecruitinfo?positionType=1"

# 排除新闻报道/讲座活动/成绩通知/特定外校定向类非通用招聘条目
NON_JOB_KEYWORDS = [
    "成功举办", "获评", "体验周", "训练营", "手续的通知", "档案转递", "座谈交流会",
    "邀请函", "大赛", "讲座", "工作坊", "休息", "放假", "值班",
    "笔试成绩", "成绩公布", "资格复审", "研究生招生", "招生宣讲", "面向北京交通大学"
]


def _make_id(url: str, title: str) -> str:
    return hashlib.sha256(f"campus_gov:{url}:{title}".encode("utf-8")).hexdigest()[:16]


def _launch_browser(p):
    try:
        return p.chromium.launch(channel="msedge", headless=True)
    except Exception:
        return p.chromium.launch(headless=True)


def fetch_campus_gov_jobs() -> List[Dict]:
    """采集高校就业网公开的最新选调生、公务员、事业单位及交通国企专场校招公告。"""
    results: Dict[str, Dict] = {}
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today_str = now_iso[:10]
    current_year = int(today_str[:4])

    with sync_playwright() as p:
        browser = _launch_browser(p)
        page = browser.new_page()

        for target_url in [BJTU_HOME, BJTU_RECRUIT_LIST]:
            try:
                page.goto(target_url, wait_until="networkidle", timeout=20000)
                page.wait_for_timeout(1200)
            except Exception as e:
                print(f"[campus_gov] skip {target_url}: {e}")
                continue

            links = page.eval_on_selector_all(
                "a",
                """els => els.map(e => ({
                    title: (e.getAttribute('title') || e.innerText || '').trim().replace(/\\s+/g, ' '),
                    href: e.href || '',
                    ctx: (e.parentElement && e.parentElement.innerText) ? e.parentElement.innerText.replace(/\\s+/g, ' ') : ''
                })).filter(x => x.title.length >= 8 && x.href.startsWith('http'))""",
            )

            for item in links:
                raw_title = item["title"]
                href = item["href"]
                ctx = item.get("ctx") or ""

                if is_privacy_sensitive_notice(raw_title) or is_unrelated_discipline(raw_title):
                    continue
                if any(bad in raw_title for bad in NON_JOB_KEYWORDS):
                    continue
                if not any(k in raw_title for k in ["选调", "公务员", "招聘", "招录", "招考", "事业", "引进", "集团", "地铁", "铁路", "局", "院", "宣讲会", "推介会"]):
                    continue
                # 剔除往年旧公告（如 2023、2024、2025 届旧闻）
                old_years = [str(y) for y in range(2018, current_year)]
                if any(f"{y}届" in raw_title or f"{y}年" in raw_title for y in old_years[:-1]):
                    continue

                dm = re.search(r"(202\d-\d{2}-\d{2})", f"{raw_title} {ctx}")
                pub_date = dm.group(1) if dm else today_str
                if pub_date < f"{current_year}-08-01":
                    continue

                # 清理前缀并拆分单位与职位名
                clean_title = re.sub(r"^【[^】]+】\s*", "", raw_title).strip()
                clean_title = re.sub(r"^202\d(?:届|年度|年)\s*", "", clean_title).strip()
                company = clean_title
                for sep in ["2027", "2026", "面向", "公开招聘", "校园招聘", "校园专场", "专场推介", "宣讲会", "招聘", "招录"]:
                    idx = clean_title.find(sep)
                    if idx >= 2:
                        company = clean_title[:idx].strip(" —-·“”|")
                        break

                org_type = infer_org_type(company, raw_title, "机关/事业单位" if ("选调" in raw_title or "事业" in raw_title or "公务员" in raw_title) else "", "高校选调与行业校招网")
                bureau_group, region = detect_bureau_and_region(raw_title)
                if bureau_group == "铁路行业单位":
                    bureau_group = org_type

                jid = _make_id(href, raw_title)
                if jid in results:
                    continue

                majors = extract_majors(raw_title)
                edu = "硕士及以上" if ("博士" in raw_title or "高层次" in raw_title) else "本科及以上"

                desc = (
                    f"交通行业高校就业网最新审核公告：《{raw_title}》（性质：{org_type}），"
                    f"面向应届高校毕业生公开招录/招聘，具体岗位表、报名条件与截止时间请点击官方原文查看。"
                )

                results[jid] = {
                    "id": jid,
                    "source": "高校选调与行业校招网",
                    "org_type": org_type,
                    "deadline": "",
                    "source_url": href,
                    "notice_title": raw_title,
                    "company": company[:50],
                    "bureau_group": bureau_group,
                    "region": region,
                    "job_title": raw_title[:60],
                    "category": classify_job_category(raw_title, desc),
                    "headcount": "详见公告职位表",
                    "education": edu,
                    "language_req": "详见公告要求",
                    "location": region if region != "全国" else "详见公告",
                    "major_req": "、".join(majors) if majors else "覆盖工科/管理/法学等对应专业目录（详见公告附表）",
                    "majors_list": majors,
                    "salary": "按国家机关/企事业单位标准",
                    "work_nature": infer_work_nature(raw_title, desc, company),
                    "description": desc,
                    "attachment_url": "",
                    "publish_date": pub_date,
                    "fetched_at": now_iso,
                }

        browser.close()

    return list(results.values())
