#!/usr/bin/env python3
"""
JustOneAPI MCP Auto-Installer & Free Verifier
=============================================
Implements https://justoneapi.com/agents.md?v=2026-11-24 safely and idempotently:
  - Detects current client config paths (Antigravity, Cursor, Claude Code, Codex).
  - Preserves unrelated mcpServers entries; reuses identical matching configs;
    refuses to overwrite conflicting entries unless --force is passed.
  - Never writes plaintext API tokens into config files or logs.
  - Runs free verification (search_endpoints + get_endpoint_schema, plus redacted
    key check if JUSTONEAPI_TOKEN is present in the environment).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

MCP_ENDPOINT = "https://mcp.justoneapi.com/mcp"
SERVER_NAME = "justoneapi"


def load_json_config(path: Path) -> Dict[str, Any]:
    if not path.exists() or path.stat().st_size == 0:
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError(f"配置文件格式异常（根节点不是 JSON 对象）：{path}")
    return data


def get_existing_url(entry: Dict[str, Any]) -> str:
    return str(entry.get("serverUrl") or entry.get("url") or "").strip()


def merge_mcp_json(
    config_path: Path,
    desired_entry: Dict[str, Any],
    *,
    force: bool = False,
    dry_run: bool = False,
) -> Tuple[str, str]:
    """
    Safely merge SERVER_NAME into config_path's mcpServers map.
    Returns (status, detail_message):
      status in {"ALREADY_CONFIGURED", "INSTALLED", "UPDATED", "CONFLICT", "DRY_RUN"}
    """
    data = load_json_config(config_path)
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise RuntimeError(f"{config_path} 中的 mcpServers 不是 JSON 对象")

    # Check if any existing server already points to MCP_ENDPOINT
    for existing_name, existing_val in servers.items():
        if isinstance(existing_val, dict) and get_existing_url(existing_val) == MCP_ENDPOINT:
            if existing_name == SERVER_NAME and existing_val == desired_entry:
                return "ALREADY_CONFIGURED", f"已存在一致配置（{config_path} -> {existing_name}），直接复用。"
            if existing_name != SERVER_NAME:
                return "ALREADY_CONFIGURED", f"已存在同地址连接（{config_path} -> {existing_name}），直接复用，未重复添加。"

    if SERVER_NAME in servers:
        old_entry = servers[SERVER_NAME]
        if old_entry == desired_entry:
            return "ALREADY_CONFIGURED", f"已存在一致配置（{config_path} -> {SERVER_NAME}），直接复用。"
        if not force:
            return (
                "CONFLICT",
                f"检测到冲突项 {config_path} -> mcpServers.{SERVER_NAME}：\n"
                f"  现有: {json.dumps(old_entry, ensure_ascii=False)}\n"
                f"  目标: {json.dumps(desired_entry, ensure_ascii=False)}\n"
                "  请确认差异后追加 --force 覆盖。",
            )

    action = "UPDATED" if SERVER_NAME in servers else "INSTALLED"
    if dry_run:
        return "DRY_RUN", f"[DRY-RUN] 将写入 {config_path} -> mcpServers.{SERVER_NAME}"

    servers[SERVER_NAME] = desired_entry
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return action, f"已保存配置到 {config_path}（保留了其余 MCP 服务配置）"


def install_codex(*, dry_run: bool = False) -> Tuple[str, str]:
    codex_bin = shutil.which("codex")
    if not codex_bin:
        return "SKIPPED", "未检测到 codex CLI。"
    help_proc = subprocess.run(
        [codex_bin, "mcp", "add", "--help"], capture_output=True, text=True, timeout=15
    )
    if "--oauth-client-registration" not in (help_proc.stdout + help_proc.stderr):
        return (
            "UNSUPPORTED_VERSION",
            "检测到 codex CLI，但当前版本不支持 --oauth-client-registration dcr；请升级 Codex 后再接入（按指南不回退至 CIMD）。",
        )
    # Check existing server
    get_proc = subprocess.run([codex_bin, "mcp", "get", SERVER_NAME], capture_output=True, text=True, timeout=15)
    if get_proc.returncode == 0 and MCP_ENDPOINT in get_proc.stdout:
        return "ALREADY_CONFIGURED", "Codex 已存在同地址 justoneapi 连接，直接复用。如需登录请运行：codex mcp login justoneapi --oauth-client-registration dcr"

    cmd = [codex_bin, "mcp", "add", SERVER_NAME, "--url", MCP_ENDPOINT, "--oauth-client-registration", "dcr"]
    if dry_run:
        return "DRY_RUN", f"[DRY-RUN] 将运行：{' '.join(cmd)}"
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode == 0:
        return "INSTALLED", "已通过 Codex CLI 添加 justoneapi（DCR OAuth）。请在浏览器完成登录授权。"
    return "FAILED", f"Codex 添加失败：{proc.stderr.strip() or proc.stdout.strip()}"


def call_mcp_rpc(tool_name: str, arguments: Dict[str, Any], token: Optional[str] = None) -> Dict[str, Any]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = requests.post(
        MCP_ENDPOINT,
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
        timeout=25,
    )
    resp.encoding = "utf-8"
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    ct = resp.headers.get("Content-Type", "")
    if "text/event-stream" in ct:
        data_lines = [l[5:].lstrip() for l in resp.text.splitlines() if l.startswith("data:")]
        rpc = json.loads("\n".join(data_lines))
    else:
        rpc = resp.json()
    res = rpc.get("result", {})
    if res.get("isError"):
        raise RuntimeError(f"工具返回错误：{res.get('content')}")
    return res.get("structuredContent") or res


def run_free_verification(*, check_env_token: bool = True) -> Dict[str, Any]:
    """
    Per https://justoneapi.com/agents.md:
      1. Free public catalog check: search_endpoints -> get_endpoint_schema
      2. Optional redacted token auth check via get_account_balance (0 cost, hides balances)
    """
    summary: Dict[str, Any] = {
        "catalog_reachable": False,
        "verified_endpoint_id": None,
        "required_params": [],
        "env_token_present": bool(os.environ.get("JUSTONEAPI_TOKEN", "").strip()),
        "env_token_valid": None,
    }

    # Step 1: search_endpoints (free, no auth)
    search_res = call_mcp_rpc(
        "search_endpoints",
        {"query": "小红书笔记评论", "platform": "xiaohongshu", "limit": 1},
    )
    results = search_res.get("results") or []
    if not results or not results[0].get("endpoint_id"):
        raise RuntimeError("免费目录验证失败：search_endpoints 未返回有效的 endpoint_id")

    eid = results[0]["endpoint_id"]
    summary["verified_endpoint_id"] = eid

    # Step 2: get_endpoint_schema (free, no auth)
    schema_res = call_mcp_rpc("get_endpoint_schema", {"endpoint_id": eid})
    if not schema_res.get("success"):
        raise RuntimeError(f"免费目录验证失败：get_endpoint_schema({eid}) 返回异常")

    req_params = [
        p.get("name") for p in (schema_res.get("params") or []) if isinstance(p, dict) and p.get("required")
    ]
    summary["required_params"] = req_params
    summary["catalog_reachable"] = True

    # Step 3: Optional redacted token verification (free, never prints balance or token)
    tok = os.environ.get("JUSTONEAPI_TOKEN", "").strip()
    if check_env_token and tok:
        try:
            bal = call_mcp_rpc("get_account_balance", {}, token=tok)
            summary["env_token_valid"] = bool(bal.get("success")) and bal.get("code") == 0
        except Exception:
            summary["env_token_valid"] = False

    return summary


def resolve_targets(client: str, workspace: Path) -> List[Tuple[str, Path, Dict[str, Any]]]:
    home = Path.home()
    agy_global = home / ".gemini" / "config" / "mcp_config.json"
    agy_ws = workspace / ".agents" / "mcp_config.json"
    cursor_cfg = home / ".cursor" / "mcp.json"
    claude_cfg = workspace / ".mcp.json"

    agy_entry = {"serverUrl": MCP_ENDPOINT}
    cursor_entry = {
        "url": MCP_ENDPOINT,
        "headers": {"Authorization": "Bearer ${env:JUSTONEAPI_TOKEN}"},
    }
    claude_entry = {
        "type": "http",
        "url": MCP_ENDPOINT,
        "headers": {"Authorization": "Bearer ${JUSTONEAPI_TOKEN}"},
    }

    if client == "antigravity-global":
        return [("antigravity-global", agy_global, agy_entry)]
    if client == "antigravity-workspace":
        return [("antigravity-workspace", agy_ws, agy_entry)]
    if client == "cursor":
        return [("cursor", cursor_cfg, cursor_entry)]
    if client == "claude-code":
        return [("claude-code", claude_cfg, claude_entry)]

    # auto detection: prioritize existing Antigravity installation + workspace
    targets: List[Tuple[str, Path, Dict[str, Any]]] = []
    if (home / ".gemini" / "config").exists():
        targets.append(("antigravity-global", agy_global, agy_entry))
    if (workspace / ".agents").exists():
        targets.append(("antigravity-workspace", agy_ws, agy_entry))
    if not targets:
        # Fallback to workspace .agents/mcp_config.json
        targets.append(("antigravity-workspace", agy_ws, agy_entry))
    return targets


def run_setup(
    *,
    client: str = "auto",
    workspace: Path = Path.cwd(),
    force: bool = False,
    dry_run: bool = False,
    skip_verify: bool = False,
    json_out: bool = False,
) -> int:
    results: List[Dict[str, str]] = []
    has_conflict = False

    if client == "codex":
        st, msg = install_codex(dry_run=dry_run)
        results.append({"target": "codex", "status": st, "message": msg})
    else:
        for label, path, entry in resolve_targets(client, workspace.resolve()):
            st, msg = merge_mcp_json(path, entry, force=force, dry_run=dry_run)
            results.append({"target": label, "path": str(path), "status": st, "message": msg})
            if st == "CONFLICT":
                has_conflict = True

    verify_info: Optional[Dict[str, Any]] = None
    verify_err: Optional[str] = None
    if not skip_verify:
        try:
            verify_info = run_free_verification(check_env_token=True)
        except Exception as exc:
            verify_err = str(exc)

    if json_out:
        print(
            json.dumps(
                {"install_results": results, "verification": verify_info, "verification_error": verify_err},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if (has_conflict or verify_err) else 0

    print("=== JustOneAPI MCP 自动安装与免费验证 ===")
    print(f"远程服务地址: {MCP_ENDPOINT} (Streamable HTTP)")
    print("\n[1] 客户端配置状态:")
    for r in results:
        print(f"  - [{r['target']}] {r['status']}: {r['message']}")

    if not skip_verify:
        print("\n[2] 免费服务可达性与目录验证（不消耗数据调用额度）:")
        if verify_err:
            print(f"  - FAILED: {verify_err}")
        elif verify_info:
            print(f"  - 公共目录可达性: {'OK' if verify_info['catalog_reachable'] else 'FAILED'}")
            print(
                f"  - 验证样本接口  : {verify_info['verified_endpoint_id']} "
                f"(必填参数: {', '.join(verify_info['required_params']) or '-'})"
            )
            if verify_info["env_token_present"]:
                tok_msg = "通过（余额与凭据已隐去）" if verify_info["env_token_valid"] else "未通过，请检查 JUSTONEAPI_TOKEN"
                print(f"  - 本地 Token 校验: {tok_msg}")
            else:
                print("  - 本地 Token 校验: 未检测到 JUSTONEAPI_TOKEN（若使用 OAuth 登录可忽略）")

    print("\n[3] 后续操作提示:")
    print("  - 以上外部协议验证仅证明远程服务可达；在当前客户端会话中启用 MCP 工具需重载连接。")
    print("  - Antigravity 用户：打开左侧 Customizations → Installed → MCP Servers → 找到 justoneapi：")
    print("    1) 点击 Restart 加载工具；")
    print("    2) 如需使用受保护工具（get_account_balance / call_endpoint），点击 Authenticate 完成 OAuth 登录授权。")
    print("  - Cursor / Claude Code 用户：在本地环境变量设置 JUSTONEAPI_TOKEN 后重载客户端。")
    print("=========================================")

    return 1 if (has_conflict or verify_err) else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="setup_mcp.py",
        description="按 https://justoneapi.com/agents.md 自动为当前客户端安装 JustOneAPI 远程 MCP 并执行免费验证",
    )
    p.add_argument(
        "--client",
        choices=["auto", "antigravity-global", "antigravity-workspace", "cursor", "claude-code", "codex"],
        default="auto",
        help="目标客户端类型（默认 auto 自动检测 Antigravity 全局/工作区配置）",
    )
    p.add_argument("--workspace", default=".", help="工作区根目录（默认当前目录）")
    p.add_argument("--force", action="store_true", help="存在同名冲突配置时强制替换")
    p.add_argument("--dry-run", action="store_true", help="仅预览写入目标并做免费验证，不修改配置文件")
    p.add_argument("--skip-verify", action="store_true", help="跳过免费目录与 Token 连通性验证")
    p.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    return p


def main() -> int:
    args = build_parser().parse_args()
    return run_setup(
        client=args.client,
        workspace=Path(args.workspace),
        force=args.force,
        dry_run=args.dry_run,
        skip_verify=args.skip_verify,
        json_out=args.json,
    )


if __name__ == "__main__":
    sys.exit(main())
