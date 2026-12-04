"""文本清洗、内容哈希与基于 jieba 领域词典的中英文分词工具。"""
from __future__ import annotations

import hashlib
import re

import jieba

# 软件测试与研发领域专业词典，避免 jieba 将核心业务词切碎
DOMAIN_TERMS = (
    "幂等", "验签", "鉴权", "越权", "脱敏", "熔断", "降级", "限流", "灰度发布",
    "契约测试", "回归测试", "冒烟测试", "压力测试", "自动化测试", "测试用例",
    "测试点", "测试计划", "测试套件", "接口文档", "支付回调", "重试机制",
    "死信队列", "超时时间", "知识库", "混合检索", "语义向量", "重排序",
)

_JIEBA_INITIALIZED = False
_STOPWORDS = frozenset(
    {
        "的", "了", "和", "是", "在", "就", "都", "而", "及", "与", "着", "或", "一个", "没有", "我们", "你们", "他们",
        "the", "a", "an", "and", "or", "is", "are", "was", "were", "to", "of", "in", "on", "for", "with", "as", "by",
    }
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTI_SPACE_RE = re.compile(r"[ \t]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_TOKEN_KEEP_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9_./:-]+")
_CODE_IDENTIFIER_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+")


def _ensure_jieba_ready() -> None:
    global _JIEBA_INITIALIZED
    if not _JIEBA_INITIALIZED:
        for term in DOMAIN_TERMS:
            jieba.add_word(term)
        _JIEBA_INITIALIZED = True


def clean_text(text: str) -> str:
    """清洗控制字符、冗余空白，同时保留 Markdown 换行与表格结构。"""
    cleaned = _CTRL_CHARS_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = [_MULTI_SPACE_RE.sub(" ", ln).rstrip() for ln in cleaned.split("\n")]
    return _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(lines)).strip()


def compute_content_hash(text: str) -> str:
    """计算规范化文本的 SHA-256 哈希，用于去重与增量索引比对。"""
    return hashlib.sha256(clean_text(text).encode("utf-8")).hexdigest()


def tokenize_chinese_and_code(text: str) -> list[str]:
    """使用 jieba 搜索引擎模式对中英文及接口路径/错误码进行分词，保留完整错误码标识符并过滤停用词。"""
    _ensure_jieba_ready()
    tokens: list[str] = []
    # 先保留完整下划线错误码/标识符（如 err_pay_409、risk_001），避免被 jieba 按下划线切碎
    for ident in _CODE_IDENTIFIER_RE.findall(text):
        tokens.append(ident.lower())
    for raw in jieba.cut_for_search(text):
        tok = raw.strip().lower()
        if not tok or tok in _STOPWORDS:
            continue
        if not _TOKEN_KEEP_RE.fullmatch(tok):
            for sub in _TOKEN_KEEP_RE.findall(tok):
                if sub and sub not in _STOPWORDS:
                    tokens.append(sub)
            continue
        tokens.append(tok)
    return tokens


def build_search_tokens_text(title: str, section_path: str, content: str) -> str:
    """拼接标题、章节路径与正文的分词结果，供 PostgreSQL TSVECTOR 与 pg_trgm 索引。"""
    combined = " ".join(part for part in (title, section_path, content) if part)
    return " ".join(tokenize_chinese_and_code(combined))
