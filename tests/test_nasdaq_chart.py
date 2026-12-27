"""No external image uploads, market requests, or live hooks."""

from datetime import date, datetime
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from src import nasdaq_chart as charts
from src import nasdaq_watch as watch
from src.nasdaq_feeds import ET, sessions_through
from src.nasdaq_review import metrics

DAY = "2026-12-24"
NOW = datetime(2026, 12, 24, 11, 45, tzinfo=ET)
DATES = sessions_through(date.fromisoformat(DAY), 320)


def _series():
    return {"NDX": {d: 24500.0 + i * 13 for i, d in enumerate(DATES)}}


def test_window_and_averages_match_the_report_without_future_prices():
    series = _series()
    series["NDX"]["2026-12-28"] = 1e9
    days, closes, lines, peak = charts._data(series["NDX"], DAY)
    assert peak == closes[-1]
    assert days == DATES[-60:]
    assert max(closes) == series["NDX"][DAY]
    for i in (0, 35, 59):
        row = metrics(series, days[i])["NDX"]
        assert closes[i] == row["price"]
        for n in (20, 60, 200, 250):
            assert lines[n][i] == pytest.approx(row[f"ma{n}"])


@pytest.mark.parametrize("bad", [None, 0, float("inf"), float("nan")])
def test_no_chart_on_gap_inside_display_or_invalid_latest(bad):
    ndx = _series()["NDX"]
    for day in (DATES[-60], DATES[-1]):
        assert charts.render_chart({**ndx, day: bad}, DAY, live=False) is None
    assert charts.render_chart(ndx, "2026-12-25", live=False) is None
    assert charts.render_chart(ndx, DAY, live=True, label="") is None


def test_flat_chart_and_missing_older_history_do_not_invent_averages():
    ndx = dict.fromkeys(DATES[-100:], 23000.0)
    _, _, lines, peak = charts._data(ndx, DAY)
    assert peak is None
    assert set(lines) == {20, 60}
    assert lines[60][0] is None and lines[60][-1] == 23000.0
    png = charts.render_chart(ndx, DAY, live=False)
    with Image.open(BytesIO(png)) as img:
        assert img.format == "PNG" and img.size == (1080, 820)
        img.verify()


def test_snapshot_shared_and_image_failure_preserves_review(monkeypatch, tmp_path):
    series = _series()
    fetch = Mock(return_value=(series, {}))
    monkeypatch.setattr(watch, "load_market", fetch)
    close = NOW.replace(hour=14)
    body, png = watch.make_daily_card(tmp_path, now=close, dry_run=True)
    fetch.assert_called_once_with(tmp_path, close, close.date(), save=False)
    assert png.startswith(b"\x89PNG") and "12/24" in body and len(body.splitlines()) == 3
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(charts, "render_chart", Mock(side_effect=OSError("font error")))
    assert watch.make_daily_card(tmp_path, now=close, dry_run=True) == (body, None)


def test_only_new_alerts_render_and_use_live_quote_timestamp(tmp_path, monkeypatch):
    series = _series()
    labels = {"NDX": "11:42"}
    monkeypatch.setattr(watch, "load_market", lambda *a, **k: (series, labels))
    draw = Mock(return_value=b"live-plot")
    monkeypatch.setattr(charts, "render_chart", draw)
    send = Mock()
    watch.watch(tmp_path, now=NOW, send=send)
    series["NDX"][DAY] = series["NDX"][DATES[-2]] * 0.965
    watch.watch(tmp_path, now=NOW, send=send, dry_run=True)
    draw.assert_not_called()
    send.assert_not_called()
    for _ in range(2):
        watch.watch(tmp_path, now=NOW, send=send)
    draw.assert_called_once_with(
        series["NDX"],
        DAY,
        live=True,
        label="11:42",
        volatility=series,
        labels=labels,
        include_sp500=False,
    )
    assert send.call_count == 1 and send.call_args.kwargs["chart_png"] == b"live-plot"
    assert "11:42" in send.call_args.kwargs["markdown"]
    draw.side_effect = OSError("render error")
    series["NDX"][DAY] = series["NDX"][DATES[-2]] * 0.94
    watch.watch(tmp_path, now=NOW, send=send)
    assert send.call_count == 2 and send.call_args.kwargs["chart_png"] is None
    assert "5%" in send.call_args.kwargs["markdown"]


def test_volatility_uses_matching_days_excluding_holidays_and_unstamped_intraday():
    dates = DATES[-60:]
    vix = {d: 14.0 + i / 10 for i, d in enumerate(dates)}
    vxn = {d: 20.0 + i / 10 for i, d in enumerate(dates)}
    series = {"VIX": vix, "VXN": vxn}
    vix["2026-12-19"] = 2500
    vxn["2026-12-28"] = 3456
    del vix[dates[-4]]
    lines = charts._volatility(series, dates, False, {})
    assert len(lines["VIX"]) == len(lines["VXN"]) == 60
    assert lines["VIX"][-4] is None and lines["VIX"][-5] == vix[dates[-5]]
    assert lines["VXN"][-1] == vxn[DAY] and lines["VIX"][-1] == vix[DAY]
    intraday = charts._volatility(series, dates, True, {"VIX": "11:31"})
    assert intraday["VXN"][-1] is None and intraday["VIX"][-1] == vix[DAY]
    assert vxn[DAY] is not None


def test_both_panels_render_in_one_message_and_capture_labels(monkeypatch):
    series = _series()
    series.update(
        VIX={d: 13.0 + i / 100 for i, d in enumerate(DATES)},
        VXN={d: 19.0 + i / 100 for i, d in enumerate(DATES)},
    )
    calls = []
    original = charts.ImageDraw.ImageDraw.text

    def capture(self, xy, text, *args, **kwargs):
        calls.append((xy, text))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(charts.ImageDraw.ImageDraw, "text", capture)
    png = watch._chart(series, DAY, {"NDX": "11:42", "VIX": "11:30", "VXN": "11:34"}, live=True)
    with Image.open(BytesIO(png)) as img:
        assert img.format == "PNG" and img.size == (1080, 1400)
        img.verify()
    labels = {s: xy for xy, s in calls}
    assert labels["250日年线"][1] < labels["波动率对比"][1] < labels["VXN · 纳指100"][1]
    assert labels["VIX · 标普500"][1] == labels["VXN · 纳指100"][1]
    assert "11:30" in labels and "11:34" in labels
    assert "美东 2026/12/24  11:42 盘中" in labels
    assert "处于一年高点" in labels
    assert f"{metrics(series, DAY)['NDX']['ma250']:,.2f}" in labels
    for day in (DATES[-60], DATES[-1]):
        xs = [xy[0] for xy, t in calls if t == day[5:].replace("-", "/")]
        assert len(xs) == 2 and xs[0] == xs[1]


def test_first_visible_annual_point_needs_exactly_309_sessions():
    data = _series()["NDX"]
    rows = dict(list(data.items())[-309:])
    assert len(charts._data(rows, DAY)[2][250]) == 60
    assert all(charts._data(rows, DAY)[2][250])
    del rows[DATES[-309]]
    values = charts._data(rows, DAY)[2][250]
    assert values[0] is None and all(values[1:])


def test_year_high_and_annual_average_use_distinct_exact_windows():
    data = dict.fromkeys(DATES, 100.0)
    data[DATES[-253]] = 900
    data[DATES[-252]] = 125
    _, _, lines, peak = charts._data(data, DAY)
    assert peak == 125 and lines[250][-1] == 100
    del data[DATES[-252]]
    assert charts._data(data, DAY)[3] is None


@pytest.mark.parametrize("omit", [None, -1, -2])
def test_sp500_reference_never_substitutes_an_older_close(monkeypatch, omit):
    series = _series()
    series["INX"] = dict(zip(DATES[-3:], [2222, 7000, 7070]))
    if omit:
        del series["INX"][DATES[omit]]
    labels = []
    original = charts.ImageDraw.ImageDraw.text

    def capture(self, xy, text, *args, **kwargs):
        labels.append(text)
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(charts.ImageDraw.ImageDraw, "text", capture)
    png = watch._chart(series, DAY, {}, live=False, include_sp500=True)
    assert labels.index("250日年线") < labels.index("标普500") < labels.index("波动率对比")
    assert ("7,070.00" in labels) == (omit != -1)
    assert ("+1.00%" in labels) == (omit is None)
    assert "2,222.00" not in labels
    assert Image.open(BytesIO(png)).size == (1080, 1500)
