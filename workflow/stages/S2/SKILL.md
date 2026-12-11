---
name: workflow-stage-s2
description: Turn an approved analysis into a minimal, reviewable implementation plan.
---

# S2 技术方案

开始前运行 `metrics-start`。默认用 `analysis.md` 的影响面表和 `plan.md` 的审批摘要推进 Gate B，不等待流程图。
已有交付物的需求返回本阶段修订时，先将 `delivery.md` 的当前摘要标记 `- 交付状态: STALE`，旧补丁移入 `delivery/history/` 并保留字节与原路径记录；不得继续使用旧 MR 描述。历史审批保留，当前生效合同和版本必须单独更新。

## 输入

- `work/<id>/analysis.md`
- `work/<id>/questions.md`（发生过闸口 A 时）
- 已选目标项目的规范和高保真参考

## 动作

1. 将影响面转成文件级改动清单，每项引用仓内现有参照。
2. 将每条验收标准映射到验证动作和通过判据。
3. 单列数据、公共 API、权限、安全和跨项目变化。
4. 明确依赖顺序、风险、回滚方式和不做事项。
5. 确认或修正 S1 风险等级。
6. 读取项目 delivery_policy，明确本地文档与提交范围。skip_changelog、skip_readme、exclude_document_files、exclude_test_files 缺省true：更新开关与交付排除分别判断。文档排除时保留在work/<id>/，不要求提交或移植；测试本地验证但不交付。doc/docs内SQL按需求授权处理。当前用户明确交付范围优先，规则见Git安全参考。
7. 仅当需求跨项目、存在复杂异步链路，或人类明确要求分享图时，按需读取 `workflow/references/impact-visualization.md`；图是辅助材料，不阻塞方案审批。
8. 每个需求必须读取 `workflow/references/efficiency-score.md`，在唯一的 `metrics.md` 评分依据段落填写公式、基准版本/分组、耗时与 Token 基准、验收项数、冻结时间及依据。优先复用可比历史样本；没有样本时在本次方案中明确预算基准，随既有 Gate B 或低风险策略确认，不另设审批。记录/返工核对保持 PENDING，验收后再核对。

审批摘要用最小前后对照确认接口结构、ID 来源/关联、嵌套字段类型、数据粒度和连接/schema 边界；直接引用 S1 脱敏真实样例，不另造大模板。为每个 `CONTRACT_GAP` 指定验证动作和未验证边界；曾失败的原 payload 必须进入对应回归输入，不能只补一个符合实现假设的合成样例。

## 闸口

按 `workflow/references/gates.md` 判断是否需要闸口 B。R2/R3 必须审批；R0/R1 只有在项目配置明确允许时才能跳过，并在 `state.md` 留下策略依据。

项目明确配置 R1 自动策略且满足 `r1_lightweight` 条件时，用简短 analysis/plan 保留影响面、合同差异、定向验证和回滚即可；必要产物可连续完成，不为阶段切换或相同环境风险追加确认。范围、基线适配或动作仍在既有批准范围内时继承该授权并引用原记录；合同/风险实质变化重新判断 Gate B。此路径不跳过 R2/R3 Gate B、Gate C，也不扩展到未授权的推送、部署、合并或数据操作。

## 输出与完成判据

写 `work/<id>/plan.md`：十行内摘要、风险等级、改动清单、变更文档路径、验证映射、风险与回滚、明确不做和修订记录；按需生成影响面图时再附图与审查链接。

每项改动有参照、每条验收标准有验证动作，且评分基准已按方案冻结后才可进入首次实施。历史已实施需求没有当时基准证据时，明确记录不可评分原因，不倒填冻结时间；范围修订保留原版本。影响面图及其审查不参与 S2 或 Gate B 的完成判定。离开本轮 S2 或 Gate B 打回前记录 `metrics.md`；打回计入下一轮返工。
