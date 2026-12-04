# 全平台交互一致性、状态规范与无障碍标准（U6）

## 1. 统一四态与错误反馈规范
- **加载态**：列表/树/抽屉均展示明确加载指示（`Table loading`、`LoadingState`），不出现白屏或静态假空态。
- **空态**：使用统一 `EmptyState` 组件，区分“暂无数据”与“筛选无结果”（提供明确引导按钮或重置筛选项）。
- **错误态**：调用 `ErrorState` 与 `getErrorMessage` 提取后端中文错误码/提示，提供「重试」按钮；HTTP 400/403/409/413/500 均给出可操作恢复路径，禁止静默失败。
- **防重复提交**：所有写操作按钮绑定 mutation `isPending` / 本地提交锁，模态框使用 `confirmLoading`。

## 2. 服务端分页、排序与批量选择规范
- **统一服务端分页**：所有核心资产列表（用例、接口、缺陷、报告、回收站、执行记录、用户/组织/项目）均取消 50/100 条硬上限，默认 `page_size=20` 并支持切换每页条数与服务端排序（后端固定附加 `id desc` 决胜键保证翻页稳定性）。
- **跨页选择与范围隔离**：启用 `preserveSelectedRowKeys: true` 并在工具栏显示「已选 N 项」与「清空选择」；切换项目、刷新目录或批量删除后自动清空勾选状态，防止跨项目误操作。
- **远端资源选择**：下拉选择可能超过 100 条的资源（如场景绑定接口、组织添加成员）统一采用 `RemoteResourceSelect`（300ms 防抖搜索 + 列表底部「加载更多」）。

## 3. 未保存草稿与并发冲突保护
- **脏数据拦截**：用例详情抽屉、业务场景画布切换、自动化脚本多标签关闭均在存在未保存变更时弹出中文确认框，防止误丢草稿。
- **乐观锁冲突恢复**：测试用例与业务场景编辑均携带 `expected_version`；发生 409 冲突时保留用户当前输入草稿并展示冲突横幅与「加载最新版本」操作按钮。
- **不阻塞调试**：接口工作台区分「已同步」与「未保存草稿」，修改 Query/Headers/Body 可直接发送实时覆盖调试；修改 Method/Path/Auth 时主按钮自动切换为「保存并发送」，避免阻塞或静默发送旧定义。

## 4. 破坏性操作与安全脱敏规范
- **二次确认**：删除、归档、撤销分享、清空 Mock 日志均要求 `Popconfirm` 或 `Modal.confirm`。
- **默认脱敏**：复制 cURL 默认将 `Authorization`/`Cookie`/`X-Api-Key`/`Token`/`Secret` 掩码为 `***REDACTED***`；凭据创建后服务端加密存储，前端不回显明文。
- **无障碍与表单规范**：
  - 所有弹窗统一使用 AntD 5 `destroyOnHidden`（全仓零 `destroyOnClose`）。
  - 嵌套弹窗内表单必须指定唯一 `Form name` 前缀（如 `quick_credential_form`），避免重复 DOM `id`。
  - 测试步骤排序组件 `SortableStepsEditor` 同时支持指针拖拽（`PointerSensor`）与键盘排序（`KeyboardSensor` + `tabIndex={0}` + 中文 `aria-label`）。
  - 严格使用设计 Token（`var(--atp-surface)`、`var(--atp-border)`、`var(--atp-subtle)`、`var(--atp-muted)`），保障亮/暗双主题对比度一致。
