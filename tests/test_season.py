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
import schedule
import standings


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
        conn.execute("INSERT INTO constructors (team_id, team_name, points) VALUES ('MERCEDES', 'Mercedes', 736)")
        conn.execute("INSERT INTO constructors (team_id, team_name, points) VALUES ('RED_BULL', 'Red Bull', 400)")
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
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026)
    info = schedule._season_info(_at("2026-11-20T00:00:00"))

    assert info["year"] == 2026 and info["round"] == 21
    assert info["offseason"] is False and info["final"] is False
    assert info["champion"] is None                 # 시즌 중 선두를 챔피언으로 내걸지 않는다
    assert info["next_season"] is None


def test_시즌이_끝나면_챔피언과_다음_시즌_개막전(app_client, monkeypatch):
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026 + SEASON_2027)
    info = schedule._season_info(_at("2026-12-19T00:00:00"))

    assert info["offseason"] is True and info["final"] is True
    assert info["champion"]["name"] == "Andrea Kimi Antonelli"
    assert info["champion"]["points"] == 442
    assert info["constructor_champion"] == {"id": "mercedes", "team": "Mercedes", "points": 736,
                                         "logo": "/static/images/teams/mercedes.svg"}
    assert info["next_season"] == 2027
    # 개막전 = 다음 시즌의 첫 '레이스' (그 앞의 테스트 주행·프랙티스가 아니다)
    assert info["opener"] == {"country": "Australia", "circuit": "Melbourne",
                              "start": "2027-03-07T04:00:00+00:00"}


def test_마지막_레이스_직후_순위가_덜_반영됐으면_확정이_아니다(app_client, monkeypatch):
    """최종전이 끝났지만 순위는 아직 22라운드까지만 → 22라운드 선두를 챔피언이라 하면 안 된다."""
    _seed_standings(2026, 22, 23)
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026 + SEASON_2027)
    info = schedule._season_info(_at("2026-12-06T16:00:00"))

    assert info["offseason"] is True
    assert info["final"] is False
    assert info["champion"] is None and info["constructor_champion"] is None


def test_총_라운드를_모르면_종료만으로_확정(app_client, monkeypatch):
    _seed_standings(2026, 23, None)
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026)
    info = schedule._season_info(_at("2026-12-19T00:00:00"))
    assert info["final"] is True and info["champion"] is not None


def test_내년_일정이_아직_없어도_오프시즌(app_client, monkeypatch):
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026)        # 2027 미발표
    info = schedule._season_info(_at("2026-12-19T00:00:00"))

    assert info["offseason"] is True
    assert info["next_season"] == 2027                          # 일정이 없어도 '다음 시즌'은 안다
    assert info["opener"] is None


def test_새해인데_개막_전이면_작년_최종순위를_유지(app_client, monkeypatch):
    """2027년 1월: 일정은 2027 것뿐이고 순위는 아직 2026(최종)."""
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2027)
    info = schedule._season_info(_at("2027-01-15T00:00:00"))

    assert info["year"] == 2026 and info["offseason"] is True and info["final"] is True
    assert info["next_season"] == 2027
    assert info["result_years"][0] == 2026                      # 결과 탭 맨 앞도 2026


def test_새_시즌_1라운드_후에는_다시_시즌_중(app_client, monkeypatch):
    _seed_standings(2027, 1, 24)
    later = [_session(2027, "Race", "2027-03-21T07:00:00+00:00", "2027-03-21T09:00:00+00:00", "China", "Shanghai")]
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2027 + later)
    info = schedule._season_info(_at("2027-03-10T00:00:00"))

    assert info["year"] == 2027 and info["offseason"] is False
    assert info["result_years"] == [2027, 2026, 2025, 2024, 2023, 2022]


def test_일정을_못_받았으면_오프시즌으로_단정하지_않는다(app_client, monkeypatch):
    """시즌 중에 일정 조회가 실패해 SCHEDULE 이 비어도 선두가 챔피언이 되면 안 된다."""
    _seed_standings(2026, 10, 23)
    monkeypatch.setattr(schedule, "SCHEDULE", [])
    info = schedule._season_info(_at("2026-07-01T00:00:00"))
    assert info["offseason"] is False and info["champion"] is None


def test_한번도_동기화_못했으면_연도는_None(app_client, monkeypatch):
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026)
    info = schedule._season_info(_at("2026-07-01T00:00:00"))
    assert info["year"] is None and info["offseason"] is False
    assert info["result_years"][0] == 2026                      # 달력 연도로 대신한다


def test_year가_없는_옛_일정_캐시도_읽는다(app_client, monkeypatch):
    _seed_standings(2026, 23, 23)
    old_format = [{k: v for k, v in s.items() if k != "year"} for s in SEASON_2027]
    monkeypatch.setattr(schedule, "SCHEDULE", old_format)
    info = schedule._season_info(_at("2026-12-19T00:00:00"))
    assert info["offseason"] is True and info["next_season"] == 2027


def test_api_season_응답(app_client, monkeypatch):
    client, _ = app_client
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026)        # 전부 과거 → 오프시즌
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


def _standings_payload(season, rnd, rows, wins=None):
    """wins: {카 넘버: 우승 수}. 주지 않으면 응답에 wins 가 없다(옛 응답 형태)."""
    lists = [{"season": str(season), "round": str(rnd), "DriverStandings": [
        {"points": str(pts), **({"wins": str(wins.get(num, 0))} if wins is not None else {}),
         "Driver": {"driverId": family.lower(), "permanentNumber": str(num),
                    "givenName": given, "familyName": family},
         "Constructors": [{"constructorId": team.lower().replace(" ", "_"), "name": team}]}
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

    monkeypatch.setattr(standings.requests, "get", fake_get)
    monkeypatch.setattr(standings, "season_round_count", lambda year: 23)
    monkeypatch.setattr(standings, "season_podiums", lambda year, rnd: None)   # 포디움 집계는 따로 본다
    monkeypatch.setattr(standings, "_fetch_constructor_standings", lambda year, rnd: None)   # 공식 팀 순위도 따로
    return responses, calls


def test_올해_순위가_있으면_올해_것을_쓴다(app_client, jolpica):
    responses, calls = jolpica
    responses[2026] = _standings_payload(2026, 23, [(12, "Kimi", "Antonelli", "Mercedes", 442),
                                                    (63, "George", "Russell", "Mercedes", 294)])
    assert standings.sync_standings(_at("2026-12-19T00:00:00")) is True
    assert calls == [2026]                                       # 작년은 볼 필요가 없다

    with db.get_conn() as conn:
        assert db.stored_season(conn) == (2026, 23, 23)
        team = conn.execute("SELECT points FROM constructors WHERE team_id='MERCEDES'").fetchone()
        assert team["points"] == 442 + 294                       # 공식 팀 순위가 없으면 소속 드라이버 합


def test_새해_개막_전에는_작년_순위로_간다(app_client, jolpica):
    """2027년 1월: 2027 순위는 비어 있다 → 2026 최종 순위를 반영한다."""
    responses, calls = jolpica
    responses[2027] = _standings_payload(2027, None, [])
    responses[2026] = _standings_payload(2026, 23, [(12, "Kimi", "Antonelli", "Mercedes", 442)])

    assert standings.sync_standings(_at("2027-01-15T00:00:00")) is True
    assert calls == [2027, 2026]
    with db.get_conn() as conn:
        assert db.stored_season(conn)[0] == 2026


def test_올해_조회가_실패하면_작년으로_덮어쓰지_않는다(app_client, jolpica):
    """'비어 있음'과 '실패'는 다르다. 시즌 중 일시 오류로 작년 순위가 들어오면 안 된다."""
    responses, calls = jolpica
    responses[2027] = _standings_payload(2027, 5, [(3, "Max", "Verstappen", "Red Bull", 100)])
    assert standings.sync_standings(_at("2027-05-01T00:00:00")) is True

    responses[2027] = RuntimeError("timeout")
    responses[2026] = _standings_payload(2026, 23, [(12, "Kimi", "Antonelli", "Mercedes", 442)])
    calls.clear()
    assert standings.sync_standings(_at("2027-05-01T00:15:00")) is False
    assert calls == [2027]                                       # 작년은 조회조차 안 한다

    with db.get_conn() as conn:
        assert db.stored_season(conn)[0] == 2027
        names = [r["driver_name"] for r in conn.execute("SELECT driver_name FROM drivers")]
    assert names == ["Max Verstappen"]


def test_어느_시즌에도_순위가_없으면_기존_데이터_유지(app_client, jolpica):
    responses, _ = jolpica
    responses[2027] = _standings_payload(2027, None, [])
    responses[2026] = _standings_payload(2026, None, [])
    assert standings.sync_standings(_at("2027-01-15T00:00:00")) is False


def test_시즌이_바뀌면_프로필도_그_시즌_것으로(app_client, jolpica, monkeypatch, tmp_path):
    f = tmp_path / "profiles.json"
    f.write_text(json.dumps({
        "2026": [{"number": 12, "image": "/a.webp", "car": "W17", "bio": "2026"}],
        "2027": [{"number": 12, "image": "/a.webp", "car": "W18", "bio": "2027"}],
    }), encoding="utf-8")
    monkeypatch.setattr(standings, "PROFILES_FILE", str(f))
    responses, _ = jolpica
    row = [(12, "Kimi", "Antonelli", "Mercedes", 25)]

    responses[2026] = _standings_payload(2026, 23, row)
    standings.sync_standings(_at("2026-12-19T00:00:00"))
    client, _ = app_client
    assert client.get("/api/standings/drivers").json()[0]["car_model"] == "W17"

    responses[2027] = _standings_payload(2027, 1, row)
    standings.sync_standings(_at("2027-03-08T00:00:00"))
    assert client.get("/api/standings/drivers").json()[0]["car_model"] == "W18"


# --- 드라이버 프로필 파일 ----------------------------------------------------
def test_프로필은_해당_시즌이_없으면_가장_가까운_이전_시즌(monkeypatch, tmp_path):
    f = tmp_path / "profiles.json"
    f.write_text(json.dumps({"2026": [{"number": 1}], "2028": [{"number": 2}]}), encoding="utf-8")
    monkeypatch.setattr(standings, "PROFILES_FILE", str(f))

    assert standings._profiles_for(2026) == (2026, [{"number": 1}])
    assert standings._profiles_for(2027) == (2026, [{"number": 1}])   # 2027 은 아직 없음
    assert standings._profiles_for(2029) == (2028, [{"number": 2}])
    assert standings._profiles_for(2020) == (2026, [{"number": 1}])   # 더 이른 게 없으면 가장 이른 것


def test_프로필_파일이_없어도_서버는_뜬다(app_client, monkeypatch, tmp_path):
    monkeypatch.setattr(standings, "PROFILES_FILE", str(tmp_path / "없음.json"))
    assert standings._profiles_for(2026) == (None, [])
    with db.get_conn() as conn:
        standings.load_driver_profiles(conn.cursor(), 2026)          # 예외 없이 빈 표
        assert conn.execute("SELECT COUNT(*) FROM driver_profiles").fetchone()[0] == 0


def test_저장소의_프로필_파일은_형식이_맞다():
    """실제 data/driver_profiles.json — 오타 하나로 프로필이 통째로 빠지는 걸 막는다."""
    import re
    with open(standings.PROFILES_FILE, encoding="utf-8") as f:
        data = json.load(f)
    assert data, "시즌이 하나도 없음"
    for season, profiles in data.items():
        assert season.isdigit()
        ids = [p["driver_id"] for p in profiles]
        numbers = [p["number"] for p in profiles]
        assert len(ids) == len(set(ids)), f"{season}: driver_id 중복"
        assert len(numbers) == len(set(numbers)), f"{season}: 카 넘버 중복"
        for p in profiles:
            assert set(p) == {"driver_id", "number", "image", "car", "bio"}
            assert re.fullmatch(r"[a-z0-9_]{1,40}", p["driver_id"])
            assert isinstance(p["number"], int)


def test_프로필이_없는_드라이버는_시즌이_들어간_기본문구(app_client):
    client, _ = app_client
    _seed_standings(2026, 23, 23)
    with db.get_conn() as conn:
        conn.execute("DELETE FROM driver_profiles")
    first = client.get("/api/standings/drivers").json()[0]
    assert first["car_model"] == "2026 시즌 머신"
    assert first["image_url"] == "/static/images/default.svg"


def test_카_넘버가_바뀌어도_driver_id로_사진이_어긋나지_않는다(app_client, jolpica, monkeypatch, tmp_path):
    """2027년에 새 챔피언이 #1 을 달아도 이전 #1 드라이버 사진이 잘못 붙지 않는다."""
    f = tmp_path / "profiles.json"
    f.write_text(json.dumps({
        "2026": [
            {"driver_id": "norris", "number": 1, "image": "/static/images/norris.webp", "car": "MCL", "bio": "2026"},
            {"driver_id": "antonelli", "number": 12, "image": "/static/images/antonelli.webp", "car": "W17", "bio": "2026"},
        ]
    }), encoding="utf-8")
    monkeypatch.setattr(standings, "PROFILES_FILE", str(f))
    monkeypatch.setattr(standings, "openf1_get", lambda *a, **kw: [])
    responses, _ = jolpica

    # 2027: 안토넬리가 챔피언 #1 을 달고, 노리스는 #4 로 복귀
    responses[2027] = _standings_payload(2027, 1, [
        (1, "Kimi", "Antonelli", "Mercedes", 25),
        (4, "Lando", "Norris", "McLaren", 18),
    ])
    assert standings.sync_standings(_at("2027-03-08T00:00:00")) is True
    client, _ = app_client
    rows = {r["id"]: r for r in client.get("/api/standings/drivers").json()}
    assert rows["antonelli"]["image_url"] == "/static/images/antonelli.webp"
    assert rows["norris"]["image_url"] == "/static/images/norris.webp"
    # 2027 전용 car/bio 가 없으므로 2026 문구를 재사용하지 않고 시즌 기본 문구를 쓴다
    assert rows["antonelli"]["car_model"] == "2027 시즌 머신"


def test_새_시즌은_OpenF1_사진이_자동_동기화되고_2col로_해상도가_올라간다(app_client, jolpica, monkeypatch, tmp_path):
    f = tmp_path / "profiles.json"
    f.write_text(json.dumps({
        "2026": [
            {"driver_id": "antonelli", "number": 12, "image": "/static/images/antonelli.webp", "car": "W17", "bio": "2026"},
        ]
    }), encoding="utf-8")
    monkeypatch.setattr(standings, "PROFILES_FILE", str(f))

    openf1_calls = []

    def fake_openf1(path, params=None, **kw):
        openf1_calls.append((path, dict(params or {})))
        if path == "sessions":
            return [{"session_key": 202701, "date_start": "2027-03-07T04:00:00+00:00"}]
        if path == "drivers":
            return [
                {"driver_number": 1, "name_acronym": "ANT", "first_name": "Kimi", "last_name": "Antonelli",
                 "full_name": "Kimi ANTONELLI",
                 "headshot_url": "https://media.formula1.com/content/dam/fom-website/drivers/K/KIMANT01/kimant01.png.transform/1col/image.png"},
                {"driver_number": 99, "name_acronym": "ROO", "first_name": "New", "last_name": "Rookie",
                 "full_name": "New ROOKIE",
                 "headshot_url": "https://media.formula1.com/content/dam/fom-website/drivers/N/NEWROO01/newroo01.png.transform/1col/image.png"},
                {"driver_number": 11, "name_acronym": "PER", "first_name": "Sergio", "last_name": "Perez",
                 "full_name": "Sergio PEREZ",
                 "headshot_url": "javascript:alert(1)"},
            ]
        return []

    monkeypatch.setattr(standings, "PHOTO_OPENF1_DELAY", 0)
    monkeypatch.setattr(standings, "openf1_get", fake_openf1)
    responses, _ = jolpica
    responses[2027] = {"MRData": {"StandingsTable": {"StandingsLists": [{
        "season": "2027", "round": "1",
        "DriverStandings": [
            {"points": "25", "Driver": {"driverId": "antonelli", "permanentNumber": "1", "code": "ANT",
                                        "givenName": "Andrea Kimi", "familyName": "Antonelli"},
             "Constructors": [{"constructorId": "mercedes", "name": "Mercedes"}]},
            {"points": "18", "Driver": {"driverId": "new_rookie", "permanentNumber": "99", "code": "ROO",
                                        "givenName": "New", "familyName": "Rookie"},
             "Constructors": [{"constructorId": "ferrari", "name": "Ferrari"}]},
            {"points": "12", "Driver": {"driverId": "perez", "permanentNumber": "11", "code": "PER",
                                        "givenName": "Sergio", "familyName": "Pérez"},
             "Constructors": [{"constructorId": "cadillac", "name": "Cadillac"}]},
        ],
    }]}}}

    assert standings.sync_standings(_at("2027-03-08T00:00:00")) is True
    client, _ = app_client
    rows = {r["id"]: r for r in client.get("/api/standings/drivers").json()}
    # 2027 시즌이므로 2026 로컬 대신 2027 OpenF1 사진(2col 승격)이 적용된다
    assert rows["antonelli"]["image_url"].endswith(".transform/2col/image.png")
    assert "KIMANT01" in rows["antonelli"]["image_url"]
    assert "NEWROO01" in rows["new_rookie"]["image_url"]
    # 위험한 URL 스킴은 거부되어 기본 이미지로 떨어진다
    assert rows["perez"]["image_url"] == "/static/images/default.svg"

    # 같은 라운드 재동기화 때는 OpenF1 을 다시 호출하지 않는다
    openf1_calls.clear()
    assert standings.sync_standings(_at("2027-03-08T00:15:00")) is True
    assert openf1_calls == []


def test_OpenF1이_실패해도_순위_동기화는_성공한다(app_client, jolpica, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("429 rate-limited")

    monkeypatch.setattr(standings, "openf1_get", boom)
    responses, _ = jolpica
    responses[2027] = _standings_payload(2027, 1, [(12, "Kimi", "Antonelli", "Mercedes", 25)])
    assert standings.sync_standings(_at("2027-03-08T00:00:00")) is True


def test_은퇴_드라이버도_driver_photos에_있으면_상세에서_사진이_나온다(app_client, monkeypatch):
    import drivers as drv_mod
    _seed_standings(2026, 23, 23)
    url = "https://media.formula1.com/content/dam/fom-website/drivers/D/DANRIC01/danric01.png.transform/2col/image.png"
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO driver_photos (driver_id, season, image_url, updated_at) VALUES (?, ?, ?, ?)",
            ("ricciardo", 2024, url, "2026-12-28T00:00:00+00:00"),
        )
    monkeypatch.setattr(drv_mod, "_career", lambda did, stamp: {
        "id": did, "name": "Daniel Ricciardo", "code": "RIC", "number": 3,
        "nationality": "Australian", "date_of_birth": "1989-07-01",
        "career": {"races": 257, "wins": 8, "podiums": 32, "poles": 3}, "years": [2024],
    })
    monkeypatch.setattr(drv_mod, "_season", lambda *a, **kw: None)

    client, _ = app_client
    body = client.get("/api/drivers/ricciardo").json()
    assert body["on_grid"] is False
    assert body["image_url"] == url


def test_과거_시즌_백필은_한번만_실행된다(app_client, jolpica, monkeypatch):
    responses, calls = jolpica
    responses[2023] = _standings_payload(2023, 22, [(3, "Daniel", "Ricciardo", "AlphaTauri", 6)])
    responses[2024] = _standings_payload(2024, 24, [(24, "Guanyu", "Zhou", "Sauber", 4)])

    def fake_openf1(path, params=None, **kw):
        if path == "sessions":
            return [{"session_key": params["year"] * 10, "date_start": f"{params['year']}-11-01T00:00:00+00:00"}]
        if path == "drivers":
            if params["session_key"] == 20230:
                return [{"driver_number": 3, "name_acronym": "RIC", "first_name": "Daniel", "last_name": "Ricciardo",
                         "headshot_url": "https://www.formula1.com/content/dam/fom-website/drivers/D/DANRIC01/danric01.png.transform/1col/image.png"}]
            if params["session_key"] == 20240:
                return [{"driver_number": 24, "name_acronym": "ZHO", "first_name": "Guanyu", "last_name": "Zhou",
                         "headshot_url": "https://media.formula1.com/content/dam/fom-website/drivers/G/GUAZHO01/guazho01.png.transform/1col/image.png"}]
        return []

    monkeypatch.setattr(standings, "PHOTO_OPENF1_DELAY", 0)
    monkeypatch.setattr(standings, "openf1_get", fake_openf1)
    assert standings.backfill_recent_driver_photos(cur_year=2025, now=_at("2025-05-01T00:00:00")) == 2
    assert calls == [2023, 2024]

    # 두 번째 호출은 이미 백필 완료된 시즌을 건너뛴다
    calls.clear()
    assert standings.backfill_recent_driver_photos(cur_year=2025, now=_at("2025-05-02T00:00:00")) == 0
    assert calls == []

    with db.get_conn() as conn:
        assert "DANRIC01" in db.resolve_driver_photo(conn, "ricciardo", season=2026)
        assert "GUAZHO01" in db.resolve_driver_photo(conn, "zhou", season=2026)


def test_시즌_초반_교체_드라이버도_개막_세션에서_찾는다(app_client, monkeypatch):
    """최종전에 없던 시즌 초반 드라이버도 최신·개막·중반 세션 분산 조회로 잡힌다."""
    def fake_openf1(path, params=None, **kw):
        if path == "sessions":
            return [
                {"session_key": 101, "date_start": "2025-03-16T04:00:00+00:00"},
                {"session_key": 112, "date_start": "2025-07-06T14:00:00+00:00"},
                {"session_key": 124, "date_start": "2025-12-07T13:00:00+00:00"},
            ]
        if path == "drivers":
            if params["session_key"] == 124:
                return [{"driver_number": 43, "name_acronym": "COL", "first_name": "Franco", "last_name": "Colapinto",
                         "headshot_url": "https://media.formula1.com/content/dam/fom-website/drivers/F/FRACOL01/fracol01.png.transform/1col/image.png"}]
            if params["session_key"] == 101:
                return [{"driver_number": 7, "name_acronym": "DOO", "first_name": "Jack", "last_name": "Doohan",
                         "headshot_url": "https://media.formula1.com/content/dam/fom-website/drivers/J/JACDOO01/jacdoo01.png.transform/1col/image.png"}]
        return []

    monkeypatch.setattr(standings, "PHOTO_OPENF1_DELAY", 0)
    monkeypatch.setattr(standings, "openf1_get", fake_openf1)
    items = [
        {"Driver": {"driverId": "colapinto", "permanentNumber": "43", "code": "COL", "givenName": "Franco", "familyName": "Colapinto"}},
        {"Driver": {"driverId": "doohan", "permanentNumber": "7", "code": "DOO", "givenName": "Jack", "familyName": "Doohan"}},
    ]
    assert standings.sync_season_driver_photos(2025, items, done_round=24, now=_at("2025-12-20T00:00:00")) == 2
    with db.get_conn() as conn:
        assert "JACDOO01" in db.resolve_driver_photo(conn, "doohan", season=2026)
        assert "FRACOL01" in db.resolve_driver_photo(conn, "colapinto", season=2025)
        assert db.resolve_driver_photo(conn, "colapinto", season=2026) == "/static/images/colapinto.webp"


def test_2024_이후_시즌은_연도_팀별_정식_유니폼_사진으로_저장하고_드라이버_상세에_전달한다(app_client, monkeypatch):
    """2024 메르세데스 해밀턴 · 2025 페라리 해밀턴처럼 연도별 유니폼 사진이 구분된다."""
    import drivers as drv_mod

    ok_urls = {
        "https://media.formula1.com/image/upload/c_fill,w_440,h_440,g_north/q_auto/v1740000000/common/f1/2024/mercedes/lewham01/2024mercedeslewham01right.webp",
        "https://media.formula1.com/image/upload/c_fill,w_440,h_440,g_north/q_auto/v1740000000/common/f1/2024/haas/nichul01/2024haasnichul01right.webp",
    }

    class _Head:
        def __init__(self, code):
            self.status_code = code

    monkeypatch.setattr(standings.requests, "head", lambda url, **kw: _Head(200 if url in ok_urls else 404))
    monkeypatch.setattr(standings, "PHOTO_OPENF1_DELAY", 0)

    def fake_openf1(path, params=None, **kw):
        if path == "sessions":
            return [{"session_key": 202401, "date_start": "2024-12-01T13:00:00+00:00"}]
        if path == "drivers":
            return [
                {"driver_number": 44, "name_acronym": "HAM", "first_name": "Lewis", "last_name": "Hamilton",
                 "team_name": "Mercedes",
                 "headshot_url": "https://media.formula1.com/content/dam/fom-website/drivers/L/LEWHAM01/lewham01.png.transform/1col/image.png"},
                {"driver_number": 27, "name_acronym": "HUL", "first_name": "Nico", "last_name": "Hulkenberg",
                 "team_name": "Haas F1 Team",
                 "headshot_url": "https://media.formula1.com/content/dam/fom-website/drivers/N/NICHUL01/nichul01.png.transform/1col/image.png"},
            ]
        return []

    monkeypatch.setattr(standings, "openf1_get", fake_openf1)
    items = [
        {"Driver": {"driverId": "hamilton", "permanentNumber": "44", "code": "HAM", "givenName": "Lewis", "familyName": "Hamilton"}},
        {"Driver": {"driverId": "hulkenberg", "permanentNumber": "27", "code": "HUL", "givenName": "Nico", "familyName": "Hülkenberg"}},
    ]
    assert standings.sync_season_driver_photos(2024, items, done_round=24, now=_at("2024-12-10T00:00:00")) == 2

    with db.get_conn() as conn:
        ham_map = db.driver_photos_by_year(conn, "hamilton")
        hul_map = db.driver_photos_by_year(conn, "hulkenberg")
    assert "/2024/mercedes/lewham01/2024mercedeslewham01right.webp" in ham_map["2024"]
    assert ham_map["2026"] == "/static/images/hamilton.webp"
    assert "/2024/haas/nichul01/2024haasnichul01right.webp" in hul_map["2024"]

    # 드라이버 상세 API 응답에 연도별 photos 맵이 포함된다
    _seed_standings(2026, 23, 23)
    monkeypatch.setattr(drv_mod, "_career", lambda did, stamp: {
        "id": did, "name": "Lewis Hamilton", "code": "HAM", "number": 44,
        "nationality": "British", "date_of_birth": "1985-01-07",
        "career": {"races": 356, "wins": 105, "podiums": 202, "poles": 104}, "years": [2024, 2026],
    })
    monkeypatch.setattr(drv_mod, "_season", lambda *a, **kw: None)
    client, _ = app_client
    body = client.get("/api/drivers/hamilton").json()
    assert "/2024/mercedes/lewham01/" in body["photos"]["2024"]
    assert body["photos"]["2026"] == "/static/images/hamilton.webp"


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

    monkeypatch.setattr(schedule, "_get", fake_get)
    sched = schedule._fetch_schedule(_at("2026-11-01T00:00:00"))
    assert asked == [2026]
    assert [s["year"] for s in sched] == [2026]


def test_올해_세션이_다_끝났으면_내년_일정을_이어붙인다(monkeypatch):
    def fake_get(path, params=None, **kw):
        if path != "sessions":
            return []
        if params["year"] == 2026:
            return [_openf1_session("Race", "2026-12-06T13:00:00+00:00", "2026-12-06T15:00:00+00:00")]
        return [_openf1_session("Day 1", "2027-02-24T04:00:00+00:00", "2027-02-24T12:00:00+00:00", key=2)]

    monkeypatch.setattr(schedule, "_get", fake_get)
    sched = schedule._fetch_schedule(_at("2026-12-19T00:00:00"))
    assert [(s["year"], s["name"]) for s in sched] == [(2026, "Race"), (2027, "Day 1")]


def test_내년_일정_조회가_실패해도_올해_일정은_쓴다(monkeypatch):
    def fake_get(path, params=None, **kw):
        if params["year"] == 2027:
            raise RuntimeError("429 rate-limited")
        if path != "sessions":
            return []
        return [_openf1_session("Race", "2026-12-06T13:00:00+00:00", "2026-12-06T15:00:00+00:00")]

    monkeypatch.setattr(schedule, "_get", fake_get)
    sched = schedule._fetch_schedule(_at("2026-12-19T00:00:00"))
    assert len(sched) == 1 and sched[0]["year"] == 2026


def test_일정_로드_실패시_캐시를_쓴다(monkeypatch, tmp_path):
    cache = tmp_path / "schedule_cache.json"
    cache.write_text(json.dumps(SEASON_2027), encoding="utf-8")
    monkeypatch.setattr(schedule, "SCHED_CACHE", str(cache))

    def boom(*a, **kw):
        raise RuntimeError("401")

    monkeypatch.setattr(schedule, "_get", boom)
    assert schedule._load_schedule() == SEASON_2027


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
    monkeypatch.setattr(schedule, "SCHEDULE", CAL_2027)
    monkeypatch.setattr(schedule, "cached_race_rounds", lambda year: {})
    rounds = schedule._calendar_rounds(2027, _at("2026-12-19T00:00:00"))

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
    monkeypatch.setattr(schedule, "SCHEDULE", CAL_2027)
    monkeypatch.setattr(schedule, "cached_race_rounds", lambda year: {})
    status = lambda when: [r["status"] for r in schedule._calendar_rounds(2027, _at(when))]

    assert status("2026-12-19T00:00:00") == ["next", "upcoming", "upcoming"]     # 개막 전
    assert status("2027-03-01T00:00:00") == ["done", "next", "upcoming"]         # 테스트 뒤
    assert status("2027-03-13T00:00:00") == ["done", "live", "upcoming"]         # 주말 진행 중(세션 사이 포함)
    assert status("2027-03-15T00:00:00") == ["done", "done", "next"]
    assert status("2027-12-31T00:00:00") == ["done", "done", "done"]


def test_결과_라운드는_레이스_날짜로_맞춘다(monkeypatch):
    """일정(OpenF1)의 순번을 결과(Jolpica) 라운드로 그대로 쓰지 않는다 — 출처가 다르다."""
    monkeypatch.setattr(schedule, "SCHEDULE", CAL_2027)
    monkeypatch.setattr(schedule, "cached_race_rounds", lambda year: {"2027-03-21": 3})
    rounds = schedule._calendar_rounds(2027, _at("2027-12-31T00:00:00"))
    assert [r["results_round"] for r in rounds] == [None, None, 3]   # 못 맞춘 그랑프리는 None(링크 없음)
    assert rounds[2]["round"] == 2                                   # 화면 순번은 일정 기준 그대로


def test_meeting_key가_없는_옛_캐시도_묶는다(monkeypatch):
    """옛 일정 캐시에는 meeting_key 가 없다 → 서킷 이름과 날짜 간격으로 나눈다."""
    old = [{k: v for k, v in s.items() if k not in ("meeting_key", "meeting")} for s in CAL_2027]
    monkeypatch.setattr(schedule, "SCHEDULE", old)
    monkeypatch.setattr(schedule, "cached_race_rounds", lambda year: {})
    rounds = schedule._calendar_rounds(2027, _at("2026-12-19T00:00:00"))
    # 테스트와 개막전이 같은 서킷(Sakhir)이지만 2주 떨어져 있어 다른 행사로 나뉜다
    assert [(r["round"], r["testing"], r["name"]) for r in rounds] == [(None, True, ""), (1, False, ""), (2, False, "")]


def test_api_calendar_기본_시즌과_연도_선택(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026 + CAL_2027)
    monkeypatch.setattr(schedule, "cached_race_rounds", lambda year: {})

    body = client.get("/api/calendar").json()
    default = body["year"]
    assert body["years"] == [2027, 2026]
    assert default in (2026, 2027) and body["rounds"]

    body = client.get("/api/calendar?year=2026").json()
    assert body["year"] == 2026 and [r["country"] for r in body["rounds"]] == ["Qatar", "United Arab Emirates"]

    # 일정에 없는 연도를 달라고 하면 기본 시즌으로
    assert client.get("/api/calendar?year=1999").json()["year"] == default


def test_기본_시즌은_남은_세션이_있는_시즌(monkeypatch):
    monkeypatch.setattr(schedule, "SCHEDULE", SEASON_2026 + CAL_2027)
    assert schedule._calendar_default_year(_at("2026-11-01T00:00:00")) == 2026     # 시즌 중
    assert schedule._calendar_default_year(_at("2026-12-19T00:00:00")) == 2027     # 오프시즌 → 다음 시즌
    assert schedule._calendar_default_year(_at("2028-01-01T00:00:00")) == 2027     # 전부 끝남 → 가장 최근


def test_일정을_못_받았으면_빈_달력(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(schedule, "SCHEDULE", [])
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

    monkeypatch.setattr(schedule, "_get", fake_get)
    sessions = schedule._fetch_sessions(2027)
    assert [(s["name"], s["meeting_key"], s["meeting"]) for s in sessions] == [("Race", 1310, "Bahrain Grand Prix")]


def test_그랑프리_이름_조회가_실패해도_일정은_쓴다(monkeypatch):
    def fake_get(path, params=None, **kw):
        if path == "meetings":
            raise RuntimeError("429 rate-limited")
        return [{**_openf1_session("Race", "2027-03-14T15:00:00+00:00", "2027-03-14T17:00:00+00:00"), "meeting_key": 1310}]

    monkeypatch.setattr(schedule, "_get", fake_get)
    sessions = schedule._fetch_sessions(2027)
    assert len(sessions) == 1 and sessions[0]["meeting"] == ""


def test_캐시된_시즌_일정에서_레이스_날짜별_라운드(monkeypatch):
    cache = {"races_2026.json": [{"round": 22, "date": "2026-11-29"}, {"round": 23, "date": "2026-12-06"},
                                 {"round": 24}]}                       # 날짜 없는 항목은 건너뛴다
    monkeypatch.setattr(results, "_res_cache_read", lambda name: cache.get(name))
    assert results.cached_race_rounds(2026) == {"2026-11-29": 22, "2026-12-06": 23}
    assert results.cached_race_rounds(2027) == {}


# --- 순위표의 우승·포디움 횟수 --------------------------------------------------
def _podium_race(rnd, driver, team):
    return {"round": str(rnd), "Results": [{"Driver": {"driverId": driver}, "Constructor": {"constructorId": team}}]}


PODIUM_RACES = {       # 2라운드: R1 안토넬리-러셀-베르스타펜, R2 베르스타펜-안토넬리-러셀
    1: [_podium_race(1, "antonelli", "mercedes"), _podium_race(2, "verstappen", "red_bull")],
    2: [_podium_race(1, "russell", "mercedes"), _podium_race(2, "antonelli", "mercedes")],
    3: [_podium_race(1, "verstappen", "red_bull"), _podium_race(2, "russell", "mercedes")],
}


def test_포디움_집계는_드라이버와_팀을_따로_센다():
    out = results._count_podiums(PODIUM_RACES)
    assert out["drivers"] == {"antonelli": {"wins": 1, "podiums": 2}, "verstappen": {"wins": 1, "podiums": 2},
                              "russell": {"wins": 0, "podiums": 2}}
    # 한 레이스에 두 대가 포디움에 오르면 팀은 2회
    assert out["teams"] == {"mercedes": {"wins": 1, "podiums": 4}, "red_bull": {"wins": 1, "podiums": 2}}


def test_포디움_집계는_라운드가_바뀔_때만_조회한다(monkeypatch):
    cache, asked = {}, []
    monkeypatch.setattr(results, "_res_cache_read", lambda name: cache.get(name))
    monkeypatch.setattr(results, "_res_cache_write", lambda name, data: cache.__setitem__(name, data))

    def fake_jolpi(path):
        asked.append(path)
        return {"RaceTable": {"Races": PODIUM_RACES[int(path.split("/results/")[1][0])]}}

    monkeypatch.setattr(results, "_jolpi", fake_jolpi)
    first = results.season_podiums(2026, 2)
    assert first["drivers"]["antonelli"] == {"wins": 1, "podiums": 2}
    assert asked == ["2026/results/1.json?limit=100", "2026/results/2.json?limit=100", "2026/results/3.json?limit=100"]

    assert results.season_podiums(2026, 2) == first and len(asked) == 3      # 같은 라운드 → 캐시
    results.season_podiums(2026, 3)
    assert len(asked) == 6                                                   # 라운드가 바뀌면 다시


def test_포디움_집계_실패시_옛_라운드_값을_쓰지_않는다(monkeypatch):
    """순위(우승 수)는 새 라운드인데 포디움만 옛 값이면 모순이 생긴다 → 모름(None)으로."""
    cache = {"podiums_2026.json": {"round": 1, "drivers": {"antonelli": {"wins": 1, "podiums": 1}}, "teams": {},
                                   "rounds": {}}}
    monkeypatch.setattr(results, "_res_cache_read", lambda name: cache.get(name))

    def boom(path):
        raise results.JolpicaBusy("429")

    monkeypatch.setattr(results, "_jolpi", boom)
    assert results.season_podiums(2026, 2) is None
    assert results.season_podiums(2026, 1)["drivers"]["antonelli"]["podiums"] == 1   # 같은 라운드는 캐시 그대로


STANDING_ROWS = [(12, "Kimi", "Antonelli", "Mercedes", 43), (3, "Max", "Verstappen", "Red Bull", 40),
                 (63, "George", "Russell", "Mercedes", 33), (44, "Lewis", "Hamilton", "Ferrari", 20)]


def test_순위_API가_우승과_포디움_횟수를_준다(app_client, jolpica, monkeypatch):
    client, _ = app_client
    responses, _ = jolpica
    responses[2026] = _standings_payload(2026, 2, STANDING_ROWS, wins={12: 1, 3: 1})
    monkeypatch.setattr(standings, "season_podiums", lambda year, rnd: results._count_podiums(PODIUM_RACES))
    assert standings.sync_standings(_at("2026-03-20T00:00:00")) is True

    drivers = {d["name"]: (d["wins"], d["podiums"]) for d in client.get("/api/standings/drivers").json()}
    assert drivers == {"Kimi Antonelli": (1, 2), "Max Verstappen": (1, 2), "George Russell": (0, 2),
                       "Lewis Hamilton": (0, 0)}                       # 포디움이 없으면 0 (모름이 아니다)
    teams = {t["team"]: (t["wins"], t["podiums"]) for t in client.get("/api/standings/constructors").json()}
    assert teams == {"Mercedes": (1, 4), "Red Bull": (1, 2), "Ferrari": (0, 0)}


def test_포디움_집계를_못_받으면_우승만_채우고_포디움은_비운다(app_client, jolpica):
    client, _ = app_client
    responses, _ = jolpica                                             # fixture: season_podiums → None
    responses[2026] = _standings_payload(2026, 2, STANDING_ROWS, wins={12: 1, 3: 1})
    assert standings.sync_standings(_at("2026-03-20T00:00:00")) is True

    drivers = {d["name"]: (d["wins"], d["podiums"]) for d in client.get("/api/standings/drivers").json()}
    assert drivers["Kimi Antonelli"] == (1, None) and drivers["Lewis Hamilton"] == (0, None)
    teams = {t["team"]: (t["wins"], t["podiums"]) for t in client.get("/api/standings/constructors").json()}
    assert teams == {"Mercedes": (1, None), "Red Bull": (1, None), "Ferrari": (0, None)}   # 팀 우승 = 드라이버 합


def test_순위_응답에_wins가_없으면_집계값으로_채운다(app_client, jolpica, monkeypatch):
    client, _ = app_client
    responses, _ = jolpica
    responses[2026] = _standings_payload(2026, 2, STANDING_ROWS)       # wins 없음
    assert standings.sync_standings(_at("2026-03-20T00:00:00")) is True
    assert client.get("/api/standings/drivers").json()[0]["wins"] is None      # 집계도 없으면 모름

    monkeypatch.setattr(standings, "season_podiums", lambda year, rnd: results._count_podiums(PODIUM_RACES))
    assert standings.sync_standings(_at("2026-03-20T00:15:00")) is True
    assert client.get("/api/standings/drivers").json()[0]["wins"] == 1


# --- 컨스트럭터 순위는 공식 값 ---------------------------------------------------
def _official(*rows):
    return [{"id": i, "name": n, "points": p, "wins": w} for i, n, p, w in rows]


def test_컨스트럭터_점수는_공식_순위를_쓴다(app_client, jolpica, monkeypatch):
    """시즌 중 팀을 옮긴 드라이버가 있으면 '드라이버 합'은 공식 값과 달라진다.

    로슨(91점)이 레이싱 불스 소속으로 잡히지만 그중 14점은 레드불에서 딴 점수인 경우:
    드라이버 합으로는 레드불 471 · 맥라렌 484 로 순위가 뒤바뀐다(공식은 레드불 485).
    """
    client, _ = app_client
    responses, _ = jolpica
    responses[2026] = _standings_payload(2026, 23, [
        (3, "Max", "Verstappen", "Red Bull", 341), (1, "Lando", "Norris", "McLaren", 284),
        (81, "Oscar", "Piastri", "McLaren", 200), (6, "Isack", "Hadjar", "Red Bull", 130),
        (30, "Liam", "Lawson", "RB", 91)], wins={3: 5, 1: 3})
    monkeypatch.setattr(standings, "_fetch_constructor_standings", lambda year, rnd: _official(
        ("red_bull", "Red Bull", 485, 5), ("mclaren", "McLaren", 484, 3), ("rb", "RB", 77, 0)))
    assert standings.sync_standings(_at("2026-12-19T00:00:00")) is True

    teams = [(t["rank"], t["team"], t["points"], t["wins"]) for t in client.get("/api/standings/constructors").json()]
    assert teams == [(1, "Red Bull", 485, 5), (2, "McLaren", 484, 3), (3, "RB", 77, 0)]
    # 드라이버 순위표의 팀 표시는 그대로
    assert {d["name"]: d["team"] for d in client.get("/api/standings/drivers").json()}["Liam Lawson"] == "RB"


def test_동점인_팀은_공식_순서를_따른다(app_client, jolpica, monkeypatch):
    client, _ = app_client
    responses, _ = jolpica
    responses[2026] = _standings_payload(2026, 2, [(12, "Kimi", "Antonelli", "Mercedes", 43)])
    monkeypatch.setattr(standings, "_fetch_constructor_standings", lambda year, rnd: _official(
        ("mercedes", "Mercedes", 43, 1), ("williams", "Williams", 0, 0), ("audi", "Audi", 0, 0),
        ("cadillac", "Cadillac F1 Team", 0, 0)))
    assert standings.sync_standings(_at("2026-03-20T00:00:00")) is True
    assert [t["team"] for t in client.get("/api/standings/constructors").json()] == [
        "Mercedes", "Williams", "Audi", "Cadillac F1 Team"]      # 드라이버가 없는 팀도 빠지지 않는다


def test_공식_순위와_포디움_집계가_함께_있으면_각각_채운다(app_client, jolpica, monkeypatch):
    client, _ = app_client
    responses, _ = jolpica
    responses[2026] = _standings_payload(2026, 2, STANDING_ROWS, wins={12: 1, 3: 1})
    monkeypatch.setattr(standings, "season_podiums", lambda year, rnd: results._count_podiums(PODIUM_RACES))
    monkeypatch.setattr(standings, "_fetch_constructor_standings", lambda year, rnd: _official(
        ("mercedes", "Mercedes", 76, 1), ("red_bull", "Red Bull", 40, 1), ("ferrari", "Ferrari", 20, 0)))
    assert standings.sync_standings(_at("2026-03-20T00:00:00")) is True
    teams = {t["team"]: (t["points"], t["wins"], t["podiums"]) for t in client.get("/api/standings/constructors").json()}
    assert teams == {"Mercedes": (76, 1, 4), "Red Bull": (40, 1, 2), "Ferrari": (20, 0, 0)}


def _cons_response(rnd, rows):
    return _Resp({"MRData": {"StandingsTable": {"StandingsLists": [{"season": "2026", "round": str(rnd),
                  "ConstructorStandings": [{"points": str(p), "wins": str(w),
                                            "Constructor": {"constructorId": i, "name": n}} for i, n, p, w in rows]}]}}})


def test_공식_컨스트럭터_순위_조회(monkeypatch):
    monkeypatch.setattr(standings.requests, "get",
                        lambda url, **kw: _cons_response(23, [("red_bull", "Red Bull", 485, 5)]))
    assert standings._fetch_constructor_standings(2026, 23) == [
        {"id": "red_bull", "name": "Red Bull", "points": 485, "wins": 5}]
    # 드라이버 순위와 라운드가 다르면 쓰지 않는다(한쪽만 새 라운드면 점수가 서로 안 맞는다)
    assert standings._fetch_constructor_standings(2026, 22) is None


def test_공식_컨스트럭터_순위_조회_실패는_None(monkeypatch):
    def boom(url, **kw):
        raise RuntimeError("timeout")

    monkeypatch.setattr(standings.requests, "get", boom)
    assert standings._fetch_constructor_standings(2026, 23) is None
    monkeypatch.setattr(standings.requests, "get", lambda url, **kw: _Resp(_standings_payload(2026, None, [])))
    assert standings._fetch_constructor_standings(2026, 23) is None            # 아직 순위가 없는 시즌


# --- 드라이버의 팀 표시는 현재 팀 ------------------------------------------------
def _moved_payload():
    """로슨: rb 로 시작 → red_bull 에서 3경기 → rb 로 복귀. 순위 응답의 팀 목록은 처음 뛴 순서."""
    payload = _standings_payload(2026, 23, [(6, "Isack", "Hadjar", "Red Bull", 130),
                                            (30, "Liam", "Lawson", "RB", 91),
                                            (22, "Yuki", "Tsunoda", "RB", 1)])
    rows = payload["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"]
    rows[1]["Constructors"] = [{"constructorId": "rb", "name": "RB"}, {"constructorId": "red_bull", "name": "Red Bull"}]
    rows[2]["Constructors"] = [{"constructorId": "rb", "name": "RB"}, {"constructorId": "red_bull", "name": "Red Bull"}]
    return payload


def _driver_teams(client):
    return {d["name"]: d["team"] for d in client.get("/api/standings/drivers").json()}


def test_팀을_옮긴_드라이버는_최근_레이스의_팀으로_표시한다(app_client, jolpica, monkeypatch):
    client, _ = app_client
    responses, _ = jolpica
    responses[2026] = _moved_payload()
    asked = []

    def fake_current(year, rnd, ids):
        asked.append((year, rnd, ids))
        return {"lawson": "rb", "tsunoda": "red_bull"}

    monkeypatch.setattr(standings, "current_teams", fake_current)
    assert standings.sync_standings(_at("2026-12-19T00:00:00")) is True
    assert asked == [(2026, 23, ["lawson", "tsunoda"])]          # 한 팀에서만 뛴 드라이버는 묻지 않는다
    assert _driver_teams(client) == {"Isack Hadjar": "Red Bull", "Liam Lawson": "RB", "Yuki Tsunoda": "Red Bull"}


def test_현재_팀을_확인하지_못하면_마지막에_합류한_팀으로(app_client, jolpica, monkeypatch):
    client, _ = app_client
    responses, _ = jolpica
    responses[2026] = _moved_payload()
    monkeypatch.setattr(standings, "current_teams", lambda year, rnd, ids: {"tsunoda": "ferrari"})   # 로슨 실패, 츠노다는 엉뚱한 값
    assert standings.sync_standings(_at("2026-12-19T00:00:00")) is True
    teams = _driver_teams(client)
    assert teams["Liam Lawson"] == "Red Bull" and teams["Yuki Tsunoda"] == "Red Bull"


def test_팀을_옮긴_드라이버가_없으면_조회하지_않는다(app_client, jolpica, monkeypatch):
    responses, _ = jolpica
    responses[2026] = _standings_payload(2026, 23, [(12, "Kimi", "Antonelli", "Mercedes", 442)])

    def boom(*a):
        raise AssertionError("부르면 안 된다")

    monkeypatch.setattr(standings, "current_teams", boom)
    assert standings.sync_standings(_at("2026-12-19T00:00:00")) is True


def _driver_races(*teams):
    return {"RaceTable": {"Races": [{"round": str(i + 1), "Results": [{"Constructor": {"constructorId": t}}]}
                                    for i, t in enumerate(teams)]}}


def test_현재_팀은_가장_최근_레이스에서_읽고_라운드별로_캐시한다(monkeypatch):
    cache, asked = {}, []
    monkeypatch.setattr(results, "_res_cache_read", lambda name: cache.get(name))
    monkeypatch.setattr(results, "_res_cache_write", lambda name, data: cache.__setitem__(name, data))

    def fake_jolpi(path):
        asked.append(path)
        return _driver_races("rb", "red_bull", "rb") if "lawson" in path else _driver_races("rb", "red_bull")

    monkeypatch.setattr(results, "_jolpi", fake_jolpi)
    assert results.current_teams(2026, 3, ["lawson", "tsunoda"]) == {"lawson": "rb", "tsunoda": "red_bull"}
    assert asked == ["2026/drivers/lawson/results.json?limit=100", "2026/drivers/tsunoda/results.json?limit=100"]

    assert results.current_teams(2026, 3, ["lawson"]) == {"lawson": "rb"} and len(asked) == 2    # 캐시
    results.current_teams(2026, 4, ["lawson"])
    assert len(asked) == 3                                                                      # 새 라운드


def test_현재_팀_조회가_일부_실패하면_캐시하지_않는다(monkeypatch):
    cache = {}
    monkeypatch.setattr(results, "_res_cache_read", lambda name: cache.get(name))
    monkeypatch.setattr(results, "_res_cache_write", lambda name, data: cache.__setitem__(name, data))

    def flaky(path):
        if "tsunoda" in path:
            raise results.JolpicaBusy("429")
        return _driver_races("rb")

    monkeypatch.setattr(results, "_jolpi", flaky)
    assert results.current_teams(2026, 3, ["lawson", "tsunoda"]) == {"lawson": "rb"}
    assert cache == {}                       # 적어 두면 츠노다의 실패가 다음 라운드까지 굳는다


# --- 경기 일정 .ics 내보내기 -------------------------------------------------
def test_캘린더_ics_시즌_전체와_특정_라운드(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(schedule, "_utcnow", lambda: _at("2026-03-01T00:00:00"))
    monkeypatch.setattr(schedule, "cached_race_rounds", lambda year: {})
    monkeypatch.setattr(schedule, "SCHEDULE", [
        {"session_key": 1, "name": "Qualifying", "country": "Australia", "circuit": "Melbourne",
         "start": "2026-03-07T05:00:00+00:00", "end": "2026-03-07T06:00:00+00:00",
         "year": 2026, "meeting_key": 10, "meeting": "Australian Grand Prix"},
        {"session_key": 2, "name": "Race", "country": "Australia", "circuit": "Melbourne",
         "start": "2026-03-08T04:00:00+00:00", "end": "2026-03-08T06:00:00+00:00",
         "year": 2026, "meeting_key": 10, "meeting": "Australian Grand Prix"},
        {"session_key": 3, "name": "Race", "country": "China", "circuit": "Shanghai",
         "start": "2026-03-15T07:00:00+00:00", "end": "2026-03-15T09:00:00+00:00",
         "year": 2026, "meeting_key": 20, "meeting": "Chinese Grand Prix"},
    ])

    r = client.get("/api/calendar.ics?year=2026")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/calendar")
    assert 'filename="f1-2026.ics"' in r.headers["content-disposition"]
    body = r.text
    assert body.startswith("BEGIN:VCALENDAR\r\n") and body.endswith("END:VCALENDAR\r\n")
    assert body.count("BEGIN:VEVENT") == 3
    assert "DTSTART:20260308T040000Z\r\n" in body
    assert "LOCATION:Melbourne\\, Australia\r\n" in body

    r1 = client.get("/api/calendar.ics?year=2026&round=1")
    assert r1.status_code == 200
    assert 'filename="f1-2026-r1.ics"' in r1.headers["content-disposition"]
    assert r1.text.count("BEGIN:VEVENT") == 2 and "Chinese Grand Prix" not in r1.text

    assert client.get("/api/calendar.ics?year=2026&round=99").status_code == 404
    assert client.get("/api/calendar.ics?year=1999").status_code == 404
