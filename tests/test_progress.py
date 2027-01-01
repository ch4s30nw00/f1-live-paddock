"""시즌 포인트 추이 (progress.py) — 라운드별 누적 점수 조립, 캐시, 호출 제한 대응.

외부 API(Jolpica)는 경로별 응답을 정해 주는 가짜로 바꾸고, 파일 캐시는 메모리로 바꾼다.
"""
import pytest

import db
import drivers
import progress
import season_data
import teams
from results import JolpicaBusy


# --- 가짜 Jolpica -----------------------------------------------------------
TEAMS = {"mercedes": "Mercedes", "ferrari": "Ferrari", "rb": "RB F1 Team", "red_bull": "Red Bull"}


def _res(did, name, code, team, points):
    given, _, family = name.rpartition(" ")
    return {"points": str(points),
            "Driver": {"driverId": did, "givenName": given, "familyName": family, "code": code},
            "Constructor": {"constructorId": team, "name": TEAMS[team]}}


def _race(rnd, name, *rows, key="Results"):
    return {"round": str(rnd), "raceName": name, "date": f"2026-03-{rnd:02d}", key: list(rows)}


def _page(*items, total=None):
    n = sum(len(r.get("Results") or r.get("SprintResults") or []) for r in items)
    return {"total": str(n if total is None else total), "RaceTable": {"Races": list(items)}}


ANT = ("antonelli", "Andrea Kimi Antonelli", "ANT", "mercedes")
RUS = ("russell", "George Russell", "RUS", "mercedes")
HAM = ("hamilton", "Lewis Hamilton", "HAM", "ferrari")

RACES = [
    _race(1, "Australian Grand Prix", _res(*RUS, 25), _res(*ANT, 18), _res(*HAM, 15)),
    _race(2, "Chinese Grand Prix", _res(*ANT, 25), _res(*HAM, 18), _res(*RUS, 0)),
    _race(3, "Japanese Grand Prix", _res(*HAM, 25), _res(*ANT, 18)),            # 러셀 결장
]
SPRINTS = [_race(2, "Chinese Grand Prix", _res(*RUS, 8), _res(*HAM, 7), key="SprintResults")]


@pytest.fixture
def jolpi(monkeypatch):
    """경로(쿼리 제외) → 응답. 값이 Exception 이면 그 호출은 실패한다. 파일 캐시는 메모리로."""
    routes = {"2026/results": _page(*RACES), "2026/sprint": _page(*SPRINTS)}
    calls, cache = [], {}

    def fake(path):
        key = path.split(".json")[0]
        calls.append(key)
        if key not in routes:
            raise AssertionError(f"예상하지 못한 호출: {path}")
        resp = routes[key]
        if isinstance(resp, Exception):
            raise resp
        return resp

    monkeypatch.setattr(teams, "_jolpi", fake)            # 결과를 쪽 단위로 받는 것은 teams._all_races
    monkeypatch.setattr(drivers, "_res_cache_read", lambda name: cache.get(name))
    monkeypatch.setattr(drivers, "_res_cache_write", lambda name, data: cache.__setitem__(name, data))
    return routes, calls, cache


def _set_round(year=2026, rnd=3, total=23):
    with db.get_conn() as conn:
        db.meta_set(conn, "standings_year", year)
        db.meta_set(conn, "standings_round", rnd)
        db.meta_set(conn, "season_rounds", total)


def _progress(races, sprints):
    return progress._build_progress(season_data._build_season(races, sprints))


# --- 조립(순수 함수) ---------------------------------------------------------
def test_레이스와_스프린트_점수를_라운드별로_쌓는다():
    p = _progress(RACES, SPRINTS)
    assert [(r["round"], r["sprint"]) for r in p["rounds"]] == [(1, False), (2, True), (3, False)]
    assert p["rounds"][1]["name"] == "Chinese Grand Prix"
    by = {d["id"]: d for d in p["drivers"]}
    assert by["antonelli"]["points"] == [18, 43, 61]
    assert by["hamilton"]["points"] == [15, 40, 65]              # 2라운드 = 레이스 18 + 스프린트 7
    assert by["russell"]["points"] == [25, 33, 33]               # 안 나온 라운드는 앞 값이 이어진다
    assert [d["id"] for d in p["drivers"]] == ["hamilton", "antonelli", "russell"]     # 최종 점수순
    assert by["antonelli"] == {"id": "antonelli", "name": "Andrea Kimi Antonelli", "code": "ANT",
                               "team_id": "mercedes", "team": "Mercedes", "points": [18, 43, 61]}
    assert p["teams"] == [{"id": "mercedes", "name": "Mercedes", "points": [43, 76, 94]},
                          {"id": "ferrari", "name": "Ferrari", "points": [15, 40, 65]}]


def test_시즌_중에_팀을_옮긴_드라이버는_마지막_팀으로_표시한다():
    law = ("lawson", "Liam Lawson", "LAW")
    p = _progress([
        _race(1, "A", _res(*law, "red_bull", 4)),
        _race(2, "B", _res(*law, "rb", 6)),
    ], [])
    d = p["drivers"][0]
    assert (d["team_id"], d["team"], d["points"]) == ("rb", "RB F1 Team", [4, 10])
    assert {t["id"]: t["points"] for t in p["teams"]} == {"red_bull": [4, 4], "rb": [0, 6]}   # 점수는 번 팀에 남는다


def test_시즌_중에_들어온_드라이버는_그_전까지_0점():
    p = _progress([
        _race(1, "A", _res(*HAM, 25)),
        _race(2, "B", _res(*HAM, 18), _res("bearman", "Oliver Bearman", "BEA", "ferrari", 6)),
    ], [])
    assert {d["id"]: d["points"] for d in p["drivers"]} == {"hamilton": [25, 43], "bearman": [0, 6]}


def test_하프_포인트는_소수로_정수는_정수로():
    p = _progress([_race(1, "A", _res(*HAM, 12.5)), _race(2, "B", _res(*HAM, 12.5))], [])
    assert p["drivers"][0]["points"] == [12.5, 25]
    assert isinstance(p["drivers"][0]["points"][1], int)


def test_결과가_없는_시즌은_빈_목록():
    assert _progress([], []) == {"rounds": [], "drivers": [], "teams": []}
    # 일정만 있고 결과가 빈 라운드는 세지 않는다
    assert _progress([_race(1, "A")], [])["rounds"] == []


# --- API ---------------------------------------------------------------------
def test_순위_시즌의_추이를_준다(app_client, jolpi):
    client, _ = app_client
    _, calls, _ = jolpi
    _set_round()
    body = client.get("/api/standings/progress").json()
    assert body["year"] == 2026 and len(body["rounds"]) == 3
    assert body["teams"][0] == {"id": "mercedes", "name": "Mercedes", "points": [43, 76, 94]}
    assert sorted(calls) == ["2026/results", "2026/sprint"]


def test_한_시즌_결과가_여러_쪽이면_끝까지_받는다(app_client, jolpi):
    """506건(23라운드 × 22대)은 6쪽이다. 팀 상세용 한도(5쪽)에서 끊기면 마지막 라운드가 빠진다."""
    client, _ = app_client
    routes, calls, _ = jolpi
    _set_round()
    routes["2026/results"] = _page(RACES[0], total=650)          # 100건씩 7쪽
    client.get("/api/standings/progress")
    assert calls.count("2026/results") == 7


def test_같은_라운드에서는_다시_부르지_않고_새_라운드면_다시_받는다(app_client, jolpi):
    client, _ = app_client
    _, calls, _ = jolpi
    _set_round(rnd=3)
    client.get("/api/standings/progress")
    client.get("/api/standings/progress")
    assert len(calls) == 2
    _set_round(rnd=4)
    client.get("/api/standings/progress")
    assert len(calls) == 4


def test_시즌이_시작되기_전에는_외부_호출_없이_빈_목록(app_client, jolpi):
    client, _ = app_client
    _, calls, _ = jolpi
    assert client.get("/api/standings/progress").json() == {"year": None, "rounds": [], "drivers": [], "teams": []}
    _set_round(year=2027, rnd=0)
    assert client.get("/api/standings/progress").json() == {"year": 2027, "rounds": [], "drivers": [], "teams": []}
    assert calls == []


def test_갱신에_실패하면_이전_캐시를_쓴다(app_client, jolpi):
    client, _ = app_client
    routes, _, _ = jolpi
    _set_round(rnd=3)
    client.get("/api/standings/progress")
    _set_round(rnd=4)
    routes["2026/results"] = RuntimeError("down")
    r = client.get("/api/standings/progress")
    assert r.status_code == 200 and len(r.json()["rounds"]) == 3


def test_캐시도_없는데_실패하면_502_제한이면_503과_남은_시간(app_client, jolpi, monkeypatch):
    import results
    client, _ = app_client
    routes, _, _ = jolpi
    _set_round()
    routes["2026/sprint"] = RuntimeError("down")
    r = client.get("/api/standings/progress")
    assert (r.status_code, r.json()) == (502, {"error": "upstream", "retry_in": 0})
    routes["2026/sprint"] = JolpicaBusy("limit")
    monkeypatch.setattr(results, "_jolpi_blocked_until", results._time.monotonic() + 41.5)
    r = client.get("/api/standings/progress")
    assert (r.status_code, r.json()) == (503, {"error": "busy", "retry_in": 42})     # 올림
