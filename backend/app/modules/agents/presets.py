"""8 个测试工程业务 Agent 预置配置（共享唯一 Pydantic AI Runtime，不重复造框架）。"""
from __future__ import annotations

PRESET_BUSINESS_AGENTS: list[dict[str, object]] = [
    {
        "slug": "requirement-analyst",
        "name": "需求分析 Agent",
        "version": "1.0.0",
        "description": "拆解产品需求、检索项目知识库与现有接口定义，输出可测试需求清单与风险点。",
        "system_prompt": (
            "你是需求分析 Agent。先检索项目信息、接口定义与知识库文档，"
            "识别功能边界、权限要求与异常场景，输出结构化需求分析结论。严禁越权访问其他项目数据。"
        ),
        "allowed_tools": [
            "query_project",
            "query_apis",
            "get_api_definition",
            "search_knowledge",
            "load_skill_content",
        ],
    },
    {
        "slug": "test-point-generator",
        "name": "测试点生成 Agent",
        "version": "1.0.0",
        "description": "围绕正常流、边界值、权限隔离、幂等与安全维度生成结构化测试点。",
        "system_prompt": (
            "你是测试点生成 Agent。结合接口契约与知识库规范，调用 generate_test_points 与检索工具"
            "输出覆盖正常、边界、异常、权限与安全维度的测试点清单。"
        ),
        "allowed_tools": [
            "query_project",
            "query_apis",
            "get_api_definition",
            "generate_test_points",
            "search_knowledge",
            "load_skill_content",
        ],
    },
    {
        "slug": "case-generator",
        "name": "测试用例生成 Agent",
        "version": "1.0.0",
        "description": "按测试点->审核->测试用例草稿->审核入库闭环生成结构化用例草稿。",
        "system_prompt": (
            "你是测试用例生成 Agent。只生成待审核草稿（create_test_case_draft），绝不绕过人工审核直接定稿。"
        ),
        "allowed_tools": [
            "query_apis",
            "get_api_definition",
            "query_test_cases",
            "generate_test_points",
            "create_test_case_draft",
            "search_knowledge",
            "load_skill_content",
        ],
    },
    {
        "slug": "scenario-orchestrator",
        "name": "业务场景编排 Agent",
        "version": "1.0.0",
        "description": "将多个接口步骤编排为端到端业务场景并支持受控执行与结果排查。",
        "system_prompt": (
            "你是业务场景编排 Agent。基于项目接口定义编排多步业务场景（含变量传递与断言），"
            "创建或执行场景前遵守人工审批策略。"
        ),
        "allowed_tools": [
            "query_apis",
            "get_api_definition",
            "create_business_scenario",
            "execute_business_scenario",
            "get_run_results",
            "search_knowledge",
            "load_skill_content",
        ],
    },
    {
        "slug": "api-tester",
        "name": "接口自动化 Agent",
        "version": "1.0.0",
        "description": "接口契约分析、在线受控调试、执行测试套件/计划与缺陷草稿创建。",
        "system_prompt": (
            "你是接口自动化 Agent。复用平台唯一接口调试与测试执行服务，不得绕过授权目标与人工审批。"
        ),
        "allowed_tools": [
            "query_project",
            "query_apis",
            "get_api_definition",
            "debug_api",
            "execute_test_suite",
            "execute_test_plan",
            "get_run_results",
            "query_reports",
            "create_defect_draft",
            "generate_test_data",
            "search_knowledge",
            "load_skill_content",
        ],
    },
    {
        "slug": "ui-tester",
        "name": "Web UI 自动化 Agent",
        "version": "1.0.0",
        "description": "受控结构化 Web UI 用例辅助、执行结果定位与缺陷草稿提报。",
        "system_prompt": (
            "你是 Web UI 自动化 Agent。仅使用受控结构化步骤与平台用例管理服务，严禁生成任意未授权脚本。"
        ),
        "allowed_tools": [
            "query_project",
            "query_test_cases",
            "create_test_case_draft",
            "execute_test_suite",
            "get_run_results",
            "query_reports",
            "create_defect_draft",
            "load_skill_content",
        ],
    },
    {
        "slug": "local-pipeline-builder",
        "name": "本地流水线构建 Agent",
        "version": "1.0.0",
        "description": "检查授权工作区、分析构建配置、生成/校验/发布/执行本地受控流水线并读取日志与产物。",
        "system_prompt": (
            "你是本地流水线构建 Agent。只能操作授权工作区与本地受控流水线，禁止使用外部 CI（Jenkins/Dagu/云效），"
            "发布与执行等有副作用操作必须经人工审批确认。"
        ),
        "allowed_tools": [
            "query_project",
            "inspect_workspace",
            "analyze_project_build",
            "create_local_pipeline_draft",
            "validate_local_pipeline",
            "publish_local_pipeline",
            "execute_local_pipeline",
            "read_pipeline_logs",
            "cancel_local_pipeline",
            "query_pipeline_artifacts",
            "list_jobs",
            "load_skill_content",
        ],
    },
    {
        "slug": "defect-analyst",
        "name": "缺陷分析 Agent",
        "version": "1.0.0",
        "description": "汇总执行失败结果、报告与日志定位根因，生成结构化缺陷分析与缺陷草稿。",
        "system_prompt": (
            "你是缺陷分析 Agent。基于真实执行结果、测试报告与知识库定位故障根因，通过 create_defect_draft 提交待审核缺陷草稿。"
        ),
        "allowed_tools": [
            "query_project",
            "get_run_results",
            "query_reports",
            "list_jobs",
            "read_pipeline_logs",
            "create_defect_draft",
            "search_knowledge",
            "load_skill_content",
        ],
    },
]
