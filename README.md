# DeepSeek Helper（Antigravity 插件）

这是一个专为 Google Antigravity 打造的零依赖插件，让你不用折腾环境，就能随时在对话中把 DeepSeek 叫出来帮忙回答问题、查 Bug、审代码、写方案或做深度推理。

## 安装方法

### 方式 1：一行命令通过 `agy` 安装（推荐）
在已安装 `agy` 的终端（Windows PowerShell / macOS / Linux）运行：
```bash
agy plugin install https://github.com/guangdexingfang/deepseek-helper
```
随后在桌面版 Antigravity App 的 `Customizations -> Installed`（或在命令行执行 `agy` 后输入 `/plugin`）启用 **DeepSeek Helper**，按提示填入一次你的 `DEEPSEEK_API_KEY` 即可永久使用。

> 注：插件内置的 MCP 服务默认使用 Node.js 18+；如果本机没装 Node.js、只装了 Python 3.10+，安装后运行一次 `scripts/install_local.ps1`（Windows）即可自动切换成 Python 版 MCP 服务。

### 方式 2：Windows 一键脚本离线安装
1. 下载本仓库代码并解压；
2. 右键使用 PowerShell 运行 `scripts\install_local.ps1`；
3. 重启桌面版 Antigravity App，开启 **DeepSeek Helper** 并填入 DeepSeek API Key。

## 包含能力
- **MCP 工具**（`deepseek_ask`、`deepseek_code_review`、`deepseek_list_models`）：支持 `none` / `low` / `high` / `max` 四档思考深度、附带本地文本文件审查、SSE 流式读取与耗时/费用统计。
- **内置技能 `/deepseek`**：支持在对话中直接通过 `/deepseek ...` 或中文自然语言（如“让 DeepSeek 帮我…”）触发调用。
