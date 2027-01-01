"""시즌 포인트 추이 (라운드별 누적 포인트) — 순위 화면의 그래프용.

순위표는 '지금 몇 점인지'만 알려 준다. 누가 언제 치고 나갔는지 보려면 라운드마다의
점수가 필요해서, 그 시즌의 레이스·스프린트 결과 전부(season_data.py)를 드라이버·팀별로 쌓는다.

  점수:    결과에 적힌 점수를 더한 값이다. 시즌 뒤에 감점·실격으로 공식 점수가
           바뀐 해에는 마지막 값이 순위표와 다를 수 있다.

server.py 는 이 모듈의 router 를 등록만 한다.
"""
from fastapi import APIRouter

from db import get_conn, stored_season
from drivers import _points
from log_config import get_logger
from season_data import load_error, season_rounds

log = get_logger(__name__)
router = APIRouter()


def _num(v):
    """더한 점수를 정수면 int 로(하프 포인트 레이스가 낀 해만 소수)."""
    return _points(round(v, 2))


def _build_progress(rounds):
    """시즌 결과(season_data 모양) → {"rounds", "drivers", "teams"}. (네트워크 없는 순수 함수)

    points 는 rounds 와 같은 길이의 누적 점수 목록이다. 그 라운드에 안 나온 드라이버는
    앞 라운드 값이 그대로 이어진다(시즌 중에 들어온 드라이버는 그 전까지 0).
    """
    drivers, teams = {}, {}
    gained = []                      # 라운드 차례대로 {("d"|"t", id): 그 라운드에 번 점수}
    for r in rounds:
        got = {}
        for x in r["race"] + r["sprint"]:
            row = drivers.setdefault(x["id"], {"id": x["id"], "name": x["name"], "code": x["code"],
                                               "team_id": None, "team": ""})
            got[("d", x["id"])] = got.get(("d", x["id"]), 0) + x["points"]
            if x["team_id"]:
                # 팀은 가장 최근 라운드 것(시즌 중에 옮긴 드라이버는 지금 팀 색으로 그린다)
                row["team_id"], row["team"] = x["team_id"], x["team"]
                teams.setdefault(x["team_id"], {"id": x["team_id"], "name": x["team"]})
                got[("t", x["team_id"])] = got.get(("t", x["team_id"]), 0) + x["points"]
        gained.append(got)

    def series(kind, table):
        out = []
        for row in table.values():
            total, points = 0, []
            for got in gained:
                total += got.get((kind, row["id"]), 0)
                points.append(_num(total))
            out.append({**row, "points": points})
        # 점수가 같으면 이름순 — 받을 때마다 순서가 바뀌지 않게
        return sorted(out, key=lambda s: (-(s["points"][-1] if s["points"] else 0), s["name"]))

    return {"rounds": [{"round": r["round"], "name": r["name"], "date": r["date"], "sprint": bool(r["sprint"])}
                       for r in rounds],
            "drivers": series("d", drivers), "teams": series("t", teams)}


# def 인 이유: 외부 API·파일·DB 가 전부 블로킹이라 스레드풀에서 돌린다(라이브 방송을 막지 않게).
@router.get("/api/standings/progress")
def api_progress():
    """순위 시즌의 라운드별 누적 포인트. 아직 치른 라운드가 없으면 빈 목록(외부 호출 없음)."""
    with get_conn() as conn:
        year, rnd, _ = stored_season(conn)
    if not year or not rnd:
        return {"year": year, "rounds": [], "drivers": [], "teams": []}
    try:
        rounds = season_rounds(year, rnd)
    except Exception as e:
        log.warning("%s 포인트 추이 로드 실패: %s", year, e)
        return load_error(e)             # 화면이 retry_in 만큼 기다렸다 다시 묻는다
    return {"year": year, **_build_progress(rounds)}
