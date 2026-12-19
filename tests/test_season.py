"""시즌 전환 테스트.

예전에는 2026 이 순위 URL·일정 조회·화면 제목에 박혀 있었다. 이제는 "순위 데이터가
있는 가장 최근 시즌"과 "일정에 남은 세션"으로 지금이 어느 시즌의 어떤 시점인지를
판단하므로, 그 판단이 달라지는 경계들을 시각을 고정해서 확인한다.

  - 시즌 중 / 마지막 레이스 직후(순위 미반영) / 오프시즌 / 새해인데 개막 전
  - 순위 조회가 '비어 있음'일 때와 '실패'일 때의 차이
  - 올해 세션이 다 끝났을 때 내년 일정을 이어 붙이는지
"""
import json
from datetime import datetime, timezone

import pytest

import db
import results
import server


def _at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def _session(year, name, start, end, country="Bahrain", circuit="Sakhir", key=1):
    return {"session_key": key, "name": name, "country": country, "circuit": circuit,
            "start": start, "end": end, "year": year}


SEASON_2026 = [
    _session(2026, "Race", "2026-11-29T16:00:00+00:00", "2026-11-29T18:00:00+00:00", "Qatar", "Lusail"),
    _session(2026, "Race", "2026-12-06T13:00:00+00:00", "2026-12-06T15:00:00+00:00",
             "United Arab Emirates", "Yas Marina Circuit"),
]
SEASON_2027 = [
    _session(2027, "Day 1", "2027-02-24T04:00:00+00:00", "2027-02-24T12:00:00+00:00"),
    _session(2027, "Practice 1", "2027-03-05T01:30:00+00:00", "2027-03-05T02:30:00+00:00", "Australia", "Melbourne"),
    _session(2027, "Race", "2027-03-07T04:00:00+00:00", "2027-03-07T06:00:00+00:00", "Australia", "Melbourne"),
]


def _seed_standings(year, rnd, total):
    """순위 표와 app_meta 를 채운다(동기화가 끝난 상태를 흉내)."""
    with db.get_conn() as conn:
        conn.execute("INSERT INTO constructors VALUES ('MERCEDES', 'Mercedes', 736)")
        conn.execute("INSERT INTO constructors VALUES ('RED_BULL', 'Red Bull', 400)")
        conn.execute("INSERT INTO drivers (driver_number, driver_name, team_id, points, driver_id) "
                     "VALUES (12, 'Andrea Kimi Antonelli', 'MERCEDES', 442, 'antonelli')")
        conn.execute("INSERT INTO drivers (driver_number, driver_name, team_id, points, driver_id) "
                     "VALUES (3, 'Max Verstappen', 'RED_BULL', 341, 'max_verstappen')")
        db.meta_set(conn, "standings_year", year)
        db.meta_set(conn, "standings_round", rnd)
        db.meta_set(conn, "season_rounds", total)


# --- 시즌 판정 ---------------------------------------------------------------
def test_시즌_중에는_오프시즌이_아니다(app_client, monkeypatch):
    _seed_standings(2026, 21, 23)
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026)
    info = server._season_info(_at("2026-11-20T00:00:00"))

    assert info["year"] == 2026 and info["round"] == 21
    assert info["offseason"] is False and info["final"] is False
    assert info["champion"] is None                 # 시즌 중 선두를 챔피언으로 내걸지 않는다
    assert info["next_season"] is None


def test_시즌이_끝나면_챔피언과_다음_시즌_개막전(app_client, monkeypatch):
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026 + SEASON_2027)
    info = server._season_info(_at("2026-12-19T00:00:00"))

    assert info["offseason"] is True and info["final"] is True
    assert info["champion"]["name"] == "Andrea Kimi Antonelli"
    assert info["champion"]["points"] == 442
    assert info["constructor_champion"] == {"team": "Mercedes", "points": 736}
    assert info["next_season"] == 2027
    # 개막전 = 다음 시즌의 첫 '레이스' (그 앞의 테스트 주행·프랙티스가 아니다)
    assert info["opener"] == {"country": "Australia", "circuit": "Melbourne",
                              "start": "2027-03-07T04:00:00+00:00"}


def test_마지막_레이스_직후_순위가_덜_반영됐으면_확정이_아니다(app_client, monkeypatch):
    """최종전이 끝났지만 순위는 아직 22라운드까지만 → 22라운드 선두를 챔피언이라 하면 안 된다."""
    _seed_standings(2026, 22, 23)
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026 + SEASON_2027)
    info = server._season_info(_at("2026-12-06T16:00:00"))

    assert info["offseason"] is True
    assert info["final"] is False
    assert info["champion"] is None and info["constructor_champion"] is None


def test_총_라운드를_모르면_종료만으로_확정(app_client, monkeypatch):
    _seed_standings(2026, 23, None)
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026)
    info = server._season_info(_at("2026-12-19T00:00:00"))
    assert info["final"] is True and info["champion"] is not None


def test_내년_일정이_아직_없어도_오프시즌(app_client, monkeypatch):
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026)        # 2027 미발표
    info = server._season_info(_at("2026-12-19T00:00:00"))

    assert info["offseason"] is True
    assert info["next_season"] == 2027                          # 일정이 없어도 '다음 시즌'은 안다
    assert info["opener"] is None


def test_새해인데_개막_전이면_작년_최종순위를_유지(app_client, monkeypatch):
    """2027년 1월: 일정은 2027 것뿐이고 순위는 아직 2026(최종)."""
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2027)
    info = server._season_info(_at("2027-01-15T00:00:00"))

    assert info["year"] == 2026 and info["offseason"] is True and info["final"] is True
    assert info["next_season"] == 2027
    assert info["result_years"][0] == 2026                      # 결과 탭 맨 앞도 2026


def test_새_시즌_1라운드_후에는_다시_시즌_중(app_client, monkeypatch):
    _seed_standings(2027, 1, 24)
    later = [_session(2027, "Race", "2027-03-21T07:00:00+00:00", "2027-03-21T09:00:00+00:00", "China", "Shanghai")]
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2027 + later)
    info = server._season_info(_at("2027-03-10T00:00:00"))

    assert info["year"] == 2027 and info["offseason"] is False
    assert info["result_years"] == [2027, 2026, 2025, 2024, 2023, 2022]


def test_일정을_못_받았으면_오프시즌으로_단정하지_않는다(app_client, monkeypatch):
    """시즌 중에 일정 조회가 실패해 SCHEDULE 이 비어도 선두가 챔피언이 되면 안 된다."""
    _seed_standings(2026, 10, 23)
    monkeypatch.setattr(server, "SCHEDULE", [])
    info = server._season_info(_at("2026-07-01T00:00:00"))
    assert info["offseason"] is False and info["champion"] is None


def test_한번도_동기화_못했으면_연도는_None(app_client, monkeypatch):
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026)
    info = server._season_info(_at("2026-07-01T00:00:00"))
    assert info["year"] is None and info["offseason"] is False
    assert info["result_years"][0] == 2026                      # 달력 연도로 대신한다


def test_year가_없는_옛_일정_캐시도_읽는다(app_client, monkeypatch):
    _seed_standings(2026, 23, 23)
    old_format = [{k: v for k, v in s.items() if k != "year"} for s in SEASON_2027]
    monkeypatch.setattr(server, "SCHEDULE", old_format)
    info = server._season_info(_at("2026-12-19T00:00:00"))
    assert info["offseason"] is True and info["next_season"] == 2027


def test_api_season_응답(app_client, monkeypatch):
    client, _ = app_client
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026)        # 전부 과거 → 오프시즌
    r = client.get("/api/season")
    assert r.status_code == 200
    body = r.json()
    assert body["year"] == 2026 and body["offseason"] is True
    assert body["champion"]["image_url"]                        # 프로필 없으면 기본 이미지


# --- 순위 동기화 -------------------------------------------------------------
class _Resp:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _standings_payload(season, rnd, rows):
    lists = [{"season": str(season), "round": str(rnd), "DriverStandings": [
        {"points": str(pts),
         "Driver": {"permanentNumber": str(num), "givenName": given, "familyName": family},
         "Constructors": [{"constructorId": team.lower(), "name": team}]}
        for num, given, family, team, pts in rows]}] if rows else []
    return {"MRData": {"StandingsTable": {"StandingsLists": lists}}}


@pytest.fixture
def jolpica(monkeypatch):
    """연도별 순위 응답을 정해 주는 가짜 Jolpica. 값이 Exception 이면 그 연도 조회는 실패한다."""
    responses, calls = {}, []

    def fake_get(url, **kwargs):
        year = int(url.split("/f1/")[1].split("/")[0])
        calls.append(year)
        resp = responses[year]
        if isinstance(resp, Exception):
            raise resp
        return _Resp(resp)

    monkeypatch.setattr(server.requests, "get", fake_get)
    monkeypatch.setattr(server, "season_round_count", lambda year: 23)
    return responses, calls


def test_올해_순위가_있으면_올해_것을_쓴다(app_client, jolpica):
    responses, calls = jolpica
    responses[2026] = _standings_payload(2026, 23, [(12, "Kimi", "Antonelli", "Mercedes", 442),
                                                    (63, "George", "Russell", "Mercedes", 294)])
    assert server.sync_standings(_at("2026-12-19T00:00:00")) is True
    assert calls == [2026]                                       # 작년은 볼 필요가 없다

    with db.get_conn() as conn:
        assert server._stored_season(conn) == (2026, 23, 23)
        team = conn.execute("SELECT points FROM constructors WHERE team_id='MERCEDES'").fetchone()
        assert team["points"] == 442 + 294                       # 팀 점수 = 소속 드라이버 합


def test_새해_개막_전에는_작년_순위로_간다(app_client, jolpica):
    """2027년 1월: 2027 순위는 비어 있다 → 2026 최종 순위를 반영한다."""
    responses, calls = jolpica
    responses[2027] = _standings_payload(2027, None, [])
    responses[2026] = _standings_payload(2026, 23, [(12, "Kimi", "Antonelli", "Mercedes", 442)])

    assert server.sync_standings(_at("2027-01-15T00:00:00")) is True
    assert calls == [2027, 2026]
    with db.get_conn() as conn:
        assert server._stored_season(conn)[0] == 2026


def test_올해_조회가_실패하면_작년으로_덮어쓰지_않는다(app_client, jolpica):
    """'비어 있음'과 '실패'는 다르다. 시즌 중 일시 오류로 작년 순위가 들어오면 안 된다."""
    responses, calls = jolpica
    responses[2027] = _standings_payload(2027, 5, [(3, "Max", "Verstappen", "Red Bull", 100)])
    assert server.sync_standings(_at("2027-05-01T00:00:00")) is True

    responses[2027] = RuntimeError("timeout")
    responses[2026] = _standings_payload(2026, 23, [(12, "Kimi", "Antonelli", "Mercedes", 442)])
    calls.clear()
    assert server.sync_standings(_at("2027-05-01T00:15:00")) is False
    assert calls == [2027]                                       # 작년은 조회조차 안 한다

    with db.get_conn() as conn:
        assert server._stored_season(conn)[0] == 2027
        names = [r["driver_name"] for r in conn.execute("SELECT driver_name FROM drivers")]
    assert names == ["Max Verstappen"]


def test_어느_시즌에도_순위가_없으면_기존_데이터_유지(app_client, jolpica):
    responses, _ = jolpica
    responses[2027] = _standings_payload(2027, None, [])
    responses[2026] = _standings_payload(2026, None, [])
    assert server.sync_standings(_at("2027-01-15T00:00:00")) is False


def test_시즌이_바뀌면_프로필도_그_시즌_것으로(app_client, jolpica, monkeypatch, tmp_path):
    f = tmp_path / "profiles.json"
    f.write_text(json.dumps({
        "2026": [{"number": 12, "image": "/a.webp", "car": "W17", "bio": "2026"}],
        "2027": [{"number": 12, "image": "/a.webp", "car": "W18", "bio": "2027"}],
    }), encoding="utf-8")
    monkeypatch.setattr(server, "PROFILES_FILE", str(f))
    responses, _ = jolpica
    row = [(12, "Kimi", "Antonelli", "Mercedes", 25)]

    responses[2026] = _standings_payload(2026, 23, row)
    server.sync_standings(_at("2026-12-19T00:00:00"))
    client, _ = app_client
    assert client.get("/api/standings/drivers").json()[0]["car_model"] == "W17"

    responses[2027] = _standings_payload(2027, 1, row)
    server.sync_standings(_at("2027-03-08T00:00:00"))
    assert client.get("/api/standings/drivers").json()[0]["car_model"] == "W18"


# --- 드라이버 프로필 파일 ----------------------------------------------------
def test_프로필은_해당_시즌이_없으면_가장_가까운_이전_시즌(monkeypatch, tmp_path):
    f = tmp_path / "profiles.json"
    f.write_text(json.dumps({"2026": [{"number": 1}], "2028": [{"number": 2}]}), encoding="utf-8")
    monkeypatch.setattr(server, "PROFILES_FILE", str(f))

    assert server._profiles_for(2026) == (2026, [{"number": 1}])
    assert server._profiles_for(2027) == (2026, [{"number": 1}])   # 2027 은 아직 없음
    assert server._profiles_for(2029) == (2028, [{"number": 2}])
    assert server._profiles_for(2020) == (2026, [{"number": 1}])   # 더 이른 게 없으면 가장 이른 것


def test_프로필_파일이_없어도_서버는_뜬다(app_client, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "PROFILES_FILE", str(tmp_path / "없음.json"))
    assert server._profiles_for(2026) == (None, [])
    with db.get_conn() as conn:
        server._load_driver_profiles(conn.cursor(), 2026)          # 예외 없이 빈 표
        assert conn.execute("SELECT COUNT(*) FROM driver_profiles").fetchone()[0] == 0


def test_저장소의_프로필_파일은_형식이_맞다():
    """실제 data/driver_profiles.json — 오타 하나로 프로필이 통째로 빠지는 걸 막는다."""
    with open(server.PROFILES_FILE, encoding="utf-8") as f:
        data = json.load(f)
    assert data, "시즌이 하나도 없음"
    for season, profiles in data.items():
        assert season.isdigit()
        numbers = [p["number"] for p in profiles]
        assert len(numbers) == len(set(numbers)), f"{season}: 카 넘버 중복"
        for p in profiles:
            assert set(p) == {"number", "image", "car", "bio"}
            assert isinstance(p["number"], int)


def test_프로필이_없는_드라이버는_시즌이_들어간_기본문구(app_client):
    client, _ = app_client
    _seed_standings(2026, 23, 23)
    with db.get_conn() as conn:
        conn.execute("DELETE FROM driver_profiles")
    first = client.get("/api/standings/drivers").json()[0]
    assert first["car_model"] == "2026 시즌 머신"
    assert first["image_url"] == "/static/images/default.svg"


# --- 일정 --------------------------------------------------------------------
def _openf1_session(name, start, end, key=1):
    return {"session_key": key, "session_name": name, "country_name": "X",
            "circuit_short_name": "Y", "date_start": start, "date_end": end}


def test_올해_세션이_남아있으면_내년은_조회하지_않는다(monkeypatch):
    asked = []

    def fake_get(path, params=None, **kw):
        if path != "sessions":            # 그랑프리 이름(meetings) 조회는 여기서 보지 않는다
            return []
        asked.append(params["year"])
        return [_openf1_session("Race", "2026-12-06T13:00:00+00:00", "2026-12-06T15:00:00+00:00")]

    monkeypatch.setattr(server, "_get", fake_get)
    sched = server._fetch_schedule(_at("2026-11-01T00:00:00"))
    assert asked == [2026]
    assert [s["year"] for s in sched] == [2026]


def test_올해_세션이_다_끝났으면_내년_일정을_이어붙인다(monkeypatch):
    def fake_get(path, params=None, **kw):
        if path != "sessions":
            return []
        if params["year"] == 2026:
            return [_openf1_session("Race", "2026-12-06T13:00:00+00:00", "2026-12-06T15:00:00+00:00")]
        return [_openf1_session("Day 1", "2027-02-24T04:00:00+00:00", "2027-02-24T12:00:00+00:00", key=2)]

    monkeypatch.setattr(server, "_get", fake_get)
    sched = server._fetch_schedule(_at("2026-12-19T00:00:00"))
    assert [(s["year"], s["name"]) for s in sched] == [(2026, "Race"), (2027, "Day 1")]


def test_내년_일정_조회가_실패해도_올해_일정은_쓴다(monkeypatch):
    def fake_get(path, params=None, **kw):
        if params["year"] == 2027:
            raise RuntimeError("429 rate-limited")
        if path != "sessions":
            return []
        return [_openf1_session("Race", "2026-12-06T13:00:00+00:00", "2026-12-06T15:00:00+00:00")]

    monkeypatch.setattr(server, "_get", fake_get)
    sched = server._fetch_schedule(_at("2026-12-19T00:00:00"))
    assert len(sched) == 1 and sched[0]["year"] == 2026


def test_일정_로드_실패시_캐시를_쓴다(monkeypatch, tmp_path):
    cache = tmp_path / "schedule_cache.json"
    cache.write_text(json.dumps(SEASON_2027), encoding="utf-8")
    monkeypatch.setattr(server, "SCHED_CACHE", str(cache))

    def boom(*a, **kw):
        raise RuntimeError("401")

    monkeypatch.setattr(server, "_get", boom)
    assert server._load_schedule() == SEASON_2027


# --- 총 라운드 수 ------------------------------------------------------------
def test_라운드_수는_하루에_한번만_조회한다(monkeypatch):
    results._round_count_cache.clear()
    calls = []

    def fake_races(year):
        calls.append(year)
        return [{"round": 1}, {"round": 23}]

    monkeypatch.setattr(results, "_fetch_year_races", fake_races)
    monkeypatch.setattr(results, "_res_cache_write", lambda *a: None)
    assert results.season_round_count(2026) == 23
    assert results.season_round_count(2026) == 23
    assert calls == [2026]
    results._round_count_cache.clear()


def test_라운드_수_조회_실패시_파일캐시로_대체(monkeypatch):
    results._round_count_cache.clear()

    def boom(year):
        raise RuntimeError("timeout")

    monkeypatch.setattr(results, "_fetch_year_races", boom)
    monkeypatch.setattr(results, "_res_cache_read", lambda name: [{"round": 24}])
    assert results.season_round_count(2026) == 24
    results._round_count_cache.clear()


# --- 시즌 일정: 그랑프리별 묶음 (/api/calendar) --------------------------------
def _ms(year, mk, meeting, name, start, end, country="Bahrain", circuit="Sakhir"):
    """meeting_key·그랑프리 이름이 붙은 세션(새 일정 형식)."""
    return {**_session(year, name, start, end, country, circuit), "meeting_key": mk, "meeting": meeting}


CAL_2027 = [
    _ms(2027, 1309, "Pre-Season Testing", "Day 1", "2027-02-24T04:00:00+00:00", "2027-02-24T12:00:00+00:00"),
    _ms(2027, 1309, "Pre-Season Testing", "Day 2", "2027-02-25T04:00:00+00:00", "2027-02-25T12:00:00+00:00"),
    _ms(2027, 1310, "Bahrain Grand Prix", "Practice 1", "2027-03-12T11:30:00+00:00", "2027-03-12T12:30:00+00:00"),
    _ms(2027, 1310, "Bahrain Grand Prix", "Sprint Qualifying", "2027-03-12T15:30:00+00:00", "2027-03-12T16:14:00+00:00"),
    _ms(2027, 1310, "Bahrain Grand Prix", "Sprint", "2027-03-13T12:00:00+00:00", "2027-03-13T13:00:00+00:00"),
    _ms(2027, 1310, "Bahrain Grand Prix", "Qualifying", "2027-03-13T16:00:00+00:00", "2027-03-13T17:00:00+00:00"),
    _ms(2027, 1310, "Bahrain Grand Prix", "Race", "2027-03-14T15:00:00+00:00", "2027-03-14T17:00:00+00:00"),
    _ms(2027, 1311, "Saudi Arabian Grand Prix", "Practice 1", "2027-03-19T13:30:00+00:00", "2027-03-19T14:30:00+00:00",
        "Saudi Arabia", "Jeddah"),
    _ms(2027, 1311, "Saudi Arabian Grand Prix", "Race", "2027-03-21T17:00:00+00:00", "2027-03-21T19:00:00+00:00",
        "Saudi Arabia", "Jeddah"),
]


def test_세션을_그랑프리_단위로_묶는다(monkeypatch):
    monkeypatch.setattr(server, "SCHEDULE", CAL_2027)
    monkeypatch.setattr(server, "cached_race_rounds", lambda year: {})
    rounds = server._calendar_rounds(2027, _at("2026-12-19T00:00:00"))

    assert [(r["round"], r["name"], r["testing"], len(r["sessions"])) for r in rounds] == [
        (None, "Pre-Season Testing", True, 2),          # 테스트는 라운드 번호가 없다
        (1, "Bahrain Grand Prix", False, 5),
        (2, "Saudi Arabian Grand Prix", False, 2),
    ]
    bahrain = rounds[1]
    assert bahrain["sprint"] is True and rounds[2]["sprint"] is False
    assert (bahrain["start"], bahrain["end"]) == ("2027-03-12T11:30:00+00:00", "2027-03-14T17:00:00+00:00")
    assert (bahrain["country"], bahrain["circuit"]) == ("Bahrain", "Sakhir")


def test_일정_상태는_끝남_진행중_다음_예정(monkeypatch):
    monkeypatch.setattr(server, "SCHEDULE", CAL_2027)
    monkeypatch.setattr(server, "cached_race_rounds", lambda year: {})
    status = lambda when: [r["status"] for r in server._calendar_rounds(2027, _at(when))]

    assert status("2026-12-19T00:00:00") == ["next", "upcoming", "upcoming"]     # 개막 전
    assert status("2027-03-01T00:00:00") == ["done", "next", "upcoming"]         # 테스트 뒤
    assert status("2027-03-13T00:00:00") == ["done", "live", "upcoming"]         # 주말 진행 중(세션 사이 포함)
    assert status("2027-03-15T00:00:00") == ["done", "done", "next"]
    assert status("2027-12-31T00:00:00") == ["done", "done", "done"]


def test_결과_라운드는_레이스_날짜로_맞춘다(monkeypatch):
    """일정(OpenF1)의 순번을 결과(Jolpica) 라운드로 그대로 쓰지 않는다 — 출처가 다르다."""
    monkeypatch.setattr(server, "SCHEDULE", CAL_2027)
    monkeypatch.setattr(server, "cached_race_rounds", lambda year: {"2027-03-21": 3})
    rounds = server._calendar_rounds(2027, _at("2027-12-31T00:00:00"))
    assert [r["results_round"] for r in rounds] == [None, None, 3]   # 못 맞춘 그랑프리는 None(링크 없음)
    assert rounds[2]["round"] == 2                                   # 화면 순번은 일정 기준 그대로


def test_meeting_key가_없는_옛_캐시도_묶는다(monkeypatch):
    """옛 일정 캐시에는 meeting_key 가 없다 → 서킷 이름과 날짜 간격으로 나눈다."""
    old = [{k: v for k, v in s.items() if k not in ("meeting_key", "meeting")} for s in CAL_2027]
    monkeypatch.setattr(server, "SCHEDULE", old)
    monkeypatch.setattr(server, "cached_race_rounds", lambda year: {})
    rounds = server._calendar_rounds(2027, _at("2026-12-19T00:00:00"))
    # 테스트와 개막전이 같은 서킷(Sakhir)이지만 2주 떨어져 있어 다른 행사로 나뉜다
    assert [(r["round"], r["testing"], r["name"]) for r in rounds] == [(None, True, ""), (1, False, ""), (2, False, "")]


def test_api_calendar_기본_시즌과_연도_선택(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026 + CAL_2027)
    monkeypatch.setattr(server, "cached_race_rounds", lambda year: {})

    body = client.get("/api/calendar").json()
    default = body["year"]
    assert body["years"] == [2027, 2026]
    assert default in (2026, 2027) and body["rounds"]

    body = client.get("/api/calendar?year=2026").json()
    assert body["year"] == 2026 and [r["country"] for r in body["rounds"]] == ["Qatar", "United Arab Emirates"]

    # 일정에 없는 연도를 달라고 하면 기본 시즌으로
    assert client.get("/api/calendar?year=1999").json()["year"] == default


def test_기본_시즌은_남은_세션이_있는_시즌(monkeypatch):
    monkeypatch.setattr(server, "SCHEDULE", SEASON_2026 + CAL_2027)
    assert server._calendar_default_year(_at("2026-11-01T00:00:00")) == 2026     # 시즌 중
    assert server._calendar_default_year(_at("2026-12-19T00:00:00")) == 2027     # 오프시즌 → 다음 시즌
    assert server._calendar_default_year(_at("2028-01-01T00:00:00")) == 2027     # 전부 끝남 → 가장 최근


def test_일정을_못_받았으면_빈_달력(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(server, "SCHEDULE", [])
    assert client.get("/api/calendar").json() == {"year": None, "years": [], "rounds": []}


def test_세션_목록에_그랑프리_이름을_붙이고_취소된_세션은_뺀다(monkeypatch):
    def fake_get(path, params=None, **kw):
        if path == "meetings":
            return [{"meeting_key": 1310, "meeting_name": "Bahrain Grand Prix"}]
        return [
            {**_openf1_session("Race", "2027-03-14T15:00:00+00:00", "2027-03-14T17:00:00+00:00"), "meeting_key": 1310},
            {**_openf1_session("Practice 2", "2027-03-12T15:00:00+00:00", "2027-03-12T16:00:00+00:00", key=2),
             "meeting_key": 1310, "is_cancelled": True},
        ]

    monkeypatch.setattr(server, "_get", fake_get)
    sessions = server._fetch_sessions(2027)
    assert [(s["name"], s["meeting_key"], s["meeting"]) for s in sessions] == [("Race", 1310, "Bahrain Grand Prix")]


def test_그랑프리_이름_조회가_실패해도_일정은_쓴다(monkeypatch):
    def fake_get(path, params=None, **kw):
        if path == "meetings":
            raise RuntimeError("429 rate-limited")
        return [{**_openf1_session("Race", "2027-03-14T15:00:00+00:00", "2027-03-14T17:00:00+00:00"), "meeting_key": 1310}]

    monkeypatch.setattr(server, "_get", fake_get)
    sessions = server._fetch_sessions(2027)
    assert len(sessions) == 1 and sessions[0]["meeting"] == ""


def test_캐시된_시즌_일정에서_레이스_날짜별_라운드(monkeypatch):
    cache = {"races_2026.json": [{"round": 22, "date": "2026-11-29"}, {"round": 23, "date": "2026-12-06"},
                                 {"round": 24}]}                       # 날짜 없는 항목은 건너뛴다
    monkeypatch.setattr(results, "_res_cache_read", lambda name: cache.get(name))
    assert results.cached_race_rounds(2026) == {"2026-11-29": 22, "2026-12-06": 23}
    assert results.cached_race_rounds(2027) == {}
