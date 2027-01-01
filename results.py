"""그랑프리 경기 결과 (연도별 2022~) — 결과 탭용.

  레이스·퀄리파잉·스프린트 = Jolpica/Ergast (전 시즌 지원)
  FP1·2·3 + 스프린트 퀄리파잉 = OpenF1 session_result (2023 시즌부터 존재)
  레이스 부가 정보(race_extra) = 피트스톱(Jolpica) + 타이어 스틴트·날씨(OpenF1, 2023~)
  끝난 그랑프리는 results_cache/ 에 영구 캐시 → 과거 시즌은 API 재호출 없음
  (응답 구조가 바뀌면 GP_SCHEMA 를 올린다 → 예전 캐시는 열어 볼 때 다시 받는다)

OpenF1 접근(_get)과 시간 헬퍼(_epoch/_utcnow)는 라이브 엔진과 공유하는데, 공용 모듈
openf1.py 에서 가져온다(server 를 역참조하지 않아 순환 import가 없다).
server.py는 이 모듈의 router 를 등록만 한다.
"""
import os
import json
import threading
import time as _time
import requests
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from db import get_conn, resolve_driver_photos
from log_config import get_logger
from openf1 import _get, _epoch, _utcnow

log = get_logger(__name__)
router = APIRouter()

JOLPICA = "https://api.jolpi.ca/ergast/f1"
FIRST_RESULTS_YEAR = 2022      # 결과 탭이 다루는 가장 이른 시즌
MAX_RESULTS_ROUND = 30         # 시즌 최대 라운드 상한(비정상 호출로 외부 API 한도 소진 방지)
RESULTS_DIR = "results_cache"
os.makedirs(RESULTS_DIR, exist_ok=True)


# Jolpica 는 초당 4회·시간당 500회 제한이 있다(넘으면 429 + Retry-After).
# 드라이버 상세처럼 한 화면에 여러 번 불러야 하는 경우가 생겨서 두 가지를 한다.
#   1) 어느 스레드에서 부르든 호출 사이를 최소 간격만큼 띄운다.
#   2) 429 를 받으면 Retry-After 동안은 네트워크에 나가지 않고 바로 JolpicaBusy 를 던진다.
#      (기다렸다 다시 부르면 요청 하나가 수십 초 붙잡히고, 제한도 더 길어진다)
JOLPICA_MIN_INTERVAL = 0.34
JOLPICA_SHORT_WAIT = 2.0       # Retry-After 가 이 이하면 한 번 기다렸다 다시 부른다
_jolpi_lock = threading.Lock()
_jolpi_next = 0.0              # 다음 호출이 나가도 되는 시각(monotonic)
_jolpi_blocked_until = 0.0     # 이 시각까지는 호출 금지(429 를 받은 뒤)
_jolpi_calls = 0               # 지금까지 나간 호출 수


class JolpicaBusy(Exception):
    """Jolpica 호출 제한에 걸려 지금은 부를 수 없음."""


def _jolpi_wait():
    global _jolpi_next, _jolpi_calls
    with _jolpi_lock:
        now = _time.monotonic()
        if now < _jolpi_blocked_until:
            raise JolpicaBusy(f"호출 제한 — {_jolpi_blocked_until - now:.0f}초 뒤 재개")
        wait = _jolpi_next - now
        _jolpi_next = max(now, _jolpi_next) + JOLPICA_MIN_INTERVAL
        _jolpi_calls += 1
    if wait > 0:
        _time.sleep(wait)


def jolpica_retry_in():
    """호출 제한이 풀릴 때까지 남은 시간(초, 올림). 제한 중이 아니면 0.

    화면이 '언제 다시 물어볼지' 정하는 데 쓴다 — 풀리기 전에 다시 물으면 빈손으로 돌아온다.
    """
    left = _jolpi_blocked_until - _time.monotonic()
    return int(left) + 1 if left > 0 else 0


def jolpica_calls():
    """서버가 뜬 뒤 나간 호출 수. 미리 받기(warm.py)가 '방금 한도를 썼는지' 보고 쉬어 간다."""
    return _jolpi_calls


def _retry_after(r):
    try:
        return max(0.0, float(r.headers.get("Retry-After", "")))
    except (TypeError, ValueError, AttributeError):
        return 5.0


def _jolpi(path):
    global _jolpi_blocked_until
    for attempt in (1, 2):
        _jolpi_wait()
        r = requests.get(f"{JOLPICA}/{path}", timeout=10)
        if r.status_code != 429:
            break
        delay = _retry_after(r)
        if attempt == 1 and delay <= JOLPICA_SHORT_WAIT:
            _time.sleep(delay + 0.2)
            continue
        with _jolpi_lock:
            _jolpi_blocked_until = max(_jolpi_blocked_until, _time.monotonic() + delay)
        log.warning("Jolpica 호출 제한(429) — %.0f초 동안 호출을 멈춥니다", delay)
        raise JolpicaBusy(f"호출 제한(429) — {delay:.0f}초 뒤 재개")
    r.raise_for_status()
    return r.json()["MRData"]


def _res_cache_read(name):
    try:
        with open(os.path.join(RESULTS_DIR, name), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _res_cache_write(name, data):
    """임시 파일에 다 쓴 뒤 이름을 바꾼다. 읽는 쪽은 옛 파일 아니면 새 파일만 본다(쓰다 만 파일은 없다)."""
    path = os.path.join(RESULTS_DIR, name)
    tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as e:
        log.warning("결과 캐시 저장 실패: %s", e)
        try:
            os.remove(tmp)
        except OSError:
            pass


# ---- 같은 요청 합치기 ----
# 저장되지 않은 자료를 여럿이 동시에 열면 저마다 같은 것을 받으러 나가 호출 한도를 금세 다 쓴다.
# 처음 온 하나만 받고 나머지는 그 결과를 기다린다. 서버 프로세스가 하나라서 메모리의 표로 충분하다.
_flights = {}            # 열쇠 → 진행 중인 작업(Future)
_flights_lock = threading.Lock()


def single_flight(key, work):
    """key 로 이미 도는 작업이 있으면 그 결과(실패도)를 함께 받고, 없으면 work() 를 실행한다.

    work 는 시작할 때 저장본을 다시 확인해야 한다 — 저장본이 없는 것을 보고 여기까지 오는 사이에
    앞선 작업이 막 끝났을 수 있다. 여러 요청이 같은 객체를 받으므로 받은 쪽은 고치지 않는다.
    """
    with _flights_lock:
        flight = _flights.get(key)
        leader = flight is None
        if leader:
            flight = _flights[key] = Future()
    if leader:
        try:
            flight.set_result(work())
        except BaseException as e:
            flight.set_exception(e)
        finally:
            with _flights_lock:
                _flights.pop(key, None)
    return flight.result()


def _fmt_secs(v):
    """OpenF1 duration(초) → '1:29.708' 표기. 문자열('+1 LAP' 등)은 그대로."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    m = int(v // 60)
    s = v - m * 60
    return f"{m}:{s:06.3f}" if m else f"{s:.3f}"


def _fmt_gap_res(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    return f"+{v:.3f}" if v else "-"


# ---- 시즌 그랑프리 목록 (Jolpica 일정) ----
def _fetch_year_races(year):
    races = _jolpi(f"{year}.json?limit=100")["RaceTable"]["Races"]
    return [{
        "round": int(r["round"]),
        "name": r["raceName"],
        "circuit": r["Circuit"]["circuitName"],
        "country": r["Circuit"]["Location"].get("country", ""),
        "date": r.get("date", ""),
        "time": r.get("time", ""),                # 레이스 시작(UTC) "15:00:00Z" — 예측 마감에 쓴다
        "quali": _utc_text(r.get("Qualifying")),  # 퀄리파잉 시작(UTC) — 폴 예측 마감에 쓴다
        "has_sprint": bool(r.get("Sprint")),
    } for r in races]


def _utc_text(session):
    """{"date": "2026-03-07", "time": "05:00:00Z"} → "2026-03-07T05:00:00Z". 하나라도 없으면 빈 문자열."""
    s = session or {}
    return f'{s["date"]}T{s["time"]}' if s.get("date") and s.get("time") else ""


# ---- 시즌 달력(라운드 → 레이스 시작 시각) — 예측 게임의 마감 판정용 ----
_calendar_cache = {}      # year -> (조회시각, 레이스 목록)
CALENDAR_TTL = 3600       # 시작 시각이 바뀌거나 레이스가 취소될 수 있어 한 시간마다 다시 받는다
RACE_WINDOW_SEC = 3 * 3600   # 레이스 시작 뒤 이 시간까지는 '이번 레이스'로 본다(그 뒤엔 다음 레이스로)


def race_calendar(year):
    """year 시즌 레이스 목록. 모르면 빈 목록.

    예측을 저장할 때마다 부르므로 메모리에 한 시간 붙잡아 둔다. 조회가 실패하면 파일
    캐시로 대신하고, 그 결과도 같은 시간 동안 붙잡는다(실패할 때마다 다시 나가지 않게).
    """
    now = _time.time()
    hit = _calendar_cache.get(year)
    if hit and now - hit[0] < CALENDAR_TTL:
        return hit[1]
    name = f"races_{year}.json"
    try:
        races = _fetch_year_races(year)
        if races:
            _res_cache_write(name, races)
    except Exception as e:
        log.warning("%s 시즌 달력 조회 실패, 캐시로 대체: %s", year, e)
        races = _res_cache_read(name) or []
    _calendar_cache[year] = (now, races)
    return races


def _race_start(race):
    """레이스 시작 시각(UTC). 시각을 모르면 그날 0시 — 마감을 늦게 잡는 것보다 일찍 잡는 쪽이 안전하다."""
    try:
        clock = (race.get("time") or "00:00:00Z").rstrip("Z")
        return datetime.fromisoformat(f"{race['date']}T{clock}").replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return None


def race_start(year, rnd):
    """(year, rnd) 레이스의 시작 시각. 달력에 없는 레이스면 None."""
    for race in race_calendar(year):
        if race.get("round") == rnd:
            return _race_start(race)
    return None


# 퀄리파잉 시각을 모를 때 레이스보다 얼마나 앞서 잠글지. 보통 하루 전(21~26시간)이라 넉넉히 잡는다.
QUALI_LEAD = timedelta(hours=30)


def _quali_start(race):
    """폴 예측을 잠글 시각(UTC): 퀄리파잉 시작. 레이스 시각도 모르면 None."""
    start = _race_start(race)
    try:
        quali = datetime.fromisoformat(race["quali"].rstrip("Z")).replace(tzinfo=timezone.utc)
    except (AttributeError, KeyError, ValueError):
        return start and start - QUALI_LEAD
    return min(quali, start) if start else quali


def quali_start(year, rnd):
    """(year, rnd) 퀄리파잉 시작 시각. 달력에 없는 레이스면 None."""
    for race in race_calendar(year):
        if race.get("round") == rnd:
            return _quali_start(race)
    return None


def open_race(now=None):
    """지금 예측 게임이 다루는 레이스: 아직 안 끝난(시작 후 3시간이 안 지난) 첫 레이스.

    반환: {"year", "round", "name", "circuit", "country", "deadline", "locked", "seconds_left"}
    / 없으면 None (오프시즌에 다음 시즌 달력이 아직 안 나왔으면 None)
    seconds_left 를 따로 주는 이유: 화면이 기기 시계로 남은 시간을 계산하면, 시계가 틀린
    기기에서는 열려 있는 예측이 마감된 것처럼(또는 그 반대로) 보인다.
    """
    now = now or _utcnow()
    for year in (now.year, now.year + 1):
        for race in sorted(race_calendar(year), key=lambda x: x.get("round") or 0):
            start = _race_start(race)
            if start and (now - start).total_seconds() < RACE_WINDOW_SEC:
                quali = _quali_start(race)
                return {"year": year, "round": race["round"], "name": race.get("name", ""),
                        "circuit": race.get("circuit", ""), "country": race.get("country", ""),
                        "deadline": start.isoformat(), "locked": now >= start,
                        "seconds_left": max(0, int((start - now).total_seconds())),
                        "pole_deadline": quali.isoformat(), "pole_locked": now >= quali,
                        "pole_seconds_left": max(0, int((quali - now).total_seconds()))}
    return None


# ---- 시즌 총 라운드 수 (순위가 '최종'인지 판정하는 데 쓴다) ----
_round_count_cache = {}   # year -> (조회시각, 라운드 수)
ROUND_COUNT_TTL = 24 * 3600


def season_round_count(year):
    """그 시즌이 총 몇 라운드인지. 알 수 없으면 None.

    순위 동기화(15분 주기)가 부르므로 하루에 한 번만 실제로 조회한다. 파일 캐시
    (races_YYYY.json)를 그대로 믿지 않는 이유: 지난 시즌 캐시는 영구라서, 캐시된 뒤
    레이스가 취소되면 '총 24라운드'로 굳어 버리고 23라운드로 끝난 시즌이 영영
    '진행 중'으로 판정된다.
    """
    now = _time.time()
    hit = _round_count_cache.get(year)
    if hit and now - hit[0] < ROUND_COUNT_TTL:
        return hit[1]
    try:
        races = _fetch_year_races(year)
        if races:
            _res_cache_write(f"races_{year}.json", races)
    except Exception as e:
        log.warning("%s 라운드 수 조회 실패, 캐시로 대체: %s", year, e)
        races = _res_cache_read(f"races_{year}.json")
    count = max((r["round"] for r in races), default=None) if races else None
    if count is not None:
        _round_count_cache[year] = (now, count)
    return count


def _count_podiums(by_pos):
    """{순위(1~3): Jolpica Races 목록} → 드라이버·팀별 우승/포디움 횟수 (순수 함수).

    팀은 한 레이스에서 두 대가 포디움에 오르면 2회로 센다(F1 공식 집계와 같다).
    """
    drivers, teams = {}, {}
    for pos, races in by_pos.items():
        for race in races:
            for res in race.get("Results", []):
                d_id = (res.get("Driver") or {}).get("driverId")
                c_id = (res.get("Constructor") or {}).get("constructorId")
                for table, key in ((drivers, d_id), (teams, c_id)):
                    if not key:
                        continue
                    row = table.setdefault(key, {"wins": 0, "podiums": 0})
                    row["podiums"] += 1
                    if pos == 1:
                        row["wins"] += 1
    return {"drivers": drivers, "teams": teams}


def _podium_rounds(by_pos):
    """{순위(1~3): Races} → {"라운드": [1위, 2위, 3위 이름]} — 예측 채점용 (순수 함수).

    이름은 순위표(drivers.driver_name)와 같은 방식으로 만든다. 예측이 그 이름으로 저장돼 있다.
    """
    rounds = {}
    for pos in (1, 2, 3):
        for race in by_pos.get(pos, []):
            results = race.get("Results") or []
            if results and race.get("round"):
                rounds.setdefault(str(race["round"]), [None, None, None])[pos - 1] = _drv_name(results[0])
    return rounds


def season_podiums(year, rnd):
    """year 시즌 rnd 라운드까지의 우승·포디움 횟수. 알 수 없으면 None.

    반환: {"drivers": {driverId: {"wins", "podiums"}}, "teams": {constructorId: {...}},
           "rounds": {"1": [1위, 2위, 3위 이름], ...}}   ← rounds 는 예측 채점용
    (포디움이 없는 드라이버·팀은 빠져 있다 → 호출측이 0으로 읽는다)

    순위 응답에는 우승 횟수만 있어 1·2·3위 결과를 따로 받아 센다(3번 호출). 순위
    동기화가 15분마다 부르므로 라운드가 바뀔 때만 실제로 조회하고 파일에 적어 둔다.
    실패했을 때 지난 라운드 값을 돌려주지 않는 이유: 순위(우승 수)는 새 라운드인데
    포디움만 옛 값이면 '우승 5회·포디움 4회' 같은 모순이 화면에 나온다.
    """
    name = f"podiums_{year}.json"
    hit = _res_cache_read(name)
    if isinstance(hit, dict) and hit.get("round") == rnd and all(k in hit for k in ("drivers", "teams", "rounds")):
        return hit
    try:
        by_pos = {pos: _jolpi(f"{year}/results/{pos}.json?limit=100")["RaceTable"]["Races"]
                  for pos in (1, 2, 3)}
    except Exception as e:
        log.warning("%s 포디움 집계 실패(화면은 '–'로 표시): %s", year, e)
        return None
    data = {"round": rnd, **_count_podiums(by_pos), "rounds": _podium_rounds(by_pos)}
    _res_cache_write(name, data)
    return data


def season_poles(year, rnd):
    """year 시즌 rnd 라운드까지의 퀄리파잉 1위. {"라운드": 이름} — 폴 예측 채점용. 알 수 없으면 None.

    그리드 1번이 아니라 퀄리파잉 결과의 1위다(페널티로 출발 순서가 바뀌어도 예측은 맞은 것).
    포디움 집계와 따로 받는 이유: 이쪽이 실패해도 우승·포디움 채점은 해야 한다.
    """
    name = f"poles_{year}.json"
    hit = _res_cache_read(name)
    if isinstance(hit, dict) and hit.get("round") == rnd and isinstance(hit.get("poles"), dict):
        return hit["poles"]
    try:
        races = _jolpi(f"{year}/qualifying/1.json?limit=100")["RaceTable"]["Races"]
    except Exception as e:
        log.warning("%s 퀄리파잉 1위 조회 실패(폴 예측은 다음 동기화에서 채점): %s", year, e)
        return None
    poles = {str(r["round"]): _drv_name(r["QualifyingResults"][0])
             for r in races if r.get("round") and r.get("QualifyingResults")}
    _res_cache_write(name, {"round": rnd, "poles": poles})
    return poles


def current_teams(year, rnd, driver_ids):
    """시즌 중 팀을 옮긴 드라이버들의 '지금 팀'. 반환: {driverId: constructorId}

    순위 응답은 그 시즌에 뛴 팀을 처음 뛴 순서로 모두 준다. 임시로 다른 팀에서 뛰고
    돌아온 드라이버(rb → red_bull → rb)는 목록이 ['rb', 'red_bull'] 이라 처음도 끝도
    현재 팀이 아닐 수 있다 → 그 드라이버의 가장 최근 레이스 결과에서 팀을 읽는다.

    해당 드라이버마다 한 번씩 조회하므로(보통 시즌에 0~2명) 라운드가 바뀔 때만 하고
    파일에 적어 둔다. 조회에 실패한 드라이버는 결과에서 빠진다(호출측이 대신할 값을 정한다).
    일부만 성공했으면 캐시에 적지 않는다 — 적으면 실패가 다음 라운드까지 굳는다.
    """
    name = f"teams_{year}.json"
    hit = _res_cache_read(name)
    if isinstance(hit, dict) and hit.get("round") == rnd and isinstance(hit.get("teams"), dict) \
            and all(d in hit["teams"] for d in driver_ids):
        return {d: hit["teams"][d] for d in driver_ids}
    teams = {}
    for d_id in driver_ids:
        try:
            races = _jolpi(f"{year}/drivers/{d_id}/results.json?limit=100")["RaceTable"]["Races"]
            last = max(races, key=lambda x: int(x["round"]))
            teams[d_id] = last["Results"][0]["Constructor"]["constructorId"]
        except Exception as e:
            log.warning("%s %s 현재 팀 조회 실패(순위 응답의 마지막 팀으로 대신): %s", year, d_id, e)
    if len(teams) == len(driver_ids):
        _res_cache_write(name, {"round": rnd, "teams": teams})
    return teams


def cached_race_rounds(year):
    """{레이스 날짜("2026-12-06"): 라운드} — 파일 캐시만 본다(외부 호출 없음).

    일정 화면이 끝난 그랑프리를 결과 탭으로 이을 때 쓴다. 일정(OpenF1)과 결과(Jolpica)는
    출처가 달라 라운드 번호를 그대로 믿지 않고 레이스 날짜로 맞춘다.
    """
    races = _res_cache_read(f"races_{year}.json") or []
    return {x["date"]: x["round"] for x in races
            if isinstance(x, dict) and x.get("date") and x.get("round")}


def _valid_year(year):
    return FIRST_RESULTS_YEAR <= year <= _utcnow().year + 1


def _valid_round(rnd):
    return 1 <= rnd <= MAX_RESULTS_ROUND


def load_races(year):
    """그 시즌의 그랑프리 목록. 지난 시즌은 바뀌지 않으니 저장본을 쓰고, 올해부터는 한 시간마다 새로 받는다.

    지난 시즌을 처음 받다가 실패하면 예외로 올린다(올해 것은 race_calendar 가 저장본으로 대신한다).
    """
    name = f"races_{year}.json"
    cached = _res_cache_read(name)
    if year >= _utcnow().year:
        return race_calendar(year) or cached or []
    if cached:
        return cached
    races = _fetch_year_races(year)
    if races:
        _res_cache_write(name, races)
    return races


@router.get("/api/results/{year}")
def api_results_year(year: int):
    if not _valid_year(year):
        return JSONResponse({"error": "not_found"}, status_code=404)
    try:
        return load_races(year)
    except Exception as e:
        log.warning("%s 시즌 목록 로드 실패: %s", year, e)
        return []


# ---- Jolpica 결과 행 포맷 ----
def _drv_name(r):
    d = r.get("Driver", {})
    return f'{d.get("givenName", "")} {d.get("familyName", "")}'.strip()


def _driver_id(r):
    return (r.get("Driver") or {}).get("driverId")


def _rows_race(results):
    rows = []
    for r in results:
        fl = r.get("FastestLap") or {}
        rank = fl.get("rank")
        rows.append({
            "pos": r.get("positionText") or r.get("position", ""),
            "num": r.get("number", ""),
            "id": _driver_id(r),                 # 드라이버 상세 페이지로 가는 열쇠
            "code": (r.get("Driver") or {}).get("code", ""),
            "driver": _drv_name(r),
            "team": r.get("Constructor", {}).get("name", ""),
            "grid": r.get("grid", ""),
            "laps": r.get("laps", ""),
            "time": (r.get("Time") or {}).get("time") or r.get("status", ""),
            "status": r.get("status", ""),
            "points": r.get("points", "0"),
            # 본인 베스트 랩. fl_rank 1 이 그 레이스의 패스티스트 랩
            "fl_rank": int(rank) if str(rank or "").isdigit() else None,
            "fl_lap": fl.get("lap", ""),
            "fl_time": (fl.get("Time") or {}).get("time", ""),
        })
    return rows


def _rows_quali(results):
    return [{
        "pos": r.get("position", ""),
        "num": r.get("number", ""),
        "id": _driver_id(r),
        "driver": _drv_name(r),
        "team": r.get("Constructor", {}).get("name", ""),
        "q1": r.get("Q1", ""), "q2": r.get("Q2", ""), "q3": r.get("Q3", ""),
    } for r in results]


# ---- 레이스 부가 정보: 피트스톱 (Jolpica, 2011~) ----
PIT_PAGE = 100
PIT_MAX = 300            # 한 레이스에 이보다 많을 일은 없다(무한 루프 방지)


def _fetch_pitstops(year, rnd):
    """{driverId: [{"lap": 14, "duration": "21.464"}, ...]} — duration 은 피트레인 통과 시간."""
    out, offset = {}, 0
    while offset < PIT_MAX:
        d = _jolpi(f"{year}/{rnd}/pitstops.json?limit={PIT_PAGE}&offset={offset}")
        races = d["RaceTable"]["Races"]
        stops = races[0].get("PitStops", []) if races else []
        for p in stops:
            lap = p.get("lap", "")
            out.setdefault(p.get("driverId", ""), []).append(
                {"lap": int(lap) if str(lap).isdigit() else None, "duration": p.get("duration", "")})
        offset += PIT_PAGE
        total = d.get("total", "0")
        if not stops or offset >= (int(total) if str(total).isdigit() else 0):
            break
    out.pop("", None)
    return out


# ---- 레이스 부가 정보: 타이어 스틴트 · 날씨 (OpenF1, 2023~) ----
def _stints_by_driver(rows):
    """OpenF1 stints → {카 넘버(문자열): [{"compound", "from", "to", "age"}, ...]} (스틴트 순)."""
    out = {}
    for x in sorted(rows, key=lambda x: (x.get("driver_number") or 0, x.get("stint_number") or 0)):
        n, a, b = x.get("driver_number"), x.get("lap_start"), x.get("lap_end")
        if n is None or not isinstance(a, int) or not isinstance(b, int) or b < a:
            continue                              # 랩 범위가 없는 스틴트는 그릴 수 없다
        out.setdefault(str(n), []).append({
            "compound": (x.get("compound") or "UNKNOWN").upper(),
            "from": a, "to": b,
            "age": x.get("tyre_age_at_start") or 0,   # 0 = 새 타이어
        })
    return out


def _weather_summary(rows):
    """OpenF1 weather(분 단위 표본) → 평균 기온·노면 온도와 비 여부. 표본이 없으면 None."""
    def avg(key):
        vals = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
        return round(sum(vals) / len(vals), 1) if vals else None

    if not rows:
        return None
    return {"air": avg("air_temperature"), "track": avg("track_temperature"),
            "rain": any((r.get("rainfall") or 0) > 0 for r in rows)}


# ---- OpenF1: FP1·2·3 + 스프린트 퀄리파잉 결과 (2023+) ----
_openf1_meet_cache = {}   # year -> [meetings] (테스트 제외)


def _openf1_meetings(year):
    if year not in _openf1_meet_cache:
        ms = _get("meetings", {"year": year})
        _openf1_meet_cache[year] = [m for m in ms
                                    if "test" not in (m.get("meeting_name") or "").lower()]
    return _openf1_meet_cache[year]


def _openf1_meeting_key(year, race_date):
    """레이스 날짜로 OpenF1 미팅을 찾는다(없으면 None). OpenF1 데이터는 2023 시즌부터."""
    if year < 2023 or not race_date:
        return None
    target = datetime.fromisoformat(race_date).replace(tzinfo=timezone.utc).timestamp()
    best = None
    for m in _openf1_meetings(year):
        try:
            diff = abs(target - _epoch(m["date_start"]))
        except Exception:
            continue
        if diff < 5 * 86400 and (best is None or diff < best[0]):
            best = (diff, m)
    return best[1]["meeting_key"] if best else None


_OPENF1_SESSIONS = {"Practice 1": "fp1", "Practice 2": "fp2", "Practice 3": "fp3",
                    "Sprint Shootout": "sprint_quali",      # 2023 명칭
                    "Sprint Qualifying": "sprint_quali",    # 2024+ 명칭
                    "Race": "race"}
_PRACTICE_KEYS = ("fp1", "fp2", "fp3", "sprint_quali")


def _openf1_session_keys(mk):
    """미팅의 세션 → {"fp1": session_key, ..., "race": session_key}."""
    smap = {}
    for s in _get("sessions", {"meeting_key": mk}):
        k = _OPENF1_SESSIONS.get(s.get("session_name", ""))
        if k:
            smap[k] = s["session_key"]
    return smap


def _openf1_practice_results(year, race_date, mk=None, smap=None):
    """FP·스프린트퀄리 결과 {"fp1": rows, ...}. mk·smap 을 주면 다시 찾지 않는다."""
    out = {}
    if mk is None:
        mk = _openf1_meeting_key(year, race_date)
    if mk is None:
        return out
    if smap is None:
        smap = _openf1_session_keys(mk)
    smap = {k: v for k, v in smap.items() if k in _PRACTICE_KEYS}
    if not smap:
        return out

    dmap = {}
    for d in _get("drivers", {"meeting_key": mk}):
        n = d.get("driver_number")
        if n is not None and n not in dmap:
            dmap[n] = d

    for k, sk in smap.items():
        _time.sleep(0.3)                       # OpenF1 연속 호출 레이트리밋 완화
        try:
            res = _get("session_result", {"session_key": sk})
        except Exception as e:
            log.warning("session_result 실패(sk=%s): %s", sk, e)
            continue
        rows = []
        for r in sorted(res, key=lambda x: x.get("position") or 99):
            d = dmap.get(r.get("driver_number"), {})
            dur, gap = r.get("duration"), r.get("gap_to_leader")
            status = "DNS" if r.get("dns") else ("DSQ" if r.get("dsq") else ("DNF" if r.get("dnf") else ""))
            row = {
                "pos": r.get("position") or "-",
                "num": r.get("driver_number", ""),
                "driver": d.get("full_name") or d.get("broadcast_name") or str(r.get("driver_number", "")),
                "team": d.get("team_name", ""),
                "laps": r.get("number_of_laps", ""),
                "status": status,
            }
            if isinstance(dur, list):          # 퀄리형 세션: duration = [Q1, Q2, Q3]
                q = (list(dur) + [None] * 3)[:3]
                row.update(q1=_fmt_secs(q[0]), q2=_fmt_secs(q[1]), q3=_fmt_secs(q[2]))
            else:                              # 프랙티스: duration = 베스트 랩(초)
                row.update(time=_fmt_secs(dur), gap=_fmt_gap_res(gap))
            rows.append(row)
        if rows:
            out[k] = rows
    return out


def _openf1_race_extra(race_sk):
    """레이스 세션의 타이어 스틴트와 날씨. 실패는 예외로 올린다(호출한 쪽이 '덜 받음'으로 표시)."""
    _time.sleep(0.3)
    stints = _stints_by_driver(_get("stints", {"session_key": race_sk}))
    _time.sleep(0.3)
    weather = _weather_summary(_get("weather", {"session_key": race_sk}))
    return stints, weather


# ---- 그랑프리 상세 (세션별 결과 묶음) ----
GP_SCHEMA = 2            # 응답 구조 버전 (2: 드라이버 id·베스트 랩·race_extra 추가)


def _fetch_gp_detail(year, rnd):
    races = _res_cache_read(f"races_{year}.json") or _fetch_year_races(year)
    meta = next((r for r in races if r["round"] == rnd), {})
    detail = {"v": GP_SCHEMA, "year": year, "round": rnd,
              "name": meta.get("name", ""), "circuit": meta.get("circuit", ""),
              "date": meta.get("date", ""), "sessions": {}}

    r = _jolpi(f"{year}/{rnd}/results.json?limit=100")["RaceTable"]["Races"]
    if r and r[0].get("Results"):
        detail["sessions"]["race"] = _rows_race(r[0]["Results"])
    q = _jolpi(f"{year}/{rnd}/qualifying.json?limit=100")["RaceTable"]["Races"]
    if q and q[0].get("QualifyingResults"):
        detail["sessions"]["qualifying"] = _rows_quali(q[0]["QualifyingResults"])
    if meta.get("has_sprint", True):           # 일정 메타가 없으면 일단 시도
        s = _jolpi(f"{year}/{rnd}/sprint.json?limit=100")["RaceTable"]["Races"]
        if s and s[0].get("SprintResults"):
            detail["sessions"]["sprint"] = _rows_race(s[0]["SprintResults"])

    # 레이스 부가 정보 — 하나라도 '실패'하면 partial 로 표시해 영구 캐시하지 않는다.
    # (데이터가 원래 없는 것은 실패가 아니다: 2022 이전의 스틴트, 피트스톱 없는 레이스)
    extra = {"pit": {}, "stints": {}, "weather": None}
    partial = False
    if detail["sessions"].get("race"):
        try:
            extra["pit"] = _fetch_pitstops(year, rnd)
        except Exception as e:
            partial = True
            log.warning("피트스톱 로드 실패(%s R%s): %s", year, rnd, e)

    try:
        mk = _openf1_meeting_key(year, detail["date"])
        smap = _openf1_session_keys(mk) if mk is not None else {}
        detail["sessions"].update(_openf1_practice_results(year, detail["date"], mk, smap))
        if smap.get("race") and detail["sessions"].get("race"):
            try:
                extra["stints"], extra["weather"] = _openf1_race_extra(smap["race"])
            except Exception as e:
                partial = True
                log.warning("스틴트·날씨 로드 실패(%s R%s): %s", year, rnd, e)
    except Exception as e:
        log.warning("OpenF1 FP/SQ 결과 로드 실패(%s R%s): %s", year, rnd, e)

    detail["race_extra"] = extra
    if partial:
        detail["partial"] = True
    return detail


def _gp_complete(detail):
    """레이스 결과가 있고 (2023+면) FP1도 확보됐을 때만 '완성'."""
    ss = detail.get("sessions", {})
    return bool(ss.get("race")) and (detail["year"] < 2023 or bool(ss.get("fp1")))


def _gp_cacheable(detail):
    """영구 캐시해도 되는가: 완성됐고, 지금 구조이고, 부가 정보를 덜 받지 않았을 때."""
    return (_gp_complete(detail) and detail.get("v") == GP_SCHEMA
            and not detail.get("partial"))


# 아직 영구 캐시할 수 없는 그랑프리(방금 끝난 주말, 부가 정보를 덜 받은 경우)는 열 때마다
# 외부 API 를 10번쯤 부른다. 홈이 '최근 그랑프리'를 매번 여니, 잠깐은 방금 받은 것을 돌려준다.
GP_RETRY_SEC = 120
GP_RECENT_MAX = 64
_gp_recent = {}          # (year, rnd) -> (받은 시각, detail)
_gp_recent_lock = threading.Lock()


def _gp_known(year, rnd):
    """외부 호출 없이 줄 수 있는 상세: 완성된 저장본, 아니면 방금 받은 것. 없으면 None."""
    cached = _res_cache_read(f"gp_{year}_{rnd}.json")
    if cached and _gp_cacheable(cached):
        return cached
    recent = _gp_recent.get((year, rnd))
    return recent[1] if recent and _time.time() - recent[0] < GP_RETRY_SEC else None


def _gp_refresh(year, rnd):
    known = _gp_known(year, rnd)
    if known:
        return known
    detail = _fetch_gp_detail(year, rnd)
    now = _time.time()
    with _gp_recent_lock:
        if _gp_cacheable(detail):
            _res_cache_write(f"gp_{year}_{rnd}.json", detail)
            _gp_recent.pop((year, rnd), None)
        else:
            for k, (ts, _) in list(_gp_recent.items()):
                if now - ts >= GP_RETRY_SEC:
                    _gp_recent.pop(k, None)
            while len(_gp_recent) >= GP_RECENT_MAX:
                _gp_recent.pop(next(iter(_gp_recent)), None)
            _gp_recent[(year, rnd)] = (now, detail)
    return detail


def load_gp(year, rnd):
    """그랑프리 상세. 저장본이 없으면 받아서 저장한다(같은 것을 동시에 열면 한 번만). 실패는 예외로 올린다."""
    return _gp_known(year, rnd) or single_flight(f"gp_{year}_{rnd}", lambda: _gp_refresh(year, rnd))


def _attach_driver_photos(detail, year):
    """그랑프리 상세 응답에 해당 시즌 기준 드라이버 사진 맵(driver_photos)을 덧붙인다.

    캐시 파일(results_cache)에는 저장하지 않고 응답 시점에 DB 에서 붙인다 —
    나중에 사진이 보강되거나 갱신돼도 이미 캐시된 과거 그랑프리에 바로 반영된다.
    """
    if not isinstance(detail, dict):
        return detail
    ss = detail.get("sessions") or {}
    ids = []
    for key in ("race", "sprint"):
        for row in ss.get(key) or ():
            did = row.get("id")
            if did:
                ids.append(did)
    if not ids:
        return detail
    try:
        with get_conn() as conn:
            photos = resolve_driver_photos(conn, ids, season=year)
    except Exception as e:
        log.warning("GP 드라이버 사진 조회 실패(%s): %s", year, e)
        return detail
    return {**detail, "driver_photos": photos}


# def 인 이유: 외부 API·파일·DB 가 전부 블로킹이라 스레드풀에서 돌린다(라이브 방송을 막지 않게).
@router.get("/api/results/{year}/{rnd}")
def api_results_gp(year: int, rnd: int):
    if not (_valid_year(year) and _valid_round(rnd)):
        return JSONResponse({"error": "not_found"}, status_code=404)
    try:
        return _attach_driver_photos(load_gp(year, rnd), year)
    except Exception as e:
        log.warning("GP 결과 로드 실패(%s R%s): %s", year, rnd, e)
        # 예전 구조의 캐시라도 빈 화면보다 낫다(화면은 없는 항목을 건너뛴다)
        cached = _res_cache_read(f"gp_{year}_{rnd}.json")
        return _attach_driver_photos(cached or {"year": year, "round": rnd, "name": "", "sessions": {}}, year)
