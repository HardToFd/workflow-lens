# AI 开发工作流入口

本工作区使用按阶段加载的 PRD→交付工作流。不要在启动时读取整个 `workflow/` 或全部配置。

## 开始或恢复需求

1. 优先复用用户给出的或当前工作的需求 id。用户未提供时，由代理按 `PRD-<日期>-<简短主题>` 自行生成合法内部 id；不得要求用户补充 id 或因此停止工作。普通问答、只读查询不要求需求 id；恢复或顺手调整当前需求时沿用原 id。
2. 运行 `python workflow/workflowctl.py validate-id <id>`。
3. 运行 `python workflow/workflowctl.py context <id>`，先确认目标项目、阶段及 `runnable`。跨项目可用 `--project <注册名>` 指定目标；全部阻塞或等待时不开始新计时。
4. 对可执行目标运行 `python workflow/workflowctl.py metrics-start <id>`；指定项目时与 context 使用相同 `--project`，开始本阶段计时。
5. 只读取命令返回的 `required` 文件；其中包含 `config/skills.md` 静态挂载表里对本阶段启用的技能。
   同时检查 `delivery.status`：`STALE` 的旧交付物不得复用；`UNVERIFIED` 表示旧材料尚未登记内容快照，不代表验证失败或需要恢复已归档需求。
6. 执行当前阶段 `SKILL.md`；只有遇到相应动作时才读取 `references_on_demand`。综合效率评分是固定步骤：S2 冻结基准、S3 首次实施前检查、S6 核对后运行 `efficiency-check <id>` 并反馈分数或具体不可评分原因；这三个阶段必须在对应动作时读取评分参考，不等待用户再次提出评分。命令返回的 `efficiency_check` 缺项必须处理或明确保留原因，度量记录成功不代表已可评分。
7. 阶段完成、失败、阻塞、取消或进入回路前，运行 `metrics-record` 把 token、区间用时和有证据的等待秒数写入唯一的 `work/<id>/metrics.md`，再更新 `state.md`；回流用 `rework-record` 登记唯一事件（口径见当前阶段加载的 metrics 参考）。Codex、Antigravity、Claude Code 与 OMP 自动采集精确 token，缺失写 `NOT_AVAILABLE`；日常观测主抓 `metrics-summary`（阶段耗时、S4 阻塞率、返工类型），下一轮从第 2 步开始。

## 轻轨与自动归档

- **Fast-Track 轻轨**：只读排查、单仓 ≤10 行可逆热修、一次性本地脚本直接走 `python workflow/workflowctl.py fast-track start/close` 单文件闭环（规则见 `workflow/references/fast-track.md`），不走重型 S1–S6；超出边界时用 `fast-track escalate <id>` 一键升入 S1。
- **自动合入归档**：定期运行 `python workflow/workflowctl.py sync-merged`（只读预览）或 `--apply --clean-worktrees` 扫描已合入目标主干的任务并一键归档、安全清理干净 worktree。

没有 shell 时，人工按同样顺序提供文件内容；`workflow/manifest.json` 是状态、风险、闸口和路由的机器权威定义。

`config/skills.md` 是技能静态挂载表；技能选择只由仓库内表格的挂载点、状态和行序决定，不调用外部运行时检索、打分或路由。S2 默认以 `analysis.md` 的影响面表和 `plan.md` 的审批摘要完成方案审批；影响面分享图仅在跨项目、复杂异步链路或人类明确要求分享时按需生成，且不阻塞 Gate B。

## 始终生效

- 提交、联测移植和推送必须遵守项目 `delivery_policy`，文档与测试默认只保留本地（`exclude_document_files/exclude_test_files=true`），SQL按授权保留；文档必需规则不代表必须提交。commit前执行 `workflowctl.py submission-check --staged`，移植后及push/MR/补丁前执行 `submission-check --base <本轮目标基线SHA> --head HEAD`（均指定 `--project` 和 `--repo`）；失败停止，详见 `workflow/references/git-safety.md`。不得自动改历史或取消用户暂存来通过检查。

- 不得丢弃、覆盖或隐藏无法确认属于当前需求的用户修改。
- 验证必须如实记录；不得删测试、放宽标准或把 `NOT_RUN` 写成 `PASS`。
- 只做需求范围内的改动；实质性扩大范围必须重新取得方案批准。
- 生产操作和不可逆数据操作不由本工作流自动执行。

## 人工边界

- 阻塞性歧义进入闸口 A。
- R2/R3 方案必须经过闸口 B；R0/R1 只有项目配置明确允许时才能跳过。
- 合并或无 MR 验收必须经过闸口 C。

运行 `python workflow/workflowctl.py doctor` 可检查路由文件、上下文预算和结构完整性。
