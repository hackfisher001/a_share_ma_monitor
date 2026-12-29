"""场内 ETF 只比较当天和历史各日都可交易的五分钟时段。"""
from math import isfinite

import pandas as pd
import requests

_URL = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
# 五分钟线以结束时间标记，午休不计入。
_SLOTS = {f"{m // 60:02d}:{m % 60:02d}:00"
          for start in (570, 780) for m in range(start + 5, start + 121, 5)}


def fetch_bars(symbol):
    response = requests.get(
        _URL, params={"symbol": symbol, "scale": 5, "ma": "no", "datalen": 1200},
        headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
        timeout=(3, 7),
    )
    response.raise_for_status()
    return response.json()


def matched_volume(symbol, days, hist):
    """不按全天平均速度外推停牌时段，避免开盘集中成交引入偏差。"""
    if not days:
        raise ValueError("日线日期不完整")
    sessions = {day: {} for day in days}
    for bar in fetch_bars(symbol):
        day, slot = bar["day"].split()
        if day not in sessions:
            continue
        session = sessions[day]
        volume = float(bar["volume"])
        if slot not in _SLOTS or slot in session or not isfinite(volume) or volume < 0:
            raise ValueError("分时数据异常")
        session[slot] = volume

    daily = hist.tail(len(days))
    common = _SLOTS.copy()
    for day, total in zip(days, daily["volume"]):
        session = sessions[day]
        # 日线可能包含少量盘后成交。明显不符时不把漏数视作停牌。
        if not session or abs(sum(session.values()) / float(total) - 1) > 0.02:
            raise ValueError(f"{day} 分时与日线成交量不符")
        common.intersection_update(slot for slot, vol in session.items() if vol > 0)
    if len(common) < 12:
        raise ValueError("共同交易时段不足一小时")
    if all(sum(v > 0 for v in s.values()) == len(common) for s in sessions.values()):
        return daily
    return pd.DataFrame({"volume": [sum(s[t] for t in common) for s in sessions.values()]})
