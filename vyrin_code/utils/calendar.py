"""会话现场日历：公历日期、星期、时刻、农历干支与二十四节气。

优先使用 `lunar_python`（寿星天文历数据）计算农历、干支、生肖与节气；
未安装该库时回退到内置节气交节日历表，按公历日期划分当前节气区间，
并给出上一节气、下一节气与相距天数，不强行推算农历。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

# 二十四节气近似公历交节日（月, 日, 节气名），无农历库时兜底划分区间
_SOLAR_TERMS: list[tuple[int, int, str]] = [
    (1, 6, "小寒"), (1, 20, "大寒"),
    (2, 4, "立春"), (2, 19, "雨水"),
    (3, 6, "惊蛰"), (3, 21, "春分"),
    (4, 5, "清明"), (4, 20, "谷雨"),
    (5, 6, "立夏"), (5, 21, "小满"),
    (6, 6, "芒种"), (6, 21, "夏至"),
    (7, 7, "小暑"), (7, 23, "大暑"),
    (8, 8, "立秋"), (8, 23, "处暑"),
    (9, 8, "白露"), (9, 23, "秋分"),
    (10, 8, "寒露"), (10, 23, "霜降"),
    (11, 7, "立冬"), (11, 22, "小雪"),
    (12, 7, "大雪"), (12, 22, "冬至"),
]

_WEEKDAY_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

# 二十四节气固定顺序，用于在非交节日回溯上一节气
_TERM_ORDER = [
    "小寒", "大寒", "立春", "雨水", "惊蛰", "春分", "清明", "谷雨",
    "立夏", "小满", "芒种", "夏至", "小暑", "大暑", "立秋", "处暑",
    "白露", "秋分", "寒露", "霜降", "立冬", "小雪", "大雪", "冬至",
]

# 可选农历库；未安装时不影响兜底节气表
try:  # pragma: no cover - 取决于运行环境是否装了 lunar_python
    from lunar_python import Lunar as _Lunar  # type: ignore

    _HAS_LUNAR = True
except ImportError:  # pragma: no cover
    _Lunar = None  # type: ignore
    _HAS_LUNAR = False


@dataclass(slots=True)
class CalendarInfo:
    """一次会话启动时的现场时间与节气信息。"""

    date_str: str
    weekday: str
    time_str: str
    year: int
    month: int
    day: int
    lunar_str: str | None
    term: str
    prev_term: str | None
    next_term: str | None
    days_to_next: int | None

    def lunar_line(self) -> str:
        """返回农历描述行；无农历库时返回空串。"""
        return self.lunar_str or ""


def _term_entries(year: int) -> list[tuple[date, str]]:
    """把某年的节气表转成带日期的有序列表。"""
    return [(date(year, m, d), name) for m, d, name in _SOLAR_TERMS]


def _fallback_term(today: date) -> tuple[str, str | None, str | None, int | None]:
    """按内置节气表判定当前节气、上一节气、下一节气与相距天数。"""
    entries = _term_entries(today.year)
    current: tuple[date, str] | None = None
    prev: tuple[date, str] | None = None
    index = -1
    for i, (d, name) in enumerate(entries):
        if d <= today:
            prev = current
            current = (d, name)
            index = i
        else:
            break

    if current is None:
        # 年初到小寒之前：仍属上年冬至，上一节气取上年大雪
        last_year = _term_entries(today.year - 1)
        current = last_year[-1]
        prev = last_year[-2]
        nxt = entries[0]
    elif index + 1 < len(entries):
        nxt = entries[index + 1]
    else:
        # 冬至之后到年末：下一节气为次年小寒
        nxt = (date(today.year + 1, 1, 6), "小寒")

    days = max(0, (nxt[0] - today).days)
    return current[1], prev[1] if prev else None, nxt[1], days


def _lunar_detail(now: datetime) -> str | None:
    """从 lunar_python 拼出农历干支、生肖与月日描述；库缺失或异常时返回 None。"""
    if not _HAS_LUNAR:
        return None
    try:
        lunar = _Lunar.fromDate(now)
        gan_zhi = getattr(lunar, "getYearInGanZhi", lambda: "")()
        shengxiao = getattr(lunar, "getYearShengXiao", lambda: "")()
        month_cn = getattr(lunar, "getMonthInChinese", lambda: "")()
        day_cn = getattr(lunar, "getDayInChinese", lambda: "")()
        pieces = [f"{gan_zhi}年" if gan_zhi else "", f"属{shengxiao}" if shengxiao else ""]
        if month_cn and day_cn:
            pieces.append(f"农历{month_cn}月{day_cn}")
        return "，".join(p for p in pieces if p) or None
    except Exception:  # 农历库异常不阻断会话启动，回退节气表
        return None


def _lunar_terms(now: datetime) -> tuple[str, str | None, str | None, int | None] | None:
    """用天文历计算当前所处节气、上一节气、下一节气与相距天数；异常返回 None。"""
    if not _HAS_LUNAR:
        return None
    try:
        lunar = _Lunar.fromDate(now)
        current = getattr(lunar, "getJieQi", lambda: "")() or ""
        prev_obj = getattr(lunar, "getPrevJieQi", lambda: None)()
        next_obj = getattr(lunar, "getNextJieQi", lambda: None)()
        prev_name = prev_obj.getName() if prev_obj is not None else None
        next_name = next_obj.getName() if next_obj is not None else None
        if not current:
            current = prev_name or "—"
        # 非交节日 current 与 prev_obj 重合，按固定顺序再回溯一个作为上一节气
        if current in _TERM_ORDER:
            idx = _TERM_ORDER.index(current)
            prev_name = _TERM_ORDER[idx - 1] if idx > 0 else None
        days: int | None = None
        if next_obj is not None:
            solar = next_obj.getSolar()
            nxt = date(solar.getYear(), solar.getMonth(), solar.getDay())
            days = max(0, (nxt - now.date()).days)
        return current, prev_name, next_name, days
    except Exception:  # 天文历异常时回退内置节气表
        return None


def build_calendar(now: datetime | None = None) -> CalendarInfo:
    """构造当前会话现场日历信息；不传时间则取本机当前时间。"""
    moment = now or datetime.now()
    today = moment.date()
    lunar_str = _lunar_detail(moment)

    terms = _lunar_terms(moment)
    if terms is None:
        terms = _fallback_term(today)
    term, prev_term, next_term, days_to_next = terms

    return CalendarInfo(
        date_str=today.strftime("%Y 年 %m 月 %d 日"),
        weekday=_WEEKDAY_CN[today.weekday()],
        time_str=moment.strftime("%H:%M:%S"),
        year=today.year,
        month=today.month,
        day=today.day,
        lunar_str=lunar_str,
        term=term,
        prev_term=prev_term,
        next_term=next_term,
        days_to_next=days_to_next,
    )
