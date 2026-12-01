---
name: api-testing
version: "1.0.0"
description: 接口契约分析、边界值设计与自动化断言编写方法论。
tags: [api, contract, assertion]
---
# API 测试方法论 Skill

1. 先通过 `get_api_definition` 获取目标接口的最新契约，不得凭记忆猜测字段。
2. 覆盖正常路径、缺失必填字段、类型错误、边界值、越权访问与幂等性校验。
3. 断言必须包含 HTTP 状态码、关键业务字段 JSONPath 与响应结构校验。
4. 写操作（POST/PUT/DELETE）严禁设置自动重试，避免产生副作用重复数据。
