#!/usr/bin/env python3
"""Zero-dependency DeepSeek API CLI (Python 3.10+ stdlib, SSE streaming)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
PER_FILE_MAX_BYTES = 120 * 1024
TOTAL_FILES_MAX_BYTES = 300 * 1024

EFFORT_MAX_TOKENS = {
    "none": 8192,
    "low": 16384,
    "high": 32768,
    "max": 65536,
}


def effort_default_max_tokens(effort: str) -> int:
    return EFFORT_MAX_TOKENS.get(effort, 32768)


def sanitize_error(text: str, api_key: str | None = None) -> str:
    msg = str(text)
    keys = [api_key, os.environ.get("DEEPSEEK_API_KEY_RAW"), os.environ.get("DEEPSEEK_API_KEY")]
    for k in keys:
        if k and len(k) >= 6:
            msg = msg.replace(k, "[REDACTED]")
    return msg


def resolve_api_key(config_path: Path | None = None) -> str | None:
    for env_name in ("DEEPSEEK_API_KEY_RAW", "DEEPSEEK_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val
    key_file = config_path or (Path.home() / ".config" / "deepseek" / "api_key")
    try:
        if key_file.is_file():
            val = key_file.read_text(encoding="utf-8").strip()
            if val:
                return val
    except OSError:
        pass
    return None


def resolve_base_url() -> str:
    return (os.environ.get("DEEPSEEK_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")


def compute_flash_cost(usage: dict[str, Any] | None) -> dict[str, Any]:
    u = usage or {}
    hit = int(u.get("prompt_cache_hit_tokens") or 0)
    miss = int(u.get("prompt_cache_miss_tokens") or 0)
    if hit == 0 and miss == 0:
        pt = int(u.get("prompt_tokens") or 0)
        cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        hit = cached
        miss = max(0, pt - cached)
    comp = int(u.get("completion_tokens") or 0)
    reas = int((u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    peak_usd = (hit * 0.006 + miss * 0.30 + comp * 1.20) / 1_000_000.0
    return {
        "cache_hit_tokens": hit,
        "cache_miss_tokens": miss,
        "completion_tokens": comp,
        "reasoning_tokens": reas,
        "peak_usd": round(peak_usd, 6),
        "offpeak_usd": round(peak_usd * 0.5, 6),
    }


def read_files_context(file_paths: list[str]) -> tuple[str, list[str]]:
    blocks: list[str] = []
    warnings: list[str] = []
    total_bytes = 0
    for raw_path in file_paths:
        p = Path(raw_path).expanduser()
        if not p.exists():
            warnings.append(f"跳过不存在的文件: {raw_path}")
            continue
        if not p.is_file():
            warnings.append(f"跳过非普通文件: {raw_path}")
            continue
        try:
            raw = p.read_bytes()
        except OSError as exc:
            warnings.append(f"读取失败 {raw_path}: {exc}")
            continue
        if b"\x00" in raw[:8192]:
            warnings.append(f"跳过二进制文件: {raw_path}")
            continue
        truncated_note = ""
        if len(raw) > PER_FILE_MAX_BYTES:
            raw = raw[:PER_FILE_MAX_BYTES]
            truncated_note = f"\n[注意: 文件超过 {PER_FILE_MAX_BYTES // 1024}KB，已截断]"
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            warnings.append(f"跳过非 UTF-8 文件: {raw_path}")
            continue
        encoded_len = len(text.encode("utf-8"))
        if total_bytes + encoded_len > TOTAL_FILES_MAX_BYTES:
            remaining = TOTAL_FILES_MAX_BYTES - total_bytes
            if remaining <= 0:
                warnings.append(f"总上下文已达 {TOTAL_FILES_MAX_BYTES // 1024}KB 上限，跳过后续文件: {raw_path}")
                continue
            text = text.encode("utf-8")[:remaining].decode("utf-8", errors="ignore")
            truncated_note += "\n[注意: 达到总上下文 300KB 上限，已截断]"
            encoded_len = len(text.encode("utf-8"))
        total_bytes += encoded_len
        blocks.append(f"--- FILE: {p} ---\n{text}{truncated_note}")
    return "\n\n".join(blocks), warnings


def parse_sse_events(lines: Iterable[bytes | str], start_time: float | None = None) -> dict[str, Any]:
    t0 = start_time if start_time is not None else time.monotonic()
    first_token_sec: float | None = None
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    finish_reason: str | None = None
    usage: dict[str, Any] = {}
    actual_model: str | None = None

    for raw_line in lines:
        line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, (bytes, bytearray)) else str(raw_line)
        line = line.strip()
        if not line or line.startswith(":") or not line.startswith("data:"):
            continue
        payload_str = line[5:].strip()
        if payload_str == "[DONE]":
            break
        try:
            chunk = json.loads(payload_str)
        except json.JSONDecodeError:
            continue
        if chunk.get("model"):
            actual_model = str(chunk["model"])
        if chunk.get("usage"):
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            if choice.get("finish_reason") is not None:
                finish_reason = str(choice["finish_reason"])
            delta = choice.get("delta") or {}
            rc = delta.get("reasoning_content")
            if rc:
                if first_token_sec is None:
                    first_token_sec = round(time.monotonic() - t0, 3)
                reasoning_parts.append(str(rc))
            ct = delta.get("content")
            if ct:
                if first_token_sec is None:
                    first_token_sec = round(time.monotonic() - t0, 3)
                content_parts.append(str(ct))

    return {
        "model": actual_model,
        "content": "".join(content_parts),
        "reasoning_content": "".join(reasoning_parts),
        "finish_reason": finish_reason or "unknown",
        "usage": usage,
        "first_token_sec": first_token_sec,
    }


def list_models(api_key: str, base_url: str | None = None, timeout: int = 30) -> list[dict[str, Any]]:
    url = f"{(base_url or resolve_base_url()).rstrip('/')}/models"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "deepseek-helper/1.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return list(data.get("data") or [])


def call_deepseek_chat(
    *,
    api_key: str,
    prompt: str,
    model: str = DEFAULT_MODEL,
    reasoning_effort: str = "high",
    system_prompt: str | None = None,
    file_paths: list[str] | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    timeout: int = 360,
    base_url: str | None = None,
) -> dict[str, Any]:
    messages: list[dict[str, str]] = []
    if system_prompt and system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt.strip()})

    warnings: list[str] = []
    user_parts: list[str] = []
    if file_paths:
        files_block, warnings = read_files_context(file_paths)
        if files_block:
            user_parts.append(f"以下是附带的本地文件内容：\n\n{files_block}")
    user_parts.append(prompt)
    messages.append({"role": "user", "content": "\n\n".join(user_parts)})

    resolved_max_tokens = max_tokens if max_tokens is not None else effort_default_max_tokens(reasoning_effort)
    include_reasoning_effort = "flash" in model.lower()
    endpoint = f"{(base_url or resolve_base_url()).rstrip('/')}/chat/completions"

    last_error: Exception | None = None
    for attempt in range(3):
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": resolved_max_tokens,
        }
        if include_reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        if temperature is not None:
            body["temperature"] = temperature

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "User-Agent": "deepseek-helper/1.0",
            },
            method="POST",
        )
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                parsed = parse_sse_events(resp, start_time=t0)
            latency_sec = round(time.monotonic() - t0, 3)
            cost_info = compute_flash_cost(parsed.get("usage"))
            return {
                "model": parsed.get("model") or model,
                "requested_model": model,
                "reasoning_effort": reasoning_effort if include_reasoning_effort else "n/a",
                "content": parsed["content"],
                "reasoning_content": parsed["reasoning_content"],
                "finish_reason": parsed["finish_reason"],
                "first_token_sec": parsed["first_token_sec"],
                "latency_sec": latency_sec,
                "usage": parsed["usage"],
                "telemetry": cost_info,
                "warnings": warnings,
            }
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if exc.code == 400 and include_reasoning_effort and "reasoning_effort" in err_body:
                include_reasoning_effort = False
                continue
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (2**attempt))
                last_error = RuntimeError(f"HTTP {exc.code}: {sanitize_error(err_body, api_key)}")
                continue
            raise RuntimeError(f"DeepSeek API 返回 HTTP {exc.code}: {sanitize_error(err_body, api_key)}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < 2:
                time.sleep(1.5 * (2**attempt))
                last_error = exc
                continue
            raise RuntimeError(f"请求 DeepSeek 网络异常: {sanitize_error(str(exc), api_key)}") from None

    raise RuntimeError(f"请求 DeepSeek 多次重试后失败: {sanitize_error(str(last_error), api_key)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DeepSeek Helper CLI")
    parser.add_argument("--list-models", action="store_true", help="列出当前账号可用的 DeepSeek 模型")
    parser.add_argument("--prompt", type=str, default=None, help="直接传入提示词，或写 '-' 从标准输入读取")
    parser.add_argument("--prompt-file", type=Path, default=None, help="从文件读取提示词")
    parser.add_argument("--system", type=str, default=None, help="系统指令")
    parser.add_argument("--system-file", type=Path, default=None, help="从文件读取系统指令")
    parser.add_argument("--file", dest="files", action="append", default=[], help="附带本地文本文件（可多次指定）")
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL, help=f"模型名（默认 {DEFAULT_MODEL}）")
    parser.add_argument("--effort", choices=["none", "low", "high", "max"], default="high", help="思考档位（默认 high）")
    parser.add_argument("--max-tokens", type=int, default=None, help="最大生成 token 数（默认按档位自动调整）")
    parser.add_argument("--temperature", type=float, default=None, help="采样温度（可选）")
    parser.add_argument("--timeout", type=int, default=360, help="超时时间秒（默认 360）")
    parser.add_argument("--show-thinking", action="store_true", help="同时输出 DeepSeek 内部思考过程")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = parser.parse_args(argv)

    api_key = resolve_api_key()
    if not api_key:
        sys.stderr.write(
            "未检测到 DeepSeek API 密钥：请先设置环境变量 DEEPSEEK_API_KEY_RAW 或 DEEPSEEK_API_KEY，"
            "或写入 ~/.config/deepseek/api_key。\n"
        )
        return 2

    if args.list_models:
        try:
            models = list_models(api_key, timeout=min(args.timeout, 60))
        except Exception as exc:
            sys.stderr.write(f"查询模型失败: {sanitize_error(str(exc), api_key)}\n")
            return 1
        if args.json:
            print(json.dumps({"models": models}, ensure_ascii=False, indent=2))
        else:
            for item in models:
                print(item.get("id", ""))
        return 0

    prompt_text: str | None = None
    if args.prompt_file is not None:
        prompt_text = args.prompt_file.read_text(encoding="utf-8")
    elif args.prompt == "-":
        prompt_text = sys.stdin.read()
    elif args.prompt is not None:
        prompt_text = args.prompt
    elif not sys.stdin.isatty():
        prompt_text = sys.stdin.read()

    if not prompt_text or not prompt_text.strip():
        sys.stderr.write("缺少提示词：请传 --prompt、--prompt-file 或通过标准输入传入内容。\n")
        return 2

    system_text = args.system
    if args.system_file is not None:
        system_text = args.system_file.read_text(encoding="utf-8")

    try:
        res = call_deepseek_chat(
            api_key=api_key,
            prompt=prompt_text,
            model=args.model,
            reasoning_effort=args.effort,
            system_prompt=system_text,
            file_paths=args.files,
            max_tokens=args.max_tokens,
            temperature=args.temperature,
            timeout=args.timeout,
        )
    except Exception as exc:
        sys.stderr.write(f"{sanitize_error(str(exc), api_key)}\n")
        return 1

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    for w in res.get("warnings") or []:
        sys.stderr.write(f"[警告] {w}\n")

    if args.show_thinking and res.get("reasoning_content"):
        print("[DeepSeek 思考过程]")
        print(res["reasoning_content"].strip())
        print("\n[DeepSeek 正式回复]")

    print(res["content"].strip())
    tel = res["telemetry"]
    sys.stderr.write(
        f"\n[DeepSeek] model={res['model']} effort={res['reasoning_effort']} "
        f"latency={res['latency_sec']}s(ft={res['first_token_sec']}s) "
        f"finish={res['finish_reason']} tokens(in={tel['cache_hit_tokens']}+{tel['cache_miss_tokens']},"
        f"comp={tel['completion_tokens']},reas={tel['reasoning_tokens']}) "
        f"est_peak=${tel['peak_usd']:.5f} offpeak=${tel['offpeak_usd']:.5f}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
