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
- `/model-test`：由主人主动发起一次最小模型请求，验证连接和响应；未配置模型时不会发送网络请求，启动时也不会自动探测
- `/tasks`、`/task-show <任务ID>`、`/task-resume <任务ID>`：查看和恢复本地持久化任务
- `/task-work <任务ID>`：仅执行当前一个未完成步骤；执行报告不会自动标记完成，需主人核验
- 若上次步骤已有 `reported` 或 `failed` 尝试但尚未核验，JARVIS 会停止自动重试。确认允许重试后，主人可用 `/task-step <任务ID> <步骤编号> pending` 显式重置，再运行 `/task-work`；若遗留尝试仍为 `running`，必须先核对副作用并使用 `/task-attempt-interrupt` 结案
- `/task-confirm <任务ID> <步骤编号> | <完成证据>`：主人核验真实执行证据后确认步骤完成
- `/task-require <任务ID> <步骤编号> | test_report,file_write`：为步骤指定必需证据类型；可单独指定其中一种，也可同时指定两种
- `/task-verify <任务ID> [步骤编号]`：只读核验最近一次执行尝试；配置了必需证据时，必须逐项满足后才允许进入主人复核
- 自动核验仅确认测试报告与文件哈希等证据的一致性，不判断任务目标是否完成；最终仍由主人检查并使用 `/task-confirm` 确认
- `/recovery`：从持久化日志恢复未完成的故障调查、最近修复结果和当前会话一致性；重启后可继续调查，不自动修改文件；可用 `/recovery 20` 指定展示数量（1–50）
- `/repairs`：查看最近 20 条修复证据记录；可用 `/repairs 50` 指定 1–100 条
- `/experience AssertionError`：检索历史相似故障和解决状态；只有匹配目标复测通过的历史记录才提供 `verified_solution` 修复步骤，同时保留 `verification_scope`、`full_suite_verified`、`baseline_status` 和 `regression_assessment`，避免把局部测试通过说成完整回归通过；复用前仍须检查当前代码并重新测试
- `/memory 关键词`：搜索最近 20 条上下文之外的持久化历史对话；模型也可以按需调用 `search_memory` 找回旧信息。
- `/knowledge AssertionError`：按故障摘要聚合历史模式、发生次数和已验证修复知识；只有存在实际文件修改且目标复测退出码为 0 的记录才会提供方案，方案同时标明验证范围；未验证故障只显示排查教训，不推导修复步骤
- 模型工具 `create_repair_plan`：根据 `run_tests` 的 failed/timeout JSON 报告及可选历史知识生成只读调查计划，整理失败测试、源码位置、证据和验证顺序；不修改文件、不执行命令，也不把候选原因当作根因
- `/analyze`：静态分析项目模块、类/函数、导入关系、语法问题和待办标记
- `/repair-plan [测试目标]`：运行目标测试；若失败或超时，自动关联历史故障模式并生成只读修复调查计划；若通过则不生成修复计划，不会修改文件
- `/approve-repair 授权码`：主人审阅完整 diff 后的唯一写入入口；执行前重新检查原文件 SHA-256 和拟议差异，授权失效或重复使用会拒绝，成功写入自动备份，并运行预先审阅的测试目标（单次硬超时 300 秒）
- `prepare_repair_change`：根据当前文件 SHA-256 生成完整 unified diff 和一次性授权码，只暂存、不写入。主人审阅完整差异后，必须亲自在 JARVIS 本地终端输入 `/approve-repair 授权码` 才执行；授权绑定原文件哈希、拟议内容和差异，只能使用一次。模型工具不暴露直接写入接口。预览时同时指定验证目标（默认 `all`）；优先选精确测试方法。审批执行后自动备份、写入并运行该目标。测试通过才标记 `verified`；同时区分 `verification_scope=targeted`（指定测试通过，不代表完整回归通过）与 `full_suite`（仅 `all` 全套测试通过才标记 `full_suite_verified=true`）。当前未执行修改前基线测试，因此 `baseline_status=not_run`、`regression_assessment=not_assessed`，不会声称已证明没有引入新失败；失败/超时则标记未验证，保留现场和报告，不自动重试或回滚。失败或超时后会自动生成只读 `follow_up_plan`，汇总错误、失败测试、源码位置和历史模式，计划不会授权或执行下一次写入。每次修复另写入一条 `repair_execution_completed` 记录，关联路径、前后 SHA-256、备份、验证目标、退出码和诊断摘要。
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

模型可调用时间、计算器、工作区读取/搜索工具。主人明确要求修改时，JARVIS 先调用 `inspect_file` 获取内容和精确 SHA-256，再调用 `prepare_repair_change` 生成待审阅差异和一次性授权码；模型本身不能直接写文件。只有主人在本地终端输入 `/approve-repair 授权码`，程序才会重新校验文件哈希和差异、备份原文件并原子替换，随后运行审阅时指定的测试目标（单次最多 300 秒）；不支持新建文件、符号链接、隐藏目录、依赖目录或工作区外路径。它不能因此直接操作 Windows 或运行任意命令。测试执行仅调用当前 Python 解释器的 unittest，不能传入任意 shell 命令；单次运行超过 5 分钟即判定 timeout 异常，不算通过，并保留退出码、耗时和末尾输出；失败时提取测试名、工作区内 traceback 源码位置，并读取对应位置附近的有限只读源码片段；超时则报告最后可见测试标记，并区分正在执行/输出截断与已完成。结构化报告中的候选原因仅是待验证假设，不会冒充已确认根因；报告保留本次输出末尾用于后续定位。诊断线索仅辅助定位，不会自动推断或掩盖根因。失败后可继续只读检查相关文件；未经主人明确要求，不会自动修改代码。

## 项目代码理解

默认把启动 JARVIS 时所在目录作为工作区；也可以在 PowerShell 中指定：

```powershell
$env:JARVIS_WORKSPACE="D:\Projects\MyApp"
py -3.11 -m jarvis_v2
```

JARVIS 可以查看工作区顶层结构、读取和检查 UTF-8 文本文件（检查结果包含 SHA-256）、搜索代码，并静态分析 Python 项目模块、符号、导入关系和语法问题。项目静态分析不会执行项目代码；文件修改需主人明确要求，并通过备份与 SHA-256 校验；会跳过常见依赖/构建目录，并限制单文件读取大小。建议在项目根目录启动，或设置 JARVIS_WORKSPACE。
