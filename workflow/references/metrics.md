# 阶段过程度量

每次进入阶段先单独开始计时：

```powershell
python workflow/workflowctl.py metrics-start <id>
```

开始和结束时间统一保存并显示为 UTC+8 的 ISO 8601 格式，例如 `2026-08-31T10:45:09+08:00`。命令接收其他带时区的 ISO 时间时会转换为同一实际时刻的 `+08:00` 表示。

阶段完成、失败、阻塞、取消或准备进入任一回路前，执行：

```powershell
python workflow/workflowctl.py metrics-record <id> --outcome PASS `
  --waiting-seconds <有证据的等待秒数> --note "<证据或说明>"
```

- 先运行 `context` 确认可执行的项目与阶段，再开始计时；S3+ 的 `context`、`metrics-start`、`metrics-record` 使用相同 `--project <注册名>`。单项目可省略；S1/S2 为需求级。
- `metrics-start` 幂等：同一项目/阶段已有未结束计时时返回 `ALREADY_RUNNING`；同项目上一阶段未结束时拒绝开始新阶段。项目计时标记隔离，共享文档追加受进程锁保护。
- 自动采集优先级：**Codex**（`CODEX_SESSION_ID`/`CODEX_THREAD_ID`，去重读取 `token_count.info.last_token_usage`）→ **Antigravity**（`ANTIGRAVITY_CONVERSATION_ID`，读 `brain/<id>/.system_generated/logs/transcript.jsonl`，`input = input_tokens + cache_read_tokens`）→ **Claude Code**（`CLAUDE_SESSION_FILE`/`CLAUDE_SESSION_ID`/`CLAUDECODE`，按 `message.id` 去重汇总 `assistant` `message.usage`）→ **OMP**（`PI_SESSION_FILE` 或 `OMPCODE=1` + cwd + 命令元数据消歧，汇总主 session 与嵌套 agent 的 `usage`/`model_usage`，`input = input + cacheRead + cacheWrite`）。多会话并行无法唯一定位或窗外/损坏/账目不一致时留 `NOT_AVAILABLE`，不得猜测或用 0 冒充；显式传参优先于自动采集。
- 阶段跨会话恢复时，再次运行 `metrics-start` 会合并当前 session 到同一 active marker，结束时统一按阶段时间窗汇总。
- `cached input` 属于 input，`reasoning` 属于 output；总量 = input + output，不重复叠加。
- 回流用唯一事件登记；`--rework-count`、有效/返工单元与旧效率比仅作兼容，不作质量对比。用时为 `metrics-start` 至 `metrics-record` 墙钟区间（含等待）；`--waiting-seconds` 仅在有证据时填，否则 `NOT_AVAILABLE`。
- 日常核心观测主抓自动采集的 3 个信号（**阶段耗时 + S4 阻塞率 + 返工类型**），用 `python workflow/workflowctl.py metrics-summary [<id>|--all]` 查看，无需人工核对。

历史 `NOT_AVAILABLE` 可先 `--dry-run` 预览后按对应参数回填（`--codex-session-id` / `--antigravity-conversation-id` / `--claude-session-id` / `--claude-session-file` / `--omp-session-file`，均可重复）：

```powershell
python workflow/workflowctl.py metrics-backfill <id> --stage S1 --antigravity-conversation-id <uuid> --dry-run
python workflow/workflowctl.py metrics-backfill <id> --stage S1 --claude-session-file <path.jsonl> --dry-run
python workflow/workflowctl.py metrics-backfill <id> --stage S1 --codex-session-id <uuid>
```

回填只替换对应阶段的 `Token 来源` 和 `Token` 两行，不改变结果、用时、返工、效率或备注。采集器只输出时间窗内的聚合 usage 元数据，不输出或写入用户消息、助手正文、工具参数和工具输出。

`metrics.md` 是唯一对人输出的过程度量文档，只属于 `work/<id>/`。它和内部计时标记均不得进入目标项目需求分支、commit、MR/PR 或正式变更文档。

## 唯一返工事件

```powershell
python workflow/workflowctl.py rework-record <id> --event-id RW-001 `
  --type defect --loop L1 --project <注册名> --from-stage S4 --to-stage S3 `
  --occurred-at <带时区时间或NOT_AVAILABLE> --reason "<真实回流原因>" `
  --acceptance "<验收项编号>" --evidence "<verify.md小节或评审意见链接>"
python workflow/workflowctl.py rework-check <id>
```

- 类型：`defect` 实现/测试边界缺陷、`scope_change` 范围/合同变更、`baseline_adaptation` 基线适配、`environment` 环境阻塞、`workflow_migration` 流程迁移。回路独立记录为 L1/L2/L3/NONE；只有 defect 且实际 S4→S3 的 L1 事件计入项目 L1 熔断轮次。
- 同一事件只创建一次 ID；后续阶段在备注引用它。相同 ID/内容再次登记幂等，冲突 ID 拒绝写入。事件时间不清楚写 NOT_AVAILABLE，登记时间与发生时间分开，不从文档 mtime 猜时间。
- 旧文档数字可能混合累计/本轮口径，保留原始 token、时间及审批；按来源补事件，不凭数字生成事件。PARTIAL 表示仍有旧数字未完全对齐，已登记数量仅表示已核对的事件，不能把没有事件解读为零返工。INVALID 表示重复 ID 冲突或缺字段，须先修复记录。


## 综合效率评分

`context`、`metrics-start`、`metrics-record` 返回 `efficiency_check`，记录成功和评分成功分别判断。首次 S3 缺少有效基准会拒绝启动；已有 S3 历史记录的需求只报告缺项。`efficiency-check <id>` 复用看板评分器（需要本机 Node.js），退出码 0 表示可评分、2 表示缺项；不会自动把人工核对改为 COMPLETE。S6 必须先计时再执行核对，最后记录；Token 暂未落盘时按上面的 backfill 命令重试原时间窗，仍缺失则保留原因，不延长窗口或填零。命令检查不能证明未记录的工作不存在，仍须对照实际执行证据核对完整性。

看板以时间 35%、Token 25%、缺陷返工质量 40% 计算 0–100 分，整体按基准耗时加权。每个需求必须执行：S2 按 [评分依据模板](efficiency-score.md) 冻结可比基准及验收项，S3 首次实施前检查，S6 最后一条度量记录写入后核对完整性并报告分数或具体不可评分原因。S2/S3/S6 在对应动作时必须读取该参考；其他阶段无需重复加载。缺失保持不可评分，不追填历史基准；旧“效率比”不替代综合效率分。
