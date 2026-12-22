"""
build_live_replay.py
=====================
OpenF1 API에서 이미 끝난 실제 레이스 하나를 내려받아, 흩어져 있는 시계열
(차량 텔레메트리 / 인터벌 / 트랙 순위 / 랩 섹터)을 프레임 단위로 합쳐
미리 계산된 "라이브 보드" 리플레이 파일(live_replay.json)을 만든다.

라이브 엔진(live.py)이 이 파일을 웹소켓으로 프레임 단위로 스트리밍하면, 프런트 라이브
보드에 전 차량의 속도/RPM/기어/갭/인터벌과 섹터별 색상(옐로/그린/퍼플)이
실제 F1 타이밍 타워처럼 표시된다.

왜 라이브 데이터가 아니라 끝난 레이스인가?
  라이브 텔레메트리는 실제 레이스 주말에만 흐르고 불안정하다.
  끝난 레이스(예: 바레인 2024)는 OpenF1에 모든 데이터가 영구 보존되므로
  개발·데모용 리플레이 소스로 안정적이다.

1회 실행:   python build_live_replay.py
"""

import json
import time
import requests
from datetime import datetime, timezone

BASE = "https://api.openf1.org/v1"

# ---- 리플레이할 레이스 -------------------------------------------------------
# 9472 = 바레인 GP 2024 본선. OpenF1에 전체 데이터가 남아있는 것을 확인함.
SESSION_KEY = 9472
# 레이스 중반의 그린 플래그 6분 구간.
WIN_START = "2024-03-02T15:20:00"
WIN_END   = "2024-03-02T15:26:00"
STEP = 0.5   # 프레임 간격(초) — 0.5초면 파일이 너무 커지지 않으면서 부드럽다

OUT_FILE = "live_replay.json"


def iso(s):
    """ISO-8601 문자열 -> epoch 초(float).

    OpenF1 타임스탬프는 UTC 기준. WIN_START/WIN_END 상수는 타임존 없이
    적었으므로, naive datetime은 로컬이 아닌 UTC로 간주해야 프레임 시각이
    데이터와 어긋나지 않는다.
    """
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def api(path, filters="", **params):
    """v1 엔드포인트 GET.

    OpenF1의 범위 필터는 `date>=값` / `date<=값` 형태의 원시 문법이라
    requests의 일반 파라미터 인코딩이 망가뜨린다. 그래서 범위 필터는
    미리 인코딩한 접미사(filters)로 넘긴다. (예: "&date%3E=2024-...")
    """
    q = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{BASE}/{path}?{q}{filters}"
    for attempt in range(6):
        r = requests.get(url, timeout=30)
        if r.status_code == 429:              # 레이트리밋: 물러났다가 재시도
            wait = (attempt + 1) * 8
            print(f"    429 레이트리밋, {wait}초 대기...")
            time.sleep(wait)
            continue
        if r.status_code == 404:              # OpenF1은 결과 0건이면 404를 준다
            return []
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"429 반복으로 포기: {url}")


def window(start, end):
    """미리 인코딩된 'date>=start & date<=end' 접미사 (%3E = '>', %3C = '<')."""
    return f"&date%3E={start}&date%3C={end}"


class Fill:
    """시간 오름차순 스트림의 forward-fill 조회.
    조회 시각은 반드시 단조 증가해야 한다(프레임이 시간순으로 전진하므로)."""
    def __init__(self, pairs):
        pairs = sorted(pairs, key=lambda p: p[0])
        self.times = [p[0] for p in pairs]
        self.vals = [p[1] for p in pairs]
        self.i = -1
        self.n = len(pairs)

    def at(self, t):
        while self.i + 1 < self.n and self.times[self.i + 1] <= t:
            self.i += 1
        return self.vals[self.i] if self.i >= 0 else None


class Lerp(Fill):
    """좌표 스트림의 선형 보간 조회. 조회 시각은 Fill 처럼 단조 증가해야 한다.

    좌표는 초당 3.7회쯤만 온다. 직전 표본을 그대로 쓰면 시속 300km 에서 실제보다 최대 20m
    뒤처지고 그 정도가 프레임마다 달라져서, 3D 온보드 화면에서 차가 울컥거린다."""
    MAX_GAP = 5.0       # 표본이 이보다 오래 비면(수신 끊김) 사이를 지어내지 않는다

    def at(self, t):
        a = super().at(t)
        j = self.i + 1
        if a is None or j >= self.n:
            return a
        t0, t1 = self.times[self.i], self.times[j]
        if not t0 < t1 <= t0 + self.MAX_GAP:
            return a
        k = (t - t0) / (t1 - t0)
        return tuple(u + (v - u) * k for u, v in zip(a, self.vals[j]))


def fmt_gap(g):
    if g is None:
        return "-"
    if isinstance(g, str):
        return g              # 예: "+1 LAP"
    if g == 0:
        return "LEADER"
    return f"+{g:.3f}"


def fmt_int(v, pos):
    if pos == 1 or v is None:
        return "—"       # 리더는 em dash
    if isinstance(v, str):
        return v
    return f"+{v:.3f}"


def track_outline(loc_raw, laps, t_start, t_end):
    """구간 안에서 '완주한 랩 하나'의 좌표 궤적으로 서킷 외곽선 [[x,y,z],...] 을 만든다.

    한 랩을 온전히 돌면 트랙 모양이 그대로 그려진다. 가장 빠른 랩을 고르는 이유: 피트에 들른
    랩을 쓰면 외곽선이 피트레인으로 지나간다. 첫 점은 랩이 시작되는 곳(스타트 라인)이다.
    적당한 랩이 없으면(구간이 한 랩보다 짧은 등) 빈 리스트를 반환한다."""
    done = sorted((lp for lp in laps
                   if lp.get("driver_number") in loc_raw and lp.get("date_start")
                   and lp.get("lap_duration") and not lp.get("is_pit_out_lap")),
                  key=lambda lp: lp["lap_duration"])
    for lp in done:
        a = iso(lp["date_start"])
        b = a + lp["lap_duration"]
        if a < t_start or b > t_end:      # 구간을 벗어난 랩은 좌표가 없다
            continue
        pts = [p for t, p in loc_raw[lp["driver_number"]] if a <= t <= b]
        if len(pts) < max(50, lp["lap_duration"] * 2):      # 수신이 끊긴 랩은 모양이 빈다
            continue
        stride = max(1, len(pts) // 500)
        return [[round(v) for v in p] for p in pts[::stride]]
    return []


COMPOUND_LETTER = {"SOFT": "S", "MEDIUM": "M", "HARD": "H", "INTERMEDIATE": "I", "WET": "W"}


def tyre_changes(stints, laps, t_start):
    """OpenF1 stints + laps → {번호(문자열): [[구간 시작 기준 초, 컴파운드 글자], ...]} (시간 순).

    스틴트는 랩 번호로만 주어져서, 그 스틴트의 첫 랩이 시작된 시각을 laps 에서 찾아 초로 바꾼다.
    1랩에서 시작한 스틴트는 출발 전부터 끼고 있던 타이어라 0초로 두고, 구간이 시작되기 전에
    갈아 끼운 타이어도 0초부터 표시한다. 컴파운드를 모르는 스틴트와 시작 시각을 알 수 없는
    스틴트는 뺀다(지어내지 않는다).
    3D 온보드가 타이어 옆면의 색 띠와 화면의 타이어 표시에 쓴다."""
    lap_start = {}
    for lp in laps:
        n, k, ds = lp.get("driver_number"), lp.get("lap_number"), lp.get("date_start")
        if n is not None and isinstance(k, int) and ds:
            lap_start[(n, k)] = iso(ds)
    out = {}
    for st in sorted(stints, key=lambda x: (x.get("driver_number") or 0, x.get("stint_number") or 0)):
        n, k = st.get("driver_number"), st.get("lap_start")
        letter = COMPOUND_LETTER.get((st.get("compound") or "").upper())
        if n is None or not letter:
            continue
        t = lap_start.get((n, k))
        if isinstance(k, int) and k <= 1:      # 1랩은 시작 시각이 비어 있기도 하다
            t = t_start
        if t is None:
            continue
        t = round(max(0.0, t - t_start), 1)
        row = out.setdefault(str(n), [])
        if row and t <= row[-1][0]:
            if t == 0.0:                       # 구간 시작 전에 이미 갈아 끼웠다 → 이것이 지금 타이어
                row[:] = [[0.0, letter]]
            continue                           # 그 밖에 순서가 뒤집힌 기록은 믿지 않는다
        if not row or row[-1][1] != letter:    # 같은 컴파운드로 갈아 끼운 것은 색이 그대로다
            row.append([t, letter])
    return out


def build_replay(session_key, win_start, win_end, step, out_file, label):
    """세션의 지정 구간을 내려받아 리플레이 JSON 하나로 합친다.

    바레인 폴백(main)과 최근 레이스 녹화 생성(build_recordings.py)이
    같이 쓴다. {session, session_key, step, drivers, track, tyres, frames, ...} 를
    out_file에 저장하고 (프레임 수, 드라이버 수)를 반환한다."""
    t_start = iso(win_start)
    t_end = iso(win_end)
    print(f"[1/7] 세션 {session_key} 드라이버 목록 조회...")
    drivers_raw = api("drivers", session_key=session_key)
    drivers = {}
    for d in drivers_raw:
        n = d["driver_number"]
        drivers[str(n)] = {
            "acronym": d.get("name_acronym") or str(n),
            "name": d.get("full_name") or d.get("name_acronym") or str(n),
            "team": d.get("team_name") or "",
            "color": (d.get("team_colour") or "888888"),
        }
    nums = sorted(int(k) for k in drivers.keys())
    print(f"      -> 드라이버 {len(nums)}명")

    # ---- car_data (드라이버별 1요청, 구간 필터) ----------------------------
    car = {}
    for i, n in enumerate(nums, 1):
        print(f"[2/7] car_data {i}/{len(nums)} (드라이버 {n}) ...")
        rows = api("car_data", filters=window(win_start, win_end),
                   session_key=session_key, driver_number=n)
        pairs = [(iso(r["date"]), (r["speed"], r["rpm"], r.get("n_gear", 0)))
                 for r in rows]
        car[n] = Fill(pairs)
        time.sleep(0.25)   # 공개 API 레이트리밋 완화

    # ---- location (트랙 위 x/y/z 좌표, 드라이버별 1요청) -------------------
    # 서킷 맵에 드라이버 점을 찍는 용도. (0,0)은 '수신 없음' 표본이라 버린다.
    loc_raw = {}
    for i, n in enumerate(nums, 1):
        print(f"[3/7] location {i}/{len(nums)} (드라이버 {n}) ...")
        rows = api("location", filters=window(win_start, win_end),
                   session_key=session_key, driver_number=n)
        loc_raw[n] = [(iso(r["date"]), (r["x"], r["y"], r.get("z") or 0)) for r in rows
                      if r.get("x") is not None and r.get("y") is not None
                      and not (r["x"] == 0 and r["y"] == 0)]
        time.sleep(0.25)
    loc = {n: Lerp(list(v)) for n, v in loc_raw.items()}

    # ---- intervals (전체 드라이버, 구간 필터) ------------------------------
    print("[4/7] intervals ...")
    iv_rows = api("intervals", filters=window(win_start, win_end),
                  session_key=session_key)
    iv = {n: [] for n in nums}
    for r in iv_rows:
        n = r["driver_number"]
        if n in iv:
            iv[n].append((iso(r["date"]), (r.get("gap_to_leader"), r.get("interval"))))
    iv = {n: Fill(v) for n, v in iv.items()}

    # ---- position (구간 시작 전 기준값이 필요해서 세션 전체 조회) ----------
    print("[5/7] position + laps ...")
    pos_rows = api("position", filters=f"&date%3C={win_end}",
                   session_key=session_key)
    pos = {n: [] for n in nums}
    for r in pos_rows:
        n = r["driver_number"]
        if n in pos:
            pos[n].append((iso(r["date"]), r["position"]))
    pos = {n: Fill(v) for n, v in pos.items()}

    # ---- laps -> 섹터별 색상 이벤트 ----------------------------------------
    laps = api("laps", session_key=session_key)
    events = []   # (완료 시각, 드라이버, 섹터 인덱스 0..2, 소요 시간)
    for lp in laps:
        n = lp.get("driver_number")
        ds = lp.get("date_start")
        if n not in pos or not ds:
            continue
        t0 = iso(ds)
        s1 = lp.get("duration_sector_1")
        s2 = lp.get("duration_sector_2")
        s3 = lp.get("duration_sector_3")
        if s1:
            events.append((t0 + s1, n, 0, s1))
        if s1 and s2:
            events.append((t0 + s1 + s2, n, 1, s2))
        if lp.get("lap_duration"):
            events.append((t0 + lp["lap_duration"], n, 2, s3 or 0))

    # 섹터 완료 시각 순서대로 퍼플/그린/옐로 판정.
    events.sort(key=lambda e: e[0])
    session_best = [None, None, None]
    personal_best = {n: [None, None, None] for n in nums}
    color_events = {n: [] for n in nums}   # (시각, 섹터 인덱스, 색상)
    for t, n, s, dur in events:
        if not dur or dur <= 0:
            continue
        colour = "yellow"
        if session_best[s] is None or dur < session_best[s]:
            colour = "purple"
            session_best[s] = dur
            personal_best[n][s] = dur
        elif personal_best[n][s] is None or dur <= personal_best[n][s]:
            colour = "green"
            personal_best[n][s] = dur
        color_events[n].append((t, s, colour))

    # 섹터별 이벤트를 forward-fill 가능한 "3색 상태" 스트림으로 변환.
    sect = {}
    for n in nums:
        state = [None, None, None]
        stream = []
        for t, s, colour in sorted(color_events[n], key=lambda e: e[0]):
            state = list(state)
            state[s] = colour
            stream.append((t, tuple(state)))
        sect[n] = Fill(stream)

    # ---- 타이어 컴파운드(스틴트) --------------------------------------------
    # 없어도 다시보기는 되므로, 받지 못하면 비워 둔다.
    try:
        tyres = tyre_changes(api("stints", session_key=session_key), laps, t_start)
    except Exception as e:
        print(f"      -> 스틴트(타이어) 조회 실패, 타이어 표시 없이 진행: {e}")
        tyres = {}

    # ---- 서킷 외곽선 --------------------------------------------------------
    track = track_outline(loc_raw, laps, t_start, t_end)
    print(f"      -> 서킷 외곽선 {len(track)}점" if track
          else "      -> 서킷 외곽선 생성 불가(구간 내 완주 랩 없음)")

    # ---- 레이스 컨트롤 메시지 + 팀 라디오 ----------------------------------
    # 리플레이 타임라인에 깃발/SC 배너와 무전 재생 마커를 얹는 용도.
    # t는 프레임과 같은 '구간 시작 기준 상대 초'로 저장한다.
    print("[6/7] race_control + team_radio ...")
    rc_rows = api("race_control", filters=window(win_start, win_end),
                  session_key=session_key)
    race_control = sorted(
        [{"t": round(iso(r["date"]) - t_start, 1),
          "flag": r.get("flag"), "category": r.get("category"),
          "num": r.get("driver_number"), "msg": r.get("message") or ""}
         for r in rc_rows if r.get("date") and r.get("message")],
        key=lambda m: m["t"])
    radio_rows = api("team_radio", filters=window(win_start, win_end),
                     session_key=session_key)
    radio = sorted(
        [{"t": round(iso(r["date"]) - t_start, 1),
          "num": r["driver_number"], "url": r["recording_url"]}
         for r in radio_rows if r.get("date") and r.get("recording_url")],
        key=lambda m: m["t"])
    print(f"      -> 메시지 {len(race_control)}건, 라디오 {len(radio)}건")

    # ---- 프레임 조립 --------------------------------------------------------
    print("[7/7] 프레임으로 병합 중...")
    frames = []
    t = t_start
    while t <= t_end:
        cars = []
        for n in nums:
            cd = car[n].at(t) or (0, 0, 0)
            gi = iv[n].at(t) or (None, None)
            p = pos[n].at(t)
            sc = sect[n].at(t) or (None, None, None)
            xy = loc[n].at(t)
            cars.append({
                "num": n,
                "pos": p,
                "speed": cd[0],
                "rpm": cd[1],
                "gear": cd[2],
                "gap": fmt_gap(gi[0]),
                "int": fmt_int(gi[1], p if p else 99),
                "s1": sc[0], "s2": sc[1], "s3": sc[2],
                "x": round(xy[0]) if xy else None,
                "y": round(xy[1]) if xy else None,
                "_sort": p if p is not None else (
                    999 + (gi[0] if isinstance(gi[0], (int, float)) else 0)),
            })
        cars.sort(key=lambda c: c["_sort"])
        for c in cars:
            del c["_sort"]
        frames.append({"t": round(t - t_start, 1), "cars": cars})
        t += step

    out = {
        "session": label,
        "session_key": session_key,
        "step": step,
        "drivers": drivers,
        "track": track,        # 서킷 외곽선 [[x,y,z],...] — 서킷 맵과 3D 온보드용
        "tyres": tyres,        # 타이어 컴파운드 {번호: [[t, "S|M|H|I|W"], ...]} — 3D 온보드용
        "race_control": race_control,   # 깃발·SC·페널티 메시지 [{t,flag,category,num,msg}]
        "radio": radio,                 # 팀 라디오 [{t,num,url}] — 슬라이더 마커에서 재생
        "frames": frames,
    }
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"완료 -> {out_file}: {len(frames)} 프레임, 차량 {len(nums)}대")
    return len(frames), len(nums)


def main():
    build_replay(SESSION_KEY, WIN_START, WIN_END, STEP, OUT_FILE,
                 "Bahrain GP 2024 · Race (replay)")
    print("서버 재시작:  python -m uvicorn server:app --reload")


if __name__ == "__main__":
    main()
