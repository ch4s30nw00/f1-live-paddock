"""드라이버 상세 (통산 기록 · 시즌별 기록 · 라운드별 결과) — 드라이버 페이지용.

전부 Jolpica/Ergast 에서 가져온다. 드라이버 한 명을 그리는 데 호출이 10번쯤 필요해서
(통산 합계 5 + 시즌 3 + 기본 정보·출전 시즌 2) 캐시가 핵심이다.

  캐시 열쇠 = "순위 시즌-라운드" (예: "2026-23", app_meta 에 적힌 값)
    → 새 라운드 결과가 순위에 반영되면 열쇠가 바뀌어 저절로 다시 받는다.
       시간(TTL)으로 끊지 않으므로 오프시즌에는 한 번 받은 뒤 다시 부르지 않는다.
  지난 시즌 자료(그 해 순위표, 그 해 드라이버 성적)는 바뀌지 않으므로 "final" 로 영구 보관.
  연도별 순위표는 드라이버가 아니라 '연도' 단위로 저장한다 → 해밀턴을 한 번 열면
    2007~ 순위표가 다 쌓이고, 다른 드라이버의 시즌 이력은 그걸 그대로 쓴다.

호출 간격과 제한(429) 처리는 results._jolpi 가 맡는다. 제한에 걸리면 받아 둔 것만으로
응답한다 — 시즌 이력은 "complete": false 로 일부만 주고, 다음에 열 때 나머지를 채운다.
server.py 는 이 모듈의 router 를 등록만 한다.
"""
import re
import concurrent.futures
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from db import (
    DEFAULT_DRIVER_IMAGE,
    driver_photos_by_year,
    driver_profile_index,
    get_conn,
    lookup_driver_profile,
    resolve_driver_photo,
    stored_season,
)
from log_config import get_logger
from results import JolpicaBusy, _jolpi, _res_cache_read, _res_cache_write, jolpica_retry_in, single_flight

log = get_logger(__name__)
router = APIRouter()

# driverId 는 외부 API 주소와 캐시 파일 이름에 그대로 들어간다 → 형식을 강제한다
_ID_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_WORKERS = 3          # 동시에 띄우는 조회 수 (간격 제한은 _jolpi 가 건다)


def _int(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _points(v):
    """'25' → 25, '12.5' → 12.5 (하프 포인트 레이스)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0
    return int(f) if f == int(f) else f


def _saved(name):
    """파일 캐시 {"stamp", "data"}. 없거나 모양이 다르면 None."""
    hit = _res_cache_read(name)
    return hit if isinstance(hit, dict) and "data" in hit else None


def _cached(name, stamp, fetch):
    """stamp 가 같으면 파일 캐시, 다르면 새로 받아 저장. 같은 것을 동시에 찾으면 한 번만 받는다.

    새로 받다가 실패하면 낡은 캐시라도 돌려준다 — 한 라운드 묵은 기록이 빈 화면보다 낫다.
    fetch 가 None(없는 드라이버)을 주면 저장하지 않는다.
    """
    hit = _saved(name)
    if hit and hit.get("stamp") == stamp:
        return hit["data"]
    return single_flight((name, stamp), lambda: _refresh(name, stamp, fetch))


def _refresh(name, stamp, fetch):
    hit = _saved(name)                # 차례를 잡는 사이에 앞 요청이 막 저장했을 수 있다
    if hit and hit.get("stamp") == stamp:
        return hit["data"]
    try:
        data = fetch()
    except Exception as e:
        if hit:
            log.warning("%s 갱신 실패, 이전 캐시 사용: %s", name, e)
            return hit["data"]
        raise
    if data is not None:
        _res_cache_write(name, {"stamp": stamp, "data": data})
    return data


def _season_state():
    """(순위 시즌, 캐시 열쇠, 그 시즌이 끝났는지)."""
    with get_conn() as conn:
        year, rnd, total = stored_season(conn)
    finished = total is not None and rnd is not None and rnd >= total
    return year, f"{year}-{rnd}", finished


def _stamp_for(year, cur_year, cur_stamp):
    """지난 시즌 자료는 영구("final"), 진행 중인(또는 가장 최근) 시즌은 라운드 열쇠."""
    return "final" if (cur_year and year < cur_year) else cur_stamp


# ---- 통산: 기본 정보 + 합계 + 출전 시즌 ---------------------------------------
def _total(path):
    """조건에 맞는 결과가 몇 건인지만 묻는다(limit=1 로 받고 total 만 읽는다)."""
    return _int(_jolpi(f"{path}.json?limit=1")["total"], 0)


def _fetch_career(driver_id):
    base = f"drivers/{driver_id}"
    # 첫 호출 하나로 '출전 횟수(total)'와 기본 정보(결과 안의 Driver)를 같이 얻는다
    first = _jolpi(f"{base}/results.json?limit=1")
    races = _int(first["total"], 0)
    if races:
        d = first["RaceTable"]["Races"][0]["Results"][0]["Driver"]
    else:                                # 레이스에 나선 적 없음 → 드라이버가 있는지부터 확인
        info = _jolpi(f"{base}.json")["DriverTable"]["Drivers"]
        if not info:
            return None                  # 그런 드라이버 없음
        d = info[0]
    paths = {
        "wins": f"{base}/results/1",
        "p2": f"{base}/results/2",
        "p3": f"{base}/results/3",
        "poles": f"{base}/qualifying/1",   # 퀄리파잉 1위 횟수
    }
    t = {k: 0 for k in paths}
    years = []
    if races:
        with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as ex:
            seasons = ex.submit(_jolpi, f"{base}/seasons.json?limit=100")
            t = dict(zip(paths, ex.map(_total, paths.values())))
            years = sorted(_int(x["season"]) for x in seasons.result()["SeasonTable"]["Seasons"])
    return {
        "id": driver_id,
        "name": f'{d.get("givenName", "")} {d.get("familyName", "")}'.strip(),
        "code": d.get("code"),
        "number": _int(d.get("permanentNumber")),
        "nationality": d.get("nationality"),
        "date_of_birth": d.get("dateOfBirth"),
        "career": {"races": races, "wins": t["wins"],
                   "podiums": t["wins"] + t["p2"] + t["p3"], "poles": t["poles"]},
        "years": [y for y in years if y],
    }


def _career(driver_id, stamp):
    return _cached(f"driver_{driver_id}.json", stamp, lambda: _fetch_career(driver_id))


# ---- 연도별 순위표 (드라이버가 아니라 연도 단위로 보관) ------------------------
def _fetch_year_standings(year):
    lists = _jolpi(f"{year}/driverStandings.json?limit=100")["StandingsTable"]["StandingsLists"]
    if not lists:
        return {"round": None, "drivers": {}}
    return {
        "round": _int(lists[0].get("round")),
        "drivers": {
            x["Driver"]["driverId"]: {
                "position": _int(x.get("position")),     # 순위 없는 드라이버는 None
                "points": _points(x.get("points")),
                "wins": _int(x.get("wins"), 0),
                "teams": [c["name"] for c in x.get("Constructors", [])],
            }
            for x in lists[0]["DriverStandings"]
        },
    }


def _year_standings(year, cur_year, cur_stamp):
    return _cached(f"standings_{year}.json", _stamp_for(year, cur_year, cur_stamp),
                   lambda: _fetch_year_standings(year))


# ---- 한 시즌 성적: 레이스·스프린트·퀄리파잉을 라운드별로 합친다 ----------------
def _build_season(races, sprints, qualis):
    """Jolpica 응답 3종 → {"stats": {...}, "rounds": [...]}. (네트워크 없는 순수 함수)"""
    rounds = {}

    def slot(race):
        n = _int(race.get("round"))
        return rounds.setdefault(n, {"round": n, "name": race.get("raceName", ""),
                                     "date": race.get("date", "")})

    for race in races:
        x = (race.get("Results") or [{}])[0]
        slot(race).update({
            "team": x.get("Constructor", {}).get("name", ""),
            "grid": _int(x.get("grid")),
            "pos": x.get("positionText") or x.get("position") or "",
            "points": _points(x.get("points")),
            "status": x.get("status", ""),
            "fastest_lap": (x.get("FastestLap") or {}).get("rank") == "1",
        })
    for race in sprints:
        x = (race.get("SprintResults") or [{}])[0]
        slot(race).update({"sprint_pos": x.get("positionText") or x.get("position") or "",
                           "sprint_points": _points(x.get("points"))})
    for race in qualis:
        x = (race.get("QualifyingResults") or [{}])[0]
        slot(race)["quali_pos"] = _int(x.get("position"))

    rows = [rounds[k] for k in sorted(k for k in rounds if k is not None)]
    raced = [r for r in rows if "pos" in r]
    finishes = [int(r["pos"]) for r in raced if str(r["pos"]).isdigit()]   # 완주 순위만
    sprinted = [r for r in rows if "sprint_pos" in r]
    stats = {
        "races": len(raced),
        "wins": sum(1 for p in finishes if p == 1),
        "podiums": sum(1 for p in finishes if p <= 3),
        "top10": sum(1 for p in finishes if p <= 10),
        "best_finish": min(finishes) if finishes else None,
        "dnf": len(raced) - len(finishes),          # 리타이어·실격·미분류
        "poles": sum(1 for r in rows if r.get("quali_pos") == 1),
        "fastest_laps": sum(1 for r in raced if r["fastest_lap"]),
        "race_points": sum(r["points"] for r in raced),
        "sprints": len(sprinted),
        "sprint_wins": sum(1 for r in sprinted if r["sprint_pos"] == "1"),
        "sprint_points": sum(r["sprint_points"] for r in sprinted),
    }
    return {"stats": stats, "rounds": rows}


def _fetch_season(driver_id, year):
    base = f"{year}/drivers/{driver_id}"
    with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        races, sprints, qualis = ex.map(
            lambda p: _jolpi(f"{base}/{p}.json?limit=100")["RaceTable"]["Races"],
            ("results", "sprint", "qualifying"))
    return _build_season(races, sprints, qualis)


def _season(driver_id, year, cur_year, cur_stamp):
    """그 시즌 성적 + 챔피언십 순위(연도 순위표에서)."""
    data = dict(_cached(f"driver_{driver_id}_{year}.json", _stamp_for(year, cur_year, cur_stamp),
                        lambda: _fetch_season(driver_id, year)))
    standing = _year_standings(year, cur_year, cur_stamp)["drivers"].get(driver_id) or {}
    data["year"] = year
    data["position"] = standing.get("position")
    data["points"] = standing.get("points")
    data["teams"] = standing.get("teams", [])
    return data


# ---- 현재 그리드에서의 표시 정보 (팀·사진·소개) --------------------------------
def _grid_info(driver_id):
    """지금 순위표에 있는 드라이버면 팀·사진·소개. 아니면 None.

    프로필과 사진은 driver_id 기준으로 묶는다. 같은 번호를 쓰던 은퇴 드라이버에게
    현역 사진이 가거나, 새 시즌 번호 변경으로 엉뚱한 사진이 붙는 일을 막는다.
    """
    with get_conn() as conn:
        year = stored_season(conn)[0]
        row = conn.execute("""
            SELECT d.driver_number, c.team_id, c.team_name
            FROM drivers d
            JOIN constructors c ON d.team_id = c.team_id
            WHERE d.driver_id = ?
        """, (driver_id,)).fetchone()
        if not row:
            return None
        by_id, by_num = driver_profile_index(conn)
        prof = lookup_driver_profile(by_id, by_num, driver_id, row["driver_number"])
        same_season = bool(prof and (year is None or prof["season"] == year))
        image_url = resolve_driver_photo(conn, driver_id, season=year, driver_number=row["driver_number"])
    return {"number": row["driver_number"], "team": row["team_name"], "team_id": row["team_id"].lower(),
            "image_url": image_url,
            "car_model": prof["car_model"] if same_season else None,
            "career_bio": prof["career_bio"] if same_season else None}


def _photo_for(driver_id, season=None):
    """현역이 아닌 과거·은퇴 드라이버도 driver_photos 에 저장된 사진이 있으면 반환."""
    with get_conn() as conn:
        return resolve_driver_photo(conn, driver_id, season=season)


def _photos_by_year(driver_id):
    """드라이버의 시즌별 프로필 사진 맵 {'2024': url, ...}."""
    with get_conn() as conn:
        return driver_photos_by_year(conn, driver_id)


def _not_found():
    return JSONResponse({"error": "not_found"}, status_code=404)


def _upstream(e, what):
    log.warning("드라이버 %s 로드 실패: %s", what, e)
    busy = isinstance(e, JolpicaBusy)
    return JSONResponse({"error": "busy" if busy else "upstream"}, status_code=503 if busy else 502)


# def 인 이유: 외부 API·파일·DB 가 전부 블로킹이라 스레드풀에서 돌린다(라이브 방송을 막지 않게).
@router.get("/api/drivers/{driver_id}")
def api_driver(driver_id: str):
    """기본 정보 + 통산 합계 + (현역이면) 팀·사진 + 기본 시즌 성적."""
    if not _ID_RE.match(driver_id):
        return _not_found()
    cur_year, stamp, _ = _season_state()
    try:
        career = _career(driver_id, stamp)
    except Exception as e:
        return _upstream(e, f"{driver_id} 통산")
    if career is None:
        return _not_found()

    out = dict(career)
    grid = _grid_info(driver_id)
    out["on_grid"] = bool(grid)
    out["team"] = grid["team"] if grid else None
    out["team_id"] = grid["team_id"] if grid else None       # 팀 페이지 주소(#team/<id>)
    out["image_url"] = (grid and grid["image_url"]) or _photo_for(driver_id, season=cur_year) or DEFAULT_DRIVER_IMAGE
    out["photos"] = _photos_by_year(driver_id)
    out["car_model"] = grid["car_model"] if grid else None
    out["career_bio"] = grid["career_bio"] if grid else None
    if grid and grid["number"]:
        out["number"] = grid["number"]          # 올해 실제로 달고 뛴 번호가 우선

    # 처음 보여줄 시즌: 현역이면 순위 시즌, 아니면 마지막으로 뛴 시즌
    years = career.get("years") or []
    default = cur_year if (grid and cur_year) else (years[-1] if years else cur_year)
    out["season"] = None
    if default:
        try:
            out["season"] = _season(driver_id, default, cur_year, stamp)
        except Exception as e:                  # 시즌 성적만 실패 → 나머지는 보여준다
            log.warning("드라이버 %s %s 시즌 로드 실패: %s", driver_id, default, e)
    return out


@router.get("/api/drivers/{driver_id}/seasons/{year}")
def api_driver_season(driver_id: str, year: int):
    if not _ID_RE.match(driver_id) or not 1950 <= year <= 2100:
        return _not_found()
    cur_year, stamp, _ = _season_state()
    try:
        return _season(driver_id, year, cur_year, stamp)
    except Exception as e:
        return _upstream(e, f"{driver_id} {year} 시즌")


@router.get("/api/drivers/{driver_id}/history")
def api_driver_history(driver_id: str):
    """시즌별 이력(연도·팀·순위·포인트·우승) + 챔피언 횟수.

    상세 본문과 따로 받는다. 연도마다 순위표를 한 번씩 불러야 해서(해밀턴은 20시즌)
    처음에는 몇 초가 걸리기 때문이다. 연도별 순위표가 쌓인 뒤로는 바로 나온다.
    중간에 호출 제한에 걸리면 받은 해까지만 주고("complete": false) 다음에 이어서 채운다.
    """
    if not _ID_RE.match(driver_id):
        return _not_found()
    cur_year, stamp, finished = _season_state()
    try:
        career = _career(driver_id, stamp)
    except Exception as e:
        return _upstream(e, f"{driver_id} 이력")
    if career is None:
        return _not_found()
    years = sorted(career.get("years") or [], reverse=True)

    def table(year):
        try:
            return _year_standings(year, cur_year, stamp)
        except Exception as e:            # 그 해만 비워 두고 나머지는 보여준다
            if not isinstance(e, JolpicaBusy):
                log.warning("%s 순위표 로드 실패: %s", year, e)
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        tables = list(ex.map(table, years))
    missing = [y for y, t in zip(years, tables) if t is None]

    seasons = []
    for year, tbl in zip(years, tables):
        st = tbl["drivers"].get(driver_id) if tbl else None
        if not st:                    # 못 받은 해, 또는 프랙티스만 뛴 해(순위표에 없다)
            continue
        # 진행 중인 시즌의 1위는 아직 챔피언이 아니다
        final = bool(cur_year and year < cur_year) or (year == cur_year and finished)
        seasons.append({"year": year, "position": st["position"], "points": st["points"],
                        "wins": st["wins"], "teams": st["teams"], "final": final})
    done = [s["position"] for s in seasons if s["final"] and s["position"]]
    return {
        "seasons": seasons,
        "titles": sum(1 for p in done if p == 1),
        "best_position": min(done) if done else None,
        "complete": not missing,          # False 면 호출 제한 등으로 일부 시즌이 빠져 있다
        "missing": missing,
        "retry_in": jolpica_retry_in() if missing else 0,   # 이만큼(초) 뒤에 다시 물으면 이어서 채운다
    }


# ---- 임의 드라이버 1:1 비교 (/api/compare) -------------------------------------
def _finish_num(row):
    pos = str(row.get("pos", ""))
    return int(pos) if pos.isdigit() else None


def _build_driver_h2h(sa, sb):
    """두 드라이버의 같은 시즌 라운드별 맞대결(레이스·퀄리파잉·평균 완주 순위)."""
    if not sa or not sb:
        return None
    ra = {r["round"]: r for r in sa.get("rounds") or [] if r.get("round") is not None}
    rb = {r["round"]: r for r in sb.get("rounds") or [] if r.get("round") is not None}
    common = sorted(set(ra) & set(rb))
    if not common:
        return None

    shared_races = 0
    race_h2h = [0, 0]
    quali_h2h = [0, 0]
    fin_a, fin_b = [], []

    for rnd in common:
        xa, xb = ra[rnd], rb[rnd]
        if "pos" in xa and "pos" in xb:
            shared_races += 1
            fa, fb = _finish_num(xa), _finish_num(xb)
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

        qa, qb = xa.get("quali_pos"), xb.get("quali_pos")
        if qa and qb and qa > 0 and qb > 0:
            if qa < qb:
                quali_h2h[0] += 1
            elif qb < qa:
                quali_h2h[1] += 1

    if shared_races == 0 and quali_h2h == [0, 0]:
        return None
    return {
        "shared_races": shared_races,
        "race": race_h2h,
        "quali": quali_h2h,
        "avg_finish": [
            round(sum(fin_a) / len(fin_a), 1) if fin_a else None,
            round(sum(fin_b) / len(fin_b), 1) if fin_b else None,
        ],
    }


def _driver_profile(driver_id, stamp):
    career = _career(driver_id, stamp)
    if career is None:
        return None
    out = dict(career)
    grid = _grid_info(driver_id)
    out["on_grid"] = bool(grid)
    out["team"] = grid["team"] if grid else None
    out["team_id"] = grid["team_id"] if grid else None
    out["image_url"] = (grid and grid["image_url"]) or _photo_for(driver_id) or DEFAULT_DRIVER_IMAGE
    out["photos"] = _photos_by_year(driver_id)
    if grid and grid["number"]:
        out["number"] = grid["number"]
    return out


@router.get("/api/compare")
def api_compare(a: str, b: str, year: Optional[int] = None):
    """두 드라이버의 통산 기록과 공통 시즌 성적·맞대결(H2H) 비교."""
    if not (_ID_RE.match(a) and _ID_RE.match(b)):
        return _not_found()
    if a == b:
        return JSONResponse({"error": "same_driver"}, status_code=400)
    if year is not None and not 1950 <= year <= 2100:
        return _not_found()

    cur_year, stamp, _ = _season_state()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            pa, pb = list(ex.map(lambda did: _driver_profile(did, stamp), (a, b)))
    except Exception as e:
        return _upstream(e, f"{a} vs {b} 비교")
    if pa is None or pb is None:
        return _not_found()

    shared_years = sorted(set(pa.get("years") or []) & set(pb.get("years") or []), reverse=True)
    pick_year = year if year is not None else (shared_years[0] if shared_years else None)

    sa = sb = None
    if pick_year is not None:
        def load_season(did, years):
            if pick_year not in (years or []):
                return None
            try:
                return _season(did, pick_year, cur_year, stamp)
            except Exception as e:
                log.warning("드라이버 비교 %s %s 시즌 로드 실패: %s", did, pick_year, e)
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            sa, sb = list(ex.map(lambda item: load_season(*item), ((a, pa.get("years")), (b, pb.get("years")))))

    pa["season"] = sa
    pb["season"] = sb
    return {
        "a": pa,
        "b": pb,
        "year": pick_year,
        "shared_years": shared_years,
        "h2h": _build_driver_h2h(sa, sb),
    }
