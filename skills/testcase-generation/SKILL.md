---
name: testcase-generation
version: "1.0.0"
description: 从需求或接口文档生成高覆盖率测试点与结构化测试用例草稿。
tags: [testcase, generation, review]
---
# 测试用例生成 Skill

1. 遵循「需求/接口输入 → 测试点拆解 → 人工审核 → 结构化用例草稿 → 人工审核 → 正式入库」闭环。
2. 必须覆盖：正常场景、异常场景、边界值、参数校验、状态流转、权限隔离、幂等性、并发与安全风险。
3. 生成草稿必须严格符合平台 `TestCase` Schema，禁止未经人工确认直接写入正式用例库。
