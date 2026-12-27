"""Offline checks for phone-size ETF morning tables."""
from datetime import date, timedelta
from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from src import premium_curve, premium_plot
from src.table_image import render_table_png, render_tables_png


def _spec():
    return {
        "kind": "nasdaq_morning",
        "title": "12/28 场内 ETF · 参考溢价",
        "columns": [
            {"name": "name", "display_name": "基金 · 北京时间"},
            {"name": "premium", "display_name": "参考溢价"},
            {"name": "rank20", "display_name": "近20日溢价"},
            {"name": "rank40", "display_name": "近40日溢价"},
        ],
        "rows": [
            {"name": "纳指科技ETF\n159509 · 11:00", "premium": "+40.56%",
             "rank20": "第85分位 · 偏高", "rank40": "第37.5分位 · 适中"},
            {"name": "纳指ETF广发\n159941 · 11:00", "premium": "+20.01%",
             "rank20": "第0分位 · 偏低", "rank40": "第100分位 · 偏高"},
        ],
    }


@pytest.fixture
def labels(monkeypatch):
    """Record the actual bounds and colors passed to Pillow, independent of font."""
    drawn = []
    original = ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        box = draw.textbbox(xy, text, font=kwargs["font"], stroke_width=kwargs["stroke_width"])
        drawn.append((text, box, kwargs["fill"]))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    return drawn


def _assert_no_overlap(labels, scale, height):
    for i, (_, (left, top, right, bottom), _) in enumerate(labels):
        assert 0 < left < right < 1080 * scale and 0 < top < bottom < height * scale
        for _, (x1, y1, x2, y2), _ in labels[:i]:
            assert x2 <= left or right <= x1 or y2 <= top or bottom <= y1


@pytest.mark.parametrize("scale", [1, 2])
def test_mobile_table_width_full_labels_and_no_overlap(labels, scale):
    spec = _spec()
    png = render_table_png(spec, scale=scale)
    with Image.open(BytesIO(png)) as image:
        assert image.format == "PNG" and image.size == (1080, 684)
        height = image.height
        image.verify()
    expected = [spec["title"], "北京时间", "20日", "40日", "20日", "40日",
                "分位按各自过去 20 / 40 个交易日的收盘参考溢价计算"]
    expected += [line for row in spec["rows"] for value in row.values() for line in value.splitlines()]
    assert sorted(text for text, _, _ in labels) == sorted(expected)
    _assert_no_overlap(labels, scale, height)
    boxes = {text: box for text, box, _ in labels}
    for row in spec["rows"]:
        name, detail = row["name"].splitlines()
        premium = boxes[row["premium"]]
        assert boxes[name][2] < premium[0] and boxes[detail][2] < premium[0]
        assert boxes[name][1] < premium[1] < premium[3] < boxes[detail][3]
    assert boxes["+40.56%"][2] == boxes["+20.01%"][2]


@pytest.mark.parametrize("scale", [1, 2])
def test_premium_rank_pairs_follow_their_own_fund_and_keep_decimal_places(labels, scale):
    spec = _spec()
    with Image.open(BytesIO(render_table_png(spec, scale=scale))) as image:
        assert image.format == "PNG" and image.width == 1080
        _assert_no_overlap(labels, scale, image.height)
        image.verify()
    texts = [text for text, _, _ in labels]
    assert texts.count("20日") == texts.count("40日") == 2
    assert "各自" in texts[-1] and "交易日" in texts[-1] and "收盘参考溢价" in texts[-1]
    boxes = {text: box for text, box, _ in labels}
    for i, row in enumerate(spec["rows"]):
        left, right = boxes[row["rank20"]], boxes[row["rank40"]]
        assert left[2] < 540 * scale < right[0]
        assert abs((left[1] + left[3]) - (right[1] + right[3])) <= 2
        next_label = texts[-1] if i else "纳指ETF广发"
        assert boxes[row["premium"]][3] < left[1] < left[3] < boxes[next_label][1]
    colors = {text: color for text, _, color in labels}
    assert colors["第85分位 · 偏高"] == colors["第100分位 · 偏高"] == "#CE304C"
    assert colors["第37.5分位 · 适中"] == "#1D57C8"
    assert colors["第0分位 · 偏低"] == "#007B75"


def test_missing_rank_and_partial_history_are_neutral_and_not_replaced_by_zero(labels):
    spec = _spec()
    spec["rows"][0].update(rank20="样本不足 8/20", rank40="样本不足 8/40")
    spec["rows"][1].update(rank20="待更新", rank40="待更新")
    render_table_png(spec)
    missing = [(t, color) for t, _, color in labels if t.startswith(("样本不足", "待更新"))]
    assert sorted(t for t, _ in missing) == sorted(["样本不足 8/20", "样本不足 8/40", "待更新", "待更新"])
    assert all(color == "#50647C" for _, color in missing)
    assert not any(text.startswith("第") for text, _, _ in labels)


def test_missing_premium_is_neutral_and_extra_price_data_is_ignored(labels):
    spec = _spec()
    spec["rows"][0].update(name="纳指科技ETF\n159509", premium="待更新", rank20="待更新", rank40="待更新")
    spec["rows"][1].update(price="1.676\n+0.21%", premium="-0.05%\n收窄 1.15 个百分点")
    assert render_tables_png([spec])[0].startswith(b"\x89PNG")
    texts = [text for text, _, _ in labels]
    assert texts.count("待更新") == 3 and "159509" in texts and "-0.05%" in texts
    assert all(color == "#50647C" for text, _, color in labels if text == "待更新")
    assert not any(t in "".join(texts) for t in ("1.676", "+0.21%", "现价", "涨跌", "收窄", "个百分点"))


def test_generic_table_does_not_require_morning_columns():
    spec = {"columns": [{"name": "name"}], "rows": [{"name": "普通表格"}]}
    assert render_table_png(spec).startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        render_table_png({**spec, "kind": "nasdaq_morning"})


def _curve(basis="公布净值"):
    end = date(2026, 12, 24)
    days = [end - timedelta(days=n) for n in range(180, -1, -1)]
    return {
        "dates": [d.isoformat() for d in days if d.weekday() < 5][-120:],
        "values": [16.57 + i * 0.2 for i in range(120)],
        "ma20": [37.98] * 120,
        "ma60": [38.18] * 120,
        "ma250": [None] * 72 + [23.58] * 48,
        "basis": basis,
    }


@pytest.mark.parametrize("scale", [1, 2])
def test_close_plot_separates_live_quote_and_dated_history(labels, scale):
    spec = _spec()
    first, second = _curve(), _curve("参考净值")
    second.update(values=[-1.00] * 120, ma20=[-1.00] * 120, ma60=[-1.25] * 120, ma250=[2.23] * 120)
    spec.update(title="12/28 场内 ETF · 溢价对比", curves=[first, second])
    with Image.open(BytesIO(render_table_png(spec, scale=scale))) as image:
        assert image.width == 1080 and 1200 < image.height < 1900
        _assert_no_overlap(labels, scale, image.height)
        image.verify()
    texts = [t for t, _, _ in labels]
    assert texts.count("参考溢价") == 2
    assert texts.count("近120个交易日　截至 12/24") == 2
    split = texts.index("纳指ETF广发")
    assert all(t in texts[:split] for t in (
        "+40.56%", "第85分位 · 偏高", "收盘溢价 · 按公布净值", "+40.37%",
        "较20日线", "高 2.39 个百分点", "较60日线", "高 2.19 个百分点", "较250日年线", "高 16.79 个百分点",
    ))
    assert all(t in texts[split:] for t in (
        "+20.01%", "收盘溢价 · 按参考净值", "-1.00%", "持平 0.00", "高 0.25 个百分点", "低 3.23 个百分点",
    ))
    assert "收盘参考溢价" in texts[-1]


def test_late_and_missing_closes_do_not_shift_the_cutoff_or_other_funds(labels):
    spec = _spec()
    curve = _curve()
    curve["values"][-2:] = [None, float("nan")]
    curve["ma250"][-3] = None
    curve["ma20"][-3] = 34.56
    spec["curves"] = [None, curve]
    render_table_png(spec)
    texts = [t for t, _, _ in labels]
    assert texts.index("收盘溢价历史不足") < texts.index("纳指ETF广发")
    assert "近118个交易日　截至 12/22" in texts and "+39.97%" in texts
    assert "高 5.41 个百分点" in texts and texts[texts.index("较250日年线") + 1] == "数据不足"
    summary = premium_curve.curve_summary(curve)
    assert "12/22 收盘溢价" in summary and "较20日线高 5.41 个百分点" in summary
    assert "250日年线数据不足" in summary


def test_legend_uses_close_instead_of_header_quote_and_only_same_day_averages(labels):
    curve = _curve()
    curve.update(values=[8.42568358] * 120, ma20=[9.10230781] * 120,
                 ma60=[8.13900308] * 119, ma250=[float("nan")] * 120)
    render_table_png({**_spec(), "curves": [curve]})
    texts = [t for t, _, _ in labels]
    start = texts.index("较20日线")
    assert texts[start:start + 6] == [
        "较20日线", "低 0.68 个百分点", "较60日线", "数据不足", "较250日年线", "数据不足",
    ]
    assert "+8.43%" in texts and "+40.56%" in texts and "9.10%" not in "".join(texts)


def test_flat_plot_and_missing_day_break_the_path_without_interpolation(monkeypatch):
    curve = _curve()
    curve.update(values=[0.0] * 120, ma20=[0.0] * 120, ma60=[0.0] * 120,
                 ma250=[0.0] * 120)
    curve["values"][50] = None
    received = []
    original = ImageDraw.ImageDraw.line

    def capture(draw, points, *args, **kwargs):
        if kwargs.get("fill") == premium_plot.BLUE and len(points) > 2:
            received.append(len(points))
        return original(draw, points, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "line", capture)
    render_table_png({**_spec(), "curves": [curve]})
    assert received == [50, 69]


@pytest.mark.parametrize("bad", [None, {}, {"basis": "公布净值", "values": [0.5], "dates": ["bad"]}])
def test_unavailable_history_never_removes_live_premium_or_ranks(labels, bad):
    render_table_png({**_spec(), "curves": [bad, None]})
    texts = [t for t, _, _ in labels]
    assert texts.count("收盘溢价历史不足") == 2
    assert "+40.56%" in texts and "第37.5分位 · 适中" in texts
