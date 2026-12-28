"""시즌 결산 — 한 시즌의 기록 순위, 인상적인 순간, 팀 동료 맞대결을 한 번에 집계한다.

모든 값은 레이스·스프린트 결과표에서 센 것이다. 결과표에 없는 '추월 횟수'는 만들어 내지 않고
'그리드보다 몇 계단 올라와서 끝났는지'로 대신한다(피트 출발은 세지 않는다).

server.py 는 이 모듈의 router 를 등록만 한다.
"""
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from db import get_conn, stored_season
from log_config import get_logger
from progress import _num
from results import FIRST_RESULTS_YEAR
from season_data import load_error, season_rounds
from teams import _build_h2h

log = get_logger(__name__)
router = APIRouter()

BOARD_TOP = 3
BOARD_MAX = 5                # 3위와 동률이 많아도 여기까지만
DID_NOT_START = {"Did not start", "Withdrew", "Did not qualify", "Did not prequalify"}


def _who(row):
    return {k: row[k] for k in ("id", "name", "code", "team_id", "team")}


def _board(counts, people):
    """{드라이버: 값} → 상위 3명(3위와 같은 값이면 함께, 최대 5명). 0은 뺀다."""
    rows = sorted(((v, d) for d, v in counts.items() if v), key=lambda x: (-x[0], people[x[1]]["name"]))
    if len(rows) > BOARD_TOP:
        last = rows[BOARD_TOP - 1][0]
        rows = [r for i, r in enumerate(rows) if i < BOARD_TOP or r[0] == last][:BOARD_MAX]
    out = []
    for i, (v, d) in enumerate(rows):
        rank = out[-1]["rank"] if out and out[-1]["value"] == v else i + 1
        out.append({"rank": rank, **people[d], "value": _num(v)})
    return out


def _best_streak(rounds, hit):
    """hit(결과 줄)이 이어진 가장 긴 구간 → {"id", "length", "from", "to"} / 없으면 None.

    레이스만 본다. 안 나온 라운드에서 끊긴다. 길이가 같으면 먼저 세운 쪽.
    """
    run, best = {}, None                 # run: 드라이버 → (길이, 시작 라운드)
    for r in rounds:
        now = {}
        for x in r["race"]:
            if hit(x):
                length, start = run.get(x["id"], (0, r["round"]))
                now[x["id"]] = (length + 1, start)
                if best is None or length + 1 > best["length"]:
                    best = {"id": x["id"], "length": length + 1, "from": start, "to": r["round"]}
        run = now
    return best


def _teammates(rounds):
    """팀마다 가장 많이 나온 두 드라이버의 맞대결(teams._build_h2h 와 같은 규칙). 팀 점수순."""
    teams = {}
    for r in rounds:
        for kind in ("race", "sprint"):
            for x in r[kind]:
                if not x["team_id"]:
                    continue
                t = teams.setdefault(x["team_id"], {"id": x["team_id"], "name": x["team"], "points": 0,
                                                    "rows": {}, "drivers": {}})
                t["points"] += x["points"]
                d = t["drivers"].setdefault(x["id"], {"id": x["id"], "name": x["name"], "races": 0, "points": 0})
                d["points"] += x["points"]
                if kind == "race":
                    d["races"] += 1
                    t["rows"].setdefault(r["round"], {"cars": []})["cars"].append(
                        {"id": x["id"], "pos": x["pos"] if x["pos"] else "", "grid": x["grid"]})
    out = []
    for t in sorted(teams.values(), key=lambda t: (-t["points"], t["name"])):
        h2h = _build_h2h(list(t["rows"].values()), list(t["drivers"].values()))
        if h2h:
            for d in h2h["drivers"]:
                d["points"] = _num(d["points"])
        out.append({"id": t["id"], "name": t["name"], "points": _num(t["points"]), "h2h": h2h})
    return out


def build_recap(rounds):
    """시즌 결과(season_data 모양) → 결산. (네트워크 없는 순수 함수)"""
    rounds = [r for r in rounds if r["race"]]
    people, points = {}, {}
    keys = ("wins", "podiums", "poles", "fastest", "gained", "retired", "scored")
    count = {k: {} for k in keys}
    gains, wins = [], []

    def add(key, d, n=1):
        count[key][d] = count[key].get(d, 0) + n

    for r in rounds:
        for x in r["sprint"] + r["race"]:
            people[x["id"]] = _who(x)                    # 뒤 라운드가 덮는다 → 마지막 팀
            points[x["id"]] = points.get(x["id"], 0) + x["points"]
        for x in r["race"]:
            pos, grid, d = x["pos"], x["grid"], x["id"]
            if grid == 1:
                add("poles", d)
            if x["fastest"]:
                add("fastest", d)
            if x["points"]:
                add("scored", d)
            if not pos:
                if x["status"] not in DID_NOT_START:
                    add("retired", d)
                continue
            if pos == 1:
                add("wins", d)
                wins.append((x, r))
            if pos <= 3:
                add("podiums", d)
            if grid and grid > pos:
                add("gained", d, grid - pos)
                gains.append((grid - pos, x, r))

    def moment(x, r):
        return {**_who(x), "round": r["round"], "gp": r["name"], "grid": x["grid"], "pos": x["pos"]}

    # 같은 폭이면 더 높은 순위로 끝난 쪽이 앞
    gains.sort(key=lambda g: (-g[0], g[1]["pos"], g[2]["round"]))
    comeback = max((w for w in wins if w[0]["grid"] > 1), key=lambda w: (w[0]["grid"], -w[1]["round"]), default=None)

    def streak(hit):
        s = _best_streak(rounds, hit)
        return {**people[s["id"]], **{k: s[k] for k in ("length", "from", "to")}} if s and s["length"] > 1 else None

    order = sorted(points, key=lambda d: (-points[d], -count["wins"].get(d, 0),
                                          -count["podiums"].get(d, 0), people[d]["name"]))
    standings = [{"rank": i + 1, **people[d], "points": _num(points[d]), "wins": count["wins"].get(d, 0)}
                 for i, d in enumerate(order[:3])]
    teams = _teammates(rounds)
    starts = [x for r in rounds for x in r["race"] if x["status"] not in DID_NOT_START]
    return {
        "races": len(rounds),
        "sprints": sum(1 for r in rounds if r["sprint"]),
        "winners": len(count["wins"]),
        "podium_drivers": len(count["podiums"]),
        "scorers": sum(1 for v in points.values() if v),
        "finish_rate": round(100 * sum(1 for x in starts if x["pos"]) / len(starts)) if starts else None,
        "top": standings,
        "top_teams": [{"id": t["id"], "name": t["name"], "points": t["points"]} for t in teams[:3]],
        "boards": {k: _board(count[k], people) for k in keys},
        "biggest_gains": [{**moment(x, r), "gain": g} for g, x, r in gains[:BOARD_MAX]],
        "comeback_win": moment(*comeback) if comeback else None,
        "win_streak": streak(lambda x: x["pos"] == 1),
        "podium_streak": streak(lambda x: x["pos"] and x["pos"] <= 3),
        "points_streak": streak(lambda x: x["points"] > 0),
        "teammates": teams,
    }


# def 인 이유: 외부 API·파일·DB 가 전부 블로킹이라 스레드풀에서 돌린다.
@router.get("/api/recap")
def api_recap(year: Optional[int] = None):
    """시즌 결산. year 를 안 주면 순위 시즌. 결과 탭이 다루는 시즌(2022~)만 받는다."""
    with get_conn() as conn:
        cur, rnd, total = stored_season(conn)
    years = list(range(cur, FIRST_RESULTS_YEAR - 1, -1)) if cur else []
    year = cur if year is None else year
    if year is None:
        return {"year": None, "years": [], "finished": False, "races": 0}
    if year not in years:
        return JSONResponse({"error": "not_found"}, status_code=404)
    head = {"year": year, "years": years, "finished": year < cur or bool(total and rnd and rnd >= total)}
    if year == cur and not rnd:
        return {**head, "races": 0}
    try:
        rounds = season_rounds(year, rnd if year == cur else "final")
    except Exception as e:
        log.warning("%s 시즌 결산 로드 실패: %s", year, e)
        return load_error(e)
    return {**head, **build_recap(rounds)}
