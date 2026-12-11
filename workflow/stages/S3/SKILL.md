---
name: workflow-stage-s3
description: Implement an approved plan while preserving user work and repository conventions.
---

# S3 实现

执行前按需读取 `workflow/references/git-safety.md`；需要隔离工作区时再读取 `workflow/references/worktrees.md`。
同时运行 `metrics-start`，并读取 `context.required` 中本阶段启用的静态挂载技能。

## 输入

- `work/<id>/plan.md`
- `state.md` 中的批准或低风险策略依据
- 目标项目规范和相邻实现

## 动作

1. 核对工作目录、分支、基线和未提交修改。
   首次修改业务代码前必须读取 `workflow/references/efficiency-score.md`，检查唯一评分依据中的八个基准字段、正数/整数约束、方案确认依据及冻结时间不晚于首次实施。缺失或无效时先补齐 S2 方案与基准，再实施；不得用预计实际消耗或实施后的消耗冒充已确认基准。恢复历史实施时仅保留有证据的旧基准；无证据则在 metrics.md 明确不可评分原因，继续已授权工作，不伪造历史。
2. 按计划最小范围实现，同步补充相称的测试。
3. 匹配周围代码的命名、注释密度和习惯，不使用全局机械规则代替判断。
4. 按项目配置准备变更文档。exclude_document_files=true（缺省）时保留在work/<id>/，不加入业务仓库提交；允许提交时才使用项目document_path。skip_changelog、skip_readme缺省true，跳过对应更新；不删除已有文件或用户修改。
5. 按授权范围和逻辑单元提交，不push。exclude_document_files、exclude_test_files缺省true，文档/测试本地保留，不进提交；SQL按授权处理。每次commit前必须按Git安全参考运行submission-check --staged，失败停止，不取消用户暂存内容或擅改历史。
6. 记录每项计划、变更文档路径与 commit 的对应关系。

## 偏离

细节调整写入日志；范围扩大、数据结构、公共 API、风险等级或影响面关系变化属于实质性偏离，返回 S2，更新方案并重新判断闸口 B。
发生回流且已有交付物时，将 `delivery.md` 标为 `- 交付状态: STALE`，把旧补丁移入 `delivery/history/` 保留；同步更新当前摘要，旧版本不再作为可交付对象。内容指纹变化也会被 `context` 自动报告为 STALE，无需改写历史验证或批准记录。

## 输出

授权代码提交、按排除策略本地保留或提交的变更文档，以及work/<id>/impl-log.md。不得修改无关代码或丢弃无法确认归属的修改。

进入 S4、返回 S2 或 BLOCKED 前，按 `workflow/references/metrics.md` 完成本轮记录；进入回路时按唯一事件 ID 登记类型、回路和证据，不在多个阶段重复累加。
