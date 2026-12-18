"""
本地免费 PDF 简历文本解析与画像关键字段自动提取模块。
合规保障：上传的 PDF 仅在内存 BytesIO 中解析，绝不写入服务器磁盘或数据库。
"""
import io
import re
from typing import Dict, Any

from pypdf import PdfReader

from crawler.taxonomy import COMMON_MAJORS


def parse_pdf_resume_bytes(file_bytes: bytes) -> Dict[str, Any]:
    """从内存字节流提取文字版 PDF 简历文本并初步提取专业、学历、英语等级等画像信息。"""
    reader = PdfReader(io.BytesIO(file_bytes))
    pages_text = []
    for page in reader.pages[:6]:
        t = page.extract_text() or ""
        if t.strip():
            pages_text.append(t.strip())
    full_text = "\n".join(pages_text).strip()

    if len(full_text) < 20:
        return {
            "ok": False,
            "message": "未能从 PDF 中提取到足够文字（可能是纯图片扫描件），请直接复制简历文字粘贴或手动勾选画像。",
            "text": "",
            "extracted": {},
        }

    extracted: Dict[str, Any] = {}
    # 识别专业
    for m in COMMON_MAJORS:
        if m in full_text:
            extracted["major"] = m
            break
    # 识别学历
    if any(k in full_text for k in ["博士", "PhD", "Ph.D"]):
        extracted["education"] = "博士"
    elif any(k in full_text for k in ["硕士", "研究生", "Master"]):
        extracted["education"] = "硕士"
    elif any(k in full_text for k in ["本科", "学士", "Bachelor", "石家庄铁道大学"]):
        extracted["education"] = "本科"
    elif any(k in full_text for k in ["大专", "专科"]):
        extracted["education"] = "大专"

    # 识别英语等级
    if any(k in full_text for k in ["CET-6", "CET6", "英语六级", "大学英语六级", "六级"]):
        extracted["english"] = "六级"
    elif any(k in full_text for k in ["CET-4", "CET4", "英语四级", "大学英语四级", "四级"]):
        extracted["english"] = "四级"

    # 识别 GPA
    gpa_m = re.search(r"GPA[：:\s]*([0-4]\.\d{1,2})", full_text, re.I)
    if gpa_m:
        extracted["gpa"] = gpa_m.group(1)

    return {
        "ok": True,
        "message": f"已从内存解析 {len(reader.pages)} 页 PDF 文本（共 {len(full_text)} 字），简历文件未落盘保存。",
        "text": full_text[:3000],
        "extracted": extracted,
    }
