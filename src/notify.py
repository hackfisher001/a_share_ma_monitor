"""Webhook notifiers — Feishu first (default), then WeCom / DingTalk."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

import requests

from src.premium_rank import RANK_NOTE

log = logging.getLogger(__name__)

TableColumn = dict[str, str]  # keys: name, display_name; optional data_type/width
TableSpec = dict[str, Any]  # keys: columns, rows; optional title, page_size

_DISCLAIMER = "仅供个人提醒，不构成投资建议"
_WIDTH_PX_RE = re.compile(r"^(\d+)px$")


# Custom bots cap the entire HTTP request body at 20 KB.
_FEISHU_LIMIT = 20_000


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


class _WebhookRateLimited(RuntimeError):
    """The server explicitly refused delivery due to a rate limit."""


def _post_json(url: str, payload: dict, timeout: float = 15.0) -> None:
    resp = requests.post(
        url, data=_json_bytes(payload), headers={"Content-Type": "application/json"}, timeout=timeout
    )
    if resp.status_code == 429:
        raise _WebhookRateLimited("HTTP 429")
    resp.raise_for_status()
    data = resp.json() if resp.content else {}
    # WeCom/DingTalk: errcode; Feishu custom bot: StatusCode / code
    if not isinstance(data, dict) or not any(k in data for k in ("errcode", "StatusCode", "code")):
        raise ValueError("Webhook 未返回发送结果")
    if any(str(data.get(k)) == "11232" for k in ("code", "StatusCode")):
        raise _WebhookRateLimited("飞书限流 11232")
    if any(data[k] not in (0, "0") for k in ("errcode", "StatusCode", "code") if k in data):
        raise RuntimeError(f"Webhook 返回错误: {data}")


def _post_feishu_card(url: str, payload: dict) -> None:
    # Retry the same card with its existing image keys. Never replay a timeout.
    for delay in (2, 5, 10):
        try:
            _post_json(url, payload)
            return
        except _WebhookRateLimited as exc:
            log.warning("飞书卡片被限流 (%s)，%d 秒后重试原卡片", exc, delay)
            time.sleep(delay)
    _post_json(url, payload)


def _header_template(title: str) -> str:
    if "日报" in title or "板块" in title:
        return "blue"
    if "超过" in title or "30%" in title or "40%" in title or "50%" in title:
        return "red"
    if "回撤" in title:
        return "yellow"
    return "orange"


def _normalize_width(width: str | None) -> str:
    """Feishu table column width must be auto, %, or [80px, 600px]."""
    if not width or width == "auto":
        return "auto"
    if width.endswith("%"):
        return width
    m = _WIDTH_PX_RE.match(width)
    if not m:
        return "auto"
    px = max(80, min(600, int(m.group(1))))
    return f"{px}px"


def _table_element(spec: TableSpec) -> dict[str, Any]:
    columns = []
    for col in spec["columns"]:
        data_type = col.get("data_type") or (
            "lark_md" if col["name"] == "name" else "text"
        )
        columns.append(
            {
                "name": col["name"],
                "display_name": col.get("display_name") or col["name"],
                "data_type": data_type,
                "width": _normalize_width(col.get("width")),
                "horizontal_align": col.get("align")
                or ("left" if col["name"] in {"name", "code"} else "right"),
            }
        )
    return {
        "tag": "table",
        "page_size": int(spec.get("page_size") or min(10, max(1, len(spec.get("rows") or [])))),
        "row_height": "low",
        "freeze_first_column": True,
        "header_style": {
            "text_align": "left",
            "text_size": "normal",
            "background_style": "grey",
            "text_color": "default",
            "bold": True,
            "lines": 1,
        },
        "columns": columns,
        "rows": list(spec.get("rows") or []),
    }


def _strip_md(text: str) -> str:
    t = str(text or "")
    if t.startswith("**") and t.endswith("**") and len(t) > 4:
        return t[2:-2]
    return t.replace("\n", " ").strip()


def _mobile_stack_table(spec: TableSpec) -> str:
    """Phone-friendly vertical blocks when image upload is unavailable."""
    cols = spec["columns"]
    keys = [c["name"] for c in cols]
    with_ranks = spec.get("kind") == "nasdaq_morning" and "rank20" in keys
    labels = {c["name"]: (c.get("display_name") or c["name"]) for c in cols}
    lines: list[str] = []
    if spec.get("title"):
        lines.append(f"**{spec['title']}**")
    curves = spec.get("curves") or []
    for i, row in enumerate(spec.get("rows") or []):
        name = _strip_md(str(row.get("name", "")))
        code = _strip_md(str(row.get("code", "")))
        head = f"**{name}**" if name else "**—"
        if code:
            head += f" `{code}`"
        lines.append(head)
        parts: list[str] = []
        for k in keys:
            if k in {"name", "code"}:
                continue
            raw = row.get(k, "—")
            if isinstance(raw, dict) and "values" in raw:
                val = "见图片"
            else:
                val = _strip_md(str(raw))
            parts.append(f"{labels[k]} {val}")
        if parts:
            # Two short lines keep phones readable.
            mid = len(parts) - 2 if with_ranks and len(parts) >= 3 else (len(parts) + 1) // 2
            lines.append(" · ".join(parts[:mid]))
            if parts[mid:]:
                lines.append((" ｜ " if with_ranks else " · ").join(parts[mid:]))
        if with_ranks and i < len(curves):
            from src.premium_curve import curve_summary

            lines.append(curve_summary(curves[i]))
        lines.append("")
    if with_ranks:
        lines.append(RANK_NOTE)
    return "\n".join(lines).rstrip()


def _markdown_fallback_table(spec: TableSpec) -> str:
    return _mobile_stack_table(spec)


def _img_element(img_key: str, alt: str = "行情表") -> dict[str, Any]:
    return {
        "tag": "img",
        "img_key": img_key,
        "alt": {"tag": "plain_text", "content": alt[:100]},
        "mode": "fit_horizontal",
        "preview": True,
        "transparent": False,
        "corner_radius": "4px",
    }


def _try_upload_table_images(tables: list[TableSpec]) -> list[str]:
    from src.feishu_media import feishu_app_configured, upload_png_list
    from src.table_image import render_tables_png

    if not tables or not feishu_app_configured():
        return []
    try:
        pngs = render_tables_png(tables)
        keys = upload_png_list(pngs)
        log.info("已上传 %d 张行情表图片到飞书", len(keys))
        return keys
    except Exception as exc:
        log.warning("行情表转图片失败，改用手机竖排文本: %s", exc)
        return []


def send_feishu(
    text: str = "",
    *,
    title: str = "买入提醒 · MA30",
    webhook_url: str | None = None,
    tables: list[TableSpec] | None = None,
    markdown: str | None = None,
    image_keys: list[str] | None = None,
    prefer_images: bool = True,
    footer_markdown: str | None = None,
    chart_png: bytes | None = None,
    chart_after_tables: bool = False,
) -> None:
    """
    Send Feishu interactive card.

    Preferred path for reports: render tables → upload PNG → img in Card 2.0
    (needs FEISHU_APP_ID/SECRET). Falls back to mobile stacked markdown.
    """
    url = webhook_url or os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    if not url:
        raise ValueError("未配置 FEISHU_WEBHOOK_URL")

    header = {
        "title": {"tag": "plain_text", "content": title[:50]},
        "template": _header_template(title),
    }
    body_md = (markdown if markdown is not None else text) or ""
    tables = tables or []
    keys = list(image_keys or [])
    if prefer_images and not keys and tables:
        keys = _try_upload_table_images(tables)
    if tables and len(keys) != len(tables):
        keys = []

    # An explicitly supplied chart is independent of the table image keys.
    # Upload once, outside the card size check and compatibility fallbacks.
    chart_key = None
    if chart_png:
        try:
            from src.feishu_media import feishu_app_configured, upload_image_png

            if feishu_app_configured():
                chart_key = upload_image_png(chart_png)
        except Exception as exc:
            log.warning("纳指100走势图上传失败 (%s)", type(exc).__name__)

    # Legacy cards and text always need the actual rows, even if images were
    # uploaded successfully. Only reduce columns when the whole card is too big.
    def build_card(style: str, compact: bool) -> dict:
        blocks = [body_md] if body_md.strip() else []
        if style != "v2" or not keys:
            for spec in tables:
                columns = [
                    c for c in spec["columns"]
                    if c.get("data_type") != "sparkline" and (
                        not compact or spec.get("kind") == "nasdaq_morning"
                        or c["name"] in {"name", "code", "price", "recent"}
                    )
                ]
                blocks.append(_mobile_stack_table({**spec, "columns": columns}))
        if style == "v2":
            elements = [{"tag": "markdown", "content": block} for block in blocks]
            for i, key in enumerate(keys):
                alt = str(tables[i].get("title") or "行情表") if tables else "近一年走势"
                elements.append(_img_element(key, alt=alt))
            if chart_key:
                chart = _img_element(chart_key, alt="纳指100与250日年线、VIX 和 VXN 走势")
                if chart_after_tables:
                    elements.append(chart)
                else:
                    elements.insert(1 if body_md.strip() else 0, chart)
            if footer_markdown:
                elements.append({"tag": "markdown", "content": footer_markdown})
            elements.append({"tag": "markdown", "content": f"<font color='grey'>{_DISCLAIMER}</font>"})
            return {
                "msg_type": "interactive",
                "card": {"schema": "2.0", "header": header, "body": {"elements": elements}},
            }
        if footer_markdown:
            blocks.append(footer_markdown)
        blocks.append(_DISCLAIMER)
        if style == "v1":
            return {
                "msg_type": "interactive",
                "card": {
                    "header": header,
                    "elements": [
                        {"tag": "div", "text": {"tag": "lark_md", "content": block}}
                        for block in blocks
                    ],
                },
            }
        return {"msg_type": "text", "content": {"text": "\n\n".join([title, *blocks])}}

    for style in ("v2", "v1", "text"):
        payload = build_card(style, compact=False)
        if len(_json_bytes(payload)) > _FEISHU_LIMIT:
            payload = build_card(style, compact=True)
        if len(_json_bytes(payload)) > _FEISHU_LIMIT:
            if style == "text":
                raise ValueError("飞书消息精简后仍超过 20 KB，未发送截断内容")
            continue
        try:
            if style == "v2":
                _post_feishu_card(url, payload)
            else:
                _post_json(url, payload)
            return
        except RuntimeError as exc:
            # An explicit rejection is safe to retry. A timeout after delivery
            # has unknown status and must not create a second copy of the card.
            if style == "text":
                raise
            log.warning("飞书 %s 卡片被拒，尝试兼容格式: %s", style, exc)


def send_wecom(text: str, webhook_url: str | None = None) -> None:
    url = webhook_url or os.getenv("WECOM_WEBHOOK_URL", "").strip()
    if not url:
        raise ValueError("未配置 WECOM_WEBHOOK_URL")
    _post_json(
        url,
        {"msgtype": "text", "text": {"content": text}},
    )


def send_dingtalk(text: str, webhook_url: str | None = None) -> None:
    url = webhook_url or os.getenv("DINGTALK_WEBHOOK_URL", "").strip()
    if not url:
        raise ValueError("未配置 DINGTALK_WEBHOOK_URL")
    _post_json(
        url,
        {"msgtype": "text", "text": {"content": text}},
    )


def send_alert(
    text: str = "",
    *,
    title: str = "走势提示 · MA30",
    tables: list[TableSpec] | None = None,
    markdown: str | None = None,
    image_keys: list[str] | None = None,
    prefer_images: bool = True,
    footer_markdown: str | None = None,
    chart_png: bytes | None = None,
    chart_after_tables: bool = False,
) -> str:
    """
    Send via first configured channel.
    Priority: Feishu > WeCom > DingTalk.
    Returns channel name used.
    """
    if os.getenv("FEISHU_WEBHOOK_URL", "").strip():
        send_feishu(
            text,
            title=title,
            tables=tables,
            markdown=markdown,
            image_keys=image_keys,
            prefer_images=prefer_images,
            footer_markdown=footer_markdown,
            chart_png=chart_png,
            chart_after_tables=chart_after_tables,
        )
        return "feishu"
    flat = markdown or text
    if tables:
        flat = (flat + "\n\n" if flat else "") + "\n\n".join(
            _mobile_stack_table(t) for t in tables
        )
    if footer_markdown:
        flat += "\n\n" + footer_markdown
    if os.getenv("WECOM_WEBHOOK_URL", "").strip():
        send_wecom(flat)
        return "wecom"
    if os.getenv("DINGTALK_WEBHOOK_URL", "").strip():
        send_dingtalk(flat)
        return "dingtalk"
    raise ValueError(
        "未配置 FEISHU_WEBHOOK_URL。请复制飞书群机器人 Webhook 到 .env"
    )


def send_test_ping() -> str:
    """Send a one-off connectivity / style check."""
    return send_alert(
        markdown=(
            "**连通测试成功**\n"
            "若已配置 `FEISHU_APP_ID/SECRET`，下方应为 **图片表格**；"
            "否则为手机竖排文本。"
        ),
        title="连通测试",
        tables=[
            {
                "title": "样式预览",
                "columns": [
                    {"name": "name", "display_name": "名称", "width": "110px"},
                    {"name": "code", "display_name": "代码", "width": "80px"},
                    {"name": "d1", "display_name": "1日", "width": "80px"},
                    {"name": "dd", "display_name": "一年回撤", "width": "90px"},
                ],
                "rows": [
                    {"name": "**招商银行**", "code": "600036", "d1": "-0.68%", "dd": "-11.02%"},
                    {"name": "**长电科技**", "code": "600584", "d1": "-1.23%", "dd": "-8.50%"},
                ],
            }
        ],
    )
