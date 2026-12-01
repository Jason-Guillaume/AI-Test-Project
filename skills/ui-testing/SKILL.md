---
name: ui-testing
version: "1.0.0"
description: 基于 Playwright 的受控结构化 Web UI 自动化定位与稳定等待策略。
tags: [web-ui, playwright]
---
# Web UI 自动化 Skill

1. 定位器优先使用 `data-testid`、ARIA `role`、`label` 与可见文本，避免脆弱的深层绝对 XPath。
2. 仅允许使用受控结构化动作集（navigate/click/fill/select/wait/assert_text/assert_visible）。
3. 所有登录态凭据必须引用加密 `web_auth_profiles`，严禁在步骤中硬编码明文密码。
