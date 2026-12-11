---
name: workflow-stage-s5
description: Deliver a verified branch or patch with review-ready evidence.
---

# S5 交付

开始前运行 `metrics-start` 并读取本阶段启用的静态挂载技能；过程度量不得随目标项目 push 或写入 MR/PR 描述。

## 输入

- 满足完成判据的 `work/<id>/verify.md`
- 当前项目交付目标和远端能力

## 动作

1. 核对分支、HEAD、工作区及提交集合。delivery_policy四项开关缺省true，文档/测试本地保留，排除提交、push、MR和补丁；SQL按授权处理。必须对实际交付分支执行Git安全参考的submission-check历史检查，失败不得交付。当前用户明确范围优先，不操作用户暂存内容或擅改历史。
2. 先按当前方案、HEAD 与本轮验证生成文件清单、MR/PR 描述及需要的 patch；旧交付物按原字节保留到历史目录，当前摘要不得混入失效合同。
3. 提供需求摘要、实现摘要、验证证据、评审重点、部署和回滚注意。
4. 在交付说明中列出正式变更文档路径、实际要求更新的集中日志路径及验证结论；跳过的文档和仅保留本地的测试记录策略依据，不能冒充已提交。
5. 跨项目需求明确合并顺序。
6. 核对当前交付与 `plan.md`、`impl-log.md`、`verify.md` 一致后，在 `delivery.md` 顶部写 `- 交付状态: CURRENT`，执行 `python workflow/workflowctl.py delivery-record <id>` 登记当前内容快照。
7. push、创建MR/PR、发送补丁或进入Gate C前执行delivery-check <id>，必须CURRENT，并按Git安全参考运行submission-check --base <已核对基线SHA> --head HEAD。补丁须取自通过检查的范围并复核实际路径。STALE重做材料，UNVERIFIED先核对再登记；快照CURRENT不能代替提交路径检查。

## 闸口 C

交付后等待合并或无 MR 验收。评审意见编号记录后返回 S3，旧交付标记 STALE，修复并重新验证。CURRENT 只表示内容与登记时一致，不代表测试通过、部署或人工验收；闸口 C 仍须按原授权规则确认。

## 输出

`work/<id>/delivery.md` 和远端 MR/PR 或降级交付包。

进入 S6、因 Gate C 意见回 S3、BLOCKED 或取消前完成 `metrics.md` 本轮记录；评审回流按 L2 计入返工。
