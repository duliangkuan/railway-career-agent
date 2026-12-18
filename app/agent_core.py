"""
铁路行业就业智能推荐 Agent 核心层。
实现立项书规划的 4 大工具：
1. 岗位混合检索工具（HybridJobRetriever）
2. 学生画像多维匹配评分工具（score_profile_against_job）
3. 推荐解释生成工具（基于真实召回岗位生成可解释推荐理由，严禁捏造岗位）
4. 铁路就业 RAG 问答工具（结合铁路术语词典 + 真实岗位库证据作答）
"""
import os
from typing import Any, Dict, List, Optional, Tuple

from openai import OpenAI

from app.search_engine import HybridJobRetriever, score_profile_against_job
from crawler.taxonomy import RAILWAY_GLOSSARY

DEFAULT_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEFAULT_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")


def _build_llm_client(user_api_key: str = "", user_base_url: str = "") -> Tuple[Optional[OpenAI], str, str]:
    """返回 (client, model, mode_label)。优先使用访客自带 Key，其次服务端环境变量 Key。"""
    if user_api_key and user_api_key.strip():
        base = (user_base_url or DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
        return OpenAI(api_key=user_api_key.strip(), base_url=base), DEFAULT_MODEL, "user_key"
    server_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if server_key:
        return OpenAI(api_key=server_key, base_url=DEFAULT_BASE_URL), DEFAULT_MODEL, "server_key"
    return None, DEFAULT_MODEL, "rule_fallback"


class RailwayCareerAgent:
    """面向铁路行业的智能就业分析与推荐 Agent。"""

    def __init__(self, jobs: List[Dict[str, Any]]):
        self.jobs = jobs
        self.retriever = HybridJobRetriever(jobs)

    def reload(self, jobs: List[Dict[str, Any]]) -> None:
        self.jobs = jobs
        self.retriever = HybridJobRetriever(jobs)

    def recommend(
        self,
        profile: Dict[str, Any],
        top_k: int = 8,
        use_ai: bool = False,
        user_api_key: str = "",
        user_base_url: str = "",
    ) -> Dict[str, Any]:
        """
        工具链执行：
        Step 1: 结合画像构建检索查询词，先通过混合检索召回候选集；
        Step 2: 对全库或候选集执行多维度画像量化评分；
        Step 3: 生成结构化规则理由，并在 use_ai=True 时调用大模型生成深度可解释推荐总结与行动建议。
        """
        query_parts = [
            profile.get("major", ""),
            profile.get("education", ""),
            profile.get("target_region", ""),
            profile.get("target_category", ""),
            profile.get("skills", ""),
        ]
        query = " ".join(p for p in query_parts if p and p != "不限").strip()

        # 检索召回 + 全库打分融合（当前库规模数百条，全库打分耗时 <15ms，确保不漏掉强匹配岗位）
        retrieval_scores: Dict[str, float] = {}
        if query:
            for job, rscore in self.retriever.search(query, top_k=min(60, len(self.jobs))):
                retrieval_scores[job["id"]] = rscore

        ranked: List[Dict[str, Any]] = []
        target_cat = (profile.get("target_category") or "不限").strip()

        for job in self.jobs:
            if target_cat and target_cat != "不限" and job.get("category") != target_cat:
                continue
            eval_res = score_profile_against_job(profile, job)
            r_bonus = min(8.0, retrieval_scores.get(job["id"], 0.0) * 10.0)
            final_score = min(100, round(eval_res["score"] * 0.92 + r_bonus))
            ranked.append(
                {
                    "job": job,
                    "score": final_score,
                    "breakdown": eval_res["breakdown"],
                    "reasons": eval_res["reasons"],
                    "warnings": eval_res["warnings"],
                }
            )

        ranked.sort(key=lambda x: x["score"], reverse=True)
        top_items = ranked[:top_k]

        ai_summary = ""
        ai_mode = "rule_only"
        if use_ai and top_items:
            client, model, mode = _build_llm_client(user_api_key, user_base_url)
            if client:
                ai_summary = self._generate_ai_explanation(client, model, profile, top_items[:5])
                ai_mode = mode
            else:
                ai_summary = self._build_rule_summary(profile, top_items[:5])
                ai_mode = "rule_fallback"
        elif top_items:
            ai_summary = self._build_rule_summary(profile, top_items[:5])

        return {
            "total_evaluated": len(ranked),
            "recommendations": top_items,
            "summary": ai_summary,
            "ai_mode": ai_mode,
        }

    def _build_rule_summary(self, profile: Dict[str, Any], top_items: List[Dict[str, Any]]) -> str:
        major = profile.get("major") or "铁路相关专业"
        edu = profile.get("education") or "本科"
        lines = [
            f"基于你的画像（{major} / {edu}），系统已完成全库量化匹配，排名前 {len(top_items)} 的高契合岗位如下："
        ]
        for i, item in enumerate(top_items[:3], 1):
            j = item["job"]
            reason_str = "；".join(item["reasons"][:2]) if item["reasons"] else "专业与学历条件匹配"
            lines.append(f"{i}. 【{j['company']} · {j['job_title']}】（匹配度 {item['score']} 分）：{reason_str}。")
        lines.append("提示：开启 AI 深度分析（输入体验口令或自带 API Key）可获得针对性的岗位对比、风险提醒与 30 天备考投递建议。")
        return "\n".join(lines)

    def _generate_ai_explanation(
        self,
        client: OpenAI,
        model: str,
        profile: Dict[str, Any],
        top_items: List[Dict[str, Any]],
    ) -> str:
        evidence_blocks = []
        for idx, item in enumerate(top_items, 1):
            j = item["job"]
            evidence_blocks.append(
                f"[{idx}] 单位：{j['company']} | 岗位：{j['job_title']} | 类别：{j['category']} | "
                f"招录：{j['headcount']} | 学历：{j['education']} | 外语：{j['language_req']} | "
                f"地点：{j['location'][:120]} | 专业要求：{j['major_req'][:180]} | "
                f"系统量化分：{item['score']}分 | 风险提示：{'；'.join(item['warnings']) or '无明显硬冲突'}"
            )
        prompt = (
            "你是一位熟悉中国国家铁路集团（18个铁路局）、中国中车、中国中铁/铁建校招规则的高校就业指导专家。\n"
            "请严格基于下方【真实召回岗位证据】，为该学生生成一段清晰、实在、接地气的推荐解释与投递策略。\n"
            "要求：\n"
            "1. 只能引用下方列表里真实存在的单位和岗位，严禁编造任何库外岗位或薪资数字；\n"
            "2. 用中文分 3 点输出：① 最优先冲刺的 2-3 个岗位及具体推荐理由；② 需要提前权衡的现实风险（如倒班、基层站段、学历批次、专业核对）；③ 接下来 30 天的准备动作（材料、体检、面试重点）；\n"
            "3. 语言直白务实，控制在 450 字以内。\n\n"
            f"【学生画像】专业：{profile.get('major') or '未填'}；学历：{profile.get('education') or '本科'}；"
            f"外语：{profile.get('english') or '四级'}；意向地区/路局：{profile.get('target_region') or '不限'}；"
            f"接受倒班：{'是' if profile.get('accept_shift', True) else '否'}；"
            f"接受外勤：{'是' if profile.get('accept_outdoor', True) else '否'}；"
            f"技能与经历：{(profile.get('skills') or '') + ' ' + (profile.get('resume_text') or '')[:400]}\n\n"
            "【真实召回岗位证据】\n" + "\n".join(evidence_blocks)
        )
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "你是严谨务实的铁路行业就业推荐 Agent，只依据给定证据作答。"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.3,
                max_tokens=700,
            )
            return (resp.choices[0].message.content or "").strip()
        except Exception as e:
            return f"（AI 深度解读调用暂时不可用：{e}，已自动回退为规则解读）\n" + self._build_rule_summary(profile, top_items)

    def answer_question(
        self,
        question: str,
        use_ai: bool = True,
        user_api_key: str = "",
        user_base_url: str = "",
    ) -> Dict[str, Any]:
        """铁路就业 RAG 问答工具：先检索铁路术语词典 + 真实岗位库 Top-5，再生成有据可查的回答。"""
        q = (question or "").strip()
        if not q:
            return {"answer": "请输入你想了解的铁路就业问题，例如：车辆工程进铁路局有哪些对口岗位？动车组机械师和机务乘务有什么区别？", "sources": [], "ai_mode": "rule_only"}

        # 1. 命中铁路术语词典
        glossary_hits = []
        for term, info in RAILWAY_GLOSSARY.items():
            aliases = [a.strip() for a in info.get("aliases", "").split(",") if a.strip()]
            if term in q or any(a in q for a in aliases):
                glossary_hits.append({"term": term, "meaning": info["meaning"], "category": info["category"]})

        # 2. 检索真实岗位库 Top-5
        job_hits = self.retriever.search(q, top_k=5)
        sources = [
            {
                "id": j["id"],
                "company": j["company"],
                "job_title": j["job_title"],
                "education": j["education"],
                "headcount": j["headcount"],
                "source": j["source"],
                "source_url": j["source_url"],
                "score": score,
            }
            for j, score in job_hits
        ]

        if not use_ai:
            return {
                "answer": self._build_rule_qa(q, glossary_hits, job_hits),
                "glossary_hits": glossary_hits,
                "sources": sources,
                "ai_mode": "rule_only",
            }

        client, model, mode = _build_llm_client(user_api_key, user_base_url)
        if not client:
            return {
                "answer": self._build_rule_qa(q, glossary_hits, job_hits),
                "glossary_hits": glossary_hits,
                "sources": sources,
                "ai_mode": "rule_fallback",
            }

        context_lines = []
        if glossary_hits:
            context_lines.append("【铁路术语词典】")
            for g in glossary_hits:
                context_lines.append(f"- {g['term']}（{g['category']}）：{g['meaning']}")
        if job_hits:
            context_lines.append("【最新真实在招岗位证据】")
            for j, _ in job_hits:
                context_lines.append(
                    f"- {j['company']} · {j['job_title']}（学历：{j['education']}，外语：{j['language_req']}，"
                    f"招录：{j['headcount']}，地点：{j['location'][:100]}，专业：{j['major_req'][:160]}）"
                )

        prompt = (
            "请结合下方【铁路术语词典】与【最新真实在招岗位证据】，回答同学关于铁路行业就业的问题。\n"
            "要求：回答直白、准确、有依据，不编造不存在的招聘公告或工资；如果证据里没有覆盖，请明确说明需以中国铁路人才招聘网官方公告为准。\n\n"
            + "\n".join(context_lines)
            + f"\n\n【同学提问】{q}"
        )
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "你是石家庄铁道大学铁路行业就业智能问答助手，回答严格基于检索到的真实证据。"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.3,
                max_tokens=700,
            )
            ans = (resp.choices[0].message.content or "").strip()
            return {"answer": ans, "glossary_hits": glossary_hits, "sources": sources, "ai_mode": mode}
        except Exception as e:
            return {
                "answer": f"（AI 问答调用异常：{e}，已回退为知识库检索结果）\n" + self._build_rule_qa(q, glossary_hits, job_hits),
                "glossary_hits": glossary_hits,
                "sources": sources,
                "ai_mode": "rule_fallback",
            }

    def _build_rule_qa(self, q: str, glossary_hits: List[Dict], job_hits: List[Tuple[Dict, float]]) -> str:
        parts = []
        if glossary_hits:
            parts.append("【相关铁路术语解释】")
            for g in glossary_hits:
                parts.append(f"• {g['term']}：{g['meaning']}")
        if job_hits:
            parts.append("【岗位知识库直接检索到的相关真实岗位】")
            for j, _ in job_hits[:4]:
                parts.append(f"• {j['company']} - {j['job_title']}（学历：{j['education']}，招录：{j['headcount']}，来源：{j['source']}）")
        if not parts:
            parts.append("暂未在当前岗位库中直接命中该关键词，建议换用具体专业名（如车辆工程、土木工程）或站段术语（如动车组、机务段、中车）提问。")
        parts.append("\n（输入体验口令或填写个人 API Key 后可开启 DeepSeek 大模型深度问答）")
        return "\n".join(parts)
