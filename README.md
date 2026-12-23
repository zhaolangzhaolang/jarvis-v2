# PROJECT JARVIS V2

**一个以自我进化为核心能力、由主人掌握方向和控制权的私人智能体。**

当前阶段优先：**先在 Windows 上跑起来，让大脑能调用真实工具完成小任务。** 暂时保持轻量，不为治理和测试堆复杂框架；后续由 JARVIS 逐步增强自身能力。

## 当前能力

- **Brain**：可插拔 OpenAI-compatible Chat Completions 模型接口。
- **Memory**：SQLite 持久化对话记忆；模型可搜索最近上下文之外的历史对话，重启后仍可检索。
- **Body**：模型可按需调用时间、计算器、项目文件读取/检查/搜索/备份式修改、Python 静态分析和受限测试执行工具。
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
- `/recovery`：从持久化日志恢复未完成的故障调查、最近修复结果和当前会话一致性；重启后可继续调查，不自动修改文件。 恢复报告同时展示最近最多 100 条批次生命周期事件、最近一次验证结果及失败测试摘要；若缺少 verification_completed 事件，会明确标记验证证据缺失，不推断测试通过。 批次恢复报告还会按当前哈希状态生成只读调查分析，区分已匹配提案、仍匹配原始状态、冲突、缺失和不可安全读取，并按风险排序建议优先调查项；即使所有文件都匹配提案，也不会推断整个批次成功，仍需核对测试验证证据。批次可用 `/recovery-review` 记录整体核对，或用 `/recovery-file-review <批次ID> | <相对路径> | <accept_current|investigate|reproposal_required> | <核对说明>` 逐文件处置；`accept_current` 只接受无冲突且可安全读取的哈希状态，并绑定当前文件快照。全部文件核对通过后，用 `/recovery-link-review <批次ID>` 将证据关联到原任务步骤。`/task-resume` 会展示当前步骤的恢复门禁；`/task-work` 会阻止未核对、冲突、过期或尚未关联证据的恢复批次，避免重复执行。门禁通过仅表示主人核对证据仍有效，不代表写入成功或任务完成；最终仍需主人使用 `/task-confirm`。 `/task-show` 还会只读比对恢复批次的验证结果、文件写入/哈希状态、主人核对快照与任务步骤，报告验证缺失/失败/超时、部分写入、核对过期、任务关联缺失及步骤提前完成等不一致；不修改任务、不重试、不回滚。任务中的核对关联采用追加版本历史，不覆盖旧证据；`/task-show <任务ID>` 会显示每个批次的核对版本、时间及其相对于当前恢复快照的有效性，过期版本保留追溯但不会作为当前恢复门禁依据。
- `/repairs`：查看最近 20 条修复证据记录；可用 `/repairs 50` 指定 1–100 条
- `/experience AssertionError`：检索历史相似故障和解决状态；只有匹配目标复测通过的历史记录才提供 `verified_solution` 修复步骤，同时保留 `verification_scope`、`full_suite_verified`、`baseline_status` 和 `regression_assessment`，避免把局部测试通过说成完整回归通过；复用前仍须检查当前代码并重新测试
- `/memory 关键词`：搜索最近 20 条上下文之外的持久化历史对话；模型也可以按需调用 `search_memory` 找回旧信息。
- `/knowledge AssertionError`：按故障摘要聚合历史模式、发生次数和已验证修复知识；只有存在实际文件修改且目标复测退出码为 0 的记录才会提供方案，方案同时标明验证范围；未验证故障只显示排查教训，不推导修复步骤
- 模型工具 `create_repair_plan`：根据 `run_tests` 的 failed/timeout JSON 报告及可选历史知识生成只读调查计划，整理失败测试、源码位置、证据和验证顺序；不修改文件、不执行命令，也不把候选原因当作根因
- `/analyze`：静态分析项目模块、类/函数、导入关系、语法问题和待办标记
- `/repair-plan [测试目标]`：运行目标测试；若失败或超时，自动关联历史故障模式并生成只读修复调查计划；若通过则不生成修复计划，不会修改文件
- `/approve-repair 授权码`：主人审阅完整 diff 后的唯一写入入口；执行前重新检查原文件 SHA-256 和拟议差异，授权失效或重复使用会拒绝，成功写入自动备份，并运行预先审阅的测试目标（单次硬超时 300 秒）
- `prepare_repair_change`：生成单文件待审批提案。修改现有文件时使用 `inspect_file` 返回的 SHA-256；新建文件时 `expected_sha256` 使用 `NEW_FILE`。完整 unified diff 和一次性授权码只暂存、不写入；主人审阅后必须亲自在 JARVIS 本地终端输入 `/approve-repair 授权码` 才执行。新建文件仅允许工作区内规范相对路径、已存在的父目录，不覆盖已有文件，也不自动创建目录；现有文件修改会先备份。授权绑定操作类型、原文件哈希（修改时）、拟议内容、diff 和测试目标，只能使用一次。模型工具不暴露直接写入接口。测试目标支持 `all`、单个 `test_*.py` 或 `test_file.py::TestClass::test_method`；测试通过才标记 `verified`，并区分 `targeted` 与 `full_suite`，只有 `all` 全套测试通过才标记 `full_suite_verified=true`。当前未执行修改前基线测试，因此 `baseline_status=not_run`、`regression_assessment=not_assessed`；失败/超时保留现场和报告，不自动重试或回滚。失败或超时后会生成只读 `follow_up_plan`，不会授权或执行下一次写入。修复记录关联路径、前后 SHA-256、备份（新文件无原文件备份）、验证目标和结果。
- `prepare_repair_batch`：把同一开发任务的 1–20 个文件合并为一个提案，支持同时修改已有文件和新建文件；每项包含 `path`、`content`、`expected_sha256`（新文件为 `NEW_FILE`，修改文件为 `inspect_file` 返回的 SHA-256），批次内容总量上限 1 MB。JARVIS 先校验完整参数和路径唯一性，再生成所有文件的完整 diff；预览只读，不写入。主人审阅全部 diff 和统一测试目标后，必须在本地终端输入 `/approve-repair-batch 授权码`。执行前会重新检查每个文件的当前状态、拟议内容、diff 和操作类型；任一预检失败则不写入任何文件。通过后逐文件写入，修改文件自动备份，新文件独占创建且不覆盖现有文件；中途失败会报告已写入文件和失败路径，保留现场，不自动回滚或重试。全部写入后只运行一次选定测试，并逐文件记录摘要；测试结果区分 `verified`、`verification_timeout`、`verification_failed`、`verification_error` 等状态。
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

模型可调用时间、计算器、工作区读取/搜索工具，以及项目静态分析和受限 unittest。文件修改和新建均必须经过主人审批：单文件使用 `prepare_repair_change`，跨文件同一任务优先使用 `prepare_repair_batch`；模型只生成预览，不拥有直接写入权限。单文件通过 `/approve-repair` 执行，批次通过 `/approve-repair-batch` 执行。已有文件修改前检查 SHA-256 并自动备份；新文件使用独占创建，目标已存在时拒绝覆盖。仅允许工作区内规范相对路径，不允许符号链接、隐藏目录、依赖/构建目录或工作区外路径；新文件父目录必须已存在。它不能因此直接操作 Windows 或运行任意命令。测试执行仅调用当前 Python 解释器的 unittest，不能传入任意 shell 命令；单次运行超过 5 分钟即判定 timeout 异常，不算通过，并保留退出码、耗时和末尾输出；失败时提取测试名、工作区内 traceback 源码位置，并读取对应位置附近的有限只读源码片段；超时则报告最后可见测试标记，并区分正在执行/输出截断与已完成。结构化报告中的候选原因仅是待验证假设，不会冒充已确认根因；报告保留本次输出末尾用于后续定位。诊断线索仅辅助定位，不会自动推断或掩盖根因。验证失败后保留现场并提供只读调查线索，不自动重试、回滚或部署。

## 项目代码理解

默认把启动 JARVIS 时所在目录作为工作区；也可以在 PowerShell 中指定：

```powershell
$env:JARVIS_WORKSPACE="D:\Projects\MyApp"
py -3.11 -m jarvis_v2
```

JARVIS 可以查看工作区顶层结构、读取和检查 UTF-8 文本文件（检查结果包含 SHA-256）、搜索代码，并静态分析 Python 项目模块、符号、导入关系和语法问题。项目静态分析不会执行项目代码；文件修改需主人明确要求，并通过备份与 SHA-256 校验；会跳过常见依赖/构建目录，并限制单文件读取大小。建议在项目根目录启动，或设置 JARVIS_WORKSPACE。

## Development Loop 状态

`/task-show <任务ID>` 会只读评估每个步骤的开发闭环状态：`planned`、`awaiting_owner_approval`、`approved`、`executing`、`verifying`、`verified`、`verification_failed`、`verification_timeout`、`partial_write`、`blocked` 或 `needs_recovery`。评估只使用持久化步骤、获批修复结果和未完成恢复批次证据；计划和批准不会被当作执行，缺少测试通过及零退出码证据不会标记为 verified。该状态评估只读，不修改任务、不批准提案、不触发执行或自动重试；步骤完成仍需主人核验并使用 `/task-confirm`。
