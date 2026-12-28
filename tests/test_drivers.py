"""드라이버 상세 (drivers.py) — 통산·시즌 기록 조립, 캐시, 호출 제한 대응.

외부 API(Jolpica)는 경로별 응답을 정해 주는 가짜로 바꾸고, 파일 캐시는 메모리로 바꾼다.
"""
import pytest

import db
import drivers
import results
import schedule
import standings


# --- 가짜 Jolpica -----------------------------------------------------------
DRIVER = {"driverId": "antonelli", "permanentNumber": "12", "code": "ANT",
          "givenName": "Andrea Kimi", "familyName": "Antonelli",
          "dateOfBirth": "2006-08-25", "nationality": "Italian"}


def _total(n, driver=DRIVER):
    races = [{"Results": [{"Driver": driver}]}] if n else []
    return {"total": str(n), "RaceTable": {"Races": races}}


def _seasons(*years):
    return {"SeasonTable": {"Seasons": [{"season": str(y)} for y in years]}}


def _standings(rnd, rows):
    """rows: (driverId, position, points, wins, team)"""
    return {"StandingsTable": {"StandingsLists": [{"round": str(rnd), "DriverStandings": [
        {"position": str(pos), "points": str(pts), "wins": str(wins),
         "Driver": {"driverId": did}, "Constructors": [{"name": team}]}
        for did, pos, pts, wins, team in rows]}]}}


def _race(rnd, name, pos, grid, points, status="Finished", fastest=False, team="Mercedes"):
    res = {"grid": str(grid), "positionText": str(pos), "points": str(points), "status": status,
           "Constructor": {"name": team}}
    if fastest:
        res["FastestLap"] = {"rank": "1"}
    return {"round": str(rnd), "raceName": name, "date": f"2026-03-{rnd:02d}", "Results": [res]}


def _sprint(rnd, name, pos, points):
    return {"round": str(rnd), "raceName": name, "date": f"2026-03-{rnd:02d}",
            "SprintResults": [{"positionText": str(pos), "points": str(points)}]}


def _quali(rnd, name, pos):
    return {"round": str(rnd), "raceName": name, "date": f"2026-03-{rnd:02d}",
            "QualifyingResults": [{"position": str(pos)}]}


def _races(*items):
    return {"RaceTable": {"Races": list(items)}}


SEASON_2026 = {
    "2026/drivers/antonelli/results": _races(
        _race(1, "Australian Grand Prix", 2, 2, 18),
        _race(2, "Chinese Grand Prix", 1, 1, 25, fastest=True),
        _race(3, "Japanese Grand Prix", "R", 3, 0, status="Retired")),
    "2026/drivers/antonelli/sprint": _races(_sprint(2, "Chinese Grand Prix", 1, 8)),
    "2026/drivers/antonelli/qualifying": _races(
        _quali(1, "Australian Grand Prix", 2), _quali(2, "Chinese Grand Prix", 1),
        _quali(3, "Japanese Grand Prix", 3), _quali(4, "Bahrain Grand Prix", 5)),   # R4 는 예선만
}

SEASON_2025 = {
    "2025/drivers/antonelli/results": _races(_race(1, "Australian Grand Prix", 4, 16, 12)),
    "2025/drivers/antonelli/sprint": _races(),
    "2025/drivers/antonelli/qualifying": _races(_quali(1, "Australian Grand Prix", 16)),
}

CAREER = {
    "drivers/antonelli/results": _total(47),
    "drivers/antonelli/results/1": _total(10),
    "drivers/antonelli/results/2": _total(4),
    "drivers/antonelli/results/3": _total(7),
    "drivers/antonelli/qualifying/1": _total(11),
    "drivers/antonelli/seasons": _seasons(2025, 2026),
}

STANDINGS = {
    "2026/driverStandings": _standings(23, [("antonelli", 1, 442, 10, "Mercedes"),
                                            ("max_verstappen", 2, 341, 6, "Red Bull")]),
    "2025/driverStandings": _standings(24, [("norris", 1, 423, 7, "McLaren"),
                                            ("antonelli", 7, 150, 0, "Mercedes")]),
}


@pytest.fixture
def jolpi(monkeypatch):
    """경로(쿼리 제외) → 응답. 값이 Exception 이면 그 호출은 실패한다. 파일 캐시는 메모리로."""
    routes, calls, cache = {}, [], {}

    def fake(path):
        key = path.split(".json")[0]
        calls.append(key)
        if key not in routes:
            raise AssertionError(f"예상하지 못한 호출: {path}")
        resp = routes[key]
        if isinstance(resp, Exception):
            raise resp
        return resp

    monkeypatch.setattr(drivers, "_jolpi", fake)
    monkeypatch.setattr(drivers, "_res_cache_read", lambda name: cache.get(name))
    monkeypatch.setattr(drivers, "_res_cache_write", lambda name, data: cache.__setitem__(name, data))
    routes.update(CAREER)
    routes.update(SEASON_2026)
    routes.update(SEASON_2025)
    routes.update(STANDINGS)
    return routes, calls, cache


def _seed(year=2026, rnd=23, total=23):
    """동기화가 끝난 상태: 순위표(안토넬리 포함)와 시즌 정보."""
    with db.get_conn() as conn:
        conn.execute("INSERT INTO constructors (team_id, team_name, points) VALUES ('MERCEDES', 'Mercedes', 736)")
        conn.execute("INSERT INTO drivers (driver_number, driver_name, team_id, points, driver_id) "
                     "VALUES (12, 'Andrea Kimi Antonelli', 'MERCEDES', 442, 'antonelli')")
        _set_round(conn, year, rnd, total)


def _set_round(conn, year, rnd, total=23):
    db.meta_set(conn, "standings_year", year)
    db.meta_set(conn, "standings_round", rnd)
    db.meta_set(conn, "season_rounds", total)


# --- 시즌 성적 조립 (순수 함수) ------------------------------------------------
def test_시즌_성적은_레이스_스프린트_예선을_라운드로_합친다():
    s = drivers._build_season(SEASON_2026["2026/drivers/antonelli/results"]["RaceTable"]["Races"],
                              SEASON_2026["2026/drivers/antonelli/sprint"]["RaceTable"]["Races"],
                              SEASON_2026["2026/drivers/antonelli/qualifying"]["RaceTable"]["Races"])
    st = s["stats"]
    assert (st["races"], st["wins"], st["podiums"], st["top10"]) == (3, 1, 2, 2)
    assert st["best_finish"] == 1
    assert st["dnf"] == 1                              # 'R' 은 완주 순위가 아니다
    assert st["poles"] == 1 and st["fastest_laps"] == 1
    assert (st["race_points"], st["sprints"], st["sprint_wins"], st["sprint_points"]) == (43, 1, 1, 8)

    assert [r["round"] for r in s["rounds"]] == [1, 2, 3, 4]
    r2 = s["rounds"][1]
    assert (r2["pos"], r2["grid"], r2["quali_pos"], r2["sprint_pos"], r2["fastest_lap"]) == ("1", 1, 1, "1", True)
    assert s["rounds"][2]["pos"] == "R"
    assert "pos" not in s["rounds"][3]                 # 예선만 뛴 라운드는 출전으로 세지 않는다


def test_하프_포인트는_소수로_남긴다():
    assert drivers._points("12.5") == 12.5
    assert drivers._points("25") == 25 and isinstance(drivers._points("25"), int)
    assert drivers._points(None) == 0


def test_기록이_하나도_없는_시즌():
    s = drivers._build_season([], [], [])
    assert s["rounds"] == [] and s["stats"]["races"] == 0 and s["stats"]["best_finish"] is None


# --- /api/drivers/{id} --------------------------------------------------------
def test_현역_드라이버_상세(app_client, jolpi):
    client, _ = app_client
    _seed()
    body = client.get("/api/drivers/antonelli").json()

    assert body["name"] == "Andrea Kimi Antonelli" and body["code"] == "ANT"
    assert body["nationality"] == "Italian" and body["date_of_birth"] == "2006-08-25"
    assert body["career"] == {"races": 47, "wins": 10, "podiums": 21, "poles": 11}
    assert body["years"] == [2025, 2026]
    assert body["on_grid"] is True and body["team"] == "Mercedes" and body["number"] == 12
    assert body["image_url"]                                    # 프로필이 없으면 기본 이미지

    season = body["season"]
    assert season["year"] == 2026                               # 현역은 순위 시즌부터 보여준다
    assert (season["position"], season["points"], season["teams"]) == (1, 442, ["Mercedes"])
    assert season["stats"]["wins"] == 1 and len(season["rounds"]) == 4


def test_같은_라운드에서는_다시_부르지_않는다(app_client, jolpi):
    client, _ = app_client
    _, calls, _ = jolpi
    _seed()
    client.get("/api/drivers/antonelli")
    first = len(calls)
    assert first > 0
    assert client.get("/api/drivers/antonelli").status_code == 200
    assert len(calls) == first


def test_새_라운드가_반영되면_다시_받되_지난_시즌은_그대로(app_client, jolpi):
    client, _ = app_client
    _, calls, _ = jolpi
    _seed(rnd=22)
    client.get("/api/drivers/antonelli")
    client.get("/api/drivers/antonelli/seasons/2025")           # 지난 시즌 → 영구 보관
    calls.clear()

    with db.get_conn() as conn:
        _set_round(conn, 2026, 23)
    client.get("/api/drivers/antonelli")
    client.get("/api/drivers/antonelli/seasons/2025")
    assert "drivers/antonelli/results" in calls                  # 통산은 다시
    assert "2026/drivers/antonelli/results" in calls             # 올해 성적도 다시
    assert "2026/driverStandings" in calls
    assert not [c for c in calls if c.startswith("2025/")]       # 2025 는 다시 안 부른다


def test_갱신에_실패하면_이전_캐시를_쓴다(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed(rnd=22)
    assert client.get("/api/drivers/antonelli").status_code == 200

    with db.get_conn() as conn:
        _set_round(conn, 2026, 23)
    for key in list(routes):
        routes[key] = RuntimeError("Jolpica 다운")
    res = client.get("/api/drivers/antonelli")
    assert res.status_code == 200
    assert res.json()["career"]["wins"] == 10 and res.json()["season"]["year"] == 2026


def test_캐시도_없는데_실패하면_502_제한이면_503(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    routes["drivers/antonelli/results"] = RuntimeError("timeout")
    assert client.get("/api/drivers/antonelli").status_code == 502
    routes["drivers/antonelli/results"] = results.JolpicaBusy("429")
    res = client.get("/api/drivers/antonelli")
    assert res.status_code == 503 and res.json() == {"error": "busy"}


def test_시즌_성적만_실패하면_나머지는_보여준다(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    routes["2026/drivers/antonelli/results"] = RuntimeError("timeout")
    res = client.get("/api/drivers/antonelli")
    assert res.status_code == 200
    assert res.json()["season"] is None and res.json()["career"]["races"] == 47


def test_없는_드라이버는_404(app_client, jolpi):
    client, _ = app_client
    routes, _, cache = jolpi
    _seed()
    routes["drivers/nobody/results"] = _total(0)
    routes["drivers/nobody"] = {"DriverTable": {"Drivers": []}}
    assert client.get("/api/drivers/nobody").status_code == 404
    assert client.get("/api/drivers/nobody/history").status_code == 404
    assert not [k for k in cache if "nobody" in k]               # '없음'은 캐시에 남기지 않는다


@pytest.mark.parametrize("bad", ["Antonelli", "a-b", "a.b", "x" * 41, "..%2F..%2Fserver"])
def test_형식이_다른_id는_외부_호출_없이_404(app_client, jolpi, bad):
    """id 는 외부 API 주소와 캐시 파일 이름에 그대로 들어간다."""
    client, _ = app_client
    _, calls, _ = jolpi
    assert client.get(f"/api/drivers/{bad}").status_code == 404
    assert client.get(f"/api/drivers/{bad}/history").status_code == 404
    assert client.get(f"/api/drivers/{bad}/seasons/2026").status_code == 404
    assert calls == []


def test_레이스에_나선_적_없는_드라이버(app_client, jolpi):
    client, _ = app_client
    routes, calls, _ = jolpi
    _seed()
    routes["drivers/rookie/results"] = _total(0)
    routes["drivers/rookie"] = {"DriverTable": {"Drivers": [
        {"driverId": "rookie", "givenName": "New", "familyName": "Rookie"}]}}
    body = client.get("/api/drivers/rookie").json()
    assert body["name"] == "New Rookie" and body["years"] == []
    assert body["career"] == {"races": 0, "wins": 0, "podiums": 0, "poles": 0}
    assert "drivers/rookie/results/1" not in calls               # 출전이 없으면 합계는 묻지 않는다


def test_은퇴한_드라이버는_현역_정보를_붙이지_않는다(app_client, jolpi):
    """프로필은 카 넘버로 묶여 있다 — 같은 번호를 쓰는 현역의 사진이 가면 안 된다."""
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    old = {"driverId": "oldie", "permanentNumber": "12", "givenName": "Old", "familyName": "Timer"}
    for suffix in ("results", "results/1", "results/2", "results/3", "qualifying/1"):
        routes[f"drivers/oldie/{suffix}"] = _total(5, old)
    routes["drivers/oldie/seasons"] = _seasons(2019, 2020)
    for kind in ("results", "sprint", "qualifying"):
        routes[f"2020/drivers/oldie/{kind}"] = _races()
    routes["2020/driverStandings"] = _standings(17, [("oldie", 9, 60, 0, "Renault")])

    body = client.get("/api/drivers/oldie").json()
    assert body["on_grid"] is False and body["team"] is None and body["career_bio"] is None
    assert body["image_url"] == "/static/images/default.svg"
    assert body["season"]["year"] == 2020                        # 마지막으로 뛴 시즌
    assert body["season"]["position"] == 9 and body["season"]["teams"] == ["Renault"]


def test_시즌_연도_범위_밖은_404(app_client, jolpi):
    client, _ = app_client
    _seed()
    assert client.get("/api/drivers/antonelli/seasons/1900").status_code == 404
    assert client.get("/api/drivers/antonelli/seasons/2025").json()["position"] == 7


# --- /api/drivers/{id}/history ------------------------------------------------
def test_시즌_이력과_챔피언_횟수(app_client, jolpi):
    client, _ = app_client
    _seed(rnd=23, total=23)                                      # 2026 시즌 종료
    body = client.get("/api/drivers/antonelli/history").json()
    assert [s["year"] for s in body["seasons"]] == [2026, 2025]  # 최신순
    assert body["seasons"][0] == {"year": 2026, "position": 1, "points": 442, "wins": 10,
                                  "teams": ["Mercedes"], "final": True}
    assert body["titles"] == 1 and body["best_position"] == 1
    assert body["complete"] is True and body["missing"] == []


def test_진행_중인_시즌의_1위는_챔피언이_아니다(app_client, jolpi):
    client, _ = app_client
    _seed(rnd=10, total=23)
    body = client.get("/api/drivers/antonelli/history").json()
    assert body["seasons"][0]["final"] is False
    assert body["titles"] == 0 and body["best_position"] == 7    # 끝난 시즌(2025)만 센다


def test_연도_순위표는_드라이버끼리_나눠_쓴다(app_client, jolpi):
    client, _ = app_client
    routes, calls, _ = jolpi
    _seed()
    client.get("/api/drivers/antonelli/history")
    calls.clear()

    ver = {"driverId": "max_verstappen", "givenName": "Max", "familyName": "Verstappen"}
    for suffix in ("results", "results/1", "results/2", "results/3", "qualifying/1"):
        routes[f"drivers/max_verstappen/{suffix}"] = _total(200, ver)
    routes["drivers/max_verstappen/seasons"] = _seasons(2025, 2026)
    body = client.get("/api/drivers/max_verstappen/history").json()
    assert [s["year"] for s in body["seasons"]] == [2026]         # 2025 표에는 없다(가짜 데이터)
    assert not [c for c in calls if "driverStandings" in c]       # 순위표는 이미 받아 둔 것을 쓴다


def test_호출_제한에_걸리면_받은_시즌만_준다(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    routes["2025/driverStandings"] = results.JolpicaBusy("429")
    body = client.get("/api/drivers/antonelli/history").json()
    assert [s["year"] for s in body["seasons"]] == [2026]
    assert body["complete"] is False and body["missing"] == [2025]

    routes["2025/driverStandings"] = STANDINGS["2025/driverStandings"]   # 제한이 풀린 뒤
    body = client.get("/api/drivers/antonelli/history").json()
    assert body["complete"] is True and len(body["seasons"]) == 2


# --- 순위 API 가 상세 페이지용 id 를 준다 ---------------------------------------
def test_순위와_시즌_챔피언에_드라이버_id가_실린다(app_client, monkeypatch):
    client, _ = app_client
    _seed()
    monkeypatch.setattr(schedule, "SCHEDULE", [])
    assert client.get("/api/standings/drivers").json()[0]["id"] == "antonelli"


def test_순위_동기화가_driver_id를_저장한다(app_client, monkeypatch):
    payload = {"MRData": {"StandingsTable": {"StandingsLists": [{"season": "2026", "round": "23", "DriverStandings": [
        {"points": "442", "Driver": {"driverId": "antonelli", "permanentNumber": "12",
                                     "givenName": "Kimi", "familyName": "Antonelli"},
         "Constructors": [{"constructorId": "mercedes", "name": "Mercedes"}]}]}]}}}

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return payload

    monkeypatch.setattr(standings.requests, "get", lambda url, **kw: Resp())
    monkeypatch.setattr(standings, "season_round_count", lambda year: 23)
    monkeypatch.setattr(standings, "season_podiums", lambda year, rnd: None)
    monkeypatch.setattr(standings, "_fetch_constructor_standings", lambda year, rnd: None)
    standings.sync_standings()
    with db.get_conn() as conn:
        row = conn.execute("SELECT driver_id FROM drivers WHERE driver_number = 12").fetchone()
    assert row["driver_id"] == "antonelli"


# --- Jolpica 호출 제한 (results._jolpi) ----------------------------------------
class _Resp:
    def __init__(self, status, retry_after=None):
        self.status_code = status
        self.headers = {"Retry-After": str(retry_after)} if retry_after is not None else {}

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return {"MRData": {"ok": True}}


@pytest.fixture
def throttle(monkeypatch):
    """_jolpi 의 전역 상태를 초기화하고, 실제로 자지 않게 한다. (응답 목록, 호출 기록)"""
    queue, calls = [], []
    monkeypatch.setattr(results, "_jolpi_next", 0.0)
    monkeypatch.setattr(results, "_jolpi_blocked_until", 0.0)
    monkeypatch.setattr(results._time, "sleep", lambda s: None)

    def fake_get(url, **kwargs):
        calls.append(url)
        return queue.pop(0)

    monkeypatch.setattr(results.requests, "get", fake_get)
    return queue, calls


def test_429가_길면_바로_포기하고_그동안은_나가지_않는다(throttle):
    queue, calls = throttle
    queue.append(_Resp(429, retry_after=18))
    with pytest.raises(results.JolpicaBusy):
        results._jolpi("2026.json")
    assert len(calls) == 1
    with pytest.raises(results.JolpicaBusy):                     # 제한 시간 안 → 네트워크에 안 나간다
        results._jolpi("2025.json")
    assert len(calls) == 1


def test_429가_짧으면_한_번만_다시_부른다(throttle):
    queue, calls = throttle
    queue.extend([_Resp(429, retry_after=1), _Resp(200)])
    assert results._jolpi("2026.json") == {"ok": True}
    assert len(calls) == 2

    queue.extend([_Resp(429, retry_after=1), _Resp(429, retry_after=1)])
    with pytest.raises(results.JolpicaBusy):                     # 두 번째도 429 면 그만둔다
        results._jolpi("2026.json")
    assert len(calls) == 4


def test_제한_시간이_지나면_다시_나간다(throttle, monkeypatch):
    queue, calls = throttle
    queue.append(_Resp(429, retry_after=18))
    with pytest.raises(results.JolpicaBusy):
        results._jolpi("2026.json")
    monkeypatch.setattr(results, "_jolpi_blocked_until", 0.0)    # 시간이 흐른 것으로 친다
    queue.append(_Resp(200))
    assert results._jolpi("2026.json") == {"ok": True}
    assert len(calls) == 2


# --- 임의 드라이버 1:1 비교 (/api/compare) -------------------------------------
def test_드라이버_맞대결_H2H_집계():
    sa = {"rounds": [
        {"round": 1, "pos": "1", "quali_pos": 2},
        {"round": 2, "pos": "R", "quali_pos": 1},
        {"round": 3, "pos": "R", "quali_pos": 4},
        {"round": 4, "pos": "3", "quali_pos": 3},
    ]}
    sb = {"rounds": [
        {"round": 1, "pos": "2", "quali_pos": 1},
        {"round": 2, "pos": "4", "quali_pos": 3},
        {"round": 3, "pos": "R", "quali_pos": 2},
    ]}
    h2h = drivers._build_driver_h2h(sa, sb)
    assert h2h["shared_races"] == 3
    assert h2h["race"] == [1, 1]              # R1 A승, R2 B승(A 미완주), R3 동시 미완주 무승부
    assert h2h["quali"] == [1, 2]             # R1 B승, R2 A승, R3 B승
    assert h2h["avg_finish"] == [1.0, 3.0]    # R1~R3 완주 기준


def test_드라이버_비교_API(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    ver = {"driverId": "max_verstappen", "givenName": "Max", "familyName": "Verstappen",
           "code": "VER", "permanentNumber": "3", "nationality": "Dutch"}
    routes.update({
        "drivers/max_verstappen/results": _total(230, ver),
        "drivers/max_verstappen/results/1": _total(70),
        "drivers/max_verstappen/results/2": _total(40),
        "drivers/max_verstappen/results/3": _total(20),
        "drivers/max_verstappen/qualifying/1": _total(48),
        "drivers/max_verstappen/seasons": _seasons(2025, 2026),
        "2026/drivers/max_verstappen/results": _races(
            _race(1, "Australian Grand Prix", 1, 1, 25),
            _race(2, "Chinese Grand Prix", 3, 2, 15),
            _race(3, "Japanese Grand Prix", 2, 4, 18)),
        "2026/drivers/max_verstappen/sprint": _races(),
        "2026/drivers/max_verstappen/qualifying": _races(
            _quali(1, "Australian Grand Prix", 1),
            _quali(2, "Chinese Grand Prix", 2),
            _quali(3, "Japanese Grand Prix", 4)),
    })

    # 같은 드라이버는 400, 형식 오류는 404
    assert client.get("/api/compare?a=antonelli&b=antonelli").status_code == 400
    assert client.get("/api/compare?a=Bad-Id&b=antonelli").status_code == 404

    r = client.get("/api/compare?a=antonelli&b=max_verstappen")
    assert r.status_code == 200
    body = r.json()
    assert body["year"] == 2026 and body["shared_years"] == [2026, 2025]
    assert body["a"]["id"] == "antonelli" and body["b"]["id"] == "max_verstappen"
    assert body["a"]["career"]["wins"] == 10 and body["b"]["career"]["wins"] == 70
    assert body["h2h"]["shared_races"] == 3
    assert body["h2h"]["race"] == [1, 2]      # R1 VER(1 vs 2), R2 ANT(1 vs 3), R3 VER(2 vs R)
    assert body["h2h"]["quali"] == [2, 1]     # R1 VER(1 vs 2), R2 ANT(1 vs 2), R3 ANT(3 vs 4)
