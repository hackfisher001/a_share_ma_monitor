"""Tibo 发帖提醒。只对带明确时区的时间、从发帖算起的间隔换算北京时间。"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BEIJING = timezone(timedelta(hours=8))
ZONES = {
    "pt": ZoneInfo("America/Los_Angeles"), "et": ZoneInfo("America/New_York"),
    "pst": timezone(timedelta(hours=-8)), "pdt": timezone(timedelta(hours=-7)),
    "est": timezone(timedelta(hours=-5)), "edt": timezone(timedelta(hours=-4)),
    "utc": timezone.utc, "gmt": timezone.utc,
}
WEEKDAYS = {name.lower(): i for names in (calendar.day_name, calendar.day_abbr)
            for i, name in enumerate(names)}
MONTHS = {name.lower(): i for names in (calendar.month_name, calendar.month_abbr)
          for i, name in enumerate(names) if i}
DAY = re.compile(
    r"\b(?:(?P<relative>today|tonight|tomorrow|tmrw|tmr|tmro|tmw)|"
    r"(?P<weekday>" + "|".join(WEEKDAYS) + r")|"
    r"(?P<month>" + "|".join(MONTHS) + r")\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?"
    r"(?:,?\s+(?P<year>20\d\d))?|(?P<iso>20\d\d-\d\d-\d\d))\b", re.I)
CLOCK = re.compile(
    r"(?<![\w:+-])(?:(?P<special>noon|midnight)|(?P<h>\d{1,2})(?::(?P<m>\d\d))?"
    r"\s*(?P<ampm>am|pm)?)\s*(?P<tz>pt|pst|pdt|et|est|edt|utc|gmt|"
    r"pacific(?: time)?|eastern(?: time)?)\b(?!\s*[+-]\s*\d)", re.I)
NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve".split()
RELATIVE = re.compile(
    r"\b(in|within)\s+(?:(?:the next|about|around|approximately)\s+)?"
    r"(\d{1,3}|a|an|" + "|".join(NUMBERS[1:]) + r")\s*"
    r"(days?|hours?|hrs?|h|minutes?|mins?|m)\b", re.I)
# 日期和时间只用于补充提醒，是否推送只看正文中的关键词。
LOOSE = re.compile(
    r"\b(?:eod|end of (?:the )?day|noon|midnight|"
    r"\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2}|"
    r"(?:at|by|before|around|after) (?:[01]?\d|2[0-3])(?![.]\d|%|\s*(?:percent|times|hours?|minutes?|days?)\b)|"
    r"\d{1,3}\s*(?:h|m|hrs?|hours?|mins?|minutes?|days?)\s+(?:from now|later|ago|left)|"
    r"\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{1,2}(?:st|nd|rd|th)?\s+(?:" + "|".join(MONTHS) + r"))\b", re.I)
RESET = re.compile(r"\bre[ -]?set(?:s|ting)?\b", re.I)


def _date(s: str, base: date) -> date:
    # “Friday, December 25” 可指同一天，多个冲突日期则不生成倒计时。
    days, weekdays = set(), set()
    for d in DAY.finditer(s):
        if d['iso']:
            days.add(date.fromisoformat(d['iso']))
        elif d['month']:
            day = date(int(d['year'] or base.year), MONTHS[d['month'].lower()], int(d['day']))
            if not d['year'] and (base - day).days > 180:
                day = day.replace(year=base.year + 1)
            days.add(day)
        elif d['weekday']:
            weekdays.add(WEEKDAYS[d['weekday'].lower()])
        else:
            days.add(base + timedelta(days=int(d['relative'].lower() not in ('today', 'tonight'))))
    if len(weekdays) > 1:
        raise ValueError("多个星期日期")
    if not days and len(weekdays) == 1:
        days.add(base + timedelta(days=(next(iter(weekdays)) - base.weekday()) % 7))
    if len(days) > 1 or (weekdays and weekdays != {d.weekday() for d in days}):
        raise ValueError("多个日期")
    return next(iter(days), base)


def _time(s: str, published: datetime) -> dict | None:
    intervals = list(RELATIVE.finditer(s))
    clocks = list(CLOCK.finditer(s))
    day, loose = DAY.search(s), LOOSE.search(s)
    ambiguous = {'when': f"原文「{s[:160]}」，日期或时间需核对"}
    if len(intervals) + len(clocks) > 1:
        return ambiguous
    if intervals:
        relative = intervals[0]
        if day or loose or re.match(r'\s*(?:(?:and|or|to)\s+)?\d+\s*(?:h|m)', s[relative.end():], re.I):
            return ambiguous
        word = relative[2].lower()
        n = int(word) if word.isdigit() else (1 if word in ('a', 'an') else NUMBERS.index(word))
        minutes = n * {'d': 1440, 'h': 60, 'm': 1}[relative[3][0].lower()]
        end = published.astimezone(BEIJING) + timedelta(minutes=minutes)
        deadline = relative[1].lower() == 'within'
        suffix = ' 前' if deadline else ' 左右'
        return {'when': f"按发帖时间估算，北京时间 {end:%m月%d日 %H:%M}{suffix}（{relative[0]}）",
                'target_at': end.isoformat(), 'timing': 'by' if deadline else 'around'}
    if clocks:
        c = clocks[0]
        other = DAY.sub(" ", s[:c.start()] + " " + s[c.end():])
        if LOOSE.search(other) or re.search(r'\d\s*(?:or|to|and|[-–—])\s*$', s[:c.start()], re.I):
            return ambiguous
        zone = c['tz'].lower().replace('pacific', 'pt').replace('eastern', 'et').split()[0]
        tz = ZONES[zone]
        base = published.astimezone(tz)
        h = int(c['h'] or (12 if c['special'].lower() == 'noon' else 0))
        if c['ampm'] and 1 <= h <= 12:
            h = h % 12 + 12 * (c['ampm'].lower() == 'pm')
        elif c['ampm'] or (not c['special'] and not c['m'] and 1 <= h <= 12):
            return {'when': f"原文「{c[0]}」，未明确上午或下午"}
        try:
            local = datetime.combine(_date(s, base.date()), datetime.min.time(), tz).replace(
                hour=h, minute=int(c['m'] or 0))
            if local.utcoffset() != local.replace(fold=1).utcoffset():
                raise ValueError("夏令时切换")
            bj = local.astimezone(BEIJING)
        except ValueError:
            return ambiguous
        before = re.split(r'[.!?;]', s[:c.start()])[-1]
        if re.search(r'\b(?:by|before)\b', before, re.I):
            timing = 'by'
        elif re.search(r'\b(?:around|about|roughly|approximately)\b|~', before, re.I):
            timing = 'around'
        elif re.search(r'\bafter\b', before, re.I):
            timing = 'after'
        else:
            timing = 'at'
        suffix = {'by': ' 前', 'around': ' 左右', 'after': ' 之后', 'at': ''}[timing]
        if not day:
            return {'when': f"北京时间 {bj:%H:%M}{suffix}（{c[0]}，原文未指定日期）"}
        return {'when': f"北京时间 {bj:%m月%d日 %H:%M}{suffix}（{c[0]}）",
                'target_at': bj.isoformat(), 'timing': timing}
    if day or loose:
        hint = ''
        if day and day['relative']:
            hint = {'today': '今天', 'tonight': '今晚'}.get(day[0].lower(), '明天')
        elif day and day['weekday']:
            hint = '周' + '一二三四五六日'[WEEKDAYS[day[0].lower()]]
        if loose and re.search('eod|end of', loose[0], re.I):
            hint += '结束前' if hint else '当天结束前'
        if hint:
            hint = f"发帖人所说的{hint}，"
        return {'when': f"{hint}原文「{s[:160]}」，未明确单一时间或时区"}
    return None


def classify(text: str, published: datetime) -> dict | None:
    """仅用于 Tibo 本人的正文。时间不明时保留原话，避免猜测具体时刻。"""
    if published.utcoffset() is None:
        raise ValueError("发帖时间必须带时区")
    clean = re.sub(r"https?://\S+|(?<!\w)@\w+", " ", text, flags=re.I).replace("’", "'")
    clean = re.sub(r"\b([ap])\.m\.(?=\s|$)", r"\1m", clean, flags=re.I)
    clean = re.sub(r"\b([a-z]{3})\.(?=\s+\d)", r"\1", clean, flags=re.I)
    clean = " ".join(clean.split())
    if not RESET.search(clean):
        return None
    try:
        schedule = _time(clean, published)
    except (ValueError, OverflowError):
        schedule = None
    return {"kind": "关键词", "when": "", **(schedule or {})}
