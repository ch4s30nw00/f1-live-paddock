"""시즌 포인트 추이 (라운드별 누적 포인트) — 순위 화면의 그래프용.

순위표는 '지금 몇 점인지'만 알려 준다. 누가 언제 치고 나갔는지 보려면 라운드마다의
점수가 필요해서, 그 시즌의 레이스·스프린트 결과를 전부 받아 드라이버·팀별로 쌓는다.

  호출 수: 결과가 한 번에 100건씩 와서 한 시즌(23라운드 × 22대 = 506건)에 6번,
           스프린트에 2번쯤. 드라이버·팀 상세와 같은 캐시 열쇠("순위 시즌-라운드")를
           쓰므로 새 라운드가 순위에 반영될 때만 다시 받는다.
  점수:    결과에 적힌 점수를 더한 값이다. 시즌 뒤에 감점·실격으로 공식 점수가
           바뀐 해에는 마지막 값이 순위표와 다를 수 있다.

server.py 는 이 모듈의 router 를 등록만 한다.
"""
import concurrent.futures

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from db import get_conn, stored_season
from drivers import _cached, _int, _points
from log_config import get_logger
from results import JolpicaBusy, jolpica_retry_in
from teams import _all_races

log = get_logger(__name__)
router = APIRouter()

SEASON_PAGES = 12      # 한 시즌 전체 결과(100건씩). 24라운드 × 26대여도 7쪽이면 끝난다


def _num(v):
    """더한 점수를 정수면 int 로(하프 포인트 레이스가 낀 해만 소수)."""
    return _points(round(v, 2))


def _build_progress(races, sprints):
    """Jolpica 응답 2종 → {"rounds", "drivers", "teams"}. (네트워크 없는 순수 함수)

    points 는 rounds 와 같은 길이의 누적 점수 목록이다. 그 라운드에 안 나온 드라이버는
    앞 라운드 값이 그대로 이어진다(시즌 중에 들어온 드라이버는 그 전까지 0).
    """
    rounds, gained = {}, {}          # 라운드 → 정보 / 라운드 → {("d"|"t", id): 그 라운드에 번 점수}
    drivers, teams = {}, {}

    for key, items in (("Results", races), ("SprintResults", sprints)):
        for race in items:
            n = _int(race.get("round"))
            rows = race.get(key) or []
            if n is None or not rows:
                continue
            info = rounds.setdefault(n, {"round": n, "name": race.get("raceName", ""),
                                         "date": race.get("date", ""), "sprint": False})
            if key == "SprintResults":
                info["sprint"] = True
            got = gained.setdefault(n, {})
            for x in rows:
                d, c = x.get("Driver") or {}, x.get("Constructor") or {}
                pts = _points(x.get("points"))
                if d.get("driverId"):
                    row = drivers.setdefault(d["driverId"], {
                        "id": d["driverId"],
                        "name": f'{d.get("givenName", "")} {d.get("familyName", "")}'.strip(),
                        "code": d.get("code"), "team_id": None, "team": "", "_last": 0})
                    # 팀은 가장 최근 라운드 것(시즌 중에 옮긴 드라이버는 지금 팀 색으로 그린다)
                    if n >= row["_last"] and c.get("constructorId"):
                        row["_last"], row["team_id"], row["team"] = n, c["constructorId"], c.get("name", "")
                    got[("d", d["driverId"])] = got.get(("d", d["driverId"]), 0) + pts
                if c.get("constructorId"):
                    teams.setdefault(c["constructorId"], {"id": c["constructorId"], "name": c.get("name", "")})
                    got[("t", c["constructorId"])] = got.get(("t", c["constructorId"]), 0) + pts

    order = sorted(rounds)

    def series(kind, table):
        out = []
        for row in table.values():
            total, points = 0, []
            for n in order:
                total += gained[n].get((kind, row["id"]), 0)
                points.append(_num(total))
            out.append({**{k: v for k, v in row.items() if not k.startswith("_")}, "points": points})
        # 점수가 같으면 이름순 — 받을 때마다 순서가 바뀌지 않게
        return sorted(out, key=lambda s: (-(s["points"][-1] if s["points"] else 0), s["name"]))

    return {"rounds": [rounds[n] for n in order],
            "drivers": series("d", drivers), "teams": series("t", teams)}


def _fetch_progress(year):
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        races, sprints = ex.map(lambda p: _all_races(f"{year}/{p}", SEASON_PAGES), ("results", "sprint"))
    return _build_progress(races, sprints)


# def 인 이유: 외부 API·파일·DB 가 전부 블로킹이라 스레드풀에서 돌린다(라이브 방송을 막지 않게).
@router.get("/api/standings/progress")
def api_progress():
    """순위 시즌의 라운드별 누적 포인트. 아직 치른 라운드가 없으면 빈 목록(외부 호출 없음)."""
    with get_conn() as conn:
        year, rnd, _ = stored_season(conn)
    if not year or not rnd:
        return {"year": year, "rounds": [], "drivers": [], "teams": []}
    try:
        data = _cached(f"progress_{year}.json", f"{year}-{rnd}", lambda: _fetch_progress(year))
    except Exception as e:
        log.warning("%s 포인트 추이 로드 실패: %s", year, e)
        busy = isinstance(e, JolpicaBusy)
        # retry_in: 화면이 그만큼 기다렸다 다시 묻는다(제한이 아닌 실패면 0)
        return JSONResponse({"error": "busy" if busy else "upstream", "retry_in": jolpica_retry_in()},
                            status_code=503 if busy else 502)
    return {"year": year, **data}
