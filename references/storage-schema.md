# 本地存储库结构说明 (`wechat_repo/`)

默认存储目录为当前工作区下的 `wechat_repo/`（可通过 `--repo <path>` 自定义）。

## 目录布局

```text
wechat_repo/
├── wechat_archive.db          # SQLite 主库（WAL 模式，自动建表与去重）
├── articles/                  # 按公众号分目录归档的 Markdown 文章库
│   └── <公众号名称或gh_id>/
│       └── YYYY-MM-DD_<文章标题>_<sn8>.md
├── raw/                       # 原始 JSON 响应归档（按文章 key 存储）
└── reports/                   # 每次监测或批量采集生成的 Markdown 汇报
```

## SQLite 数据表设计 (`wechat_archive.db`)

1. **`accounts`（公众号表与监测清单）**
   - `account_key` (PRIMARY KEY): 优先 `gh_id`，其次 `wx_biz`，其次 `wx_id`
   - `gh_id`, `wx_id`, `wx_biz`, `name`, `description`, `avatar_url`, `account_type`
   - `principal_json`, `basic_info_json`, `original_count`
   - `is_monitored` (0/1): 是否加入更新监测列表
   - `last_checked_at`, `last_article_time`, `created_at`, `updated_at`

2. **`articles`（去重文章主表）**
   - `article_key` (PRIMARY KEY): 规范化唯一标识（优先 `sn`，次选 `biz:mid:idx`，兜底 URL SHA256 前 16 位）
   - `account_key`, `account_name`, `gh_id`, `biz`, `mid`, `idx`, `sn`
   - `title`, `author`, `digest`, `pub_time`, `art_url`, `long_url`, `cover_url`
   - `province_name`, `copyright_stat`, `text_content`, `html_content`, `picture_urls_json`
   - `md_path`, `raw_json_path`, `source_type` (`monitor` / `keyword` / `url` / `popular` / `low_follower`)
   - `has_detail` (0/1), `first_seen_at`, `updated_at`

3. **`article_metrics_history`（互动指标时间序列）**
   - `id` (AUTOINCREMENT), `article_key`, `captured_at`
   - `read_num`, `like_num`, `look_num`, `share_num`, `collect_num`, `reward_count`, `comment_count`
   - 可追踪同一篇文章在不同时间点的阅读/点赞增长曲线。

4. **`article_comments`（评论与回复表）**
   - `comment_uid` (PRIMARY KEY), `article_key`, `content_id`, `parent_content_id`
   - `nick_name`, `content`, `like_num`, `create_time`, `province_name`, `is_top`, `captured_at`

5. **`monitor_runs`（采集与监测运行记录）**
   - `run_id`, `mode`, `target`, `started_at`, `finished_at`, `status`
   - `new_articles_count`, `updated_articles_count`, `api_calls_count`
   - `balance_before`, `balance_after`, `currency`, `report_path`, `notes`

6. **`api_call_logs`（API 调用审计日志）**
   - `id`, `called_at`, `endpoint`, `http_status`, `biz_code`, `latency_ms`, `params_json`（**已自动剔除 `token` 字段**）

## Markdown 文章格式

每篇采集了正文的文档自动生成带 YAML Frontmatter 的 `.md` 文件，可直接导入 Obsidian、Logseq 或本地 RAG 知识库：

```markdown
---
title: "文章标题"
account: "公众号名称"
gh_id: "gh_xxx"
author: "作者"
pub_time: "2026-11-26 09:00:00"
url: "https://mp.weixin.qq.com/s?..."
read_num: 12345
like_num: 120
collected_at: "2026-11-27T06:35:00+08:00"
---

# 文章标题

正文内容...
```
