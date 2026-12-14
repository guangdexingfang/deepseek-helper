#Requires -Version 5.1
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PluginSource = Split-Path -Parent $ScriptDir
$TargetRoot = Join-Path $env:USERPROFILE ".gemini\config\plugins"
$TargetDir = Join-Path $TargetRoot "deepseek-helper"

Write-Host "=== 正在安装 DeepSeek Helper 到本地 Antigravity ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $TargetRoot | Out-Null
if (Test-Path $TargetDir) {
    Remove-Item -Recurse -Force $TargetDir
}
Copy-Item -Recurse -Force $PluginSource $TargetDir

$McpPath = Join-Path $TargetDir "mcp_config.json"
$McpObj = Get-Content -Raw -Encoding UTF8 $McpPath | ConvertFrom-Json

$UseNode = $false
$NodeCmd = Get-Command node -ErrorAction SilentlyContinue
if ($NodeCmd) {
    try {
        $NodeVer = (& node -v).Trim() -replace '^v', ''
        $Major = [int]($NodeVer.Split('.')[0])
        if ($Major -ge 18) {
            $UseNode = $true
            Write-Host "[OK] 检测到 Node.js v$NodeVer，将使用 Node MCP 服务。" -ForegroundColor Green
        }
    } catch {}
}

if (-not $UseNode) {
    $PyCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $PyCmd) {
        $PyCmd = Get-Command python3 -ErrorAction SilentlyContinue
    }
    if ($PyCmd) {
        $McpObj.mcpServers.deepseek.command = $PyCmd.Source
        $McpObj.mcpServers.deepseek.args = @('${PLUGIN_ROOT}/scripts/deepseek_mcp_server.py')
        Write-Host "[OK] 未检测到 Node 18+，已自动切换为 Python MCP 服务 ($($PyCmd.Source))。" -ForegroundColor Yellow
    } else {
        $PyLauncher = Get-Command py -ErrorAction SilentlyContinue
        if ($PyLauncher) {
            $McpObj.mcpServers.deepseek.command = "py"
            $McpObj.mcpServers.deepseek.args = @('-3', '${PLUGIN_ROOT}/scripts/deepseek_mcp_server.py')
            Write-Host "[OK] 未检测到 Node 18+，已自动切换为 Python Launcher (py -3)。" -ForegroundColor Yellow
        } else {
            Write-Host "[警告] 未找到 Node 18+ 或 Python 3，请先安装其中之一后重跑本脚本。" -ForegroundColor Red
            exit 1
        }
    }
    $McpJson = $McpObj | ConvertTo-Json -Depth 10
    [System.IO.File]::WriteAllText($McpPath, $McpJson + "`n", [System.Text.UTF8Encoding]::new($false))
}

Write-Host ""
Write-Host "安装完成！目标路径: $TargetDir" -ForegroundColor Green
Write-Host "下一步傻瓜式启用步骤：" -ForegroundColor Cyan
Write-Host "1. 完全关闭并重新打开桌面版 Antigravity App。"
Write-Host "2. 点击左侧 Plugins / Customizations -> Installed，找到 DeepSeek Helper 并打开开关。"
Write-Host "3. 在弹出的设置框粘贴你的 DeepSeek API Key（sk- 开头），保存即可。"
Write-Host "4. 以后在任何对话直接输入 /deepseek 或说“让 DeepSeek 帮我...”就能调用！"
