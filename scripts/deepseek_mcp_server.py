#!/usr/bin/env python3
"""Zero-dependency DeepSeek MCP stdio server (Python 3.10+ fallback)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deepseek_cli import (  # noqa: E402
    DEFAULT_MODEL,
    call_deepseek_chat,
    list_models,
    resolve_api_key,
    sanitize_error,
)

TOOLS = [
    {
        "name": "deepseek_ask",
        "description": "向 DeepSeek 模型提问、翻译、重写或分析问题，可选附带本地文本文件（支持 none/low/high/max 四档思考）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "发送给 DeepSeek 的具体问题或任务指令"},
                "model": {"type": "string", "description": "模型 ID，默认 deepseek-flash", "default": "deepseek-flash"},
                "reasoning_effort": {
                    "type": "string",
                    "enum": ["none", "low", "high", "max"],
                    "description": "思考深度：none（最快）/ low / high（默认）/ max（最深推理）",
                    "default": "high",
                },
                "system_prompt": {"type": "string", "description": "可选系统设定提示词"},
                "file_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选附带的本地代码或文本文件路径列表",
                },
                "show_thinking": {
                    "type": "boolean",
                    "description": "是否在结果中附带 DeepSeek 内部思考过程",
                    "default": False,
                },
                "max_tokens": {"type": "integer", "description": "可选最大输出 token 上限"},
                "timeout_sec": {"type": "integer", "description": "请求超时时间（秒），默认 360", "default": 360},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "deepseek_code_review",
        "description": "请 DeepSeek 审查指定代码文件或 diff 片段，输出潜在 Bug、边界条件、性能与安全性建议。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要审查的本地代码文件路径列表",
                },
                "code_or_diff": {"type": "string", "description": "直接粘贴的代码片段或 git diff 内容"},
                "focus": {
                    "type": "string",
                    "description": "重点审查方向",
                    "default": "全面审查潜在 Bug、边界条件、性能与安全性",
                },
                "model": {"type": "string", "description": "模型 ID，默认 deepseek-flash", "default": "deepseek-flash"},
                "reasoning_effort": {
                    "type": "string",
                    "enum": ["none", "low", "high", "max"],
                    "description": "思考深度，代码审查推荐 high 或 max",
                    "default": "high",
                },
            },
        },
    },
    {
        "name": "deepseek_list_models",
        "description": "查询当前 DeepSeek API 密钥可用模型列表。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def format_result_text(res: dict[str, Any], show_thinking: bool = False) -> str:
    parts: list[str] = []
    if res.get("warnings"):
        parts.append("[警告]\n" + "\n".join(f"- {w}" for w in res["warnings"]))
    if show_thinking and res.get("reasoning_content"):
        parts.append(f"[DeepSeek 思考过程]\n{res['reasoning_content'].strip()}")
    parts.append(res["content"].strip())
    t = res["telemetry"]
    parts.append(
        f"---\n[DeepSeek] model={res['model']} | effort={res['reasoning_effort']} | "
        f"latency={res['latency_sec']}s(ft={res['first_token_sec']}s) | finish={res['finish_reason']} | "
        f"tokens(in={t['cache_hit_tokens']}+{t['cache_miss_tokens']}, comp={t['completion_tokens']}, reas={t['reasoning_tokens']}) | "
        f"est_peak=${t['peak_usd']:.5f} offpeak=${t['offpeak_usd']:.5f}"
    )
    return "\n\n".join(parts)


def handle_tool_call(params: dict[str, Any] | None) -> dict[str, Any]:
    p = params or {}
    name = p.get("name")
    args = p.get("arguments") or {}
    api_key = resolve_api_key()
    if not api_key:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "未检测到 DeepSeek API Key：请在 Antigravity 插件设置中填入 DEEPSEEK_API_KEY，"
                        "或配置环境变量 DEEPSEEK_API_KEY_RAW / DEEPSEEK_API_KEY，或写入 ~/.config/deepseek/api_key。"
                    ),
                }
            ],
            "isError": True,
        }

    try:
        if name == "deepseek_ask":
            prompt = str(args.get("prompt") or "").strip()
            if not prompt:
                return {"content": [{"type": "text", "text": "参数 prompt 不能为空。"}], "isError": True}
            res = call_deepseek_chat(
                api_key=api_key,
                prompt=prompt,
                model=str(args.get("model") or DEFAULT_MODEL),
                reasoning_effort=str(args.get("reasoning_effort") or "high"),
                system_prompt=str(args.get("system_prompt") or ""),
                file_paths=list(args.get("file_paths") or []),
                max_tokens=args.get("max_tokens"),
                timeout=int(args.get("timeout_sec") or 360),
            )
            return {
                "content": [{"type": "text", "text": format_result_text(res, bool(args.get("show_thinking")))}],
                "isError": False,
            }

        if name == "deepseek_code_review":
            file_paths = list(args.get("file_paths") or [])
            code_or_diff = str(args.get("code_or_diff") or "").strip()
            if not file_paths and not code_or_diff:
                return {"content": [{"type": "text", "text": "请至少提供 file_paths 或 code_or_diff 之一。"}], "isError": True}
            focus = str(args.get("focus") or "全面审查潜在 Bug、边界条件、性能与安全性").strip()
            review_prompt = (
                f"请作为资深软件工程师使用简体中文进行代码审查。\n重点关注：{focus}\n"
                "请按“严重问题 -> 次要隐患 -> 优化建议”输出，明确指出文件名/行号与具体改法。\n"
                + (f"\n待审查代码或 Diff：\n```\n{code_or_diff}\n```" if code_or_diff else "")
            )
            res = call_deepseek_chat(
                api_key=api_key,
                prompt=review_prompt,
                model=str(args.get("model") or DEFAULT_MODEL),
                reasoning_effort=str(args.get("reasoning_effort") or "high"),
                file_paths=file_paths,
                timeout=360,
            )
            return {"content": [{"type": "text", "text": format_result_text(res, False)}], "isError": False}

        if name == "deepseek_list_models":
            models = list_models(api_key)
            ids = [str(m.get("id")) for m in models if m.get("id")]
            text = "当前可用 DeepSeek 模型：\n- " + "\n- ".join(ids) if ids else "未返回可用模型。"
            return {"content": [{"type": "text", "text": text}], "isError": False}

        return {"content": [{"type": "text", "text": f"未知工具: {name}"}], "isError": True}
    except Exception as exc:
        return {
            "content": [{"type": "text", "text": f"调用 DeepSeek 失败: {sanitize_error(str(exc), api_key)}"}],
            "isError": True,
        }


def send_response(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def send_error(req_id: Any, code: int, message: str) -> None:
    send_response({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            send_error(None, -32700, f"JSON 解析失败: {exc}")
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params")

        if method in ("notifications/initialized", "$/cancelRequest"):
            continue
        if req_id is None:
            continue

        if method == "initialize":
            protocol_version = (params or {}).get("protocolVersion") or "2025-03-26"
            send_response(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": protocol_version,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "deepseek-helper", "version": "1.0.0"},
                    },
                }
            )
            continue
        if method == "ping":
            send_response({"jsonrpc": "2.0", "id": req_id, "result": {}})
            continue
        if method == "tools/list":
            send_response({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            continue
        if method == "tools/call":
            send_response({"jsonrpc": "2.0", "id": req_id, "result": handle_tool_call(params)})
            continue

        send_error(req_id, -32601, f"不支持的方法: {method}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
