#!/usr/bin/env python3
"""일목균형표 매도 체크리스트 -> 텔레그램 (종목 자유 변경).
환경변수: TG_TOKEN, TG_CHAT(필수) / TICKERS(예: BB,NOK,005930.KS,KOSPI200) / OVERRIDE(예: a5=1,BB.c3=0)
          ONLY_CHANGED=1(직전 실행과 달라진 종목만 발송) / CHANGE_STEP(점수 변화 알림 기준, 기본 3)
          SKIP_CLOSED=1 / FORCE=1 / DRY=1(전송·저장 없이 출력) / CACHE_DIR(기본 .cache_ichimoku)
"""
import os, sys, json, time, urllib.error, urllib.request, urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar
from pandas.tseries.offsets import CustomBusinessDay

TICKERS = [t.strip().upper() for t in (os.environ.get("TICKERS") or os.environ.get("TICKER") or "BB").split(",") if t.strip()]
BD = CustomBusinessDay(calendar=USFederalHolidayCalendar())
CACHE = os.environ.get("CACHE_DIR", ".cache_ichimoku")
KEYS = ("b1", "c1", "c2", "d1", "d2", "e1", "e2", "f5")  # 변화 알림에 쓰는 핵심 신호
DISCLAIMER = ("본 콘텐츠는 교육·정보 제공 목적의 참고 자료이며 금융투자상품의 매매 권유 또는 투자자문 행위가 절대 아닙니다. "
              "작성자 및 채널 운영자는 언급된 종목을 보유하고 있을 수도 있고 보유했다가 청산했을 수도 있고 보유한 사실 조차 없을 수 있으며, "
              "외부 시세 데이터(지연·오류 가능)에 기반하므로 실제 체결가나 지표와 다를 수 있습니다. "
              "제휴·협찬 또는 유료 프로모션이 포함된 경우 별도로 표기를 할 수도 하지 않을 수도 있으며 투자 책임은 전적으로 이용자에게 있습니다.")
STAGES = [
    (0, "🟢 보유, 추세 유지", "구조 이상이 없는 구간입니다. 이격이 크면 손절 가격을 올려 둡니다."),
    (0, "🟡 경계", "신규 추격은 피하고 수익을 보호할 가격을 정해 둡니다."),
    (0, "🟠 분할 매도 검토", "기준선 등 의미 있는 조정 신호입니다. 보유분 일부 정리를 검토합니다."),
    (0, "🔴 정리 검토", "3역 중 2역 이상 역전(구조 붕괴)입니다. 대부분 정리하는 쪽으로 점검합니다."),
]


def stage_idx(S, score):
    """단계 판정: 점수 합계가 아니라 일목 구조(이론)를 기준으로 판정"""
    n3 = sum(bool(S.get(k)) for k in ("d1", "d2", "e1"))
    lvl = 0
    if S.get("b1") or score >= 4:
        lvl = 1
    if S.get("c2") or (S.get("b1") and (S.get("c1") or S.get("f5"))):
        lvl = 2
    if S.get("e2") or (S.get("c2") and n3 >= 2):
        lvl = 3
    return lvl


ALIAS = {"KOSPI": "^KS11", "KOSPI11": "^KS11", "KS11": "^KS11", "종합주가지수": "^KS11", "코스피": "^KS11",
         "KOSPI200": "^KS200", "KOSPI200F": "^KS200", "K200": "^KS200", "K200F": "^KS200", "코스피200": "^KS200", "코스피200선물": "^KS200"}
NAMES = {"^KS11": "KOSPI 종합주가지수(현물)", "^KS200": "KOSPI200(현물 지수, 선물 대용)"}
TICKERS = [ALIAS.get(t, t) for t in TICKERS]


def is_kr(t):
    return t.startswith("^KS") or t.endswith((".KS", ".KQ"))


def _normalize_ohlcv(df):
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns={c: str(c).capitalize() for c in df.columns if str(c).lower() in {"open", "high", "low", "close", "volume"}})
    if any(c not in df.columns for c in ("Open", "High", "Low", "Close", "Volume")):
        return None
    out = df[["Open", "High", "Low", "Close", "Volume"]].apply(pd.to_numeric, errors="coerce").dropna()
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
            norm = _normalize_ohlcv(yf.download(t, period=p, interval="1d", auto_adjust=False, progress=False, threads=False))
            if norm is not None and len(norm) > 80:
                return norm, "Yahoo Finance"
            errors.append(f"yf({p}): {0 if norm is None else len(norm)}행")
    except Exception as e:
        errors.append(f"yf: {e}")
    if is_kr(t):
        try:
            import FinanceDataReader as fdr
            sym = {"^KS200": "KS200", "^KS11": "KS11"}.get(t, t.split(".")[0])
            norm = _normalize_ohlcv(fdr.DataReader(sym, (pd.Timestamp.today() - pd.Timedelta(days=900)).strftime("%Y-%m-%d")))
            if norm is not None and len(norm) > 80:
                return norm, "FinanceDataReader"
            errors.append(f"fdr({sym}): {0 if norm is None else len(norm)}행")
        except Exception as e:
            errors.append(f"fdr: {e}")
    if "." not in t and not t.startswith("^"):
        try:
            norm = _normalize_ohlcv(pd.read_csv(f"https://stooq.com/q/d/l/?s={t.lower()}.us&i=d", parse_dates=["Date"], index_col="Date"))
            if norm is not None and len(norm) > 80:
                return norm.tail(500), "Stooq"
            errors.append(f"stooq: {0 if norm is None else len(norm)}행")
        except Exception as e:
            errors.append(f"stooq: {e}")
    raise RuntimeError("시세 조회 실패 | " + " / ".join(errors[-3:]))


# ---- 캐시·상태 (GitHub Actions Cache로 실행 간 유지) ----
def _cpath(t):
    return os.path.join(CACHE, t.replace("^", "_").replace(".", "_") + ".csv")


def cache_save(t, df):
    try:
        os.makedirs(CACHE, exist_ok=True)
        df.tail(400).to_csv(_cpath(t))
    except Exception as e:
        print("캐시 저장 실패:", e, file=sys.stderr)


def cache_load(t):
    try:
        return _normalize_ohlcv(pd.read_csv(_cpath(t), index_col=0, parse_dates=True))
    except Exception:
        return None


def state_load():
    try:
        with open(os.path.join(CACHE, "state.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def state_save(s):
    try:
        os.makedirs(CACHE, exist_ok=True)
        with open(os.path.join(CACHE, "state.json"), "w", encoding="utf-8") as fh:
            json.dump(s, fh, ensure_ascii=False)
    except Exception as e:
        print("상태 저장 실패:", e, file=sys.stderr)


# ---- 계산 ----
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
    out = dict(A=A, pk=max(B, D), dA=seg.index[0], dD=seg.index[iD], N=None, V=None, NT=None, E=None, prev=None)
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
    H, C, V = d.High, d.Close, d.Volume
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
    regime = "데이터 부족"
    if n >= 40 and not np.isnan(mv[-6]):
        slope = mv[-1] / mv[-6] - 1
        narrow = bw[-1] <= np.nanpercentile(bw[-120:], 25)
        regime = "횡보·박스 가능성(기준선 이탈 신호 오탐 주의)" if narrow and abs(slope) < 0.01 else ("상승 추세" if slope > 0 and cl_[-1] > mv[-1] else ("하락 추세" if slope < 0 and cl_[-1] < mv[-1] else "중립"))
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
    return dict(p=p, G=G, ov=ov, levels=levels, date=d.index[-1].strftime("%Y-%m-%d"), upcoming=upcoming, regime=regime)


def data_note(t, date, src):
    """시장 기준일 표기와 데이터 신뢰도"""
    tz = "Asia/Seoul" if is_kr(t) else "America/New_York"
    now = datetime.now(ZoneInfo(tz))
    today = now.strftime("%Y-%m-%d")
    lag = date < today
    hm = now.hour * 60 + now.minute
    session = now.weekday() < 5 and ((540 <= hm <= 960) if is_kr(t) else (570 <= hm <= 990))
    note = "전 거래일 종가 기준(휴장·장 시작 전·지연)" if lag else "당일 시세 반영(장중이면 잠정)"
    if src.startswith("⚠️"):
        conf = "낮음(캐시 데이터)"
    elif src != "Yahoo Finance" or (lag and session):
        conf = "보통(대체 출처 또는 당일 데이터 지연)"
    else:
        conf = "높음"
    return note, conf


def build(t, d, src, st=None):
    r = evaluate(t, d)
    st = st or {}
    prev_streak = st.get("prev", {}) if st.get("date") == r["date"] else st.get("cur", {})
    score = mxs = 0
    S, cur, body = {}, {}, []
    for name, w, items in r["G"]:
        body.append(f"■ {name} (항목당 {w}점)")
        for iid, text, on in items:
            if iid in r["ov"]:
                on, text = r["ov"][iid], text + " [수동]"
            mxs += w
            score += w if on else 0
            S[iid] = on
            cur[iid] = prev_streak.get(iid, 0) + 1 if on else 0
            tail = f" ({cur[iid]}일째)" if on and cur[iid] >= 2 else ""
            body.append(f"{'🔴' if on else '⚪'} {text}{tail}")
        body.append("")
    idx = stage_idx(S, score)
    stg = STAGES[idx]
    lv = sorted(r["levels"], key=lambda x: -x[1])
    ladder = [f"  {n} {v:.2f} ({(v / r['p'] - 1) * 100:+.1f}%)" for n, v in lv]
    kst = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%m/%d %H:%M")
    note, conf = data_note(t, r["date"], src)
    head = [f"📉 {NAMES.get(t, t)} 일목 매도 체크리스트",
            f"👉현재가 {r['p']:.2f} · 기준일 {r['date']} · {note}",
            f"출처 {src} · 데이터 신뢰도 {conf} · 발송 {kst} KST", "",
            f"점수 {score}/{mxs} ({score * 100 // mxs}%) → {stg[1]}", stg[2]]
    if idx >= 2 and conf.startswith("낮음"):
        head.append("※ 캐시 데이터 기준이라 실제 시세를 확인한 뒤 판단하세요.")
    head += ["", f"시장 상태: {r['regime']}", "", "가격 사다리"] + ladder
    if r["upcoming"]:
        head += ["", "다가오는 변화일: " + ", ".join(r["upcoming"])]
    msg = "\n".join(head + [""] + body + [DISCLAIMER])
    info = dict(date=r["date"], prev=prev_streak, cur=cur, stage=idx, score=score, key=sorted(k for k in KEYS if S.get(k)))
    return msg, score, stg[1], r["p"], info


def chunks(text, limit=3800):
    """문단 단위로 쪼개 순차 발송(절단 방지)"""
    out, buf = [], ""
    for para in text.split("\n\n"):
        while len(para) > limit:
            cut = para.rfind("\n", 0, limit)
            cut = cut if cut > 0 else limit
            if buf:
                out.append(buf.strip())
                buf = ""
            out.append(para[:cut].strip())
            para = para[cut:].lstrip("\n")
        if buf and len(buf) + len(para) + 2 > limit:
            out.append(buf.strip())
            buf = ""
        buf += para + "\n\n"
    if buf.strip():
        out.append(buf.strip())
    return [x for x in out if x]


def send(text):
    tok = os.environ["TG_TOKEN"].strip().strip('"').strip("'")
    if tok.lower().startswith("bot"):
        tok = tok[3:]
    chat = os.environ["TG_CHAT"].strip()
    api = os.environ.get("TG_API", "https://api.telegram.org")
    for part in chunks(text):
        data = urllib.parse.urlencode({"chat_id": chat, "text": part}).encode()
        for attempt in range(3):  # 일시적 네트워크·서버 오류는 재시도
            try:
                with urllib.request.urlopen(urllib.request.Request(f"{api}/bot{tok}/sendMessage", data=data), timeout=30) as fh:
                    print("telegram:", json.load(fh).get("ok"))
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                hint = {404: "TG_TOKEN이 잘못되었습니다(공백, bot 접두어, 재발급 전 토큰 확인).", 401: "TG_TOKEN이 만료되었거나 틀렸습니다.",
                        400: "TG_CHAT(chat id)이 틀렸거나, 봇에게 먼저 메시지를 보내지 않았습니다."}.get(e.code, "")
                print(f"텔레그램 전송 실패 HTTP {e.code}: {e.read().decode()[:200]} {hint}", file=sys.stderr)
                sys.exit(1)
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                print(f"텔레그램 연결 실패: {e}", file=sys.stderr)
                sys.exit(1)


from gate import should_send, should_send_kr


def main():
    legacy_kr = os.environ.get("MODE") == "kr"
    force = os.environ.get("FORCE") == "1" or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    dry = os.environ.get("DRY") == "1"
    ok_us, ok_kr = should_send(), should_send_kr()
    targets = [t for t in TICKERS if (ok_kr if (legacy_kr or is_kr(t)) else ok_us)]  # 종목별로 자기 시장 일정·휴장일 적용
    if not targets:
        print("발송 시간대·휴장일이 아니어서 건너뜁니다.")
        return
    only = os.environ.get("ONLY_CHANGED") == "1" and not force
    step = int(os.environ.get("CHANGE_STEP") or 3)
    kst = datetime.now(ZoneInfo("Asia/Seoul"))
    state = state_load()
    msgs, rows = [], []
    for t in targets:
        try:
            try:
                df, src = load(t)
                if not dry:
                    cache_save(t, df)
            except Exception:
                cdf = cache_load(t)
                if cdf is None:
                    raise
                df, src = cdf, f"⚠️캐시 Fallback(마지막 수신 {cdf.index[-1]:%Y-%m-%d})"
            if is_kr(t) and src == "Yahoo Finance" and df.index[-1].strftime("%Y-%m-%d") < kst.strftime("%Y-%m-%d") and kst.hour * 60 + kst.minute >= 630:  # 달력이 거래일이라 했는데 개장 90분 뒤에도 오늘 일봉이 없으면 임시휴장 가능성
                print(t, "오늘 거래 데이터가 없어 건너뜁니다(휴장 가능).")
                continue
            old = state.get(t)
            m, sc, stg, p, info = build(t, df, src, old)
            changed = old is None or info["stage"] != old.get("stage") or info["key"] != old.get("key") or abs(info["score"] - old.get("score", 0)) >= step
            state[t] = info
            if only and not changed:
                print(t, "변화 없음 - 발송 생략")
                continue
            if old is not None and changed:
                m = f"🔔 변화: {STAGES[old.get('stage', 0)][1]} → {stg} (점수 {old.get('score', 0)} → {sc})\n\n" + m
            msgs.append(m)
            rows.append(f"{NAMES.get(t, t)}  {p:.2f}  {sc}점  {stg}")
        except Exception as e:
            msgs.append(f"⚠️ {t} 체크리스트 실패: 시세를 받지 못했습니다. ({str(e)[:120]})")
            rows.append(f"{t}  조회 실패")
    if not dry:
        state_save(state)
    if len(rows) > 1:
        msgs.insert(0, "📊 종목 요약\n" + "\n".join(rows))
    for m in msgs:
        print(m, "\n")
        if not dry:
            send(m)


if __name__ == "__main__":
    main()
