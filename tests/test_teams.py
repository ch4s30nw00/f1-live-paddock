"""팀 상세 (teams.py) — 통산·시즌 기록 조립, 캐시, 호출 제한 대응.

외부 API(Jolpica)는 경로별 응답을 정해 주는 가짜로 바꾸고, 파일 캐시는 메모리로 바꾼다.
"""
import os

import pytest

import db
import drivers
import schedule
import teams
from results import JolpicaBusy


# --- 가짜 Jolpica -----------------------------------------------------------
def _total(n):
    return {"total": str(n), "RaceTable": {"Races": []}}


def _seasons(*years):
    return {"SeasonTable": {"Seasons": [{"season": str(y)} for y in years]}}


def _info(*rows):
    return {"ConstructorTable": {"Constructors": [
        {"constructorId": cid, "name": name, "nationality": nat} for cid, name, nat in rows]}}


def _standings(rnd, rows):
    """rows: (constructorId, position, points, wins)"""
    return {"StandingsTable": {"StandingsLists": [{"round": str(rnd), "ConstructorStandings": [
        {"position": str(pos), "points": str(pts), "wins": str(wins), "Constructor": {"constructorId": cid}}
        for cid, pos, pts, wins in rows]}]}}


def _car(did, name, pos, grid, points, status="Finished", fastest=False):
    given, _, family = name.rpartition(" ")
    res = {"grid": str(grid), "positionText": str(pos), "points": str(points), "status": status,
           "Driver": {"driverId": did, "givenName": given, "familyName": family}}
    if fastest:
        res["FastestLap"] = {"rank": "1"}
    return res


def _race(rnd, name, *cars, key="Results"):
    return {"round": str(rnd), "raceName": name, "date": f"2026-03-{rnd:02d}", key: list(cars)}


def _races(*items, total=None):
    n = sum(len(r.get("Results") or r.get("SprintResults") or []) for r in items)
    return {"total": str(n if total is None else total), "RaceTable": {"Races": list(items)}}


RUS = ("russell", "George Russell")
ANT = ("antonelli", "Andrea Kimi Antonelli")

SEASON_2026 = {
    "2026/constructors/mercedes/results": _races(
        _race(1, "Australian Grand Prix", _car(*RUS, 1, 1, 25), _car(*ANT, 2, 2, 18)),          # 원투
        _race(2, "Chinese Grand Prix", _car(*ANT, 1, 3, 25, fastest=True), _car(*RUS, 4, 2, 12)),
        _race(3, "Japanese Grand Prix", _car(*RUS, "R", 1, 0, status="Engine"), _car(*ANT, 3, 5, 15))),
    "2026/constructors/mercedes/sprint": _races(
        _race(2, "Chinese Grand Prix", _car(*RUS, 1, 1, 8), _car(*ANT, 5, 4, 4), key="SprintResults")),
}

SEASON_2025 = {
    "2025/constructors/mercedes/results": _races(
        _race(1, "Australian Grand Prix", _car(*RUS, 3, 4, 15), _car(*ANT, 4, 16, 12))),
    "2025/constructors/mercedes/sprint": _races(),
}

CAREER = {
    "constructors/mercedes": _info(("mercedes", "Mercedes", "German")),
    "constructors/mercedes/races": _total(340),
    "constructors/mercedes/results/1": _total(142),
    "constructors/mercedes/results/2": _total(100),
    "constructors/mercedes/results/3": _total(80),
    "constructors/mercedes/grid/1/results": _total(150),
    "constructors/mercedes/seasons": _seasons(1954, 1955, 2025, 2026),
}

STANDINGS = {
    "2026/constructorStandings": _standings(23, [("mercedes", 1, 736, 13), ("ferrari", 2, 545, 2)]),
    "2025/constructorStandings": _standings(24, [("mclaren", 1, 833, 14), ("mercedes", 2, 469, 2)]),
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

    monkeypatch.setattr(teams, "_jolpi", fake)
    monkeypatch.setattr(drivers, "_jolpi", fake)          # 건수 조회(_total)와 캐시는 drivers 것을 같이 쓴다
    monkeypatch.setattr(drivers, "_res_cache_read", lambda name: cache.get(name))
    monkeypatch.setattr(drivers, "_res_cache_write", lambda name, data: cache.__setitem__(name, data))
    for group in (CAREER, SEASON_2026, SEASON_2025, STANDINGS):
        routes.update(group)
    return routes, calls, cache


def _seed(year=2026, rnd=23, total=23):
    """동기화가 끝난 상태: 순위표(메르세데스·페라리)와 시즌 정보."""
    with db.get_conn() as conn:
        conn.execute("INSERT INTO constructors (team_id, team_name, points, wins, podiums) "
                     "VALUES ('FERRARI', 'Ferrari', 545, 2, 13)")
        conn.execute("INSERT INTO constructors (team_id, team_name, points, wins, podiums) "
                     "VALUES ('MERCEDES', 'Mercedes', 736, 13, 27)")
        for num, name, pts, did in ((63, "George Russell", 294, "russell"),
                                    (12, "Andrea Kimi Antonelli", 442, "antonelli")):
            conn.execute("INSERT INTO drivers (driver_number, driver_name, team_id, points, driver_id) "
                         "VALUES (?, ?, 'MERCEDES', ?, ?)", (num, name, pts, did))
        _set_round(conn, year, rnd, total)


def _set_round(conn, year, rnd, total=23):
    db.meta_set(conn, "standings_year", year)
    db.meta_set(conn, "standings_round", rnd)
    db.meta_set(conn, "season_rounds", total)


# --- 시즌 성적 조립 -----------------------------------------------------------
def test_시즌_성적은_차_두_대를_라운드로_합친다():
    out = teams._build_season(SEASON_2026["2026/constructors/mercedes/results"]["RaceTable"]["Races"],
                              SEASON_2026["2026/constructors/mercedes/sprint"]["RaceTable"]["Races"])
    st = out["stats"]
    assert (st["races"], st["wins"], st["podiums"], st["one_twos"]) == (3, 2, 4, 1)   # 포디움은 차 단위
    assert (st["poles"], st["fastest_laps"], st["dnf"], st["best_finish"]) == (2, 1, 1, 1)
    assert (st["race_points"], st["sprints"], st["sprint_wins"], st["sprint_points"]) == (95, 1, 1, 12)

    r1, r2, r3 = out["rounds"]
    assert [c["id"] for c in r2["cars"]] == ["antonelli", "russell"]      # 좋은 결과가 먼저
    assert r2["points"] == 25 + 12 + 8 + 4                                 # 레이스 + 스프린트
    assert [c["pos"] for c in r3["cars"]] == ["3", "R"]                   # 미완주는 뒤로
    assert r1["sprint"] == [] and r2["sprint"][0]["id"] == "russell"

    ant, rus = out["drivers"]                                              # 득점 순
    assert (ant["id"], ant["points"], ant["wins"], ant["podiums"], ant["best_finish"]) == ("antonelli", 62, 1, 3, 1)
    assert (rus["id"], rus["points"], rus["races"], rus["wins"]) == ("russell", 45, 3, 1)


def test_기록이_하나도_없는_시즌():
    out = teams._build_season([], [])
    assert out["rounds"] == [] and out["drivers"] == []
    assert out["stats"]["races"] == 0 and out["stats"]["best_finish"] is None


def test_결과가_100건을_넘으면_이어서_받아_라운드로_묶는다(monkeypatch):
    """한 라운드가 두 쪽에 걸쳐 오면 한 라운드로 합친다."""
    pages = {
        0: _races(_race(1, "A", _car("a", "A A", 1, 1, 9)), _race(2, "B", _car("b", "B B", 2, 2, 6)), total=104),
        100: _races(_race(2, "B", _car("c", "C C", 5, 9, 2)), _race(3, "C", _car("d", "D D", 7, 3, 0)), total=104),
    }
    asked = []

    def fake(path):
        offset = int(path.split("offset=")[1])
        asked.append(offset)
        return pages[offset]

    monkeypatch.setattr(teams, "_jolpi", fake)
    races = teams._all_races("1970/constructors/march/results")
    assert asked == [0, 100]
    assert [(r["round"], [x["Driver"]["driverId"] for x in r["Results"]]) for r in races] == \
        [("1", ["a"]), ("2", ["b", "c"]), ("3", ["d"])]


# --- /api/teams/{id} ----------------------------------------------------------
def test_현역_팀_상세(app_client, jolpi):
    client, _ = app_client
    _seed()
    body = client.get("/api/teams/mercedes").json()

    assert (body["id"], body["name"], body["nationality"]) == ("mercedes", "Mercedes", "German")
    assert body["career"] == {"races": 340, "wins": 142, "podiums": 322, "poles": 150}
    assert body["years"] == [1954, 1955, 2025, 2026]
    assert body["on_grid"] is True
    assert body["standing"] == {"rank": 1, "points": 736, "wins": 13, "podiums": 27}
    assert [(d["id"], d["number"], d["points"]) for d in body["drivers"]] == \
        [("antonelli", 12, 442), ("russell", 63, 294)]                   # 득점 순
    assert all(d["image_url"] for d in body["drivers"])                  # 프로필이 없으면 기본 이미지

    season = body["season"]
    assert season["year"] == 2026                                        # 현역은 순위 시즌부터
    assert (season["position"], season["points"]) == (1, 736)            # 공식 순위표의 값
    assert season["stats"]["one_twos"] == 1 and len(season["rounds"]) == 3


def test_같은_라운드에서는_다시_부르지_않는다(app_client, jolpi):
    client, _ = app_client
    _, calls, _ = jolpi
    _seed()
    client.get("/api/teams/mercedes")
    first = len(calls)
    assert first == 10                    # 정보 1 + 합계 5 + 시즌 목록 1 + 결과 2 + 순위표 1
    client.get("/api/teams/mercedes")
    client.get("/api/teams/mercedes/seasons/2026")
    assert len(calls) == first


def test_새_라운드가_반영되면_다시_받되_지난_시즌은_그대로(app_client, jolpi):
    client, _ = app_client
    _, calls, _ = jolpi
    _seed(rnd=22)
    client.get("/api/teams/mercedes")
    client.get("/api/teams/mercedes/seasons/2025")
    with db.get_conn() as conn:
        _set_round(conn, 2026, 23)
    del calls[:]
    client.get("/api/teams/mercedes")
    client.get("/api/teams/mercedes/seasons/2025")
    assert "2026/constructors/mercedes/results" in calls and "2026/constructorStandings" in calls
    assert not any(c.startswith("2025/") for c in calls)                 # 끝난 시즌은 영구 보관


def test_갱신에_실패하면_이전_캐시를_쓴다(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed(rnd=22)
    client.get("/api/teams/mercedes")
    with db.get_conn() as conn:
        _set_round(conn, 2026, 23)
    for key in list(routes):
        routes[key] = RuntimeError("down")
    r = client.get("/api/teams/mercedes")
    assert r.status_code == 200 and r.json()["career"]["wins"] == 142


def test_캐시도_없는데_실패하면_502_제한이면_503(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    routes["constructors/mercedes"] = RuntimeError("down")
    assert client.get("/api/teams/mercedes").status_code == 502
    routes["constructors/mercedes"] = JolpicaBusy("limit")
    r = client.get("/api/teams/mercedes")
    assert (r.status_code, r.json()) == (503, {"error": "busy"})


def test_시즌_성적만_실패하면_나머지는_보여준다(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    routes["2026/constructors/mercedes/results"] = RuntimeError("down")
    body = client.get("/api/teams/mercedes").json()
    assert body["season"] is None and body["career"]["races"] == 340


def test_없는_팀은_404(app_client, jolpi):
    client, _ = app_client
    routes, _, cache = jolpi
    _seed()
    routes["constructors/nope"] = _info()
    r = client.get("/api/teams/nope")
    assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert "team_nope.json" not in cache                                 # 없는 팀은 캐시에 남기지 않는다


@pytest.mark.parametrize("bad", ["Mercedes", "red-bull", "a.b", "x" * 41, "..%2F..%2Fserver"])
def test_형식이_다른_id는_외부_호출_없이_404(app_client, jolpi, bad):
    client, _ = app_client
    _, calls, _ = jolpi
    for path in (f"/api/teams/{bad}", f"/api/teams/{bad}/history", f"/api/teams/{bad}/seasons/2026"):
        assert client.get(path).status_code == 404
    assert calls == []


def test_지금_그리드에_없는_팀은_마지막_시즌을_보여준다(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    routes.update({
        "constructors/brawn": _info(("brawn", "Brawn", "British")),
        "constructors/brawn/races": _total(17), "constructors/brawn/results/1": _total(8),
        "constructors/brawn/results/2": _total(4), "constructors/brawn/results/3": _total(3),
        "constructors/brawn/grid/1/results": _total(5), "constructors/brawn/seasons": _seasons(2009),
        "2009/constructors/brawn/results": _races(
            _race(1, "Australian Grand Prix", _car("button", "Jenson Button", 1, 1, 10),
                  _car("barrichello", "Rubens Barrichello", 2, 2, 8))),
        "2009/constructors/brawn/sprint": _races(),
        "2009/constructorStandings": _standings(17, [("brawn", 1, 172, 8)]),
    })
    body = client.get("/api/teams/brawn").json()
    assert body["on_grid"] is False and body["standing"] is None and body["drivers"] == []
    assert body["season"]["year"] == 2009 and body["season"]["position"] == 1


def test_시즌_연도_범위_밖은_404(app_client, jolpi):
    client, _ = app_client
    _seed()
    assert client.get("/api/teams/mercedes/seasons/1949").status_code == 404
    assert client.get("/api/teams/mercedes/seasons/2101").status_code == 404


def test_컨스트럭터_챔피언십_이전_시즌은_순위표를_찾지_않는다(app_client, jolpi):
    client, _ = app_client
    routes, calls, _ = jolpi
    _seed()
    routes["1955/constructors/mercedes/results"] = _races(
        _race(1, "Argentine Grand Prix", _car("fangio", "Juan Fangio", 1, 3, 9)))
    routes["1955/constructors/mercedes/sprint"] = _races()
    body = client.get("/api/teams/mercedes/seasons/1955").json()
    assert body["position"] is None and body["points"] is None and body["stats"]["wins"] == 1
    assert "1955/constructorStandings" not in calls


# --- /api/teams/{id}/history --------------------------------------------------
def test_시즌_이력과_챔피언_횟수(app_client, jolpi):
    client, _ = app_client
    _, calls, _ = jolpi
    _seed()
    h = client.get("/api/teams/mercedes/history").json()
    assert [(s["year"], s["position"], s["points"], s["wins"], s["final"]) for s in h["seasons"]] == \
        [(2026, 1, 736, 13, True), (2025, 2, 469, 2, True)]              # 1954·1955 는 챔피언십 이전
    assert (h["titles"], h["best_position"], h["complete"], h["missing"]) == (1, 1, True, [])
    assert not any(c.startswith(("1954/", "1955/")) for c in calls)


def test_진행_중인_시즌의_1위는_챔피언이_아니다(app_client, jolpi):
    client, _ = app_client
    _seed(rnd=10)
    h = client.get("/api/teams/mercedes/history").json()
    assert h["seasons"][0]["final"] is False and h["titles"] == 0 and h["best_position"] == 2


def test_연도_순위표는_팀끼리_나눠_쓴다(app_client, jolpi):
    client, _ = app_client
    routes, calls, _ = jolpi
    _seed()
    client.get("/api/teams/mercedes/history")
    routes.update({
        "constructors/ferrari": _info(("ferrari", "Ferrari", "Italian")),
        "constructors/ferrari/races": _total(1147), "constructors/ferrari/results/1": _total(251),
        "constructors/ferrari/results/2": _total(308), "constructors/ferrari/results/3": _total(290),
        "constructors/ferrari/grid/1/results": _total(260), "constructors/ferrari/seasons": _seasons(2025, 2026),
    })
    del calls[:]
    h = client.get("/api/teams/ferrari/history").json()
    assert [s["position"] for s in h["seasons"]] == [2]                  # 2025 순위표에는 페라리가 없다
    assert not any("constructorStandings" in c for c in calls)


def test_호출_제한에_걸리면_받은_시즌만_준다(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    saved = routes["2025/constructorStandings"]
    routes["2025/constructorStandings"] = JolpicaBusy("limit")
    h = client.get("/api/teams/mercedes/history").json()
    assert [s["year"] for s in h["seasons"]] == [2026]
    assert h["complete"] is False and h["missing"] == [2025]
    routes["2025/constructorStandings"] = saved                          # 다음에 열면 이어서 채운다
    h = client.get("/api/teams/mercedes/history").json()
    assert h["complete"] is True and len(h["seasons"]) == 2 and h["retry_in"] == 0


def test_제한이_풀릴_때까지_남은_시간을_알려_준다(app_client, jolpi, monkeypatch):
    """화면이 그만큼 기다렸다 다시 물어 나머지를 채운다."""
    import results
    client, _ = app_client
    routes, _, _ = jolpi
    _seed()
    routes["2025/constructorStandings"] = JolpicaBusy("limit")
    monkeypatch.setattr(results, "_jolpi_blocked_until", results._time.monotonic() + 41.5)
    assert client.get("/api/teams/mercedes/history").json()["retry_in"] == 42     # 올림
    monkeypatch.setattr(results, "_jolpi_blocked_until", 0.0)
    assert client.get("/api/teams/mercedes/history").json()["retry_in"] == 0      # 제한이 아닌 실패


# --- 다른 API 가 팀 페이지용 id 를 준다 -----------------------------------------
def test_순위와_시즌_챔피언과_드라이버_상세에_팀_id가_실린다(app_client, monkeypatch):
    client, _ = app_client
    _seed()
    # 시즌이 끝난 상태(다음 세션이 내년 것)여야 챔피언이 실린다
    monkeypatch.setattr(schedule, "SCHEDULE", [{"name": "Race", "country": "Bahrain", "circuit": "Sakhir",
                                              "start": "2027-03-14T15:00:00+00:00",
                                              "end": "2027-03-14T17:00:00+00:00"}])
    rows = client.get("/api/standings/constructors").json()
    assert [(r["id"], r["team"]) for r in rows] == [("mercedes", "Mercedes"), ("ferrari", "Ferrari")]
    assert client.get("/api/season").json()["constructor_champion"]["id"] == "mercedes"
    assert drivers._grid_info("antonelli")["team_id"] == "mercedes"


# --- 팀 로고 ------------------------------------------------------------------
def test_로고_파일이_있으면_주소를_없으면_None을_준다(app_client, jolpi, monkeypatch, tmp_path):
    client, _ = app_client
    _seed()
    monkeypatch.setattr(teams, "LOGO_DIR", str(tmp_path))
    assert teams.team_logo("mercedes") is None
    assert [r["logo"] for r in client.get("/api/standings/constructors").json()] == [None, None]

    (tmp_path / "mercedes.svg").write_text("<svg/>")
    (tmp_path / "ferrari.png").write_bytes(b"png")
    rows = client.get("/api/standings/constructors").json()
    assert [(r["id"], r["logo"]) for r in rows] == [("mercedes", "/static/images/teams/mercedes.svg"),
                                                     ("ferrari", "/static/images/teams/ferrari.png")]
    assert client.get("/api/teams/mercedes").json()["logo"] == "/static/images/teams/mercedes.svg"
    assert teams.team_logo("../server") is None                      # 형식이 다른 id 는 파일을 찾지 않는다


def test_저장소의_SVG_로고에는_스크립트가_없다():
    """로고는 직접 구해 넣는 파일이다. SVG 는 주소로 바로 열면 안의 스크립트가 실행되므로 막아 둔다."""
    if not os.path.isdir(teams.LOGO_DIR):
        return
    for name in sorted(os.listdir(teams.LOGO_DIR)):
        if not name.endswith(".svg"):
            continue
        with open(os.path.join(teams.LOGO_DIR, name), encoding="utf-8", errors="replace") as f:
            svg = f.read().lower()
        for bad in ("<script", "onload=", "onerror=", "javascript:", "<foreignobject"):
            assert bad not in svg, f"{name} 에 {bad} 가 있다"


def test_2026_그리드_11개_팀_로고가_모두_있다():
    expected = ("mercedes", "ferrari", "red_bull", "mclaren", "rb", "alpine",
                "haas", "audi", "williams", "aston_martin", "cadillac")
    missing = [tid for tid in expected if not teams.team_logo(tid)]
    assert not missing, f"로고가 없는 팀: {missing}"


# --- 팀 동료 헤드투헤드(H2H) --------------------------------------------------
def test_팀_동료_헤드투헤드_집계():
    out = teams._build_season(SEASON_2026["2026/constructors/mercedes/results"]["RaceTable"]["Races"],
                              SEASON_2026["2026/constructors/mercedes/sprint"]["RaceTable"]["Races"])
    h2h = out["h2h"]
    assert h2h is not None and h2h["shared_races"] == 3
    # 포인트 높은 안토넬리(62)가 왼쪽, 러셀(45)이 오른쪽
    assert [d["id"] for d in h2h["drivers"]] == ["antonelli", "russell"]
    # 레이스: R1 러셀(1 vs 2), R2 안토넬리(1 vs 4), R3 안토넬리(3 vs R) → 2:1
    assert h2h["race"] == [2, 1]
    # 그리드: R1 러셀(1 vs 2), R2 러셀(2 vs 3), R3 러셀(1 vs 5) → 0:3
    assert h2h["grid"] == [0, 3]
    # 평균 완주 순위: 안토넬리 (2+1+3)/3=2.0, 러셀 (1+4)/2=2.5 (미완주 제외)
    assert [d["avg_finish"] for d in h2h["drivers"]] == [2.0, 2.5]


def test_헤드투헤드는_피트레인_출발과_동시_미완주를_제외한다():
    races = [
        _race(1, "A", _car(*RUS, "R", 0, 0), _car(*ANT, "R", 5, 0)),      # 둘 다 미완주, 러셀 grid=0(피트레인)
        _race(2, "B", _car(*RUS, 2, 3, 18), _car(*ANT, 4, 2, 12)),
    ]
    h2h = teams._build_season(races, [])["h2h"]
    assert h2h["shared_races"] == 2
    assert h2h["race"] == [1, 0]       # R1 무승부, R2 러셀 승
    assert h2h["grid"] == [0, 1]       # R1 제외(grid=0), R2 안토넬리 승


def test_예전_캐시_파일에도_H2H를_채워_준다(app_client, jolpi):
    client, _ = app_client
    _, _, cache = jolpi
    _seed()
    # h2h 키가 없는 구형 캐시 흉내
    legacy = teams._build_season(SEASON_2026["2026/constructors/mercedes/results"]["RaceTable"]["Races"], [])
    legacy.pop("h2h")
    cache["team_mercedes_2026.json"] = {"stamp": "2026-23", "data": legacy}
    body = client.get("/api/teams/mercedes/seasons/2026").json()
    assert body["h2h"]["shared_races"] == 3 and body["h2h"]["race"] == [2, 1]
