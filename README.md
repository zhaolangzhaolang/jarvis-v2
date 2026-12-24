# PROJECT JARVIS V2

**一个以自我进化为核心能力、由主人掌握方向和控制权的私人智能体。**

当前阶段优先：**先在 Windows 上跑起来，让大脑能调用真实工具完成小任务。** 暂时保持轻量，不为治理和测试堆复杂框架；后续由 JARVIS 逐步增强自身能力。

## 当前能力

- **Brain**：可插拔 OpenAI-compatible Chat Completions 模型接口。
- **Memory**：SQLite 持久化对话记忆；模型可搜索最近上下文之外的历史对话，重启后仍可检索。
- **Body**：模型可按需调用时间、计算器、项目文件读取/检查/搜索/备份式修改、Python 静态分析和受限测试执行工具；可启动 JARVIS 专用可见浏览器、读取渲染页面并按主人指定点击唯一链接。
- **Evolution**：根据项目静态分析生成升级计划和待审阅提案；不自动修改或部署代码。
- **Core**：负责把模型请求交给本地已注册工具，再把结果交回模型。

## Windows 快速启动

需要 Python 3.11 或更新版本。打开 PowerShell，在项目目录运行：

```powershell
py -3.11 -m pip install -e .
py -3.11 -m jarvis_v2
```

也可以使用安装后的命令：

```powershell
jarvis
jarvis-doctor
```

如果电脑只有一个 Python 版本，也可以把 `py -3.11` 换成 `python`。

## 浏览器自动化（可选）

浏览器能力使用独立的 Playwright Chromium 配置，不会读取或复用系统默认浏览器的个人配置。首次使用前，在 PowerShell 中安装：

```powershell
py -3.11 -m pip install -e ".[browser]"
py -3.11 -m playwright install chromium
```

模型只能在主人明确要求时调用浏览器工具：导航到公开 HTTP(S) 页面、读取当前页面正文/链接、按主人给出的精确文字点击唯一可见链接，或关闭浏览器。自动登录、密码/文件字段、按钮点击、表单提交和下载均不支持。普通文本字段只能在桌面面板中逐步审阅并经主人单步批准后填写；网页脚本会在独立浏览器配置中运行，网页正文始终是不可信数据。

Windows 桌面端顶部的 **BROWSER** 按钮也可直接打开浏览器控制面板：输入地址、检查渲染页面、选择并点击唯一链接。该面板在后台线程运行浏览器请求，不阻塞 JARVIS 聊天窗口。

Windows 桌面 HUD 顶部的 **DOCS** 按钮打开文档交付审批面板：主人可以查看完整文件 diff、批准一次性写入或拒绝提案。任务关联的交付会在写入后复查 SHA-256，并将结果追加到原任务执行尝试；该流程不运行代码测试。

可通过 `py -3.11 -m jarvis_v2.runtime_smoke --browser-only` 在 Windows 上执行离线浏览器端到端验收。测试启动临时 Chromium 配置和只绑定 `127.0.0.1` 的本地 fixture，验证页面导航、正文读取、可见控件识别、截图、单步主人批准填写、填写后只读复查及分析-only证据交接。浏览器请求守卫只对本次临时会话的精确 loopback origin 放行；该入口不注册为模型工具，关闭会话后立即清除例外。测试不访问公网、不使用主人浏览器配置、不提交表单。另有 `py -3.11 -m jarvis_v2.runtime_smoke --recovery-only`，会启动独立 Python 子进程验证任务执行记录能跨进程重启读取，并检查主人审阅与一次性重试授权消费；不会触发真实外部操作。

浏览器面板还提供 **截图预览**：点击“截图预览”可查看当前视口画面，截图只在本机面板中显示，不写入任务历史或长期记忆；页面变化后需要重新截图。预览限定为当前视口，不执行页面交互。
新增 **检查控件**：JARVIS 可枚举当前页面可见的输入框、下拉框和按钮，并读取标签、类型、占位提示、禁用/必填状态；不会读取用户已输入的值，也不会填写、点击或提交。桌面面板的 CONTROLS 页签也会显示这份只读清单。

新增 `prepare_browser_action_plan`：基于当前页面控件快照生成待主人审阅的普通文本填写计划。当前只支持规划 `fill_text`，仅允许普通文本、邮箱、搜索、URL、电话输入框和多行文本框；拒绝密码、文件、按钮、选择控件、禁用控件及截断的控件清单。计划绑定当前页面 URL，明确标记 `awaiting_owner_review`，并暂存在当前 JARVIS 进程内存中。主人可在 BROWSER 面板点击“载入 JARVIS 计划”查看模型提出的单步计划，也可在面板中手动创建计划；只有主人点击“批准并填写此一步”并在确认框再次确认后，才会尝试填写该普通文本字段。执行前会重新核对页面地址、控件编号和控件身份；页面或控件变化时拒绝执行。每次最多填写一个字段，不点击按钮、不提交表单，也不保存填写值。

浏览器任务验收采用主人指定标准：在任务中心选中具体步骤，点击“设置浏览器验收标准”，输入页面上应出现的可见文本并再次确认。该标准会以 `owner_desktop_confirmation` 来源持久保存；模型只能调用 `verify_browser_evidence` 对最近一次浏览器复查证据做确定性文本比对，不能传入或修改验收文本。未设置标准时结果为 `inconclusive`；匹配只代表证据中出现该文本，不代表业务目标完成，也不会改变步骤状态。主人可在“证据审阅”页查看标准及核验记录，最终仍由主人确认步骤完成。

浏览器配置和网站会话保存在 `%USERPROFILE%\\.jarvis-v2\\browser-profile`（或 `JARVIS_HOME\\browser-profile`），因此请只在该专用配置中登录你愿意让 JARVIS 使用的网站。该配置与日常 Chrome/Edge 配置分离；关闭 JARVIS 会话不会清除保存的 cookies。要清除登录状态，请关闭 JARVIS 后手动删除该目录。

## 接入模型

JARVIS 不会自动选择供应商。用户自行配置兼容 Chat Completions 的服务后，才会发出模型请求：

```powershell
$env:JARVIS_MODEL_BASE_URL="https://your-provider.example/v1"
$env:JARVIS_MODEL_NAME="your-model"
$env:JARVIS_MODEL_API_KEY="your-key"
py -3.11 -m jarvis_v2
```

可选超时设置（秒，默认 60）：

```powershell
$env:JARVIS_MODEL_TIMEOUT="90"
```

程序会请求 `{JARVIS_MODEL_BASE_URL}/chat/completions`。API Key 只从环境变量读取，不写入仓库。请自行确认供应商价格和额度；JARVIS 不会自动探测或调用供应商。

## 使用方式

- 直接输入自然语言：与 JARVIS 对话
- 例如：“现在几点？”——模型可调用时间工具
- 例如：“帮我算一下 125 乘以 36”——模型可调用计算器
- `/help`：查看命令
- `/status`：查看模型配置、记忆路径和工具列表
- `/doctor` 或独立命令 `jarvis-doctor`：只读检查 Python、Tkinter、Playwright、Chromium 和 JARVIS 数据目录；不会自动安装依赖、创建目录、启动浏览器或修改系统设置。浏览器依赖是可选项，缺失时只给出安装建议
- `/model-test`：由主人主动发起一次最小模型请求，验证连接和响应；未配置模型时不会发送网络请求，启动时也不会自动探测
- `/tasks`、`/task-show <任务ID>`、`/task-resume <任务ID>`：查看和恢复本地持久化任务
- Windows HUD 任务中心的“全局可执行队列”会跨任务列出依赖已满足、无需额外审阅的步骤；先按任务优先级排序，同优先级优先考虑较久未启动的任务，并继续沿用任务内独立分支轮询。队列只提供只读快照；主人选择步骤后，仍会重新检查状态并经过原有确认流程，每次只执行一步
- `/task-work <任务ID>`：仅执行当前一个未完成步骤；执行报告不会自动标记完成，需主人核验
- 若上次步骤已有 `reported` 或 `failed` 尝试但尚未核验，JARVIS 会停止自动重试；若遗留尝试仍为 `running`，必须先确认原进程已停止，再用 `/task-attempt-interrupt <任务ID> <步骤编号> <尝试ID> | <结案说明>` 结案。对于 `interrupted` 尝试，必须进一步核对文件、网页、网络请求等外部状态，并用 `/task-attempt-retry-authorize <任务ID> <步骤编号> <尝试ID> | <20-1000字核对说明>` 生成一次性重试授权；下一次明确启动时才消费授权，后续再次中断必须重新核对。`reported` / `failed` 尝试仍需按原流程审阅并显式重置步骤
- Windows HUD 启动时会只读扫描遗留 `running` 执行记录，并在顶部 `RECOVERY (数量)` 和任务面板显示摘要；点击进入 `STARTUP RECOVERY CENTER` 可逐条审阅。扫描不会自动认定进程死亡、标记中断、授权重试或执行任务；只有主人确认原进程已停止并再次确认后，才会把所选尝试标记为 `interrupted`。重试仍须单独核对外部状态并授权一次。
- `/task-confirm <任务ID> <步骤编号> | <完成证据>`：主人核验真实执行证据后确认步骤完成
- `/task-require <任务ID> <步骤编号> | test_report,file_write,webpage_read,file_batch,file_content,document_delivery,document_structure`：为步骤指定必需证据类型；可单独指定其中一种，也可组合指定
- 模型创建任务时可选提供 `step_evidence_requirements`，按步骤预先声明 `test_report`、`file_write`、`webpage_read`、`file_batch`、`file_content`、`document_delivery` 或 `document_structure` 必需证据；只应为确实需要验收的步骤设置，后续仍按实际执行证据核验
- `/task-verify <任务ID> [步骤编号]`：只读核验最近一次执行尝试；配置了必需证据时，必须逐项满足后才允许进入主人复核
- 自动核验仅确认测试报告、文件哈希和公开网页来源等证据的一致性，不判断任务目标是否完成；最终仍由主人检查并使用 `/task-confirm` 确认
- `/recovery`：从持久化日志恢复未完成的故障调查、最近修复结果和当前会话一致性；同时逐文件重建未完成多文件批次的写入状态，并只读比对当前 SHA-256 与预期/拟议哈希；`write_started_unconfirmed`、冲突或缺失文件需要主人检查，绝不自动重试、回滚或确认任务完成；可用 `/recovery 20` 指定展示数量（1–50）
- `/repairs`：查看最近 20 条修复证据记录；可用 `/repairs 50` 指定 1–100 条
- `/experience AssertionError`：检索历史相似故障和解决状态；只有匹配目标复测通过的历史记录才提供 `verified_solution` 修复步骤，同时保留 `verification_scope`、`full_suite_verified`、`baseline_status` 和 `regression_assessment`，避免把局部测试通过说成完整回归通过；复用前仍须检查当前代码并重新测试
- `/memory 关键词`：搜索最近 20 条上下文之外的持久化历史对话；模型也可以按需调用 `search_memory` 找回旧信息。
- `/knowledge AssertionError`：按故障摘要聚合历史模式、发生次数和已验证修复知识；只有存在实际文件修改且目标复测退出码为 0 的记录才会提供方案，方案同时标明验证范围；未验证故障只显示排查教训，不推导修复步骤
- 模型工具 `create_repair_plan`：根据 `run_tests` 的 failed/timeout JSON 报告及可选历史知识生成只读调查计划，整理失败测试、源码位置、证据和验证顺序；不修改文件、不执行命令，也不把候选原因当作根因
- `/analyze`：静态分析项目模块、类/函数、导入关系、语法问题和待办标记
- `/repair-plan [测试目标]`：运行目标测试；若失败或超时，自动关联历史故障模式并生成只读修复调查计划；若通过则不生成修复计划，不会修改文件
- `/approve-repair 授权码`：主人审阅单文件完整 diff 后的唯一写入入口；执行前重新检查文件 SHA-256 和拟议差异，授权失效或重复使用会拒绝，现有文件写入前自动备份，新文件独占创建且绝不覆盖；随后运行预先审阅的测试目标（单次硬超时 300 秒）
- `/approve-repair-batch 授权码`：主人审阅同一开发任务的全部文件 diff 和统一测试目标后，一次性批准 1–20 个文件；执行前先预检全部目标，任一文件变化则全部不写入；预检通过后逐文件写入并记录生命周期，若中途失败则报告已写入和失败路径，不自动回滚或重试；全部写入后只运行一次指定测试
- `prepare_document_delivery`：独立的文档交付入口，支持 Markdown、TXT、CSV、JSON；模型先生成完整 diff 和一次性授权码，主人可在 Windows HUD 的 `DOCS` 面板审阅完整 diff 并点击“批准并写入”，或在本地终端输入 `/approve-document 授权码`；只有明确批准后才会写入。该流程不套用代码修复批次、不自动运行代码测试；已有文件绑定 SHA-256 并在替换前备份，新文件独占创建且不覆盖。写入成功不代表语义或事实验收通过。 在任务执行中必须同时传入 `task_id` 和 `step_index`（仅限当前步骤正在运行的执行尝试），主人批准后会把写入后哈希复查结果追加到原执行尝试；旧审批不会绑定到更新的任务尝试。
- `verify_file_deliverables`：只读检查最近一次主人批准批次中的文件当前 SHA-256 是否仍与提案一致；区分文件匹配、内容变化、批次未完整写入和测试未通过。该核验不读取或返回文件正文，不判断语义正确性，也不确认任务完成；最终仍需主人使用 `/task-confirm`。
- `file_content` 必需证据：只有当前执行尝试中存在成功的 `verify_file_content_expectation` 工具事件，且该记录仍绑定主人确认标准、最新批准批次和当前文件哈希时，`/task-verify` 才接受字面内容匹配。匹配不等于语义或事实准确性验收。
- `file_batch` 必需证据：`/task-verify` 只在最近一次主人批准批次状态为 verified、且该批次全部文件都有成功的只读 SHA-256 匹配记录时才将其列为可供主人复核的证据；记录带时间戳，仍是历史观察，不代表当前文件永远未变化。
- `document_delivery` 必需证据：`/task-verify` 要求最新文档交付记录能追溯到原始主人批准执行尝试，且写入后 SHA-256 复查与提案一致；它只证明文档文件已交付，不证明内容语义或事实准确性。
- `document_structure` 必需证据：主人必须先在 Windows 任务中心设置路径和必需章节/字段；JARVIS 只读核对 Markdown/TXT 标题、CSV 表头或 JSON 顶层键是否存在，并绑定最新文档交付哈希。它不判断章节内容的语义或事实准确性，也不自动完成任务。
- `/task-file-expect <任务ID> <步骤编号> | <获批文件相对路径> | <必需文本>`：主人为已批准交付文件设置字面文本验收标准；JARVIS 可调用 `verify_file_content_expectation`，仅在最新批次完整且哈希匹配、文件当前哈希仍一致时做不区分大小写/空白归一化子串检查。它不返回文件正文，不判断语义、事实准确性或任务完成；标准变化或批次/文件变化后必须重新核验。
- `prepare_repair_change`：生成单文件待审批提案；修改现有文件使用 `inspect_file` 返回的 SHA-256，新建文件使用 `NEW_FILE`。完整 unified diff 和一次性授权码只暂存、不写入。主人审阅后必须亲自在本地终端输入 `/approve-repair 授权码` 执行。
- `prepare_repair_batch`：将同一开发任务的多个文件修改/新建合并为一个提案，每项包含 `path`、`content`、`expected_sha256`；最多 20 个文件、总内容最多 1 MB、路径不能重复。全部 diff 一次展示，统一绑定测试目标和一次性授权；只有主人在本地终端输入 `/approve-repair-batch 授权码` 才执行。模型工具不暴露直接写入接口。
- 单文件和批次验证均区分 `verified`、`verification_failed`、`verification_timeout`、`verification_error`；指定测试通过只代表 targeted 验证，不代表完整回归通过；只有 `all` 全套测试通过才标记 `full_suite_verified=true`。当前未执行修改前基线测试，因此 `baseline_status=not_run`、`regression_assessment=not_assessed`；失败/超时保留现场和报告，不自动重试或回滚。
- `/test`：运行全部 unittest；`/test test_workspace.py`：只运行指定测试文件；`/test test_workspace.py::TestWorkspace::test_read`：只定位运行指定测试类中的单个方法。每次执行 5 分钟硬超时；失败时输出结构化 JSON 报告，包含失败测试、源码位置、错误摘要、候选原因、证据和下一步；候选原因明确标记为待验证假设。超时报告最后可见测试标记，并区分正在执行/输出截断与已完成；该标记不被误报为完成进度
- `/plan 增加网页搜索能力`：先分析当前项目，再生成具体升级计划；配置模型时由模型结合报告制定，无模型时生成规则模板
- `/workspace`：查看项目工作区目录
- `/read src/jarvis_v2/app.py`：只读查看项目文件
- `/search Brain`：搜索项目文本
- `/time`：直接查看时间
- `/calc 1 + 2 * 3`：直接计算
- `/upgrade 希望增加网页搜索能力`：生成升级提案
- `/exit`：退出

数据默认保存在 Windows 用户目录下的 `.jarvis-v2` 文件夹中。需要自定义位置时，可在启动前设置 `JARVIS_HOME`：

```powershell
$env:JARVIS_HOME="$env:USERPROFILE\\.jarvis-v2"
py -3.11 -m jarvis_v2
```

该目录保存 SQLite 对话记忆及修复记录；请定期备份整个目录。更改 `JARVIS_HOME` 会切换到另一个数据目录，不会自动搬迁旧数据。修复证据追加写入 `repair-records.jsonl`：记录文件检查/修改前后的 SHA-256、备份位置、测试摘要和单次修复闭环摘要（含修复 ID 与验证状态），不保存被检查文件的源代码全文或完整测试输出。可通过 `/repairs` 查看最近记录；`/recovery` 会从 JSONL 日志和活动会话文件重建未完成问题及最近修复结果，程序重启后仍可恢复调查上下文，但不会自动继续写入或执行。

## 当前阶段说明

模型可调用时间、计算器、工作区读取/搜索工具、项目静态分析和受限 unittest。单文件和多文件变更都必须先生成完整 diff 并等待主人审批：单文件使用 `prepare_repair_change` / `/approve-repair`；同一开发任务涉及多个文件时使用 `prepare_repair_batch` / `/approve-repair-batch`。 独立文档输出使用 `prepare_document_delivery` / `/approve-document`，支持 Markdown、TXT、CSV、JSON，单独审批并写入，不自动运行代码测试。已有文件绑定 SHA-256 并在写入前备份；新文件使用独占创建，目标已存在时拒绝覆盖。批次先预检全部文件，再逐文件写入；中途失败保留现场并报告部分写入，不自动回滚或重试。只允许工作区内规范相对路径，不允许符号链接、隐藏目录、依赖/构建目录或工作区外路径；新文件父目录必须已存在。模型本身不能直接写文件，也不能通过工具调用模拟主人授权。测试执行仅调用当前 Python 解释器的 unittest，不能传入任意 shell 命令；单次运行超过 5 分钟即判定 timeout 异常，不算通过，并保留退出码、耗时和末尾输出；失败时提取测试名、工作区内 traceback 源码位置，并读取对应位置附近的有限只读源码片段；超时则报告最后可见测试标记，并区分正在执行/输出截断与已完成。结构化报告中的候选原因仅是待验证假设，不会冒充已确认根因；报告保留本次输出末尾用于后续定位。诊断线索仅辅助定位，不会自动推断或掩盖根因。失败后可继续只读检查相关文件；未经主人明确要求，不会自动修改代码。

## 项目代码理解

默认把启动 JARVIS 时所在目录作为工作区；也可以在 PowerShell 中指定：

```powershell
$env:JARVIS_WORKSPACE="D:\Projects\MyApp"
py -3.11 -m jarvis_v2
```

JARVIS 可以查看工作区顶层结构、读取和检查 UTF-8 文本文件（检查结果包含 SHA-256）、搜索代码，并静态分析 Python 项目模块、符号、导入关系和语法问题。项目静态分析不会执行项目代码；文件修改需主人明确要求，并通过备份与 SHA-256 校验；会跳过常见依赖/构建目录，并限制单文件读取大小。建议在项目根目录启动，或设置 JARVIS_WORKSPACE。
