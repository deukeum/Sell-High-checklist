#!/usr/bin/env python3
"""발송 주기 판정 (표준 라이브러리만 사용). 워크플로가 30분마다 실행하고, 여기서 보낼 시각인지 결정합니다.
GitHub Variables: DAY_MIN(한국 06~18시 간격 분, 기본 180) / NIGHT_MIN(18~06시, 기본 30) / PAUSE=1(일시중지) / SKIP_CLOSED=1
간격은 30의 배수로 지정하세요(30, 60, 90, 120, 180, 360 ...)."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo


def should_send(now=None):
    if os.environ.get("FORCE") == "1" or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True
    if os.environ.get("PAUSE") == "1":
        return False
    k = now or datetime.now(ZoneInfo("Asia/Seoul"))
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
    if os.environ.get("SKIP_CLOSED") == "1" and not day:  # 18~06시는 미국 정규장만
        e = datetime.now(ZoneInfo("America/New_York"))
        return e.weekday() < 5 and (9, 30) <= (e.hour, e.minute) < (16, 0)
    return True


def should_send_kr(now=None):
    """한국장(KOSPI200 선물 등) 전용: 평일 09:00 개장 시 1회, 이후 KR_MIN(기본 30)분마다 KR_END(기본 15:30)까지"""
    if os.environ.get("FORCE") == "1" or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True
    if os.environ.get("PAUSE") == "1":
        return False
    k = now or datetime.now(ZoneInfo("Asia/Seoul"))
    if k.weekday() >= 5:
        return False
    try:
        itv = max(int(os.environ.get("KR_MIN") or 30), 30)
        hh, mm = (os.environ.get("KR_END") or "15:30").split(":")
        end = int(hh) * 60 + int(mm)
    except ValueError:
        itv, end = 30, 930
    m = k.hour * 60 + k.minute
    return 540 <= m <= end + 29 and (m - 540) % itv < 30


if __name__ == "__main__":
    us, kr = should_send(), should_send_kr() and bool(os.environ.get("KR_TICKERS", "").strip())
    print("us=" + str(us).lower())
    print("kr=" + str(kr).lower())
