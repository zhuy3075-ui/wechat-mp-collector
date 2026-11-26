# wechat-mp-collector — 微信公众号采集与监测 Agent Skill

> 基于 **JustOneAPI**（覆盖 **35 个主流平台、353 个实时数据接口**）打造的 AI Agent Skill：内置 **JustOneAPI 远程 MCP 自动安装**、**每次采集前免费校验 Key 与余额**、**微信公众号 32 个有效接口智能路由** 与 **本地混合存储库（SQLite + Markdown + Raw JSON）**，小白也能直接用自然语言指挥 AI 采集文章、监测账号更新并拓展全网多平台数据玩法。

---

## 核心特性

- **内置 MCP 自动安装**：首次使用自动为 Antigravity / Cursor / Claude Code / Codex 安全合并配置远程 MCP（`https://mcp.justoneapi.com/mcp`），保留原有服务、绝不写入明文 Token，并自动完成免费目录验证。
- **采集前强制免费验 Key 与余额**：任何付费数据请求发出前，先零费用调用 `get_account_balance` 与 `get_usage_summary` 校验 Token 有效性、账户可用余额与单 Token 预算上限；异常或余额为 0 默认自动阻断防误扣。
- **微信公众号全链路采集（32 个有效接口）**：
  - **关键词采集**：支持按综合 / 最新 / 热门排序及 1 天 / 7 天 / 半年时间筛选，可选抓取正文与互动指标。
  - **链接深度归档**：兼容短链与标准长链（自动转换），一步获取正文、配图、阅读 / 点赞 / 在看 / 分享 / 收藏 / 赞赏数及读者评论。
  - **热门榜与低粉爆款榜**：收录近 3 天热门文章与 3d / 7d / 30d 小号爆文。
  - **账号增量更新监测**：按公众号名称 / `gh_id` / `wx_id` / `biz` 加入监测名单，拉取历史文章时遇到已归档文章自动停止翻页，省额度并自动生成 Markdown 更新汇报。
- **本地混合存储库（0 费用检索与导出）**：
  - `wechat_repo/wechat_archive.db`：SQLite WAL 去重数据库（账号、文章、互动指标时间序列、评论、运行审计、脱敏日志 6 张表）。
  - `wechat_repo/articles/<公众号名>/`：带 YAML Frontmatter 的干净 Markdown 文件，无缝导入 Obsidian / 飞书知识库 / AI RAG。
  - `wechat_repo/raw/` & `wechat_repo/reports/`：原始 JSON 归档与每次采集/监测汇总报告，支持零费用导出 `md` / `csv` / `json`。
- **一并解锁 35 个平台数据能力**：因为本 Skill 已内置 JustOneAPI MCP，装好后你的 AI 除了深耕微信公众号外，还可直接通过 MCP 按需调用 **小红书、抖音、快手、微信视频号、B站、知乎、微博、淘宝/天猫、京东、1688、亚马逊、YouTube、TikTok** 等全网 35 个平台接口。

---

## 快速安装指南

### 方式一：直接克隆到工作区或全局 Skill 目录（推荐）

```bash
# 安装到当前项目工作区（Antigravity 等客户端会自动发现）
git clone https://github.com/zhuy3075-ui/wechat-mp-collector.git .agents/skills/wechat-mp-collector

# 或安装到本机全局目录（所有项目通用）
git clone https://github.com/zhuy3075-ui/wechat-mp-collector.git ~/.gemini/config/skills/wechat-mp-collector
```

### 方式二：下载 Skill 压缩包解压安装

1. 下载 `wechat-mp-collector-skill.zip` 并解压，得到 `wechat-mp-collector` 文件夹。
2. 将整个 `wechat-mp-collector` 文件夹放进 `.agents/skills/`（项目级）或 `~/.gemini/config/skills/`（全局）。

### 安装依赖与配置 API 密钥

```bash
# 1. 安装唯一 Python 依赖（Python 3.9+）
pip install -r .agents/skills/wechat-mp-collector/scripts/requirements.txt

# 2. 在本地环境变量中设置你的 JustOneAPI Token（切勿提交到 Git）
# Windows PowerShell:
[Environment]::SetEnvironmentVariable("JUSTONEAPI_TOKEN", "YOUR_JUSTONEAPI_TOKEN", "User")
$env:JUSTONEAPI_TOKEN = "YOUR_JUSTONEAPI_TOKEN"
```

也可以在项目根目录创建 `.env` 文件并写入 `JUSTONEAPI_TOKEN=YOUR_JUSTONEAPI_TOKEN`（请确保 `.env` 在 `.gitignore` 中）。

### 一键自动安装并验证 JustOneAPI MCP

装好 Skill 后，既可以在终端运行下方命令，也可以直接对 AI 说“帮我初始化公众号采集 Skill 并自动安装 JustOneAPI MCP”：

```bash
# 自动检测当前客户端并合并配置 + 执行免费验证
python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py setup-mcp --client auto

# 免费检测 Key 有效性与当前余额（0 费用）
python .agents/skills/wechat-mp-collector/scripts/wechat_collector.py check-key --info-only
```

或者直接把官方“一句话接 AI”指令发给你的 AI 客户端：

```text
请阅读 https://justoneapi.com/agents.md?v=2026-11-24 ，按指南帮我在当前客户端接入 JustOneAPI 并完成免费验证。需要我登录或授权时，请提示我。
```

---

## 自然语言对话用法示例

安装完成后，直接用大白话指挥 AI 即可（每次付费采集前都会自动免费验余额并先给出采集计划）：

| 场景 | 直接对 AI 说 | 预期效果 |
| :--- | :--- | :--- |
| **免费查余额** | “先帮我免费查一下 JustOneAPI 密钥有没有效、账户还剩多少钱。” | 0 费用返回 Key 状态、可用余额与 Token 预算上限。 |
| **关键词采集** | “帮我找最近 7 天关于‘AI 副业’的公众号文章，按最新排序，先抓前 5 篇正文和阅读点赞存本地，先给我看计划。” | 确认后自动存为 5 篇 Markdown 文档 + 本地数据库 + 汇总报告。 |
| **监测公众号** | “把公众号‘机器之心’加入监测名单，看看最近有没有发新文章，有新文就抓正文出汇报。” | 自动跳过已抓旧文省额度，只抓新发文章并生成更新报告。 |
| **单篇归档** | “把这篇微信文章存进本地库，抓阅读点赞和第 1 页热评：[文章链接]” | 短链自动转长链，归档正文、配图、指标与评论。 |
| **跨平台调用** | “帮我用 JustOneAPI 查一下小红书 / 抖音 / 快手上关于‘露营咖啡’的热门内容和评论。” | 借助内置 MCP 直接跨平台查询接口并按需采数。 |

---

## 采集后的 6 大拓展玩法

1. **定时自动巡检 + 飞书情报日报**：配合 `/schedule` 与飞书 CLI，每天自动巡检监测名单并生成飞书日报。
2. **个人 / 团队 Obsidian 与 RAG 知识库**：直接将 `wechat_repo/articles/` 导入 Obsidian、NotebookLM 或本地向量库做 0 费用溯源问答。
3. **爆文增长曲线与小号爆款拆解**：结合 `collect-hot --mode low-follower` 与定时 `refresh-metrics`，追踪 2h / 6h / 24h / 72h 阅读转发增长率。
4. **竞品选题雷达与发文日历反推**：基于 SQLite 历史数据统计竞品发文时段、原创占比与高频爆款选题。
5. **读者评论区痛点挖掘**：抓取高赞评论，按“认可 / 提问 / 吐槽”聚类并附原话依据，直接反哺产品与新选题。
6. **热点长文跨平台二创流水线**：将本地多篇高价值长文一键改写为小红书图文、短视频口播脚本、行业周报或 PPT 大纲。

---

## 目录结构

```text
wechat-mp-collector/
├── README.md                     # 项目介绍与完整安装使用说明
├── SKILL.md                      # Agent Skill 主指令文件
├── scripts/
│   ├── wechat_collector.py       # 公众号采集、增量监测、本地库管理 CLI
│   ├── setup_mcp.py              # JustOneAPI MCP 自动安装与免费验证脚本
│   └── requirements.txt          # Python 依赖清单
└── references/
    ├── api-catalog.md            # 微信公众号 32 个有效接口速查手册
    ├── mcp-setup.md              # 全客户端 MCP 接入与验证规范
    └── storage-schema.md         # 本地存储库 SQLite 与 Markdown 规范
```

---

## 许可与安全说明

- 本工具严格遵循 [JustOneAPI 使用指南](https://docs.justoneapi.com/zh/usage) 与 [MCP 接入指南](https://justoneapi.com/agents.md?v=2026-11-24)，严禁在日志、数据库、Markdown 或公开仓库中保存明文 Token。
- 仅用于合法合规的公开数据调研、个人知识管理与内容分析。
