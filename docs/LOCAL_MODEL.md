# 使用本地 Ollama 模型

先安装 [Ollama](https://ollama.com/download/windows)，启动 Ollama，然后下载模型。

```powershell
ollama pull qwen3.5:4b
```

在 JARVIS 项目根目录运行以下命令。启动器默认使用 `qwen3.5:4b` 和本机端口 11434。

```powershell
.\.venv\Scripts\python.exe -m jarvis_v2.local_launcher --check
.\.venv\Scripts\python.exe -m jarvis_v2.local_launcher --data-dir "$env:USERPROFILE\Documents\Codex\jarvis-v2-data"
```

第二条命令启动桌面版。命令行版可增加 `--cli`。如已下载其他模型，可使用 `--model 模型名`，端口可用 `--port 端口号` 指定。

`--check` 只读取本地模型列表。启动器不会安装 Ollama、下载模型或更改系统设置。模型未就绪时会提示所需操作。`--data-dir` 可省略，此时沿用已有的 `JARVIS_HOME` 或程序默认目录。使用原有数据时请指定原来的目录。

模型能否正确调用 JARVIS 工具还取决于模型及其运行表现。首次连接后可点击桌面端的 MODEL TEST 验证基本对话。

桌面版也可通过顶部的“本地模型”按钮填写模型名和端口。保存后重启 JARVIS 即可加载配置，配置保存在当前 JARVIS 数据目录的 `local-model.json`。如果启动时设置了模型地址或名称环境变量，环境变量优先。使用已有数据目录时请保持 `JARVIS_HOME` 一致。
