# JustOneAPI MCP 自动接入与免费验证指南

官方最新指南：`https://justoneapi.com/agents.md?v=2026-11-24`  
详细接入页：`https://justoneapi.com/zh/mcp`

## 一、核心连接信息

- **远程托管地址**：`https://mcp.justoneapi.com/mcp`
- **传输协议**：Streamable HTTP（直接连接远程服务，无需安装本地 MCP Server 或 npm 包）
- **免费公共目录工具**（无需登录、不消耗额度）：
  - `list_platforms`
  - `search_endpoints`
  - `get_endpoint_schema`
- **受保护工具**（需要 OAuth 授权或 `JUSTONEAPI_TOKEN`）：
  - `get_account_balance`（**免费**，用于校验 Key 有效性与账户余额）
  - `get_usage_summary`（**免费**，用于校验 Token 状态与限额）
  - `call_endpoint`（调用数据接口，可能产生费用）

---

## 二、各客户端接入方式

> **合并原则**：安装前先检查是否已存在同地址的 `justoneapi` 配置；已存在且一致时直接复用；保留其他无关 MCP 服务；若有同名冲突项，必须先向用户说明差异再确认是否替换。绝不将明文 API Token 写入源码、日志或公开仓库。

### 1. Antigravity（全局 / 工作区）

- 全局配置：`~/.gemini/config/mcp_config.json`
- 工作区配置：`<workspace>/.agents/mcp_config.json`

```json
{
  "mcpServers": {
    "justoneapi": {
      "serverUrl": "https://mcp.justoneapi.com/mcp"
    }
  }
}
```

配置保存后，提示用户在 Antigravity 左侧 **Customizations → Installed → MCP Servers** 中找到 `justoneapi`：
- 点击 **Restart** 重新加载服务；
- 如需调用受保护工具，点击 **Authenticate** 完成浏览器 OAuth 登录与授权。

### 2. Cursor（API Token 环境变量）

合并到 `~/.cursor/mcp.json`：

```json
{
  "mcpServers": {
    "justoneapi": {
      "url": "https://mcp.justoneapi.com/mcp",
      "headers": {
        "Authorization": "Bearer ${env:JUSTONEAPI_TOKEN}"
      }
    }
  }
}
```

请用户在本地环境变量中提供 `JUSTONEAPI_TOKEN`（启动 Cursor 的进程须继承该变量），然后重载连接。未解析的占位符不等于认证成功。

### 3. Claude Code（API Token 环境变量）

合并到已获准范围的 `.mcp.json`：

```json
{
  "mcpServers": {
    "justoneapi": {
      "type": "http",
      "url": "https://mcp.justoneapi.com/mcp",
      "headers": {
        "Authorization": "Bearer ${JUSTONEAPI_TOKEN}"
      }
    }
  }
}
```

用 `/mcp` 检查连接与工具状态。

### 4. Codex CLI / IDE（DCR OAuth）

先检查 `codex mcp add --help` 是否支持 `--oauth-client-registration`：

```bash
codex mcp add justoneapi \
  --url https://mcp.justoneapi.com/mcp \
  --oauth-client-registration dcr
```

若未自动发起登录，运行：

```bash
codex mcp login justoneapi --oauth-client-registration dcr
```

缺少 DCR 选项时说明版本要求，不反复尝试默认 CIMD。让用户在浏览器完成登录、Token 选择与授权。

### 5. ChatGPT 网页版 / Claude 网页版（界面手动引导）

- **ChatGPT 网页版**：Plugins → + → Add custom MCP server → 填 `https://mcp.justoneapi.com/mcp` → 认证选 OAuth → 展开 Advanced OAuth settings → 选择 **Dynamic Client Registration (DCR)**（注册地址 `https://auth.justoneapi.com/oauth2/register`），勾选 `mcp:account:read` 后登录授权。
- **Claude 网页版**：Plugins → Add → Add custom connector → 填 `https://mcp.justoneapi.com/mcp` → Sign in now → **Use your own OAuth client** → Client ID 填 `justoneapi-claude-web`，Client Secret 留空 → 登录并授权。

---

## 三、免费验证步骤

1. **OAuth 连接验证**：工具在当前客户端加载且用户完成登录后，免费调用一次 `get_account_balance`（参数 `{}`），只报告授权是否通过。
2. **目录连通性验证（免费、无需登录）**：
   - 调用 `search_endpoints`，参数 `{"query":"小红书笔记评论","platform":"xiaohongshu","limit":1}`
   - 从真实结果取 `endpoint_id`，调用 `get_endpoint_schema`，确认返回接口与必填参数。
3. **结果汇报规范**：
   - 分开说明：**配置已保存** / **目录已连通** / **OAuth 验证通过** / **等待用户操作**。
   - 若仅通过外部脚本做匿名 HTTP 协议检测，须说明这只是服务可达性验证，不代表目标客户端会话已载入工具。
   - 接入验证回复中隐去具体余额数值、账号详情与凭据。
