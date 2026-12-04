# RAG 生态集成与检索就绪发布裁决（Release Decision）

> **基线提交**：`rebuild/v2 @ 766f9b0ab20027948b38281e24a513da58ce029a`  
> **交付分支**：`feature/rag-ecosystem-integration`（未合并 `main`）  
> **裁决结论**：**`LOCAL READY / EXTERNAL VALIDATION PENDING`**（未达 `RELEASE READY`，生产发布保持暂缓直至外部实测门禁全部通过）

---

## 1. 发布门禁裁决矩阵

| 强制发布门禁 | 状态 | 裁决依据 |
| --- | --- | --- |
| 模型类型隔离、协议适配与真实探针代码 | `PASS` | 支持 OpenAI-Compatible 与 TEI 原生协议；校验维度/有限值/下标/SSRF/权限；未配置显式降级 |
| 解析、Docling HybridChunker 适配与 Token 硬上限 | `PASS` | Docling Serve v1 合约与不可达回退均已实测；含前缀 Token 上限零截断；OpenAPI/XLSX 契约完好 |
| 安全代际重建与持久化 RQ 队列 | `PASS` | 注册 `knowledge_index`/`knowledge_rebuild`；影响预览+显式确认；失败自动回滚保旧索引在线 |
| 混合检索正确性与异构指纹隔离 | `PASS` | 指纹+代际+维度强过滤、多库分组单次向量化、RRF 与重排尺度分离、分阶段耗时与降级可观测 |
| 前端可用性、亮暗双主题与 OpenAPI 强类型 | `PASS` | Playwright 10 张亮/暗双主题截图实证；`POST /search` 全诊断接入；`viewer`/`tester` 权限区分 |
| Agent 策略集成与 Langfuse 脱敏 | `PASS` | 遵循 KB 配置与 Token 预算装配；Worker 事件暴露检索诊断；Langfuse 默认脱敏禁止外发正文/密钥 |
| 本地工程质量门禁（Alembic / Lint / 全仓 pytest） | `PASS` | 见 `test-results.md` 实测输出（含 CI/Allure/飞书既有测试无回归） |
| **外部真实 Embedding / Rerank 服务端冒烟** | **`BLOCKED`** | 本地无生产/预发供应商 API Key，禁止以本地测试桩替代线上实测 |
| **外部 Docling Serve 实例兼容实测** | **`BLOCKED`** | 本地未部署独立 Docling Serve 容器，仅完成 HTTP 协议合约与回退验证 |
| **真实生产模型 36 条中文领域检索质量复测** | **`BLOCKED`** | 需在服务器接入真实 `BAAI/bge-m3` / `BAAI/bge-reranker-v2-m3` 后重跑基准并评估收益与成本 |
| **服务器部署备份、小库灰度与受控全量重建验收** | **`NOT TESTED`** | 需运维/负责人按 `server-acceptance.md` 在目标环境执行并签字 |

---

## 2. 放行至 `RELEASE READY` 的前置条件

仅当以下四项在目标服务器完成实测并补录真实证据后，方可由负责人将裁决更新为 **`RELEASE READY`**：
1. 按 [server-acceptance.md](./server-acceptance.md) 完成目标库 `pg_dump` 备份与 `alembic upgrade head`；
2. 配置已批准的外部 Embedding / Rerank（及可选 Docling Serve）端点与加密凭据，通过真实探针并核对供应商侧 `request_id`；
3. 完成小库灰度重建（向量覆盖率 100%）与真实中文查询检索、重排、引用与资源水位核验；
4. 用真实外部模型重跑 36 条检索质量基准，确认 Recall@5、MRR@5、延迟与成本满足业务预期。
