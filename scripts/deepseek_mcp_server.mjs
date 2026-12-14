#!/usr/bin/env node
/**
 * Zero-dependency DeepSeek MCP stdio server (Node.js 18+).
 * Speaks JSON-RPC 2.0 over newline-delimited stdin/stdout.
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import readline from "node:readline";

const DEFAULT_BASE_URL = "https://api.deepseek.com";
const DEFAULT_MODEL = "deepseek-flash";
const PER_FILE_MAX_BYTES = 120 * 1024;
const TOTAL_FILES_MAX_BYTES = 300 * 1024;

const EFFORT_MAX_TOKENS = {
  none: 8192,
  low: 16384,
  high: 32768,
  max: 65536,
};

const TOOLS = [
  {
    name: "deepseek_ask",
    description:
      "向 DeepSeek 模型提问、翻译、重写或分析问题，可选附带本地文本文件（支持 none/low/high/max 四档思考）。",
    inputSchema: {
      type: "object",
      properties: {
        prompt: {
          type: "string",
          description: "发送给 DeepSeek 的具体问题或任务指令",
        },
        model: {
          type: "string",
          description: "模型 ID，默认 deepseek-flash",
          default: "deepseek-flash",
        },
        reasoning_effort: {
          type: "string",
          enum: ["none", "low", "high", "max"],
          description: "思考深度：none（最快）/ low / high（默认）/ max（最深推理）",
          default: "high",
        },
        system_prompt: {
          type: "string",
          description: "可选系统设定提示词",
        },
        file_paths: {
          type: "array",
          items: { type: "string" },
          description: "可选附带的本地代码或文本文件路径列表",
        },
        show_thinking: {
          type: "boolean",
          description: "是否在结果中附带 DeepSeek 内部思考过程",
          default: false,
        },
        max_tokens: {
          type: "integer",
          description: "可选最大输出 token 上限（留空则按思考档位自动设置）",
        },
        timeout_sec: {
          type: "integer",
          description: "请求超时时间（秒），默认 360",
          default: 360,
        },
      },
      required: ["prompt"],
    },
  },
  {
    name: "deepseek_code_review",
    description:
      "请 DeepSeek 审查指定代码文件或 diff 片段，输出潜在 Bug、边界条件、性能与安全性建议。",
    inputSchema: {
      type: "object",
      properties: {
        file_paths: {
          type: "array",
          items: { type: "string" },
          description: "要审查的本地代码文件路径列表",
        },
        code_or_diff: {
          type: "string",
          description: "直接粘贴的代码片段或 git diff 内容",
        },
        focus: {
          type: "string",
          description: "重点审查方向",
          default: "全面审查潜在 Bug、边界条件、性能与安全性",
        },
        model: {
          type: "string",
          description: "模型 ID，默认 deepseek-flash",
          default: "deepseek-flash",
        },
        reasoning_effort: {
          type: "string",
          enum: ["none", "low", "high", "max"],
          description: "思考深度，代码审查推荐 high 或 max",
          default: "high",
        },
      },
    },
  },
  {
    name: "deepseek_list_models",
    description: "查询当前 DeepSeek API 密钥可用模型列表。",
    inputSchema: {
      type: "object",
      properties: {},
    },
  },
];

function resolveApiKey() {
  for (const name of ["DEEPSEEK_API_KEY_RAW", "DEEPSEEK_API_KEY"]) {
    const val = (process.env[name] || "").trim();
    if (val) return val;
  }
  const keyFile = path.join(os.homedir(), ".config", "deepseek", "api_key");
  try {
    if (fs.existsSync(keyFile)) {
      const val = fs.readFileSync(keyFile, "utf8").trim();
      if (val) return val;
    }
  } catch {
    // ignore unreadable key file
  }
  return null;
}

function resolveBaseUrl() {
  return (process.env.DEEPSEEK_BASE_URL || DEFAULT_BASE_URL).trim().replace(/\/+$/, "");
}

function sanitizeError(text, apiKey) {
  let msg = String(text ?? "");
  for (const k of [apiKey, process.env.DEEPSEEK_API_KEY_RAW, process.env.DEEPSEEK_API_KEY]) {
    if (k && k.length >= 6) {
      msg = msg.split(k).join("[REDACTED]");
    }
  }
  return msg;
}

function expandHome(rawPath) {
  if (rawPath === "~") return os.homedir();
  if (rawPath.startsWith("~/") || rawPath.startsWith("~\\")) {
    return path.join(os.homedir(), rawPath.slice(2));
  }
  return rawPath;
}

function readFilesContext(filePaths) {
  const blocks = [];
  const warnings = [];
  let totalBytes = 0;

  for (const rawPath of filePaths || []) {
    const resolved = path.resolve(expandHome(String(rawPath)));
    let stat;
    try {
      stat = fs.statSync(resolved);
    } catch {
      warnings.push(`跳过不存在的文件: ${rawPath}`);
      continue;
    }
    if (!stat.isFile()) {
      warnings.push(`跳过非普通文件: ${rawPath}`);
      continue;
    }
    let buf;
    try {
      buf = fs.readFileSync(resolved);
    } catch (err) {
      warnings.push(`读取失败 ${rawPath}: ${err.message}`);
      continue;
    }
    if (buf.subarray(0, 8192).includes(0)) {
      warnings.push(`跳过二进制文件: ${rawPath}`);
      continue;
    }
    let truncatedNote = "";
    if (buf.length > PER_FILE_MAX_BYTES) {
      buf = buf.subarray(0, PER_FILE_MAX_BYTES);
      truncatedNote = `\n[注意: 文件超过 ${PER_FILE_MAX_BYTES / 1024}KB，已截断]`;
    }
    if (totalBytes + buf.length > TOTAL_FILES_MAX_BYTES) {
      const remain = TOTAL_FILES_MAX_BYTES - totalBytes;
      if (remain <= 0) {
        warnings.push(`总上下文已达 ${TOTAL_FILES_MAX_BYTES / 1024}KB 上限，跳过后续文件: ${rawPath}`);
        continue;
      }
      buf = buf.subarray(0, remain);
      truncatedNote += "\n[注意: 达到总上下文 300KB 上限，已截断]";
    }
    totalBytes += buf.length;
    const text = buf.toString("utf8");
    blocks.push(`--- FILE: ${resolved} ---\n${text}${truncatedNote}`);
  }
  return { text: blocks.join("\n\n"), warnings };
}

function computeFlashCost(usage) {
  const u = usage || {};
  let hit = Number(u.prompt_cache_hit_tokens || 0);
  let miss = Number(u.prompt_cache_miss_tokens || 0);
  if (hit === 0 && miss === 0) {
    const pt = Number(u.prompt_tokens || 0);
    const cached = Number((u.prompt_tokens_details || {}).cached_tokens || 0);
    hit = cached;
    miss = Math.max(0, pt - cached);
  }
  const comp = Number(u.completion_tokens || 0);
  const reas = Number((u.completion_tokens_details || {}).reasoning_tokens || 0);
  const peakUsd = (hit * 0.006 + miss * 0.30 + comp * 1.20) / 1_000_000;
  return {
    cache_hit_tokens: hit,
    cache_miss_tokens: miss,
    completion_tokens: comp,
    reasoning_tokens: reas,
    peak_usd: Number(peakUsd.toFixed(6)),
    offpeak_usd: Number((peakUsd * 0.5).toFixed(6)),
  };
}

async function callDeepSeekChat({
  apiKey,
  prompt,
  model = DEFAULT_MODEL,
  reasoningEffort = "high",
  systemPrompt = "",
  filePaths = [],
  maxTokens = null,
  timeoutSec = 360,
}) {
  const messages = [];
  if (systemPrompt && systemPrompt.trim()) {
    messages.push({ role: "system", content: systemPrompt.trim() });
  }
  const userParts = [];
  let warnings = [];
  if (filePaths && filePaths.length > 0) {
    const ctx = readFilesContext(filePaths);
    warnings = ctx.warnings;
    if (ctx.text) {
      userParts.push(`以下是附带的本地文件内容：\n\n${ctx.text}`);
    }
  }
  userParts.push(prompt);
  messages.push({ role: "user", content: userParts.join("\n\n") });

  const resolvedMaxTokens =
    Number.isInteger(maxTokens) && maxTokens > 0
      ? maxTokens
      : EFFORT_MAX_TOKENS[reasoningEffort] || 32768;
  let includeEffort = String(model).toLowerCase().includes("flash");
  const endpoint = `${resolveBaseUrl()}/chat/completions`;

  let lastErr = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const body = {
      model,
      messages,
      stream: true,
      stream_options: { include_usage: true },
      max_tokens: resolvedMaxTokens,
    };
    if (includeEffort) {
      body.reasoning_effort = reasoningEffort;
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), Math.max(10, timeoutSec) * 1000);
    const t0 = performance.now();

    try {
      const resp = await fetch(endpoint, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${apiKey}`,
          "Content-Type": "application/json",
          Accept: "text/event-stream",
          "User-Agent": "deepseek-helper-mcp/1.0",
        },
        body: JSON.stringify(body),
        signal: controller.signal,
      });

      if (!resp.ok) {
        const errText = await resp.text().catch(() => "");
        if (resp.status === 400 && includeEffort && errText.includes("reasoning_effort")) {
          includeEffort = false;
          clearTimeout(timer);
          continue;
        }
        if ([429, 500, 502, 503, 504].includes(resp.status) && attempt < 2) {
          clearTimeout(timer);
          await new Promise((r) => setTimeout(r, 1500 * 2 ** attempt));
          lastErr = new Error(`HTTP ${resp.status}: ${sanitizeError(errText, apiKey)}`);
          continue;
        }
        throw new Error(`DeepSeek API 返回 HTTP ${resp.status}: ${sanitizeError(errText, apiKey)}`);
      }

      const decoder = new TextDecoder("utf-8", { stream: true });
      let buffer = "";
      let firstTokenSec = null;
      const contentParts = [];
      const reasoningParts = [];
      let finishReason = "unknown";
      let usage = {};
      let actualModel = model;

      for await (const chunk of resp.body) {
        buffer += decoder.decode(chunk, { stream: true });
        let idx;
        while ((idx = buffer.indexOf("\n")) !== -1) {
          const line = buffer.slice(0, idx).trim();
          buffer = buffer.slice(idx + 1);
          if (!line || line.startsWith(":") || !line.startsWith("data:")) continue;
          const payload = line.slice(5).trim();
          if (payload === "[DONE]") {
            buffer = "";
            break;
          }
          let parsed;
          try {
            parsed = JSON.parse(payload);
          } catch {
            continue;
          }
          if (parsed.model) actualModel = String(parsed.model);
          if (parsed.usage) usage = parsed.usage;
          for (const choice of parsed.choices || []) {
            if (choice.finish_reason != null) finishReason = String(choice.finish_reason);
            const delta = choice.delta || {};
            if (delta.reasoning_content) {
              if (firstTokenSec === null) firstTokenSec = Number(((performance.now() - t0) / 1000).toFixed(3));
              reasoningParts.push(String(delta.reasoning_content));
            }
            if (delta.content) {
              if (firstTokenSec === null) firstTokenSec = Number(((performance.now() - t0) / 1000).toFixed(3));
              contentParts.push(String(delta.content));
            }
          }
        }
      }

      const latencySec = Number(((performance.now() - t0) / 1000).toFixed(3));
      clearTimeout(timer);
      return {
        model: actualModel,
        reasoning_effort: includeEffort ? reasoningEffort : "n/a",
        content: contentParts.join(""),
        reasoning_content: reasoningParts.join(""),
        finish_reason: finishReason,
        first_token_sec: firstTokenSec,
        latency_sec: latencySec,
        usage,
        telemetry: computeFlashCost(usage),
        warnings,
      };
    } catch (err) {
      clearTimeout(timer);
      if (attempt < 2 && (err.name === "AbortError" || err.name === "TypeError")) {
        lastErr = err;
        await new Promise((r) => setTimeout(r, 1500 * 2 ** attempt));
        continue;
      }
      throw new Error(sanitizeError(err.message || String(err), apiKey));
    }
  }
  throw new Error(sanitizeError(lastErr?.message || "请求 DeepSeek 失败", apiKey));
}

async function listModels(apiKey) {
  const endpoint = `${resolveBaseUrl()}/models`;
  const resp = await fetch(endpoint, {
    method: "GET",
    headers: {
      Authorization: `Bearer ${apiKey}`,
      "User-Agent": "deepseek-helper-mcp/1.0",
    },
  });
  if (!resp.ok) {
    const errText = await resp.text().catch(() => "");
    throw new Error(`HTTP ${resp.status}: ${sanitizeError(errText, apiKey)}`);
  }
  const data = await resp.json();
  return Array.isArray(data.data) ? data.data : [];
}

function formatResultText(res, showThinking = false) {
  const parts = [];
  if (res.warnings && res.warnings.length > 0) {
    parts.push(`[警告]\n${res.warnings.map((w) => `- ${w}`).join("\n")}`);
  }
  if (showThinking && res.reasoning_content) {
    parts.push(`[DeepSeek 思考过程]\n${res.reasoning_content.trim()}`);
  }
  parts.push(res.content.trim());
  const t = res.telemetry;
  parts.push(
    `---\n[DeepSeek] model=${res.model} | effort=${res.reasoning_effort} | ` +
      `latency=${res.latency_sec}s(ft=${res.first_token_sec}s) | finish=${res.finish_reason} | ` +
      `tokens(in=${t.cache_hit_tokens}+${t.cache_miss_tokens}, comp=${t.completion_tokens}, reas=${t.reasoning_tokens}) | ` +
      `est_peak=$${t.peak_usd.toFixed(5)} offpeak=$${t.offpeak_usd.toFixed(5)}`
  );
  return parts.join("\n\n");
}

function sendResponse(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

function sendError(id, code, message) {
  sendResponse({
    jsonrpc: "2.0",
    id: id ?? null,
    error: { code, message },
  });
}

async function handleToolCall(params) {
  const name = params?.name;
  const args = params?.arguments || {};
  const apiKey = resolveApiKey();
  if (!apiKey) {
    return {
      content: [
        {
          type: "text",
          text:
            "未检测到 DeepSeek API Key：请在 Antigravity 插件设置中填入 DEEPSEEK_API_KEY，" +
            "或配置环境变量 DEEPSEEK_API_KEY_RAW / DEEPSEEK_API_KEY，或写入 ~/.config/deepseek/api_key。",
        },
      ],
      isError: true,
    };
  }

  try {
    if (name === "deepseek_ask") {
      const prompt = String(args.prompt || "").trim();
      if (!prompt) {
        return { content: [{ type: "text", text: "参数 prompt 不能为空。" }], isError: true };
      }
      const res = await callDeepSeekChat({
        apiKey,
        prompt,
        model: args.model || DEFAULT_MODEL,
        reasoningEffort: args.reasoning_effort || "high",
        systemPrompt: args.system_prompt || "",
        filePaths: Array.isArray(args.file_paths) ? args.file_paths : [],
        maxTokens: args.max_tokens ?? null,
        timeoutSec: args.timeout_sec ?? 360,
      });
      return { content: [{ type: "text", text: formatResultText(res, Boolean(args.show_thinking)) }], isError: false };
    }

    if (name === "deepseek_code_review") {
      const filePaths = Array.isArray(args.file_paths) ? args.file_paths : [];
      const codeOrDiff = String(args.code_or_diff || "").trim();
      if (filePaths.length === 0 && !codeOrDiff) {
        return {
          content: [{ type: "text", text: "请至少提供 file_paths 或 code_or_diff 之一。" }],
          isError: true,
        };
      }
      const focus = String(args.focus || "全面审查潜在 Bug、边界条件、性能与安全性").trim();
      const reviewPrompt =
        `请作为资深软件工程师使用简体中文进行代码审查。\n重点关注：${focus}\n` +
        `请按“严重问题 -> 次要隐患 -> 优化建议”输出，明确指出文件名/行号与具体改法。\n` +
        (codeOrDiff ? `\n待审查代码或 Diff：\n\`\`\`\n${codeOrDiff}\n\`\`\`` : "");
      const res = await callDeepSeekChat({
        apiKey,
        prompt: reviewPrompt,
        model: args.model || DEFAULT_MODEL,
        reasoningEffort: args.reasoning_effort || "high",
        filePaths,
        timeoutSec: 360,
      });
      return { content: [{ type: "text", text: formatResultText(res, false) }], isError: false };
    }

    if (name === "deepseek_list_models") {
      const models = await listModels(apiKey);
      const ids = models.map((m) => m.id).filter(Boolean);
      const text = ids.length > 0 ? `当前可用 DeepSeek 模型：\n- ${ids.join("\n- ")}` : "未返回可用模型。";
      return { content: [{ type: "text", text }], isError: false };
    }

    return { content: [{ type: "text", text: `未知工具: ${name}` }], isError: true };
  } catch (err) {
    return {
      content: [{ type: "text", text: `调用 DeepSeek 失败: ${sanitizeError(err.message || String(err), apiKey)}` }],
      isError: true,
    };
  }
}

async function main() {
  const rl = readline.createInterface({
    input: process.stdin,
    crlfDelay: Infinity,
  });

  for await (const rawLine of rl) {
    const line = rawLine.trim();
    if (!line) continue;
    let req;
    try {
      req = JSON.parse(line);
    } catch (err) {
      sendError(null, -32700, `JSON 解析失败: ${err.message}`);
      continue;
    }
    const { id, method, params } = req;

    if (method === "notifications/initialized" || method === "$/cancelRequest") {
      continue;
    }
    if (id === undefined || id === null) {
      continue;
    }

    if (method === "initialize") {
      const protocolVersion = params?.protocolVersion || "2025-03-26";
      sendResponse({
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion,
          capabilities: { tools: {} },
          serverInfo: { name: "deepseek-helper", version: "1.0.0" },
        },
      });
      continue;
    }
    if (method === "ping") {
      sendResponse({ jsonrpc: "2.0", id, result: {} });
      continue;
    }
    if (method === "tools/list") {
      sendResponse({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
      continue;
    }
    if (method === "tools/call") {
      const result = await handleToolCall(params);
      sendResponse({ jsonrpc: "2.0", id, result });
      continue;
    }

    sendError(id, -32601, `不支持的方法: ${method}`);
  }
}

main().catch((err) => {
  process.stderr.write(`deepseek-helper MCP fatal error: ${err.stack || err}\n`);
  process.exit(1);
});
