"""知识中心 Alembic 迁移兼容性与四张存量 RAG 表保护验证测试（AC18）。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.knowledge.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeSection,
    KnowledgeSummary,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
VERSIONS_DIR = BACKEND_DIR / "alembic" / "versions"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from gate_checks import validate_alembic_revisions  # noqa: E402

DEFAULT_TEST_DB_URL = "postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test"
BASE_REVISION = "pipeline_attempt_history"
KC_REVISION = "add_knowledge_center_tables"
KC_V2_REVISION = "harden_knowledge_summaries_idx"
HEAD_REVISION = "add_defect_cause_share_att"


def _run_alembic(args: list[str], db_url: str) -> subprocess.CompletedProcess[str]:
    """在 backend 目录下以隔离测试环境变量执行 Alembic 命令。"""
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": db_url,
            "ENVIRONMENT": "test",
            "SECRET_KEY": "test-v2-secret-key-at-least-32-characters-long",
        }
    )
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _seed_org_and_project(conn) -> tuple[int, int]:
    """写入迁移测试所需的最小用户、组织与项目记录。"""
    user_id = conn.execute(
        text(
            "INSERT INTO users (username, email, full_name, password_hash, is_active, is_admin, created_at, updated_at) "
            "VALUES ('kc_mig_user', 'kc_mig@example.com', '迁移测试用户', 'hash_placeholder', true, true, now(), now()) "
            "RETURNING id"
        )
    ).scalar_one()
    org_id = conn.execute(
        text(
            "INSERT INTO organizations (name, slug, description, created_by, created_at, updated_at) "
            "VALUES ('迁移测试组织', 'kc-mig-org', '', :uid, now(), now()) RETURNING id"
        ),
        {"uid": user_id},
    ).scalar_one()
    project_id = conn.execute(
        text(
            "INSERT INTO projects (organization_id, name, key, description, created_by, created_at, updated_at) "
            "VALUES (:oid, '迁移测试项目', 'KC_MIG', '', :uid, now(), now()) RETURNING id"
        ),
        {"oid": org_id, "uid": user_id},
    ).scalar_one()
    return user_id, project_id


def _seed_legacy_rag_rows(conn) -> dict[str, int]:
    """在旧版本库（pipeline_attempt_history）写入四张存量 RAG 表数据。"""
    user_id, project_id = _seed_org_and_project(conn)
    kb_id = conn.execute(
        text(
            "INSERT INTO knowledge_bases ("
            "project_id, name, category, description, active_index_generation, active_embedding_fingerprint, "
            "active_embedding_model, rebuild_required, rebuild_reason, chunking_config_json, "
            "retrieval_config_json, authorized_asset_types, is_default, created_by, created_at, updated_at"
            ") VALUES ("
            ":pid, '存量知识库', 'requirement', '升级前数据', 2, 'fp-legacy-v1', 'text-emb-legacy', "
            "false, '', '{}'::jsonb, '{}'::jsonb, '[]'::jsonb, true, :uid, now(), now()"
            ") RETURNING id"
        ),
        {"pid": project_id, "uid": user_id},
    ).scalar_one()
    doc_id = conn.execute(
        text(
            "INSERT INTO knowledge_documents ("
            "project_id, knowledge_base_id, title, category, source_type, source_origin, source_ref, "
            "content, content_hash, current_version, index_status, parse_status, keyword_status, vector_status, "
            "parser_used, chunker_used, index_generation, embedding_fingerprint, vector_chunk_count, index_error, "
            "metadata_json, chunk_count, created_by, created_at, updated_at"
            ") VALUES ("
            ":pid, :kbid, '存量需求文档', 'requirement', 'markdown', 'manual', '', "
            "'# 登录模块\n存量文档正文内容', 'hash-legacy-doc-1', 1, 'indexed', 'parsed', 'indexed', 'indexed', "
            "'markdown', 'default', 2, 'fp-legacy-v1', 1, '', '{}'::jsonb, 1, :uid, now(), now()"
            ") RETURNING id"
        ),
        {"pid": project_id, "kbid": kb_id, "uid": user_id},
    ).scalar_one()
    ver_id = conn.execute(
        text(
            "INSERT INTO knowledge_document_versions ("
            "document_id, project_id, version_number, content_hash, content_snapshot, change_note, "
            "chunk_count, index_status, created_by, created_at"
            ") VALUES ("
            ":did, :pid, 1, 'hash-legacy-doc-1', '# 登录模块\n存量文档正文内容', '初始版本', 1, 'indexed', :uid, now()"
            ") RETURNING id"
        ),
        {"did": doc_id, "pid": project_id, "uid": user_id},
    ).scalar_one()
    chunk_id = conn.execute(
        text(
            "INSERT INTO knowledge_chunks ("
            "document_id, project_id, knowledge_base_id, version_number, index_generation, chunk_index, "
            "content, content_hash, section_path, chunk_type, token_count, doc_item_refs, search_tokens, "
            "embedding_model, embedding_fingerprint, is_active, metadata_json, created_at"
            ") VALUES ("
            ":did, :pid, :kbid, 1, 2, 0, '存量文档正文内容', 'hash-legacy-chunk-1', '登录模块', 'text', 12, "
            "'[]'::jsonb, '登录 模块 存量', 'text-emb-legacy', 'fp-legacy-v1', true, '{}'::jsonb, now()"
            ") RETURNING id"
        ),
        {"did": doc_id, "pid": project_id, "kbid": kb_id},
    ).scalar_one()
    return {
        "user_id": user_id,
        "project_id": project_id,
        "kb_id": kb_id,
        "doc_id": doc_id,
        "ver_id": ver_id,
        "chunk_id": chunk_id,
    }


def _assert_schema_objects(engine) -> None:
    """校验增量列、两张新表、唯一约束与关键索引是否完整创建。"""
    insp = inspect(engine)
    kb_cols = {c["name"]: c for c in insp.get_columns("knowledge_bases")}
    assert "summary_model_id" in kb_cols
    assert kb_cols["summary_model_id"]["nullable"] is True
    assert "summary_config_json" in kb_cols
    assert kb_cols["summary_config_json"]["nullable"] is False

    tables = set(insp.get_table_names())
    assert "knowledge_sections" in tables
    assert "knowledge_summaries" in tables

    sec_uqs = {u["name"] for u in insp.get_unique_constraints("knowledge_sections")}
    sec_idxs = {i["name"] for i in insp.get_indexes("knowledge_sections")}
    assert "uq_ksec_doc_ver_proj_key" in sec_uqs
    assert {"ix_ksec_doc_ver_active_ord", "ix_ksec_project_active"}.issubset(sec_idxs)

    sum_uqs = {u["name"] for u in insp.get_unique_constraints("knowledge_summaries")}
    sum_idxs = {i["name"] for i in insp.get_indexes("knowledge_summaries")}
    assert "uq_ksum_scope_rev" in sum_uqs
    assert {
        "ix_ksum_project_scope_current",
        "ix_ksum_project_kb_status",
        "ix_ksum_doc_ver_current",
    }.issubset(sum_idxs)


def _assert_legacy_orm_reads(db: Session, ids: dict[str, int]) -> None:
    """校验升级后四张存量 RAG 表 ORM 查询兼容且字段完整保留。"""
    kb = db.get(KnowledgeBase, ids["kb_id"])
    doc = db.get(KnowledgeDocument, ids["doc_id"])
    ver = db.get(KnowledgeDocumentVersion, ids["ver_id"])
    chunk = db.get(KnowledgeChunk, ids["chunk_id"])

    assert kb is not None and kb.summary_model_id is None and kb.summary_config_json == {}
    assert kb.active_index_generation == 2 and kb.active_embedding_fingerprint == "fp-legacy-v1"
    assert doc is not None and doc.title == "存量需求文档" and doc.content_hash == "hash-legacy-doc-1"
    assert ver is not None and ver.version_number == 1 and ver.content_hash == "hash-legacy-doc-1"
    assert chunk is not None and chunk.content == "存量文档正文内容" and chunk.is_active is True


def _assert_orm_compat_and_constraints(engine, ids: dict[str, int]) -> None:
    """校验存量四表 ORM 读取兼容，以及新表默认态与唯一约束生效。"""
    with Session(engine) as db:
        _assert_legacy_orm_reads(db, ids)
        sec = KnowledgeSection(
            project_id=ids["project_id"],
            knowledge_base_id=ids["kb_id"],
            document_id=ids["doc_id"],
            document_version=1,
            projection_revision="proj:v1",
            section_key="sec-0",
            title="登录模块",
            ordinal=0,
            depth=1,
            normalized_text="存量文档正文内容",
            blocks_json=[{"block_id": "b-0", "text": "存量文档正文内容", "start_offset": 0, "end_offset": 8}],
            content_hash="hash-sec-0",
            source_content_hash="hash-legacy-doc-1",
            parser_fingerprint="md-v1",
        )
        db.add(sec)
        db.flush()

        summary = KnowledgeSummary(
            project_id=ids["project_id"],
            knowledge_base_id=ids["kb_id"],
            scope_type="document",
            scope_key=f"doc:{ids['doc_id']}",
            document_id=ids["doc_id"],
            document_version=1,
            section_id=sec.id,
            projection_revision="proj:v1",
            revision_number=1,
            input_manifest_hash="manifest-1",
            created_by=ids["user_id"],
        )
        db.add(summary)
        db.commit()

        assert summary.generation_status == "not_generated"
        assert summary.review_status == "not_reviewed"
        assert summary.is_current is False
        assert summary.review_revision == 1

        # 验证唯一约束 uq_ksec_doc_ver_proj_key
        db.add(
            KnowledgeSection(
                project_id=ids["project_id"],
                knowledge_base_id=ids["kb_id"],
                document_id=ids["doc_id"],
                document_version=1,
                projection_revision="proj:v1",
                section_key="sec-0",
                title="重复章节键",
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # 验证唯一约束 uq_ksum_scope_rev
        db.add(
            KnowledgeSummary(
                project_id=ids["project_id"],
                knowledge_base_id=ids["kb_id"],
                scope_type="document",
                scope_key=f"doc:{ids['doc_id']}",
                revision_number=1,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_alembic_single_head_and_revision_length() -> None:
    """校验 Alembic 单一 head、revision 长度 <= 32 以及知识中心迁移链关系。"""
    errors = validate_alembic_revisions(VERSIONS_DIR, max_length=32)
    assert errors == [], f"Alembic 迁移静态校验失败: {errors}"

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    script = ScriptDirectory.from_config(cfg)

    heads = script.get_heads()
    assert heads == [HEAD_REVISION], f"期望单一 head={HEAD_REVISION}，实际为 {heads}"
    assert len(HEAD_REVISION) <= 32
    assert script.get_revision(HEAD_REVISION).down_revision == KC_V2_REVISION
    assert len(KC_V2_REVISION) <= 32

    kc_v2_script = script.get_revision(KC_V2_REVISION)
    assert kc_v2_script is not None
    assert kc_v2_script.down_revision == KC_REVISION

    kc_script = script.get_revision(KC_REVISION)
    assert kc_script is not None
    assert kc_script.down_revision == BASE_REVISION


def test_knowledge_center_upgrade_compat_and_safe_downgrade() -> None:
    """在真实 PostgreSQL 库上验证从旧基线升级到知识中心 head 时存量四表零损伤，且降级再升级幂等。"""
    db_url = os.getenv("TEST_DATABASE_URL", DEFAULT_TEST_DB_URL)
    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))

        res = _run_alembic(["upgrade", BASE_REVISION], db_url)
        assert res.returncode == 0, f"升级至历史基线失败:\n{res.stdout}\n{res.stderr}"

        with engine.begin() as conn:
            ids = _seed_legacy_rag_rows(conn)

        res = _run_alembic(["upgrade", "head"], db_url)
        assert res.returncode == 0, f"从历史基线升级至 head 失败:\n{res.stdout}\n{res.stderr}"

        with engine.connect() as conn:
            current_ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert current_ver == HEAD_REVISION
        assert len(current_ver) <= 32

        _assert_schema_objects(engine)
        insp_v2 = inspect(engine)
        ksum_cols = {c["name"] for c in insp_v2.get_columns("knowledge_summaries")}
        assert "verification_status" in ksum_cols
        ksum_indexes = {idx["name"] for idx in insp_v2.get_indexes("knowledge_summaries")}
        assert "uq_ksum_one_current_per_scope" in ksum_indexes
        _assert_orm_compat_and_constraints(engine, ids)

        res = _run_alembic(["downgrade", "-1"], db_url)
        assert res.returncode == 0, res.stderr
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == KC_V2_REVISION
        _assert_schema_objects(engine)

        # 验证演练库降级 -1（V2 -> V1）及再降级 -1（V1 -> BASE）后存量四表仍完整保留
        res = _run_alembic(["downgrade", "-1"], db_url)
        assert res.returncode == 0, f"V2 downgrade -1 失败:\n{res.stdout}\n{res.stderr}"
        assert "verification_status" not in {c["name"] for c in inspect(engine).get_columns("knowledge_summaries")}

        res = _run_alembic(["downgrade", "-1"], db_url)
        assert res.returncode == 0, f"V1 downgrade -1 失败:\n{res.stdout}\n{res.stderr}"

        insp = inspect(engine)
        tables_after_down = set(insp.get_table_names())
        assert "knowledge_sections" not in tables_after_down
        assert "knowledge_summaries" not in tables_after_down
        kb_cols_after_down = {c["name"] for c in insp.get_columns("knowledge_bases")}
        assert "summary_model_id" not in kb_cols_after_down
        assert "summary_config_json" not in kb_cols_after_down

        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM knowledge_bases")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM knowledge_documents")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM knowledge_document_versions")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM knowledge_chunks")).scalar_one() == 1

        # 恢复至 head，确保后续测试会话状态一致
        res = _run_alembic(["upgrade", "head"], db_url)
        assert res.returncode == 0, f"重新升级至 head 失败:\n{res.stdout}\n{res.stderr}"
    finally:
        _run_alembic(["upgrade", "head"], db_url)
        engine.dispose()
