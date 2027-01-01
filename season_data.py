"""한 시즌의 레이스·스프린트 결과 전부를 화면 계산에 쓰기 좋은 작은 모양으로 모아 둔다.

포인트 추이·챔피언 시나리오·시즌 결산이 함께 쓴다. 결과가 한 번에 100건씩 와서 한 시즌
(23라운드 × 22대 = 506건)에 6번, 스프린트에 2번쯤 부른다. 캐시 열쇠가 "순위 시즌-라운드"라
새 라운드가 순위에 반영될 때만 다시 받는다.

server.py 가 아니라 다른 모듈이 가져다 쓰는 도우미라 router 는 없다.
"""
import concurrent.futures

from fastapi.responses import JSONResponse

from drivers import _cached, _int, _points
from results import JolpicaBusy, jolpica_retry_in
from teams import _all_races

SEASON_PAGES = 12      # 한 시즌 전체 결과(100건씩). 24라운드 × 26대여도 7쪽이면 끝난다
SCHEMA = 1             # 저장 구조 버전. 바꾸면 올린다(캐시 열쇠에 들어가 옛 파일을 새로 받는다)


def _compact(row):
    """Jolpica 결과 한 줄 → 필요한 값만. pos 는 분류된(완주로 인정된) 순위, 아니면 None."""
    d, c = row.get("Driver") or {}, row.get("Constructor") or {}
    return {
        "id": d.get("driverId", ""),
        "name": f'{d.get("givenName", "")} {d.get("familyName", "")}'.strip(),
        "code": d.get("code"),
        "team_id": c.get("constructorId"),
        "team": c.get("name", ""),
        # position 은 리타이어에도 숫자가 붙는다. positionText 가 숫자일 때만 진짜 순위다
        "pos": _int(row.get("positionText")),
        "grid": _int(row.get("grid"), 0),            # 0 = 피트 출발(또는 모름)
        "points": _points(row.get("points")),
        "status": row.get("status", ""),
        "fastest": str((row.get("FastestLap") or {}).get("rank", "")) == "1",
    }


def _build_season(races, sprints):
    """→ [{"round", "name", "circuit", "date", "race": [...], "sprint": [...]}] 라운드순 (순수 함수)."""
    rounds = {}
    for key, name, items in (("Results", "race", races), ("SprintResults", "sprint", sprints)):
        for race in items:
            n, rows = _int(race.get("round")), race.get(key) or []
            if n is None or not rows:
                continue
            info = rounds.setdefault(n, {
                "round": n, "name": race.get("raceName", ""),
                "circuit": (race.get("Circuit") or {}).get("circuitName", ""),
                "date": race.get("date", ""), "race": [], "sprint": []})
            info[name] = [r for r in map(_compact, rows) if r["id"]]
    return [rounds[n] for n in sorted(rounds)]


def _fetch_season(year):
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        races, sprints = ex.map(lambda p: _all_races(f"{year}/{p}", SEASON_PAGES), ("results", "sprint"))
    return _build_season(races, sprints)


def season_rounds(year, rnd):
    """year 시즌의 결과 전부. 실패는 예외로 올린다(낡은 캐시가 있으면 그것을 준다)."""
    return _cached(f"season_{year}.json", f"{year}-{rnd}-v{SCHEMA}", lambda: _fetch_season(year))


def load_error(e):
    """불러오기 실패 → 화면이 다시 시도할 수 있는 응답. retry_in 은 기다릴 초(제한이 아니면 0)."""
    busy = isinstance(e, JolpicaBusy)
    return JSONResponse({"error": "busy" if busy else "upstream", "retry_in": jolpica_retry_in()},
                        status_code=503 if busy else 502)
