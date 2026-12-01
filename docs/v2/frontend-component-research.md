# 前端组件调研与采用记录

组件评估以 React 18、Ant Design 5、键盘操作、深浅色和按需加载为主要条件。只检查到官方文档或演示的项目按其证据记录，仓库目录和文档链接保留供复核。新增组件直接通过 npm 引入。页面布局、数据对接和业务状态由平台实现。

## 模板和设计体系

| 来源 | 审查范围 | 采用 |
| --- | --- | --- |
| Slash Admin | 源码目录中的应用结构及导航，MIT | 仪表盘信息层级参考。[源码](https://github.com/d3george/slash-admin/tree/main/src) |
| shadcn/ui | Sidebar 交互文档、可折叠与响应式示例、组件注册表，MIT | 中性背景与克制选中状态参考。[组件文档](https://ui.shadcn.com/docs/components/base/sidebar) |
| Shadcn Admin | 布局组件目录与许可证，MIT | 管理导航、头部搜索的位置参考。[布局源码](https://github.com/satnaing/shadcn-admin/tree/main/src/components/layout) [许可证](https://github.com/satnaing/shadcn-admin/blob/main/LICENSE) |
| Colony | 仪表盘仓库、双色主题与 Ant Design 6 技术取舍，MIT | 参考双语字体度量和构建体积测量方式。[源码目录](https://github.com/ColorlibHQ/colony/tree/main/src) [双语文档](https://colony.colorlib.com/) |
| Tremor | 折线图示例、交互文档，开源组件采用 Apache-2.0 | 参考趋势图与指标的层级。[示例](https://www.tremor.so/docs/visualizations/line-chart) [开源仓库](https://github.com/tremorlabs/tremor) |

## 专业组件

| 组件 | 证据与决策 |
| --- | --- |
| Ant Design 5 / ProComponents | MIT。保留 Ant Design 的表格、表单、菜单和状态展示。原有 ProComponents 仍由项目锁定，双空间入口使用同一平台壳层。[主题配置](https://ant.design/docs/react/customize-theme) [ProLayout](https://procomponents.ant.design/components/layout) |
| Ant Design X 1.5.0 | MIT。采用 Bubble.List、消息扩展区与滚动。npm peer 声明为 React 18+、Ant Design ^5.20.3。1.5 进入锁文件以减少更高 1.x 版本的传递依赖。[Bubble](https://x.ant.design/components/bubble/) [版本记录](https://github.com/ant-design/x/blob/main/CHANGELOG.zh-CN.md) |
| React Flow | MIT。继续用于场景画布和流水线预览。当前安装版本通过 CSS 变量控制底色和控件。[主题演示](https://reactflow.dev/examples/styling/dark-mode) |
| Monaco Editor | MIT。读取集成文档并核对本地包的发布结构。编辑器及语言资源由应用部署，路由访问时才下载，附原始许可证与第三方声明。[集成文档](https://github.com/microsoft/monaco-editor/blob/main/docs/integrate-esm.md) |
| Lucide | ISC 及部分 Feather 图标 MIT。查阅 React 按需导入和尺寸接口。继续使用 Ant Design Icons。[React 指南](https://lucide.dev/guide/react) |
| ECharts | Apache-2.0。选用 `echarts/core`、折线、柱状、直角坐标系和 Canvas 渲染器。[按需导入手册](https://echarts.apache.org/handbook/en/basics/import/) |
| react-resizable-panels 2.1.9 | MIT。直接采用 PanelGroup、Panel 和 PanelResizeHandle。npm peer 声明覆盖 React 18，浏览器验证分隔条方向键操作。[固定版本源码](https://github.com/bvaughn/react-resizable-panels/tree/2.1.9/packages/react-resizable-panels/src) |
| xterm.js | MIT。终端 API 带输入、缓冲区和生命周期，现有只读分页日志保留轻量文本渲染。[终端 API](https://xtermjs.org/docs/api/terminal/classes/terminal/) |
| Tiptap | 开源核心 MIT。查看 React 扩展接入，目前沿用文本表单、Monaco 和 Markdown。[React 文档](https://tiptap.dev/docs/editor/getting-started/install/react) |
| Storybook | MIT。参考视觉测试工作流，验收用现有 Playwright 真路由和真实 API。[视觉测试文档](https://storybook.js.org/docs/writing-tests/visual-testing) |

## 业务交互参考

| 参考 | 用于本项目的交互 |
| --- | --- |
| Linear | 资产和缺陷的列表密度、状态与抽屉优先级。[问题详情](https://linear.app/docs/issue-details) |
| Bruno | 目录、请求配置和响应区域分开组织。[请求文档](https://docs.usebruno.com/get-started/bruno-basics/create-a-request) |
| Dify | 场景节点、参数配置、知识库文档和索引反馈。[节点说明](https://docs.dify.ai/en/use-dify/nodes/overview) |
| VS Code | 文件树、编辑区与运行输出的职责。项目的在线文件工作区目前保留明确的能力状态。[界面说明](https://code.visualstudio.com/docs/getstarted/userinterface) |
| ARTEX | 仅参考资源管理信息结构。许可信息沿用仓库台账，未取得上游可验证的在线演示与源码版本。 |
| Langfuse | 任务详情、工具状态与追踪标识的信息层级。[追踪概览](https://langfuse.com/docs/observability/overview) |

本轮复用了项目现有组件和依赖。模板及参考产品均无源码移植。Slash Admin 演示地址未返回页面，Shadcn Admin 和 Monaco 演示只返回客户端入口。上述三项的观察来自源码目录、依赖或文档。未构建所有模板的本地演示，也未完成全部页面的逐项许可证审计。
