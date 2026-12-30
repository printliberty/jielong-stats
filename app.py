# -*- coding: utf-8 -*-
"""接龙采购统计台：Flask 后端。"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import socket
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from flask import Flask, current_app, g, jsonify, redirect, render_template, request, send_file, session, url_for
import qrcode
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ai_parser import (
    apply_product_name_guard,
    exclude_first_order_line,
    get_deepseek_config,
    parse_chain_ai_safe,
    public_ai_config,
    recalculate_result,
    strip_unit_issues,
)
from parser import parse_chain

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_DB_PATH = DATA_DIR / "app.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    deadline TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    order_unit TEXT NOT NULL DEFAULT '份',
    price REAL,
    spec TEXT NOT NULL DEFAULT '',
    aliases TEXT NOT NULL DEFAULT '[]',
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS branches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    token TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS chains (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    branch_id INTEGER NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    parsed_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    parse_status TEXT NOT NULL DEFAULT 'ok',
    review_status TEXT NOT NULL DEFAULT 'auto',
    entry_type TEXT NOT NULL DEFAULT 'normal',
    included INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chains_label_unique
    ON chains(campaign_id, branch_id, label);
CREATE INDEX IF NOT EXISTS idx_chains_campaign_branch
    ON chains(campaign_id, branch_id);

CREATE TABLE IF NOT EXISTS chain_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chain_id INTEGER NOT NULL REFERENCES chains(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    raw_text TEXT NOT NULL,
    parsed_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS branch_progress (
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    branch_id INTEGER NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    is_complete INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT,
    PRIMARY KEY (campaign_id, branch_id)
);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


class ApiError(Exception):
    """可以直接转换成 JSON 响应的业务错误。"""

    def __init__(self, message: str, status: int = 400, code: str | None = None, **extra: Any):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra


def api_guard(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ApiError as error:
            payload: dict[str, Any] = {"ok": False, "error": error.message}
            if error.code:
                payload["code"] = error.code
            payload.update(error.extra)
            return jsonify(payload), error.status

    return wrapper


def ok(**payload: Any) -> Any:
    return jsonify({"ok": True, **payload})


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_raw(raw_text: str) -> str:
    text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    # 只去掉每行尾部空白，避免用户复制时带进来的空格影响内容的哈希。
    lines = [line.rstrip() for line in text.strip().split("\n")]
    return "\n".join(lines)


def content_hash(raw_text: str) -> str:
    return hashlib.sha256(normalize_raw(raw_text).encode("utf-8")).hexdigest()


def new_token() -> str:
    return secrets.token_hex(5)


def detect_lan_ip() -> str:
    """检测本机默认出口的局域网 IPv4，供手机在同一 Wi-Fi 下访问。"""
    for target in (("10.255.255.255", 1), ("192.168.1.1", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.3)
            sock.connect(target)
            ip = str(sock.getsockname()[0])
            if ip and not ip.startswith("127.") and ip != "0.0.0.0":
                return ip
        except OSError:
            pass
        finally:
            sock.close()
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return ""


def build_branch_qr_png(url: str) -> bytes:
    """把支局固定链接生成二维码 PNG；相同链接和参数生成的结果保持一致。"""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=12,
        border=4,
    )
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def get_share_base_url() -> str:
    """生成支局链接使用的访问地址。

    - 环境变量 JIELONG_PUBLIC_BASE_URL 优先（可填公网域名、隧道地址或用端口转发后的地址）
    - 通过 127.0.0.1/localhost 打开管理端时，自动换成本机局域网 IP + 当前端口
    - 通过局域网 IP 或域名打开时，直接使用当前访问地址
    """
    configured = os.environ.get("JIELONG_PUBLIC_BASE_URL", "").strip()
    if configured:
        if "://" not in configured:
            configured = "http://" + configured
        return configured.rstrip("/")
    parsed = urlsplit(request.host_url)
    if (parsed.hostname or "").lower() in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        lan_ip = detect_lan_ip()
        if lan_ip:
            port = parsed.port
            netloc = lan_ip + (f":{port}" if port else "")
            return f"{parsed.scheme}://{netloc}"
    return request.host_url.rstrip("/")


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def connect_db(path: str | Path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect_db(current_app.config["DB_PATH"])
    return g.db


def close_db(exception: Exception | None = None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


# ---------------------------------------------------------------------------
# 数据读取辅助
# ---------------------------------------------------------------------------

def get_products(conn: sqlite3.Connection, campaign_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM products WHERE campaign_id = ? ORDER BY sort_order, id",
        (campaign_id,),
    ).fetchall()
    products: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            aliases = json.loads(item.get("aliases") or "[]")
        except Exception:
            aliases = []
        if not isinstance(aliases, list):
            aliases = []
        item["aliases"] = [str(x).strip() for x in aliases if str(x).strip()]
        products.append(item)
    return products


def get_campaign(conn: sqlite3.Connection, campaign_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
    if row is None:
        raise ApiError("活动不存在", 404, "campaign_not_found")
    return dict(row)


def get_current_campaign_id(conn: sqlite3.Connection) -> int | None:
    row = conn.execute("SELECT value FROM app_state WHERE key = 'current_campaign_id'").fetchone()
    if row is not None:
        try:
            campaign_id = int(row["value"])
        except (TypeError, ValueError):
            campaign_id = None
        if campaign_id is not None:
            exists = conn.execute("SELECT 1 FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
            if exists:
                return campaign_id
    fallback = conn.execute("SELECT id FROM campaigns ORDER BY id DESC LIMIT 1").fetchone()
    if fallback is None:
        return None
    campaign_id = int(fallback["id"])
    set_current_campaign_id(conn, campaign_id)
    return campaign_id


def set_current_campaign_id(conn: sqlite3.Connection, campaign_id: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO app_state(key, value) VALUES('current_campaign_id', ?)",
        (str(campaign_id),),
    )


def get_branch_by_token(conn: sqlite3.Connection, token: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM branches WHERE token = ?", (token,)).fetchone()
    return _row_to_dict(row)


def get_branch_by_id(conn: sqlite3.Connection, branch_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM branches WHERE id = ?", (branch_id,)).fetchone()
    return _row_to_dict(row)


def clean_label(label: Any) -> str:
    return re.sub(r"\s+", " ", str(label or "")).strip()[:80]


def next_auto_label(
    conn: sqlite3.Connection,
    campaign_id: int,
    branch_id: int,
    prefix: str = "接龙",
) -> str:
    existing = {
        row["label"]
        for row in conn.execute(
            "SELECT label FROM chains WHERE campaign_id = ? AND branch_id = ?",
            (campaign_id, branch_id),
        ).fetchall()
    }
    index = 1
    while f"{prefix}{index}" in existing:
        index += 1
    return f"{prefix}{index}"


def ensure_unique_label(
    conn: sqlite3.Connection,
    campaign_id: int,
    branch_id: int,
    label: str,
    exclude_chain_id: int | None = None,
) -> None:
    if exclude_chain_id:
        row = conn.execute(
            "SELECT id FROM chains WHERE campaign_id = ? AND branch_id = ? AND label = ? AND id != ?",
            (campaign_id, branch_id, label, exclude_chain_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id FROM chains WHERE campaign_id = ? AND branch_id = ? AND label = ?",
            (campaign_id, branch_id, label),
        ).fetchone()
    if row is not None:
        raise ApiError(f"该支局已有一条名为“{label}”的接龙，请换一个名称；如果是同一个群更新，请直接更新原接龙", 409, "label_exists")


def mark_branch_incomplete(conn: sqlite3.Connection, campaign_id: int, branch_id: int) -> None:
    conn.execute(
        """
        INSERT INTO branch_progress(campaign_id, branch_id, is_complete, completed_at)
        VALUES(?, ?, 0, NULL)
        ON CONFLICT(campaign_id, branch_id) DO UPDATE SET
            is_complete = 0,
            completed_at = NULL
        """,
        (campaign_id, branch_id),
    )


def set_branch_complete(conn: sqlite3.Connection, campaign_id: int, branch_id: int, complete: bool) -> None:
    conn.execute(
        """
        INSERT INTO branch_progress(campaign_id, branch_id, is_complete, completed_at)
        VALUES(?, ?, ?, ?)
        ON CONFLICT(campaign_id, branch_id) DO UPDATE SET
            is_complete = excluded.is_complete,
            completed_at = excluded.completed_at
        """,
        (campaign_id, branch_id, 1 if complete else 0, utc_now() if complete else None),
    )


def find_duplicate_content(
    conn: sqlite3.Connection,
    campaign_id: int,
    branch_id: int,
    digest: str,
    exclude_chain_id: int | None = None,
) -> dict[str, Any] | None:
    sql = """
        SELECT id, label FROM chains
        WHERE campaign_id = ? AND branch_id = ? AND content_hash = ?
    """
    params: list[Any] = [campaign_id, branch_id, digest]
    if exclude_chain_id:
        sql += " AND id != ?"
        params.append(exclude_chain_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    return _row_to_dict(row)


def parse_chain_for_storage(
    raw_text: str,
    products: list[dict[str, Any]],
    *,
    remove_first_line: bool = True,
) -> dict[str, Any]:
    """接龙入库统一入口：全部交给 DeepSeek，不再调用规则解析器。"""
    return parse_chain_ai_safe(raw_text, products, remove_first_line=remove_first_line)


def insert_chain(
    conn: sqlite3.Connection,
    campaign_id: int,
    branch_id: int,
    label: str,
    raw_text: str,
    *,
    force: bool = False,
    use_ai: bool = True,
    entry_type: str = "normal",
) -> int:
    if entry_type not in ("normal", "supplement"):
        raise ApiError("接龙类型不合法", 400, "bad_entry_type")
    raw = normalize_raw(raw_text)
    if not raw:
        raise ApiError("接龙内容不能为空", 400, "empty_content")
    if len(raw) > 100_000:
        raise ApiError("接龙内容太长，请只粘贴本次接龙订单部分", 413, "too_long")
    label = clean_label(label)
    if not label:
        label = next_auto_label(
            conn,
            campaign_id,
            branch_id,
            prefix="补充" if entry_type == "supplement" else "接龙",
        )
    else:
        ensure_unique_label(conn, campaign_id, branch_id, label)
    digest = content_hash(raw)
    duplicate = find_duplicate_content(conn, campaign_id, branch_id, digest)
    if duplicate is not None and not force:
        raise ApiError(
            f"检测到与“{duplicate['label']}”已提交的接龙内容完全相同，可能是重复提交",
            409,
            "duplicate_content",
            existing_chain_id=duplicate["id"],
            existing_label=duplicate["label"],
        )
    products = get_products(conn, campaign_id)
    # 只有初始化演示数据时使用规则解析；真实填报全部走 AI。
    if use_ai:
        parsed = parse_chain_for_storage(
            raw,
            products,
            remove_first_line=(entry_type != "supplement"),
        )
    else:
        parsed = parse_chain(raw, products)
    now = utc_now()
    cursor = conn.execute(
        """
        INSERT INTO chains(
            campaign_id, branch_id, label, raw_text, content_hash, parsed_json,
            version, parse_status, review_status, entry_type, included, created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, ?, 1, ?, 'auto', ?, 1, ?, ?)
        """,
        (
            campaign_id, branch_id, label, raw, digest,
            json.dumps(parsed, ensure_ascii=False),
            parsed.get("status", "error"), entry_type, now, now,
        ),
    )
    chain_id = int(cursor.lastrowid)
    conn.execute(
        """
        INSERT INTO chain_revisions(chain_id, version, raw_text, parsed_json, created_at)
        VALUES(?, 1, ?, ?, ?)
        """,
        (chain_id, raw, json.dumps(parsed, ensure_ascii=False), now),
    )
    mark_branch_incomplete(conn, campaign_id, branch_id)
    return chain_id


def update_chain(
    conn: sqlite3.Connection,
    chain_id: int,
    *,
    new_raw_text: str | None = None,
    new_label: str | None = None,
    review_status: str | None = None,
    included: int | None = None,
) -> tuple[bool, str]:
    row = conn.execute("SELECT * FROM chains WHERE id = ?", (chain_id,)).fetchone()
    if row is None:
        raise ApiError("接龙不存在", 404, "chain_not_found")
    chain = dict(row)
    changed = False
    message = "内容没有变化"
    campaign_id = int(chain["campaign_id"])

    label = chain["label"]
    if new_label is not None:
        candidate_label = clean_label(new_label)
        if candidate_label and candidate_label != label:
            ensure_unique_label(conn, campaign_id, int(chain["branch_id"]), candidate_label, chain_id)
            label = candidate_label
            changed = True
            message = "接龙已更新"

    if new_raw_text is not None:
        raw = normalize_raw(new_raw_text)
        if not raw:
            raise ApiError("接龙内容不能为空", 400, "empty_content")
        if len(raw) > 100_000:
            raise ApiError("接龙内容太长，请只粘贴本次接龙订单部分", 413, "too_long")
        digest = content_hash(raw)
        if digest != chain["content_hash"]:
            entry_type = str(chain.get("entry_type") or "normal")
            parsed = parse_chain_for_storage(
                raw,
                get_products(conn, campaign_id),
                remove_first_line=(entry_type != "supplement"),
            )
            version = int(chain["version"]) + 1
            now = utc_now()
            conn.execute(
                """
                UPDATE chains SET
                    label = ?, raw_text = ?, content_hash = ?, parsed_json = ?,
                    version = ?, parse_status = ?, review_status = 'auto',
                    included = 1, updated_at = ?
                WHERE id = ?
                """,
                (
                    label, raw, digest, json.dumps(parsed, ensure_ascii=False),
                    version, parsed.get("status", "error"), now, chain_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO chain_revisions(chain_id, version, raw_text, parsed_json, created_at)
                VALUES(?, ?, ?, ?, ?)
                """,
                (chain_id, version, raw, json.dumps(parsed, ensure_ascii=False), now),
            )
            mark_branch_incomplete(conn, campaign_id, int(chain["branch_id"]))
            changed = True
            message = (
                "接龙已更新，但 AI 识别失败，请管理员稍后重试"
                if parsed.get("status") == "error"
                else "接龙已更新，旧版本已保留"
            )
        else:
            # 原始内容没变，只可能更新了群名。
            if changed:
                conn.execute("UPDATE chains SET label = ?, updated_at = ? WHERE id = ?", (label, utc_now(), chain_id))
            else:
                if new_label is not None and clean_label(new_label) == label:
                    message = "内容没有变化"
                else:
                    message = "内容没有变化"

    if review_status is not None:
        if review_status not in ("auto", "reviewed"):
            raise ApiError("核对状态不合法", 400, "bad_review_status")
        if review_status != chain["review_status"]:
            conn.execute("UPDATE chains SET review_status = ?, updated_at = ? WHERE id = ?", (review_status, utc_now(), chain_id))
            changed = True
            message = "已标记为已核对" if review_status == "reviewed" else "已恢复为待核对"

    if included is not None:
        included_value = 1 if int(included) else 0
        if included_value != int(chain["included"]):
            conn.execute("UPDATE chains SET included = ?, updated_at = ? WHERE id = ?", (included_value, utc_now(), chain_id))
            changed = True
            message = "已恢复计入汇总" if included_value else "已从汇总中移除"

    return changed, message


def replace_parsed_line_raw_text(
    raw_text: str,
    parsed: dict[str, Any],
    line_index: int,
    old_raw: str,
    new_raw: str,
) -> str | None:
    """把接龙原文中指定订单行替换成新的原文。"""
    raw_lines = normalize_raw(raw_text).splitlines()
    wanted = old_raw.strip()
    if not wanted:
        return None
    matches = [index for index, line in enumerate(raw_lines) if line.strip() == wanted]
    if not matches:
        return None

    original_order: list[str] = []
    offset = 0
    excluded = parsed.get("excluded_first_line")
    if isinstance(excluded, dict):
        original_order.append(str(excluded.get("raw") or "").strip())
        offset = 1
    parsed_lines = [line for line in (parsed.get("lines") or []) if isinstance(line, dict)]
    original_order.extend(str(line.get("raw") or "").strip() for line in parsed_lines)

    target_position = line_index + offset
    occurrence = sum(1 for raw in original_order[:target_position] if raw == wanted)
    if occurrence >= len(matches):
        occurrence = 0
    raw_lines[matches[occurrence]] = new_raw
    return "\n".join(raw_lines)


def update_chain_line(
    conn: sqlite3.Connection,
    chain_id: int,
    line_index: int,
    new_raw_line: str,
) -> tuple[bool, str]:
    """只修改并重新匹配接龙中的一条订单原文。"""
    row = conn.execute("SELECT * FROM chains WHERE id = ?", (chain_id,)).fetchone()
    if row is None:
        raise ApiError("接龙不存在", 404, "chain_not_found")
    chain = dict(row)
    try:
        parsed = json.loads(chain.get("parsed_json") or "{}")
    except (TypeError, ValueError):
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    lines = [line for line in (parsed.get("lines") or []) if isinstance(line, dict)]
    if line_index < 0 or line_index >= len(lines):
        raise ApiError("待修改的订单项不存在，请刷新后重试", 404, "line_not_found")

    raw_line = normalize_raw(new_raw_line).strip()
    if not raw_line:
        raise ApiError("订单原文不能为空", 400, "empty_line")
    if "\n" in raw_line or "\r" in raw_line:
        raise ApiError("一次只能修改一条订单原文，请保留在当前这一行", 400, "line_must_be_single")
    if len(raw_line) > 10_000:
        raise ApiError("这一条订单原文太长", 413, "line_too_long")

    old_line = lines[line_index]
    old_raw = str(old_line.get("raw") or old_line.get("order_text") or "").strip()
    if not old_raw:
        raise ApiError("没有找到这条订单的原文，请使用“编辑接龙原文”整体修改", 409, "line_raw_missing")

    campaign_id = int(chain["campaign_id"])
    products = get_products(conn, campaign_id)
    single = parse_chain_for_storage(raw_line, products, remove_first_line=False)
    single_lines = [line for line in (single.get("lines") or []) if isinstance(line, dict)]
    if not single_lines:
        issues = single.get("issues") or []
        detail = str(issues[0].get("message") or "") if issues and isinstance(issues[0], dict) else ""
        suffix = f"：{detail}" if detail else ""
        raise ApiError(f"重新匹配失败{suffix}", 502, "line_reparse_failed")
    if len(single_lines) != 1:
        raise ApiError("AI 识别出了多条订单，请只保留当前这一条原文", 400, "line_reparse_multiple")

    old_raw_text = chain["raw_text"]
    updated_raw_text = replace_parsed_line_raw_text(old_raw_text, parsed, line_index, old_raw, raw_line)
    if updated_raw_text is None:
        raise ApiError("没有在接龙原文中定位到这条订单，请使用“编辑接龙原文”整体修改", 409, "line_raw_not_found")

    new_line = single_lines[0]
    new_line["line_no"] = old_line.get("line_no", line_index + 1)
    new_line["raw"] = raw_line
    lines[line_index] = new_line
    parsed["lines"] = lines
    recalculate_result(parsed)

    version = int(chain["version"]) + 1
    now = utc_now()
    digest = content_hash(updated_raw_text)
    conn.execute(
        """
        UPDATE chains SET
            raw_text = ?, content_hash = ?, parsed_json = ?,
            version = ?, parse_status = ?, review_status = 'auto', updated_at = ?
        WHERE id = ?
        """,
        (
            updated_raw_text, digest, json.dumps(parsed, ensure_ascii=False),
            version, parsed.get("status", "error"), now, chain_id,
        ),
    )
    conn.execute(
        """
        INSERT INTO chain_revisions(chain_id, version, raw_text, parsed_json, created_at)
        VALUES(?, ?, ?, ?, ?)
        """,
        (chain_id, version, updated_raw_text, json.dumps(parsed, ensure_ascii=False), now),
    )
    mark_branch_incomplete(conn, campaign_id, int(chain["branch_id"]))
    message = "该条订单已重新匹配"
    if not int(chain.get("included", 1) or 0):
        message = "该条订单已重新匹配；整条接龙仍在汇总外"
    return True, message


# ---------------------------------------------------------------------------
# 解析结果与汇总
# ---------------------------------------------------------------------------

def serialize_chain(row: sqlite3.Row | dict[str, Any], duplicate_alert: bool = False) -> dict[str, Any]:
    chain = dict(row)
    parsed = chain.get("parsed_json")
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except Exception:
            parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    parse_status = chain.get("parse_status", "ok")
    review_status = chain.get("review_status", "auto")
    included = int(chain.get("included", 1) or 0)
    pending = included == 1 and parse_status != "ok" and review_status != "reviewed"
    return {
        "id": chain["id"],
        "campaign_id": chain["campaign_id"],
        "branch_id": chain["branch_id"],
        "branch_name": chain.get("branch_name", ""),
        "label": chain["label"],
        "raw_text": chain["raw_text"],
        "content_hash": chain["content_hash"],
        "version": chain["version"],
        "parse_status": parse_status,
        "review_status": review_status,
        "entry_type": chain.get("entry_type", "normal"),
        "included": included,
        "pending": pending,
        "duplicate_alert": duplicate_alert,
        "created_at": chain["created_at"],
        "updated_at": chain["updated_at"],
        "parsed": parsed,
        "line_count": len(parsed.get("lines", [])),
        "item_count": sum(len(line.get("items", [])) for line in parsed.get("lines", [])),
        "warning_count": len(parsed.get("issues", [])),
        "people_count": parsed.get("stats", {}).get("reported_people", 0),
    }


def refresh_current_product_names(chains: list[dict[str, Any]], products: list[dict[str, Any]]) -> None:
    """商品改名后，历史解析结果里的商品名也应展示当前名称，避免汇总与明细对不上。"""
    name_by_id = {int(product["id"]): product["name"] for product in products}
    for chain in chains:
        for line in chain.get("parsed", {}).get("lines", []):
            for item in line.get("items", []):
                product_id = item.get("product_id")
                if product_id is None:
                    continue
                try:
                    name = name_by_id.get(int(product_id))
                except (TypeError, ValueError):
                    name = None
                if name:
                    item["product_name"] = name


def _load_chains(
    conn: sqlite3.Connection,
    campaign_id: int,
    branch_id: int | None = None,
) -> list[dict[str, Any]]:
    sql = """
        SELECT c.*, b.name AS branch_name
        FROM chains c JOIN branches b ON b.id = c.branch_id
        WHERE c.campaign_id = ?
    """
    params: list[Any] = [campaign_id]
    if branch_id is not None:
        sql += " AND c.branch_id = ?"
        params.append(branch_id)
    sql += " ORDER BY b.sort_order, b.id, c.label, c.id"
    rows = conn.execute(sql, tuple(params)).fetchall()
    hashes = Counter(row["content_hash"] for row in rows)
    return [serialize_chain(row, hashes[row["content_hash"]] > 1) for row in rows]


def build_admin_state(conn: sqlite3.Connection) -> dict[str, Any]:
    campaign_id = get_current_campaign_id(conn)
    if campaign_id is None:
        raise ApiError("还没有活动", 404, "no_campaign")
    campaign = get_campaign(conn, campaign_id)
    products = get_products(conn, campaign_id)
    campaigns = [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM campaigns ORDER BY id DESC"
        ).fetchall()
    ]
    for item in campaigns:
        item["is_current"] = int(item["id"]) == campaign_id

    branch_rows = conn.execute("SELECT * FROM branches ORDER BY sort_order, id").fetchall()
    branches: list[dict[str, Any]] = [dict(row) for row in branch_rows]
    all_chain_counts = {
        int(row["branch_id"]): int(row["count"])
        for row in conn.execute(
            "SELECT branch_id, COUNT(*) AS count FROM chains GROUP BY branch_id"
        ).fetchall()
    }
    chain_rows = _load_chains(conn, campaign_id)
    refresh_current_product_names(chain_rows, products)
    chains = chain_rows

    progress_rows = conn.execute(
        "SELECT * FROM branch_progress WHERE campaign_id = ?", (campaign_id,)
    ).fetchall()
    progress = {int(row["branch_id"]): dict(row) for row in progress_rows}

    product_index = {int(product["id"]): index for index, product in enumerate(products)}
    column_count = len(products)
    row_map: dict[int, dict[str, Any]] = {}
    for branch in branches:
        branch_id = int(branch["id"])
        row_map[branch_id] = {
            "branch_id": branch_id,
            "branch_name": branch["name"],
            "complete": bool(progress.get(branch_id, {}).get("is_complete")),
            "completed_at": progress.get(branch_id, {}).get("completed_at"),
            "chain_count": 0,
            "pending_count": 0,
            "error_count": 0,
            "last_submit": None,
            "cells": [0.0 for _ in range(column_count)],
            "amount": 0.0,
        }

    totals = [0.0 for _ in range(column_count)]
    product_amounts = [0.0 for _ in range(column_count)]
    product_item_counts = [0 for _ in range(column_count)]
    product_branch_sets: list[set[int]] = [set() for _ in range(column_count)]
    grand_amount = 0.0
    pending_chains = 0
    included_chains = 0
    error_chains = 0
    item_count = 0

    for chain in chains:
        branch_id = int(chain["branch_id"])
        summary_row = row_map.get(branch_id)
        if summary_row is None:
            continue
        summary_row["chain_count"] += 1
        if chain["pending"]:
            summary_row["pending_count"] += 1
            pending_chains += 1
        if chain["included"]:
            included_chains += 1
        if chain["included"] and chain["parse_status"] == "error":
            summary_row["error_count"] += 1
            error_chains += 1
        if summary_row["last_submit"] is None or chain["updated_at"] > summary_row["last_submit"]:
            summary_row["last_submit"] = chain["updated_at"]
        if not chain["included"]:
            continue
        for line in chain["parsed"].get("lines", []):
            for item in line.get("items", []):
                product_id = item.get("product_id")
                index = product_index.get(int(product_id)) if product_id is not None else None
                if index is None:
                    continue
                qty = float(item.get("qty", 0) or 0)
                summary_row["cells"][index] += qty
                totals[index] += qty
                product = products[index]
                price = product.get("price")
                if price is not None:
                    amount = round(qty * float(price), 2)
                    summary_row["amount"] += amount
                    grand_amount += amount
                    product_amounts[index] += amount
                product_item_counts[index] += 1
                if qty:
                    product_branch_sets[index].add(branch_id)
                item_count += 1

    summary_rows = [row_map[int(branch["id"])] for branch in branches]
    for row in summary_rows:
        row["amount"] = round(row["amount"], 2)
        row["cells"] = [round(value, 2) for value in row["cells"]]
    totals = [round(value, 2) for value in totals]
    product_totals = [
        {
            "product_id": product["id"],
            "name": product["name"],
            "unit": product["order_unit"],
            "qty": totals[index],
            "amount": round(product_amounts[index], 2),
            "item_count": product_item_counts[index],
            "branch_count": len(product_branch_sets[index]),
        }
        for index, product in enumerate(products)
    ]

    for branch in branches:
        branch_id = int(branch["id"])
        branch["chain_count"] = row_map[branch_id]["chain_count"]
        branch["complete"] = row_map[branch_id]["complete"]
        branch["completed_at"] = row_map[branch_id]["completed_at"]
        branch["pending_count"] = row_map[branch_id]["pending_count"]
        branch["error_count"] = row_map[branch_id]["error_count"]
        branch["last_submit"] = row_map[branch_id]["last_submit"]
        branch["all_chain_count"] = all_chain_counts.get(branch_id, 0)

    return {
        "campaign": campaign,
        "campaigns": campaigns,
        "products": products,
        "branches": branches,
        "chains": chains,
        "summary": {
            "rows": summary_rows,
            "totals": totals,
            "product_totals": product_totals,
            "grand_amount": round(grand_amount, 2),
        },
        "stats": {
            "branch_total": len(branches),
            "completed_branches": sum(1 for branch in branches if branch["complete"]),
            "chain_total": len(chains),
            "included_chains": included_chains,
            "pending_chains": pending_chains,
            "error_chains": error_chains,
            "item_count": item_count,
            "total_amount": round(grand_amount, 2),
        },
        "ai": public_ai_config(),
        "generated_at": utc_now(),
    }


def build_submit_state(conn: sqlite3.Connection, branch: dict[str, Any]) -> dict[str, Any]:
    campaign_id = get_current_campaign_id(conn)
    if campaign_id is None:
        raise ApiError("当前没有进行中的活动", 404, "no_campaign")
    campaign = get_campaign(conn, campaign_id)
    products = get_products(conn, campaign_id)
    chains = _load_chains(conn, campaign_id, int(branch["id"]))
    refresh_current_product_names(chains, products)
    progress = conn.execute(
        "SELECT * FROM branch_progress WHERE campaign_id = ? AND branch_id = ?",
        (campaign_id, branch["id"]),
    ).fetchone()

    # 本支局的商品合计：包含所有“计入汇总”的接龙，金额按当前会员价估算。
    product_index = {int(product["id"]): index for index, product in enumerate(products)}
    product_quantities = [0.0 for _ in products]
    product_amounts = [0.0 for _ in products]
    included_chain_count = 0
    for chain in chains:
        if not chain["included"]:
            continue
        included_chain_count += 1
        for line in chain["parsed"].get("lines", []):
            for item in line.get("items", []):
                product_id = item.get("product_id")
                index = product_index.get(int(product_id)) if product_id is not None else None
                if index is None:
                    continue
                qty = float(item.get("qty", 0) or 0)
                product_quantities[index] += qty
                price = products[index].get("price")
                if price is not None:
                    product_amounts[index] += round(qty * float(price), 2)
    product_totals: list[dict[str, Any]] = []
    pricing_complete = True
    for index, product in enumerate(products):
        price = product.get("price")
        qty = round(product_quantities[index], 2)
        if price is None and qty > 0:
            pricing_complete = False
        product_totals.append({
            "product_id": product["id"],
            "name": product["name"],
            "unit": product["order_unit"],
            "price": price,
            "qty": qty,
            "amount": round(product_amounts[index], 2),
        })

    return {
        "branch": {"id": branch["id"], "name": branch["name"]},
        "campaign": campaign,
        "chains": chains,
        "product_totals": product_totals,
        "total_amount": round(sum(item["amount"] for item in product_totals), 2),
        "pricing_complete": pricing_complete,
        "included_chain_count": included_chain_count,
        "pending_chain_count": sum(1 for chain in chains if chain["pending"]),
        "ai": public_ai_config(),
        "is_complete": bool(progress["is_complete"]) if progress else False,
        "completed_at": progress["completed_at"] if progress else None,
        "server_time": utc_now(),
    }


# ---------------------------------------------------------------------------
# 演示数据
# ---------------------------------------------------------------------------

DEMO_HEADER = """#接龙
[庆祝]示例团购第十二期优惠购产品[庆祝][庆祝]

1️⃣ 纯手工肉丝辣椒酱:
⛵会员价:27元/3瓶

2️⃣粑粑柑:
⛵会员价:20元/8斤

3️⃣打手瓜子:
⛵会员价:24元/3斤

4️⃣微微残虾仁
干净漂亮，炒菜、包水饺均可，经济又实惠
⛵会员价:48元/1盒（3斤左右）

5️⃣荆家大锅饼
⛵会员价:8元/个

[礼物]本次接龙到周日上午12点，大约周一送货，请大家按需接龙！

"""

DEMO_PRODUCTS = [
    ("纯手工肉丝辣椒酱", "份", 27.0, "3瓶", ["辣椒酱", "肉丝辣椒酱"]),
    ("粑粑柑", "份", 20.0, "8斤", ["耙耙柑"]),
    ("打手瓜子", "份", 24.0, "3斤", ["瓜子"]),
    ("微微残虾仁", "份", 48.0, "1盒（约3斤）", ["虾仁"]),
    ("荆家大锅饼", "个", 8.0, "1个", ["锅饼"]),
]


def seed_demo_data(conn: sqlite3.Connection) -> None:
    now = utc_now()
    cursor = conn.execute(
        "INSERT INTO campaigns(name, deadline, status, created_at, updated_at) VALUES(?, ?, 'open', ?, ?)",
        ("示例团购第十二期优惠购", "本周日 12:00", now, now),
    )
    campaign_id = int(cursor.lastrowid)
    set_current_campaign_id(conn, campaign_id)
    for order, (name, unit, price, spec, aliases) in enumerate(DEMO_PRODUCTS, start=1):
        conn.execute(
            """
            INSERT INTO products(campaign_id, name, order_unit, price, spec, aliases, sort_order)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (campaign_id, name, unit, price, spec, json.dumps(aliases, ensure_ascii=False), order),
        )

    branches: dict[str, int] = {}
    for order, name in enumerate(("示例支局A", "示例支局B", "示例支局C"), start=1):
        token = new_token()
        while conn.execute("SELECT 1 FROM branches WHERE token = ?", (token,)).fetchone():
            token = new_token()
        cursor = conn.execute(
            "INSERT INTO branches(name, token, created_at, sort_order) VALUES(?, ?, ?, ?)",
            (name, token, now, order),
        )
        branches[name] = int(cursor.lastrowid)

    demo_chains = [
        ("示例支局A", "客户群A1", DEMO_HEADER +
         "1. 群主（示例） 虾仁1份\n"
         "2. 示例成员A:瓜子1份，辣椒酱1份，虾仁1份，粑粑柑1份，锅饼1个\n"
         "3. 示例成员B 虾仁一份\n"
         "4. 示例成员C 虾仁一份。"),
        ("示例支局A", "客户群A2",
         "1. 群主（示例） 虾仁1份\n"
         "2. 示例成员D 虾仁2份瓜子一份粑粑干1份"),
        ("示例支局B", "客户群B1",
         "1. 群主（示例） 虾仁1份\n"
         "2. 示例成员E 耙耙柑一份  打手瓜子一份 虾仁一份\n"
         "3. 示例成员F 虾仁一份"),
        ("示例支局C", "客户群C1",
         "1. 群主（示例） 虾仁1份\n"
         "2. 示例成员G  虾仁一份\n"
         "3. 示例成员H 锅饼2"),
    ]
    for branch_name, label, raw_text in demo_chains:
        # 演示数据不调用外部 AI，保持离线可用。
        insert_chain(conn, campaign_id, branches[branch_name], label, raw_text, force=True, use_ai=False)
    for branch_name in ("示例支局A", "示例支局C"):
        set_branch_complete(conn, campaign_id, branches[branch_name], True)
    conn.commit()


def ensure_branch_sort_order(conn: sqlite3.Connection) -> None:
    """兼容已经存在的数据库：补上 sort_order 列，并把旧顺序初始化为 id 顺序。"""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(branches)").fetchall()}
    if "sort_order" not in columns:
        conn.execute("ALTER TABLE branches ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
    rows = conn.execute("SELECT id, sort_order FROM branches ORDER BY id").fetchall()
    if not rows:
        return
    max_order = max(int(row["sort_order"] or 0) for row in rows)
    if max_order == 0:
        for order, row in enumerate(rows, start=1):
            conn.execute("UPDATE branches SET sort_order = ? WHERE id = ?", (order, row["id"]))
        return
    # 正常情况下新支局会直接写 sort_order；这里兜底修复历史遗留的 0 值。
    zero_rows = [row for row in rows if int(row["sort_order"] or 0) <= 0]
    next_order = max_order + 1
    for row in zero_rows:
        conn.execute("UPDATE branches SET sort_order = ? WHERE id = ?", (next_order, row["id"]))
        next_order += 1


def ensure_chain_entry_type(conn: sqlite3.Connection) -> None:
    """兼容旧数据库：为 chains 表补上正常接龙 / 补充订单类型字段。"""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(chains)").fetchall()}
    if "entry_type" not in columns:
        conn.execute("ALTER TABLE chains ADD COLUMN entry_type TEXT NOT NULL DEFAULT 'normal'")


def seed_empty_campaign(conn: sqlite3.Connection) -> None:
    """给正式部署使用的空库：只有一个空活动，不生成示例支局/接龙。"""
    now = utc_now()
    name = os.environ.get("JIELONG_INITIAL_CAMPAIGN", "接龙采购").strip() or "接龙采购"
    cursor = conn.execute(
        "INSERT INTO campaigns(name, deadline, status, created_at, updated_at) VALUES(?, '', 'open', ?, ?)",
        (name, now, now),
    )
    set_current_campaign_id(conn, int(cursor.lastrowid))
    conn.commit()


def migrate_first_order_rule(conn: sqlite3.Connection) -> None:
    """把“第1条为示例、不计入统计”的规则应用到已有接龙。

    只处理还没有 first_line_excluded 标记的历史识别结果；不调用 AI，
    保留原始接龙文本，并更新解析状态。
    """
    rows = conn.execute(
        "SELECT id, entry_type, parsed_json, parse_status FROM chains"
    ).fetchall()
    for row in rows:
        if str(row["entry_type"] or "normal") == "supplement":
            continue
        try:
            parsed = json.loads(row["parsed_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, dict) or parsed.get("first_line_excluded"):
            continue
        updated = exclude_first_order_line(dict(parsed))
        status = updated.get("status") or row["parse_status"]
        conn.execute(
            "UPDATE chains SET parsed_json = ?, parse_status = ? WHERE id = ?",
            (json.dumps(updated, ensure_ascii=False), status, row["id"]),
        )


def migrate_product_name_guard(conn: sqlite3.Connection) -> None:
    """重新检查已有接龙里的商品名，差异过大的项从统计中排除。

    不调用 AI，不修改接龙原文，只调整当前解析结果和提示。
    """
    campaign_rows = conn.execute("SELECT id FROM campaigns").fetchall()
    for campaign_row in campaign_rows:
        campaign_id = int(campaign_row["id"])
        products = get_products(conn, campaign_id)
        rows = conn.execute(
            "SELECT id, parsed_json, parse_status FROM chains WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchall()
        for row in rows:
            try:
                parsed = json.loads(row["parsed_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(parsed, dict):
                continue
            updated = json.loads(json.dumps(parsed, ensure_ascii=False))
            if not apply_product_name_guard(updated, products):
                continue
            status = updated.get("status") or row["parse_status"]
            conn.execute(
                """
                UPDATE chains
                SET parsed_json = ?, parse_status = ?, review_status = 'auto'
                WHERE id = ?
                """,
                (json.dumps(updated, ensure_ascii=False), status, row["id"]),
            )


def migrate_unit_issue_prompts(conn: sqlite3.Connection) -> None:
    """移除历史接龙中“单位缺失/单位不一致”相关提示，不调用 AI。"""
    rows = conn.execute("SELECT id, parsed_json, parse_status FROM chains").fetchall()
    for row in rows:
        try:
            parsed = json.loads(row["parsed_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        updated = json.loads(json.dumps(parsed, ensure_ascii=False))
        if not strip_unit_issues(updated):
            continue
        conn.execute(
            "UPDATE chains SET parsed_json = ?, parse_status = ? WHERE id = ?",
            (json.dumps(updated, ensure_ascii=False), updated.get("status") or row["parse_status"], row["id"]),
        )


def init_database(app: Flask) -> None:
    db_path = app.config["DB_PATH"]
    conn = connect_db(db_path)
    conn.executescript(SCHEMA)
    ensure_branch_sort_order(conn)
    ensure_chain_entry_type(conn)
    count = conn.execute("SELECT COUNT(*) AS c FROM campaigns").fetchone()["c"]
    if int(count) == 0:
        seed_demo = os.environ.get("JIELONG_SEED_DEMO", "1").strip().lower()
        if seed_demo in ("0", "false", "no", "off"):
            seed_empty_campaign(conn)
        else:
            seed_demo_data(conn)
    migrate_first_order_rule(conn)
    migrate_product_name_guard(conn)
    migrate_unit_issue_prompts(conn)
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Excel 导出
# ---------------------------------------------------------------------------

GREEN = "145C43"
GREEN_DARK = "0E4633"
CREAM = "F4F1E8"
ORANGE = "FFF2DE"
RED = "B63A32"
THIN_BORDER = Border(
    left=Side(style="thin", color="DDD8CB"),
    right=Side(style="thin", color="DDD8CB"),
    top=Side(style="thin", color="DDD8CB"),
    bottom=Side(style="thin", color="DDD8CB"),
)
HEADER_FONT = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
BODY_FONT = Font(name="微软雅黑", size=10)
TITLE_FONT = Font(name="微软雅黑", size=16, bold=True, color=GREEN_DARK)
MUTED_FONT = Font(name="微软雅黑", size=9, color="6B7A70")


def style_header_row(ws: Any, row: int, column_count: int) -> None:
    for col in range(1, column_count + 1):
        cell = ws.cell(row=row, column=col)
        cell.font = HEADER_FONT
        cell.fill = PatternFill("solid", fgColor=GREEN)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER
    ws.row_dimensions[row].height = 30


def style_body(ws: Any, first_row: int, last_row: int, column_count: int, wrap_columns: set[int] | None = None) -> None:
    wrap_columns = wrap_columns or set()
    for row in range(first_row, last_row + 1):
        for col in range(1, column_count + 1):
            cell = ws.cell(row=row, column=col)
            cell.font = BODY_FONT
            cell.border = THIN_BORDER
            cell.alignment = Alignment(
                vertical="center",
                wrap_text=col in wrap_columns,
                horizontal="center" if col > 1 and col not in wrap_columns else "left",
            )


def add_sheet_title(ws: Any, title: str, meta: str, column_count: int) -> None:
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=column_count)
    ws.cell(row=1, column=1, value=title).font = TITLE_FONT
    ws.cell(row=1, column=1).alignment = Alignment(vertical="center")
    ws.row_dimensions[1].height = 30
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=column_count)
    ws.cell(row=2, column=1, value=meta).font = MUTED_FONT
    ws.cell(row=2, column=1).alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[2].height = 24


def build_excel(state: dict[str, Any]) -> io.BytesIO:
    campaign = state["campaign"]
    products = state["products"]
    summary = state["summary"]
    status_text = "收集中" if campaign.get("status") == "open" else "已结束"
    exported_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    meta = f"截止时间：{campaign.get('deadline') or '未填写'}　｜　状态：{status_text}　｜　导出时间：{exported_at}　｜　数据范围：当前活动"
    wb = Workbook()

    # 1. 支局汇总 -----------------------------------------------------------
    ws = wb.active
    ws.title = "支局汇总"
    headers = ["支局"] + [f"{product['name']}\n（{product['order_unit']}）" for product in products] + ["合计金额（元）"]
    add_sheet_title(ws, f"{campaign['name']} · 支局汇总", meta, len(headers))
    ws.append([])
    ws.append(headers)
    style_header_row(ws, 4, len(headers))
    first_body = 5
    for row in summary["rows"]:
        ws.append([row["branch_name"], *row["cells"], row["amount"]])
    ws.append(["合计", *summary["totals"], summary["grand_amount"]])
    total_row = ws.max_row
    ws.append([
        "商品金额",
        *[item["amount"] for item in summary.get("product_totals", [])],
        summary["grand_amount"],
    ])
    last_body = ws.max_row
    style_body(ws, first_body, last_body, len(headers))
    for col in range(2, len(headers) + 1):
        for row in range(first_body, last_body + 1):
            ws.cell(row=row, column=col).number_format = "#,##0.##"
    for styled_row in (total_row, last_body):
        for col in range(1, len(headers) + 1):
            ws.cell(row=styled_row, column=col).font = Font(name="微软雅黑", size=10, bold=True, color=GREEN_DARK)
            ws.cell(row=styled_row, column=col).fill = PatternFill("solid", fgColor=CREAM)
    ws.column_dimensions["A"].width = 20
    for col in range(2, len(headers) + 1):
        ws.column_dimensions[get_column_letter(col)].width = 18
    ws.freeze_panes = "B5"
    ws.sheet_view.showGridLines = False

    # 2. 商品合计 -----------------------------------------------------------
    ws_product = wb.create_sheet("商品合计")
    headers_product = ["商品", "下单单位", "合计数量", "购买支局数", "订单项次", "参考金额（元）"]
    add_sheet_title(ws_product, f"{campaign['name']} · 商品合计", meta, len(headers_product))
    ws_product.append([])
    ws_product.append(headers_product)
    style_header_row(ws_product, 4, len(headers_product))
    first_product_row = 5
    for product_total in summary.get("product_totals", []):
        ws_product.append([
            product_total["name"],
            product_total["unit"],
            product_total["qty"],
            product_total["branch_count"],
            product_total["item_count"],
            product_total["amount"],
        ])
    ws_product.append([
        "合计", "", "—", "",
        sum(item["item_count"] for item in summary.get("product_totals", [])),
        summary["grand_amount"],
    ])
    last_product_row = ws_product.max_row
    style_body(ws_product, first_product_row, last_product_row, len(headers_product))
    for col in (3, 4, 5, 6):
        for row in range(first_product_row, last_product_row + 1):
            ws_product.cell(row=row, column=col).number_format = "#,##0.##"
    for col in range(1, len(headers_product) + 1):
        ws_product.cell(row=last_product_row, column=col).font = Font(name="微软雅黑", size=10, bold=True, color=GREEN_DARK)
        ws_product.cell(row=last_product_row, column=col).fill = PatternFill("solid", fgColor=CREAM)
    ws_product.column_dimensions["A"].width = 26
    ws_product.column_dimensions["B"].width = 12
    ws_product.column_dimensions["C"].width = 12
    ws_product.column_dimensions["D"].width = 14
    ws_product.column_dimensions["E"].width = 12
    ws_product.column_dimensions["F"].width = 17
    ws_product.freeze_panes = "A5"
    ws_product.sheet_view.showGridLines = False

    # 3. 支局分群汇总 -------------------------------------------------------
    ws2 = wb.create_sheet("支局分群汇总")
    headers2 = ["支局", "接龙 / 群"] + [f"{product['name']}\n（{product['order_unit']}）" for product in products] + ["金额（元）"]
    add_sheet_title(ws2, f"{campaign['name']} · 支局分群汇总", meta, len(headers2))
    ws2.append([])
    ws2.append(headers2)
    style_header_row(ws2, 4, len(headers2))
    first_chain_row = 5
    for chain in state["chains"]:
        if not chain["included"]:
            continue
        cells = [0.0 for _ in products]
        amount = 0.0
        product_index = {int(product["id"]): index for index, product in enumerate(products)}
        for line in chain["parsed"].get("lines", []):
            for item in line.get("items", []):
                index = product_index.get(int(item["product_id"])) if item.get("product_id") is not None else None
                if index is None:
                    continue
                qty = float(item.get("qty", 0) or 0)
                cells[index] += qty
                price = products[index].get("price")
                if price is not None:
                    amount += qty * float(price)
        ws2.append([
            chain["branch_name"], chain["label"], *[round(v, 2) for v in cells], round(amount, 2)
        ])
    if ws2.max_row >= first_chain_row:
        style_body(ws2, first_chain_row, ws2.max_row, len(headers2))
    ws2.column_dimensions["A"].width = 20
    ws2.column_dimensions["B"].width = 18
    for col in range(3, len(headers2) + 1):
        ws2.column_dimensions[get_column_letter(col)].width = 16
    ws2.freeze_panes = "C5"
    ws2.sheet_view.showGridLines = False

    # 4. 订单明细 -----------------------------------------------------------
    ws3 = wb.create_sheet("订单明细")
    headers3 = ["支局", "接龙 / 群", "成员", "商品", "数量", "单位", "核对提示"]
    add_sheet_title(ws3, f"{campaign['name']} · 订单明细", meta, len(headers3))
    ws3.append([])
    ws3.append(headers3)
    style_header_row(ws3, 4, len(headers3))
    first_detail_row = 5
    for chain in state["chains"]:
        if not chain["included"]:
            continue
        for line in chain["parsed"].get("lines", []):
            for item in line.get("items", []):
                notes = item.get("note") or ""
                ws3.append([
                    chain["branch_name"], chain["label"], line.get("person", ""),
                    item.get("product_name", ""), item.get("qty", 0), item.get("unit", ""), notes,
                ])
    if ws3.max_row >= first_detail_row:
        style_body(ws3, first_detail_row, ws3.max_row, len(headers3), wrap_columns={7})
    ws3.column_dimensions["A"].width = 18
    ws3.column_dimensions["B"].width = 16
    ws3.column_dimensions["C"].width = 22
    ws3.column_dimensions["D"].width = 24
    ws3.column_dimensions["E"].width = 10
    ws3.column_dimensions["F"].width = 8
    ws3.column_dimensions["G"].width = 40
    ws3.freeze_panes = "A5"
    ws3.sheet_view.showGridLines = False

    # 5. 接龙台账 -----------------------------------------------------------
    ws4 = wb.create_sheet("接龙台账")
    headers4 = ["支局", "接龙 / 群", "类型", "版本", "解析状态", "核对状态", "计入汇总", "更新时间", "人数", "订单项数", "问题摘要", "原始接龙"]
    add_sheet_title(ws4, f"{campaign['name']} · 接龙台账", meta, len(headers4))
    ws4.append([])
    ws4.append(headers4)
    style_header_row(ws4, 4, len(headers4))
    first_ledger_row = 5
    parse_labels = {"ok": "正常", "review": "待核对", "error": "解析失败"}
    review_labels = {"auto": "未处理", "reviewed": "已核对"}
    entry_labels = {"normal": "正常接龙", "supplement": "补充订单"}
    for chain in state["chains"]:
        issues = "；".join(issue.get("message", "") for issue in chain["parsed"].get("issues", []))
        ws4.append([
            chain["branch_name"], chain["label"],
            entry_labels.get(chain.get("entry_type", "normal"), chain.get("entry_type", "normal")),
            chain["version"],
            parse_labels.get(chain["parse_status"], chain["parse_status"]),
            review_labels.get(chain["review_status"], chain["review_status"]),
            "是" if chain["included"] else "否",
            chain["updated_at"],
            chain["people_count"], chain["item_count"], issues, chain["raw_text"],
        ])
    if ws4.max_row >= first_ledger_row:
        style_body(ws4, first_ledger_row, ws4.max_row, len(headers4), wrap_columns={11, 12})
        for row in range(first_ledger_row, ws4.max_row + 1):
            ws4.row_dimensions[row].height = 68
            ws4.cell(row=row, column=12).alignment = Alignment(vertical="top", wrap_text=True)
            if ws4.cell(row=row, column=7).value != "是":
                for col in range(1, len(headers4) + 1):
                    ws4.cell(row=row, column=col).fill = PatternFill("solid", fgColor="F2F2F2")
    ws4.column_dimensions["A"].width = 18
    ws4.column_dimensions["B"].width = 16
    ws4.column_dimensions["C"].width = 10
    ws4.column_dimensions["D"].width = 8
    ws4.column_dimensions["E"].width = 11
    ws4.column_dimensions["F"].width = 10
    ws4.column_dimensions["G"].width = 10
    ws4.column_dimensions["H"].width = 20
    ws4.column_dimensions["I"].width = 7
    ws4.column_dimensions["J"].width = 9
    ws4.column_dimensions["K"].width = 40
    ws4.column_dimensions["L"].width = 72
    ws4.freeze_panes = "A5"
    ws4.sheet_view.showGridLines = False

    # 6. 说明 ---------------------------------------------------------------
    ws5 = wb.create_sheet("说明")
    ws5.sheet_view.showGridLines = False
    ws5.column_dimensions["A"].width = 22
    ws5.column_dimensions["B"].width = 76
    add_sheet_title(ws5, "导出说明", meta, 2)
    notes = [
        ("活动名称", campaign["name"]),
        ("截止时间", campaign.get("deadline") or "未填写"),
        ("支局数量", state["stats"]["branch_total"]),
        ("已交齐支局", state["stats"]["completed_branches"]),
        ("接龙总数", state["stats"]["chain_total"]),
        ("待核对接龙", state["stats"]["pending_chains"]),
        ("解析失败接龙", state["stats"]["error_chains"]),
        ("统计口径", "主表按支局汇总，包含所有“计入汇总”的接龙；已移除或不计入的接龙可在“接龙台账”查看。"),
        ("商品合计口径", "“商品合计”工作表按商品汇总数量、购买支局数、订单项次和参考金额；不同商品单位不同，不合计数量。"),
        ("待核对提示", "带“按相似字匹配”“未写数量”“单位不一致”等提示的订单项可能影响数量，建议在网页里核对后再使用。"),
        ("金额说明", "金额按商品配置中的会员价乘以下单数量估算，未考虑配送、优惠等其他费用。"),
    ]
    for label, value in notes:
        ws5.append([label, value])
    style_body(ws5, ws5.max_row - len(notes) + 1, ws5.max_row, 2, wrap_columns={2})
    for row in range(ws5.max_row - len(notes) + 1, ws5.max_row + 1):
        ws5.cell(row=row, column=1).font = Font(name="微软雅黑", size=10, bold=True)
        ws5.row_dimensions[row].height = 28
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer


# ---------------------------------------------------------------------------
# Flask 应用
# ---------------------------------------------------------------------------

def create_app(db_path: str | Path | None = None) -> Flask:
    app = Flask(__name__)
    app.config["DB_PATH"] = str(db_path or os.environ.get("JIELONG_DB") or DEFAULT_DB_PATH)
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.config["ADMIN_PASSWORD"] = os.environ.get("JIELONG_ADMIN_PASSWORD", "")
    app.config["SECRET_KEY"] = os.environ.get("JIELONG_SECRET_KEY") or secrets.token_hex(32)
    app.json.ensure_ascii = False
    app.teardown_appcontext(close_db)
    init_database(app)

    def get_campaign_id() -> int:
        campaign_id = get_current_campaign_id(get_db())
        if campaign_id is None:
            raise ApiError("还没有活动", 404, "no_campaign")
        return campaign_id

    def safe_next_url(value: str | None) -> str:
        next_url = value or "/"
        if not next_url.startswith("/") or next_url.startswith("//"):
            return "/"
        return next_url

    @app.before_request
    def admin_password_gate() -> Any:
        if not app.config.get("ADMIN_PASSWORD"):
            return None
        path = request.path
        # 支局填报、静态资源和登录页不要求管理员口令。
        if (
            path in ("/login", "/logout")
            or path.startswith("/static/")
            or path.startswith("/submit/")
            or path.startswith("/api/submit/")
            or path == "/favicon.ico"
        ):
            return None
        protected = (
            path in ("/", "/admin", "/export.xlsx")
            or path.startswith("/api/admin/")
        )
        if protected and not session.get("admin_authenticated"):
            if path.startswith("/api/"):
                return jsonify({"ok": False, "error": "需要管理员登录", "code": "admin_auth_required"}), 401
            next_url = request.full_path.rstrip("?") if request.query_string else path
            return redirect(url_for("login", next=safe_next_url(next_url)))
        return None

    # 页面 -----------------------------------------------------------------
    @app.get("/healthz")
    def healthz() -> Any:
        get_db().execute("SELECT 1").fetchone()
        return jsonify({"ok": True, "status": "ok"})

    @app.get("/")
    @app.get("/admin")
    def admin_page() -> Any:
        return render_template("admin.html", auth_enabled=bool(app.config.get("ADMIN_PASSWORD")))

    @app.route("/login", methods=["GET", "POST"])
    def login() -> Any:
        if not app.config.get("ADMIN_PASSWORD"):
            return redirect("/")
        next_url = safe_next_url(request.values.get("next"))
        if session.get("admin_authenticated"):
            return redirect(next_url)
        error = ""
        if request.method == "POST":
            password = request.form.get("password", "")
            if secrets.compare_digest(password, str(app.config["ADMIN_PASSWORD"])):
                session.clear()
                session["admin_authenticated"] = True
                return redirect(next_url)
            error = "管理口令不正确，请重新输入。"
        return render_template("login.html", error=error, next_url=next_url), (401 if error else 200)

    @app.get("/logout")
    def logout() -> Any:
        session.clear()
        return redirect(url_for("login") if app.config.get("ADMIN_PASSWORD") else "/")

    @app.get("/submit/<token>")
    def submit_page(token: str) -> Any:
        conn = get_db()
        branch = get_branch_by_token(conn, token)
        if branch is None:
            return render_template(
                "message.html",
                title="填报链接无效",
                message="这个链接不存在或已被停用，请向管理员确认填报入口。",
            ), 404
        return render_template("submit.html", token=token, branch_name=branch["name"])

    # 管理端 API -----------------------------------------------------------
    @app.get("/api/admin/state")
    @api_guard
    def admin_state() -> Any:
        state = build_admin_state(get_db())
        state["share_base_url"] = get_share_base_url()
        return ok(state=state)

    @app.get("/api/admin/branches/<int:branch_id>/qr.png")
    @api_guard
    def admin_branch_qr(branch_id: int) -> Any:
        conn = get_db()
        branch = get_branch_by_id(conn, branch_id)
        if branch is None:
            raise ApiError("支局不存在", 404, "branch_not_found")
        link = f"{get_share_base_url()}/submit/{branch['token']}"
        payload = build_branch_qr_png(link)
        filename = re.sub(r'[\\/:*?"<>|]+', "_", str(branch["name"])).strip() or "支局"
        response = send_file(
            io.BytesIO(payload),
            mimetype="image/png",
            as_attachment=request.args.get("download") in ("1", "true", "yes"),
            download_name=f"{filename}-二维码.png",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/admin/branches/reorder")
    @api_guard
    def admin_reorder_branches() -> Any:
        data = request.get_json(silent=True) or {}
        raw_ids = data.get("branch_ids")
        if not isinstance(raw_ids, list):
            raise ApiError("支局顺序数据格式不正确", 400, "bad_branch_order")
        try:
            branch_ids = [int(value) for value in raw_ids]
        except (TypeError, ValueError):
            raise ApiError("支局顺序数据格式不正确", 400, "bad_branch_order")
        conn = get_db()
        existing_ids = [
            int(row["id"])
            for row in conn.execute("SELECT id FROM branches ORDER BY sort_order, id").fetchall()
        ]
        if len(branch_ids) != len(set(branch_ids)) or set(branch_ids) != set(existing_ids):
            raise ApiError("支局顺序与当前支局列表不一致，请刷新后再试", 400, "bad_branch_order")
        for order, branch_id in enumerate(branch_ids, start=1):
            conn.execute("UPDATE branches SET sort_order = ? WHERE id = ?", (order, branch_id))
        conn.commit()
        return ok(count=len(branch_ids))

    @app.post("/api/admin/branches")
    @api_guard
    def admin_add_branch() -> Any:
        data = request.get_json(silent=True) or {}
        name = re.sub(r"\s+", " ", str(data.get("name", ""))).strip()
        if not name:
            raise ApiError("请输入支局名称", 400, "empty_name")
        if len(name) > 80:
            raise ApiError("支局名称太长", 400, "name_too_long")
        conn = get_db()
        if conn.execute("SELECT 1 FROM branches WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
            raise ApiError("这个支局名称已经存在", 409, "branch_exists")
        token = new_token()
        while conn.execute("SELECT 1 FROM branches WHERE token = ?", (token,)).fetchone():
            token = new_token()
        next_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) + 1 AS next_order FROM branches"
        ).fetchone()["next_order"]
        cursor = conn.execute(
            "INSERT INTO branches(name, token, created_at, sort_order) VALUES(?, ?, ?, ?)",
            (name, token, utc_now(), next_order),
        )
        conn.commit()
        return ok(branch={"id": cursor.lastrowid, "name": name, "token": token})

    @app.patch("/api/admin/branches/<int:branch_id>")
    @api_guard
    def admin_rename_branch(branch_id: int) -> Any:
        data = request.get_json(silent=True) or {}
        name = re.sub(r"\s+", " ", str(data.get("name", ""))).strip()
        if not name:
            raise ApiError("请输入支局名称", 400, "empty_name")
        if len(name) > 80:
            raise ApiError("支局名称太长", 400, "name_too_long")
        conn = get_db()
        branch = get_branch_by_id(conn, branch_id)
        if branch is None:
            raise ApiError("支局不存在", 404, "branch_not_found")
        duplicate = conn.execute(
            "SELECT 1 FROM branches WHERE name = ? COLLATE NOCASE AND id != ?",
            (name, branch_id),
        ).fetchone()
        if duplicate:
            raise ApiError("这个支局名称已经存在", 409, "branch_exists")
        token = str(branch["token"])
        token_changed = name != str(branch["name"])
        if token_changed:
            # 二维码与支局填报 token 绑定；名称改变时生成新的 token，
            # 保证“名称不变时二维码不变，改名后重新生成新二维码”。
            token = new_token()
            while conn.execute("SELECT 1 FROM branches WHERE token = ?", (token,)).fetchone():
                token = new_token()
            conn.execute(
                "UPDATE branches SET name = ?, token = ? WHERE id = ?",
                (name, token, branch_id),
            )
        else:
            conn.execute("UPDATE branches SET name = ? WHERE id = ?", (name, branch_id))
        conn.commit()
        return ok(branch={"id": branch_id, "name": name, "token": token, "token_changed": token_changed})

    @app.delete("/api/admin/branches/<int:branch_id>")
    @api_guard
    def admin_delete_branch(branch_id: int) -> Any:
        conn = get_db()
        branch = get_branch_by_id(conn, branch_id)
        if branch is None:
            raise ApiError("支局不存在", 404, "branch_not_found")
        count = conn.execute("SELECT COUNT(*) AS c FROM chains WHERE branch_id = ?", (branch_id,)).fetchone()["c"]
        if int(count) > 0:
            raise ApiError("这个支局下还有接龙记录，请先删除接龙后再删除支局", 409, "branch_has_chains")
        conn.execute("DELETE FROM branches WHERE id = ?", (branch_id,))
        conn.commit()
        return ok()

    @app.post("/api/admin/campaigns")
    @api_guard
    def admin_create_campaign() -> Any:
        data = request.get_json(silent=True) or {}
        name = re.sub(r"\s+", " ", str(data.get("name", ""))).strip()
        deadline = str(data.get("deadline", "")).strip()[:120]
        if not name:
            raise ApiError("请输入活动名称", 400, "empty_name")
        if len(name) > 80:
            raise ApiError("活动名称太长", 400, "name_too_long")
        conn = get_db()
        now = utc_now()
        cursor = conn.execute(
            "INSERT INTO campaigns(name, deadline, status, created_at, updated_at) VALUES(?, ?, 'open', ?, ?)",
            (name, deadline, now, now),
        )
        campaign_id = int(cursor.lastrowid)
        # 新一期不复制上一期的商品设置：商品列表从空白开始，由管理员重新添加。
        set_current_campaign_id(conn, campaign_id)
        conn.commit()
        return ok(campaign_id=campaign_id)

    @app.post("/api/admin/campaigns/<int:campaign_id>/activate")
    @api_guard
    def admin_activate_campaign(campaign_id: int) -> Any:
        conn = get_db()
        get_campaign(conn, campaign_id)
        set_current_campaign_id(conn, campaign_id)
        conn.commit()
        return ok()

    @app.patch("/api/admin/campaigns/<int:campaign_id>")
    @api_guard
    def admin_update_campaign(campaign_id: int) -> Any:
        data = request.get_json(silent=True) or {}
        conn = get_db()
        campaign = get_campaign(conn, campaign_id)
        name = campaign["name"]
        deadline = campaign["deadline"]
        status = campaign["status"]
        if "name" in data:
            name = re.sub(r"\s+", " ", str(data.get("name", ""))).strip()
            if not name:
                raise ApiError("活动名称不能为空", 400, "empty_name")
            if len(name) > 80:
                raise ApiError("活动名称太长", 400, "name_too_long")
        if "deadline" in data:
            deadline = str(data.get("deadline", "")).strip()[:120]
        if "status" in data:
            if data["status"] not in ("open", "closed"):
                raise ApiError("活动状态不合法", 400, "bad_status")
            status = data["status"]
        conn.execute(
            "UPDATE campaigns SET name = ?, deadline = ?, status = ?, updated_at = ? WHERE id = ?",
            (name, deadline, status, utc_now(), campaign_id),
        )
        conn.commit()
        return ok()

    @app.post("/api/admin/products/bulk")
    @api_guard
    def admin_save_products() -> Any:
        data = request.get_json(silent=True) or {}
        incoming = data.get("products")
        if not isinstance(incoming, list):
            raise ApiError("商品数据格式不正确", 400, "bad_products")
        campaign_id = get_campaign_id()
        conn = get_db()
        seen_names: set[str] = set()
        for index, raw in enumerate(incoming):
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name", "")).strip()
            if not name:
                continue
            name_key = name.casefold()
            if name_key in seen_names:
                raise ApiError(f"商品名称“{name}”重复，请保留一个", 400, "duplicate_product_name")
            seen_names.add(name_key)
            unit = str(raw.get("order_unit", "份") or "份").strip()[:10] or "份"
            price: float | None
            raw_price = raw.get("price")
            if raw_price in (None, ""):
                price = None
            else:
                try:
                    price = float(str(raw_price).replace("元", "").strip())
                except ValueError:
                    raise ApiError(f"商品“{name}”的价格格式不正确", 400, "bad_price")
                if price < 0:
                    raise ApiError(f"商品“{name}”的价格不能小于0", 400, "bad_price")
            spec = str(raw.get("spec", "") or "").strip()[:120]
            raw_aliases = raw.get("aliases", [])
            if isinstance(raw_aliases, str):
                aliases = [x.strip() for x in re.split(r"[,，、;；\n]", raw_aliases) if x.strip()]
            elif isinstance(raw_aliases, list):
                aliases = [str(x).strip() for x in raw_aliases if str(x).strip()]
            else:
                aliases = []
            # 去掉和正式名相同的别名，避免重复。
            aliases = list(dict.fromkeys(alias for alias in aliases if alias != name))[:30]
            product_id = raw.get("id")
            if product_id:
                existing = conn.execute(
                    "SELECT 1 FROM products WHERE id = ? AND campaign_id = ?",
                    (int(product_id), campaign_id),
                ).fetchone()
                if existing is None:
                    raise ApiError("商品不存在或不属于当前活动", 404, "product_not_found")
                conn.execute(
                    """
                    UPDATE products SET name = ?, order_unit = ?, price = ?, spec = ?, aliases = ?, sort_order = ?
                    WHERE id = ? AND campaign_id = ?
                    """,
                    (name, unit, price, spec, json.dumps(aliases, ensure_ascii=False), index, int(product_id), campaign_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO products(campaign_id, name, order_unit, price, spec, aliases, sort_order)
                    VALUES(?, ?, ?, ?, ?, ?, ?)
                    """,
                    (campaign_id, name, unit, price, spec, json.dumps(aliases, ensure_ascii=False), index),
                )
        conn.commit()
        return ok()

    @app.delete("/api/admin/products/<int:product_id>")
    @api_guard
    def admin_delete_product(product_id: int) -> Any:
        conn = get_db()
        product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if product is None:
            raise ApiError("商品不存在", 404, "product_not_found")
        campaign_id = int(product["campaign_id"])
        rows = conn.execute("SELECT parsed_json FROM chains WHERE campaign_id = ?", (campaign_id,)).fetchall()
        used = False
        for row in rows:
            try:
                parsed = json.loads(row["parsed_json"] or "{}")
            except Exception:
                continue
            for line in parsed.get("lines", []):
                if any(item.get("product_id") == product_id for item in line.get("items", [])):
                    used = True
                    break
            if used:
                break
        if used:
            raise ApiError("这个商品已经被接龙使用，不能删除；可以修改商品名称", 409, "product_in_use")
        conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        conn.commit()
        return ok()

    @app.post("/api/admin/chains/supplement")
    @api_guard
    def admin_add_supplement() -> Any:
        conn = get_db()
        campaign_id = get_campaign_id()
        campaign = get_campaign(conn, campaign_id)
        if campaign["status"] != "open":
            raise ApiError("本期接龙已结束，请先重新开放收集后再添加补充订单", 403, "campaign_closed")
        data = request.get_json(silent=True) or {}
        raw_text = data.get("raw_text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ApiError("请填写补充订单内容", 400, "empty_content")
        try:
            branch_id = int(data.get("branch_id"))
        except (TypeError, ValueError):
            raise ApiError("请选择支局", 400, "bad_branch")
        branch = get_branch_by_id(conn, branch_id)
        if branch is None:
            raise ApiError("支局不存在", 404, "branch_not_found")
        label = str(data.get("label") or "")
        force = bool(data.get("force", False))
        chain_id = insert_chain(
            conn,
            campaign_id,
            branch_id,
            label,
            raw_text,
            force=force,
            entry_type="supplement",
        )
        conn.commit()
        row = conn.execute("SELECT * FROM chains WHERE id = ?", (chain_id,)).fetchone()
        serialized = serialize_chain(dict(row))
        serialized["branch_name"] = branch["name"]
        message = (
            "补充订单已保存，但 AI 识别失败，请稍后重试；支局已恢复为未交齐"
            if serialized.get("parse_status") == "error"
            else "补充订单已添加，支局已恢复为未交齐"
        )
        return ok(chain=serialized, message=message)

    @app.post("/api/admin/reparse")
    @api_guard
    def admin_reparse() -> Any:
        conn = get_db()
        campaign_id = get_campaign_id()
        products = get_products(conn, campaign_id)
        rows = conn.execute("SELECT * FROM chains WHERE campaign_id = ?", (campaign_id,)).fetchall()
        failed = 0
        for row in rows:
            parsed = parse_chain_for_storage(
                row["raw_text"],
                products,
                remove_first_line=(str(row["entry_type"] or "normal") != "supplement"),
            )
            if parsed.get("status") == "error":
                failed += 1
            # 重新解析后，之前的“已核对”不再可信，恢复为待核对/自动状态。
            conn.execute(
                """
                UPDATE chains SET parsed_json = ?, parse_status = ?, review_status = 'auto' WHERE id = ?
                """,
                (json.dumps(parsed, ensure_ascii=False), parsed.get("status", "error"), row["id"]),
            )
        conn.commit()
        return ok(count=len(rows), failed=failed)

    @app.patch("/api/admin/chains/<int:chain_id>")
    @api_guard
    def admin_update_chain(chain_id: int) -> Any:
        data = request.get_json(silent=True) or {}
        conn = get_db()
        changed, message = update_chain(
            conn,
            chain_id,
            new_raw_text=data.get("raw_text") if "raw_text" in data else None,
            new_label=data.get("label") if "label" in data else None,
            review_status=data.get("review_status") if "review_status" in data else None,
            included=int(data["included"]) if "included" in data else None,
        )
        conn.commit()
        return ok(changed=changed, message=message)

    @app.patch("/api/admin/chains/<int:chain_id>/lines/<int:line_index>")
    @api_guard
    def admin_update_chain_line(chain_id: int, line_index: int) -> Any:
        data = request.get_json(silent=True) or {}
        raw = data.get("raw")
        if not isinstance(raw, str):
            raise ApiError("请填写订单原文", 400, "empty_line")
        conn = get_db()
        changed, message = update_chain_line(conn, chain_id, line_index, raw)
        conn.commit()
        chain_row = conn.execute("SELECT * FROM chains WHERE id = ?", (chain_id,)).fetchone()
        payload: dict[str, Any] = {"changed": changed, "message": message}
        if chain_row is not None:
            payload["chain"] = serialize_chain(chain_row)
        return ok(**payload)

    @app.delete("/api/admin/chains/<int:chain_id>")
    @api_guard
    def admin_delete_chain(chain_id: int) -> Any:
        conn = get_db()
        row = conn.execute("SELECT * FROM chains WHERE id = ?", (chain_id,)).fetchone()
        if row is None:
            raise ApiError("接龙不存在", 404, "chain_not_found")
        conn.execute("DELETE FROM chains WHERE id = ?", (chain_id,))
        mark_branch_incomplete(conn, int(row["campaign_id"]), int(row["branch_id"]))
        conn.commit()
        return ok()

    @app.get("/export.xlsx")
    def export_xlsx() -> Any:
        conn = get_db()
        state = build_admin_state(conn)
        buffer = build_excel(state)
        safe_name = re.sub(r'[\\/:*?"<>|]+', "_", state["campaign"]["name"]).strip() or "接龙统计"
        filename = f"{safe_name}_{datetime.now().strftime('%Y%m%d')}.xlsx"
        return send_file(
            buffer,
            as_attachment=True,
            download_name=filename,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    # 支局填报 API ---------------------------------------------------------
    @app.get("/api/submit/<token>")
    @api_guard
    def submit_state(token: str) -> Any:
        conn = get_db()
        branch = get_branch_by_token(conn, token)
        if branch is None:
            raise ApiError("填报链接无效", 404, "invalid_token")
        return ok(**{"state": build_submit_state(conn, branch)})

    @app.post("/api/submit/<token>/chains")
    @api_guard
    def submit_chain(token: str) -> Any:
        conn = get_db()
        branch = get_branch_by_token(conn, token)
        if branch is None:
            raise ApiError("填报链接无效", 404, "invalid_token")
        campaign_id = get_campaign_id()
        campaign = get_campaign(conn, campaign_id)
        if campaign["status"] != "open":
            raise ApiError("本期接龙已结束，如需补报请联系管理员", 403, "campaign_closed")
        data = request.get_json(silent=True) or {}
        raw_text = data.get("raw_text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ApiError("请先粘贴接龙内容", 400, "empty_content")
        label = data.get("label", "")
        chain_id = data.get("chain_id")
        if chain_id:
            existing = conn.execute(
                "SELECT * FROM chains WHERE id = ? AND campaign_id = ? AND branch_id = ?",
                (int(chain_id), campaign_id, branch["id"]),
            ).fetchone()
            if existing is None:
                raise ApiError("要更新的接龙不存在", 404, "chain_not_found")
            if str(existing["entry_type"] or "normal") == "supplement":
                raise ApiError("补充订单由管理员添加，支局端不能修改", 403, "supplement_admin_only")
            changed, message = update_chain(
                conn,
                int(chain_id),
                new_raw_text=raw_text,
                new_label=str(label) if "label" in data else None,
            )
            conn.commit()
            chain = conn.execute("SELECT * FROM chains WHERE id = ?", (int(chain_id),)).fetchone()
            # 附加信息：同一内容是否还出现在其他接龙里。
            hashes = Counter(
                row["content_hash"]
                for row in conn.execute(
                    "SELECT content_hash FROM chains WHERE campaign_id = ?", (campaign_id,)
                ).fetchall()
            )
            serialized = serialize_chain(dict(chain), hashes[chain["content_hash"]] > 1)
            if serialized.get("branch_name") is None:
                serialized["branch_name"] = branch["name"]
            return ok(chain=serialized, changed=changed, message=message)

        # 新建接龙。同一支局内完全相同的接龙会要求确认，防止管理员/负责人重复提交。
        force = bool(data.get("force", False))
        new_id = insert_chain(conn, campaign_id, int(branch["id"]), str(label), raw_text, force=force)
        conn.commit()
        chain = conn.execute("SELECT * FROM chains WHERE id = ?", (new_id,)).fetchone()
        hashes = Counter(
            row["content_hash"]
            for row in conn.execute(
                "SELECT content_hash FROM chains WHERE campaign_id = ?", (campaign_id,)
            ).fetchall()
        )
        serialized = serialize_chain(dict(chain), hashes[chain["content_hash"]] > 1)
        serialized["branch_name"] = branch["name"]
        message = (
            "接龙已保存，但 AI 识别失败，请联系管理员重试"
            if serialized.get("parse_status") == "error"
            else "接龙已保存"
        )
        return ok(chain=serialized, changed=True, message=message)

    @app.delete("/api/submit/<token>/chains/<int:chain_id>")
    @api_guard
    def submit_delete_chain(token: str, chain_id: int) -> Any:
        conn = get_db()
        branch = get_branch_by_token(conn, token)
        if branch is None:
            raise ApiError("填报链接无效", 404, "invalid_token")
        campaign_id = get_campaign_id()
        campaign = get_campaign(conn, campaign_id)
        if campaign["status"] != "open":
            raise ApiError("本期接龙已结束，如需修改请联系管理员", 403, "campaign_closed")
        row = conn.execute(
            "SELECT * FROM chains WHERE id = ? AND campaign_id = ? AND branch_id = ?",
            (chain_id, campaign_id, branch["id"]),
        ).fetchone()
        if row is None:
            raise ApiError("接龙不存在", 404, "chain_not_found")
        if str(row["entry_type"] or "normal") == "supplement":
            raise ApiError("补充订单由管理员添加，支局端不能删除", 403, "supplement_admin_only")
        conn.execute("DELETE FROM chains WHERE id = ?", (chain_id,))
        mark_branch_incomplete(conn, campaign_id, int(branch["id"]))
        conn.commit()
        return ok()

    @app.post("/api/submit/<token>/complete")
    @api_guard
    def submit_complete(token: str) -> Any:
        conn = get_db()
        branch = get_branch_by_token(conn, token)
        if branch is None:
            raise ApiError("填报链接无效", 404, "invalid_token")
        campaign_id = get_campaign_id()
        campaign = get_campaign(conn, campaign_id)
        if campaign["status"] != "open":
            raise ApiError("本期接龙已结束", 403, "campaign_closed")
        data = request.get_json(silent=True) or {}
        complete = bool(data.get("complete", True))
        if complete:
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM chains WHERE campaign_id = ? AND branch_id = ?",
                (campaign_id, branch["id"]),
            ).fetchone()["c"]
            if int(count) == 0:
                raise ApiError("请先提交至少一条接龙，再点击已交齐", 400, "no_chains")
        set_branch_complete(conn, campaign_id, int(branch["id"]), complete)
        conn.commit()
        return ok(is_complete=complete)

    @app.after_request
    def add_security_headers(response: Any) -> Any:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if request.path.startswith("/api/") or request.path in ("/", "/admin", "/export.xlsx"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # 错误处理 -------------------------------------------------------------
    @app.errorhandler(413)
    def too_large(error: Any) -> Any:
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "内容过大，请只粘贴接龙订单部分"}), 413
        return "内容过大", 413

    @app.errorhandler(404)
    def not_found(error: Any) -> Any:
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "接口不存在"}), 404
        return render_template(
            "message.html",
            title="页面不存在",
            message="你访问的页面不存在，请回到管理首页。",
        ), 404

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port, debug=bool(os.environ.get("FLASK_DEBUG")), threaded=True)
