---
name: deepseek
description: >-
  调用 DeepSeek 模型帮忙问答、代码审查、翻译、润色或深度推理（支持 none/low/high/max 四档思考与查询可用模型）。
  当用户输入 `/deepseek`、说“用 DeepSeek”、“让 DeepSeek 帮我”、“叫 DeepSeek 看看”、“问一下 DeepSeek”，
  或要求用 DeepSeek 交叉审查代码与文案时激活本技能。
---

# DeepSeek 助手 (`/deepseek`)

这个技能让你可以直接在 Antigravity 对话中随时调动 DeepSeek 模型当副手（既支持桌面端自动加载的 MCP 工具，也支持网页/云端远程容器直接脚本调用）。

---

## 执行路径选择（优先走最快路径）

### 路径 A：如果当前会话已挂载 `deepseek-helper` 的 MCP 工具（桌面端常见）
若当前工具列表中可见 `deepseek_ask`、`deepseek_code_review` 或 `deepseek_list_models`（或带 `deepseek-helper_deepseek_` 前缀的同名工具）：
- **普通问答/推理**：直接调用 `deepseek_ask`
- **代码或 Diff 审查**：直接调用 `deepseek_code_review`
- **查询可用模型**：直接调用 `deepseek_list_models`

### 路径 B：云端 / 远程会话或未挂载 MCP 工具时（通过随技能打包的零依赖脚本调用）

1. **定位本地辅助脚本（若不在默认路径则自动释放）**：
   - 先检查 `~/.gemini/config/plugins/deepseek-helper/scripts/deepseek_cli.py`（或插件安装目录 `scripts/deepseek_cli.py`）是否存在；
   - 若不存在（例如新开的云端容器），检查 `/tmp/deepseek_cli.py`；若仍不存在，立即调用 `get_skill_resources(name="deepseek", filenames=["scripts/deepseek_cli.py"])` 读取脚本内容并写入 `/tmp/deepseek_cli.py`。
2. **安全检查 API Key（绝不打印密钥本身）**：
   - 用 `python3 -c 'import os; print(bool(os.environ.get("DEEPSEEK_API_KEY_RAW") or os.environ.get("DEEPSEEK_API_KEY")))'` 判断环境里是否已有密钥。
   - 若返回 `False`，再检查 `~/.config/deepseek/api_key` 是否存在；若全都没有，**不要执行模型调用**，直接独占一行输出安全凭证卡片请用户填写，然后停止等待用户回复：
     `<credential-card kind="raw_secret" label="DeepSeek API Key" env-var="DEEPSEEK_API_KEY_RAW" reason="调用 DeepSeek 官方 API (api.deepseek.com)"></credential-card>`
3. **自动匹配思考强度 (`--effort`)**：
   - 除非用户点名了档位，按以下经验自动选最合适的思考档位：
     - `none`（最快，约 1–2 秒）：翻译、润色、简单改写、格式转换、快速问答、基础播报；
     - `low`：轻度思考、日常脚本与常规问题；
     - `high`（**默认推荐**）：代码审查、排错分析、方案对比、一般逻辑推理；
     - `max`（深度慢思考，耗时数十秒到两分钟）：高难度数学/算法推导、硬核架构审查、复杂交叉验证。
   - **重要提示**：对带有明确计算结果的确定性任务（例如精确数值计算、规则校验与项目门禁），DeepSeek 仅作为辅助或第二意见参考，**不能替代仓内确定性算法与门禁规则结论**。
4. **运行调用（避免泄露密钥、长文本用临时文件传入）**：
   - 查询模型列表：`python3 <cli_path> --list-models`
   - 普通提问：`python3 <cli_path> --effort <effort> --prompt "<问题>"`（若问题较长含特殊符号，先写入 `/tmp/ds_prompt.txt` 再传 `--prompt-file /tmp/ds_prompt.txt`）
   - 附带仓库文件审查：加 `--file <文件路径>`（可多次传 `--file`），例如：
     `python3 <cli_path> --effort high --file <path> --prompt "请指出潜在 Bug、边界问题与修改建议"`
   - 若用户明确说“把 DeepSeek 思考过程也发出来”，加上 `--show-thinking`。
   - 需要程序化读取统计信息时可加 `--json`。
5. **汇报规范**：
   - 用简洁的简体中文把 DeepSeek 的完整答复清晰呈现给用户（如果发现 DeepSeek 回复中有明显脱离本地源码的臆测，主动顺手点破提醒）。
   - 在结尾附带一行紧凑信息：`模型 / 思考档位 / 耗时 / token 消耗 / 预估费用（美元）`（来自脚本 stderr 输出）。
   - 严禁在对话、日志或文件中打印 API Key 明文。
