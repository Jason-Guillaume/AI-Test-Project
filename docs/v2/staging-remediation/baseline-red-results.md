# 基线 RED 复现记录（`bd32b80` / 代码基线 `ef24004`）

- **测试日期**：2026-12-16（UTC `2026-12-16T03:03Z` ~ `03:05Z`）
- **基线工作树**：独立 worktree `/Users/a1/Desktop/ai-test-project-fix-d01-d02`，checkout `bd32b80`（未应用任何修复）

---

## 1. D01 基线 RED 复现（LD-D01-01）

### 执行命令
```sh
cd /Users/a1/Desktop/ai-test-project-fix-d01-d02/backend && \
/Users/a1/Desktop/ai-test-project/backend/.venv/bin/python -c '
import traceback
from app.core.database import Base
from app.workers.rq_worker import register_all_handlers

handlers = register_all_handlers()
tables = sorted(Base.metadata.tables.keys())
print("REGISTERED_HANDLERS:", handlers)
print("METADATA_TABLE_COUNT:", len(tables))
print("HAS_MODEL_CONFIGS:", "model_configs" in Base.metadata.tables)
print("HAS_KNOWLEDGE_SUMMARIES:", "knowledge_summaries" in Base.metadata.tables)
ks = Base.metadata.tables.get("knowledge_summaries")
if ks is not None:
    print("KS_FKS:", [fk.target_fullname for fk in ks.foreign_keys])
try:
    _ = Base.metadata.sorted_tables
    print("SORTED_TABLES: OK")
except Exception as e:
    print("SORTED_TABLES_ERROR:", type(e).__name__, str(e))
    traceback.print_exc()
'
```

### 实测输出（RED 确认）
- `REGISTERED_HANDLERS`: `['case_run', 'knowledge_index', 'knowledge_rebuild', 'knowledge_summary', 'pipeline', 'web']`
- `METADATA_TABLE_COUNT`: **`66`**（对照：API `app.main` 为 `102`，Alembic 为 `102`，Scheduler 为 `100`）
- `HAS_MODEL_CONFIGS`: **`False`**
- `HAS_KNOWLEDGE_SUMMARIES`: `True`
- `KS_FKS`: 含 `model_configs.id`、`jobs.id`、`knowledge_bases.id`、`knowledge_documents.id`、`knowledge_sections.id`、`projects.id`、`users.id`
- `SORTED_TABLES_ERROR`:
  ```text
  sqlalchemy.exc.NoReferencedTableError: Foreign key associated with column 'knowledge_bases.active_embedding_model_id' could not find table 'model_configs' with which to generate a foreign key to target column 'id'
  ```

---

## 2. D02 基线状态核查与环境限制记录（LD-D02-01）

### 执行命令
```sh
docker compose -p atp-d02-red -f deploy/compose.production.yml up -d --wait redis
CID=$(docker compose -p atp-d02-red -f deploy/compose.production.yml ps -q redis)
docker inspect -f 'Image={{.Config.Image}} ImageID={{.Image}} User={{.Config.User}} RestartCount={{.RestartCount}} Mounts={{range .Mounts}}{{.Name}}:{{.Destination}} {{end}}' "$CID"
docker exec "$CID" sh -c 'id; ls -ld /tmp; ls -la /tmp/redis.conf; ps -ef; sysctl fs.protected_regular'
docker stop "$CID" && docker start "$CID"
```

### 实测输出与环境限制
- **Container ID**：`7fcd3d4d3ba8a591b238ec38cf29415f12932cc67aba40279706f3e9b864a155`
- **Image**：`redis:7.4.2-alpine`（`sha256:02419de7eddf55aa5bcf49efb74e88fa8d931b4d77c07eff8a6b2144472b6952`）
- **Volume**：`atp-d02-red_atp_v2_redisdata:/data`
- **重启前容器内状态**：
  - `Config.User`: 空（容器初始以 `uid=0(root)` 执行 shell）
  - `/tmp`: `drwxrwxrwt 1 root root 4096 /tmp`（world-writable sticky 目录）
  - `/tmp/redis.conf`: `-rw------- 1 redis redis 46 /tmp/redis.conf`（与服务端证据完全一致）
  - `PID 1`: `redis` 运行 `redis-server *:6379`
- **本地环境差异（明确标记限制）**：
  - 本地 macOS Docker Desktop Linux VM 中 `fs.protected_regular = 0`，因此同容器 `stop/start` 未触发内核 `EACCES` 拒绝（退出码 0）。
  - 生产/Staging Linux 宿主机内核默认 `fs.protected_regular = 2`（>= 1），在相同目录与文件属主条件下（`/tmp` `1777 root:root` + `/tmp/redis.conf` `0600 redis:redis`），内核必然拒绝 `root` 通过 `O_CREAT` 重写该文件，导致 `sh: can't create /tmp/redis.conf: Permission denied`。
  - 本报告不以本地 `fs.protected_regular=0` 环境宣称服务器已通过，D02 最终需由服务器验收 Agent 在真实 Linux Staging 环境复核同容器重启。
