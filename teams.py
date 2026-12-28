"""팀(컨스트럭터) 상세 (통산 기록 · 시즌별 기록 · 라운드별 결과) — 팀 페이지용.

드라이버 상세(drivers.py)와 같은 방식이다. 전부 Jolpica/Ergast 에서 가져오고,
캐시 열쇠("순위 시즌-라운드")와 지난 시즌 영구 보관("final") 규칙도 그대로 쓴다.

드라이버와 다른 점:
  - 한 라운드에 차가 두 대(옛 시즌은 그 이상)다 → 라운드마다 "cars" 목록을 준다.
  - 포디움은 '차' 단위로 센다(원투 피니시 = 포디움 2회). 공식 기록과 같은 셈법.
  - 폴 포지션은 '1번 그리드에서 출발한 횟수'로 센다. 퀄리파잉 기록은 1994년 이후만
    있어서, 그걸로 세면 페라리 같은 오래된 팀의 폴이 절반으로 나온다.
  - 컨스트럭터 챔피언십은 1958년에 생겼다 → 그 전 시즌은 순위표를 찾지 않는다.

팀 id 는 Jolpica constructorId("ferrari", "red_bull"). DB의 team_id 는 그것의 대문자다.
server.py 는 이 모듈의 router 를 등록만 한다.
"""
import concurrent.futures
import os

from fastapi import APIRouter

from db import DEFAULT_DRIVER_IMAGE, get_conn, resolve_driver_photos, stored_season
from drivers import (_ID_RE, _WORKERS, _cached, _int, _not_found, _points, _season_state,
                     _stamp_for, _total, _upstream)
from log_config import get_logger
from results import JolpicaBusy, _jolpi, jolpica_retry_in

log = get_logger(__name__)
router = APIRouter()

FIRST_TITLE_YEAR = 1958      # 컨스트럭터 챔피언십이 시작된 해
PAGE = 100                   # Jolpica 가 한 번에 주는 최대 건수
MAX_PAGES = 5                # 한 시즌 한 팀의 결과가 이보다 많을 일은 없다(무한 루프 방지)


# ---- 팀 로고 -------------------------------------------------------------------
# static/images/teams/<팀 id>.svg (또는 webp·png) 파일이 있으면 화면이 그 로고를 원래 색 그대로 보여 주고,
# 없으면 팀 컬러 사각형으로 표시한다. 넣는 법과 들어 있는 파일의 출처는 그 폴더의 README.md 에 있다.
LOGO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "images", "teams")
LOGO_EXTS = ("svg", "webp", "png")


def team_logo(team_id):
    """팀 로고 파일의 주소. 파일이 없으면 None."""
    if not _ID_RE.match(team_id or ""):
        return None
    for ext in LOGO_EXTS:
        if os.path.isfile(os.path.join(LOGO_DIR, f"{team_id}.{ext}")):
            return f"/static/images/teams/{team_id}.{ext}"
    return None


# ---- 통산: 기본 정보 + 합계 + 참가 시즌 ---------------------------------------
def _fetch_career(team_id):
    base = f"constructors/{team_id}"
    info = _jolpi(f"{base}.json")["ConstructorTable"]["Constructors"]
    if not info:
        return None                      # 그런 팀 없음
    paths = {
        "races": f"{base}/races",        # 결과(results)로 세면 차 대수만큼 부풀어서 레이스로 센다
        "wins": f"{base}/results/1",
        "p2": f"{base}/results/2",
        "p3": f"{base}/results/3",
        "poles": f"{base}/grid/1/results",
    }
    with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        seasons = ex.submit(_jolpi, f"{base}/seasons.json?limit={PAGE}")
        t = dict(zip(paths, ex.map(_total, paths.values())))
        years = sorted(_int(x["season"]) for x in seasons.result()["SeasonTable"]["Seasons"])
    return {
        "id": team_id,
        "name": info[0].get("name", ""),
        "nationality": info[0].get("nationality"),
        "career": {"races": t["races"], "wins": t["wins"],
                   "podiums": t["wins"] + t["p2"] + t["p3"], "poles": t["poles"]},
        "years": [y for y in years if y],
    }


def _career(team_id, stamp):
    return _cached(f"team_{team_id}.json", stamp, lambda: _fetch_career(team_id))


# ---- 연도별 컨스트럭터 순위표 (팀이 아니라 연도 단위로 보관) --------------------
def _fetch_year_standings(year):
    lists = _jolpi(f"{year}/constructorStandings.json?limit={PAGE}")["StandingsTable"]["StandingsLists"]
    if not lists:
        return {"round": None, "teams": {}}
    return {
        "round": _int(lists[0].get("round")),
        "teams": {
            x["Constructor"]["constructorId"]: {
                "position": _int(x.get("position")),     # 실격 등으로 순위가 없으면 None
                "points": _points(x.get("points")),
                "wins": _int(x.get("wins"), 0),
            }
            for x in lists[0]["ConstructorStandings"]
        },
    }


def _year_standings(year, cur_year, cur_stamp):
    return _cached(f"cstandings_{year}.json", _stamp_for(year, cur_year, cur_stamp),
                   lambda: _fetch_year_standings(year))


# ---- 한 시즌 성적: 레이스·스프린트를 라운드별로, 차별로 합친다 -------------------
def _car(x):
    d = x.get("Driver") or {}
    return {
        "id": d.get("driverId"),
        "name": f'{d.get("givenName", "")} {d.get("familyName", "")}'.strip(),
        "pos": x.get("positionText") or x.get("position") or "",
        "points": _points(x.get("points")),
    }


def _finish(car):
    """완주 순위(숫자)면 int, 리타이어·실격 등은 None."""
    return int(car["pos"]) if str(car["pos"]).isdigit() else None


def _build_h2h(rows, drivers):
    """같은 시즌 같은 팀의 주전 두 드라이버 맞대결(H2H) 전적.

    출전 수가 가장 많은 두 드라이버가 함께 출전한 레이스만 비교한다.
    레이스: 둘 다 완주하면 순위가 높은 쪽, 한쪽만 완주하면 완주한 쪽, 둘 다 미완주면 무승부.
    그리드: 둘 다 정상 그리드(>0, 피트레인 출발 제외)일 때 앞선 쪽.
    """
    if len(drivers) < 2:
        return None
    pair = sorted(drivers, key=lambda d: (-d["races"], -d["points"], d["name"]))[:2]
    # 포인트가 높은 쪽을 왼쪽에 둔다(동점이면 출전 수·이름순)
    a, b = sorted(pair, key=lambda d: (-d["points"], -d["races"], d["name"]))
    aid, bid = a["id"], b["id"]

    shared = 0
    race_h2h = [0, 0]
    grid_h2h = [0, 0]
    fin_a, fin_b = [], []

    for row in rows:
        by_id = {c["id"]: c for c in row.get("cars") or []}
        ca, cb = by_id.get(aid), by_id.get(bid)
        if not ca or not cb:
            continue
        shared += 1
        fa, fb = _finish(ca), _finish(cb)
        if fa is not None:
            fin_a.append(fa)
        if fb is not None:
            fin_b.append(fb)
        if fa is not None and fb is not None:
            if fa < fb:
                race_h2h[0] += 1
            elif fb < fa:
                race_h2h[1] += 1
        elif fa is not None:
            race_h2h[0] += 1
        elif fb is not None:
            race_h2h[1] += 1

        ga, gb = ca.get("grid"), cb.get("grid")
        if ga and gb and ga > 0 and gb > 0:
            if ga < gb:
                grid_h2h[0] += 1
            elif gb < ga:
                grid_h2h[1] += 1

    if shared == 0:
        return None
    return {
        "shared_races": shared,
        "drivers": [
            {"id": a["id"], "name": a["name"], "points": a["points"], "races": a["races"],
             "avg_finish": round(sum(fin_a) / len(fin_a), 1) if fin_a else None},
            {"id": b["id"], "name": b["name"], "points": b["points"], "races": b["races"],
             "avg_finish": round(sum(fin_b) / len(fin_b), 1) if fin_b else None},
        ],
        "race": race_h2h,
        "grid": grid_h2h,
    }


def _build_season(races, sprints):
    """Jolpica 응답 2종 → {"stats", "rounds", "drivers"}. (네트워크 없는 순수 함수)"""
    rounds = {}

    def slot(race):
        n = _int(race.get("round"))
        return rounds.setdefault(n, {"round": n, "name": race.get("raceName", ""),
                                     "date": race.get("date", ""), "cars": [], "sprint": []})

    for race in races:
        row = slot(race)
        for x in race.get("Results") or []:
            row["cars"].append({**_car(x), "grid": _int(x.get("grid")), "status": x.get("status", ""),
                                "fastest_lap": (x.get("FastestLap") or {}).get("rank") == "1"})
    for race in sprints:
        slot(race)["sprint"] = [_car(x) for x in race.get("SprintResults") or []]

    rows = [rounds[k] for k in sorted(k for k in rounds if k is not None)]
    drivers = {}
    for row in rows:
        # 좋은 결과가 먼저 오게: 완주 순위 → 미완주
        row["cars"].sort(key=lambda c: (_finish(c) is None, _finish(c) or 0))
        row["sprint"].sort(key=lambda c: (_finish(c) is None, _finish(c) or 0))
        row["points"] = sum(c["points"] for c in row["cars"]) + sum(c["points"] for c in row["sprint"])
        for kind in ("cars", "sprint"):
            for c in row[kind]:
                d = drivers.setdefault(c["id"], {"id": c["id"], "name": c["name"], "races": 0, "points": 0,
                                                 "wins": 0, "podiums": 0, "best_finish": None})
                d["points"] += c["points"]
                if kind == "cars":
                    d["races"] += 1
                    pos = _finish(c)
                    if pos:
                        d["wins"] += pos == 1
                        d["podiums"] += pos <= 3
                        d["best_finish"] = pos if d["best_finish"] is None else min(d["best_finish"], pos)

    raced = [r for r in rows if r["cars"]]
    cars = [c for r in raced for c in r["cars"]]
    finishes = [p for p in map(_finish, cars) if p]
    sprinted = [r for r in rows if r["sprint"]]
    stats = {
        "races": len(raced),
        "wins": sum(1 for p in finishes if p == 1),
        "podiums": sum(1 for p in finishes if p <= 3),            # 차 단위
        "one_twos": sum(1 for r in raced if {1, 2} <= {_finish(c) for c in r["cars"]}),
        "poles": sum(1 for r in raced if any(c["grid"] == 1 for c in r["cars"])),
        "fastest_laps": sum(1 for c in cars if c["fastest_lap"]),
        "best_finish": min(finishes) if finishes else None,
        "dnf": len(cars) - len(finishes),                         # 리타이어·실격·미분류(차 단위)
        "race_points": sum(c["points"] for c in cars),
        "sprints": len(sprinted),
        "sprint_wins": sum(1 for r in sprinted if any(_finish(c) == 1 for c in r["sprint"])),
        "sprint_points": sum(c["points"] for r in sprinted for c in r["sprint"]),
    }
    ranked = sorted(drivers.values(), key=lambda d: (-d["points"], -d["races"], d["name"]))
    return {"stats": stats, "rounds": rows, "drivers": ranked, "h2h": _build_h2h(rows, ranked)}


def _all_races(path, max_pages=MAX_PAGES):
    """한 시즌 한 팀의 결과 전부. 100건이 넘으면 이어서 받아 라운드별로 다시 묶는다.

    요즘은 한 시즌에 50건쯤이지만, 한 팀 이름으로 여러 대가 나오던 시절(1970년 마치는
    104건)에는 한 번에 다 오지 않는다. 한 라운드가 두 쪽에 걸쳐 올 수도 있다.
    """
    merged, offset = {}, 0
    for _ in range(max_pages):
        data = _jolpi(f"{path}.json?limit={PAGE}&offset={offset}")
        for race in data["RaceTable"]["Races"]:
            have = merged.setdefault(race.get("round"), race)
            if have is not race:
                for key in ("Results", "SprintResults"):
                    if key in race:
                        have[key] = have.get(key, []) + race[key]
        offset += PAGE
        if offset >= _int(data.get("total"), 0):
            break
    return list(merged.values())


def _fetch_season(team_id, year):
    base = f"{year}/constructors/{team_id}"
    with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        races, sprints = ex.map(lambda p: _all_races(f"{base}/{p}"), ("results", "sprint"))
    return _build_season(races, sprints)


def _season(team_id, year, cur_year, cur_stamp):
    """그 시즌 성적 + 챔피언십 순위(연도 순위표에서)."""
    data = dict(_cached(f"team_{team_id}_{year}.json", _stamp_for(year, cur_year, cur_stamp),
                        lambda: _fetch_season(team_id, year)))
    standing = {}
    if year >= FIRST_TITLE_YEAR:
        standing = _year_standings(year, cur_year, cur_stamp)["teams"].get(team_id) or {}
    data["year"] = year
    data["position"] = standing.get("position")
    data["points"] = standing.get("points")       # 공식 점수(감점·실격 반영). 없으면 None
    if "h2h" not in data:                         # 이전 캐시 파일도 즉시 H2H 를 채워 준다
        data["h2h"] = _build_h2h(data.get("rounds") or [], data.get("drivers") or [])
    return data


# ---- 현재 그리드에서의 표시 정보 (순위·드라이버) --------------------------------
def _grid_info(team_id):
    """지금 순위표에 있는 팀이면 순위·점수·드라이버 목록. 아니면 None."""
    with get_conn() as conn:
        teams = conn.execute(
            "SELECT team_id, points, wins, podiums FROM constructors ORDER BY points DESC, rowid"
        ).fetchall()
        row = next(((i, t) for i, t in enumerate(teams, 1) if t["team_id"].lower() == team_id), None)
        if not row:
            return None
        year = stored_season(conn)[0]
        drivers = conn.execute("""
            SELECT d.driver_id, d.driver_name, d.driver_number, d.points
            FROM drivers d
            WHERE d.team_id = ?
            ORDER BY d.points DESC, d.driver_number
        """, (row[1]["team_id"],)).fetchall()
        numbers = {d["driver_id"]: d["driver_number"] for d in drivers if d["driver_id"]}
        photos = resolve_driver_photos(conn, list(numbers), season=year, numbers=numbers)
    rank, t = row
    return {
        "standing": {"rank": rank, "points": t["points"], "wins": t["wins"], "podiums": t["podiums"]},
        "drivers": [{"id": d["driver_id"], "name": d["driver_name"], "number": d["driver_number"],
                     "points": d["points"],
                     "image_url": photos.get(d["driver_id"], DEFAULT_DRIVER_IMAGE)}
                    for d in drivers],
    }


# def 인 이유: 외부 API·파일·DB 가 전부 블로킹이라 스레드풀에서 돌린다(라이브 방송을 막지 않게).
@router.get("/api/teams/{team_id}")
def api_team(team_id: str):
    """기본 정보 + 통산 합계 + (현역이면) 순위·드라이버 + 기본 시즌 성적."""
    if not _ID_RE.match(team_id):
        return _not_found()
    cur_year, stamp, _ = _season_state()
    try:
        career = _career(team_id, stamp)
    except Exception as e:
        return _upstream(e, f"팀 {team_id} 통산")
    if career is None:
        return _not_found()

    out = dict(career)
    grid = _grid_info(team_id)
    out["logo"] = team_logo(team_id)
    out["on_grid"] = bool(grid)
    out["standing"] = grid["standing"] if grid else None
    out["drivers"] = grid["drivers"] if grid else []

    # 처음 보여줄 시즌: 현역이면 순위 시즌, 아니면 마지막으로 참가한 시즌
    years = career.get("years") or []
    default = cur_year if (grid and cur_year) else (years[-1] if years else cur_year)
    out["season"] = None
    if default:
        try:
            out["season"] = _season(team_id, default, cur_year, stamp)
        except Exception as e:                  # 시즌 성적만 실패 → 나머지는 보여준다
            log.warning("팀 %s %s 시즌 로드 실패: %s", team_id, default, e)
    return out


@router.get("/api/teams/{team_id}/seasons/{year}")
def api_team_season(team_id: str, year: int):
    if not _ID_RE.match(team_id) or not 1950 <= year <= 2100:
        return _not_found()
    cur_year, stamp, _ = _season_state()
    try:
        return _season(team_id, year, cur_year, stamp)
    except Exception as e:
        return _upstream(e, f"팀 {team_id} {year} 시즌")


@router.get("/api/teams/{team_id}/history")
def api_team_history(team_id: str):
    """시즌별 이력(연도·순위·포인트·우승) + 컨스트럭터 챔피언 횟수.

    상세 본문과 따로 받는다. 연도마다 순위표를 한 번씩 불러야 해서(페라리는 69시즌)
    처음에는 오래 걸린다. 순위표는 연도 단위로 쌓이므로 한 팀을 열면 다른 팀도 빨라진다.
    중간에 호출 제한에 걸리면 받은 해까지만 주고("complete": false) 다음에 이어서 채운다.
    """
    if not _ID_RE.match(team_id):
        return _not_found()
    cur_year, stamp, finished = _season_state()
    try:
        career = _career(team_id, stamp)
    except Exception as e:
        return _upstream(e, f"팀 {team_id} 이력")
    if career is None:
        return _not_found()
    years = sorted((y for y in career.get("years") or [] if y >= FIRST_TITLE_YEAR), reverse=True)

    def table(year):
        try:
            return _year_standings(year, cur_year, stamp)
        except Exception as e:            # 그 해만 비워 두고 나머지는 보여준다
            if not isinstance(e, JolpicaBusy):
                log.warning("%s 컨스트럭터 순위표 로드 실패: %s", year, e)
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        tables = list(ex.map(table, years))
    missing = [y for y, t in zip(years, tables) if t is None]

    seasons = []
    for year, tbl in zip(years, tables):
        st = tbl["teams"].get(team_id) if tbl else None
        if not st:                        # 못 받은 해, 또는 순위표에 오르지 못한 해
            continue
        # 진행 중인 시즌의 1위는 아직 챔피언이 아니다
        final = bool(cur_year and year < cur_year) or (year == cur_year and finished)
        seasons.append({"year": year, "position": st["position"], "points": st["points"],
                        "wins": st["wins"], "final": final})
    done = [s["position"] for s in seasons if s["final"] and s["position"]]
    return {
        "seasons": seasons,
        "titles": sum(1 for p in done if p == 1),
        "best_position": min(done) if done else None,
        "complete": not missing,          # False 면 호출 제한 등으로 일부 시즌이 빠져 있다
        "missing": missing,
        "retry_in": jolpica_retry_in() if missing else 0,   # 이만큼(초) 뒤에 다시 물으면 이어서 채운다
        "first_title_year": FIRST_TITLE_YEAR,
    }
