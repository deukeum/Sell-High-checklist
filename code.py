#!/usr/bin/env python3
"""일목균형표 매도 체크리스트 -> 텔레그램 (종목 자유 변경).
환경변수: TG_TOKEN, TG_CHAT(필수) / TICKERS(예: BB,NOK,AAPL,005930.KS) / OVERRIDE(예: a5=1,BB.c3=0)
          SKIP_CLOSED=1(미국 정규장만 발송) / FORCE=1(시간대 무시) / DRY=1(전송 없이 출력)
가격대(N·V·NT값, 직전 고점)와 변화일은 종목별로 일봉에서 자동 계산합니다.
"""
import os, sys, json, urllib.request, urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar
from pandas.tseries.offsets import CustomBusinessDay

TICKERS = [t.strip().upper() for t in (os.environ.get("TICKERS") or os.environ.get("TICKER") or "BB").split(",") if t.strip()]
BD = CustomBusinessDay(calendar=USFederalHolidayCalendar())
STAGES = [
    (0, "🟢 보유, 추세 유지", "구조 이상이 없는 구간입니다. 이격이 크면 손절 가격을 올려 둡니다."),
    (0, "🟡 경계", "신규 추격은 피하고 수익을 보호할 가격을 정해 둡니다."),
    (0, "🟠 분할 매도 검토", "기준선 등 의미 있는 조정 신호입니다. 보유분 일부 정리를 검토합니다."),
    (0, "🔴 정리 검토", "3역 중 2역 이상 역전(구조 붕괴)입니다. 대부분 정리하는 쪽으로 점검합니다."),
]


def stage_idx(S, score):
    """단계 판정: 점수 합계가 아니라 일목 구조(이론)를 기준으로 판정"""
    n3 = sum(bool(S.get(k)) for k in ("d1", "d2", "e1"))  # 전환<기준, 후행스팬, 구름: 3역 중 역전 개수
    lvl = 0
    if S.get("b1") or score >= 4:
        lvl = 1
    if S.get("c2") or (S.get("b1") and (S.get("c1") or S.get("f5"))):
        lvl = 2
    if S.get("e2") or (S.get("c2") and n3 >= 2):
        lvl = 3
    return lvl


ALIAS = {
    "KOSPI": "^KS11",
    "KOSPI11": "^KS11",
    "KS11": "^KS11",
    "종합주가지수": "^KS11",
    "코스피": "^KS11",
    "KOSPI200": "^KS200",
    "KOSPI200F": "^KS200",
    "K200": "^KS200",
    "K200F": "^KS200",
    "코스피200": "^KS200",
    "코스피200선물": "^KS200",
}
NAMES = {
    "^KS11": "KOSPI 종합주가지수",
    "^KS200": "KOSPI200(선물 대용 지수)",
}
TICKERS = [ALIAS.get(t, t) for t in TICKERS]


def _normalize_ohlcv(df):
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    rename_map = {c: c.capitalize() for c in df.columns if str(c).lower() in {"open", "high", "low", "close", "volume"}}
    df = df.rename(columns=rename_map)
    needed = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in df.columns]
    if len(needed) < 5:
        return None
    out = df[needed].apply(pd.to_numeric, errors="coerce").dropna()
    if out.empty:
        return None
    idx = pd.to_datetime(out.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    out.index = idx
    return out.sort_index()


def load(t):
    errors = []
    period = os.environ.get("PERIOD", "2y")
    try:
        import yfinance as yf
        for p in (period, "5y"):
            df = yf.download(t, period=p, interval="1d", auto_adjust=False, progress=False, threads=False)
            norm = _normalize_ohlcv(df)
            if norm is not None and len(norm) > 80:
                return norm, "Yahoo Finance"
            errors.append(f"yf({p}): {0 if norm is None else len(norm)}행")
    except Exception as e:
        errors.append(f"yf: {e}")
        print(t, "yfinance 실패:", e, file=sys.stderr)

    if t in ("^KS200", "^KS11") or t.endswith(".KS") or t.endswith(".KQ"):
        try:
            import FinanceDataReader as fdr
            fdr_sym = {"^KS200": "KS200", "^KS11": "KS11"}.get(t, t.split(".")[0])
            start = (pd.Timestamp.today() - pd.Timedelta(days=900)).strftime("%Y-%m-%d")
            df = fdr.DataReader(fdr_sym, start)
            norm = _normalize_ohlcv(df)
            if norm is not None and len(norm) > 80:
                return norm, "FinanceDataReader"
            errors.append(f"fdr({fdr_sym}): {0 if norm is None else len(norm)}행")
        except Exception as e:
            errors.append(f"fdr: {e}")
            print(t, "FinanceDataReader 실패:", e, file=sys.stderr)

    if "." in t or t.startswith("^"):
        raise RuntimeError("시세 조회 실패 | " + " / ".join(errors[-3:]))

    try:
        df = pd.read_csv(f"https://stooq.com/q/d/l/?s={t.lower()}.us&i=d", parse_dates=["Date"], index_col="Date")
        norm = _normalize_ohlcv(df)
        if norm is not None and len(norm) > 80:
            return norm.tail(500), "Stooq"
        errors.append(f"stooq: {0 if norm is None else len(norm)}행")
    except Exception as e:
        errors.append(f"stooq: {e}")
    raise RuntimeError("시세 조회 실패 | " + " / ".join(errors[-3:]))


def mid(d, n):
    s = d.tail(n)
    return (s.High.max() + s.Low.min()) / 2


def waves(d):
    """최근 60일 저점 A -> 고점 B -> 눌림 C -> 최고점 D 구조를 자동 탐색"""
    w = d.tail(60)
    iA = int(np.argmin(w.Low.values))
    seg = w.iloc[iA:]
    H, Lw = seg.High.values, seg.Low.values
    cm = np.maximum.accumulate(H)
    jc = int(np.argmax(cm - Lw))
    A, B, C = float(Lw[0]), float(cm[jc]), float(Lw[jc])
    iD = jc + int(np.argmax(H[jc:]))
    D = float(H[iD])
    dA, dD = seg.index[0], seg.index[iD]
    out = dict(A=A, pk=max(B, D), dA=dA, dD=dD, N=None, V=None, NT=None, E=None, prev=None)
    if jc > 0 and B > A and (B - C) / B >= 0.03:
        out.update(N=C + (B - A), V=B + (B - C), NT=C + (C - A), E=B + (B - A), prev=B if D > B * 1.001 else C)
    return out


def change_days(dA, dD):
    s = set()
    for d0 in (dA, dD):
        for n in (9, 17, 26, 33, 42):
            s.add((d0 + BD * (n - 1)).strftime("%Y-%m-%d"))
    return sorted(s)


def evaluate(t, d, asof=None):
    n = len(d)
    last = d.iloc[-1]
    p = float(last.Close)
    c, k = mid(d, 9), mid(d, 26)
    sub = d.iloc[: n - 26]
    cl = max((mid(sub, 9) + mid(sub, 26)) / 2, mid(sub, 52)) if n >= 79 else None
    w = d.resample("W-FRI").agg({"High": "max", "Low": "min"})
    wk = (w.High.tail(26).max() + w.Low.tail(26).min()) / 2
    wv = waves(d)
    pk, N, NT, prev = wv["pk"], wv["N"], wv["NT"], wv["prev"]
    H, O, C, V = d.High, d.Open, d.Close, d.Volume
    CD = change_days(wv["dA"], wv["dD"])
    td = asof or datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    dds = wv["dD"].strftime("%Y-%m-%d")
    a5 = False
    for x in [x for x in CD if dds < x < td]:
        idx = [i for i, ts in enumerate(d.index) if ts.strftime("%Y-%m-%d") >= x]
        if idx and idx[0] >= 1 and n >= idx[0] + 3 and H.iloc[idx[0]:idx[0] + 3].max() <= H.iloc[:idx[0]].max():
            a5 = True
    rg = last.High - last.Low
    avg = V.iloc[-21:-1].mean() if n >= 22 else 0
    a6 = bool(avg > 0 and last.Volume >= 2 * avg and rg > 0 and (last.High - max(last.Open, last.Close)) >= 0.4 * rg and last.Close < last.Open)
    a7 = bool(n >= 8 and C.iloc[-1] < C.iloc[-2] and all(C.iloc[j] > C.iloc[j - 1] for j in range(n - 7, n - 1)))
    b2 = bool(n >= 7 and last.High >= c * 0.99 and last.Close < c and last.High < H.iloc[n - 6:n - 1].max())
    c3 = bool(n >= 31 and mid(d, 26) <= mid(d.iloc[: n - 5], 26))
    old = d.iloc[-27] if n >= 27 else None
    d2 = bool(old is not None and last.Close <= max(old.Open, old.Close))
    m = C.rolling(20).mean(); sd = C.rolling(20).std(ddof=0); up = m + 2 * sd; lo = m - 2 * sd
    pb = ((C - lo) / (up - lo)).values; bw = ((up - lo) / m).values
    cl_, mv, uv, lv_ = C.values, m.values, up.values, lo.values
    g1 = bool(n >= 25 and uv[-1] < uv[-4])
    g2 = bool(n >= 30 and bw[-1] < 0.8 * np.nanmax(bw[-10:]))
    g3 = bool(n >= 25 and (cl_[-8:] >= 0.99 * uv[-8:]).sum() >= 3 and pb[-1] < 0.8)
    g4 = False
    if n >= 40:
        i1 = n - 30 + int(np.argmax(cl_[-30:])); lo0 = max(0, i1 - 60); prv = cl_[lo0:i1 - 3]
        if len(prv) >= 5:
            i0 = lo0 + int(np.argmax(prv))
            g4 = bool(n - 1 - i1 <= 5 and cl_[i1] >= cl_[i0] * 0.99 and not np.isnan(pb[i0]) and pb[i0] >= 0.8 and pb[i1] < pb[i0])
    g5 = bool(n >= 25 and cl_[-1] < mv[-1] and mv[-1] < mv[-4])
    g6 = bool(n >= 25 and lv_[-1] < lv_[-4] and cl_[-1] < mv[-1])
    f = lambda x: "n/a" if x is None else f"{x:.2f}"
    a4 = (p < N) if (N is not None and pk >= N) else (p <= pk * 0.96)
    G = [
        ("1단계 과열·고점 징후", 1, [
            ("a1", f"종가가 기준선({f(k)})보다 20% 이상 위", p / k - 1 >= 0.2),
            ("a2", f"종가가 전환선({f(c)})보다 10% 이상 위", p / c - 1 >= 0.1),
            ("a3", f"구름 상단({f(cl)})보다 50% 이상 위", cl is not None and p / cl - 1 >= 0.5),
            ("a4", f"N값({f(N)}) 도달 후 안착 실패 또는 미달 반락(고점 {f(pk)})", a4),
            ("a5", "변화일에 신고가 갱신 실패", a5),
            ("a6", "거래량 급증과 긴 윗꼬리 음봉", a6),
            ("a7", "6일 이상 연속 상승 뒤 첫 하락 마감", a7)]),
        ("2단계 1차 조정(전환선 이탈)", 2, [
            ("b1", f"종가가 전환선({f(c)}) 아래", p < c),
            ("b2", "전환선 반등이 막히고 고점이 낮아짐", b2),
            ("b3", f"종가가 NT값({f(NT)}) 아래", NT is not None and p < NT)]),
        ("3단계 의미 있는 조정(기준선 이탈)", 3, [
            ("c1", f"종가가 직전 고점/눌림 저점({f(prev)}) 아래", prev is not None and p < prev),
            ("c2", f"종가가 기준선({f(k)}) 아래", p < k),
            ("c3", "기준선이 횡보 또는 하락으로 바뀜", c3)]),
        ("4단계 호전 소멸", 3, [
            ("d1", "전환선이 기준선 아래로 내려감", c < k),
            ("d2", "후행스팬이 26일 전 주가 몸통 안이나 아래", d2),
            ("d3", f"종가가 주봉 기준선({f(wk)}) 아래", p < wk)]),
        ("5단계 구름·3역역전", 3, [
            ("e1", f"종가가 일봉 구름 상단({f(cl)}) 아래", cl is not None and p < cl),
            ("e2", "3역역전(전환<기준, 후행스팬 아래, 구름 아래)", bool(d2 and c < k and cl is not None and p < cl))]),
        ("6단계 볼린저밴드(20일·2σ) 기울기·%b", 2, [
            ("f1", "상단 밴드 기울기가 꺾여 하락", g1),
            ("f2", "밴드 폭 확대 뒤 수축(10일 최대의 80% 미만)", g2),
            ("f3", "밴드 워크 종료(상단 근처 3회 이상 마감 뒤 %b 0.8 미만)", g3),
            ("f4", "신고가인데 %b가 직전 고점 때보다 낮음(약세 다이버전스)", g4),
            ("f5", "20일 중심선 아래 마감, 중심선 기울기 하락", g5),
            ("f6", "하단 밴드 기울기 하락, 종가가 중심선 아래", g6)]),
    ]
    ov = {}
    for tok in os.environ.get("OVERRIDE", "").split(","):
        if "=" in tok:
            key, val = tok.split("=", 1)
            key = key.strip()
            if "." in key:
                tk, key = key.rsplit(".", 1)
                if tk.strip().upper() != t:
                    continue
            ov[key] = val.strip() == "1"
    levels = [(nm, v) for nm, v in [("N값", N), ("E값", wv["E"]), ("직전 신고가", pk), ("NT값", NT), ("V값", wv["V"]),
              ("전환선", c), ("직전 고점/눌림 저점", prev), ("기준선", k), ("주봉 기준선", wk), ("구름 상단", cl), ("상승 출발점", wv["A"])] if v is not None]
    upcoming = [x for x in CD if x >= td][:4]
    return dict(p=p, G=G, ov=ov, levels=levels, date=d.index[-1].strftime("%Y-%m-%d"), upcoming=upcoming)


def build(t, d, src):
    r = evaluate(t, d)
    score = mxs = 0
    S = {}
    body = []
    for name, w, items in r["G"]:
        body.append(f"■ {name} (항목당 {w}점)")
        for iid, text, on in items:
            if iid in r["ov"]:
                on, text = r["ov"][iid], text + " [수동]"
            mxs += w
            score += w if on else 0
            S[iid] = on
            body.append(f"{'🔴' if on else '⚪'} {text}")
        body.append("")
    st = STAGES[stage_idx(S, score)]
    lv = sorted(r["levels"], key=lambda x: -x[1])
    ladder = [f"  {n} {v:.2f} ({(v / r['p'] - 1) * 100:+.1f}%)" for n, v in lv]
    kst = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%m/%d %H:%M")
    head = [f"📉 {NAMES.get(t, t)} 일목 매도 체크리스트",
            f"👉현재가 {r['p']:.2f} (최근 일봉 {r['date']}, 장중이면 약 15분 지연 가능) · 출처 {src} · 발송 {kst} KST", "",
            f"점수 {score}/{mxs} → {st[1]}", st[2], "", "가격 사다리"] + ladder
    if r["upcoming"]:
        head += ["", "다가오는 변화일: " + ", ".join(r["upcoming"])]
    return "\n".join(head + [""] + body + ["본 콘텐츠는 교육·정보 제공 목적의 참고 자료이며 금융투자상품의 매매 권유 또는 투자자문 행위가 절대 아닙니다. 작성자 및 채널 운영자는 언급된 종목을 보유하고 있을 수도 있고 보유했다가 청산했을 수도 있고 보유한 사실 조차 없을 수 있으며, 외부 시세 데이터(지연·오류 가능)에 기반하므로 실제 체결가나 지표와 다를 수 있습니다. 제휴·협찬 또는 유료 프로모션이 포함된 경우 별도로 표기를 할 수도 하지 않을 수도 있으며 투자 책임은 전적으로 이용자에게 있습니다."]), score, st[1], r["p"]


def send(text):
    tok = os.environ["TG_TOKEN"].strip().strip('"').strip("'")
    if tok.lower().startswith("bot"):
        tok = tok[3:]
    chat = os.environ["TG_CHAT"].strip()
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data), timeout=30) as fh:
            print("telegram:", json.load(fh).get("ok"))
    except urllib.error.HTTPError as e:
        hint = {404: "TG_TOKEN이 잘못되었습니다(공백, bot 접두어, 재발급 전 토큰 확인).", 401: "TG_TOKEN이 만료되었거나 틀렸습니다.",
                400: "TG_CHAT(chat id)이 틀렸거나, 봇에게 먼저 메시지를 보내지 않았습니다."}.get(e.code, "")
        print(f"텔레그램 전송 실패 HTTP {e.code}: {e.read().decode()[:200]} {hint}", file=sys.stderr)
        sys.exit(1)


from gate import should_send


def main():
    kr = os.environ.get("MODE") == "kr"
    if not kr and not should_send():
        print("발송 시간대가 아니어서 건너뜁니다.")
        return
    kst = datetime.now(ZoneInfo("Asia/Seoul"))
    msgs, rows = [], []
    for t in TICKERS:
        try:
            df, src = load(t)
            if kr and df.index[-1].strftime("%Y-%m-%d") < kst.strftime("%Y-%m-%d") and kst.hour * 60 + kst.minute >= 570:
                print(t, "오늘 거래 데이터가 없어 건너뜁니다(휴장 가능).")
                continue
            m, sc, stg, p = build(t, df, src)
            msgs.append(m)
            rows.append(f"{NAMES.get(t, t)}  {p:.2f}  {sc}점  {stg}")
        except Exception as e:
            msgs.append(f"⚠️ {t} 체크리스트 실패: 시세를 받지 못했습니다. ({str(e)[:120]})")
            rows.append(f"{t}  조회 실패")
    if len(rows) > 1:
        msgs.insert(0, "📊 종목 요약\n" + "\n".join(rows))
    for m in msgs:
        print(m, "\n")
        if os.environ.get("DRY") != "1":
            send(m)


if __name__ == "__main__":
    main()
