"""Table image + notify helpers."""

import pytest

from src import notify, table_image


def test_render_table_png_smoke():
    png = table_image.render_table_png(
        {
            "title": "个股",
            "columns": [
                {"name": "name", "display_name": "名称"},
                {"name": "code", "display_name": "代码"},
                {"name": "d1", "display_name": "1日"},
            ],
            "rows": [
                {"name": "**招商银行**", "code": "600036", "d1": "-0.68%"},
                {"name": "**长电科技**", "code": "600584", "d1": "+1.20%"},
            ],
        }
    )
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png) > 500


def test_render_sparkline_table_png():
    png = table_image.render_table_png(
        {
            "title": "走势",
            "columns": [
                {"name": "name", "display_name": "名称", "width": "120px"},
                {
                    "name": "spark",
                    "display_name": "近一年走势",
                    "width": "240px",
                    "data_type": "sparkline",
                },
            ],
            "rows": [
                {
                    "name": "**黄金**",
                    "spark": {
                        "values": [100, 130, 160, 150, 120, 125, 138],
                        "years": [2025, 2025, 2025, 2025, 2026, 2026, 2026],
                    },
                }
            ],
        }
    )
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png) > 1000


def test_mobile_stack_table():
    text = notify._mobile_stack_table(
        {
            "title": "科技ETF",
            "columns": [
                {"name": "name", "display_name": "名称"},
                {"name": "code", "display_name": "代码"},
                {"name": "d1", "display_name": "1日"},
            ],
            "rows": [{"name": "**芯片**", "code": "512480", "d1": "-1.2%"}],
        }
    )
    assert "**科技ETF**" in text
    assert "**芯片**" in text
    assert "`512480`" in text
    assert "1日 -1.2%" in text


def test_mobile_stack_hides_raw_sparkline_data():
    text = notify._mobile_stack_table(
        {
            "columns": [
                {"name": "name", "display_name": "名称"},
                {"name": "spark", "display_name": "走势", "data_type": "sparkline"},
            ],
            "rows": [{"name": "**黄金**", "spark": {"values": [1, 2, 3]}}],
        }
    )
    assert "走势 见图片" in text
    assert "[1, 2, 3]" not in text


def test_send_alert_requires_feishu(monkeypatch):
    monkeypatch.delenv("FEISHU_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("WECOM_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("DINGTALK_WEBHOOK_URL", raising=False)
    try:
        notify.send_alert("x")
        assert False, "should raise"
    except ValueError as e:
        assert "FEISHU_WEBHOOK_URL" in str(e)


def test_send_alert_prefers_feishu(monkeypatch):
    called = {}

    def fake_feishu(
        text="",
        title="买入提醒 · MA30",
        webhook_url=None,
        tables=None,
        markdown=None,
        image_keys=None,
        prefer_images=True,
        footer_markdown=None,
        chart_png=None,
        chart_after_tables=False,
    ):
        called["feishu"] = {
            "text": text,
            "title": title,
            "tables": tables,
            "markdown": markdown,
            "image_keys": image_keys,
        }

    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://example.com/hook")
    monkeypatch.setenv("WECOM_WEBHOOK_URL", "https://example.com/wecom")
    monkeypatch.setattr(notify, "send_feishu", fake_feishu)
    channel = notify.send_alert("hello", title="t")
    assert channel == "feishu"
    assert called["feishu"]["title"] == "t"
    assert called["feishu"]["text"] == "hello"


def test_normalize_width_enforces_min_80px():
    assert notify._normalize_width("70px") == "80px"
    assert notify._normalize_width("120px") == "120px"
    assert notify._normalize_width("auto") == "auto"


def _weekly_tables():
    return [
        {
            "title": "市场" + str(i),
            "columns": [{"name": key} for key in ("name", "price", "recent", "flow")],
            "rows": [
                {"name": f"标的{i}_{j}", "price": "2.820", "recent": "周 -1.5%", "flow": "资金" * 200}
                for j in range(5)
            ],
        }
        for i in range(5)
    ]


def test_news_after_table_images(monkeypatch):
    captured = []
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://example.invalid")
    monkeypatch.setattr(notify, "_post_json", lambda url, payload: captured.append(payload))
    monkeypatch.setattr(notify, "_try_upload_table_images", lambda t: [f"key{i}" for i in range(len(t))])
    notify.send_alert(markdown="摘要", tables=_weekly_tables(), footer_markdown="新要闻")
    assert len(captured) == 1
    elements = captured[0]["card"]["body"]["elements"]
    assert [e["tag"] for e in elements] == ["markdown"] + ["img"] * 5 + ["markdown"] * 2
    assert elements[-2]["content"] == "新要闻"


def test_image_and_legacy_fallback_uses_utf8_size_and_keeps_all_rows(monkeypatch):
    captured = []

    def post(url, payload):
        captured.append(payload)
        if len(captured) <= 2:
            raise RuntimeError("reject")

    monkeypatch.setattr(notify, "_post_json", post)
    monkeypatch.setattr(notify, "_try_upload_table_images", lambda t: [])
    notify.send_feishu(
        webhook_url="https://example.invalid", markdown="摘要", tables=_weekly_tables(),
        footer_markdown="新要闻"
    )
    assert len(captured) == 3
    for payload in captured:
        wire = notify._json_bytes(payload)
        assert len(wire) <= 20_000
        text = wire.decode()
        assert all(f"标的{i}_{j}" in text for i in range(5) for j in range(5))
        assert text.index("摘要") < text.index("标的4_4") < text.index("新要闻")


def test_rejected_image_card_falls_back_to_actual_rows(monkeypatch):
    captured = []

    def post(url, payload):
        captured.append(payload)
        if len(captured) == 1:
            raise RuntimeError("reject")

    monkeypatch.setattr(notify, "_post_json", post)
    notify.send_feishu(
        webhook_url="https://example.invalid", image_keys=["key"] * 5, tables=_weekly_tables()
    )
    assert len(captured) == 2
    assert "标的4_4" in notify._json_bytes(captured[1]).decode()


def test_timeout_does_not_duplicate_possible_delivery(monkeypatch):
    calls = []

    def post(url, payload):
        calls.append(payload)
        raise notify.requests.ReadTimeout()

    monkeypatch.setattr(notify, "_post_json", post)
    with pytest.raises(notify.requests.ReadTimeout):
        notify.send_feishu(webhook_url="https://example.invalid", markdown="摘要")
    assert len(calls) == 1


def _mock_chart_sender(monkeypatch):
    from unittest.mock import Mock
    from src import feishu_media

    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://example.invalid")
    upload = Mock(return_value="chart-key")
    post = Mock()
    monkeypatch.setattr(feishu_media, "feishu_app_configured", lambda: True)
    monkeypatch.setattr(feishu_media, "upload_image_png", upload)
    monkeypatch.setattr(notify, "_post_json", post)
    return upload, post


def test_chart_between_body_and_existing_images_preserves_news(monkeypatch):
    upload, post = _mock_chart_sender(monkeypatch)
    keys = [f"table-{i}" for i in range(5)]
    notify.send_alert(
        markdown="美股日报", chart_png=b"png", image_keys=keys,
        tables=_weekly_tables(), footer_markdown="要闻",
    )
    upload.assert_called_once_with(b"png")
    post.assert_called_once()
    elements = post.call_args.args[1]["card"]["body"]["elements"]
    assert elements[0]["content"] == "美股日报"
    assert elements[1]["alt"]["content"] == "纳指100与250日年线、VIX 和 VXN 走势" and elements[1]["preview"]
    assert [e["img_key"] for e in elements if e["tag"] == "img"] == ["chart-key", *keys]
    assert elements[-2]["content"] == "要闻"


def test_chart_precedes_compact_text_tables_and_is_uploaded_once(monkeypatch):
    upload, post = _mock_chart_sender(monkeypatch)
    monkeypatch.setattr(notify, "_try_upload_table_images", lambda t: [])
    notify.send_alert(markdown="日报", chart_png=b"png", tables=_weekly_tables(), footer_markdown="要闻")
    upload.assert_called_once_with(b"png")
    elements = post.call_args.args[1]["card"]["body"]["elements"]
    assert elements[0]["content"] == "日报" and elements[1]["img_key"] == "chart-key"
    assert "标的0_0" in elements[2]["content"] and "标的4_4" in elements[-3]["content"]
    assert elements[-2]["content"] == "要闻"


def test_standalone_chart_in_alert_and_no_retry_on_post_timeout(monkeypatch):
    upload, post = _mock_chart_sender(monkeypatch)
    post.side_effect = notify.requests.ReadTimeout()
    with pytest.raises(notify.requests.ReadTimeout):
        notify.send_alert("纳指提醒", chart_png=b"png", prefer_images=False)
    upload.assert_called_once_with(b"png")
    post.assert_called_once()
    elements = post.call_args.args[1]["card"]["body"]["elements"]
    assert elements[0]["content"] == "纳指提醒"
    assert elements[1]["img_key"] == "chart-key"


def test_chart_upload_failure_keeps_table_and_body_without_logging_details(monkeypatch, caplog):
    upload, post = _mock_chart_sender(monkeypatch)
    upload.side_effect = RuntimeError("sensitive response")
    notify.send_alert("日报", image_keys=["table"], tables=_weekly_tables()[:1], chart_png=b"png")
    upload.assert_called_once_with(b"png")
    post.assert_called_once()
    elements = post.call_args.args[1]["card"]["body"]["elements"]
    assert elements[0]["content"] == "日报"
    assert [e["img_key"] for e in elements if e["tag"] == "img"] == ["table"]
    assert "RuntimeError" in caplog.text and "sensitive response" not in caplog.text


@pytest.mark.parametrize("after_tables", [False, True])
def test_chart_rejection_falls_back_to_complete_v1_and_text_without_reupload(monkeypatch, after_tables):
    upload, post = _mock_chart_sender(monkeypatch)
    post.side_effect = [RuntimeError("reject"), RuntimeError("reject"), None]
    notify.send_alert("日报", chart_png=b"png", tables=_weekly_tables()[:1],
                      image_keys=["table"], footer_markdown="要闻", chart_after_tables=after_tables)
    upload.assert_called_once_with(b"png")
    assert post.call_count == 3
    for call in post.call_args_list[1:]:
        wire = notify._json_bytes(call.args[1]).decode()
        assert "chart-key" not in wire
        assert wire.index("日报") < wire.index("标的0_4") < wire.index("要闻")


def test_chart_upload_skipped_for_empty_image_unconfigured_app_and_other_channels(monkeypatch):
    from src import feishu_media

    upload, post = _mock_chart_sender(monkeypatch)
    notify.send_alert("无图", chart_png=b"")
    monkeypatch.setattr(feishu_media, "feishu_app_configured", lambda: False)
    notify.send_alert("无应用", chart_png=b"png")
    monkeypatch.setattr(feishu_media, "feishu_app_configured", lambda: True)
    monkeypatch.delenv("FEISHU_WEBHOOK_URL")
    monkeypatch.setenv("WECOM_WEBHOOK_URL", "https://example.invalid")
    assert notify.send_alert("其他渠道", chart_png=b"png") == "wecom"
    upload.assert_not_called()
    assert post.call_count == 3


@pytest.mark.parametrize("image_tables", [True, False])
def test_morning_chart_after_all_tables_and_before_news(monkeypatch, image_tables):
    upload, post = _mock_chart_sender(monkeypatch)
    keys = [f"table-{i}" for i in range(5)] if image_tables else []
    monkeypatch.setattr(notify, "_try_upload_table_images", lambda tables: keys)
    body = "纳指100\n波动率\n场内溢价"
    notify.send_alert(
        markdown=body, tables=_weekly_tables(), chart_png=b"png",
        chart_after_tables=True, footer_markdown="要闻",
    )
    upload.assert_called_once_with(b"png")
    post.assert_called_once()
    elements = post.call_args.args[1]["card"]["body"]["elements"]
    assert elements[0] == {"tag": "markdown", "content": body}
    if image_tables:
        assert [e["img_key"] for e in elements[1:-3]] == keys
    else:
        assert len(elements[1:-3]) == 5
        assert all(f"标的{i}_4" in e["content"] for i, e in enumerate(elements[1:-3]))
    assert elements[-3]["img_key"] == "chart-key" and elements[-3]["preview"]
    assert elements[-2]["content"] == "要闻"
    assert notify._DISCLAIMER in elements[-1]["content"]


def test_chart_position_does_not_change_cards_without_a_chart(monkeypatch):
    upload, post = _mock_chart_sender(monkeypatch)
    for after_tables in (False, True):
        notify.send_feishu(
            markdown="摘要", image_keys=["table"], tables=_weekly_tables()[:1],
            chart_after_tables=after_tables,
        )
    upload.assert_not_called()
    assert post.call_args_list[0] == post.call_args_list[1]


def _mock_webhook(monkeypatch, *responses):
    from unittest.mock import Mock

    def reply(data):
        if isinstance(data, Exception):
            return data
        resp = Mock(status_code=429 if data == 429 else 200, content=b"json")
        resp.json.return_value = data
        return resp

    post = Mock(side_effect=[reply(data) for data in responses])
    sleep = Mock()
    monkeypatch.setattr(notify.requests, "post", post)
    monkeypatch.setattr(notify.time, "sleep", sleep)
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://example.invalid")
    return post, sleep


@pytest.mark.parametrize("limited", [{"code": 11232}, {"StatusCode": "11232"}, 429])
def test_feishu_rate_limit_reuses_all_three_images(monkeypatch, limited):
    import json
    from unittest.mock import Mock
    from src import feishu_media

    post, sleep = _mock_webhook(monkeypatch, limited, {"code": 0})
    upload = Mock(return_value="us")
    pages = Mock(return_value=["etf1", "etf2"])
    monkeypatch.setattr(feishu_media, "feishu_app_configured", lambda: True)
    monkeypatch.setattr(feishu_media, "upload_image_png", upload)
    monkeypatch.setattr(notify, "_try_upload_table_images", pages)
    tables = _weekly_tables()[:2]
    notify.send_feishu(title="纳指日报", markdown="美东收盘", chart_png=b"png", tables=tables)
    upload.assert_called_once_with(b"png")
    pages.assert_called_once_with(tables)
    sleep.assert_called_once_with(2)
    first, second = post.call_args_list
    assert first == second
    elements = json.loads(second.kwargs["data"])["card"]["body"]["elements"]
    assert [e["img_key"] for e in elements if e["tag"] == "img"] == ["us", "etf1", "etf2"]


def test_feishu_repeated_limits_eventually_keep_text(monkeypatch):
    import json
    from unittest.mock import call

    post, sleep = _mock_webhook(monkeypatch, *([{"code": 11232}] * 4), {"code": 0})
    notify.send_feishu(markdown="美东收盘", image_keys=["chart"])
    assert sleep.call_args_list == [call(2), call(5), call(10)]
    assert post.call_args_list[:4] == [post.call_args_list[0]] * 4
    assert post.call_count == 5
    assert json.loads(post.call_args.kwargs["data"])["card"]["elements"][0]["text"]["content"] == "美东收盘"


def test_feishu_timeout_after_limit_stops_retries(monkeypatch):
    post, sleep = _mock_webhook(monkeypatch, {"code": 11232}, notify.requests.Timeout())
    with pytest.raises(notify.requests.Timeout):
        notify.send_feishu(markdown="美东收盘", image_keys=["chart"])
    sleep.assert_called_once_with(2)
    assert post.call_count == 2
