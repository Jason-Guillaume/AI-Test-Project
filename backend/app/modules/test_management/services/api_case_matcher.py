"""测试用例与接口定义的通用路径提取、索引匹配与批量自动绑定服务。"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.api_testing.models import ApiDefinition
from app.modules.system.service import record_audit
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase, TestCaseRevision
from app.modules.test_management.schemas.cases import AutoBindApisOut, AutoBindApisRequest
from app.modules.test_management.services.case_revision_service import validate_case_refs
from app.modules.test_management.services.common import build_case_snapshot
from app.modules.test_management.services.export_service import resolve_descendant_suite_ids

_METHOD_PATH_RE = re.compile(
    r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b\s+(?:https?://[^\s'\"`<>，。；）\]]+|/[^\s'\"`<>，。；）\]]+)",
    re.IGNORECASE,
)
_FULL_URL_RE = re.compile(r"https?://[^\s'\"`<>，。；）\]]+", re.IGNORECASE)
_BARE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:/])(/[^\s'\"`<>，。；）\]]+)")
_PARAM_SEG_RE = re.compile(r"^(\{[^}]+\}|:[A-Za-z_][A-Za-z0-9_]*|\$\{[^}]+\}|[0-9]+|[0-9a-fA-F-]{24,})$")
_TRAILING_PUNCT = "`'\",;)]。；，"
_EXPLICIT_ENDPOINT_PREFIX_RE = re.compile(r"^\[[^\]]*(?:路径|接口|url|endpoint|api)[^\]]*\]", re.IGNORECASE)


@dataclass(frozen=True)
class ApiRef:
    id: int
    method: str
    path: str
    name: str

    @property
    def label(self) -> str:
        return f"{self.method} {self.path}（{self.name}）" if self.name else f"{self.method} {self.path}"


def _strip_unmatched_closing_brace(text: str) -> str:
    while text.endswith("}") and text.count("}") > text.count("{"):
        text = text[:-1]
    return text


def normalize_api_path(raw: str) -> str:
    """去除域名、协议、查询串与尾部非路径标点，保留 {param} 配对大括号，输出规范小写路径。"""
    text = _strip_unmatched_closing_brace((raw or "").strip().strip(_TRAILING_PUNCT))
    if text.lower().startswith(("http://", "https://")):
        text = urlparse(text).path or "/"
    text = text.split("?", 1)[0].split("#", 1)[0]
    text = _strip_unmatched_closing_brace(text.strip(_TRAILING_PUNCT))
    text = re.sub(r"/{2,}", "/", text)
    if not text.startswith("/"):
        text = f"/{text}"
    if len(text) > 1 and text.endswith("/"):
        text = text.rstrip("/")
    return text.lower()


def parameterize_path(normalized_path: str) -> str:
    """将动态路径参数段统一折叠为 {}，用于带具体 ID 实例路径的兜底匹配。"""
    parts = [p for p in normalized_path.split("/") if p]
    return "/" + "/".join("{}" if _PARAM_SEG_RE.match(p) else p for p in parts)


def _overlaps(span: tuple[int, int], consumed: list[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in consumed)


def extract_method_path_candidates(texts: Iterable[str]) -> list[tuple[str | None, str]]:
    """按优先级提取 (HTTP方法|None, 规范路径)，已消费的显式方法/URL 不再降级为无方法路径。"""
    found: list[tuple[str | None, str]] = []
    seen: set[tuple[str | None, str]] = set()
    for text in texts:
        if not text:
            continue
        consumed: list[tuple[int, int]] = []
        for match in _METHOD_PATH_RE.finditer(text):
            consumed.append(match.span())
            method = match.group(1).upper()
            pair = (method, normalize_api_path(match.group(0)[len(method):]))
            if pair not in seen:
                seen.add(pair)
                found.append(pair)
        for match in _FULL_URL_RE.finditer(text):
            if _overlaps(match.span(), consumed):
                continue
            consumed.append(match.span())
            pair = (None, normalize_api_path(match.group(0)))
            if pair[1] != "/" and pair not in seen:
                seen.add(pair)
                found.append(pair)
        for match in _BARE_PATH_RE.finditer(text):
            if _overlaps(match.span(), consumed):
                continue
            norm = normalize_api_path(match.group(1))
            if norm.count("/") < 2:
                continue
            pair = (None, norm)
            if pair not in seen:
                seen.add(pair)
                found.append(pair)
    return found


def collect_case_match_texts(
    *, title: str = "", preconditions: str = "", steps: Iterable[dict] = ()
) -> list[str]:
    texts = [str(st.get("action") or "") for st in steps if isinstance(st, dict)]
    if preconditions:
        texts.append(preconditions)
    if title:
        texts.append(title)
    return texts


class ApiDefinitionMatcher:
    """单次查询加载项目内接口索引，精确/参数化路径匹配且多接口歧义绝不静默错绑。"""

    def __init__(self, refs: Iterable[ApiRef]) -> None:
        self._by_method_exact: dict[tuple[str, str], list[ApiRef]] = {}
        self._by_method_param: dict[tuple[str, str], list[ApiRef]] = {}
        self._by_path_exact: dict[str, list[ApiRef]] = {}
        self._by_path_param: dict[str, list[ApiRef]] = {}
        for ref in refs:
            norm = normalize_api_path(ref.path)
            param = parameterize_path(norm)
            method = ref.method.upper()
            self._by_method_exact.setdefault((method, norm), []).append(ref)
            self._by_method_param.setdefault((method, param), []).append(ref)
            self._by_path_exact.setdefault(norm, []).append(ref)
            self._by_path_param.setdefault(param, []).append(ref)

    @classmethod
    def from_db(
        cls, db: Session, project_id: int, *, api_definition_id: int | None = None
    ) -> ApiDefinitionMatcher:
        stmt = select(ApiDefinition.id, ApiDefinition.method, ApiDefinition.path, ApiDefinition.name).where(
            ApiDefinition.project_id == project_id,
            ApiDefinition.deleted_at.is_(None),
        )
        if api_definition_id is not None:
            stmt = stmt.where(ApiDefinition.id == api_definition_id)
        rows = db.execute(stmt).all()
        return cls([ApiRef(id=r[0], method=r[1], path=r[2], name=r[3]) for r in rows])

    def _lookup(self, method: str | None, path: str) -> list[ApiRef]:
        param = parameterize_path(path)
        if method:
            return self._by_method_exact.get((method, path)) or self._by_method_param.get((method, param)) or []
        return self._by_path_exact.get(path) or self._by_path_param.get(param) or []

    def match_texts(self, texts: Iterable[str]) -> tuple[ApiRef | None, bool]:
        """收集全部候选命中；仅当无歧义且总唯一命中接口恰好为 1 个时返回，多接口场景判为歧义。"""
        matched_by_id: dict[int, ApiRef] = {}
        has_ambiguous = False
        for method, path in extract_method_path_candidates(texts):
            hits = self._lookup(method, path)
            if len(hits) == 1:
                matched_by_id[hits[0].id] = hits[0]
            elif len(hits) > 1:
                has_ambiguous = True
        if has_ambiguous or len(matched_by_id) > 1:
            return None, True
        if len(matched_by_id) == 1:
            return next(iter(matched_by_id.values())), False
        return None, False

    def match_case(
        self, *, title: str = "", preconditions: str = "", steps: Iterable[dict] = ()
    ) -> tuple[ApiRef | None, bool]:
        """按语义优先级分层匹配：显式路径标记行 -> 全部步骤 -> 前置条件 -> 标题，防辅助接口干扰主接口。"""
        step_actions = [str(st.get("action") or "").strip() for st in steps if isinstance(st, dict) and st.get("action")]
        explicit_lines = [line for line in step_actions if _EXPLICIT_ENDPOINT_PREFIX_RE.match(line)]
        tiers = [explicit_lines, step_actions, [preconditions] if preconditions else [], [title] if title else []]
        for tier in tiers:
            if not tier:
                continue
            ref, ambiguous = self.match_texts(tier)
            if ref is not None or ambiguous:
                return ref, ambiguous
        return None, False


def _bump_case_version(db: Session, case: TestCase, user_id: int, note: str) -> None:
    case.version += 1
    db.add(
        TestCaseRevision(
            case_id=case.id,
            version=case.version,
            snapshot=build_case_snapshot(case),
            changed_by=user_id,
            change_note=note,
        )
    )


def _bind_case_to_api(
    db: Session,
    case: TestCase,
    ref: ApiRef,
    *,
    set_case_type_api: bool,
    existing_links: dict[tuple[int, int], TestCaseExecutionLink],
    user_id: int,
) -> bool:
    case_changed = False
    if case.api_definition_id != ref.id:
        case.api_definition_id = ref.id
        case_changed = True
    if set_case_type_api and case.case_type != "api":
        case.case_type = "api"
        case_changed = True
    if case_changed:
        _bump_case_version(db, case, user_id, f"自动绑定接口：{ref.method} {ref.path}")

    link_changed = False
    existing = existing_links.get((case.id, ref.id))
    if existing is None:
        link = TestCaseExecutionLink(
            project_id=case.project_id,
            case_id=case.id,
            asset_type="api_definition",
            asset_id=ref.id,
            provenance="auto_matched",
            note=f"按接口路径自动绑定：{ref.method} {ref.path}",
            created_by=user_id,
        )
        db.add(link)
        existing_links[(case.id, ref.id)] = link
        link_changed = True
    elif existing.status != "active":
        existing.status = "active"
        link_changed = True
    return case_changed or link_changed


def _load_target_cases(db: Session, project_id: int, body: AutoBindApisRequest) -> list[TestCase]:
    stmt = select(TestCase).where(
        TestCase.project_id == project_id,
        TestCase.deleted_at.is_(None),
        TestCase.archived_at.is_(None),
    )
    if body.case_ids:
        stmt = stmt.where(TestCase.id.in_(body.case_ids))
    elif body.suite_id is not None:
        suite_ids = (
            resolve_descendant_suite_ids(db, project_id, body.suite_id)
            if body.include_descendants
            else [body.suite_id]
        )
        stmt = stmt.where(TestCase.suite_id.in_(suite_ids))
    return list(db.scalars(stmt).all())


def auto_bind_api_cases(
    db: Session, auth: AuthContext, project_id: int, body: AutoBindApisRequest
) -> AutoBindApisOut:
    """按步骤/前置/标题中的接口路径批量绑定已有测试用例到项目接口定义。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    if body.api_definition_id is not None:
        validate_case_refs(db, project_id, api_definition_id=body.api_definition_id)
    cases = _load_target_cases(db, project_id, body)
    if not cases:
        return AutoBindApisOut()

    matcher = ApiDefinitionMatcher.from_db(db, project_id, api_definition_id=body.api_definition_id)
    existing_links = {
        (lk.case_id, lk.asset_id): lk
        for lk in db.scalars(
            select(TestCaseExecutionLink).where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.case_id.in_([c.id for c in cases]),
                TestCaseExecutionLink.asset_type == "api_definition",
            )
        ).all()
    }

    matched = updated = already_bound = unmatched = ambiguous = 0
    for case in cases:
        if case.api_definition_id is not None and not body.overwrite_existing:
            already_bound += 1
            # 单接口扫描模式下绝不篡改已绑定其他接口的无关用例
            same_scope = body.api_definition_id is None or case.api_definition_id == body.api_definition_id
            if same_scope and body.set_case_type_api and case.case_type != "api":
                case.case_type = "api"
                _bump_case_version(db, case, auth.user_id, "批量归类为接口用例")
                updated += 1
            continue
        ref, is_ambiguous = matcher.match_case(
            title=case.title, preconditions=case.preconditions, steps=case.steps or []
        )
        if ref is None:
            ambiguous += int(is_ambiguous)
            unmatched += int(not is_ambiguous)
            continue
        matched += 1
        if _bind_case_to_api(
            db, case, ref, set_case_type_api=body.set_case_type_api,
            existing_links=existing_links, user_id=auth.user_id,
        ):
            updated += 1

    if updated > 0:
        record_audit(
            db,
            action="test_case.auto_bind_apis",
            resource_type="test_case",
            resource_id=project_id,
            summary=f"批量自动绑定接口用例：扫描 {len(cases)}，命中 {matched}，更新 {updated}，未命中 {unmatched}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()

    return AutoBindApisOut(
        scanned=len(cases), matched=matched, updated=updated,
        already_bound=already_bound, unmatched=unmatched, ambiguous=ambiguous,
    )
