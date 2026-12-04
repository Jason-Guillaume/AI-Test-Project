# 浏览器、视口、主题与非回归兼容性矩阵（U6 / U7）

> 诚实声明：以下仅记录本次在本地隔离环境中实际执行并验证的环境与结果；未在本机安装的浏览器引擎如实标注为 `NOT TESTED`，不做推断性通过声明。

---

## 1. 浏览器引擎兼容性

| 浏览器引擎 | 本地环境状态 | 执行套件 | 结果 | 备注 |
| --- | --- | --- | --- | --- |
| **Chromium（Playwright `chromium-1255`）** | 已安装并实测 | `platform-usability.spec.ts` + `p1-smoke.spec.ts`（5/5 用例） | **PASS** | 真实 PostgreSQL 隔离库 + 真实文件下载/上传往返，零 `pageerror` |
| **Firefox（Playwright）** | 本机缓存未安装 | — | **NOT TESTED** | 需在服务器或 CI 补充安装 `playwright install firefox` 后验收 |
| **WebKit / Safari（Playwright）** | 本机缓存未安装 | — | **NOT TESTED** | 需在服务器或 macOS 验收机补充安装 `playwright install webkit` 后验收 |

---

## 2. 桌面视口响应式兼容性（Chromium 实测）

| 视口尺寸 | 验证页面 | 布局与溢出检查 | JS 控制台错误 | 结果 |
| --- | --- | --- | --- | --- |
| `1024 × 768` | 测试资产、接口测试、管理概览 | 主壳体、工具栏 `Space wrap` 自动换行、无崩溃 | 0 | **PASS** |
| `1280 × 800` | 测试资产、接口测试、场景编排、缺陷管理 | 面板左右分栏与表格横向滚动正常 | 0 | **PASS** |
| `1440 × 900` | 全量 UX-01 ~ UX-10 流程与截图 | 主工作区黄金视口，表单/向导/抽屉无截断 | 0 | **PASS** |
| `1920 × 1080` | 测试资产与工作台 | 宽屏布局拉伸稳定、无错位 | 0 | **PASS** |

---

## 3. 主题与核心交互兼容性

| 维度 | 实测内容 | 证据 | 结果 |
| --- | --- | --- | --- |
| **浅色主题（Light）** | 管理概览、接口调试台、导入向导、用例树与导出、场景画布、缺陷审核 | `screenshots/after-*.png`（7 张浅色截图） | **PASS** |
| **暗黑主题（Dark）** | 顶栏一键切换暗黑模式后访问接口可视化调试台 | `screenshots/after-dark-mode-api-workbench.png` | **PASS** |
| **键盘可访问性** | `SortableStepsEditor` 增加 `KeyboardSensor` + `aria-label`；嵌套表单唯一 `id` | `SortableStepsEditor.tsx`、`QuickCredentialModal.tsx` | **PASS** |
| **剪贴板降级** | `copyTextWithFallback` 兼容非 HTTPS/受限剪贴板环境 | `fileDownload.ts` + cURL / 分享链接复用 | **PASS** |

---

## 4. 非回归核心模块验证

| 模块 | 验证路径 | 结果 |
| --- | --- | --- |
| **本地流水线 & 凭据绑定** | `/workspace/pipelines` 登记仓库弹窗内新建加密凭据并回填选中 | **PASS** |
| **测试报告与 Allure** | `/workspace/reports` 页面渲染与服务端分页 + 后端全量 pytest | **PASS** |
| **知识库与 RAG 配置** | `/workspace/knowledge` 拖拽上传组件渲染 + 后端全量 RAG pytest | **PASS** |
| **SuperAgent 协作工作台** | `/workspace/ai/new`、`/workspace/ai/workbench` 页面加载零异常 + 后端全量 Agent pytest | **PASS** |
