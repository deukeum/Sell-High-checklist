#!/usr/bin/env python3
"""대시보드용 데이터 생성: 종목별 일봉을 받아 site/data/*.json 으로 저장하고 site/index.html(대시보드)을 만듭니다.
환경변수: SITE_TICKERS(쉼표 구분, 없으면 TICKERS+KR_TICKERS, 그래도 없으면 BB)
"""
import os, json, shutil, importlib.util
from datetime import datetime
from zoneinfo import ZoneInfo

here = os.path.dirname(os.path.abspath(__file__))
path = next(os.path.join(here, f) for f in ("code.py", "bb_checklist.py", "checklist.py") if os.path.exists(os.path.join(here, f)))
spec = importlib.util.spec_from_file_location("ichimoku_checklist", path)
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)


def safe(t):
    return t.replace("^", "_").replace(".", "_")


def main():
    raw = ",".join(filter(None, [os.environ.get("SITE_TICKERS"), "" if os.environ.get("SITE_TICKERS") else os.environ.get("TICKERS"),
                                 "" if os.environ.get("SITE_TICKERS") else os.environ.get("KR_TICKERS")])) or "BB"
    tickers = []
    for t in (x.strip().upper() for x in raw.split(",") if x.strip()):
        t = b.ALIAS.get(t, t)
        if t not in tickers:
            tickers.append(t)
    out = os.environ.get("SITE_DIR", os.path.join(here, "site"))
    os.makedirs(os.path.join(out, "data"), exist_ok=True)
    now = datetime.now(ZoneInfo("Asia/Seoul")).isoformat(timespec="seconds")
    index = []
    for t in tickers:
        try:
            df, src = b.load(t)
        except Exception as e:
            print(t, "조회 실패:", e)
            continue
        bars = [[ts.strftime("%Y-%m-%d"), round(float(r.Open), 4), round(float(r.High), 4), round(float(r.Low), 4), round(float(r.Close), 4), int(r.Volume)]
                for ts, r in df.tail(300).iterrows()]
        name = b.NAMES.get(t, t)
        with open(os.path.join(out, "data", safe(t) + ".json"), "w", encoding="utf-8") as fh:
            json.dump({"t": t, "name": name, "src": src, "updated": now, "bars": bars}, fh, ensure_ascii=False)
        index.append({"safe": safe(t), "t": t, "name": name})
        print(t, "저장", len(bars), "행", src)
    with open(os.path.join(out, "data", "index.json"), "w", encoding="utf-8") as fh:
        json.dump({"updated": now, "tickers": index}, fh, ensure_ascii=False)
    shutil.copy(os.path.join(here, "dashboard.html"), os.path.join(out, "index.html"))
    open(os.path.join(out, ".nojekyll"), "w").close()
    if not index:
        raise SystemExit("저장된 종목이 없습니다.")


if __name__ == "__main__":
    main()
