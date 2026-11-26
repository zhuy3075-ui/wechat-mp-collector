# JustOneAPI 微信公众号接口完整参考手册

- **Base URL**: `https://api.justoneapi.com`
- **认证方式**: 所有 REST 接口均需传入 `token`（GET 接口放 Query 参数，POST 接口按各接口要求放 `application/x-www-form-urlencoded` 表单体或 Query 参数）。严禁将真实 Token 写入源码、日志或公开文档。
- **免费前置检查（MCP 端点）**: `https://mcp.justoneapi.com/mcp`（Streamable HTTP，`Authorization: Bearer <JUSTONEAPI_TOKEN>`）提供免费的 `get_account_balance` 与 `get_usage_summary`，可在每次采集前零费用校验 Key 状态、账户余额与单 Token 额度。
- **超时建议**: 建议 60–120 秒（脚本默认 90 秒）。
- **有效接口总数**: 32 个（截至 2026-11-27 全部处于非废弃状态；以下标注官方 `recommended` 推荐版本与实时 24h 健康度参考）。

---

## 一、全局业务码与重试策略

| `code` | 含义 | 是否计费 | 处理策略 |
| :--- | :--- | :--- | :--- |
| `0` | 成功 | 是 | 正常解析 `data` |
| `100` | Token 无效或已失效 | 否 | 立即中止，提示检查 `JUSTONEAPI_TOKEN` |
| `101` | 白名单校验失败 | 否 | 立即中止，提示在控制台配置 IP 白名单 |
| `202` | 当前接口版本不支持该参数值 | 否 | 切换推荐版本或检查参数枚举 |
| `300` | 接口不存在或已失效 | 否 | 检查路径或切换同族其他版本 |
| `301` | 采集失败，请重试 | 否 | 指数退避重试（最多 2–3 次） |
| `302` | 超出速率限制 | 否 | 退避等待后重试 |
| `303` | 超出每日配额（HTTP 429） | 否 | 立即中止当日该接口采集 |
| `400` | 参数错误 | 否 | 检查必填项、长短链格式或 `gh_` / `biz` 类型 |
| `404` | 接口或资源不存在 | 否 | 检查 URL/ID 是否已删除 |
| `500` / `503` | 服务端错误/暂不可用 | 否 | 短暂退避重试 |
| `600` | 权限不足 | 否 | 立即中止，检查控制台接口权限 |
| `601` | 账户共享余额不足 | 否 | 立即中止，提示充值 |
| `602` | 当前 Token 消费限额超限 | 否 | 立即中止，提示调整 Token 限额 |

---

## 二、账号发现与信息类（8 个接口）

| 接口名称 | 方法与路径 | 参数（`*` 必填） | 版本选择与说明 |
| :--- | :--- | :--- | :--- |
| **账号搜索 V3** ⭐推荐 | `POST /api/weixin/search-account/v3` | Form: `token*`, `keyword*`, `page`(默认1) | **首选**（健康度 100%）。直接返回 `wx_id`、`wx_biz`、`wx_user`(`gh_...`)、`wx_name`、`headImgUrl`、`description`。 |
| 账号搜索 V2 | `POST /api/weixin/search-account/v2` | Form: `token*`, `keyword*`, `currentPage`(1), `offset`(0), `cookies_buffer` | 支持偏移量与连续状态翻页（健康度 100%），适合广泛发现。 |
| 账号搜索 V1 | `POST /api/weixin/search-account/v1` | Query: `token*`, `keyword*`, `page`(1) | 每页仅 1 条结果（健康度 100%），参数在 Query。 |
| **账户基本信息 V2** ⭐推荐 | `GET /api/weixin/get-account-basic-info/v2` | Query: `token*`, `biz*` | **首选**（健康度 100%）。按 `biz` 获取“关于”页公开资料（简介、认证、名称历史等键值对）。 |
| 账户基本信息 V1 | `GET /api/weixin/get-account-basic-info/v1` | Query: `token*`, `name*` | 按精确公众号名称查基础资料（`name`, `biz`, `wxid`, `type`, `avatar`, `desc`；健康度 100%）。 |
| 账号原始 ID V1 | `GET /api/weixin/get-account-original-id/v1` | Query: `token*`, `biz*` | 通过 `biz` 反查 `gh_` 原始 ID（`user_name`），以及名称、简介、头像（健康度 97%）。 |
| 账号主体信息 V1 | `GET /api/weixin/get-account-principal-info/v1` | Query: `token*`, `biz` / `url` / `wxid`（三选一） | 查询运营主体、企业/机构名、认证类型、注册时间、主体变更记录（健康度 79%）。 |
| 账号原创文章数 V1 | `GET /api/weixin/get-account-original-count/v1` | Query: `token*`, `ghid` / `url`（二选一） | 查询账号累计原创文章数（健康度 100%）。 |

---

## 三、账号历史文章与更新监测类（3 个接口）

| 接口名称 | 方法与路径 | 参数（`*` 必填） | 版本选择与说明 |
| :--- | :--- | :--- | :--- |
| **账户历史文章 V3** ⭐推荐 | `POST /api/weixin/get-account-history-articles/v3` | Form: `token*`, `wxid*`, `cursor` | **监测首选**（健康度 100%）。接受微信号或 `gh_` 原始 ID；每篇文章一条扁平记录（`pub_time`, `title`, `sn`, `art_url`, `pic_url`），返回 `cursor` 翻页。 |
| 账户历史文章 V1 | `POST /api/weixin/get-account-history-articles/v1` | Form: `token*`, `username*`(`gh_`), `offset`, `itemShowType`(`ARTICLE`/`VIDEO`/`AUDIO`/`IMAGE`) | 健康度 97%。支持按内容标签页筛选（文章/视频/音频/图片），`next_offset` 翻页，`is_end=1` 终止。 |
| 账户历史文章 V2 | `POST /api/weixin/get-account-history-articles/v2` | Form: `token*`, `ghid` / `url`（二选一）, `offset` | 健康度 85%。可直接用一篇历史文章 URL 拉取该号文章列表。 |

---

## 四、文章搜索与榜单发现类（5 个接口）

| 接口名称 | 方法与路径 | 参数（`*` 必填） | 版本选择与说明 |
| :--- | :--- | :--- | :--- |
| **文章搜索 V3** ⭐推荐 | `POST /api/weixin/search-article/v3` | Form: `token*`, `keyword*`, `sortType`(`COMPREHENSIVE`/`LATEST`/`HOT`), `cursor` | **首选**（健康度 100%）。结构简洁，直接返回 `list: [{wx_name, pub_time, title, desc, art_url, pic_url}]` 与 `cursor`。 |
| 文章搜索 V1 | `POST /api/weixin/search-article/v1` | Form: `token*`, `keyword*`, `publishTimeType`(`ALL`/`ONE_DAY`/`SEVEN_DAYS`/`HALF_YEAR`), `sortType`, `currentPage`(1), `offset`(0), `cookies_buffer` | 健康度 100%。**需要按发布时间范围筛选时使用**（1天/7天/半年）。 |
| 文章搜索 V2 | `POST /api/weixin/search-article/v2` | Form: `token*`, `keyword*`, `subSearchType`(`ALL`/`FOLLOWED`/`LATEST`/`RECENT_READ`/`HOT`), `currentPage`, `offset`, `cookies_buffer` | 健康度较低（55%），仅作特定分类流备选。 |
| 热门文章排行榜 V1 | `GET /api/weixin/get-popular-articles/v1` | Query: `token*`, `page`(1) | 健康度 100%。近 3 天热门文章榜，含阅读/点赞/在看/分享/评论/热度分。注意跨页若 `stat_date` 变化需从第 1 页重拉。 |
| 低粉爆款文章 V1 | `GET /api/weixin/get-low-follower-viral-articles/v1` | Query: `token*`, `date`(`YYYY-MM-DD`, 默认昨天), `range`(`3d`/`7d`/`30d`, 默认`7d`), `page`(1) | 健康度 100%。发现小号爆文，含账号日常阅读均值、爆文倍率 `boost_ratio`、`burst_score`。翻页保持相同 `date` 和 `range`。 |

---

## 五、文章详情、互动指标与评论类（13 个接口）

| 接口名称 | 方法与路径 | 参数（`*` 必填） | 版本选择与说明 |
| :--- | :--- | :--- | :--- |
| **文章详情 V6** ⭐推荐 | `GET /api/weixin/get-article-detail/v6` | Query: `token*`, `articleUrl*` | **正文采集首选**（健康度 99%）。**同时支持长链和短链**，一次返回纯文本 `text`、正文片段 `html`、图片列表 `picture_url_list` 及完整元数据。 |
| **文章详情与指标 V1** ⭐组合推荐 | `GET /api/weixin/get-article-detail-with-metrics/v1` | Query: `token*`, `articleUrl*`（标准长链） | **正文+互动一步到位**（健康度 100%）。仅接收含 `__biz/mid/idx/sn` 的标准长链（短链需先转换），同时返回正文与 `appmsg_bar_data`（阅读/点赞/在看/分享/收藏/赞赏/评论数）。 |
| 文章详情 V4 | `GET /api/weixin/get-article-detail/v4` | Query: `token*`, `articleUrl*` | 健康度 100%。返回完整 HTML 网页文档，适合整页存档。 |
| 文章详情 V3 | `GET /api/weixin/get-article-detail/v3` | Query: `token*`, `articleUrl*`, `mode`(`TEXT`/`RICH_TEXT`) | 健康度 100%。适用于包含视频内容的文章。 |
| 文章详情 V2 | `GET /api/weixin/get-article-detail/v2` | Query: `token*`, `articleUrl*` | 健康度 100%。结构化详情字段与 HTML 片段。 |
| 文章详情 V1 | `GET /api/weixin/get-article-detail/v1` | Query: `token*`, `articleUrl*`, `mode`(`TEXT`/`RICH_TEXT`) | 健康度 99%。支持纯文本/富文本切换。 |
| 文章详情 V5 | `GET /api/weixin/get-article-detail/v5` | Query: `token*`, `articleUrl*` | 健康度 93%。轻量元数据与状态检查。 |
| **文章指标 V3** ⭐推荐 | `GET /api/weixin/get-article-metrics/v3` | Query: `token*`, `articleUrl*`（标准长链） | **指标监测首选**（健康度 100%）。返回 `read_num`, `like_num`, `look_num`, `share_num`, `collect_num`, `reward_count`。 |
| 文章指标 V2 | `GET /api/weixin/get-article-metrics/v2` | Query: `token*`, `articleUrl*` | 健康度 100%。比 V3 多返回**评论数与评论状态**。 |
| 文章指标 V1 | `GET /api/weixin/get-article-metrics/v1` | Query: `token*`, `articleUrl*`（须以 `#rd` 或 `#wechat_redirect` 结尾） | 健康度 100%。基础阅读/点赞/在看计数。 |
| 文章链接转换 V1 | `GET /api/weixin/convert-article-link/v1` | Query: `token*`, `link*` | 健康度 100%。将短链 `mp.weixin.qq.com/s/xxx` 转为含 `__biz/mid/idx/sn` 的标准长链。 |
| 文章评论 V1 | `POST /api/weixin/get-article-comment/v1` | Form: `token*`, `articleUrl*`, `buffer` | 健康度 98%。获取顶级评论，按 `buffer` 和 `continue_flag` 游标翻页。 |
| 文章评论回复 V1 | `GET /api/weixin/get-article-sub-comment/v1` | Query: `token*`, `articleUrl*`, `contentId*` | 健康度 100%。获取某条顶级评论下的二级回复。 |

---

## 六、辅助生态类（3 个接口）

| 接口名称 | 方法与路径 | 参数（`*` 必填） | 说明 |
| :--- | :--- | :--- | :--- |
| 搜索建议 V1 | `GET /api/weixin/search-suggestions/v1` | Query: `token*`, `keyword*`, `businessType`(默认`ALL`) | 扩展或优化检索关键词（健康度 100%）。 |
| 微信指数搜索 V1 | `GET /api/weixin/search-wechat-index/v1` | Query: `token*`, `keyword*` | 查询关键词微信指数趋势（健康度 100%）。 |
| 小程序搜索 V1 | `POST /api/weixin/search-miniprogram/v1` | Form: `token*`, `keyword*`, `currentPage`(1), `offset`(0), `cookies_buffer` | 搜索关联微信小程序（健康度 100%）。 |
