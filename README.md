# PROJECT JARVIS V2

**一个以自我进化为核心能力、由主人掌握方向和控制权的私人智能体。**

最高开发原则：**快速实现能落地的大脑和手脚，持续获得新能力、持续升级自己。** 不把项目变成长期围绕 CI、测试或治理文档空转的工程。测试只用于保护真实交付。

## 当前目标：第一个可运行的 JARVIS

- **Brain**：可插拔的大脑接口；支持 OpenAI-compatible Chat Completions API，也能在未配置模型时以本地演示模式启动。
- **Memory**：SQLite 持久化对话记忆。
- **Body**：可注册、可审计的工具；首批提供时间和安全计算器。
- **Evolution**：把改进想法转成升级提案；后续逐步增加代码生成、隔离测试、审批、部署和回滚。
- **Core**：统一协调大脑、记忆、工具和升级流程；主人保留最终控制权。

## 快速启动

需要 Python 3.11+，无第三方依赖：

```bash
python -m jarvis_v2
```

在仓库根目录运行：

```bash
python -m pip install -e .
jarvis
```

未配置模型时会进入本地演示模式。接入兼容 Chat Completions 的模型时，设置：

- `JARVIS_MODEL_BASE_URL`：供应商提供的 API base URL，通常包含 `/v1`，程序会在后面追加 `/chat/completions`
- `JARVIS_MODEL_NAME`：模型名称
- `JARVIS_MODEL_API_KEY`：密钥（只从环境变量读取，不写入仓库；仅在服务需要时设置）
- `JARVIS_MODEL_TIMEOUT`：请求超时秒数，可选，默认 60，范围 1–300

例如 macOS/Linux：

```bash
export JARVIS_MODEL_BASE_URL="https://your-provider.example/v1"
export JARVIS_MODEL_NAME="your-model"
export JARVIS_MODEL_API_KEY="your-key"
jarvis
```

Windows PowerShell：

```powershell
$env:JARVIS_MODEL_BASE_URL="https://your-provider.example/v1"
$env:JARVIS_MODEL_NAME="your-model"
$env:JARVIS_MODEL_API_KEY="your-key"
jarvis
```

配置模型不会自动产生费用；只有用户配置并启动对话后才会发出请求。请自行确认供应商、价格和额度。JARVIS 不会自动探测或调用任何供应商。

## 首批命令

- 直接输入文字：与 JARVIS 对话
- `/help`：查看命令
- `/status`：查看模型配置状态、记忆位置和可用工具（不发起网络请求）
- `/time`：调用时间工具
- `/calc 1 + 2 * 3`：调用安全计算器
- `/upgrade <想增加的能力>`：生成升级提案，不会修改或部署代码
- `/exit`：退出

数据默认保存在用户目录 `~/.jarvis-v2/`。

## 进化安全边界

JARVIS 可以自主分析、规划和准备升级提案。对生产代码的写入、执行、部署、权限扩张和外部服务接入，必须经过主人明确授权；升级必须具备隔离验证和回滚方案。模型输出不是权限凭证。

## 开发原则

1. 每次迭代优先交付一个可运行、可感知的新能力。
2. 先做真实大脑和真实手脚，再逐步增强自主进化。
3. 模型可替换，Core 不依赖单一供应商。
4. 先小步验证，不堆复杂框架；CI 保持轻量。
5. 旧项目 `PROJECT-JARVIS` 仅作为经验和可选代码来源，不作为 V2 的架构模板。
