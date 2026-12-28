"""챔피언 시나리오 (scenario.py) 와 시즌 결과 모음 (season_data.py)."""
import pytest

import db
import scenario
import season_data
from results import JolpicaBusy
from scenario import BadPicks, build_scenario, parse_picks


def _row(did, pos, points, grid=1):
    return {"id": did, "name": did.title(), "code": did[:3].upper(), "team_id": "t", "team": "T",
            "pos": pos, "grid": grid, "points": points, "status": "Finished", "fastest": False}


def _rnd(n, order, sprint=()):
    pts = scenario.RACE_POINTS
    return {"round": n, "name": f"GP {n}", "circuit": "", "date": f"2026-03-{n:02d}",
            "race": [_row(d, i + 1, pts[i]) for i, d in enumerate(order)],
            "sprint": [_row(d, i + 1, scenario.SPRINT_POINTS[i]) for i, d in enumerate(sprint)]}


def _cal(n, sprints=()):
    return [{"round": i, "name": f"GP {i}", "date": f"2026-03-{i:02d}", "has_sprint": i in sprints}
            for i in range(1, n + 1)]


def _by(s):
    return {d["id"]: d for d in s["drivers"]}


# --- picks 읽기 ---------------------------------------------------------------
def test_picks를_읽는다():
    assert parse_picks("21r:ant=1,rus=0;21s:nor=2") == {
        (21, "race"): {"ant": 1, "rus": 0}, (21, "sprint"): {"nor": 2}}
    assert parse_picks("") == {}


@pytest.mark.parametrize("text", [
    "21x:ant=1", "21r:ant", "21r:", "21r:ant=1,rus=1", "21r:ant=1,ant=2", "21r:ant=31",
    "21r:ant=1;21r:rus=2", "21r:ANT=1", "<script>"])
def test_잘못된_picks는_거절한다(text):
    with pytest.raises(BadPicks):
        parse_picks(text)


# --- 계산 ---------------------------------------------------------------------
def test_남은_레이스는_고른_드라이버만_점수를_얻는다():
    s = build_scenario([_rnd(1, ["ant", "rus"])], _cal(3, sprints=[3]))
    assert (s["after"], s["done_round"], s["total_rounds"], s["max_left"]) == (1, 1, 3, 58)
    assert s["champion"] is None and s["leader"] == "ant"
    assert _by(s)["rus"] == {"id": "rus", "name": "Rus", "code": "RUS", "team_id": "t", "team": "T",
                             "rank": 2, "points": 18, "base_rank": 2, "base_points": 18,
                             "max_points": 76, "alive": True}
    s = build_scenario([_rnd(1, ["ant", "rus"])], _cal(3, sprints=[3]), picks=parse_picks("2r:rus=1"))
    assert _by(s)["rus"]["points"] == 18 + 25 and s["leader"] == "rus"
    assert s["champion"] is None                       # 3라운드에서 뒤집힐 수 있다
    s = build_scenario([_rnd(1, ["ant", "rus"])], _cal(3, sprints=[3]), picks=parse_picks("2r:rus=1;3s:rus=1"))
    assert s["champion"] == "rus"                      # 51 대 최대 50 → 3라운드 레이스를 안 골라도 확정
    s = build_scenario([_rnd(1, ["ant", "rus"])], _cal(3, sprints=[3]),
                       picks=parse_picks("2r:rus=1;3s:rus=1;3r:rus=2,ant=1"))
    assert s["champion"] == "rus"                      # 69 대 50, 남은 세션 없음


def test_치른_라운드를_바꾸면_나머지가_빈자리를_채운다():
    rounds = [_rnd(1, ["ant", "rus", "ham"]), _rnd(2, ["ant", "rus", "ham"])]
    s = build_scenario(rounds, _cal(2), after=1, picks=parse_picks("2r:ant=0"))
    assert s["rounds"][0]["race_positions"] == {"rus": 1, "ham": 2}
    assert {d: x["points"] for d, x in _by(s).items()} == {"ant": 25, "rus": 43, "ham": 33}
    assert s["champion"] == "rus" and s["rounds"][0]["changed"] is True
    s = build_scenario(rounds, _cal(2), after=1, picks=parse_picks("2r:ham=1"))
    assert s["rounds"][0]["race_positions"] == {"ham": 1, "ant": 2, "rus": 3}


def test_손대지_않은_라운드는_실제로_받은_점수를_쓴다():
    half = _rnd(2, ["ant", "rus"])
    half["race"][0]["points"] = 12.5
    s = build_scenario([_rnd(1, ["ant", "rus"]), half], _cal(2), after=1)
    assert _by(s)["ant"]["points"] == 37.5 and s["rounds"][0]["changed"] is False


def test_동점이면_우승_횟수로_가리고_스프린트_순위는_세지_않는다():
    # ant 25+0+… = 25+18 / rus 18+25 → 우승 1회씩, 2위 1회씩. ham 은 스프린트만 이겼다
    a = scenario.Tally()
    a.add({"win": 1}, {"win": 25})
    a.add({"two": 2}, {"two": 18})
    a.add({"two": 1}, {"two": 7}, race=False)
    assert a.points == {"win": 25, "two": 25} and a.ranked(["two", "win"]) == ["win", "two"]


def test_역전이_불가능해진_라운드를_찾고_끝난_시즌은_그_직전으로_되감는다():
    rounds = [_rnd(n, ["ant", "rus"]) for n in range(1, 7)]
    s = build_scenario(rounds, _cal(6))
    # 라운드마다 7점씩 벌어진다: R4 뒤 28점 차·50점 남음 / R5 뒤 35점 차·25점 남음 → R5 에서 확정
    assert s["clinched_round"] == 5 and s["after"] == 4
    assert [r["round"] for r in s["rounds"]] == [5, 6] and s["champion"] == "ant"
    assert all(d["alive"] for d in s["drivers"])
    s = build_scenario(rounds, _cal(6), after=5)
    assert [d["alive"] for d in s["drivers"]] == [True, False]


def test_점수가_같아질_수_있어도_동점_규정에서_밀리면_가능성이_없다():
    t = scenario.Tally()
    t.add({"a": 1}, {"a": 25})
    t.add({"a": 1}, {"a": 25})
    t.add({"b": 2}, {"b": 25})
    assert scenario._alive(t, ["a", "b"], ["race"]) == ["a"]     # b 가 이겨도 50 대 50, 우승 1 대 2


def test_바꿀_수_없는_라운드와_모르는_드라이버는_거절한다():
    rounds = [_rnd(1, ["ant", "rus"])]
    for text in ("1r:ant=2", "9r:ant=1", "2s:ant=1", "2r:nobody=1"):
        with pytest.raises(BadPicks):
            build_scenario(rounds, _cal(2), picks=parse_picks(text))


# --- 시즌 결과 모음 -------------------------------------------------------------
def test_리타이어는_순위가_없다():
    raw = [{"round": "1", "raceName": "A", "date": "2026-03-01", "Results": [
        {"position": "1", "positionText": "1", "grid": "3", "points": "25", "status": "Finished",
         "Driver": {"driverId": "ant", "givenName": "Kimi", "familyName": "Antonelli", "code": "ANT"},
         "Constructor": {"constructorId": "mercedes", "name": "Mercedes"}, "FastestLap": {"rank": "1"}},
        {"position": "2", "positionText": "R", "grid": "0", "points": "0", "status": "Engine",
         "Driver": {"driverId": "rus"}, "Constructor": {}}]}, {"round": "2", "raceName": "B"}]
    out = season_data._build_season(raw, [])
    assert len(out) == 1
    ant, rus = out[0]["race"]
    assert (ant["pos"], ant["grid"], ant["points"], ant["fastest"], ant["name"]) == (1, 3, 25, True, "Kimi Antonelli")
    assert (rus["pos"], rus["grid"], rus["status"]) == (None, 0, "Engine")


# --- API ----------------------------------------------------------------------
@pytest.fixture
def season(app_client, monkeypatch):
    client, _ = app_client
    with db.get_conn() as conn:
        for k, v in (("standings_year", 2026), ("standings_round", 1), ("season_rounds", 2)):
            db.meta_set(conn, k, v)
    monkeypatch.setattr(scenario, "season_rounds", lambda y, r: [_rnd(1, ["ant", "rus"])])
    monkeypatch.setattr(scenario, "race_calendar", lambda y: _cal(2))
    return client


def test_API(season):
    body = season.get("/api/scenario", params={"picks": "2r:rus=1"}).json()
    assert (body["year"], body["champion"], body["rounds"][0]["race_positions"]) == (2026, "rus", {"rus": 1})
    for bad in ("zzz", "1r:ant=1"):
        r = season.get("/api/scenario", params={"picks": bad})
        assert (r.status_code, r.json()) == (400, {"error": "bad_picks"})


def test_API_호출_제한이면_503(season, monkeypatch):
    def busy(y, r):
        raise JolpicaBusy("429")
    monkeypatch.setattr(scenario, "season_rounds", busy)
    r = season.get("/api/scenario")
    assert r.status_code == 503 and r.json()["error"] == "busy"


def test_API_아직_치른_라운드가_없으면_빈_목록(app_client):
    client, _ = app_client
    with db.get_conn() as conn:
        conn.execute("DELETE FROM app_meta")
    body = client.get("/api/scenario").json()
    assert body["rounds"] == [] and body["drivers"] == []
