#!/usr/bin/env python3
"""Unit and stdio-protocol tests for the deepseek-helper Antigravity plugin."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
CLI_PATH = PLUGIN_ROOT / "scripts" / "deepseek_cli.py"
SKILL_CLI_PATH = PLUGIN_ROOT / "skills" / "deepseek" / "scripts" / "deepseek_cli.py"
MJS_MCP_PATH = PLUGIN_ROOT / "scripts" / "deepseek_mcp_server.mjs"
PY_MCP_PATH = PLUGIN_ROOT / "scripts" / "deepseek_mcp_server.py"


def load_cli_module():
    spec = importlib.util.spec_from_file_location("deepseek_cli", CLI_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPluginManifests(unittest.TestCase):
    def test_plugin_json_schema_compliance(self) -> None:
        manifest = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))
        allowed = {
            "$schema",
            "name",
            "displayName",
            "description",
            "version",
            "disabled",
            "logo",
            "suggestedPrompts",
            "skills",
            "author",
            "homepage",
            "repository",
            "license",
            "keywords",
            "extensions",
        }
        self.assertTrue(set(manifest.keys()).issubset(allowed))
        self.assertRegex(manifest["name"], r"^[a-z0-9]+(-[a-z0-9]+)*$")
        self.assertTrue((PLUGIN_ROOT / manifest["logo"]).is_file())
        self.assertLessEqual(len(manifest.get("suggestedPrompts", [])), 3)
        self.assertTrue(all(isinstance(p, str) and p.strip() for p in manifest.get("suggestedPrompts", [])))

    def test_mcp_config_compliance(self) -> None:
        cfg = json.loads((PLUGIN_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("mcpServers", cfg)
        self.assertIn("deepseek", cfg["mcpServers"])
        srv = cfg["mcpServers"]["deepseek"]
        env = srv.get("env") or {}
        self.assertNotIn("PLUGIN_ROOT", env)
        self.assertNotIn("PLUGIN_DATA", env)
        variables = srv.get("variables") or []
        self.assertTrue(any(v.get("name") == "DEEPSEEK_API_KEY" for v in variables))
        script_arg = srv["args"][0].replace("${PLUGIN_ROOT}", str(PLUGIN_ROOT))
        self.assertTrue(Path(script_arg).is_file())

    def test_skill_frontmatter_and_synced_script(self) -> None:
        skill_md = (PLUGIN_ROOT / "skills" / "deepseek" / "SKILL.md").read_text(encoding="utf-8")
        m = re.match(r"^---\n(.*?)\n---\n", skill_md, flags=re.DOTALL)
        self.assertIsNotNone(m)
        fm = m.group(1)
        self.assertIn("name: deepseek", fm)
        self.assertIn("description:", fm)
        self.assertEqual(CLI_PATH.read_bytes(), SKILL_CLI_PATH.read_bytes())


class TestDeepSeekCliHelpers(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = load_cli_module()

    def test_effort_default_max_tokens(self) -> None:
        self.assertEqual(self.cli.effort_default_max_tokens("none"), 8192)
        self.assertEqual(self.cli.effort_default_max_tokens("low"), 16384)
        self.assertEqual(self.cli.effort_default_max_tokens("high"), 32768)
        self.assertEqual(self.cli.effort_default_max_tokens("max"), 65536)

    def test_parse_sse_events(self) -> None:
        lines = [
            b": keepalive\n",
            'data: {"model":"deepseek-flash","choices":[{"delta":{"reasoning_content":"想一想"}}]}\n'.encode("utf-8"),
            'data: {"choices":[{"delta":{"content":"你好"}}]}\n'.encode("utf-8"),
            'data: {"choices":[{"delta":{"content":"世界"},"finish_reason":"stop"}],"usage":{"prompt_cache_hit_tokens":100,"prompt_cache_miss_tokens":50,"completion_tokens":20,"completion_tokens_details":{"reasoning_tokens":12}}}\n'.encode("utf-8"),
            b"data: [DONE]\n",
        ]
        res = self.cli.parse_sse_events(lines)
        self.assertEqual(res["model"], "deepseek-flash")
        self.assertEqual(res["reasoning_content"], "想一想")
        self.assertEqual(res["content"], "你好世界")
        self.assertEqual(res["finish_reason"], "stop")
        self.assertEqual(res["usage"]["completion_tokens"], 20)
        self.assertIsNotNone(res["first_token_sec"])

    def test_compute_flash_cost_both_formats(self) -> None:
        c1 = self.cli.compute_flash_cost(
            {
                "prompt_cache_hit_tokens": 1_000_000,
                "prompt_cache_miss_tokens": 1_000_000,
                "completion_tokens": 1_000_000,
                "completion_tokens_details": {"reasoning_tokens": 500_000},
            }
        )
        self.assertAlmostEqual(c1["peak_usd"], 1.506, places=5)
        self.assertAlmostEqual(c1["offpeak_usd"], 0.753, places=5)

        c2 = self.cli.compute_flash_cost(
            {
                "prompt_tokens": 1000,
                "prompt_tokens_details": {"cached_tokens": 400},
                "completion_tokens": 100,
            }
        )
        self.assertEqual(c2["cache_hit_tokens"], 400)
        self.assertEqual(c2["cache_miss_tokens"], 600)

    def test_sanitize_error_redacts_key(self) -> None:
        fake_key = "sk-test-1234567890abcdef"
        redacted = self.cli.sanitize_error(f"auth failed for {fake_key}!", api_key=fake_key)
        self.assertNotIn(fake_key, redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_read_files_context_skips_binary_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            txt = td / "hello.py"
            txt.write_text("print('hi')\n", encoding="utf-8")
            binf = td / "bin.dat"
            binf.write_bytes(b"\x00\x01\x02\x03")
            missing = td / "nope.txt"

            content, warnings = self.cli.read_files_context([str(txt), str(binf), str(missing)])
            self.assertIn("print('hi')", content)
            self.assertEqual(len(warnings), 2)
            self.assertTrue(any("二进制" in w for w in warnings))
            self.assertTrue(any("不存在" in w for w in warnings))

    def test_resolve_api_key_priority_and_cli_missing_key_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "api_key"
            key_file.write_text("sk-from-file-123456\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(self.cli.resolve_api_key(key_file), "sk-from-file-123456")
            with mock.patch.dict(
                os.environ,
                {"DEEPSEEK_API_KEY": "sk-normal-111111", "DEEPSEEK_API_KEY_RAW": "sk-raw-222222"},
                clear=True,
            ):
                self.assertEqual(self.cli.resolve_api_key(key_file), "sk-raw-222222")

            clean_env = {"PATH": os.environ.get("PATH", ""), "HOME": tmp}
            proc = subprocess.run(
                [sys.executable, str(CLI_PATH), "--prompt", "hi"],
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("未检测到 DeepSeek API 密钥", proc.stderr)


class TestMcpStdioServers(unittest.TestCase):
    def _run_stdio_roundtrip(self, cmd: list[str]) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clean_env = {"PATH": os.environ.get("PATH", ""), "HOME": tmp}
            msgs = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test"}},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 4, "method": "unknown/method"},
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "deepseek_ask", "arguments": {"prompt": "hi"}},
                },
            ]
            stdin_payload = "\n".join(json.dumps(m) for m in msgs) + "\n"
            proc = subprocess.run(
                cmd,
                input=stdin_payload,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}")
            lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
            self.assertEqual(len(lines), 5)

            by_id = {obj["id"]: obj for obj in lines}
            self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-03-26")
            self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "deepseek-helper")
            self.assertEqual(by_id[2]["result"], {})

            tool_names = [t["name"] for t in by_id[3]["result"]["tools"]]
            self.assertEqual(tool_names, ["deepseek_ask", "deepseek_code_review", "deepseek_list_models"])
            self.assertEqual(by_id[4]["error"]["code"], -32601)
            self.assertTrue(by_id[5]["result"]["isError"])
            self.assertIn("未检测到 DeepSeek API Key", by_id[5]["result"]["content"][0]["text"])

    def test_nodejs_mcp_stdio_server(self) -> None:
        self._run_stdio_roundtrip(["node", str(MJS_MCP_PATH)])

    def test_python_mcp_stdio_server(self) -> None:
        self._run_stdio_roundtrip([sys.executable, str(PY_MCP_PATH)])


if __name__ == "__main__":
    unittest.main()
