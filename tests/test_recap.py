"""시즌 결산 (recap.py) — 기록 순위, 연속 기록, 팀 동료 맞대결."""
import pytest

import db
import recap
from results import JolpicaBusy


def _x(did, pos, grid, points=0, team="a", status="Finished", fastest=False):
    return {"id": did, "name": did.title(), "code": did[:3].upper(), "team_id": team, "team": team.upper(),
            "pos": pos, "grid": grid, "points": points, "status": status, "fastest": fastest}


def _r(n, *race, sprint=()):
    return {"round": n, "name": f"GP {n}", "circuit": "", "date": "", "race": list(race), "sprint": list(sprint)}


SEASON = [
    _r(1, _x("ant", 1, 1, 25), _x("rus", 2, 5, 18, fastest=True), _x("ham", 3, 2, 15, "b"),
       _x("lec", None, 3, 0, "b", "Engine")),
    _r(2, _x("ant", 1, 6, 25), _x("ham", 2, 1, 18, "b"), _x("lec", 3, 12, 15, "b"),
       _x("rus", None, 4, 0, "a", "Did not start"),
       sprint=[_x("lec", 1, 1, 8, "b")]),
    _r(3, _x("ham", 1, 3, 25, "b"), _x("ant", 2, 1, 18), _x("rus", 3, 0, 15), _x("lec", 4, 5, 12, "b")),
]


def test_기록별_순위():
    b = recap.build_recap(SEASON)["boards"]
    assert [(x["id"], x["value"], x["rank"]) for x in b["wins"]] == [("ant", 2, 1), ("ham", 1, 2)]
    assert [(x["id"], x["value"]) for x in b["podiums"]] == [("ant", 3), ("ham", 3), ("rus", 2)]
    assert [x["rank"] for x in b["podiums"]] == [1, 1, 3]                  # 같은 값은 같은 순위
    assert [(x["id"], x["value"]) for x in b["poles"]] == [("ant", 2), ("ham", 1)]
    # 올라온 계단 합: lec 9+1, ant 5, rus 3, ham 2 (피트 출발 rus R3 은 세지 않는다) → 상위 3명만
    assert [(x["id"], x["value"]) for x in b["gained"]] == [("lec", 10), ("ant", 5), ("rus", 3)]
    assert [(x["id"], x["value"]) for x in b["fastest"]] == [("rus", 1)]
    assert [(x["id"], x["value"]) for x in b["retired"]] == [("lec", 1)]   # 출발 못한 것은 미완주가 아니다


def test_요약과_인상적인_순간():
    s = recap.build_recap(SEASON)
    assert (s["races"], s["sprints"], s["winners"], s["podium_drivers"], s["scorers"]) == (3, 1, 2, 4, 4)
    assert s["finish_rate"] == 91                                          # 출발한 11번 중 10번
    assert [(x["id"], x["points"]) for x in s["top"]] == [("ant", 68), ("ham", 58), ("lec", 35)]
    assert [(t["id"], t["points"]) for t in s["top_teams"]] == [("a", 101), ("b", 93)]
    assert (s["biggest_gains"][0]["id"], s["biggest_gains"][0]["gain"], s["biggest_gains"][0]["gp"]) == ("lec", 9, "GP 2")
    assert (s["comeback_win"]["id"], s["comeback_win"]["grid"], s["comeback_win"]["round"]) == ("ant", 6, 2)
    assert {k: s["win_streak"][k] for k in ("id", "length", "from", "to")} == {"id": "ant", "length": 2, "from": 1, "to": 2}
    assert (s["points_streak"]["id"], s["points_streak"]["length"]) == ("ham", 3)     # 길이가 같으면 그 라운드에서 앞선 쪽


def test_연속_기록은_빠진_라운드에서_끊긴다():
    rounds = [_r(1, _x("ant", 1, 1)), _r(2, _x("rus", 1, 1)), _r(3, _x("ant", 1, 1)), _r(4, _x("ant", 1, 1))]
    assert recap._best_streak(rounds, lambda x: x["pos"] == 1) == {"id": "ant", "length": 2, "from": 3, "to": 4}
    assert recap._best_streak(rounds, lambda x: False) is None


def test_팀_동료_맞대결():
    t = {x["id"]: x["h2h"] for x in recap.build_recap(SEASON)["teammates"]}
    assert t["a"]["race"] == [3, 0] and t["a"]["grid"] == [1, 1]           # 피트 출발(R3)은 그리드 비교에서 뺀다
    assert [d["id"] for d in t["b"]["drivers"]] == ["ham", "lec"] and t["b"]["race"] == [3, 0]


def test_동률이_많아도_다섯_명까지만():
    people = {c: {"id": c, "name": c} for c in "abcdefg"}
    assert len(recap._board({c: 1 for c in "abcdefg"}, people)) == 5
    assert recap._board({"a": 0}, people) == []


def test_결과가_없는_시즌():
    s = recap.build_recap([])
    assert s["races"] == 0 and s["top"] == [] and s["finish_rate"] is None and s["comeback_win"] is None


# --- API ----------------------------------------------------------------------
@pytest.fixture
def season(app_client, monkeypatch):
    client, _ = app_client
    with db.get_conn() as conn:
        for k, v in (("standings_year", 2026), ("standings_round", 3), ("season_rounds", 3)):
            db.meta_set(conn, k, v)
    asked = []
    monkeypatch.setattr(recap, "season_rounds", lambda y, r: asked.append((y, r)) or SEASON)
    return client, asked


def test_API(season):
    client, asked = season
    body = client.get("/api/recap").json()
    assert (body["year"], body["finished"], body["races"]) == (2026, True, 3)
    assert body["years"] == [2026, 2025, 2024, 2023, 2022]
    assert client.get("/api/recap", params={"year": 2024}).json()["finished"] is True
    assert asked == [(2026, 3), (2024, "final")]                           # 지난 시즌은 영구 캐시 열쇠
    for year in (2021, 2027):
        assert client.get("/api/recap", params={"year": year}).status_code == 404


def test_API_호출_제한이면_503(season, monkeypatch):
    client, _ = season

    def busy(y, r):
        raise JolpicaBusy("429")
    monkeypatch.setattr(recap, "season_rounds", busy)
    assert client.get("/api/recap").status_code == 503
