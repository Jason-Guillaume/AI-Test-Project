"""测试用例与接口定义的通用路径提取、大小写/尾斜杠保真路由索引与分层证据匹配引擎。"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.api_testing.models import ApiDefinition

_METHOD_PATH_RE = re.compile(
    r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b\s+(?:https?://[^\s'\"`<>，。；）\]]+|/[^\s'\"`<>，。；）\]]+)",
    re.IGNORECASE,
)
_FULL_URL_RE = re.compile(r"https?://[^\s'\"`<>，。；）\]]+", re.IGNORECASE)
_BARE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:/])(/[^\s'\"`<>，。；）\]]+)")
_TEMPLATE_PARAM_RE = re.compile(r"^(\{[^}]+\}|:[A-Za-z_][A-Za-z0-9_]*|\$\{[^}]+\})$")
_LEGACY_PARAM_SEG_RE = re.compile(r"^(\{[^}]+\}|:[A-Za-z_][A-Za-z0-9_]*|\$\{[^}]+\}|[0-9]+|[0-9a-fA-F-]{24,})$")
_TRAILING_PUNCT = "`'\",;)]。；，"
_EXPLICIT_ENDPOINT_PREFIX_RE = re.compile(r"^\[[^\]]*(?:路径|接口|url|endpoint|api)[^\]]*\]", re.IGNORECASE)
_PREREQ_STEP_RE = re.compile(
    r"(?:^\[[^\]]*前置[^\]]*\]|^前置[:：]|先登录|登录获取|先调用.*?(?:登录|鉴权|token)|^setup[:：]|^prerequisite[:：])",
    re.IGNORECASE,
)
_MATCH_TIER_RANK = {"exact_route": 1, "parameterized_route": 2, "normalized_route": 3, "": 99}


@dataclass(frozen=True)
class ApiRef:
    """项目内活跃接口定义的轻量引用。"""

    id: int
    method: str
    path: str
    name: str
    version: int = 1

    @property
    def label(self) -> str:
        return f"{self.method} {self.path}（{self.name}）" if self.name else f"{self.method} {self.path}"


@dataclass(frozen=True)
class _IndexedTemplate:
    ref: ApiRef
    segments: tuple[str, ...]
    lower_segments: tuple[str, ...]
    trailing_slash: bool
    param_flags: tuple[bool, ...]
    literal_count: int


@dataclass
class CaseMatchResult:
    """单条用例的分层证据匹配明细结果。"""

    api_ref: ApiRef | None = None
    is_ambiguous: bool = False
    evidence_tier: str = ""
    match_tier: str = ""
    matched_method: str | None = None
    matched_path: str = ""
    competing_candidates: list[ApiRef] = field(default_factory=list)


def _strip_unmatched_closing_brace(text: str) -> str:
    while text.endswith("}") and text.count("}") > text.count("{"):
        text = text[:-1]
    return text


def canonicalize_api_path(raw: str) -> str:
    """提取路径并保留大小写与尾斜杠语义，仅去除协议域名、查询串、片段与尾部非路径标点。"""
    text = _strip_unmatched_closing_brace((raw or "").strip().strip(_TRAILING_PUNCT))
    if text.lower().startswith(("http://", "https://")):
        text = urlparse(text).path or "/"
    text = text.split("?", 1)[0].split("#", 1)[0]
    text = _strip_unmatched_closing_brace(text.strip(_TRAILING_PUNCT))
    text = re.sub(r"/{2,}", "/", text)
    if not text.startswith("/"):
        text = f"/{text}"
    return text


def normalize_api_path(raw: str) -> str:
    """显式归一化路径（去尾斜杠并转小写），仅用于显式降级匹配或历史调用兼容。"""
    text = canonicalize_api_path(raw)
    if len(text) > 1 and text.endswith("/"):
        text = text.rstrip("/")
    return text.lower()


def parameterize_path(normalized_path: str) -> str:
    """将动态路径段统一折叠为 {}（保留历史导出接口兼容）。"""
    parts = [p for p in normalized_path.split("/") if p]
    return "/" + "/".join("{}" if _LEGACY_PARAM_SEG_RE.match(p) else p for p in parts)


def _split_route_segments(canonical_path: str) -> tuple[tuple[str, ...], bool]:
    if canonical_path == "/":
        return (), False
    trailing_slash = canonical_path.endswith("/")
    segments = tuple(p for p in canonical_path.split("/") if p)
    return segments, trailing_slash


def _overlaps(span: tuple[int, int], consumed: list[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in consumed)


def extract_method_path_candidates(texts: Iterable[str]) -> list[tuple[str | None, str]]:
    """按优先级提取 (HTTP方法|None, 保真规范路径)，保留大小写与尾斜杠。"""
    found: list[tuple[str | None, str]] = []
    seen: set[tuple[str | None, str]] = set()
    for text in texts:
        if not text:
            continue
        consumed: list[tuple[int, int]] = []
        for match in _METHOD_PATH_RE.finditer(text):
            consumed.append(match.span())
            method = match.group(1).upper()
            pair = (method, canonicalize_api_path(match.group(0)[len(method):]))
            if pair not in seen:
                seen.add(pair)
                found.append(pair)
        for match in _FULL_URL_RE.finditer(text):
            if _overlaps(match.span(), consumed):
                continue
            consumed.append(match.span())
            pair = (None, canonicalize_api_path(match.group(0)))
            if pair[1] != "/" and pair not in seen:
                seen.add(pair)
                found.append(pair)
        for match in _BARE_PATH_RE.finditer(text):
            if _overlaps(match.span(), consumed):
                continue
            canon = canonicalize_api_path(match.group(1))
            if canon.rstrip("/").count("/") < 2:
                continue
            pair = (None, canon)
            if pair not in seen:
                seen.add(pair)
                found.append(pair)
    return found


def collect_case_match_texts(
    *, title: str = "", preconditions: str = "", steps: Iterable[dict] = ()
) -> list[str]:
    texts = [str(st.get("action") or "") for st in steps if isinstance(st, dict)]
    if title:
        texts.append(title)
    if preconditions:
        texts.append(preconditions)
    return texts


def _build_template(ref: ApiRef, canon: str) -> _IndexedTemplate | None:
    segments, trailing_slash = _split_route_segments(canon)
    param_flags = tuple(bool(_TEMPLATE_PARAM_RE.match(seg)) for seg in segments)
    if not any(param_flags):
        return None
    literal_count = sum(1 for flag in param_flags if not flag)
    return _IndexedTemplate(
        ref=ref, segments=segments, lower_segments=tuple(seg.lower() for seg in segments),
        trailing_slash=trailing_slash, param_flags=param_flags, literal_count=literal_count,
    )


def _template_matches(
    tpl: _IndexedTemplate,
    cand_segments: tuple[str, ...],
    cand_lower: tuple[str, ...],
    cand_trailing: bool,
    *,
    case_insensitive: bool,
    ignore_trailing_slash: bool,
) -> bool:
    if not ignore_trailing_slash and tpl.trailing_slash != cand_trailing:
        return False
    tpl_segs = tpl.lower_segments if case_insensitive else tpl.segments
    cmp_segs = cand_lower if case_insensitive else cand_segments
    return all(is_param or t == c for t, is_param, c in zip(tpl_segs, tpl.param_flags, cmp_segs, strict=True))


class ApiDefinitionMatcher:
    """全量索引项目活跃接口并分层精确/参数化匹配，绝不因单接口预过滤掩盖竞争候选。"""

    def __init__(
        self,
        refs: Iterable[ApiRef],
        *,
        target_api_id: int | None = None,
        allow_normalized_fallback: bool = False,
    ) -> None:
        self._refs: list[ApiRef] = list(refs)
        self._refs_by_id: dict[int, ApiRef] = {ref.id: ref for ref in self._refs}
        self._target_api_id = target_api_id
        self._allow_normalized_fallback = allow_normalized_fallback
        self._by_method_exact: dict[tuple[str, str], list[ApiRef]] = {}
        self._by_path_exact: dict[str, list[ApiRef]] = {}
        self._by_method_norm: dict[tuple[str, str], list[ApiRef]] = {}
        self._by_path_norm: dict[str, list[ApiRef]] = {}
        self._templates_by_method: dict[tuple[str, int], list[_IndexedTemplate]] = {}
        self._templates_by_len: dict[int, list[_IndexedTemplate]] = {}
        for ref in self._refs:
            canon = canonicalize_api_path(ref.path)
            norm = normalize_api_path(canon)
            method = ref.method.upper()
            self._by_method_exact.setdefault((method, canon), []).append(ref)
            self._by_path_exact.setdefault(canon, []).append(ref)
            self._by_method_norm.setdefault((method, norm), []).append(ref)
            self._by_path_norm.setdefault(norm, []).append(ref)
            tpl = _build_template(ref, canon)
            if tpl is not None:
                seg_len = len(tpl.segments)
                self._templates_by_method.setdefault((method, seg_len), []).append(tpl)
                self._templates_by_len.setdefault(seg_len, []).append(tpl)

    @property
    def refs(self) -> list[ApiRef]:
        return list(self._refs)

    def get_ref(self, api_id: int) -> ApiRef | None:
        return self._refs_by_id.get(api_id)

    @classmethod
    def from_db(
        cls, db: Session, project_id: int, *, api_definition_id: int | None = None, allow_normalized_fallback: bool = False
    ) -> ApiDefinitionMatcher:
        """始终先索引项目内全部未删除接口，仅在最终输出阶段按 api_definition_id 过滤。"""
        stmt = (
            select(ApiDefinition.id, ApiDefinition.method, ApiDefinition.path, ApiDefinition.name, ApiDefinition.version)
            .where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
            .order_by(ApiDefinition.id.asc())
        )
        rows = db.execute(stmt).all()
        refs = [ApiRef(id=r[0], method=r[1], path=r[2], name=r[3], version=int(r[4] or 1)) for r in rows]
        return cls(refs, target_api_id=api_definition_id, allow_normalized_fallback=allow_normalized_fallback)

    def _match_templates(
        self, method: str | None, canonical_path: str, *, case_insensitive: bool, ignore_trailing_slash: bool
    ) -> list[ApiRef]:
        cand_segments, cand_trailing = _split_route_segments(canonical_path)
        cand_lower = tuple(seg.lower() for seg in cand_segments)
        pool = (
            self._templates_by_method.get((method, len(cand_segments)), [])
            if method
            else self._templates_by_len.get(len(cand_segments), [])
        )
        matched = [
            tpl for tpl in pool
            if _template_matches(
                tpl, cand_segments, cand_lower, cand_trailing,
                case_insensitive=case_insensitive, ignore_trailing_slash=ignore_trailing_slash,
            )
        ]
        if not matched:
            return []
        max_literals = max(tpl.literal_count for tpl in matched)
        return [tpl.ref for tpl in matched if tpl.literal_count == max_literals]

    def lookup_route(self, method: str | None, path: str) -> tuple[list[ApiRef], str]:
        """分层查询路由：Tier 1 保真精确路由 -> Tier 2 参数化模板路由 -> Tier 3（可选）归一化兜底。"""
        canon = canonicalize_api_path(path)
        upper_method = method.upper().strip() if method and method.strip() else None
        exact = self._by_method_exact.get((upper_method, canon)) if upper_method else self._by_path_exact.get(canon)
        if exact:
            return list(exact), "exact_route"
        param_hits = self._match_templates(upper_method, canon, case_insensitive=False, ignore_trailing_slash=False)
        if param_hits:
            return param_hits, "parameterized_route"
        if not self._allow_normalized_fallback:
            return [], ""
        norm = normalize_api_path(canon)
        norm_exact = self._by_method_norm.get((upper_method, norm)) if upper_method else self._by_path_norm.get(norm)
        if norm_exact:
            return list(norm_exact), "normalized_route"
        norm_param = self._match_templates(upper_method, canon, case_insensitive=True, ignore_trailing_slash=True)
        return (norm_param, "normalized_route") if norm_param else ([], "")

    def match_texts_detailed(self, texts: Iterable[str], *, evidence_tier: str = "") -> CaseMatchResult:
        """收集全部候选并识别歧义；保留全部竞争接口用于预览审核。"""
        matched_by_id: dict[int, ApiRef] = {}
        best_tier = ""
        matched_method: str | None = None
        matched_path = ""
        for method, path in extract_method_path_candidates(texts):
            hits, route_tier = self.lookup_route(method, path)
            if not hits:
                continue
            for ref in hits:
                matched_by_id[ref.id] = ref
            if _MATCH_TIER_RANK[route_tier] < _MATCH_TIER_RANK[best_tier]:
                best_tier = route_tier
                matched_method = method or hits[0].method
                matched_path = path
        if not matched_by_id:
            return CaseMatchResult()
        ordered = sorted(matched_by_id.values(), key=lambda r: r.id)
        if len(ordered) > 1:
            return CaseMatchResult(
                api_ref=None,
                is_ambiguous=True,
                evidence_tier=evidence_tier,
                match_tier=best_tier,
                matched_method=matched_method,
                matched_path=matched_path,
                competing_candidates=ordered,
            )
        ref = ordered[0]
        return CaseMatchResult(
            api_ref=ref,
            is_ambiguous=False,
            evidence_tier=evidence_tier,
            match_tier=best_tier,
            matched_method=matched_method or ref.method,
            matched_path=matched_path or ref.path,
            competing_candidates=[],
        )

    def _apply_target_filter(self, result: CaseMatchResult) -> CaseMatchResult:
        if self._target_api_id is None:
            return result
        if result.api_ref is not None:
            return result if result.api_ref.id == self._target_api_id else CaseMatchResult()
        if result.is_ambiguous and any(c.id == self._target_api_id for c in result.competing_candidates):
            return result
        return CaseMatchResult()

    def match_case_detailed(
        self, *, title: str = "", preconditions: str = "", steps: Iterable[dict] = ()
    ) -> CaseMatchResult:
        """按语义证据分层匹配：显式路径行 -> 非前置步骤 -> 全部步骤 -> 标题 -> 前置条件。"""
        step_actions = [str(st.get("action") or "").strip() for st in steps if isinstance(st, dict) and st.get("action")]
        explicit_lines = [line for line in step_actions if _EXPLICIT_ENDPOINT_PREFIX_RE.match(line)]
        target_steps = [line for line in step_actions if not _PREREQ_STEP_RE.search(line)]
        tiers: list[tuple[str, list[str]]] = [
            ("explicit_endpoint", explicit_lines),
            ("step", target_steps),
            ("step", step_actions),
            ("title", [title] if title else []),
            ("precondition", [preconditions] if preconditions else []),
        ]
        for tier_name, lines in tiers:
            if not lines:
                continue
            res = self.match_texts_detailed(lines, evidence_tier=tier_name)
            if res.api_ref is not None or res.is_ambiguous:
                return self._apply_target_filter(res)
        return CaseMatchResult()

    def match_texts(self, texts: Iterable[str]) -> tuple[ApiRef | None, bool]:
        res = self._apply_target_filter(self.match_texts_detailed(texts))
        return res.api_ref, res.is_ambiguous

    def match_case(
        self, *, title: str = "", preconditions: str = "", steps: Iterable[dict] = ()
    ) -> tuple[ApiRef | None, bool]:
        res = self.match_case_detailed(title=title, preconditions=preconditions, steps=steps)
        return res.api_ref, res.is_ambiguous


def auto_bind_api_cases(db: Session, auth: object, project_id: int, body: object) -> object:
    """兼容原入口导出，实际执行委托给 api_case_match_preview 安全确认流程。"""
    from app.modules.test_management.services.api_case_match_preview import confirm_auto_bind_api_cases

    return confirm_auto_bind_api_cases(db, auth, project_id, body)  # type: ignore[arg-type]
