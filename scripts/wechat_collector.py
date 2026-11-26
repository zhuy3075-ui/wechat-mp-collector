#!/usr/bin/env python3
"""
WeChat Official Account Collector & Monitor (JustOneAPI)
========================================================
Features:
  1. Mandatory free pre-flight check of API Key validity, token status,
     account balance, and token budget before EVERY collection/monitoring run.
  2. Direct article collection (by keyword, URL, popular/low-follower rankings).
  3. Continuous account update monitoring with smart incremental stop & reports.
  4. Hybrid local repository: SQLite (deduplicated + time-series metrics + audit)
     + Markdown knowledge base (YAML frontmatter) + Raw JSON snapshots.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

# Ensure UTF-8 output on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

API_BASE = "https://api.justoneapi.com"
MCP_URL = "https://mcp.justoneapi.com/mcp"
TZ_CN = timezone(timedelta(hours=8))

VALID_TOKEN_STATUSES = {"VALID", "ACTIVE", "ENABLED", "NORMAL"}
FATAL_BIZ_CODES = {
    100: "Token 无效或已失效，请检查 JUSTONEAPI_TOKEN",
    101: "白名单校验失败，请在 JustOneAPI 控制台检查 IP 白名单",
    300: "接口不存在或已失效",
    303: "超出每日配额（HTTP 429），已停止采集，本次请求不计费",
    600: "权限不足，请在控制台检查该接口权限",
    601: "账户共享余额不足，已停止采集，请充值后重试",
    602: "当前 Token 累计消费限额已达上限，请调整 Token 额度",
}
RETRYABLE_BIZ_CODES = {301, 302, 500, 503}


def now_iso() -> str:
    return datetime.now(TZ_CN).isoformat(timespec="seconds")


def now_stamp() -> str:
    return datetime.now(TZ_CN).strftime("%Y-%m-%d_%H%M%S")


def mask_token(token: str) -> str:
    if not token:
        return "<missing>"
    if len(token) <= 8:
        return "****"
    return f"{token[:3]}****{token[-4:]}"


def sanitize_filename(name: str, max_len: int = 60) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "untitled").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "untitled"
    return cleaned[:max_len]


def load_dotenv_token(search_dirs: List[Path]) -> Optional[str]:
    for d in search_dirs:
        env_file = d / ".env"
        if env_file.is_file():
            try:
                for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() == "JUSTONEAPI_TOKEN":
                        val = v.strip().strip('"').strip("'")
                        if val:
                            return val
            except OSError:
                pass
    return None


def resolve_token(cli_token: Optional[str], repo_dir: Path) -> str:
    if cli_token:
        return cli_token.strip()
    env_tok = os.environ.get("JUSTONEAPI_TOKEN", "").strip()
    if env_tok:
        return env_tok
    dotenv_tok = load_dotenv_token([Path.cwd(), repo_dir, repo_dir.parent])
    if dotenv_tok:
        return dotenv_tok
    raise RuntimeError(
        "未检测到 JustOneAPI Token。请设置环境变量 JUSTONEAPI_TOKEN，"
        "或在工作区 .env 中配置 JUSTONEAPI_TOKEN=xxx，或通过 --token 传入。"
    )


def parse_wechat_url_params(url: str) -> Dict[str, str]:
    if not url:
        return {}
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    return {
        "biz": (qs.get("__biz") or [""])[0],
        "mid": (qs.get("mid") or [""])[0],
        "idx": (qs.get("idx") or [""])[0],
        "sn": (qs.get("sn") or [""])[0],
    }


def is_standard_long_url(url: str) -> bool:
    p = parse_wechat_url_params(url)
    return bool(p.get("biz") and p.get("mid") and p.get("idx") and p.get("sn"))


def compute_article_key(
    sn: str = "",
    biz: str = "",
    mid: str = "",
    idx: str = "",
    url: str = "",
) -> str:
    if sn:
        return f"sn:{sn.strip()}"
    p = parse_wechat_url_params(url)
    if p.get("sn"):
        return f"sn:{p['sn']}"
    b, m, i = biz or p.get("biz", ""), mid or p.get("mid", ""), idx or p.get("idx", "")
    if b and m and i:
        return f"bmi:{b}:{m}:{i}"
    norm_url = (url or "").split("#", 1)[0].strip()
    digest = hashlib.sha256(norm_url.encode("utf-8")).hexdigest()[:20]
    return f"url:{digest}"


def normalize_pub_time(val: Any) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, (int, float)) and val > 1_000_000_000:
        return datetime.fromtimestamp(val, TZ_CN).strftime("%Y-%m-%d %H:%M:%S")
    s = str(val).strip()
    if s.isdigit() and len(s) in (10, 13):
        ts = int(s) / (1000 if len(s) == 13 else 1)
        return datetime.fromtimestamp(ts, TZ_CN).strftime("%Y-%m-%d %H:%M:%S")
    return s


# ==============================================================================
# Local Repository (SQLite + Markdown + Raw JSON + Reports)
# ==============================================================================


class LocalRepo:
    def __init__(self, repo_dir: Path):
        self.repo_dir = repo_dir.resolve()
        self.db_path = self.repo_dir / "wechat_archive.db"
        self.articles_dir = self.repo_dir / "articles"
        self.raw_dir = self.repo_dir / "raw"
        self.reports_dir = self.repo_dir / "reports"
        for d in (self.repo_dir, self.articles_dir, self.raw_dir, self.reports_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                account_key TEXT PRIMARY KEY,
                gh_id TEXT,
                wx_id TEXT,
                wx_biz TEXT,
                name TEXT,
                description TEXT,
                avatar_url TEXT,
                account_type TEXT,
                principal_json TEXT,
                basic_info_json TEXT,
                original_count INTEGER,
                is_monitored INTEGER NOT NULL DEFAULT 0,
                last_checked_at TEXT,
                last_article_time TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_accounts_gh_id ON accounts(gh_id);
            CREATE INDEX IF NOT EXISTS idx_accounts_wx_biz ON accounts(wx_biz);
            CREATE INDEX IF NOT EXISTS idx_accounts_name ON accounts(name);
            CREATE INDEX IF NOT EXISTS idx_accounts_monitored ON accounts(is_monitored);

            CREATE TABLE IF NOT EXISTS articles (
                article_key TEXT PRIMARY KEY,
                account_key TEXT,
                account_name TEXT,
                gh_id TEXT,
                biz TEXT,
                mid TEXT,
                idx TEXT,
                sn TEXT,
                title TEXT,
                author TEXT,
                digest TEXT,
                pub_time TEXT,
                art_url TEXT,
                long_url TEXT,
                cover_url TEXT,
                province_name TEXT,
                copyright_stat TEXT,
                text_content TEXT,
                html_content TEXT,
                picture_urls_json TEXT,
                md_path TEXT,
                raw_json_path TEXT,
                source_type TEXT,
                has_detail INTEGER NOT NULL DEFAULT 0,
                first_seen_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_articles_account ON articles(account_key);
            CREATE INDEX IF NOT EXISTS idx_articles_gh_id ON articles(gh_id);
            CREATE INDEX IF NOT EXISTS idx_articles_pub_time ON articles(pub_time DESC);
            CREATE INDEX IF NOT EXISTS idx_articles_sn ON articles(sn);

            CREATE TABLE IF NOT EXISTS article_metrics_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_key TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                read_num INTEGER,
                like_num INTEGER,
                look_num INTEGER,
                share_num INTEGER,
                collect_num INTEGER,
                reward_count INTEGER,
                comment_count INTEGER,
                extra_json TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_metrics_article ON article_metrics_history(article_key, captured_at DESC);

            CREATE TABLE IF NOT EXISTS article_comments (
                comment_uid TEXT PRIMARY KEY,
                article_key TEXT NOT NULL,
                content_id TEXT,
                parent_content_id TEXT,
                nick_name TEXT,
                content TEXT,
                like_num INTEGER,
                create_time TEXT,
                province_name TEXT,
                is_top INTEGER,
                captured_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_comments_article ON article_comments(article_key);

            CREATE TABLE IF NOT EXISTS monitor_runs (
                run_id TEXT PRIMARY KEY,
                mode TEXT NOT NULL,
                target TEXT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                new_articles_count INTEGER DEFAULT 0,
                updated_articles_count INTEGER DEFAULT 0,
                api_calls_count INTEGER DEFAULT 0,
                balance_before REAL,
                balance_after REAL,
                currency TEXT,
                report_path TEXT,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS api_call_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                called_at TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                http_status INTEGER,
                biz_code INTEGER,
                latency_ms INTEGER,
                params_json TEXT
            );
            """
        )
        self.conn.commit()

    def log_api_call(
        self,
        endpoint: str,
        http_status: Optional[int],
        biz_code: Optional[int],
        latency_ms: int,
        params: Dict[str, Any],
    ) -> None:
        safe_params = {k: v for k, v in (params or {}).items() if k.lower() != "token"}
        self.conn.execute(
            """
            INSERT INTO api_call_logs (called_at, endpoint, http_status, biz_code, latency_ms, params_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso(),
                endpoint,
                http_status,
                biz_code,
                latency_ms,
                json.dumps(safe_params, ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def upsert_account(
        self,
        *,
        gh_id: str = "",
        wx_id: str = "",
        wx_biz: str = "",
        name: str = "",
        description: str = "",
        avatar_url: str = "",
        account_type: str = "",
        principal_json: Optional[str] = None,
        basic_info_json: Optional[str] = None,
        original_count: Optional[int] = None,
        is_monitored: Optional[int] = None,
        last_checked_at: Optional[str] = None,
        last_article_time: Optional[str] = None,
    ) -> str:
        account_key = (gh_id or "").strip() or (wx_biz or "").strip() or (wx_id or "").strip() or sanitize_filename(name, 40)
        ts = now_iso()

        # Check existing by key, gh_id, wx_biz, or wx_id
        row = self.conn.execute(
            """
            SELECT * FROM accounts
            WHERE account_key = ?
               OR (? != '' AND gh_id = ?)
               OR (? != '' AND wx_biz = ?)
               OR (? != '' AND wx_id = ?)
            LIMIT 1
            """,
            (account_key, gh_id, gh_id, wx_biz, wx_biz, wx_id, wx_id),
        ).fetchone()

        if row:
            account_key = row["account_key"]
            self.conn.execute(
                """
                UPDATE accounts SET
                    gh_id = COALESCE(NULLIF(?, ''), gh_id),
                    wx_id = COALESCE(NULLIF(?, ''), wx_id),
                    wx_biz = COALESCE(NULLIF(?, ''), wx_biz),
                    name = COALESCE(NULLIF(?, ''), name),
                    description = COALESCE(NULLIF(?, ''), description),
                    avatar_url = COALESCE(NULLIF(?, ''), avatar_url),
                    account_type = COALESCE(NULLIF(?, ''), account_type),
                    principal_json = COALESCE(?, principal_json),
                    basic_info_json = COALESCE(?, basic_info_json),
                    original_count = COALESCE(?, original_count),
                    is_monitored = COALESCE(?, is_monitored),
                    last_checked_at = COALESCE(?, last_checked_at),
                    last_article_time = COALESCE(?, last_article_time),
                    updated_at = ?
                WHERE account_key = ?
                """,
                (
                    gh_id,
                    wx_id,
                    wx_biz,
                    name,
                    description,
                    avatar_url,
                    account_type,
                    principal_json,
                    basic_info_json,
                    original_count,
                    is_monitored,
                    last_checked_at,
                    last_article_time,
                    ts,
                    account_key,
                ),
            )
        else:
            self.conn.execute(
                """
                INSERT INTO accounts (
                    account_key, gh_id, wx_id, wx_biz, name, description, avatar_url,
                    account_type, principal_json, basic_info_json, original_count,
                    is_monitored, last_checked_at, last_article_time, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_key,
                    gh_id,
                    wx_id,
                    wx_biz,
                    name,
                    description,
                    avatar_url,
                    account_type,
                    principal_json,
                    basic_info_json,
                    original_count,
                    is_monitored if is_monitored is not None else 0,
                    last_checked_at,
                    last_article_time,
                    ts,
                    ts,
                ),
            )
        self.conn.commit()
        return account_key

    def find_account(self, identifier: str) -> Optional[sqlite3.Row]:
        ident = identifier.strip()
        return self.conn.execute(
            """
            SELECT * FROM accounts
            WHERE account_key = ? OR gh_id = ? OR wx_id = ? OR wx_biz = ? OR name = ?
            LIMIT 1
            """,
            (ident, ident, ident, ident, ident),
        ).fetchone()

    def list_monitored_accounts(self) -> List[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM accounts WHERE is_monitored = 1 ORDER BY updated_at DESC"
        ).fetchall()

    def article_exists(self, article_key: str) -> bool:
        r = self.conn.execute("SELECT 1 FROM articles WHERE article_key = ?", (article_key,)).fetchone()
        return r is not None

    def upsert_article(
        self,
        art: Dict[str, Any],
        *,
        source_type: str,
        raw_payload: Optional[Dict[str, Any]] = None,
        metrics: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, bool]:
        """Insert or update an article. Returns (article_key, is_new)."""
        url = art.get("long_url") or art.get("art_url") or art.get("article_url") or ""
        url_p = parse_wechat_url_params(url)
        sn = art.get("sn") or url_p.get("sn", "")
        biz = art.get("biz") or url_p.get("biz", "")
        mid = art.get("mid") or url_p.get("mid", "")
        idx = art.get("idx") or url_p.get("idx", "")
        article_key = compute_article_key(sn=sn, biz=biz, mid=mid, idx=idx, url=url)

        ts = now_iso()
        existing = self.conn.execute("SELECT * FROM articles WHERE article_key = ?", (article_key,)).fetchone()
        is_new = existing is None

        gh_id = art.get("gh_id") or art.get("user_name") or ""
        account_name = art.get("account_name") or art.get("wx_name") or art.get("name") or ""
        account_key = art.get("account_key") or gh_id or biz or sanitize_filename(account_name, 40)
        title = art.get("title") or ""
        author = art.get("author") or ""
        digest = art.get("digest") or art.get("desc") or ""
        pub_time = normalize_pub_time(art.get("pub_time") or art.get("create_time"))
        art_url = art.get("art_url") or art.get("article_url") or ""
        long_url = art.get("long_url") or (art_url if is_standard_long_url(art_url) else "")
        cover_url = art.get("cover_url") or art.get("msg_cdn_url") or art.get("pic_url") or ""
        province_name = art.get("province_name") or ""
        copyright_stat = str(art.get("copyright_stat") or "")
        text_content = art.get("text_content") or art.get("text") or ""
        html_content = art.get("html_content") or art.get("html") or ""
        pic_list = art.get("picture_url_list") or []
        picture_urls_json = json.dumps(pic_list, ensure_ascii=False) if pic_list else None
        has_detail = 1 if (text_content or html_content) else (existing["has_detail"] if existing else 0)

        raw_json_path = existing["raw_json_path"] if existing else None
        if raw_payload is not None:
            safe_key = sanitize_filename(article_key, 48)
            raw_file = self.raw_dir / f"{safe_key}.json"
            raw_file.write_text(json.dumps(raw_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            raw_json_path = str(raw_file.relative_to(self.repo_dir)).replace("\\", "/")

        md_path = existing["md_path"] if existing else None
        if text_content or html_content:
            effective_metrics = metrics
            if effective_metrics is None and existing is not None:
                m_row = self.conn.execute(
                    """
                    SELECT read_num, like_num, look_num, share_num, collect_num, reward_count, comment_count
                    FROM article_metrics_history
                    WHERE article_key = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (article_key,),
                ).fetchone()
                if m_row:
                    effective_metrics = dict(m_row)
            md_path = self._write_article_markdown(
                article_key=article_key,
                account_name=account_name or (existing["account_name"] if existing else "") or gh_id or "unknown",
                gh_id=gh_id or (existing["gh_id"] if existing else ""),
                title=title or (existing["title"] if existing else "untitled"),
                author=author or (existing["author"] if existing else ""),
                digest=digest or (existing["digest"] if existing else ""),
                pub_time=pub_time or (existing["pub_time"] if existing else ""),
                url=long_url or art_url or (existing["long_url"] if existing else "") or (existing["art_url"] if existing else ""),
                cover_url=cover_url,
                text_content=text_content,
                picture_urls=pic_list,
                metrics=effective_metrics,
            )

        if is_new:
            self.conn.execute(
                """
                INSERT INTO articles (
                    article_key, account_key, account_name, gh_id, biz, mid, idx, sn,
                    title, author, digest, pub_time, art_url, long_url, cover_url,
                    province_name, copyright_stat, text_content, html_content,
                    picture_urls_json, md_path, raw_json_path, source_type,
                    has_detail, first_seen_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    article_key,
                    account_key,
                    account_name,
                    gh_id,
                    biz,
                    mid,
                    idx,
                    sn,
                    title,
                    author,
                    digest,
                    pub_time,
                    art_url,
                    long_url,
                    cover_url,
                    province_name,
                    copyright_stat,
                    text_content,
                    html_content,
                    picture_urls_json,
                    md_path,
                    raw_json_path,
                    source_type,
                    has_detail,
                    ts,
                    ts,
                ),
            )
        else:
            self.conn.execute(
                """
                UPDATE articles SET
                    account_key = COALESCE(NULLIF(?, ''), account_key),
                    account_name = COALESCE(NULLIF(?, ''), account_name),
                    gh_id = COALESCE(NULLIF(?, ''), gh_id),
                    biz = COALESCE(NULLIF(?, ''), biz),
                    mid = COALESCE(NULLIF(?, ''), mid),
                    idx = COALESCE(NULLIF(?, ''), idx),
                    sn = COALESCE(NULLIF(?, ''), sn),
                    title = COALESCE(NULLIF(?, ''), title),
                    author = COALESCE(NULLIF(?, ''), author),
                    digest = COALESCE(NULLIF(?, ''), digest),
                    pub_time = COALESCE(NULLIF(?, ''), pub_time),
                    art_url = COALESCE(NULLIF(?, ''), art_url),
                    long_url = COALESCE(NULLIF(?, ''), long_url),
                    cover_url = COALESCE(NULLIF(?, ''), cover_url),
                    province_name = COALESCE(NULLIF(?, ''), province_name),
                    copyright_stat = COALESCE(NULLIF(?, ''), copyright_stat),
                    text_content = COALESCE(NULLIF(?, ''), text_content),
                    html_content = COALESCE(NULLIF(?, ''), html_content),
                    picture_urls_json = COALESCE(?, picture_urls_json),
                    md_path = COALESCE(?, md_path),
                    raw_json_path = COALESCE(?, raw_json_path),
                    has_detail = MAX(has_detail, ?),
                    updated_at = ?
                WHERE article_key = ?
                """,
                (
                    account_key,
                    account_name,
                    gh_id,
                    biz,
                    mid,
                    idx,
                    sn,
                    title,
                    author,
                    digest,
                    pub_time,
                    art_url,
                    long_url,
                    cover_url,
                    province_name,
                    copyright_stat,
                    text_content,
                    html_content,
                    picture_urls_json,
                    md_path,
                    raw_json_path,
                    has_detail,
                    ts,
                    article_key,
                ),
            )

        if metrics:
            self.record_metrics(article_key, metrics)

        self.conn.commit()
        return article_key, is_new

    def record_metrics(self, article_key: str, metrics: Dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO article_metrics_history (
                article_key, captured_at, read_num, like_num, look_num,
                share_num, collect_num, reward_count, comment_count, extra_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                article_key,
                now_iso(),
                metrics.get("read_num"),
                metrics.get("like_num"),
                metrics.get("look_num"),
                metrics.get("share_num"),
                metrics.get("collect_num"),
                metrics.get("reward_count"),
                metrics.get("comment_count") or metrics.get("comment_num"),
                json.dumps(metrics, ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def save_comments(self, article_key: str, comments: List[Dict[str, Any]], parent_id: str = "") -> int:
        ts = now_iso()
        saved = 0
        for c in comments:
            cid = str(c.get("content_id") or c.get("id") or "")
            uid = f"{article_key}:{parent_id}:{cid or hashlib.md5(json.dumps(c, sort_keys=True).encode()).hexdigest()[:12]}"
            self.conn.execute(
                """
                INSERT OR REPLACE INTO article_comments (
                    comment_uid, article_key, content_id, parent_content_id,
                    nick_name, content, like_num, create_time, province_name, is_top, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    article_key,
                    cid,
                    parent_id,
                    c.get("nick_name") or "",
                    c.get("content") or "",
                    c.get("like_num"),
                    normalize_pub_time(c.get("create_time") or c.get("create_time_stamp")),
                    c.get("province_name") or "",
                    1 if c.get("is_top") else 0,
                    ts,
                ),
            )
            saved += 1
        self.conn.commit()
        return saved

    def _write_article_markdown(
        self,
        *,
        article_key: str,
        account_name: str,
        gh_id: str,
        title: str,
        author: str,
        digest: str,
        pub_time: str,
        url: str,
        cover_url: str,
        text_content: str,
        picture_urls: List[str],
        metrics: Optional[Dict[str, Any]],
    ) -> str:
        acc_folder = self.articles_dir / sanitize_filename(account_name or gh_id or "unknown", 40)
        acc_folder.mkdir(parents=True, exist_ok=True)
        date_prefix = (pub_time[:10] if len(pub_time) >= 10 else datetime.now(TZ_CN).strftime("%Y-%m-%d"))
        date_prefix = re.sub(r"[^0-9-]", "", date_prefix) or "undated"
        short_id = sanitize_filename(article_key.split(":")[-1], 10)[:10]
        fname = f"{date_prefix}_{sanitize_filename(title, 50)}_{short_id}.md"
        md_file = acc_folder / fname

        def esc(s: str) -> str:
            return (s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

        fm = [
            "---",
            f'article_key: "{esc(article_key)}"',
            f'title: "{esc(title)}"',
            f'account: "{esc(account_name)}"',
            f'gh_id: "{esc(gh_id)}"',
            f'author: "{esc(author)}"',
            f'pub_time: "{esc(pub_time)}"',
            f'url: "{esc(url)}"',
        ]
        if cover_url:
            fm.append(f'cover_url: "{esc(cover_url)}"')
        if metrics:
            for k in ("read_num", "like_num", "look_num", "share_num", "collect_num", "comment_count", "reward_count"):
                if metrics.get(k) is not None:
                    fm.append(f"{k}: {metrics[k]}")
        fm.append(f'collected_at: "{now_iso()}"')
        fm.append("---")

        parts = ["\n".join(fm), "", f"# {title}", ""]
        if digest:
            parts.extend([f"> {digest}", ""])
        parts.append(text_content.strip() if text_content else "_（仅保存了 HTML 正文，请查看 raw JSON）_")
        if picture_urls:
            parts.extend(["", "## 正文配图链接", ""])
            for i, img in enumerate(picture_urls, 1):
                parts.append(f"{i}. {img}")
        parts.append("")
        md_file.write_text("\n".join(parts), encoding="utf-8")
        return str(md_file.relative_to(self.repo_dir)).replace("\\", "/")

    def record_monitor_run(
        self,
        *,
        run_id: str,
        mode: str,
        target: str,
        started_at: str,
        status: str,
        new_count: int,
        updated_count: int,
        api_calls: int,
        balance_before: Optional[float],
        balance_after: Optional[float],
        currency: str,
        report_path: str,
        notes: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO monitor_runs (
                run_id, mode, target, started_at, finished_at, status,
                new_articles_count, updated_articles_count, api_calls_count,
                balance_before, balance_after, currency, report_path, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                mode,
                target,
                started_at,
                now_iso(),
                status,
                new_count,
                updated_count,
                api_calls,
                balance_before,
                balance_after,
                currency,
                report_path,
                notes,
            ),
        )
        self.conn.commit()


# ==============================================================================
# JustOneAPI Client with Mandatory Free Pre-Flight Guard
# ==============================================================================


class JustOneAPIClient:
    def __init__(
        self,
        token: str,
        repo: Optional[LocalRepo] = None,
        timeout: int = 90,
        max_calls: int = 50,
    ):
        self.token = token
        self.repo = repo
        self.timeout = timeout
        self.max_calls = max_calls
        self.calls_made = 0
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "wechat-mp-collector/1.0"})

    def _call_mcp_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
        }
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
        resp = self.session.post(MCP_URL, headers=headers, json=payload, timeout=30)
        resp.encoding = "utf-8"
        if resp.status_code in (401, 403):
            raise RuntimeError(f"Key 认证失败（HTTP {resp.status_code}），Token 无效或已失效。")
        if resp.status_code != 200:
            raise RuntimeError(f"MCP 校验请求异常（HTTP {resp.status_code}）：{resp.text[:200]}")

        ct = resp.headers.get("Content-Type", "")
        if "text/event-stream" in ct:
            data_lines = [line[5:].lstrip() for line in resp.text.splitlines() if line.startswith("data:")]
            if not data_lines:
                raise RuntimeError("MCP 返回空响应，无法完成 Key 校验。")
            rpc = json.loads("\n".join(data_lines))
        else:
            rpc = resp.json()

        if "error" in rpc:
            raise RuntimeError(f"MCP 校验报错：{rpc['error']}")
        res = rpc.get("result", {})
        if res.get("isError"):
            raise RuntimeError(f"Key/额度查询失败：{res.get('content')}")
        return res.get("structuredContent") or res

    def preflight_check(
        self,
        *,
        min_balance: float = 0.0,
        allow_zero_balance: bool = False,
        redact_balance: bool = False,
        enforce_budget: bool = True,
    ) -> Dict[str, Any]:
        """
        Free pre-flight verification using JustOneAPI MCP's get_account_balance
        and get_usage_summary (0 cost).
        """
        bal_res = self._call_mcp_tool("get_account_balance", {})
        usage_res = self._call_mcp_tool("get_usage_summary", {})

        bal_ok = bool(bal_res.get("success")) and bal_res.get("code") == 0
        usage_ok = bool(usage_res.get("success")) and usage_res.get("code") == 0
        if not bal_ok or not usage_ok:
            raise RuntimeError(
                f"API Key 校验未通过：balance_code={bal_res.get('code')}, usage_code={usage_res.get('code')}"
            )

        bal_data = bal_res.get("data") or {}
        usage_data = usage_res.get("data") or {}
        tok_info = usage_data.get("token") or {}

        status = str(tok_info.get("status") or "UNKNOWN").upper()
        currency = str(bal_data.get("currency") or usage_data.get("currency") or "CNY")
        avail_bal = float(bal_data.get("availableBalance") or 0)
        ledger_bal = float(bal_data.get("ledgerBalance") or bal_data.get("balance") or 0)
        reserved_bal = float(bal_data.get("reservedAmount") or 0)

        budget_amt = tok_info.get("budgetAmount")
        used_amt = tok_info.get("usedAmount")
        remaining_amt = tok_info.get("remainingAmount")

        report = {
            "checked_at": now_iso(),
            "token_masked": mask_token(self.token),
            "token_status": status,
            "key_valid": status in VALID_TOKEN_STATUSES,
            "currency": currency,
            "available_balance": avail_bal,
            "ledger_balance": ledger_bal,
            "reserved_amount": reserved_bal,
            "token_budget_amount": budget_amt,
            "token_used_amount": used_amt,
            "token_remaining_amount": remaining_amt,
            "passed": True,
            "reason": "OK",
        }

        if not report["key_valid"]:
            report["passed"] = False
            report["reason"] = f"Token 状态不可用：{status}"
        elif budget_amt is not None and remaining_amt is not None and float(remaining_amt) <= 0:
            report["passed"] = False
            report["reason"] = f"当前 Token 限额已用尽（剩余 {remaining_amt} {currency}）"
        elif enforce_budget:
            if min_balance > 0 and avail_bal < min_balance:
                report["passed"] = False
                report["reason"] = (
                    f"账户可用余额低于设定阈值（min_balance={min_balance} {currency}），已中止采集"
                )
            elif avail_bal <= 0 and not allow_zero_balance:
                report["passed"] = False
                report["reason"] = (
                    f"当前账户可用余额为 0 {currency}。"
                    "若使用新账号免费测试次数，请追加 --allow-zero-balance；否则请先前往控制台充值。"
                )

        # Print concise pre-flight summary (redacting sensitive figures if requested)
        print("=== [Pre-Flight] JustOneAPI Key & 额度检测（免费） ===")
        print(f"  Token      : {report['token_masked']} | 状态: {status}")
        if redact_balance:
            print(f"  账户余额   : <已脱敏> {currency} (可用>0: {avail_bal > 0})")
            print(f"  Token 限额 : {'已设置' if budget_amt is not None else '不限'}")
        else:
            print(f"  可用余额   : {avail_bal} {currency}（账面 {ledger_bal}，预占 {reserved_bal}）")
            if budget_amt is not None:
                print(f"  Token 限额 : 上限 {budget_amt} / 已用 {used_amt} / 剩余 {remaining_amt} {currency}")
            else:
                print(f"  Token 限额 : 无单独上限（共享账户余额，已用 {used_amt} {currency}）")
        print(f"  校验结果   : {'PASS' if report['passed'] else 'BLOCKED'} - {report['reason']}")
        print("=====================================================")

        if not report["passed"]:
            raise RuntimeError(f"前置检测未通过：{report['reason']}")
        return report

    def call(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        form: Optional[Dict[str, Any]] = None,
        max_retries: int = 2,
    ) -> Dict[str, Any]:
        if self.calls_made >= self.max_calls:
            raise RuntimeError(
                f"已达到单次运行最大 API 调用上限（--max-calls {self.max_calls}），为保护额度已安全中止。"
            )

        url = f"{API_BASE}{path}"
        q_params = dict(params or {})
        f_data = dict(form or {})

        if method.upper() == "GET" or (method.upper() == "POST" and not f_data and path == "/api/weixin/search-account/v1"):
            q_params["token"] = self.token
        else:
            f_data["token"] = self.token

        last_err = None
        for attempt in range(max_retries + 1):
            t0 = time.monotonic()
            http_status = None
            biz_code = None
            try:
                if method.upper() == "GET":
                    resp = self.session.get(url, params=q_params, timeout=self.timeout)
                else:
                    resp = self.session.post(
                        url,
                        params=q_params if q_params else None,
                        data=f_data if f_data else None,
                        timeout=self.timeout,
                    )
                http_status = resp.status_code
                latency_ms = int((time.monotonic() - t0) * 1000)

                try:
                    body = resp.json()
                except ValueError:
                    body = {"code": -1, "message": resp.text[:300]}

                biz_code = body.get("code")
                self.calls_made += 1
                if self.repo:
                    self.repo.log_api_call(path, http_status, biz_code, latency_ms, {**q_params, **f_data})

                if biz_code == 0:
                    return body

                if biz_code in FATAL_BIZ_CODES:
                    raise RuntimeError(f"[{path}] code={biz_code}: {FATAL_BIZ_CODES[biz_code]} ({body.get('message')})")

                if biz_code in RETRYABLE_BIZ_CODES and attempt < max_retries:
                    wait_s = 2 ** (attempt + 1)
                    print(f"  [重试 {attempt + 1}/{max_retries}] {path} 返回 code={biz_code}，{wait_s}s 后重试...")
                    time.sleep(wait_s)
                    continue

                raise RuntimeError(f"[{path}] 调用失败 HTTP={http_status} code={biz_code} message={body.get('message')}")
            except requests.RequestException as exc:
                latency_ms = int((time.monotonic() - t0) * 1000)
                if self.repo:
                    self.repo.log_api_call(path, http_status, -1, latency_ms, {**q_params, **f_data})
                last_err = exc
                if attempt < max_retries:
                    wait_s = 2 ** (attempt + 1)
                    print(f"  [网络重试 {attempt + 1}/{max_retries}] {path}: {exc}，{wait_s}s 后重试...")
                    time.sleep(wait_s)
                    continue
                raise RuntimeError(f"[{path}] 网络请求失败：{exc}") from exc

        raise RuntimeError(f"[{path}] 请求失败：{last_err}")

    # --- Account Endpoints ---

    def search_account(self, keyword: str, page: int = 1, version: str = "v3") -> List[Dict[str, Any]]:
        if version == "v3":
            res = self.call("POST", "/api/weixin/search-account/v3", form={"keyword": keyword, "page": str(page)})
            data = res.get("data")
            return data if isinstance(data, list) else (data.get("list", []) if isinstance(data, dict) else [])
        elif version == "v1":
            res = self.call("POST", "/api/weixin/search-account/v1", params={"keyword": keyword, "page": str(page)})
            data = res.get("data") or {}
            inner = data.get("data") if isinstance(data, dict) else data
            return inner if isinstance(inner, list) else ([inner] if inner else [])
        else:
            res = self.call("POST", "/api/weixin/search-account/v2", form={"keyword": keyword, "currentPage": str(page)})
            data = res.get("data") or {}
            return data.get("data", []) if isinstance(data, dict) else []

    def get_account_basic_info_v1(self, name: str) -> Dict[str, Any]:
        res = self.call("GET", "/api/weixin/get-account-basic-info/v1", params={"name": name})
        d = res.get("data") or {}
        return d.get("data", d) if isinstance(d, dict) else {}

    def get_account_basic_info_v2(self, biz: str) -> List[Dict[str, Any]]:
        res = self.call("GET", "/api/weixin/get-account-basic-info/v2", params={"biz": biz})
        d = res.get("data")
        return d if isinstance(d, list) else []

    def get_account_original_id(self, biz: str) -> Dict[str, Any]:
        res = self.call("GET", "/api/weixin/get-account-original-id/v1", params={"biz": biz})
        return res.get("data") or {}

    def get_account_principal_info(self, *, biz: str = "", url: str = "", wxid: str = "") -> Dict[str, Any]:
        p = {k: v for k, v in {"biz": biz, "url": url, "wxid": wxid}.items() if v}
        res = self.call("GET", "/api/weixin/get-account-principal-info/v1", params=p)
        d = res.get("data") or {}
        return d.get("data", d) if isinstance(d, dict) else {}

    def get_account_original_count(self, *, ghid: str = "", url: str = "") -> Dict[str, Any]:
        p = {k: v for k, v in {"ghid": ghid, "url": url}.items() if v}
        res = self.call("GET", "/api/weixin/get-account-original-count/v1", params=p)
        return res.get("data") or {}

    # --- Account History Endpoints ---

    def get_account_history_v3(self, wxid: str, cursor: str = "") -> Tuple[List[Dict[str, Any]], str]:
        form = {"wxid": wxid}
        if cursor:
            form["cursor"] = cursor
        res = self.call("POST", "/api/weixin/get-account-history-articles/v3", form=form)
        d = res.get("data") or {}
        return d.get("list") or [], str(d.get("cursor") or "")

    def get_account_history_v1(
        self, username: str, offset: str = "", item_show_type: str = "ARTICLE"
    ) -> Tuple[List[Dict[str, Any]], str, bool]:
        form = {"username": username, "itemShowType": item_show_type}
        if offset:
            form["offset"] = offset
        res = self.call("POST", "/api/weixin/get-account-history-articles/v1", form=form)
        d = res.get("data") or {}
        raw_items = d.get("articles") or []
        parsed: List[Dict[str, Any]] = []
        for item in raw_items:
            app_msg = item.get("appMsg") or {}
            base = item.get("baseInfo") or {}
            if isinstance(app_msg, dict) and app_msg.get("title"):
                parsed.append(
                    {
                        "title": app_msg.get("title", ""),
                        "art_url": app_msg.get("contentUrl") or app_msg.get("url") or "",
                        "pic_url": app_msg.get("cover") or "",
                        "digest": app_msg.get("digest") or "",
                        "pub_time": base.get("publishTime") or app_msg.get("createTime") or "",
                    }
                )
        return parsed, str(d.get("next_offset") or ""), bool(d.get("is_end"))

    # --- Article Search & Rankings ---

    def search_article_v3(
        self, keyword: str, sort_type: str = "COMPREHENSIVE", cursor: str = ""
    ) -> Tuple[List[Dict[str, Any]], str]:
        form = {"keyword": keyword, "sortType": sort_type}
        if cursor:
            form["cursor"] = cursor
        res = self.call("POST", "/api/weixin/search-article/v3", form=form)
        d = res.get("data") or {}
        return d.get("list") or [], str(d.get("cursor") or "")

    def search_article_v1(
        self,
        keyword: str,
        publish_time_type: str = "ALL",
        sort_type: str = "COMPREHENSIVE",
        current_page: int = 1,
        offset: int = 0,
        cookies_buffer: str = "",
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        form = {
            "keyword": keyword,
            "publishTimeType": publish_time_type,
            "sortType": sort_type,
            "currentPage": str(current_page),
            "offset": str(offset),
        }
        if cookies_buffer:
            form["cookies_buffer"] = cookies_buffer
        res = self.call("POST", "/api/weixin/search-article/v1", form=form)
        d = res.get("data") or {}
        articles: List[Dict[str, Any]] = []
        for box in d.get("data") or []:
            for item in box.get("items") or []:
                if not isinstance(item, dict):
                    continue
                url = item.get("doc_url") or item.get("url") or item.get("art_url") or ""
                title = item.get("title") or ""
                if title or url:
                    articles.append(
                        {
                            "title": re.sub(r"</?em>", "", str(title)),
                            "desc": re.sub(r"</?em>", "", str(item.get("abstract") or item.get("desc") or "")),
                            "art_url": url,
                            "wx_name": item.get("source") or item.get("wx_name") or item.get("nickname") or "",
                            "pub_time": item.get("pub_time") or item.get("timestamp") or "",
                            "pic_url": item.get("pic_url") or item.get("cover") or "",
                        }
                    )
        next_state = {
            "continueFlag": d.get("continueFlag"),
            "cookies": d.get("cookies") or "",
            "offset": offset + len(articles),
        }
        return articles, next_state

    def get_popular_articles(self, page: int = 1) -> Dict[str, Any]:
        res = self.call("GET", "/api/weixin/get-popular-articles/v1", params={"page": str(page)})
        return res.get("data") or {}

    def get_low_follower_viral(self, date: str = "", range_str: str = "7d", page: int = 1) -> Dict[str, Any]:
        p: Dict[str, Any] = {"range": range_str, "page": str(page)}
        if date:
            p["date"] = date
        res = self.call("GET", "/api/weixin/get-low-follower-viral-articles/v1", params=p)
        return res.get("data") or {}

    # --- Article Details, Metrics, Links & Comments ---

    def convert_article_link(self, link: str) -> str:
        res = self.call("GET", "/api/weixin/convert-article-link/v1", params={"link": link})
        d = res.get("data") or {}
        return d.get("long_url") or link

    def get_article_detail_v6(self, article_url: str) -> Dict[str, Any]:
        res = self.call("GET", "/api/weixin/get-article-detail/v6", params={"articleUrl": article_url})
        return res.get("data") or {}

    def get_article_detail_with_metrics(self, article_url: str) -> Dict[str, Any]:
        long_url = article_url if is_standard_long_url(article_url) else self.convert_article_link(article_url)
        res = self.call("GET", "/api/weixin/get-article-detail-with-metrics/v1", params={"articleUrl": long_url})
        d = res.get("data") or {}
        if "article_url" not in d:
            d["article_url"] = long_url
        return d

    def get_article_detail_v4_html(self, article_url: str) -> str:
        res = self.call("GET", "/api/weixin/get-article-detail/v4", params={"articleUrl": article_url})
        d = res.get("data")
        if isinstance(d, dict):
            return str(d.get("data") or d.get("html") or "")
        return str(d or "")

    def get_article_metrics(self, article_url: str, with_comment_count: bool = False) -> Dict[str, Any]:
        long_url = article_url if is_standard_long_url(article_url) else self.convert_article_link(article_url)
        path = "/api/weixin/get-article-metrics/v2" if with_comment_count else "/api/weixin/get-article-metrics/v3"
        res = self.call("GET", path, params={"articleUrl": long_url})
        return res.get("data") or {}

    def get_article_comments(self, article_url: str, buffer: str = "") -> Dict[str, Any]:
        form = {"articleUrl": article_url}
        if buffer:
            form["buffer"] = buffer
        res = self.call("POST", "/api/weixin/get-article-comment/v1", form=form)
        return res.get("data") or {}

    def get_article_sub_comments(self, article_url: str, content_id: str) -> Dict[str, Any]:
        res = self.call(
            "GET",
            "/api/weixin/get-article-sub-comment/v1",
            params={"articleUrl": article_url, "contentId": content_id},
        )
        return res.get("data") or {}


# ==============================================================================
# High-Level Commands
# ==============================================================================


def fetch_and_store_detail(
    client: JustOneAPIClient,
    repo: LocalRepo,
    url: str,
    *,
    source_type: str,
    with_metrics: bool = False,
    full_html: bool = False,
    base_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[str, bool, Dict[str, Any]]:
    meta = dict(base_meta or {})
    if with_metrics:
        detail = client.get_article_detail_with_metrics(url)
        metrics = detail.get("appmsg_bar_data") or None
    else:
        detail = client.get_article_detail_v6(url)
        metrics = None

    if full_html:
        raw_html = client.get_article_detail_v4_html(detail.get("article_url") or url)
        if raw_html:
            detail["html"] = raw_html

    merged = {**meta, **detail}
    if detail.get("article_url") and is_standard_long_url(detail["article_url"]):
        merged["long_url"] = detail["article_url"]

    key, is_new = repo.upsert_article(merged, source_type=source_type, raw_payload=detail, metrics=metrics)
    return key, is_new, merged


def cmd_setup_mcp(args: argparse.Namespace) -> None:
    from setup_mcp import run_setup

    rc = run_setup(
        client=args.client,
        workspace=Path(args.workspace),
        force=args.force,
        dry_run=args.dry_run,
        skip_verify=args.skip_verify,
        json_out=args.json,
    )
    if rc != 0:
        raise RuntimeError("JustOneAPI MCP 自动安装或免费验证未完全通过，请查看上方提示。")


def cmd_check_key(args: argparse.Namespace) -> None:
    repo_dir = Path(args.repo)
    token = resolve_token(args.token, repo_dir)
    client = JustOneAPIClient(token, timeout=args.timeout)
    report = client.preflight_check(
        min_balance=args.min_balance,
        allow_zero_balance=args.allow_zero_balance,
        redact_balance=args.redact_balance,
        enforce_budget=not args.info_only,
    )
    if args.json:
        out = dict(report)
        if args.redact_balance:
            for k in ("available_balance", "ledger_balance", "reserved_amount", "token_budget_amount", "token_used_amount", "token_remaining_amount"):
                out[k] = "<redacted>"
        print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_search_account(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        token = resolve_token(args.token, repo.repo_dir)
        client = JustOneAPIClient(token, repo=repo, timeout=args.timeout, max_calls=args.max_calls)
        client.preflight_check(min_balance=args.min_balance, allow_zero_balance=args.allow_zero_balance)
        if args.dry_run:
            print(f"[DRY-RUN] 将调用 search-account/{args.version} 搜索关键词 '{args.keyword}'，共 {args.pages} 页。")
            return

        results: List[Dict[str, Any]] = []
        for page in range(1, args.pages + 1):
            items = client.search_account(args.keyword, page=page, version=args.version)
            if not items:
                break
            for it in items:
                gh_id = it.get("wx_user") or it.get("gh_id") or ""
                wx_id = it.get("wx_id") or it.get("wxid") or ""
                wx_biz = it.get("wx_biz") or it.get("biz") or ""
                name = it.get("wx_name") or it.get("name") or ""
                desc = it.get("description") or it.get("desc") or ""
                avatar = it.get("headImgUrl") or it.get("avatar") or ""
                repo.upsert_account(
                    gh_id=gh_id, wx_id=wx_id, wx_biz=wx_biz, name=name, description=desc, avatar_url=avatar
                )
                results.append(it)

        print(f"\n搜索到 {len(results)} 个公众号（已写入本地库）：")
        for i, it in enumerate(results, 1):
            print(
                f"  {i}. {it.get('wx_name') or it.get('name')} | "
                f"gh_id={it.get('wx_user') or '-'} | wx_id={it.get('wx_id') or '-'} | "
                f"biz={it.get('wx_biz') or '-'}"
            )
            if it.get("description"):
                print(f"     简介: {str(it['description'])[:90]}")
    finally:
        repo.close()


def cmd_account_info(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        token = resolve_token(args.token, repo.repo_dir)
        client = JustOneAPIClient(token, repo=repo, timeout=args.timeout, max_calls=args.max_calls)
        client.preflight_check(min_balance=args.min_balance, allow_zero_balance=args.allow_zero_balance)
        if args.dry_run:
            print(f"[DRY-RUN] 将查询公众号信息：name={args.name}, biz={args.biz}, ghid={args.ghid}")
            return

        biz = args.biz or ""
        gh_id = args.ghid or ""
        name = args.name or ""
        wx_id = ""
        desc = ""
        avatar = ""
        acc_type = ""
        basic_v2 = None
        principal = None
        orig_count = None

        if name and not biz:
            info_v1 = client.get_account_basic_info_v1(name)
            biz = info_v1.get("biz") or ""
            wx_id = info_v1.get("wxid") or ""
            name = info_v1.get("name") or name
            desc = info_v1.get("desc") or ""
            avatar = info_v1.get("avatar") or ""
            acc_type = info_v1.get("type") or ""

        if biz:
            if not gh_id:
                orig = client.get_account_original_id(biz)
                gh_id = orig.get("user_name") or gh_id
                name = name or orig.get("name") or ""
                desc = desc or orig.get("description") or ""
                avatar = avatar or orig.get("hd_head_img") or ""
            basic_v2 = client.get_account_basic_info_v2(biz)

        if args.with_principal and (biz or gh_id):
            principal = client.get_account_principal_info(biz=biz, wxid=gh_id)
            gh_id = gh_id or principal.get("gh_id") or ""
            wx_id = wx_id or principal.get("wx_id") or ""

        if args.with_original_count and gh_id:
            oc = client.get_account_original_count(ghid=gh_id)
            acc_info = oc.get("AccountInfo") or {}
            orig_count = acc_info.get("OriginalArticleCount") or acc_info.get("original_count")

        acc_key = repo.upsert_account(
            gh_id=gh_id,
            wx_id=wx_id,
            wx_biz=biz,
            name=name,
            description=desc,
            avatar_url=avatar,
            account_type=acc_type,
            basic_info_json=json.dumps(basic_v2, ensure_ascii=False) if basic_v2 else None,
            principal_json=json.dumps(principal, ensure_ascii=False) if principal else None,
            original_count=int(orig_count) if isinstance(orig_count, int) else None,
        )
        print(f"\n已更新公众号档案：{name} (key={acc_key}, gh_id={gh_id}, wx_id={wx_id}, biz={biz})")
        if basic_v2:
            for kv in basic_v2:
                print(f"  - {kv.get('key')}: {kv.get('value')}")
        if principal:
            print(f"  - 主体: {principal.get('owner_name') or principal.get('company_name')} ({principal.get('verify_status')})")
    finally:
        repo.close()


def cmd_collect_keyword(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    started_at = now_iso()
    run_id = f"kw_{now_stamp()}"
    try:
        token = resolve_token(args.token, repo.repo_dir)
        client = JustOneAPIClient(token, repo=repo, timeout=args.timeout, max_calls=args.max_calls)
        pre = client.preflight_check(min_balance=args.min_balance, allow_zero_balance=args.allow_zero_balance)
        use_v1 = args.time != "ALL"
        if args.dry_run:
            ep = "search-article/v1" if use_v1 else "search-article/v3"
            print(
                f"[DRY-RUN] 将调用 {ep} 采集关键词 '{args.keyword}'（最多 {args.pages} 页，"
                f"正文详情={args.fetch_detail}，含互动指标={args.with_metrics}，最多详情数={args.max_articles}）。"
            )
            return

        collected: List[Dict[str, Any]] = []
        cursor = ""
        cookies_buf = ""
        offset = 0
        for p in range(1, args.pages + 1):
            if use_v1:
                items, st = client.search_article_v1(
                    args.keyword,
                    publish_time_type=args.time,
                    sort_type=args.sort,
                    current_page=p,
                    offset=offset,
                    cookies_buffer=cookies_buf,
                )
                collected.extend(items)
                if not st.get("continueFlag") or not items:
                    break
                cookies_buf = st.get("cookies") or ""
                offset = st.get("offset") or offset
            else:
                items, next_cursor = client.search_article_v3(args.keyword, sort_type=args.sort, cursor=cursor)
                collected.extend(items)
                if not next_cursor or not items:
                    break
                cursor = next_cursor

        new_count = 0
        updated_count = 0
        detail_count = 0
        saved_records: List[Dict[str, Any]] = []

        for item in collected[: args.max_articles]:
            url = item.get("art_url") or ""
            if args.fetch_detail and url:
                key, is_new, merged = fetch_and_store_detail(
                    client, repo, url, source_type="keyword", with_metrics=args.with_metrics, base_meta=item
                )
                detail_count += 1
                saved_records.append(merged)
            else:
                key, is_new = repo.upsert_article(item, source_type="keyword")
                saved_records.append(item)
            if is_new:
                new_count += 1
            else:
                updated_count += 1

        # Post-run balance check (free)
        post_bal = None
        try:
            post = client.preflight_check(enforce_budget=False, redact_balance=True)
            post_bal = post["available_balance"]
        except Exception:
            pass

        report_file = repo.reports_dir / f"{run_id}.md"
        lines = [
            f"# 关键词采集报告：{args.keyword}",
            "",
            f"- 采集时间：{started_at}",
            f"- 排序方式：{args.sort} | 时间筛选：{args.time}",
            f"- 命中条目：{len(collected)} | 入库新增：{new_count} | 更新：{updated_count} | 抓取正文：{detail_count}",
            f"- API 调用次数：{client.calls_made}",
            "",
            "## 文章清单",
            "",
        ]
        for i, rec in enumerate(saved_records, 1):
            t = rec.get("title") or "无标题"
            acc = rec.get("name") or rec.get("wx_name") or "-"
            pt = normalize_pub_time(rec.get("pub_time"))
            u = rec.get("article_url") or rec.get("art_url") or ""
            lines.append(f"{i}. **[{t}]({u})** — {acc} ({pt})")
        report_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        repo.record_monitor_run(
            run_id=run_id,
            mode="keyword",
            target=args.keyword,
            started_at=started_at,
            status="SUCCESS",
            new_count=new_count,
            updated_count=updated_count,
            api_calls=client.calls_made,
            balance_before=pre["available_balance"],
            balance_after=post_bal,
            currency=pre["currency"],
            report_path=str(report_file.relative_to(repo.repo_dir)).replace("\\", "/"),
        )
        print(f"\n采集完成！新增 {new_count} 篇，更新 {updated_count} 篇，抓取正文 {detail_count} 篇。")
        print(f"报告已保存：{report_file}")
    finally:
        repo.close()


def cmd_collect_url(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        token = resolve_token(args.token, repo.repo_dir)
        client = JustOneAPIClient(token, repo=repo, timeout=args.timeout, max_calls=args.max_calls)
        client.preflight_check(min_balance=args.min_balance, allow_zero_balance=args.allow_zero_balance)
        if args.dry_run:
            print(
                f"[DRY-RUN] 将采集 {len(args.urls)} 篇文章链接（含指标={args.with_metrics}，"
                f"完整HTML={args.full_html}，抓评论={args.with_comments}）。"
            )
            return

        for url in args.urls:
            key, is_new, merged = fetch_and_store_detail(
                client,
                repo,
                url,
                source_type="url",
                with_metrics=args.with_metrics,
                full_html=args.full_html,
            )
            title = merged.get("title") or key
            print(f"  [{'新增' if is_new else '更新'}] {title} -> key={key}")

            if args.with_comments:
                target_url = merged.get("long_url") or merged.get("article_url") or url
                buf = ""
                total_saved = 0
                for _ in range(args.max_comment_pages):
                    c_res = client.get_article_comments(target_url, buffer=buf)
                    items = c_res.get("data") or []
                    if not items:
                        break
                    total_saved += repo.save_comments(key, items)
                    if not c_res.get("continue_flag") or not c_res.get("buffer"):
                        break
                    buf = str(c_res.get("buffer"))
                print(f"         已归档评论 {total_saved} 条")
        print(f"\nURL 采集完成！共调用 API {client.calls_made} 次，存储目录：{repo.repo_dir}")
    finally:
        repo.close()


def cmd_collect_hot(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        token = resolve_token(args.token, repo.repo_dir)
        client = JustOneAPIClient(token, repo=repo, timeout=args.timeout, max_calls=args.max_calls)
        client.preflight_check(min_balance=args.min_balance, allow_zero_balance=args.allow_zero_balance)
        if args.dry_run:
            print(f"[DRY-RUN] 将采集热门榜 mode={args.mode}, pages={args.pages}, range={args.range}, date={args.date}")
            return

        items: List[Dict[str, Any]] = []
        snap_date = None
        for p in range(1, args.pages + 1):
            if args.mode == "popular":
                d = client.get_popular_articles(page=p)
            else:
                d = client.get_low_follower_viral(date=args.date, range_str=args.range, page=p)
            cur_date = d.get("stat_date")
            if snap_date and cur_date and cur_date != snap_date:
                print(f"  [提示] 榜单日期由 {snap_date} 变为 {cur_date}，停止翻页以保证快照一致。")
                break
            snap_date = cur_date
            page_items = d.get("list") or []
            items.extend(page_items)
            if not d.get("has_more") or not page_items:
                break

        new_cnt = 0
        for it in items[: args.max_articles]:
            metrics = {
                "read_num": it.get("read_num"),
                "like_num": it.get("like_num"),
                "look_num": it.get("look_num"),
                "share_num": it.get("share_num"),
                "comment_count": it.get("comment_num"),
            }
            if args.fetch_detail and it.get("art_url"):
                _, is_new, _ = fetch_and_store_detail(
                    client, repo, it["art_url"], source_type=args.mode, with_metrics=False, base_meta=it
                )
                key = compute_article_key(url=it["art_url"])
                repo.record_metrics(key, metrics)
            else:
                _, is_new = repo.upsert_article(it, source_type=args.mode, metrics=metrics)
            if is_new:
                new_cnt += 1

        print(f"\n榜单采集完成（{args.mode}，统计日 {snap_date}）：处理 {min(len(items), args.max_articles)} 篇，新增 {new_cnt} 篇。")
    finally:
        repo.close()


def cmd_monitor_add(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        gh_id = (args.ghid or "").strip()
        wx_id = (args.wxid or "").strip()
        biz = (args.biz or "").strip()
        name = (args.name or "").strip()
        desc = ""
        avatar = ""

        # If user didn't give gh_id/wx_id directly, resolve via API (after pre-flight check!)
        if not gh_id and not wx_id:
            token = resolve_token(args.token, repo.repo_dir)
            client = JustOneAPIClient(token, repo=repo, timeout=args.timeout, max_calls=args.max_calls)
            client.preflight_check(min_balance=args.min_balance, allow_zero_balance=args.allow_zero_balance)
            if biz:
                orig = client.get_account_original_id(biz)
                gh_id = orig.get("user_name") or ""
                name = name or orig.get("name") or ""
                desc = orig.get("description") or ""
                avatar = orig.get("hd_head_img") or ""
            elif name:
                candidates = client.search_account(name, page=1, version="v3")
                if not candidates:
                    raise RuntimeError(f"未搜索到名称为 '{name}' 的公众号，请换用更精确的关键词或直接传入 --ghid / --wxid。")
                # Prefer exact name match
                picked = next((c for c in candidates if c.get("wx_name") == name), candidates[0])
                gh_id = picked.get("wx_user") or ""
                wx_id = picked.get("wx_id") or ""
                biz = picked.get("wx_biz") or ""
                name = picked.get("wx_name") or name
                desc = picked.get("description") or ""
                avatar = picked.get("headImgUrl") or ""
            else:
                raise RuntimeError("请至少提供 --ghid、--wxid、--biz 或 --name 之一。")

        acc_key = repo.upsert_account(
            gh_id=gh_id,
            wx_id=wx_id,
            wx_biz=biz,
            name=name,
            description=desc,
            avatar_url=avatar,
            is_monitored=1,
        )
        print(f"已加入更新监测名单：{name or acc_key} (key={acc_key}, gh_id={gh_id or '-'}, wx_id={wx_id or '-'}, biz={biz or '-'})")
    finally:
        repo.close()


def cmd_monitor_list(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        rows = repo.list_monitored_accounts()
        if not rows:
            print("当前监测名单为空。使用 monitor-add 添加要监测的公众号。")
            return
        print(f"当前监测公众号（共 {len(rows)} 个）：")
        for i, r in enumerate(rows, 1):
            print(
                f"  {i}. {r['name'] or r['account_key']} | gh_id={r['gh_id'] or '-'} | "
                f"wx_id={r['wx_id'] or '-'} | 最近监测={r['last_checked_at'] or '从未'} | "
                f"最新文章时间={r['last_article_time'] or '-'}"
            )
    finally:
        repo.close()


def cmd_monitor_remove(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        row = repo.find_account(args.identifier)
        if not row:
            print(f"未在本地库找到账号：{args.identifier}")
            return
        repo.conn.execute(
            "UPDATE accounts SET is_monitored = 0, updated_at = ? WHERE account_key = ?",
            (now_iso(), row["account_key"]),
        )
        repo.conn.commit()
        print(f"已取消监测：{row['name'] or row['account_key']}（历史已采集文章保留在本地库中）")
    finally:
        repo.close()


def cmd_monitor_run(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    started_at = now_iso()
    run_id = f"monitor_{now_stamp()}"
    try:
        if args.account:
            row = repo.find_account(args.account)
            if not row:
                raise RuntimeError(f"未找到账号 '{args.account}'，请先运行 monitor-add 或 search-account。")
            targets = [row]
        else:
            targets = repo.list_monitored_accounts()
            if not targets:
                raise RuntimeError("监测名单为空，请先使用 monitor-add 添加公众号。")

        token = resolve_token(args.token, repo.repo_dir)
        client = JustOneAPIClient(token, repo=repo, timeout=args.timeout, max_calls=args.max_calls)
        pre = client.preflight_check(min_balance=args.min_balance, allow_zero_balance=args.allow_zero_balance)

        if args.dry_run:
            names = ", ".join(r["name"] or r["account_key"] for r in targets)
            print(
                f"[DRY-RUN] 将监测 {len(targets)} 个公众号（{names}），每号最多翻 {args.max_pages} 页，"
                f"新文抓正文={args.fetch_detail}（含指标={args.with_metrics}，单次最多抓 {args.max_new_details} 篇正文）。"
            )
            return

        total_new = 0
        total_updated = 0
        details_fetched = 0
        account_summaries: List[Dict[str, Any]] = []

        for acc in targets:
            acc_name = acc["name"] or acc["account_key"]
            query_id = acc["gh_id"] or acc["wx_id"] or ""
            if not query_id and acc["wx_biz"]:
                orig = client.get_account_original_id(acc["wx_biz"])
                query_id = orig.get("user_name") or ""
                if query_id:
                    repo.upsert_account(gh_id=query_id, wx_biz=acc["wx_biz"], name=acc_name)
            if not query_id:
                print(f"  [跳过] {acc_name} 缺少 gh_id/wx_id，无法拉取历史文章。")
                continue

            print(f"\n>>> 正在监测：{acc_name} ({query_id})")
            new_articles: List[Dict[str, Any]] = []
            latest_pub = acc["last_article_time"] or ""
            cursor = ""
            hit_existing = False

            for page in range(1, args.max_pages + 1):
                try:
                    items, next_cursor = client.get_account_history_v3(query_id, cursor=cursor)
                except RuntimeError as exc:
                    if query_id.startswith("gh_") and page == 1:
                        print(f"  [降级] V3 调用异常（{exc}），尝试使用 V1 接口...")
                        items, next_cursor, _ = client.get_account_history_v1(query_id)
                    else:
                        raise

                if not items:
                    break

                for it in items:
                    pt = normalize_pub_time(it.get("pub_time"))
                    if pt and pt > latest_pub:
                        latest_pub = pt

                    art_url = it.get("art_url") or ""
                    akey = compute_article_key(sn=it.get("sn", ""), url=art_url)
                    already = repo.article_exists(akey)

                    if already and not args.no_incremental_stop:
                        hit_existing = True
                        break

                    base_meta = {
                        **it,
                        "account_key": acc["account_key"],
                        "account_name": acc_name,
                        "gh_id": acc["gh_id"] or (query_id if query_id.startswith("gh_") else ""),
                        "biz": acc["wx_biz"] or "",
                    }
                    if not already and args.fetch_detail and art_url and details_fetched < args.max_new_details:
                        _, is_new, merged = fetch_and_store_detail(
                            client,
                            repo,
                            art_url,
                            source_type="monitor",
                            with_metrics=args.with_metrics,
                            base_meta=base_meta,
                        )
                        details_fetched += 1
                        rec = merged
                    else:
                        _, is_new = repo.upsert_article(base_meta, source_type="monitor")
                        rec = base_meta

                    if is_new:
                        total_new += 1
                        new_articles.append(rec)
                    else:
                        total_updated += 1

                if hit_existing or not next_cursor:
                    break
                cursor = next_cursor

            repo.upsert_account(
                gh_id=acc["gh_id"] or "",
                wx_id=acc["wx_id"] or "",
                wx_biz=acc["wx_biz"] or "",
                name=acc_name,
                last_checked_at=now_iso(),
                last_article_time=latest_pub or None,
            )
            print(f"  完成：{acc_name} 发现新文章 {len(new_articles)} 篇（最新时间：{latest_pub or '-'}）")
            account_summaries.append({"name": acc_name, "query_id": query_id, "new_articles": new_articles})

        post_bal = None
        try:
            post = client.preflight_check(enforce_budget=False, redact_balance=True)
            post_bal = post["available_balance"]
        except Exception:
            pass

        report_file = repo.reports_dir / f"{run_id}.md"
        lines = [
            "# 公众号更新监测报告",
            "",
            f"- 监测时间：{started_at}",
            f"- 监测账号数：{len(account_summaries)}",
            f"- 发现新文章：{total_new} 篇 | 正文入库：{details_fetched} 篇 | API 调用：{client.calls_made} 次",
            "",
        ]
        for s in account_summaries:
            lines.append(f"## {s['name']} (`{s['query_id']}`) — 新增 {len(s['new_articles'])} 篇")
            lines.append("")
            if not s["new_articles"]:
                lines.append("_本次无新发布文章。_")
            else:
                for i, art in enumerate(s["new_articles"], 1):
                    t = art.get("title") or "无标题"
                    u = art.get("article_url") or art.get("art_url") or ""
                    pt = normalize_pub_time(art.get("pub_time"))
                    lines.append(f"{i}. **[{t}]({u})** ({pt})")
            lines.append("")
        report_file.write_text("\n".join(lines), encoding="utf-8")

        repo.record_monitor_run(
            run_id=run_id,
            mode="monitor",
            target=args.account or "ALL_MONITORED",
            started_at=started_at,
            status="SUCCESS",
            new_count=total_new,
            updated_count=total_updated,
            api_calls=client.calls_made,
            balance_before=pre["available_balance"],
            balance_after=post_bal,
            currency=pre["currency"],
            report_path=str(report_file.relative_to(repo.repo_dir)).replace("\\", "/"),
        )
        print(f"\n监测任务完成！共发现 {total_new} 篇新文章，报告路径：{report_file}")
    finally:
        repo.close()


def cmd_refresh_metrics(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        rows = repo.conn.execute(
            """
            SELECT article_key, title, long_url, art_url
            FROM articles
            WHERE COALESCE(long_url, art_url, '') != ''
            ORDER BY pub_time DESC, first_seen_at DESC
            LIMIT ?
            """,
            (args.limit,),
        ).fetchall()
        if not rows:
            print("本地库中暂无可刷新指标的文章。")
            return

        token = resolve_token(args.token, repo.repo_dir)
        client = JustOneAPIClient(token, repo=repo, timeout=args.timeout, max_calls=args.max_calls)
        client.preflight_check(min_balance=args.min_balance, allow_zero_balance=args.allow_zero_balance)
        if args.dry_run:
            print(f"[DRY-RUN] 将为最近 {len(rows)} 篇文章刷新互动指标（含评论数={args.with_comment_count}）。")
            return

        ok_cnt = 0
        for r in rows:
            u = r["long_url"] or r["art_url"]
            m = client.get_article_metrics(u, with_comment_count=args.with_comment_count)
            repo.record_metrics(r["article_key"], m)
            ok_cnt += 1
            print(
                f"  [指标] {str(r['title'])[:36]} | 阅读={m.get('read_num')} "
                f"点赞={m.get('like_num')} 在看={m.get('look_num')} 分享={m.get('share_num')}"
            )
        print(f"\n互动指标刷新完成：{ok_cnt}/{len(rows)} 篇。")
    finally:
        repo.close()


def cmd_repo_stats(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        acc_cnt = repo.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        mon_cnt = repo.conn.execute("SELECT COUNT(*) FROM accounts WHERE is_monitored = 1").fetchone()[0]
        art_cnt = repo.conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        det_cnt = repo.conn.execute("SELECT COUNT(*) FROM articles WHERE has_detail = 1").fetchone()[0]
        met_cnt = repo.conn.execute("SELECT COUNT(*) FROM article_metrics_history").fetchone()[0]
        cmt_cnt = repo.conn.execute("SELECT COUNT(*) FROM article_comments").fetchone()[0]
        run_cnt = repo.conn.execute("SELECT COUNT(*) FROM monitor_runs").fetchone()[0]

        print(f"=== 本地存储库统计 ({repo.repo_dir}) ===")
        print(f"  SQLite 数据库 : {repo.db_path}")
        print(f"  收录公众号    : {acc_cnt} 个（其中正在监测 {mon_cnt} 个）")
        print(f"  收录文章总数  : {art_cnt} 篇（含完整正文 Markdown {det_cnt} 篇）")
        print(f"  互动指标快照  : {met_cnt} 条")
        print(f"  归档评论数    : {cmt_cnt} 条")
        print(f"  历史运行记录  : {run_cnt} 次")
    finally:
        repo.close()


def cmd_repo_search(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        like = f"%{args.query}%"
        rows = repo.conn.execute(
            """
            SELECT article_key, account_name, title, pub_time, md_path, art_url, long_url
            FROM articles
            WHERE title LIKE ? OR digest LIKE ? OR text_content LIKE ? OR account_name LIKE ?
            ORDER BY pub_time DESC
            LIMIT ?
            """,
            (like, like, like, like, args.limit),
        ).fetchall()
        print(f"本地检索 '{args.query}' 命中 {len(rows)} 篇：")
        for i, r in enumerate(rows, 1):
            print(f"  {i}. [{r['pub_time'] or '-'}] {r['account_name'] or '-'} | {r['title']}")
            print(f"     URL: {r['long_url'] or r['art_url']} | MD: {r['md_path'] or '-'}")
    finally:
        repo.close()


def cmd_repo_export(args: argparse.Namespace) -> None:
    repo = LocalRepo(Path(args.repo))
    try:
        rows = repo.conn.execute(
            """
            SELECT a.article_key, a.account_name, a.gh_id, a.title, a.author, a.pub_time,
                   COALESCE(a.long_url, a.art_url) AS url, a.digest, a.md_path, a.source_type,
                   m.read_num, m.like_num, m.look_num, m.share_num, m.collect_num, m.comment_count
            FROM articles a
            LEFT JOIN (
                SELECT article_key, read_num, like_num, look_num, share_num, collect_num, comment_count
                FROM article_metrics_history
                WHERE id IN (SELECT MAX(id) FROM article_metrics_history GROUP BY article_key)
            ) m ON a.article_key = m.article_key
            ORDER BY a.pub_time DESC
            """
        ).fetchall()
        out_path = Path(args.output) if args.output else (repo.reports_dir / f"export_{now_stamp()}.{args.format}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        dicts = [dict(r) for r in rows]

        if args.format == "json":
            out_path.write_text(json.dumps(dicts, ensure_ascii=False, indent=2), encoding="utf-8")
        elif args.format == "csv":
            fieldnames = list(dicts[0].keys()) if dicts else ["article_key", "title", "url"]
            with out_path.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fieldnames)
                w.writeheader()
                w.writerows(dicts)
        else:
            lines = ["# 公众号本地文章库导出", "", f"- 导出时间：{now_iso()}", f"- 文章总数：{len(dicts)}", ""]
            lines.append("| 发布时间 | 公众号 | 标题 | 阅读 | 点赞 | 本地 Markdown |")
            lines.append("| :--- | :--- | :--- | ---: | ---: | :--- |")
            for d in dicts:
                title = (d.get("title") or "").replace("|", "\\|")
                lines.append(
                    f"| {d.get('pub_time') or '-'} | {d.get('account_name') or '-'} | "
                    f"[{title}]({d.get('url') or ''}) | {d.get('read_num') or '-'} | "
                    f"{d.get('like_num') or '-'} | {d.get('md_path') or '-'} |"
                )
            out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"已导出 {len(dicts)} 篇文章到：{out_path}")
    finally:
        repo.close()


# ==============================================================================
# CLI Argument Parser
# ==============================================================================


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wechat_collector.py",
        description="微信公众号文章采集、账号更新监测与本地存储库管理工具（基于 JustOneAPI）",
    )
    # Global options
    p.add_argument("--repo", default="wechat_repo", help="本地存储库目录（默认：./wechat_repo）")
    p.add_argument("--token", default=None, help="JustOneAPI Token（默认读取环境变量 JUSTONEAPI_TOKEN）")
    p.add_argument("--timeout", type=int, default=90, help="HTTP 请求超时秒数（默认 90，官方建议 60-120）")
    p.add_argument("--max-calls", type=int, default=50, help="单次运行最大付费 API 调用次数保护阈值（默认 50）")
    p.add_argument("--min-balance", type=float, default=0.0, help="采集前要求的最低账户可用余额（默认 0.0）")
    p.add_argument("--allow-zero-balance", action="store_true", help="余额为 0 时仍放行（适用于新注册免费试用次数）")
    p.add_argument("--dry-run", action="store_true", help="仅执行免费前置检测并预览计划，不调用付费接口")

    sub = p.add_subparsers(dest="command", required=True)

    # 0. setup-mcp
    sp = sub.add_parser("setup-mcp", help="自动为当前客户端安装 JustOneAPI 远程 MCP 并完成免费验证")
    sp.add_argument(
        "--client",
        choices=["auto", "antigravity-global", "antigravity-workspace", "cursor", "claude-code", "codex"],
        default="auto",
        help="目标客户端类型（默认 auto 自动检测 Antigravity 全局/工作区配置）",
    )
    sp.add_argument("--workspace", default=".", help="工作区根目录（默认当前目录）")
    sp.add_argument("--force", action="store_true", help="存在同名冲突配置时强制替换")
    sp.add_argument("--skip-verify", action="store_true", help="跳过免费目录与 Token 连通性验证")
    sp.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    sp.set_defaults(func=cmd_setup_mcp)

    # 1. check-key
    sp = sub.add_parser("check-key", help="免费校验 Key 有效性、状态、账户余额与 Token 剩余额度")
    sp.add_argument("--redact-balance", action="store_true", help="隐藏具体余额数值（用于公开日志/截图）")
    sp.add_argument("--info-only", action="store_true", help="仅展示检测结果，余额为 0 不返回错误码")
    sp.add_argument("--json", action="store_true", help="以 JSON 格式输出检测结果")
    sp.set_defaults(func=cmd_check_key)

    # 2. search-account
    sp = sub.add_parser("search-account", help="按关键词搜索公众号并保存到本地库")
    sp.add_argument("keyword", help="公众号搜索关键词")
    sp.add_argument("--pages", type=int, default=1, help="搜索页数（默认 1）")
    sp.add_argument("--version", choices=["v3", "v2", "v1"], default="v3", help="接口版本（默认 v3）")
    sp.set_defaults(func=cmd_search_account)

    # 3. account-info
    sp = sub.add_parser("account-info", help="查询并补全公众号基础资料、原始 ID、主体信息与原创数")
    sp.add_argument("--name", default="", help="公众号名称")
    sp.add_argument("--biz", default="", help="公众号 biz ID")
    sp.add_argument("--ghid", default="", help="公众号 gh_ 原始 ID")
    sp.add_argument("--with-principal", action="store_true", help="同时查询主体/认证信息")
    sp.add_argument("--with-original-count", action="store_true", help="同时查询原创文章数")
    sp.set_defaults(func=cmd_account_info)

    # 4. collect-keyword
    sp = sub.add_parser("collect-keyword", help="按关键词采集公众号文章到本地存储库")
    sp.add_argument("keyword", help="文章搜索关键词")
    sp.add_argument("--pages", type=int, default=1, help="最大翻页数（默认 1）")
    sp.add_argument("--sort", choices=["COMPREHENSIVE", "LATEST", "HOT"], default="LATEST", help="排序（默认 LATEST）")
    sp.add_argument("--time", choices=["ALL", "ONE_DAY", "SEVEN_DAYS", "HALF_YEAR"], default="ALL", help="发布时间范围（非 ALL 自动使用 V1）")
    sp.add_argument("--fetch-detail", action="store_true", help="同时拉取文章全文并生成 Markdown")
    sp.add_argument("--with-metrics", action="store_true", help="拉取正文时同时采集阅读/点赞/在看/分享等指标")
    sp.add_argument("--max-articles", type=int, default=20, help="单次最多入库/抓正文篇数（默认 20）")
    sp.set_defaults(func=cmd_collect_keyword)

    # 5. collect-url
    sp = sub.add_parser("collect-url", help="按文章链接（支持长链/短链）采集正文、指标与评论")
    sp.add_argument("urls", nargs="+", help="一个或多个微信文章 URL")
    sp.add_argument("--with-metrics", action="store_true", help="一步同时获取正文与互动指标")
    sp.add_argument("--full-html", action="store_true", help="额外使用 V4 保存完整 HTML 文档")
    sp.add_argument("--with-comments", action="store_true", help="同时采集文章顶级评论")
    sp.add_argument("--max-comment-pages", type=int, default=1, help="评论最多翻页数（默认 1）")
    sp.set_defaults(func=cmd_collect_url)

    # 6. collect-hot
    sp = sub.add_parser("collect-hot", help="采集近3天热门文章榜或低粉爆款文章榜")
    sp.add_argument("--mode", choices=["popular", "low-follower"], default="popular", help="榜单类型")
    sp.add_argument("--date", default="", help="低粉爆款统计日期 YYYY-MM-DD（默认昨天）")
    sp.add_argument("--range", choices=["3d", "7d", "30d"], default="7d", help="低粉爆款时间窗口")
    sp.add_argument("--pages", type=int, default=1, help="翻页数（默认 1）")
    sp.add_argument("--fetch-detail", action="store_true", help="是否同时采集正文")
    sp.add_argument("--max-articles", type=int, default=20, help="单次最多处理篇数（默认 20）")
    sp.set_defaults(func=cmd_collect_hot)

    # 7. monitor-add / list / remove / run
    sp = sub.add_parser("monitor-add", help="将公众号加入更新监测名单")
    sp.add_argument("--name", default="", help="公众号名称（将自动搜索解析 gh_id/biz）")
    sp.add_argument("--ghid", default="", help="公众号 gh_ 原始 ID")
    sp.add_argument("--wxid", default="", help="微信号")
    sp.add_argument("--biz", default="", help="公众号 biz ID")
    sp.set_defaults(func=cmd_monitor_add)

    sp = sub.add_parser("monitor-list", help="查看当前监测的公众号列表（本地免费）")
    sp.set_defaults(func=cmd_monitor_list)

    sp = sub.add_parser("monitor-remove", help="将指定公众号移出监测名单（本地免费）")
    sp.add_argument("identifier", help="公众号名称、gh_id、wx_id 或 biz")
    sp.set_defaults(func=cmd_monitor_remove)

    sp = sub.add_parser("monitor-run", help="执行公众号增量更新监测并生成本地报告")
    sp.add_argument("--account", default="", help="仅监测单个指定公众号（默认监测全部名单）")
    sp.add_argument("--max-pages", type=int, default=2, help="每个账号最多向前翻页数（默认 2）")
    sp.add_argument("--fetch-detail", action="store_true", help="对新发现文章自动采集正文并生成 Markdown")
    sp.add_argument("--with-metrics", action="store_true", help="采集新文正文时同时抓取互动指标")
    sp.add_argument("--max-new-details", type=int, default=10, help="单次监测最多抓取正文的篇数（默认 10）")
    sp.add_argument("--no-incremental-stop", action="store_true", help="遇到已归档文章时不提前停止翻页")
    sp.set_defaults(func=cmd_monitor_run)

    # 8. refresh-metrics
    sp = sub.add_parser("refresh-metrics", help="批量刷新本地库近期文章的互动指标（时间序列追踪）")
    sp.add_argument("--limit", type=int, default=10, help="刷新最近 N 篇文章（默认 10）")
    sp.add_argument("--with-comment-count", action="store_true", help="使用 V2 同时获取评论数与评论状态")
    sp.set_defaults(func=cmd_refresh_metrics)

    # 9. Local repo utilities (0 cost)
    sp = sub.add_parser("repo-stats", help="查看本地存储库统计信息（0 费用）")
    sp.set_defaults(func=cmd_repo_stats)

    sp = sub.add_parser("repo-search", help="在本地存储库中检索已归档文章（0 费用）")
    sp.add_argument("query", help="检索关键词")
    sp.add_argument("--limit", type=int, default=20, help="最多返回条数（默认 20）")
    sp.set_defaults(func=cmd_repo_search)

    sp = sub.add_parser("repo-export", help="将本地存储库导出为 JSON / CSV / Markdown（0 费用）")
    sp.add_argument("--format", choices=["json", "csv", "md"], default="md", help="导出格式（默认 md）")
    sp.add_argument("--output", default="", help="输出文件路径（默认写入 wechat_repo/reports/）")
    sp.set_defaults(func=cmd_repo_export)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
        return 0
    except KeyboardInterrupt:
        print("\n用户中断执行。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"\n[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
