# AI-Test-Project 旧系统（`f1cc22d`）与 V2（`rebuild/v2`）量化对比报告

> 旧系统基准：远程 `origin/main` 提交 `f1cc22d3cc8191d736f6953553c258ca3fa989bc`；V2 基准：`rebuild/v2` 分支实测数据。

## 1. 核心工程指标对比

| 对比维度 | 旧系统 (`f1cc22d`) | V2 (`rebuild/v2`) | 变化幅度 |
| --- | --- | --- | --- |
| 后端核心代码 (`backend/app`) | 792 文件 / 115,811 LOC | **92 文件 / 15,106 LOC** | **代码量 -87.0%** |
| 前端手写代码 (`frontend/src` 不含生成类型) | 294 文件 / 61,244 LOC | **28 文件 / 3,835 LOC** | **代码量 -93.7%** |
| ORM 模型定义表数 | 302 | **53** | **-82.5%** |
| PostgreSQL 真实物理业务表数 | 210 (`testplatform_dev`) | **53** (`testplatform_v2`) | **-74.8%**（落在 40～60 预算） |
| ORM 与物理库表一致性 | 差 92 张幽灵/遗留表 | **100% 精确一致** | 彻底根治模型漂移 |
| Alembic 迁移脚本数 | 114（冲突与补丁堆积） | **3**（清晰阶段迁移） | **-97.4%** |
| OpenAPI 契约覆盖 | 分散、手工前端类型 | **117 路径 / 158 操作**（零警告，自动生成 `schema.d.ts`） | 前后端强契约同步 |
| 前端主入口打包体积 | ~1,958 kB（未全路由分包） | **357.18 kB（gzip 112.17 kB）** | **-81.8%** |
| Agent 框架与运行时 | LangGraph + 多套自研状态机/Supervisor/集群 | **唯一 Pydantic AI**（零 LangGraph，单 Runtime） | 架构彻底收敛 |
| 测试与执行体系 | 多套执行器与报告重叠 | **唯一 `execution` + 唯一 `reports` 协议** | 职责边界清晰 |

## 2. 特色业务规则继承核对

以下旧系统明确要求保留的特色业务规则已在 V2 中以更精简、可测试的方式完整重塑：

- ✅ ASR 评测（`jiwer` CER/WER）
- ✅ FunASR 参数调优实验管理
- ✅ 说话人评测（RTTM 精确 DER 计算）
- ✅ Jenkins、Dagu、云效流水线管理
- ✅ Jenkins MCP SSE 及数组返回兼容解析
- ✅ Git HTTP 仓库及分支管理（纯 HTTP Smart Protocol）
- ✅ 飞书缺陷匿名分享
- ✅ 缺陷外部评审与解决状态回写
- ✅ 接口 Excel、OpenAPI、curl 导入
- ✅ 授权范围校验下的安全测试
- ✅ 测试数据工厂（GeniusQA 7 工具模块 XXE 加固 + Faker）
