# 技能: prd-arch-diff
- 挂载点: S3
- 触发条件: 总是（S3 逻辑单元提交完成后、写入 `impl-log.md` 并离开 S3 进入 S4 前；返修重进 S3 时递增版本号）
- 作用: 在 S3 实现收口时产出 100% 确定性文件覆盖的离线动态架构 Diff 演变图，供 S4 审查及人工在 GitLab 核对
---

## 核心原则

1. **绝不让模型手写 HTML / CSS / SVG 坐标**：模型只输出 ~80–120 行紧凑 `work/<id>/arch-diff.json`（约 1,200–2,000 output tokens），由固定 Python 渲染器自动排布并产出 100% 离线零依赖单文件 HTML。
2. **100% 确定性文件覆盖对账**：所有 `git diff` 改动文件必须归属到图上某个节点的 `files[]` 或 `muted_files[]`（样板折叠桶），渲染时开启 `--strict-coverage` 防漏画文件。
3. **产物隔离**：所有 JSON / HTML / MR 摘要均输出到 `work/<id>/`，**严禁提交到任何目标业务仓库**。

## S3 收口执行三步

### 第 1 步：确定性提取 diff 摘要（自动推导 GitLab 对比链接）

```powershell
python tools/prd_arch_diff/extract_diff_summary.py `
  --repo backend-app=D:\path\to\repo::BASE_SHA..HEAD_SHA `
  -o work/<id>/diff-summary.json
```

- **免手填 `--mr-url`**：脚本自动读取 `git remote get-url origin` 生成 `/compare/<base>...<head>#<sha1>` 链接（兼容旧版与新版 GitLab）；若已建 MR，追加 `--mr-url NAME=<MR_URL>` 即可切到 MR Diff 锚点。
- **返修重进 S3**：先将旧文件保留或传入 `--prev-summary work/<id>/diff-summary.prev.json`（或 `--prev-ref NAME=PREV_SHA`），脚本会自动为本轮新增/修改的文件打上 `in_latest_rework: true`。
- **多仓需求**：重复传多个 `--repo` 即可；SQL 文件会自动提取表/视图名与列增删 `sql_columns`。

### 第 2 步：对照 PRD 与 `diff-summary.json` 生成/更新 `work/<id>/arch-diff.json`

控制节点总数在 **6–14 个**（大改动按模块归并，不要按单文件平铺）：

- `layout` 与 `animation_mode`：
  - 业务服务分层调用：`"layout": "layered"`，默认 `"animation_mode": "standard"`（改前 → 移除 → 改既有 → 新增 → 改后）。
  - 数据链路 / 数仓迁移（如 `GAQL → Kafka → Flink → Doris`）：`"layout": "pipeline"` + `layer_headers` + `"animation_mode": "migration"`（旧链路 → 1.双写并轨 → 2.切读下线 → 稳态）。
  - 纯数仓分层建模（`ODS → DWD/DIM → DWS → VIEW/ADS`）：`"layout": "pipeline"` + `layer_headers` + `"animation_mode": "lineage"`（旧模型 → 1.表与DDL变更 → 2.口径与血缘波及 → 新稳态），节点可配 `contract`（主键/分区/幂等契约）与 `schema_delta[]`（`{op: "+"|"-"|"~", col, note}`）。
- `nodes[].state`：`untouched`（未动锚定）、`guard`（红线隔离零改动）、`removed`（删除/下线）、`modified`（改既有）、`ddl`（表结构 DDL）、`added`（新增）。
- `edges[].risk`：最多标 **1–3 条**真正需要人脑拍板的琥珀风险边，配 ≤12 字短 `label`。
- `prd_items[]`：每条核心 PRD 验收面对应顶部胶囊，带 `status`（`pass` / `warn` / `gap`）、`requirement`、`actual`、`verify`，推荐同时声明 `nodes[]`（或在节点上写 `prds[]`）精确绑定高亮节点；未显式填写时渲染器会自动按关键词兜底绑定。
- `pre_deploy_alerts[]`：存在 DDL、上线顺序、历史回刷或 `NOT_RUN` 时填写；无则留空 `[]`。
- `muted_files[]`：将 `category == "boilerplate"` 收入静音桶，保证覆盖率 100%。
- **仓库归属标识（自动推断）**：自动从 `files[]` 的 `repo:path` 生成卡片左上角分色仓库肩章、文件芯片仓库前缀与多仓筛选栏（无代码文件的节点也可显式填 `repo` / `repos[]`）。
- **返修版本号约定**：初版 `v1`（`rework_id: "初版"`），每轮 S3 返修递增 `v2` / `v3` 并追加 `rework_history[]`（`{version, rework_id, sha, summary, nodes[]}`）。

### 第 3 步：渲染离线 HTML 并在 `impl-log.md` 留痕

```powershell
python tools/prd_arch_diff/render_arch_diff.py `
  --spec work/<id>/arch-diff.json `
  --diff-summary work/<id>/diff-summary.json `
  --version v1 `
  --rework-id 初版 `
  --strict-coverage `
  -o work/<id>/arch-diff-v1.html `
  --mr-summary work/<id>/mr-handoff-v1.md
```

- 返修轮次按版本号输出独立文件（如 `work/<id>/arch-diff-v2-RW001.html`），不覆盖上一轮快照。
- 若返回码为 `2`，补齐漏覆盖文件后重新渲染；通过后在 `work/<id>/impl-log.md` 记录本次架构演变图路径与版本号。
