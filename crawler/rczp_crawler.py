"""
中国铁路人才招聘网（rczp.china-railway.com.cn）公开校招公告采集器。
合规声明：
1. 仅访问免登录公开页面，不绕过任何登录或验证码；
2. 严格过滤任何“拟录用公示/人员公示/面试名单”等涉及个人隐私的公告；
3. 低频访问（每次请求间隔 >= 0.8s），仅供学术研究与高校就业辅助使用。
"""
import hashlib
import re
import time
from datetime import datetime
from typing import Dict, List, Optional

from playwright.sync_api import sync_playwright

from crawler.taxonomy import (
    classify_job_category,
    detect_bureau_and_region,
    extract_majors,
    infer_org_type,
    infer_work_nature,
    is_privacy_sensitive_notice,
)

RCZP_LIST_URL = "https://rczp.china-railway.com.cn/page/recruitment/rec_info.html"
RCZP_DETAIL_TPL = "https://rczp.china-railway.com.cn/page/platform/company_info_del.html?parentId={parent_id}&jmetazpxxid={notice_id}"


def _make_job_id(notice_id: str, idx: int, title: str) -> str:
    raw = f"rczp:{notice_id}:{idx}:{title}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _extract_field(text: str, label: str, next_labels: List[str]) -> str:
    pattern = rf"{re.escape(label)}[：:]\s*(.*?)(?=" + "|".join(re.escape(nl) + r"[：:]" for nl in next_labels) + r"|$)"
    m = re.search(pattern, text, re.S)
    return m.group(1).strip() if m else ""


def _parse_job_table_text(table_text: str) -> Optional[Dict[str, str]]:
    """解析铁路局详情页中单条岗位明细表的文本。"""
    t = re.sub(r"\s+", " ", table_text).strip()
    if "岗位类别" not in t and "专业要求" not in t and "招聘人数" not in t:
        return None
    labels = ["招聘人数", "岗位类别", "岗位名称", "学历要求", "外语要求", "工作地点", "工作单位", "专业要求", "其他要求", "备注"]
    headcount = _extract_field(t, "招聘人数", labels) or "详见公告"
    job_cat = _extract_field(t, "岗位类别", labels) or _extract_field(t, "岗位名称", labels) or "铁路校招岗位"
    education = _extract_field(t, "学历要求", labels) or "详见公告"
    language = _extract_field(t, "外语要求", labels) or "无要求"
    location = _extract_field(t, "工作地点", labels) or _extract_field(t, "工作单位", labels) or "详见路局站段"
    major_req = _extract_field(t, "专业要求", labels) or "详见公告正文"
    return {
        "headcount": headcount[:40],
        "job_title": job_cat[:60],
        "education": education[:40],
        "language_req": language[:40],
        "location": location[:300],
        "major_req": major_req[:1000],
    }


def _launch_browser(p):
    """优先使用本机 Microsoft Edge（Windows），在 Linux/CI 环境自动回退内置 Chromium。"""
    try:
        return p.chromium.launch(channel="msedge", headless=True)
    except Exception:
        return p.chromium.launch(headless=True)


def fetch_rczp_jobs(max_notices: int = 18) -> List[Dict]:
    """
    采集中国铁路人才招聘网最新公开校招公告，并解析每条公告内的结构化岗位表。
    默认最多解析 max_notices 条最新招聘公告，覆盖多路局且控制抓取耗时与服务器压力。
    """
    jobs: List[Dict] = []
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with sync_playwright() as p:
        browser = _launch_browser(p)
        page = browser.new_page()
        page.goto(RCZP_LIST_URL, wait_until="networkidle", timeout=25000)
        page.wait_for_timeout(1500)

        # 收集第 1~2 页的公开公告入口（onclick="lookzpxx('0','','11388','318')"）
        notices: List[Dict[str, str]] = []
        seen_ids = set()

        for page_idx in range(2):
            items = page.eval_on_selector_all(
                "a[onclick*='lookzpxx']",
                """els => els.map(e => ({
                    title: (e.getAttribute('title') || e.innerText || '').trim(),
                    onclick: e.getAttribute('onclick') || '',
                    dateText: (e.parentElement && e.parentElement.innerText) ? e.parentElement.innerText : ''
                }))""",
            )
            for it in items:
                title = it["title"]
                if not title or is_privacy_sensitive_notice(title):
                    continue
                m = re.search(r"lookzpxx\([^,]*,[^,]*,'(\d+)','(\d+)'\)", it["onclick"])
                if not m:
                    continue
                notice_id, parent_id = m.group(1), m.group(2)
                if notice_id in seen_ids:
                    continue
                seen_ids.add(notice_id)
                dm = re.search(r"20\d{2}-\d{2}-\d{2}", it.get("dateText", ""))
                pub_date = dm.group(0) if dm else now_iso[:10]
                notices.append(
                    {
                        "notice_id": notice_id,
                        "parent_id": parent_id,
                        "title": title,
                        "publish_date": pub_date,
                    }
                )
            if len(notices) >= max_notices:
                break
            # 尝试翻下一页
            next_btn = page.locator(".layui-laypage-next:not(.layui-disabled)")
            if next_btn.count() > 0:
                next_btn.first.click()
                page.wait_for_timeout(1500)
            else:
                break

        notices = notices[:max_notices]
        print(f"[rczp] Discovered {len(notices)} public recruitment notices.")

        detail_page = browser.new_page()
        for n in notices:
            url = RCZP_DETAIL_TPL.format(parent_id=n["parent_id"], notice_id=n["notice_id"])
            try:
                detail_page.goto(url, wait_until="networkidle", timeout=20000)
                detail_page.wait_for_timeout(900)
            except Exception as e:
                print(f"[rczp] Skip {n['notice_id']} ({n['title']}): {e}")
                continue

            body_text = detail_page.inner_text("body")
            # 解析公告正文中的报名截止日期（如“2026年11月17日至2027年1月15日”）
            today_str = now_iso[:10]
            deadline_str = ""
            dl_m = re.search(r"至\s*(202\d)\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", body_text)
            if dl_m:
                deadline_str = f"{dl_m.group(1)}-{int(dl_m.group(2)):02d}-{int(dl_m.group(3)):02d}"
                # 若明确报名截止日期已过，直接跳过不再入库，确保全是在招有效岗位
                if deadline_str < today_str:
                    continue

            # 获取附表 PDF/Excel 链接（若有）
            att_links = detail_page.eval_on_selector_all(
                "a[href*='/upload/']",
                "els => els.map(e => e.href)",
            )
            attachment_url = att_links[0] if att_links else ""

            bureau_full, region = detect_bureau_and_region(n["title"] + " " + body_text[:400])

            # 尝试解析公告内嵌的结构化岗位表
            tables_raw = detail_page.eval_on_selector_all(
                "table",
                "ts => ts.map(t => t.innerText)",
            )
            parsed_any = False
            for idx, tbl_txt in enumerate(tables_raw):
                parsed = _parse_job_table_text(tbl_txt)
                if not parsed:
                    continue
                parsed_any = True
                job_title = parsed["job_title"]
                major_req = parsed["major_req"]
                location = parsed["location"]
                category = classify_job_category(job_title, f"{location} {major_req}")
                work_nature = infer_work_nature(job_title, f"{location} {major_req} {parsed['education']}", bureau_full)
                majors = extract_majors(major_req)

                desc_snippet = (
                    f"{bureau_full}公开招聘「{job_title}」（计划招录：{parsed['headcount']}），"
                    f"学历要求：{parsed['education']}，外语要求：{parsed['language_req']}。"
                    f"工作地点/站段：{location}。专业要求：{major_req}"
                )

                jobs.append(
                    {
                        "id": _make_job_id(n["notice_id"], idx, job_title),
                        "source": "中国铁路人才招聘网",
                        "org_type": infer_org_type(bureau_full, job_title, "国企", "中国铁路人才招聘网"),
                        "deadline": deadline_str,
                        "source_url": url,
                        "notice_title": n["title"],
                        "company": bureau_full,
                        "bureau_group": bureau_full,
                        "region": region,
                        "job_title": job_title,
                        "category": category,
                        "headcount": parsed["headcount"],
                        "education": parsed["education"],
                        "language_req": parsed["language_req"],
                        "location": location,
                        "major_req": major_req,
                        "majors_list": majors,
                        "salary": "按国铁集团及路局薪酬标准",
                        "work_nature": work_nature,
                        "description": desc_snippet[:1500],
                        "attachment_url": attachment_url,
                        "publish_date": n["publish_date"],
                        "fetched_at": now_iso,
                    }
                )

            # 若该路局仅通过公告正文+PDF附表发布，没有内嵌岗位明细表，也保留一条路局总公告记录，避免漏掉该路局
            if not parsed_any:
                edu_guess = "本科及以上" if "本科" in n["title"] or "本科" in body_text[:800] else ("大专学历" if "大专" in body_text[:800] else "详见公告")
                hc_m = re.search(r"计划招聘\s*(\d+\s*人)", body_text)
                headcount = hc_m.group(1) if hc_m else "详见附表"
                majors = extract_majors(body_text[:2500])
                clean_body = re.sub(r"\s+", " ", body_text).strip()
                # 截取从“一、招聘计划”或公告标题开始的正文摘要
                start_pos = clean_body.find("一、")
                snippet = clean_body[start_pos:start_pos + 1200] if start_pos > 0 else clean_body[:1200]
                jobs.append(
                    {
                        "id": _make_job_id(n["notice_id"], 0, "summary"),
                        "source": "中国铁路人才招聘网",
                        "org_type": infer_org_type(bureau_full, job_title, "国企", "中国铁路人才招聘网"),
                        "deadline": deadline_str,
                        "source_url": url,
                        "notice_title": n["title"],
                        "company": bureau_full,
                        "bureau_group": bureau_full,
                        "region": region,
                        "job_title": f"{bureau_full.replace('中国铁路', '').replace('集团有限公司', '')}高校毕业生综合招聘",
                        "category": "铁路综合岗位",
                        "headcount": headcount,
                        "education": edu_guess,
                        "language_req": "详见公告与附表",
                        "location": f"{bureau_full}管内各站段（详见官方附表）",
                        "major_req": "、".join(majors) if majors else "覆盖车辆、机械、电气、土木、交运等铁路主干专业（详见官方附表）",
                        "majors_list": majors,
                        "salary": "按国铁集团及路局薪酬标准",
                        "work_nature": infer_work_nature(n["title"], snippet, bureau_full),
                        "description": snippet,
                        "attachment_url": attachment_url,
                        "publish_date": n["publish_date"],
                        "fetched_at": now_iso,
                    }
                )

            time.sleep(0.8)

        browser.close()

    return jobs


if __name__ == "__main__":
    data = fetch_rczp_jobs(max_notices=6)
    print(f"Fetched {len(data)} rczp job records.")
    for j in data[:5]:
        print(" -", j["company"], "|", j["job_title"], "|", j["headcount"], "|", j["education"], "|", j["category"])
