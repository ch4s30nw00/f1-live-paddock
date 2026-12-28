"""라이브 타이밍 엔진.

백그라운드 태스크 하나(live_engine)가 전체 상태를 관리한다:
  세션 자동감지 → 라이브 폴링 → 전체 보드 방송
    → 세션 종료 후 OpenF1 백필로 다시보기 생성
    → 세션이 없으면 최근 다시보기 재생

보드 데이터는 두 군데서 온다. OpenF1 을 폴링해 조립하거나(_build_live_board),
F1 공식 SignalR 피드(f1feed.py)가 받아 둔 것을 꺼낸다. 피드가 살아 있으면 그쪽이 먼저다.

모듈 경계:
  - 녹화 파일을 고르고 지우는 일은 replay.py 가 한다.
  - 일정은 server.py 가 갖고 있다. start() 로 '읽는 방법'만 넘겨받아서
    이 모듈은 server 를 역참조하지 않는다.
  - server.py 는 router 를 등록하고 start() 를 부르기만 한다.
"""
import asyncio
import time as _time
from datetime import timedelta

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

import replay
from community import _current_user
from log_config import get_logger
from openf1 import _get, _utcnow, _stamp, _epoch   # OpenF1 호출·시간 헬퍼(공용)

log = get_logger(__name__)
router = APIRouter()

# F1 공식 SignalR 피드 (FastF1) — 라이브 중 OpenF1 401 우회용
try:
    from f1feed import FEED
except Exception as _e:
    log.warning("f1feed 로드 실패(FastF1 미설치?): %s", _e)
    FEED = None

# 세션 종료 후 다시보기 백필용
try:
    from build_recordings import backfill_race
except Exception as _e:
    log.warning("build_recordings 로드 실패: %s", _e)
    backfill_race = None

LIVE_POLL_SEC = 3.0             # 라이브일 때 폴링/방송 주기(초)
IDLE_CHECK_SEC = 20.0          # 유휴(리플레이) 중 라이브 세션 확인 주기(초)
STALE_SEC = 300.0             # 이만큼 데이터가 끊기면 세션 종료로 판단(연기·연장 흡수)
BACKFILL_DELAY_SEC = 600        # 세션 종료 후 첫 백필 시도까지 대기(초)
BACKFILL_RETRY_SEC = 600        # OpenF1에 데이터가 아직 없을 때 재시도 간격(초)
BACKFILL_MAX_TRIES = 12         # 재시도 상한 — 약 2시간 기다려도 없으면 포기

# --- 서버 공유 상태 ----------------------------------------------------------
CLIENTS = set()                 # 접속 중인 웹소켓들
STATE = {
    "mode": "replay",           # "live" | "replay"
    "session": "",
    "session_key": None,
    "session_start": None,      # 라이브 세션 시작 epoch(경과시간 계산용)
    "drivers": {},              # num(str) -> {acronym, name, team, color}
    "cars": [],                 # 마지막 보드(신규 접속자에게 즉시 전송)
}


# --- 포맷 헬퍼 (OpenF1 호출·시간 헬퍼는 openf1.py 로 분리) --------------------
def _fmt_gap(g):
    if g is None: return "-"
    if isinstance(g, str): return g
    if g == 0: return "LEADER"
    return f"+{g:.3f}"

def _fmt_int(v, pos):
    if pos == 1 or v is None: return "—"
    if isinstance(v, str): return v
    return f"+{v:.3f}"

def _latest_by(rows, key="driver_number", datekey="date"):
    """시간이 섞인 행 목록에서 드라이버별 '가장 최근' 행만 남깁니다."""
    out = {}
    for r in rows:
        k = r.get(key)
        if k is None:
            continue
        if k not in out or (r.get(datekey, "") > out[k].get(datekey, "")):
            out[k] = r
    return out

def _sector_colors(laps):
    """완주한 랩들을 시간순으로 훑어 섹터별 퍼플/그린/옐로 판정 -> {num: (s1,s2,s3)}."""
    events = []
    for lp in laps:
        n = lp.get("driver_number"); ds = lp.get("date_start")
        if n is None or not ds:
            continue
        t0 = _epoch(ds)
        s1 = lp.get("duration_sector_1"); s2 = lp.get("duration_sector_2"); s3 = lp.get("duration_sector_3")
        if s1: events.append((t0 + s1, n, 0, s1))
        if s1 and s2: events.append((t0 + s1 + s2, n, 1, s2))
        if lp.get("lap_duration"): events.append((t0 + lp["lap_duration"], n, 2, s3 or 0))
    events.sort(key=lambda e: e[0])
    sb = [None, None, None]; pb = {}; st = {}
    for t, n, s, dur in events:
        if not dur or dur <= 0:
            continue
        pb.setdefault(n, [None, None, None]); st.setdefault(n, [None, None, None])
        if sb[s] is None or dur < sb[s]:
            col = "purple"; sb[s] = dur; pb[n][s] = dur
        elif pb[n][s] is None or dur <= pb[n][s]:
            col = "green"; pb[n][s] = dur
        else:
            col = "yellow"
        st[n][s] = col
    return {n: tuple(v) for n, v in st.items()}


# --- 세션 감지 & 라이브 보드 조립 --------------------------------------------
def _fetch_latest_session():
    s = _get("sessions", {"session_key": "latest"})
    return (s[0] if isinstance(s, list) else s) if s else None

def _load_drivers(sk):
    out = {}
    for d in _get("drivers", {"session_key": sk}):
        n = d.get("driver_number")
        if n is None:
            continue
        out[str(n)] = {
            "acronym": d.get("name_acronym") or str(n),
            "name": d.get("full_name") or str(n),
            "team": d.get("team_name") or "",
            "color": d.get("team_colour") or "888888",
        }
    return out

_laps_cache = {"t": 0.0, "colors": {}}   # 섹터색은 15초마다만 갱신
_prev_cars = {}                          # 샘플 빠진 드라이버는 직전 값 유지

def _build_live_board(sk, drivers):
    """(cars, fresh) 반환. fresh=최근 표본이 실제로 들어왔는지(라이브 여부 판단용)."""
    now = _utcnow()
    hi = _stamp(now + timedelta(seconds=2))   # 상한 시각(살짝 여유) — 미래/주차샘플 배제
    car = _get("car_data", {"session_key": sk}, date_after=_stamp(now - timedelta(seconds=15)), date_before=hi)
    iv  = _get("intervals", {"session_key": sk}, date_after=_stamp(now - timedelta(seconds=45)), date_before=hi)
    pos = _get("position", {"session_key": sk}, date_after=_stamp(now - timedelta(minutes=10)), date_before=hi)
    loc = _get("location", {"session_key": sk}, date_after=_stamp(now - timedelta(seconds=15)), date_before=hi)
    fresh = bool(car) or bool(iv)
    lc = _latest_by(car); li = _latest_by(iv); lp = _latest_by(pos); ll = _latest_by(loc)

    if _time.time() - _laps_cache["t"] > 15:
        try:
            _laps_cache["colors"] = _sector_colors(_get("laps", {"session_key": sk}))
            _laps_cache["t"] = _time.time()
        except Exception:
            pass
    colors = _laps_cache["colors"]

    cars = []
    for numstr in drivers:
        n = int(numstr)
        prev = _prev_cars.get(n, {})
        cd = lc.get(n); ivv = li.get(n); pp = lp.get(n)
        posv = pp["position"] if pp else prev.get("pos")
        sc = colors.get(n, (None, None, None))
        # 서킷 맵 좌표 — (0,0)은 '수신 없음' 표본이라 직전 값 유지
        ld = ll.get(n)
        if ld and not (ld.get("x") == 0 and ld.get("y") == 0):
            x, y = ld.get("x"), ld.get("y")
        else:
            x, y = prev.get("x"), prev.get("y")
        cars.append({
            "num": n,
            "pos": posv,
            "speed": cd["speed"] if cd else prev.get("speed", 0),
            "rpm": cd["rpm"] if cd else prev.get("rpm", 0),
            "gear": cd.get("n_gear") if cd else prev.get("gear", 0),
            "gap": _fmt_gap(ivv["gap_to_leader"]) if ivv else prev.get("gap", "-"),
            "int": _fmt_int(ivv["interval"], posv or 99) if ivv else prev.get("int", "—"),
            "s1": sc[0], "s2": sc[1], "s3": sc[2],
            "x": x, "y": y,
        })
    cars.sort(key=lambda c: c["pos"] if c["pos"] else 99)
    _prev_cars.clear(); _prev_cars.update({c["num"]: c for c in cars})
    return cars, fresh


# --- 다시보기 백필 (라이브 녹화 대체) -----------------------------------------
# 라이브 중 방송 프레임을 그대로 저장하는 방식은 제거했다. 인증 없는 공식
# 피드는 순위 외 데이터(인터벌·텔레메트리)가 빠질 수 있어 녹화 품질이 낮고,
# 세션이 끝나면 OpenF1에 풀 데이터가 올라오므로 종료 후 내려받는 쪽이 항상
# 품질이 좋다. 데이터가 올라올 때까지 일정 간격으로 재시도한다.
_replay_refresh = {"flag": False}   # 백필 완료 → 엔진이 최신 다시보기를 다시 고르게 함

async def _backfill_after_session(session_key, name):
    """세션 종료 후 OpenF1 과거 데이터로 다시보기 파일을 만든다(본선 레이스만)."""
    if backfill_race is None or not session_key:
        return
    if "race" not in name.lower():      # 다시보기 슬롯은 본선 레이스만 채운다
        return
    label = name.split("·")[0].strip() or str(session_key)
    log.info("백필 예약: %s (key %s), OpenF1 데이터 대기", label, session_key)
    await asyncio.sleep(BACKFILL_DELAY_SEC)
    for attempt in range(1, BACKFILL_MAX_TRIES + 1):
        try:
            path = await asyncio.to_thread(backfill_race, session_key, label)
        except Exception as e:
            log.warning("백필 시도 %d/%d 실패: %s", attempt, BACKFILL_MAX_TRIES, e)
            path = None
        if path:
            log.info("백필 완료: %s", path)
            replay.build_meta(path)                 # 새 녹화의 요약을 바로 만들어 둔다
            replay.prune_recordings()
            _replay_refresh["flag"] = True
            return
        await asyncio.sleep(BACKFILL_RETRY_SEC)
    log.warning("백필 포기 (key %s): OpenF1에 데이터가 올라오지 않음", session_key)


# --- 방송 & 엔진 루프 --------------------------------------------------------
async def _broadcast(msg):
    for ws in list(CLIENTS):
        try:
            await ws.send_json(msg)
        except Exception:
            CLIENTS.discard(ws)

async def _send_meta(ws=None):
    msg = {"type": "meta", "session": STATE["session"],
           "drivers": STATE["drivers"], "live": STATE["mode"] == "live"}
    if ws is not None:
        await ws.send_json(msg)
    else:
        await _broadcast(msg)

async def live_engine():
    """세션 감지는 '스케줄'이 아니라 '데이터 흐름'으로 판단한다.
    - 최근 데이터가 들어오면 LIVE(폴링·방송).
    - STALE_SEC 만큼 끊기면 세션 종료로 보고 백필을 예약한 뒤 다시보기로 전환.
    이 방식이라 경기 연기·연장·red flag 로 공식 시각을 넘겨도 라이브가 이어진다."""
    log.info("라이브 엔진 시작: 데이터 흐름 기반 세션 감지")
    replay_data = None     # 재생 중인 녹화(파싱된 dict)
    replay_i = 0
    last_check = 0.0     # 유휴 중 마지막으로 라이브를 확인한 시각
    # 마지막으로 신선한 데이터를 받은 시각. 0 이 아니라 '지금'으로 시작하는 이유:
    # 라이브 도중 엔진이 재시작되면 0 은 곧바로 "STALE_SEC 넘게 끊김"으로 읽혀서
    # 진행 중인 세션을 끝난 것으로 처리해 버린다.
    last_fresh = _time.time()

    while True:
        nowt = _time.time()

        # ============================ LIVE ============================
        if STATE["mode"] == "live":
            sk, name = STATE["session_key"], STATE["session"]
            if STATE.get("source") == "feed" and FEED:
                try:
                    cars, fresh = FEED.build_board()
                except Exception as e:
                    log.warning("피드 보드 조립 오류: %s", e)
                    cars, fresh = None, False
            else:
                try:
                    cars, fresh = await asyncio.to_thread(_build_live_board, sk, STATE["drivers"])
                except Exception as e:
                    log.warning("라이브 폴링 오류: %s", e)
                    cars, fresh = None, False

            if fresh:
                last_fresh = nowt
                # 피드 소스는 드라이버 명단(DriverList)이 뒤늦게 채워질 수 있음
                if STATE.get("source") == "feed" and FEED:
                    dm = FEED.drivers_meta()
                    if dm and dm != STATE["drivers"]:
                        STATE["drivers"] = dm
                        await _send_meta()
                STATE["cars"] = cars
                st = STATE.get("session_start")
                elapsed = max(0.0, _utcnow().timestamp() - st) if st else None
                await _broadcast({"type": "frame", "live": True, "session": name,
                                  "elapsed": elapsed, "cars": cars})
                await asyncio.sleep(LIVE_POLL_SEC)
            elif nowt - last_fresh > STALE_SEC:
                # 데이터가 오래 끊김 → 세션 종료로 판단, 백필 예약 후 다시보기로
                log.info("%s: %ds간 데이터 없음 → 세션 종료, 백필 예약", name, int(STALE_SEC))
                asyncio.create_task(_backfill_after_session(sk, name))
                STATE["mode"] = "replay"; replay_data = None; last_check = 0.0
            else:
                await asyncio.sleep(LIVE_POLL_SEC)   # 일시적 끊김(피트·중계 지연) — 계속 대기

        # ========================= 유휴/리플레이 =========================
        else:
            # 0) F1 공식 피드(FastF1)가 신선한 데이터를 받고 있으면 즉시 LIVE 진입
            if FEED and FEED.is_fresh():
                w = FEED.window or {}
                sk = w.get("session_key") or int(nowt)
                name = FEED.session_name()
                STATE.update(mode="live", session_key=sk, session=name, source="feed")
                try:
                    STATE["session_start"] = _epoch(w["start"]) if w.get("start") else None
                except Exception:
                    STATE["session_start"] = None
                STATE["drivers"] = FEED.drivers_meta()
                _prev_cars.clear()
                last_fresh = nowt
                await _send_meta()
                log.info("LIVE 전환(F1 공식 피드): %s", name)
                continue

            # 폴백 재생 중에는 과도한 호출을 막으려 주기적으로만 라이브를 확인
            if nowt - last_check > IDLE_CHECK_SEC:
                last_check = nowt
                try:
                    session = await asyncio.to_thread(_fetch_latest_session)
                    if session:
                        sk = session["session_key"]
                        probe = await asyncio.to_thread(
                            _get, "car_data", {"session_key": sk},
                            _stamp(_utcnow() - timedelta(seconds=90)))
                        if probe:      # 최근 90초 내 데이터 존재 → 라이브 진입
                            name = f'{session.get("country_name","")} · {session.get("session_name","")}'
                            STATE.update(mode="live", session_key=sk, session=name, source="openf1")
                            try:
                                STATE["session_start"] = _epoch(session["date_start"])
                            except Exception:
                                STATE["session_start"] = None
                            STATE["drivers"] = await asyncio.to_thread(_load_drivers, sk)
                            _prev_cars.clear()
                            last_fresh = nowt
                            await _send_meta()
                            log.info("LIVE 전환: %s (key %s)", name, sk)
                            continue
                except Exception as e:
                    log.warning("세션 확인 오류: %s", e)

            # 백필이 새 다시보기를 만들었으면 최신 녹화로 다시 고른다
            if _replay_refresh["flag"]:
                _replay_refresh["flag"] = False
                replay_data = None

            if replay_data is None:
                # 20MB JSON 파싱은 수 초가 걸린다 → 스레드로 넘겨 이벤트 루프를 막지 않는다
                replay_data = await asyncio.to_thread(replay.latest_recording) or replay.FALLBACK
                replay_i = 0
                STATE["mode"] = "replay"
                STATE["session"] = (replay_data.get("session", "") + " (다시보기)") if replay_data else "리플레이 없음"
                STATE["drivers"] = replay_data.get("drivers", {}) if replay_data else {}
                await _send_meta()
                log.info("REPLAY 모드: %s", STATE["session"])

            if replay_data and replay_data.get("frames"):
                frame = replay_data["frames"][replay_i % len(replay_data["frames"])]
                replay_i += 1
                STATE["cars"] = frame["cars"]
                await _broadcast({"type": "frame", "live": False,
                                  "session": STATE["session"], "cars": frame["cars"]})
                await asyncio.sleep(replay_data.get("step", 0.5))
            else:
                await asyncio.sleep(3.0)


async def _feed_watcher(get_schedule):
    """세션 시작 5분 전 ~ 종료 30분 후 사이에만 F1 공식 피드 수신기를 돌린다.

    get_schedule 은 '지금의 일정 목록'을 돌려주는 함수다. 일정은 6시간마다 통째로
    새 목록으로 바뀌므로, 목록 자체가 아니라 읽는 방법을 받아 매번 다시 읽는다.
    """
    if FEED is None:
        return
    while True:
        try:
            now = _utcnow().timestamp()
            win = None
            for s in get_schedule():
                if _epoch(s["start"]) - 300 <= now <= _epoch(s["end"]) + 1800:
                    win = s
                    break
            if win:
                FEED.ensure_started(win)
            else:
                FEED.ensure_stopped()
        except Exception as e:
            log.warning("피드 워처 오류: %s", e)
        await asyncio.sleep(30)


@router.get("/api/feed_status")
def feed_status(request: Request):
    """F1 공식 피드 수신 상태 (관리자 디버깅 전용)."""
    u = _current_user(request)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    if not u["is_admin"]:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    if FEED is None:
        return {"error": "f1feed 모듈이 로드되지 않음"}
    return FEED.status()


ENGINE_RESTART_SEC = 5.0        # 엔진이 예외로 죽었을 때 다시 띄우기까지 대기(초)
ENGINE_RESTARTS = 0             # 예외·예기치 않은 종료로 엔진을 다시 띄운 횟수

async def _engine_supervisor():
    """live_engine 이 예외로 끝나면 다시 띄운다.

    엔진은 create_task 로 띄운 백그라운드 태스크라, 처리 안 된 예외가 하나만 나도
    아무 흔적 없이 끝나고 그 뒤로는 방송도 라이브 감지도 영영 멈춘다(서버는 멀쩡해
    보인다). 원인을 로그로 남기고 잠시 뒤 재시작한다.
    """
    global ENGINE_RESTARTS
    while True:
        try:
            await live_engine()
            ENGINE_RESTARTS += 1
            log.warning("라이브 엔진이 예기치 않게 종료됨 → 재시작 (%d회째)", ENGINE_RESTARTS)
        except asyncio.CancelledError:
            raise                           # 서버 종료 — 그대로 끝낸다
        except Exception:
            ENGINE_RESTARTS += 1
            log.exception("라이브 엔진 오류 → 재시작 예정 (%d회째)", ENGINE_RESTARTS)
        await asyncio.sleep(ENGINE_RESTART_SEC)


def start(get_schedule):
    """서버가 뜰 때 한 번 부른다: 엔진 감독 루프와 피드 워처를 백그라운드로 띄운다.

    실행 중인 이벤트 루프 안에서 불러야 한다(FastAPI lifespan).
    """
    return [
        asyncio.create_task(_engine_supervisor()),
        asyncio.create_task(_feed_watcher(get_schedule)),
    ]


@router.websocket("/ws/f1")
async def ws_f1(websocket: WebSocket):
    await websocket.accept()
    CLIENTS.add(websocket)
    log.info("WS 접속 (총 %d명)", len(CLIENTS))
    try:
        await _send_meta(websocket)                 # 접속 즉시 현재 메타 + 마지막 보드
        if STATE["cars"]:
            await websocket.send_json({"type": "frame", "live": STATE["mode"] == "live",
                                       "session": STATE["session"], "cars": STATE["cars"]})
        while True:
            await websocket.receive_text()          # 클라는 안 보냄 → 끊길 때까지 대기
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        CLIENTS.discard(websocket)
        log.info("WS 접속 종료 (총 %d명)", len(CLIENTS))
