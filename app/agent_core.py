"""
铁路行业就业智能推荐 Agent 核心层。
实现立项书规划的 4 大工具：
1. 岗位混合检索工具（HybridJobRetriever）
2. 学生画像多维匹配评分工具（score_profile_against_job）
3. 推荐解释生成工具（基于真实召回岗位生成可解释推荐理由，严禁捏造岗位）
4. 铁路就业 RAG 问答工具（结合铁路术语词典 + 真实岗位库证据作答）
"""
import ipaddress
import os
import re
import socket
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx
from openai import OpenAI

from app.search_engine import HybridJobRetriever, score_profile_against_job
from crawler.taxonomy import RAILWAY_GLOSSARY

DEFAULT_BASE_URL = (os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com") or "https://api.deepseek.com").strip()
DEFAULT_MODEL = (os.environ.get("DEEPSEEK_MODEL", "deepseek-chat") or "deepseek-chat").strip()

MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,64}$")
CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
NAT64_WELL_KNOWN_NET = ipaddress.ip_network("64:ff9b::/96")
NAT64_LOCAL_NET = ipaddress.ip_network("64:ff9b:1::/48")


def _is_public_ip(ip_obj: ipaddress._BaseAddress) -> bool:
    """校验 IP 地址是否为公网可路由地址（展开 IPv6 映射 IPv4 并拒绝私网/回环/链路本地/CGNAT/NAT64 等）。"""
    if ip_obj.version == 6 and (ip_obj in NAT64_WELL_KNOWN_NET or ip_obj in NAT64_LOCAL_NET):
        return False
    mapped = getattr(ip_obj, "ipv4_mapped", None)
    ip = mapped if mapped is not None else ip_obj
    if ip.version == 6 and (ip in NAT64_WELL_KNOWN_NET or ip in NAT64_LOCAL_NET):
        return False
    if ip.version == 4 and ip in CGNAT_NETWORK:
        return False
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def validate_base_url(url: str) -> Tuple[bool, str, str]:
    """
    校验自定义 API Base URL，防止 SSRF（拒绝控制字符/空白/非标准 IPv4/单标签主机名/内网/回环/云元数据/非 HTTPS/带凭据或查询参数的 URL）。
    返回 (is_valid, normalized_url, error_message)。
    """
    if url is None or url == "":
        return True, "", ""
    if not isinstance(url, str):
        return False, "", "自定义 API Base URL 必须为字符串。"

    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in url):
        return False, "", "自定义 API Base URL 不能包含空白字符或控制字符。"

    if len(url) > 512:
        return False, "", "自定义 API Base URL 长度不能超过 512 个字符。"

    try:
        parsed = urlsplit(url)
    except ValueError:
        return False, "", "自定义 API Base URL 格式不合法。"

    allow_http = os.environ.get("ALLOW_INSECURE_BASE_URL", "").strip() == "1"
    scheme = (parsed.scheme or "").lower()
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if scheme not in allowed_schemes:
        msg = "自定义 API Base URL 仅允许 HTTPS 协议。" if not allow_http else "自定义 API Base URL 仅允许 HTTP/HTTPS 协议。"
        return False, "", msg

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False, "", "自定义 API Base URL 不允许包含用户名或密码。"

    if parsed.query or parsed.fragment:
        return False, "", "自定义 API Base URL 不允许包含查询参数或锚点。"

    try:
        port = parsed.port
    except ValueError:
        return False, "", "自定义 API Base URL 端口格式不合法。"
    if port is not None and not (1 <= port <= 65535):
        return False, "", "自定义 API Base URL 端口范围不合法。"

    hostname = (parsed.hostname or "").strip(".").lower()
    if not hostname:
        return False, "", "自定义 API Base URL 缺少有效域名或主机地址。"

    if (
        hostname in {"localhost", "localhost.localdomain"}
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        return False, "", "自定义 API Base URL 不允许指向本机或内网域名。"

    # 判断是否为标准 IP 字面量，并拦截非规范 IPv4（十进制/八进制/十六进制/缩写）
    try:
        ip_literal: Optional[ipaddress._BaseAddress] = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is None:
        try:
            socket.inet_aton(hostname)
            # inet_aton 成功但 ipaddress.ip_address 失败，说明属于非规范 IPv4 字面量（如 2130706433 / 0177.0.0.1 / 127.1）
            return False, "", "自定义 API Base URL 不允许使用非标准 IPv4 地址写法。"
        except OSError:
            pass

        if "." not in hostname:
            return False, "", "自定义 API Base URL 不允许使用无点号的单标签主机名。"

        target_port = port or (443 if scheme == "https" else 80)
        try:
            addr_info = socket.getaddrinfo(hostname, target_port, type=socket.SOCK_STREAM)
            for item in addr_info:
                sockaddr = item[4]
                if not sockaddr:
                    continue
                ip_str = str(sockaddr[0]).split("%", 1)[0]
                resolved_ip = ipaddress.ip_address(ip_str)
                if not _is_public_ip(resolved_ip):
                    return False, "", "自定义 API Base URL 解析到非公网 IP 地址，已被安全策略拦截。"
        except socket.gaierror:
            # 离线或测试桩环境下允许合法公网域名格式通过，交由上游连接阶段处理
            pass
        except ValueError:
            return False, "", "自定义 API Base URL 主机解析结果不合法。"
    else:
        if not _is_public_ip(ip_literal):
            return False, "", "自定义 API Base URL 不允许指向内网、回环或保留 IP 地址。"

    normalized = f"{scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
    return True, normalized, ""


def validate_model_name(model: str) -> Tuple[bool, str, str]:
    """校验用户自定义模型名称格式（仅在 user_key 模式下生效）。"""
    raw = (model or "").strip()
    if not raw:
        return True, "", ""
    if len(raw) > 64 or not MODEL_NAME_RE.match(raw):
        return False, "", "模型名称格式不合法（仅支持字母、数字及 . _ : / - ，最长 64 字符）。"
    return True, raw, ""


def _build_llm_client(
    user_api_key: str = "",
    user_base_url: str = "",
    user_model: str = "",
) -> Tuple[Optional[OpenAI], str, str]:
    """
    返回 (client, model, mode_label)。
    安全隔离不变量：
    - 访客自带 user_api_key 时可使用通过 SSRF 校验的 user_base_url 与 user_model；
    - 使用服务端 DEEPSEEK_API_KEY（体验口令模式）时，严格锁定 DEFAULT_BASE_URL 与 DEFAULT_MODEL，绝不透传客户端 base_url 或 model；
    - 所有外部请求均禁用 HTTP 重定向（follow_redirects=False），防止 302 跳转至内网/元数据服务。
    """
    clean_user_key = (user_api_key or "").strip()
    if clean_user_key:
        ok_url, norm_url, err_url = validate_base_url(user_base_url)
        if not ok_url:
            raise ValueError(err_url)
        ok_model, norm_model, err_model = validate_model_name(user_model)
        if not ok_model:
            raise ValueError(err_model)
        base = norm_url or DEFAULT_BASE_URL
        model = norm_model or DEFAULT_MODEL
        http_client = httpx.Client(follow_redirects=False, timeout=25.0)
        try:
            client = OpenAI(
                api_key=clean_user_key,
                base_url=base,
                timeout=25.0,
                max_retries=1,
                http_client=http_client,
            )
            return client, model, "user_key"
        except Exception:
            http_client.close()
            raise

    server_key = (os.environ.get("DEEPSEEK_API_KEY", "") or "").strip()
    if server_key:
        http_client = httpx.Client(follow_redirects=False, timeout=25.0)
        try:
            client = OpenAI(
                api_key=server_key,
                base_url=DEFAULT_BASE_URL,
                timeout=25.0,
                max_retries=1,
                http_client=http_client,
            )
            return client, DEFAULT_MODEL, "server_key"
        except Exception:
            http_client.close()
            raise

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
        user_model: str = "",
    ) -> Dict[str, Any]:
        """
        工具链执行：
        Step 1: 结合画像构建检索查询词，先通过混合检索召回候选集；
        Step 2: 对全库或候选集执行多维度画像量化评分；
        Step 3: 生成结构化规则理由，并在 use_ai=True 时调用大模型生成深度可解释推荐总结与行动建议。
        """
        p = profile if isinstance(profile, dict) else {}
        query_parts = [
            str(p.get("major") or ""),
            str(p.get("education") or ""),
            str(p.get("target_region") or ""),
            str(p.get("target_category") or ""),
            str(p.get("skills") or ""),
        ]
        query = " ".join(part for part in query_parts if part and part != "不限").strip()

        retrieval_scores: Dict[str, float] = {}
        if query:
            for job, rscore in self.retriever.search(query, top_k=min(60, len(self.jobs))):
                retrieval_scores[job["id"]] = rscore

        ranked: List[Dict[str, Any]] = []
        target_cat = str(p.get("target_category") or "不限").strip()

        for job in self.jobs:
            if target_cat and target_cat != "不限" and job.get("category") != target_cat:
                continue
            eval_res = score_profile_against_job(p, job)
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
        fallback_notice = ""
        if use_ai and top_items:
            client: Optional[OpenAI] = None
            try:
                client, model, mode = _build_llm_client(user_api_key, user_base_url, user_model)
                if client:
                    ai_summary, ok_llm = self._generate_ai_explanation(client, model, p, top_items[:5])
                    if ok_llm:
                        ai_mode = mode
                    else:
                        ai_mode = "rule_fallback"
                        fallback_notice = "AI 深度分析服务暂时不可用或超时，已自动回退为规则引擎解读。"
                else:
                    ai_summary = self._build_rule_summary(p, top_items[:5])
                    ai_mode = "rule_fallback"
                    fallback_notice = "服务端暂未配置 AI 密钥，已自动回退为规则引擎解读。"
            except Exception:
                ai_summary = "（AI 深度分析服务暂时不可用或超时，已自动回退为规则引擎解读）\n" + self._build_rule_summary(
                    p, top_items[:5]
                )
                ai_mode = "rule_fallback"
                fallback_notice = "AI 深度分析服务暂时不可用或超时，已自动回退为规则引擎解读。"
            finally:
                if client is not None and hasattr(client, "close"):
                    try:
                        client.close()
                    except Exception:
                        pass
        elif top_items:
            ai_summary = self._build_rule_summary(p, top_items[:5])
        else:
            ai_summary = "当前筛选条件下暂无匹配岗位，建议放宽岗位方向或意向地区后重试。"

        result: Dict[str, Any] = {
            "total_evaluated": len(ranked),
            "recommendations": top_items,
            "summary": ai_summary,
            "ai_mode": ai_mode,
        }
        if fallback_notice:
            result["auth_notice"] = fallback_notice
        return result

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
    ) -> Tuple[str, bool]:
        evidence_blocks = []
        for idx, item in enumerate(top_items, 1):
            j = item["job"]
            evidence_blocks.append(
                f"[{idx}] 单位：{j['company']} | 岗位：{j['job_title']} | 类别：{j['category']} | "
                f"招录：{j['headcount']} | 学历：{j['education']} | 外语：{j['language_req']} | "
                f"地点：{str(j.get('location') or '')[:120]} | 专业要求：{str(j.get('major_req') or '')[:180]} | "
                f"系统量化分：{item['score']}分 | 风险提示：{'；'.join(item['warnings']) or '无明显硬冲突'}"
            )
        skills_snip = ((profile.get("skills") or "") + " " + (profile.get("resume_text") or ""))[:400]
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
            f"技能与经历：{skills_snip}\n\n"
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
            content = (resp.choices[0].message.content or "").strip()
            if not content:
                return "（AI 深度分析返回内容为空，已自动回退为规则引擎解读）\n" + self._build_rule_summary(profile, top_items), False
            return content, True
        except Exception:
            return "（AI 深度分析服务暂时不可用或超时，已自动回退为规则引擎解读）\n" + self._build_rule_summary(profile, top_items), False

    def answer_question(
        self,
        question: str,
        use_ai: bool = True,
        user_api_key: str = "",
        user_base_url: str = "",
        user_model: str = "",
    ) -> Dict[str, Any]:
        """铁路就业 RAG 问答工具：先检索铁路术语词典 + 真实岗位库 Top-5，再生成有据可查的回答。"""
        q = (question or "").strip()
        if not q:
            return {
                "answer": "请输入你想了解的铁路就业问题，例如：车辆工程进铁路局有哪些对口岗位？动车组机械师和机务乘务有什么区别？",
                "glossary_hits": [],
                "sources": [],
                "ai_mode": "rule_only",
            }

        glossary_hits = []
        for term, info in RAILWAY_GLOSSARY.items():
            aliases = [a.strip() for a in info.get("aliases", "").split(",") if a.strip()]
            if term in q or any(a in q for a in aliases):
                glossary_hits.append({"term": term, "meaning": info["meaning"], "category": info["category"]})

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

        client: Optional[OpenAI] = None
        try:
            client, model, mode = _build_llm_client(user_api_key, user_base_url, user_model)
            if not client:
                return {
                    "answer": "（服务端暂未配置 AI 密钥，已自动回退为知识库检索结果）\n" + self._build_rule_qa(q, glossary_hits, job_hits),
                    "glossary_hits": glossary_hits,
                    "sources": sources,
                    "ai_mode": "rule_fallback",
                    "auth_notice": "服务端暂未配置 AI 密钥，已自动回退为知识库检索结果。",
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
                        f"招录：{j['headcount']}，地点：{str(j.get('location') or '')[:100]}，专业：{str(j.get('major_req') or '')[:160]}）"
                    )

            prompt = (
                "请结合下方【铁路术语词典】与【最新真实在招岗位证据】，回答同学关于铁路行业就业的问题。\n"
                "要求：回答直白、准确、有依据，不编造不存在的招聘公告或工资；如果证据里没有覆盖，请明确说明需以中国铁路人才招聘网官方公告为准。\n\n"
                + "\n".join(context_lines)
                + f"\n\n【同学提问】{q}"
            )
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
            if not ans:
                return {
                    "answer": "（AI 问答服务返回内容为空，已自动回退为知识库检索结果）\n" + self._build_rule_qa(q, glossary_hits, job_hits),
                    "glossary_hits": glossary_hits,
                    "sources": sources,
                    "ai_mode": "rule_fallback",
                    "auth_notice": "AI 问答服务暂时不可用或超时，已自动回退为知识库检索结果。",
                }
            return {"answer": ans, "glossary_hits": glossary_hits, "sources": sources, "ai_mode": mode}
        except Exception:
            return {
                "answer": "（AI 问答服务暂时不可用或超时，已自动回退为知识库检索结果）\n" + self._build_rule_qa(q, glossary_hits, job_hits),
                "glossary_hits": glossary_hits,
                "sources": sources,
                "ai_mode": "rule_fallback",
                "auth_notice": "AI 问答服务暂时不可用或超时，已自动回退为知识库检索结果。",
            }
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:
                    pass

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
