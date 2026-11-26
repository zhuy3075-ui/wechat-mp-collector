---
name: wechat-mp-collector
description: >-
  Collect WeChat Official Account (微信公众号) articles, monitor specific public accounts
  for newly published updates, track article engagement metrics, and archive everything into
  a deduplicated local repository (SQLite + Markdown + Raw JSON) using JustOneAPI.
  Automatically installs and verifies the hosted JustOneAPI MCP server
  (https://mcp.justoneapi.com/mcp per https://justoneapi.com/agents.md?v=2026-11-24)
  for the current client on first use, and checks API key validity, account balance, and
  token quota for free before every collection run. Use when the user asks to install or
  connect JustOneAPI MCP, scrape/collect WeChat articles by keyword, URL, or trending list,
  monitor a WeChat Official Account for updates, check JustOneAPI key/balance, or
  query/export the local WeChat article archive.
---

# 微信公众号采集与监测 Skill (`wechat-mp-collector`)

本 Skill 内置 **JustOneAPI 远程 MCP 自动安装与免费验证**，并基于 **JustOneAPI 微信公众号全部 32 个有效接口**，封装了“**自动接入 MCP → 免费前置 Key/额度检查 → 接口采集或增量监测 → 本地存储库归档（SQLite + Markdown + Raw JSON）**”的一站式工作流。

---

## 第 0 步：首次使用自动安装并验证 JustOneAPI MCP

当激活本 Skill 时，**先检查当前客户端是否已接入 `justoneapi` MCP（`https://mcp.justoneapi.com/mcp`）以及本地密钥是否就绪**：

1. **新手口语化配密钥引导（零门槛）**：
   - 若尚未检测到 `JUSTONEAPI_TOKEN`（环境变量或 `.env`），不要让小白手动建隐藏文件！主动提供两种最简单的选择：
     - **安全模板方式（推荐）**：主动在项目根目录帮用户生成空的 `.env` 模板（含 `JUSTONEAPI_TOKEN=` 占位行）并确保 `.env` 已写入 `.gitignore`，告诉用户“双击打开 `.env`，把密钥粘在等号后面保存就行”；
     - **OAuth 网页授权方式**：若客户端支持 OAuth（如 Antigravity），提醒用户直接在 **MCP Servers → justoneapi** 点 **Authenticate** 浏览器登录授权即可，无需手粘密钥。
2. **已加载 `justoneapi` MCP 工具时**：直接复用，无需重复安装。
3. **尚未配置或首次在新环境使用时**：自动运行内置安装脚本（安全合并配置、不覆盖其他服务、不写入明文 Token，并自动执行免费目录验证）：
   ```bash
   python .agents/skills/wechat-mp-collector/scripts/setup_mcp.py --client auto
   # 或通过统一入口：
   python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py setup-mcp --client auto
   ```
   支持按客户端指定 `--client antigravity-global|antigravity-workspace|cursor|claude-code|codex`。
4. **验证与提示规范**（详阅 [references/mcp-setup.md](./references/mcp-setup.md)）：
   - 存在同名不同地址的冲突项时，脚本会安全中止并输出差异；先向用户说明差异，经用户确认后再加 `--force`。
   - 若为网页端客户端（ChatGPT 网页版 / Claude 网页版）或需要浏览器登录授权，按 [references/mcp-setup.md](./references/mcp-setup.md) 引导用户完成 OAuth 授权。
   - 如实区分汇报：**配置已保存** / **目录已连通** / **OAuth 验证通过** / **等待用户重载或授权**；接入验证回复中隐去余额数值、账号详情与凭据。

---

## 核心采集原则（必须严格遵守）

1. **防模糊提问自动澄清（解决 MCP 需求过宽导致匹配不准或误扣费）**：
   - 当用户的描述过于宽泛（例如只说“帮我抓点公众号数据”“帮我查一下小红书/抖音”），缺少以下任意关键信息时，**禁止猜测接口或直接发起付费调用**：
     1. **平台与数据类型**（如：微信公众号文章 / 账号历史发文 / 小红书笔记评论 / 抖音视频）
     2. **具体对象**（关键词、公众号名称/链接、或博主/笔记链接）
     3. **时间与数量上限**（例如：近 7 天、最多前 5 篇或最多 2 页）
     4. **内容深度**（只要标题列表，还是要抓正文 + 阅读点赞 + 评论）
   - 必须先用大白话向用户抛出 **2–3 个简短选择题** 确认需求，再给出预计调用范围，等用户明确点头后才开始执行。
2. **每次采集前强制监测 Key 有效性与剩余额度（免费）**：
   - 脚本 [wechat_collector.py](./scripts/wechat_collector.py) 在任何付费采集/监测命令执行前，都会自动调用 JustOneAPI MCP 的免费工具 `get_account_balance` 与 `get_usage_summary`（**零费用**）校验：
     - Token 是否有效（状态为 `VALID`）
     - 账户可用余额是否满足阈值（默认 `> 0`，新账号免费测试次数需用户明确确认后追加 `--allow-zero-balance`）
     - 单 Token 消费限额（如有设置）是否仍有余量
   - 若校验不通过，立即中止，绝不发起任何计费请求。
2. **先计划、后取数，严控额度消耗**：
   - 批量翻页或抓正文前，优先使用 `--dry-run` 向用户汇报预计调用接口、翻页数与上限（`--max-calls` / `--max-articles` / `--max-new-details`），确认后再执行。
3. **严禁泄露凭据**：
   - Token 仅通过环境变量 `JUSTONEAPI_TOKEN` 或本地 `.env` 提供；绝不在对话、日志、SQLite、Markdown 或源码中输出真实 Token 值。

---

## 快速操作指南

脚本路径：`.agents/skills/wechat-mp-collector/scripts/wechat_collector.py`  
默认本地存储库：`./wechat_repo/`（可通过 `--repo <路径>` 指定）。

### 1. 自动安装 / 检查 JustOneAPI MCP 与 Key 额度（免费）

```bash
# 自动安装 JustOneAPI MCP 到当前客户端并执行免费验证
python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py setup-mcp --client auto

# 单独检测 Key 有效性、状态与剩余额度（免费）
python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py check-key --info-only
```

### 2. 直接采集相关文章

- **按关键词采集（可选抓正文与互动指标）**：
  ```bash
  # 先预览计划（免费前置检查 + 不消耗数据额度）
  python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py --dry-run \
    collect-keyword "AI Agent" --pages 1 --sort LATEST --fetch-detail --with-metrics --max-articles 10

  # 确认后正式采集（支持 --time ONE_DAY|SEVEN_DAYS|HALF_YEAR 自动切 V1）
  python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py \
    collect-keyword "AI Agent" --pages 1 --sort LATEST --fetch-detail --with-metrics --max-articles 10
  ```
- **按文章链接采集（自动兼容短链与标准长链）**：
  ```bash
  python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py \
    collect-url "https://mp.weixin.qq.com/s/xxxxxx" --with-metrics --with-comments --max-comment-pages 1
  ```
- **采集热门榜 / 低粉爆款榜**：
  ```bash
  python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py \
    collect-hot --mode popular --pages 1 --max-articles 20
  python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py \
    collect-hot --mode low-follower --range 7d --pages 1 --max-articles 20
  ```

### 3. 监测某个公众号的更新情况

1. **搜索或直接添加要监测的公众号**：
   ```bash
   # 方式 A：先搜索确认公众号（保存至本地 accounts 表）
   python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py search-account "人民日报"

   # 方式 B：按名称 / gh_id / wx_id / biz 加入监测名单
   python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py monitor-add --name "人民日报"
   # 若已知 gh_ 原始 ID，可直接零费用写入监测名单：
   python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py monitor-add --ghid "gh_363b924965e9" --name "人民日报"
   ```
2. **执行增量更新监测并生成 Markdown 报告**：
   ```bash
   # 自动检测 Key 与余额 → 拉取历史文章 V3 → 遇到已归档文章自动停止翻页 → 新文章抓正文并写报告
   python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py \
     monitor-run --max-pages 2 --fetch-detail --with-metrics --max-new-details 10
   ```
3. **查看/管理监测名单（本地零费用）**：
   ```bash
   python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py monitor-list
   python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py monitor-remove "人民日报"
   ```
4. **追踪已归档文章的阅读/点赞趋势**：
   ```bash
   python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py refresh-metrics --limit 10 --with-comment-count
   ```

### 4. 查询与导出本地存储库（零费用）

```bash
python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py repo-stats
python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py repo-search "关键词"
python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py repo-export --format md
```

---

## 详细参考文档（按需查阅）

- **JustOneAPI MCP 全客户端接入与免费验证规范**：[references/mcp-setup.md](./references/mcp-setup.md)
- **32 个微信公众号有效接口参数、推荐版本与错误码速查**：[references/api-catalog.md](./references/api-catalog.md)
- **本地存储库目录结构、SQLite 表结构与 Markdown 规范**：[references/storage-schema.md](./references/storage-schema.md)

## 定时监测建议

若用户希望每天或每小时自动巡检公众号更新，可建议用户使用 `/schedule` 或 `/automation` 定时触发 `monitor-run` 命令，每次自动在 `wechat_repo/reports/` 生成增量更新报告。
