"""
铁路行业岗位混合检索引擎：
结合中文分词（jieba）BM25 关键词检索 + 字符/词袋 TF-IDF 余弦语义相似度 + 铁路行业术语词典同义扩展 + 结构化硬条件匹配。
无外部重型向量库进程依赖，可在本地 Flask 与无状态公网环境毫秒级启动。
"""
import math
import os
import tempfile
from collections import Counter
from typing import Any, Dict, List, Tuple

import jieba

from crawler.taxonomy import RAILWAY_GLOSSARY, expand_query_with_glossary


def _configure_jieba_safe() -> None:
    """确保 jieba 词典缓存写入可写临时目录（兼容 Vercel 等只读应用目录）。"""
    is_serverless = bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))
    if is_serverless and os.path.isdir("/tmp") and os.access("/tmp", os.W_OK):
        tmp_dir = "/tmp"
    else:
        tmp_dir = tempfile.gettempdir()

    try:
        jieba.dt.tmp_dir = tmp_dir
        jieba.dt.cache_file = os.path.join(tmp_dir, "jieba.cache")
        jieba.initialize()
    except Exception:
        pass

    try:
        for term, info in RAILWAY_GLOSSARY.items():
            jieba.add_word(term, freq=10000)
            for a in info.get("aliases", "").split(","):
                if a.strip():
                    jieba.add_word(a.strip(), freq=5000)
        for extra_word in [
            "车辆工程", "机械工程", "机械设计制造及其自动化", "交通运输", "轨道交通信号与控制",
            "电气工程及其自动化", "土木工程", "动车组机械师", "机务乘务", "机务检修",
            "车务调车", "客车运维", "货车运维", "工务运维", "供电运维", "电务运维",
            "中国中车", "中国铁建", "中国中铁", "石家庄铁道大学",
            "选调生", "事业单位", "公务员", "比亚迪", "长城汽车",
        ]:
            jieba.add_word(extra_word, freq=10000)
    except Exception:
        pass


_configure_jieba_safe()


def tokenize(text: str) -> List[str]:
    if not text:
        return []
    tokens = [w.strip().lower() for w in jieba.cut(str(text)) if len(w.strip()) >= 2]
    return tokens


class HybridJobRetriever:
    """混合检索引擎：BM25 + TF-IDF Cosine + 铁路术语扩展。"""

    def __init__(self, jobs: List[Dict[str, Any]]):
        self.jobs = jobs
        self.doc_tokens: List[List[str]] = []
        self.doc_tf: List[Counter] = []
        self.df: Counter = Counter()
        self.avg_dl: float = 1.0
        self.idf: Dict[str, float] = {}
        self.tfidf_norms: List[float] = []
        self._build_index()

    def _job_to_text(self, job: Dict[str, Any]) -> str:
        parts = [
            job.get("job_title", ""),
            job.get("job_title", ""),  # 标题加权
            job.get("company", ""),
            job.get("org_type", ""),
            job.get("bureau_group", ""),
            job.get("region", ""),
            job.get("category", ""),
            job.get("education", ""),
            job.get("location", ""),
            job.get("major_req", ""),
            " ".join(job.get("majors_list") or []),
            " ".join(job.get("work_nature") or []),
            job.get("description", ""),
        ]
        return " ".join(str(p) for p in parts if p)

    def _build_index(self) -> None:
        n = len(self.jobs)
        if n == 0:
            return
        total_len = 0
        for job in self.jobs:
            toks = tokenize(self._job_to_text(job))
            self.doc_tokens.append(toks)
            tf = Counter(toks)
            self.doc_tf.append(tf)
            total_len += len(toks)
            for w in tf.keys():
                self.df[w] += 1
        self.avg_dl = max(total_len / n, 1.0)
        for w, freq in self.df.items():
            self.idf[w] = math.log((n - freq + 0.5) / (freq + 0.5) + 1.0)

        # 预计算每篇文档的 TF-IDF L2 范数
        for tf in self.doc_tf:
            norm_sq = 0.0
            for w, c in tf.items():
                val = (1.0 + math.log(c)) * self.idf.get(w, 0.0)
                norm_sq += val * val
            self.tfidf_norms.append(math.sqrt(norm_sq) or 1.0)

    def search(self, query: str, top_k: int = 10) -> List[Tuple[Dict[str, Any], float]]:
        if not self.jobs or not (query or "").strip():
            return [(j, 0.0) for j in self.jobs[:top_k]]

        expanded = expand_query_with_glossary(query)
        q_tokens = tokenize(query + " " + " ".join(expanded))
        if not q_tokens:
            return [(j, 0.0) for j in self.jobs[:top_k]]

        q_tf = Counter(q_tokens)
        q_vec: Dict[str, float] = {}
        q_norm_sq = 0.0
        for w, c in q_tf.items():
            idf = self.idf.get(w, 0.5)
            val = (1.0 + math.log(c)) * idf
            q_vec[w] = val
            q_norm_sq += val * val
        q_norm = math.sqrt(q_norm_sq) or 1.0

        k1, b = 1.5, 0.75
        scored: List[Tuple[int, float]] = []

        for idx, tf in enumerate(self.doc_tf):
            dl = len(self.doc_tokens[idx]) or 1
            bm25 = 0.0
            dot = 0.0
            for w, qv in q_vec.items():
                if w not in tf:
                    continue
                c = tf[w]
                idf = self.idf.get(w, 0.5)
                bm25 += idf * (c * (k1 + 1.0)) / (c + k1 * (1.0 - b + b * dl / self.avg_dl))
                dv = (1.0 + math.log(c)) * idf
                dot += qv * dv

            cos_sim = dot / (q_norm * self.tfidf_norms[idx]) if dot > 0 else 0.0
            # 精确子串加分
            raw_title = (str(self.jobs[idx].get("job_title", "")) + " " + str(self.jobs[idx].get("company", ""))).lower()
            exact_bonus = 0.25 if query.strip().lower() in raw_title else 0.0
            final_score = 0.65 * (bm25 / (bm25 + 5.0)) + 0.35 * cos_sim + exact_bonus
            if final_score > 0:
                scored.append((idx, round(final_score, 4)))

        scored.sort(key=lambda x: x[1], reverse=True)
        return [(self.jobs[i], s) for i, s in scored[:top_k]]


def _safe_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    return str(val).strip()


def score_profile_against_job(profile: Dict[str, Any], job: Dict[str, Any]) -> Dict[str, Any]:
    """
    多维度学生画像-岗位量化匹配评分工具（0-100 分），并输出透明的分项证据。
    维度：
    1. 专业匹配（40 分）
    2. 学历与外语门槛（20 分）
    3. 意向路局/地区与企业偏好（20 分）
    4. 工作性质与倒班/外勤适配度（10 分）
    5. 技能/简历文本语义相关度（10 分）
    """
    p = profile if isinstance(profile, dict) else {}
    major = _safe_str(p.get("major"))
    education = _safe_str(p.get("education"), "本科") or "本科"
    english = _safe_str(p.get("english"), "四级") or "四级"
    target_region = _safe_str(p.get("target_region"), "不限") or "不限"
    target_sector = _safe_str(p.get("target_sector"), "不限") or "不限"
    accept_shift = bool(p.get("accept_shift", True))
    accept_outdoor = bool(p.get("accept_outdoor", True))
    skills_text = f"{_safe_str(p.get('skills'))} {_safe_str(p.get('resume_text'))}"

    reasons: List[str] = []
    warnings: List[str] = []

    # 1. 专业匹配（40 分）
    major_score = 12
    major_req_text = _safe_str(job.get("major_req")) + " " + " ".join(str(m) for m in (job.get("majors_list") or []))
    if major:
        if major in major_req_text:
            major_score = 40
            reasons.append(f"专业高度对口：岗位要求明确包含「{major}」")
        else:
            major_groups = [
                ["车辆工程", "机械工程", "机械设计制造及其自动化", "机械电子工程", "能源与动力工程", "智能制造工程", "材料"],
                ["电气工程", "自动化", "轨道交通信号", "轨道交通电气", "电子信息", "通信工程", "测控"],
                ["土木工程", "道路桥梁", "铁道工程", "城市地下空间", "测绘", "勘查", "地质", "水利", "工程力学", "安全工程"],
                ["交通运输", "交通工程", "物流", "供应链"],
                ["计算机", "软件工程", "人工智能", "数据科学", "网络工程", "信息安全", "信息管理", "数学"],
                ["法学", "会计", "财务管理", "金融", "经济", "国际经济与贸易", "工商管理", "工程管理", "工程造价"],
                ["英语", "汉语言文学", "建筑学", "城乡规划", "视觉传达", "环境设计", "工业设计"],
            ]
            matched_group = False
            for grp in major_groups:
                if any(g in major for g in grp) and any(g in major_req_text for g in grp):
                    major_score = 31
                    matched_group = True
                    reasons.append(f"相近工科大类匹配：岗位面向与「{major}」同大类专业")
                    break
            if not matched_group:
                if "不限" in major_req_text or "相近" in major_req_text or "详见" in major_req_text:
                    major_score = 22
                    reasons.append("专业门槛较宽泛，需以官方附表具体专业目录为准")
                else:
                    major_score = 8
                    warnings.append(f"专业要求中未直接出现「{major}」，投递前请核对官方附表")

    # 2. 学历与外语（20 分）
    edu_req = _safe_str(job.get("education"))
    edu_score = 16
    edu_rank = {"大专": 1, "专科": 1, "本科": 2, "硕士": 3, "研究生": 3, "博士": 4}
    user_rank = edu_rank.get(education, 2)
    if "博士" in edu_req and user_rank < 4:
        edu_score = 4
        warnings.append(f"学历要求为「{edu_req}」，当前画像为{education}")
    elif ("硕士" in edu_req or "研究生" in edu_req) and "本科" not in edu_req and user_rank < 3:
        edu_score = 6
        warnings.append(f"岗位优先/限定「{edu_req}」，本科生竞争力或资格受限")
    elif ("大专" in edu_req or "专科" in edu_req) and "本科" not in edu_req and user_rank >= 2:
        edu_score = 10
        warnings.append("该公告主要面向专科/大专学历批次，本科生建议优先关注本科及以上批次")
    elif ("大专" in edu_req or "专科" in edu_req) and user_rank == 1:
        edu_score = 20
        reasons.append(f"学历符合要求（岗位：{edu_req}）")
    else:
        edu_score = 20
        reasons.append(f"学历符合要求（岗位：{edu_req or '本科及以上'}）")

    lang_req = _safe_str(job.get("language_req"))
    if "六级" in lang_req and "六级" not in english and "雅思" not in english:
        edu_score = max(4, edu_score - 5)
        warnings.append(f"外语要求「{lang_req}」，需核对个人外语证书")

    # 3. 地区/路局与单位类型偏好（20 分）
    loc_score = 14
    job_loc = f"{_safe_str(job.get('bureau_group'))} {_safe_str(job.get('region'))} {_safe_str(job.get('location'))} {_safe_str(job.get('company'))}"
    if target_region and target_region != "不限":
        if target_region in job_loc:
            loc_score = 20
            reasons.append(f"地域/路局契合：匹配意向「{target_region}」")
        else:
            loc_score = 7
    else:
        loc_score = 16

    job_ot = _safe_str(job.get("org_type")) or (
        "国铁铁路局" if job.get("source") == "中国铁路人才招聘网" else "央国企"
    )
    normalized_sector = "央国企" if target_sector == "中车/中铁等央企" else target_sector
    if normalized_sector and normalized_sector != "不限":
        if job_ot == normalized_sector:
            loc_score = min(20, loc_score + 2)
            reasons.append(f"单位性质契合：属于意向「{job_ot}」")
        else:
            loc_score = max(4, loc_score - 8)

    # 4. 工作性质与倒班/外勤适配（10 分）
    nature_score = 10
    work_nature = job.get("work_nature") or []
    if not accept_shift and "可能倒班" in work_nature:
        nature_score -= 6
        warnings.append("该岗位涉及轮班/值乘，与你不接受倒班的偏好存在冲突")
    if not accept_outdoor and "含外勤作业" in work_nature:
        nature_score -= 5
        warnings.append("该岗位包含现场/外勤作业，需提前评估工作环境")
    if nature_score >= 9 and work_nature:
        reasons.append(f"工作性质匹配：{' / '.join(str(x) for x in work_nature[:2])}")

    # 5. 技能/简历文本补充加分（10 分）
    skill_score = 5
    if skills_text.strip():
        job_blob = f"{_safe_str(job.get('job_title'))} {_safe_str(job.get('category'))} {_safe_str(job.get('major_req'))} {_safe_str(job.get('description'))}".lower()
        hits = [w for w in set(tokenize(skills_text)) if len(w) >= 2 and w in job_blob]
        if hits:
            skill_score = min(10, 5 + len(hits))
            reasons.append(f"个人技能/经历命中关键词：{'、'.join(hits[:4])}")

    total = max(0, min(100, major_score + edu_score + loc_score + max(0, nature_score) + skill_score))
    return {
        "score": total,
        "breakdown": {
            "major": major_score,
            "education": edu_score,
            "location": loc_score,
            "work_nature": max(0, nature_score),
            "skills": skill_score,
        },
        "reasons": reasons,
        "warnings": warnings,
    }
