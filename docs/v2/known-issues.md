# AI-Test-Project V2 已知问题与待真实环境验证项

本清单遵循“零隐瞒、零伪造”原则，如实记录当前 `rebuild/v2` 分支中尚未在真实外部生产环境中实测的集成项及已知限制：

## 1. 未验证的外部服务与商用凭据集成

以下模块在 V2 中已完成标准协议适配、数据持久化、错误透传及本地可控桩（Mock HTTP/SSE Server）验证，但因本地开发/测试环境无真实商业凭据或外部物理集群，**上线前需在目标内网/测试环境中完成真实联调**：

1. **商用大模型 API**：真实 OpenAI / Anthropic / 国内大模型供应商 API Key 下的长对话、Tool Calling 稳定性与账单成本核算。
2. **外部 ASR / FunASR / Step ASR 集群**：真实语音识别服务端点连通性与大规模音频批处理延迟。
3. **外部 CI / 协同服务实例**：真实生产 Jenkins、Dagu、云效、飞书 Webhook 机器人与企业内网 Git 仓库认证联调。
4. **外部专业安全与 Mock 引擎**：独立部署的 OWASP ZAP 守护进程、WireMock 独立容器、Langfuse 服务端上报以及 Promptfoo CLI。

## 2. 已知技术限制与运维注意事项

1. **Docker 容器内 Playwright Chromium 浏览器镜像体积**：为保持 `atp-v2-backend` 基础镜像精简快速构建，默认 `backend/Dockerfile` 仅安装 Python `playwright` SDK 而未预装数百 MB 的 Chromium 系统依赖；如需在容器内直接运行 Web UI 自动化，请按部署指南执行 `playwright install chromium --with-deps` 或定制专用 Runner 镜像。
2. **说话人评测引擎选择**：因 `pyannote.metrics` 在 Python 3.14 环境下存在依赖兼容问题，V2 采用无外部重依赖的确定性 10ms 网格非重叠 RTTM DER 计算实现，结果可复现且已通过自动化测试。
3. **旧库到 V2 数据迁移（ETL）**：[etl_legacy_to_v2.py](file:///Users/a1/Desktop/ai-test-project/backend/scripts/etl_legacy_to_v2.py) 已实现独立只读旧库、字段映射、SHA-256 核对、幂等与事务回滚，并在代码层完成治理校验；在真正割接旧生产库 `testplatform_dev` 前，必须先运行 `--dry-run` 核对历史脏数据。
4. **前端单块体积提示**：虽然全路由已通过 `React.lazy` 将主入口从 1,958 kB 降至 357.18 kB，但 `Ant Design ProComponents` 的共享弹窗/表单层 chunk（`LightWrapper-*.js`，521.79 kB / gzip 158.26 kB）略高于 Vite 500 kB 默认提示阈值，仅在按需打开表单页时加载，不影响首屏加载速度。
5. **健康检查版本标识**：当前 `/healthz` 返回 `2.0.0-p1`（历史基线字符串），功能不影响，可在后续版本迭代中统一绑定发布版本号。
