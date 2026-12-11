# Fast-Track 轻轨模式

用于将低风险、极小范围的日常任务从完整 S1–S6 六阶段中剥离，用单文件 `work/<id>/fast-track.md` 完成可追溯闭环，避免“小活走重流程”导致的执行疲劳与滞留。

## 适用边界（仅限三类）

| 类型 (`--kind`) | 适用场景 | 限制 |
|---|---|---|
| `readonly` | 只读排查、数据核对、线上日志/表结构调研 | 零业务代码改动（`changed_lines = 0`） |
| `hotfix` | 单仓局部可逆热修（R0/R1） | 实质代码改动 **≤ 10 行**，不涉及公共 API/DDL/权限/安全/双基线联测 |
| `ops_script` | 一次性本地分析或运维辅助脚本 | 不合入业务仓库主干，不执行生产写操作 |

## 硬升级触发条件

执行中一旦触及以下任一条件，**必须**升级为标准 S1–S6（不得强行以轻轨收口）：
- 涉及 ≥ 2 个业务仓库；
- `hotfix` 实质代码改动超过 **10 行**（`fast-track close` 会自动拦截）；
- 涉及公共 API、数据结构/DDL、鉴权安全（R2/R3）或需要双基线联测与正式 MR 交付。

## 始终保留的四条红线

1. 不得丢弃、覆盖或隐藏无法确认属于当前任务的用户修改。
2. 验证结果如实记录，禁止将 `NOT_RUN` 写为 `PASS`。
3. 如涉及业务仓提交，仍须遵守项目 `delivery_policy` 并执行 `submission-check`。
4. 生产环境写操作与不可逆数据操作不由本工作流自动执行。

## 命令用法

```powershell
# 1. 启动轻轨（生成单文件记录并自动开启耗时/多端 Token 计时）
python workflow/workflowctl.py fast-track start <id> --kind readonly --summary "<一句话目标>" [--project <注册名>]

# 2. 收口轻轨（自动采集 Codex/Antigravity/Claude Code/OMP 精确 Token 与耗时）
python workflow/workflowctl.py fast-track close <id> --outcome PASS --summary "<结论或改动摘要>" --verification "<命令与结果或NOT_RUN说明>" [--changed-lines 6]

# 3. 发现超出边界时一键升级为标准 S1-S6（自动生成 prds/<id>.md 与 S1 state.md）
python workflow/workflowctl.py fast-track escalate <id> --reason "<升级原因>"
```
