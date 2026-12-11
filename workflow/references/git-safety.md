# Git 安全

1. 所有 Git 操作限定在 `state.md` 记录的目标工作目录。
2. 核对当前分支、基线 commit、工作区状态和预期提交集合。
3. 无法确认归属的修改立即阻止当前项目继续；不得自动 stash、reset、强制 checkout 或删除。
4. 创建分支前运行 `git check-ref-format --branch`。
5. 声明远端基线时先 fetch，再把基线解析成确定 commit。
6. 交付前确认分支、HEAD、工作区和提交范围均符合计划。
7. 需求实现、联测移植和提交均保留目标分支现有的文件路径、函数顺序与代码块位置，只修改需求涉及的最小范围；不得顺带搬动代码、重排函数或格式化无关代码。确需调整位置时，必须属于已确认的需求方案，并在实现记录中说明原因与影响。
8. 合并或 cherry-pick 完成后、推送前，必须对最终目标分支的实际代码重跑受影响范围的语法、编译或定向测试；PHP 变更文件逐个执行 `php -l`，Go 执行受影响包的定向测试。解决冲突时核对同一类或作用域中的方法、函数是否重复定义，不能只检查冲突标记是否消失；源分支或两个父提交的验证通过不能替代最终结果验证。
9. 提交前读取项目 `delivery_policy`：`skip_changelog`、`skip_readme`、`exclude_document_files`、`exclude_test_files` 缺省均为 true。前两项控制是否更新，后两项控制是否交付；生成文档/运行测试不代表允许提交。用户明确的当前交付范围优先，不以文档必需规则覆盖排除策略。
10. 排除规则适用于本需求增改删、重命名两端、feature 提交、test 移植、push、MR 和补丁。文档包括 `doc/`、`docs/` 中非SQL文件、Markdown/RST/AsciiDoc/Word/PDF、README/CHANGELOG；测试包括 `test/`、`tests/`、`__tests__/`、`testdata/`、`fixtures/`、`__fixtures__/` 和 `_test.go`、`test_*.py`、`*_test.py`、`*.test.*`、`*.spec.*`、`*Test.php`。`doc/docs` 内 SQL 不因文档目录被排除，仍须核对需求授权；测试目录里的 SQL 仍排除。非标准路径按实际用途补查，不能只依赖命名。
11. 文档与测试保留本地；新生成文档优先放 `work/<id>/`，避免污染需求分支。仅暂存批准的业务/SQL路径，禁止批量 git add 带入排除项。未知用户暂存内容保持不动并阻塞提交，不自动删除、stash、reset、修改 .gitignore 或重写历史。排除路径只有在用户明确授权且项目策略相符时才交付。

## 必需提交路径检查

在工作流根目录执行，`--repo` 为本需求记录的精确仓库/worktree：

```powershell
# 每次 commit 前：检查整个暂存区，不只检查代理选择的文件。
python workflow/workflowctl.py submission-check --project <注册名> --repo <工作目录> --staged
# 移植后、push/MR/补丁交付前：base为已记录并核对的本轮目标基线SHA。
python workflow/workflowctl.py submission-check --project <注册名> --repo <工作目录> --base <基线SHA> --head HEAD
```

返回0且ok=true才通过；违规返回2，Git或配置错误同样阻塞。记录项目、仓库、基线/HEAD及结果到verify.md。历史模式检查区间内每个提交及整体差异，不能靠后续删除隐藏早先夹带。该命令只读，不自动修正或安装Git hook；提交和推送入口必须主动执行，不能宣称Git本身已全局拦截。没有结构化项目配置时先补齐配置，不用另一项目策略绕过检查。

若源提交夹带排除项，不整笔cherry-pick：在干净且归属明确的联测工作树，按已审查的业务/SQL路径生成移植补丁，核对上下文并应用，再按路径提交和验证；保持原文件布局，记录源提交到移植提交及排除清单。已提交的夹带文件只报告并准备修复方案，未经授权不amend/rebase/reset/强推。
