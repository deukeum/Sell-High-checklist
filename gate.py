#!/usr/bin/env python3
"""발송 시각·휴장일 판정. 미국 종목은 미국장(NYSE) 일정·휴장일, 한국 종목(KOSPI200 등)은 한국장(KRX) 일정·휴장일을 따릅니다.
GitHub Variables: DAY_MIN(한국 06~18시 간격 분, 기본 180) / NIGHT_MIN(18~06시, 기본 30) / KR_MIN(한국장 간격, 기본 30) / KR_END(기본 15:30)
                  PAUSE=1(일시중지) / SKIP_CLOSED=1(18~06시는 미국 정규장만)
                  HOLIDAYS_US, HOLIDAYS_KR(휴장일 추가) / OPEN_US, OPEN_KR(휴장으로 잡힌 날을 개장일로 정정) — YYYY-MM-DD, 쉼표 구분
휴장일은 `holidays` 패키지(NYSE·한국 공휴일·대체휴일)로 판정하고, 패키지가 없으면 내장 목록을 씁니다."""
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

try:
    import holidays as _h
except Exception:  # 패키지가 없으면 내장 목록으로 대체
    _h = None

KST, ET = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
NYSE_FALLBACK = {"2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
KR_FALLBACK = {"01-01", "03-01", "05-01", "05-05", "06-06", "08-15", "10-03", "10-09", "12-25"}  # 양력 고정 휴장일(음력 연휴는 패키지 또는 HOLIDAYS_KR)
KR_NAMES = {"KOSPI", "KOSPI11", "KS11", "KOSPI200", "KOSPI200F", "K200", "K200F", "종합주가지수", "코스피", "코스피200", "코스피200선물"}


def is_kr(t):
    t = t.strip().upper()
    return t in KR_NAMES or t.startswith("^KS") or t.endswith((".KS", ".KQ"))


def _extra(name):
    return {x.strip() for x in os.environ.get(name, "").split(",") if x.strip()}


def nyse_closed(d):
    s = d.strftime("%Y-%m-%d")
    if d.weekday() < 5 and s in _extra("OPEN_US"):  # 달력이 휴장이라 해도 실제로 열린 날(정정)
        return False
    if d.weekday() >= 5 or s in _extra("HOLIDAYS_US"):
        return True
    if _h:
        try:
            return d in _h.financial_holidays("NYSE", years=d.year)
        except Exception:
            pass
    return d.strftime("%Y-%m-%d") in NYSE_FALLBACK


def _kr_public(d):
    if _h:
        try:
            return d in _h.country_holidays("KR", years=d.year)
        except Exception:
            pass
    return d.strftime("%m-%d") in KR_FALLBACK


def krx_closed(d):
    if d.weekday() < 5 and d.strftime("%Y-%m-%d") in _extra("OPEN_KR"):  # 정정: 달력이 휴장이라 해도 실제로 열린 날
        return False
    if d.weekday() >= 5 or d.strftime("%Y-%m-%d") in _extra("HOLIDAYS_KR") or _kr_public(d) or (d.month == 5 and d.day == 1):
        return True
    if d.month == 12:  # 연말 휴장일: 12월의 마지막 영업일
        last = date(d.year, 12, 31)
        while last.weekday() >= 5 or _kr_public(last):
            last -= timedelta(days=1)
        return d == last
    return False


def _forced():
    return os.environ.get("FORCE") == "1" or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"


def should_send(now=None):
    """미국 종목: 한국시간 06~18시는 DAY_MIN, 18~06시는 NIGHT_MIN 간격. 해당 미국 거래일이 휴장이면 건너뜀"""
    if _forced():
        return True
    if os.environ.get("PAUSE") == "1":
        return False
    k = (now or datetime.now(KST)).astimezone(KST)
    e = k.astimezone(ET)
    sess = e.date() if e.hour >= 4 else e.date() - timedelta(days=1)  # 지금 시각이 보고하는 미국 거래일
    if nyse_closed(sess):
        return False
    wd, h, mi = k.weekday(), k.hour, k.minute
    if wd == 6 or (wd == 0 and h < 18) or (wd == 5 and h > 6):  # 미국 데이터가 안 바뀌는 주말
        return False
    day = 6 <= h < 18
    try:
        itv = int(os.environ.get("DAY_MIN" if day else "NIGHT_MIN") or (180 if day else 30))
    except ValueError:
        itv = 180 if day else 30
    if (h * 60 + mi - (360 if day else 1080)) % 1440 % max(itv, 30) >= 30:
        return False
    if os.environ.get("SKIP_CLOSED") == "1" and not day:
        return (9, 30) <= (e.hour, e.minute) < (16, 0)
    return True


def should_send_kr(now=None):
    """한국 종목: 한국장 거래일 09:00 개장 시 1회, 이후 KR_MIN(기본 30)분마다 KR_END(기본 15:30)까지"""
    if _forced():
        return True
    if os.environ.get("PAUSE") == "1":
        return False
    k = (now or datetime.now(KST)).astimezone(KST)
    if krx_closed(k.date()):
        return False
    try:
        itv = max(int(os.environ.get("KR_MIN") or 30), 30)
        hh, mm = (os.environ.get("KR_END") or "15:30").split(":")
        end = int(hh) * 60 + int(mm)
    except ValueError:
        itv, end = 30, 930
    m = k.hour * 60 + k.minute
    return 540 <= m <= end + 29 and (m - 540) % itv < 30


def decide(tickers):
    ts = [x.strip() for x in tickers.split(",") if x.strip()]
    kr = [t for t in ts if is_kr(t)]
    us = [t for t in ts if not is_kr(t)]
    return bool(us) and should_send(), bool(kr) and should_send_kr()


def _why(d, kind):
    s = d.strftime("%Y-%m-%d")
    if d.weekday() >= 5:
        return "주말"
    if s in _extra("OPEN_US" if kind == "US" else "OPEN_KR"):
        return "수동 개장(정정)"
    if s in _extra("HOLIDAYS_US" if kind == "US" else "HOLIDAYS_KR"):
        return "수동 휴장"
    if _h:
        try:
            nm = (_h.financial_holidays("NYSE", years=d.year) if kind == "US" else _h.country_holidays("KR", years=d.year)).get(d)
            if nm:
                return str(nm)
        except Exception:
            pass
    if kind == "KR" and d.month == 12 and d.day >= 28:
        return "연말 휴장(12월 마지막 영업일)"
    return "달력 기준"


def calendar(days=28):
    """앞으로 days일의 미국·한국 휴장 여부를 출력 (Run workflow의 show_calendar로 확인)"""
    t0 = datetime.now(KST).date()
    print("날짜        요일  미국장(BB)            한국장(KOSPI200)")
    for i in range(days):
        d = t0 + timedelta(days=i)
        us = ("휴장 - " + _why(d, "US")) if nyse_closed(d) else "거래일"
        kr = ("휴장 - " + _why(d, "KR")) if krx_closed(d) else "거래일"
        print(f"{d}  {'월화수목금토일'[d.weekday()]}    {us:<22}{kr}")


if __name__ == "__main__":
    import sys
    if "--calendar" in sys.argv:
        calendar()
        raise SystemExit
    if os.environ.get("SHOW_CAL") == "true":  # 달력 확인용 실행에서는 발송하지 않음
        print("go=false\nus=false\nkr=false")
        raise SystemExit
    us, kr = decide(os.environ.get("TICKERS_ALL") or os.environ.get("TICKERS") or "BB")
    print("go=" + str(us or kr).lower())
    print("us=" + str(us).lower())
    print("kr=" + str(kr).lower())
