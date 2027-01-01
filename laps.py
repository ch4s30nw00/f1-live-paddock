"""레이스 랩타임 — 드라이버 두 명의 페이스를 비교하는 그래프용.

랩타임은 OpenF1 에서 한 번에 받는다(2023 시즌부터). 드라이버 이름·순위와 타이어 스틴트는
이미 있는 그랑프리 상세(results.py)의 것을 쓴다. 끝난 레이스의 랩타임은 바뀌지 않으므로
한 번 받으면 파일로 영구 캐시한다.

server.py 는 이 모듈의 router 를 등록만 한다.
"""
import statistics

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from log_config import get_logger
from openf1 import _get
from results import (_gp_cacheable, _openf1_meeting_key, _openf1_session_keys, _res_cache_read,
                     _res_cache_write, _valid_round, _valid_year, load_gp, single_flight)

log = get_logger(__name__)
router = APIRouter()

SCHEMA = 2               # 저장 구조 버전 (2: slow 추가)
FIRST_YEAR = 2023        # OpenF1 데이터가 있는 첫 시즌
SLOW = 1.07              # 자기 중앙값보다 7% 넘게 느린 랩은 세이프티카·사고로 보고 페이스에서 뺀다


def _pace(times):
    return round(statistics.mean(times), 3) if times else None


def _build_laps(rows, race, stints):
    """OpenF1 laps + 결과표 + 스틴트 → 드라이버별 랩타임. (네트워크 없는 순수 함수)

    laps:  1랩부터 차례로 초(모르는 랩은 None)
    pit:   피트에 들어간 랩과 나온 랩. 피트레인을 지난 시간이 섞여 페이스로 볼 수 없다
    slow:  세이프티카·사고 등으로 자기 중앙값보다 지나치게 느린 랩
    clean: 페이스 계산에 쓴 랩 수. 1랩(정지 출발)·피트 랩·지나치게 느린 랩을 뺀 것
    """
    by_num = {}
    for x in rows:
        n, lap = x.get("driver_number"), x.get("lap_number")
        if n is not None and isinstance(lap, int) and lap > 0:
            by_num.setdefault(str(n), {})[lap] = x
    out = []
    for r in race:
        got = by_num.get(str(r.get("num")))
        if not got:
            continue                                      # 출발하지 못했거나 기록이 없는 차
        last = max(got)
        times = [got[i].get("lap_duration") if i in got else None for i in range(1, last + 1)]
        outs = {i for i, x in got.items() if x.get("is_pit_out_lap") and i > 1}
        pit = sorted(outs | {i - 1 for i in outs})
        free = {i: t for i, t in enumerate(times, 1) if t and i > 1 and i not in pit}
        limit = statistics.median(free.values()) * SLOW if free else 0
        clean = {i: t for i, t in free.items() if t <= limit}
        best = min(clean, key=clean.get, default=None)
        out.append({
            "num": str(r["num"]), "id": r.get("id"), "code": r.get("code", ""), "name": r.get("driver", ""),
            "team": r.get("team", ""), "pos": r.get("pos", ""),
            "laps": times, "pit": pit, "slow": sorted(set(free) - set(clean)), "clean": len(clean), "pace": _pace(list(clean.values())),
            "best": {"lap": best, "time": clean[best]} if best else None,
            "stints": [{**s, "to": min(s["to"], last),
                        "pace": _pace([t for i, t in clean.items() if s["from"] <= i <= s["to"]])}
                       for s in stints.get(str(r["num"]), []) if s["from"] <= last],
        })
    return {"total": max((len(d["laps"]) for d in out), default=0), "drivers": out}


def _fetch_laps(year, rnd):
    """반환: (응답, 영구 캐시해도 되는가). 레이스가 아직이거나 OpenF1 에 없으면 빈 목록."""
    gp = load_gp(year, rnd)
    race = (gp.get("sessions") or {}).get("race") or []
    head = {"v": SCHEMA, "year": year, "round": rnd, "name": gp.get("name", "")}
    empty = {**head, "total": 0, "drivers": []}
    if not race:
        return empty, False
    mk = _openf1_meeting_key(year, gp.get("date"))
    sk = _openf1_session_keys(mk).get("race") if mk is not None else None
    if not sk:
        return empty, False
    stints = (gp.get("race_extra") or {}).get("stints") or {}
    data = {**head, **_build_laps(_get("laps", {"session_key": sk}), race, stints)}
    # 부가 정보를 덜 받았으면(partial) 스틴트가 빈 채로 굳지 않게 다음에 다시 받는다
    return data, bool(data["drivers"]) and _gp_cacheable(gp)


def _saved_laps(year, rnd):
    hit = _res_cache_read(f"laps_{year}_{rnd}.json")
    return hit if isinstance(hit, dict) and hit.get("v") == SCHEMA else None


def _refresh_laps(year, rnd):
    hit = _saved_laps(year, rnd)
    if hit:
        return hit
    data, keep = _fetch_laps(year, rnd)
    if keep:
        _res_cache_write(f"laps_{year}_{rnd}.json", data)
    return data


def load_laps(year, rnd):
    """레이스 랩타임. 저장본이 없으면 받아서 저장한다(같은 것을 동시에 열면 한 번만). 실패는 예외로 올린다."""
    return _saved_laps(year, rnd) or single_flight(f"laps_{year}_{rnd}", lambda: _refresh_laps(year, rnd))


# def 인 이유: 외부 API·파일이 전부 블로킹이라 스레드풀에서 돌린다.
@router.get("/api/results/{year}/{rnd}/laps")
def api_laps(year: int, rnd: int):
    """레이스의 드라이버별 랩타임과 타이어 스틴트. 데이터가 없는 레이스는 drivers 가 빈 목록."""
    if not (_valid_year(year) and _valid_round(rnd)):
        return JSONResponse({"error": "not_found"}, status_code=404)
    if year < FIRST_YEAR:
        return {"v": SCHEMA, "year": year, "round": rnd, "name": "", "total": 0, "drivers": []}
    try:
        return load_laps(year, rnd)
    except Exception as e:
        log.warning("%s R%s 랩타임 로드 실패: %s", year, rnd, e)
        return JSONResponse({"error": "upstream"}, status_code=502)
