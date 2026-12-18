"""知识中心审计第三批回归测试：Chat 探针（KC-06）、原文游标分页（KC-07）、历史版本详情（KC-10）与证据章节归属（KC-14）。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.agents.models import ModelConfig
from app.modules.knowledge.reader_models import KnowledgeSection
from app.modules.knowledge.retrieval import _attach_hit_section_ids
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember
from tests.conftest import register_and_login


def _setup_org_proj(client: TestClient, slug: str) -> tuple[dict[str, str], int, int, int]:
    uid, token = register_and_login(client, f"u_{slug}", f"{slug}@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    with SessionLocal() as db:
        org = Organization(name=f"Org-{slug}", slug=f"org-{slug}", created_by=uid)
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name=f"Proj-{slug}", key=slug.upper()[:16], created_by=uid)
        db.add(proj)
        db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=uid, role="owner"))
        db.add(ProjectMember(project_id=proj.id, user_id=uid, role="owner"))
        db.commit()
        return headers, uid, org.id, proj.id


def test_kc06_chat_model_probe_routes_without_kind_mismatch(client: TestClient) -> None:
    """KC-06：知识库模型测试接口支持 chat 类型摘要模型（确定性零付费探针，不再 400 MODEL_KIND_MISMATCH）。"""
    headers, _, org_id, proj_id = _setup_org_proj(client, "kc06probe")
    with SessionLocal() as db:
        chat_model = ModelConfig(
            organization_id=org_id,
            name="摘要Chat探针测试模型",
            provider="test_double",
            model_kind="chat",
            model_id="chat-probe-v1",
            base_url="https://api.example.com/v1",
            is_default=True,
            is_active=True,
        )
        db.add(chat_model)
        db.commit()
        mid = chat_model.id

    resp = client.post(f"/api/v1/projects/{proj_id}/knowledge/models/{mid}/test", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body.get("model_kind") == "chat"


def test_kc07_reader_content_cursor_pagination_restores_full_text_without_skipping(client: TestClient) -> None:
    """KC-07：64KB 字节截断与单块超限场景下，按 next_cursor 逐页拉取可 100% 字节级无损还原原文。"""
    headers, _, _, proj_id = _setup_org_proj(client, "kc07cursor")
    kb = client.post(f"/api/v1/projects/{proj_id}/knowledge/bases", headers=headers, json={"name": "长文分页库"}).json()

    # 构造 10 个章节（含中文多字节字符）与一个超过 8KB 的大块，配合 max_bytes=4096 触发多块截断和单块内截断
    paragraphs = [f"## 章节{i}\n\n" + f"段落{i}：中文多字节测试数据-" * 180 for i in range(10)]
    big_block = "## 超大单块\n\n" + ("超长单块中文验证内容ABC123-" * 500)
    full_md = "\n\n".join([*paragraphs, big_block])

    doc = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents",
        headers=headers,
        json={"title": "超长规范文档", "content": full_md, "knowledge_base_id": kb["id"]},
    ).json()

    # 先拉取全量单页（不触发截断）作为基准，或者从投影计算期望块文本
    collected_by_block: dict[tuple[int, str], list[str]] = {}
    block_order: list[tuple[int, str]] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, object] = {"page_size": 20, "max_bytes": 4096}
        if cursor:
            params["cursor"] = cursor
        r = client.get(
            f"/api/v1/projects/{proj_id}/knowledge/documents/{doc['id']}/content",
            headers=headers,
            params=params,
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["returned_bytes"] <= 4096
        for item in data["items"]:
            bkey = (int(item["section_id"]), str(item["block_id"]))
            if bkey not in collected_by_block:
                collected_by_block[bkey] = []
                block_order.append(bkey)
            collected_by_block[bkey].append(item["text"])
        pages += 1
        assert pages <= 60, "游标分页出现死循环"
        if not data["has_more"]:
            break
        cursor = data.get("next_cursor")
        assert cursor, "has_more=True 时必须返回非空 next_cursor"

    assert pages >= 5
    # 校验每个块还原后与数据库规范化原文完全一致
    with SessionLocal() as db:
        secs = db.query(KnowledgeSection).filter(
            KnowledgeSection.document_id == doc["id"], KnowledgeSection.is_active.is_(True)
        ).order_by(KnowledgeSection.ordinal.asc()).all()
        expected_blocks: dict[tuple[int, str], str] = {}
        for sec in secs:
            for blk in sec.blocks_json or []:
                expected_blocks[(int(sec.id), str(blk["block_id"]))] = str(blk["text"])

    assert set(block_order) == set(expected_blocks.keys())
    for bkey, expected_text in expected_blocks.items():
        restored = "".join(collected_by_block[bkey])
        assert restored == expected_text, f"block {bkey} restored mismatch (len {len(restored)} != {len(expected_text)})"


def test_kc10_historical_version_detail_returns_requested_version(client: TestClient) -> None:
    """KC-10：详情接口接受 version 参数并返回对应历史版本元数据与投影，不静默替换成最新版本。"""
    headers, _, _, proj_id = _setup_org_proj(client, "kc10hist")
    kb = client.post(f"/api/v1/projects/{proj_id}/knowledge/bases", headers=headers, json={"name": "版本阅读库"}).json()

    doc = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents",
        headers=headers,
        json={"title": "版本演进文档", "content": "# V1 章节\n\n这是 V1 专属旧内容。", "knowledge_base_id": kb["id"]},
    ).json()
    upd = client.patch(
        f"/api/v1/projects/{proj_id}/knowledge/documents/{doc['id']}",
        headers=headers,
        json={"content": "# V2 第一章\n\n新版内容。\n\n# V2 第二章\n\n新增章节。", "change_note": "升级到 v2"},
    )
    assert upd.status_code == 200

    v1_detail = client.get(
        f"/api/v1/projects/{proj_id}/knowledge/documents/{doc['id']}",
        headers=headers,
        params={"version": 1},
    )
    assert v1_detail.status_code == 200, v1_detail.text
    v1_data = v1_detail.json()
    assert v1_data["viewing_version"] == 1
    assert v1_data["current_version"] == 2
    assert v1_data["is_historical_version"] is True

    # 不存在版本应返回 404
    v99 = client.get(
        f"/api/v1/projects/{proj_id}/knowledge/documents/{doc['id']}",
        headers=headers,
        params={"version": 99},
    )
    assert v99.status_code == 404


def test_kc14_unmatched_section_path_does_not_fabricate_first_section(client: TestClient) -> None:
    """KC-14：检索命中无法精确匹配章节时，section_id 必须保持 None，严禁伪造首个无关章节。"""
    headers, _, _, proj_id = _setup_org_proj(client, "kc14ev")
    kb = client.post(f"/api/v1/projects/{proj_id}/knowledge/bases", headers=headers, json={"name": "证据定位库"}).json()
    doc = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents",
        headers=headers,
        json={"title": "多章节文档", "content": "# 第一章\n\n内容一。\n\n# 第二章\n\n内容二。", "knowledge_base_id": kb["id"]},
    ).json()
    # 触发投影生成
    client.get(f"/api/v1/projects/{proj_id}/knowledge/documents/{doc['id']}", headers=headers)

    class _FakeHit:
        def __init__(self, doc_id: int, doc_ver: int, section_path: str) -> None:
            self.document_id = doc_id
            self.document_version = doc_ver
            self.section_path = section_path
            self.section_id: int | None = None

    hit_unmatched = _FakeHit(doc["id"], 1, "不存在的章节路径 / 幽灵标题")
    hit_matched = _FakeHit(doc["id"], 1, "第二章")
    with SessionLocal() as db:
        _attach_hit_section_ids(db, proj_id, [hit_unmatched, hit_matched])

    assert hit_unmatched.section_id is None
    assert hit_matched.section_id is not None
