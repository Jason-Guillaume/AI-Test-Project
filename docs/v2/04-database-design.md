# 04 - V2 数据库设计、ER 图与数据字典

> 数据库隔离原则：V2 使用全新独立 PostgreSQL 数据库（`testplatform_v2` / `testplatform_v2_test`）及全新 Alembic 基线 `0001_v2_baseline`，绝不继承旧项目 114 个迁移脚本或触碰旧库 `testplatform_dev`。

## 1. P1 核心实体关系图（ER 图）

```mermaid
erDiagram
    users ||--o{ revoked_tokens : "吊销JWT"
    users ||--o{ api_tokens : "拥有令牌"
    users ||--o{ organization_members : "加入组织"
    users ||--o{ project_members : "加入项目"
    users ||--o{ audit_logs : "操作审计"
    organizations ||--o{ organization_members : "包含成员"
    organizations ||--o{ projects : "包含项目"
    projects ||--o{ project_members : "包含成员"
    projects ||--o{ environments : "配置环境"
    projects ||--o{ credentials : "加密凭据"
    projects ||--o{ authorized_targets : "授权目标"

    users {
        int id PK
        varchar username UK
        varchar email UK
        varchar full_name
        varchar password_hash
        bool is_active
        bool is_admin
        int token_version
        int failed_login_attempts
        timestamptz locked_until
        timestamptz last_login_at
        timestamptz created_at
    }

    revoked_tokens {
        int id PK
        varchar jti UK
        int user_id FK
        timestamptz expires_at
        timestamptz revoked_at
    }

    organizations {
        int id PK
        varchar name
        varchar slug UK
        text description
        int created_by FK
        timestamptz deleted_at
        timestamptz created_at
    }

    organization_members {
        int id PK
        int organization_id FK
        int user_id FK
        varchar role
        timestamptz created_at
    }

    projects {
        int id PK
        int organization_id FK
        varchar name
        varchar key
        text description
        int created_by FK
        timestamptz archived_at
        timestamptz deleted_at
        timestamptz created_at
    }

    project_members {
        int id PK
        int project_id FK
        int user_id FK
        varchar role
        timestamptz created_at
    }

    environments {
        int id PK
        int project_id FK
        varchar name
        varchar base_url
        jsonb headers
        jsonb variables
        bool is_default
        bool is_production
    }

    credentials {
        int id PK
        int project_id FK
        varchar name
        varchar kind
        text encrypted_value
        varchar masked_value
        text description
    }

    authorized_targets {
        int id PK
        int project_id FK
        varchar scheme
        varchar host
        int port
        bool allow_active_scan
        varchar note
    }

    api_tokens {
        int id PK
        int user_id FK
        varchar name
        varchar token_prefix
        varchar token_hash UK
        timestamptz expires_at
        timestamptz revoked_at
    }

    audit_logs {
        int id PK
        int actor_user_id FK
        varchar actor_username
        int organization_id
        int project_id
        varchar action
        varchar resource_type
        varchar resource_id
        varchar summary
        jsonb detail
        varchar request_id
        timestamptz created_at
    }
```

---

## 2. P1 数据字典（11 张自有业务表，PostgreSQL 实测一致）

| 表名 | 业务用途 | 关键约束与索引 | 数据生命周期 |
| --- | --- | --- | --- |
| `users` | 平台用户账号、bcrypt 哈希、启停与锁定状态 | `UNIQUE(username)`, `UNIQUE(email)` | 永久保留，停用通过 `is_active=false` + 递增 `token_version` |
| `revoked_tokens` | 退出登录吊销的 JWT `jti` 黑名单 | `UNIQUE(jti)`, `FK(user_id->users.id CASCADE)`, `INDEX(expires_at)` | 超过 `expires_at` 后可定时清理 |
| `organizations` | 一级多租户隔离边界 | `UNIQUE(slug)`, `INDEX(deleted_at)` | 软删除（`deleted_at`），保留审计关联 |
| `organization_members` | 组织成员与角色（`owner`/`admin`/`member`） | `UNIQUE(organization_id, user_id)`, 双外键 `CASCADE` | 随成员移出物理删除并记录审计 |
| `projects` | 组织下的业务测试项目空间 | `UNIQUE(organization_id, key)`, `FK(organization_id CASCADE)` | 支持归档/恢复（`archived_at`）与软删除（`deleted_at`） |
| `project_members` | 项目级 RBAC（`owner`/`tester`/`viewer`） | `UNIQUE(project_id, user_id)`, 双外键 `CASCADE` | 物理删除并记录审计；要求用户先属同一组织 |
| `environments` | 项目测试环境（Base URL、Headers、变量、生产标记） | `UNIQUE(project_id, name)`, `JSONB(headers, variables)` | 禁止直接删除 `is_default=true` 环境；`is_production=true` 禁止破坏性操作 |
| `credentials` | 项目敏感凭据（Fernet 加密落库） | `UNIQUE(project_id, name)`, `encrypted_value` 密文 + `masked_value` 脱敏 | 物理删除并记录审计；严禁返回明文 |
| `authorized_targets` | 项目允许访问/扫描的外部目标白名单 | `UNIQUE(project_id, scheme, host, port)` | 物理删除并记录审计；控制出站测试与主动安全扫描范围 |
| `api_tokens` | 个人/CI 访问令牌（仅存 SHA-256 哈希） | `UNIQUE(token_hash)`, `FK(user_id CASCADE)` | 支持过期与吊销（`revoked_at`） |
| `audit_logs` | 全平台关键写操作与认证轨迹 | `INDEX(organization_id, created_at)`, `INDEX(action)`, `INDEX(created_at)` | 只追加不修改，按组织隔离检索 |

## 3. 全平台表数量预算控制

- **P1 实测表数**：`11` 张业务表（不含 `alembic_version`）。
- **P2–P5 规划总表数**：`51` 张（严格落在 40～60 张规划预算区间内，相比旧系统 210 张真实表缩减 ~75%）。
