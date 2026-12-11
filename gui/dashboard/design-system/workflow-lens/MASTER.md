# Workflow Lens Design System

## Product frame

- Audience: 研发负责人。
- Primary jobs: 效率分析、需求复盘、下钻阶段时间线。
- Tone: 简约、技术、克制。
- Runtime: 本机 Python 标准库服务；无外部 CDN、字体或图表依赖。

## Selected direction

UI/UX Pro Max 的图表检索采用时间趋势折线图、可见数据表回退和文字化状态标签；状态不只依赖颜色，标题层级保持连续。页面维持技术型双字体、低动效、高密度与可见筛选。

Hallmark 选择：

- Genre: `modern-minimal`。
- Macrostructure: `Workbench`；总览把并行需求时间轴作为主工作区，需求分析把大画布作为第一层、筛选抽屉与证据检查器作为第二层。
- Theme: `Cobalt`；冷白纸面、电蓝信号、工程化细线与紧凑圆角。
- Navigation: `N3 Side rail`；附件明确要求侧边栏可收回。
- Footer: `Ft2 Inline rule`；仅显示数据边界与更新时间。
- Enrichment: none；真实数据生成的图表和关系线就是视觉主体。

## Information architecture

### 总览

1. 紧凑标题栏直接展示度量覆盖分母。
2. 指标带按过程效率、完成时长、完成 Token、需求事件排序。
3. 全宽甘特先按需求形成紧凑泳道并共享全局时间轴；点击某个需求后才展开阶段与尝试，重叠记录在需求泳道内部自动分层。
4. 需求累计趋势与状态构成组成平面数据带。
5. 返工原因、当前阶段负载与需求分类组成平面诊断带。

### 需求分析

1. 时间、状态、排序、文本筛选与需求列表收进浮层卡片抽屉；选择需求后自动收起。
2. 画布始终占满主内容宽度，顶部只保留紧凑需求上下文与真实 KPI。
3. S1–S6 阶段摘要固定挂载在画布泳道，直接展示最近结果、尝试次数与累计用时。
4. 点击阶段摘要或尝试节点后，右侧检查器才展示聚合、Token、效率、返工和原备注。
5. 阶段原文使用折叠区按需读取，缺失状态保持可见。

## Visual tokens

所有颜色只在 `tokens.css` 声明，组件文件只引用命名 token。

- Paper: `oklch(98.5% 0.004 250)`。
- Ink: `oklch(20% 0.02 258)`。
- Accent: `oklch(49% 0.20 256)`，仅用于活动状态、关系线、焦点和少量主信号。
- Display: Bahnschrift；Body: Segoe UI Variable；Mono: Cascadia Code。
- Spacing: 4pt 语义比例；控件最小触控高度 44px。
- Radius: 4px / 6px / 10px / 14px；不使用软胶囊按钮。
- Depth: 细线优先；只允许轻微模态框阴影。

## Interaction rules

- 键盘顺序与视觉顺序一致，所有操作控件有可见 `:focus-visible`。
- `Ctrl+K` / `Cmd+K` / `/` 打开命令搜索；方向键移动，Enter 打开，Esc 关闭。
- 搜索输入防抖 250ms，并通过 `aria-live` 报告结果数。
- 需求抽屉只使用位移与透明度过渡；Esc、遮罩和显式按钮均可关闭。
- 阶段摘要与尝试节点都声明 `aria-controls` / `aria-expanded`，详情检查器关闭后把焦点还给触发项。
- 成功刷新不弹庆祝提示；失败显示可恢复错误与重试动作。
- 动画只使用 transform 与 opacity，支持 `prefers-reduced-motion`。
- 页面不依赖颜色单独表达状态；阻塞、作废、通过均同时带文字或形状。

## Responsive rules

- 320 / 375 / 414 / 768px 必须无页面级横向滚动。
- 小于 60rem：全局侧栏与需求卡片抽屉均使用遮罩层；选择需求后立即回到大画布。
- 甘特与时间线允许在受控画布内部横向滚动，不推动文档宽度；桌面主视口完整显示甘特时间范围。
- 任何按钮、导航、标签不自然换行；父布局负责重排。
- 数据表在窄屏保留受控滚动，主要结论在表外直接可见。

## Data honesty

- 完成平均值只包含已归档且度量完整的需求。
- `NOT_AVAILABLE`、缺文件与解析失败全部显示为 `—` 或明确错误。
- Token 只读取记录中的 `total`，不重复累加 cached input 或 reasoning。
- 启发式分类与返工关键词归类必须带来源说明。
