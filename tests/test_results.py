"""그랑프리 결과 (results.py) — 결과 행 확장, 레이스 부가 정보, 캐시 판정.

외부 API(Jolpica·OpenF1)는 경로별 응답을 정해 주는 가짜로 바꾸고, 파일 캐시는 메모리로 바꾼다.
"""
import pytest

import results


# --- 결과 행 ----------------------------------------------------------------
def test_레이스_행에_드라이버_id와_베스트_랩이_실린다():
    row = results._rows_race([{
        "position": "1", "positionText": "1", "number": "3", "grid": "4", "laps": "58",
        "points": "25", "status": "Finished",
        "Driver": {"driverId": "max_verstappen", "code": "VER", "givenName": "Max", "familyName": "Verstappen"},
        "Constructor": {"name": "Red Bull"},
        "Time": {"time": "1:27:36.635"},
        "FastestLap": {"rank": "1", "lap": "36", "Time": {"time": "1:27.335"}},
    }])[0]
    assert (row["id"], row["code"], row["status"]) == ("max_verstappen", "VER", "Finished")
    assert (row["fl_rank"], row["fl_lap"], row["fl_time"]) == (1, "36", "1:27.335")


def test_베스트_랩이_없는_행():
    """0랩 리타이어, 그리고 베스트 랩 기록이 없던 옛 시즌."""
    row = results._rows_race([{"positionText": "R", "status": "Retired",
                               "Driver": {"givenName": "A", "familyName": "B"},
                               "Constructor": {"name": "T"}}])[0]
    assert (row["fl_rank"], row["fl_lap"], row["fl_time"]) == (None, "", "")
    assert row["id"] is None and row["time"] == "Retired"


def test_예선_행에_드라이버_id가_실린다():
    row = results._rows_quali([{"position": "1", "number": "6", "Q1": "1:24.544",
                                "Driver": {"driverId": "hadjar", "givenName": "Isack", "familyName": "Hadjar"},
                                "Constructor": {"name": "Red Bull"}}])[0]
    assert row["id"] == "hadjar" and row["q2"] == ""


# --- 타이어 스틴트 · 날씨 ------------------------------------------------------
def test_스틴트는_드라이버별_순서대로_묶는다():
    rows = [
        {"driver_number": 3, "stint_number": 2, "lap_start": 15, "lap_end": 34, "compound": "MEDIUM", "tyre_age_at_start": 0},
        {"driver_number": 16, "stint_number": 1, "lap_start": 1, "lap_end": 21, "compound": "soft", "tyre_age_at_start": 0},
        {"driver_number": 3, "stint_number": 1, "lap_start": 1, "lap_end": 14, "compound": "SOFT", "tyre_age_at_start": 3},
    ]
    out = results._stints_by_driver(rows)
    assert list(out) == ["3", "16"]                              # 열쇠는 카 넘버(문자열)
    assert out["3"] == [{"compound": "SOFT", "from": 1, "to": 14, "age": 3},
                        {"compound": "MEDIUM", "from": 15, "to": 34, "age": 0}]
    assert out["16"][0]["compound"] == "SOFT"                    # 대문자로 통일


def test_그릴_수_없는_스틴트는_버린다():
    rows = [
        {"driver_number": 3, "stint_number": 1, "lap_start": None, "lap_end": 14, "compound": "SOFT"},
        {"driver_number": 3, "stint_number": 2, "lap_start": 20, "lap_end": 15, "compound": "SOFT"},   # 끝 < 시작
        {"driver_number": None, "stint_number": 1, "lap_start": 1, "lap_end": 5, "compound": "SOFT"},
        {"driver_number": 4, "stint_number": 1, "lap_start": 1, "lap_end": 5, "compound": None},
    ]
    assert results._stints_by_driver(rows) == {"4": [{"compound": "UNKNOWN", "from": 1, "to": 5, "age": 0}]}


def test_날씨_요약():
    rows = [{"air_temperature": 26.0, "track_temperature": 30.0, "rainfall": 0},
            {"air_temperature": 27.0, "track_temperature": 33.0, "rainfall": 0},
            {"air_temperature": None, "track_temperature": 31.5}]
    assert results._weather_summary(rows) == {"air": 26.5, "track": 31.5, "rain": False}
    assert results._weather_summary(rows + [{"rainfall": 1}])["rain"] is True
    assert results._weather_summary([]) is None


# --- 가짜 외부 API ------------------------------------------------------------
def _result(pos, num, did, grid, fastest=False):
    r = {"position": str(pos), "positionText": str(pos), "number": str(num), "grid": str(grid),
         "laps": "58", "points": "25", "status": "Finished",
         "Driver": {"driverId": did, "givenName": did, "familyName": "X"},
         "Constructor": {"name": "Team"}, "Time": {"time": "1:27:36.635"}}
    if fastest:
        r["FastestLap"] = {"rank": "1", "lap": "36", "Time": {"time": "1:27.335"}}
    return r


def _pit(stops, total=None):
    return {"total": str(len(stops) if total is None else total),
            "RaceTable": {"Races": [{"PitStops": stops}] if stops else []}}


@pytest.fixture
def api(monkeypatch):
    """Jolpica(경로 → MRData)와 OpenF1(경로 → 목록)을 가짜로. 값이 Exception 이면 그 호출은 실패."""
    jolpi, openf1, calls, cache = {}, {}, [], {}

    def fake_jolpi(path):
        key = path.split(".json")[0] + ("@" + path.split("offset=")[1] if "offset=" in path and not path.endswith("offset=0") else "")
        calls.append("jolpi:" + key)
        resp = jolpi[key]
        if isinstance(resp, Exception):
            raise resp
        return resp

    def fake_get(path, params=None, **kw):
        calls.append("openf1:" + path)
        resp = openf1.get(path, [])
        if isinstance(resp, Exception):
            raise resp
        return resp

    monkeypatch.setattr(results, "_jolpi", fake_jolpi)
    monkeypatch.setattr(results, "_get", fake_get)
    monkeypatch.setattr(results._time, "sleep", lambda s: None)
    monkeypatch.setattr(results, "_res_cache_read", lambda name: cache.get(name))
    monkeypatch.setattr(results, "_res_cache_write", lambda name, data: cache.__setitem__(name, data))
    monkeypatch.setattr(results, "_openf1_meet_cache", {})
    monkeypatch.setattr(results, "_gp_recent", {})

    cache["races_2026.json"] = [{"round": 23, "name": "Abu Dhabi Grand Prix", "circuit": "Yas Marina Circuit",
                                 "country": "UAE", "date": "2026-12-06", "has_sprint": False}]
    jolpi["2026/23/results"] = {"RaceTable": {"Races": [{"Results": [
        _result(1, 3, "max_verstappen", 4, fastest=True), _result(2, 81, "piastri", 5)]}]}}
    jolpi["2026/23/qualifying"] = {"RaceTable": {"Races": [{"QualifyingResults": [
        {"position": "1", "number": "6", "Q1": "1:24.5", "Driver": {"driverId": "hadjar"}, "Constructor": {"name": "T"}}]}]}}
    jolpi["2026/23/pitstops"] = _pit([
        {"driverId": "max_verstappen", "lap": "14", "stop": "1", "duration": "21.464"},
        {"driverId": "max_verstappen", "lap": "34", "stop": "2", "duration": "22.001"},
        {"driverId": "piastri", "lap": "34", "stop": "1", "duration": "21.900"}])
    openf1["meetings"] = [{"meeting_key": 1302, "meeting_name": "Abu Dhabi Grand Prix",
                           "date_start": "2026-12-04T09:30:00+00:00"}]
    openf1["sessions"] = [{"session_key": 11429, "session_name": "Practice 1"},
                          {"session_key": 11436, "session_name": "Race"}]
    openf1["drivers"] = [{"driver_number": 3, "full_name": "Max VERSTAPPEN", "team_name": "Red Bull Racing"}]
    openf1["session_result"] = [{"position": 1, "driver_number": 3, "duration": 86.381, "gap_to_leader": 0,
                                 "number_of_laps": 25}]
    openf1["stints"] = [{"driver_number": 3, "stint_number": 1, "lap_start": 1, "lap_end": 14,
                         "compound": "SOFT", "tyre_age_at_start": 3}]
    openf1["weather"] = [{"air_temperature": 26.1, "track_temperature": 30.1, "rainfall": 0}]
    return jolpi, openf1, calls, cache


# --- 피트스톱 -----------------------------------------------------------------
def test_피트스톱을_드라이버별로_묶는다(api):
    out = results._fetch_pitstops(2026, 23)
    assert out["max_verstappen"] == [{"lap": 14, "duration": "21.464"}, {"lap": 34, "duration": "22.001"}]
    assert out["piastri"] == [{"lap": 34, "duration": "21.900"}]


def test_피트스톱이_100건을_넘으면_다음_쪽도_받는다(api):
    jolpi, _, calls, _ = api
    first = [{"driverId": "a", "lap": str(i), "duration": "22.0"} for i in range(1, 101)]
    jolpi["2026/23/pitstops"] = _pit(first, total=103)
    jolpi["2026/23/pitstops@100"] = _pit([{"driverId": "b", "lap": "50", "duration": "23.0"}] * 3, total=103)
    out = results._fetch_pitstops(2026, 23)
    assert len(out["a"]) == 100 and len(out["b"]) == 3
    assert calls.count("jolpi:2026/23/pitstops@100") == 1


def test_피트스톱이_없는_레이스(api):
    jolpi, _, _, _ = api
    jolpi["2026/23/pitstops"] = _pit([])
    assert results._fetch_pitstops(2026, 23) == {}


# --- 그랑프리 상세 조립 --------------------------------------------------------
def test_상세에_레이스_부가_정보가_붙는다(api):
    d = results._fetch_gp_detail(2026, 23)
    assert d["v"] == results.GP_SCHEMA and "partial" not in d
    assert set(d["sessions"]) == {"race", "qualifying", "fp1"}    # OpenF1 'Race' 는 세션 결과로 안 받는다
    assert d["sessions"]["race"][0]["id"] == "max_verstappen"
    extra = d["race_extra"]
    assert len(extra["pit"]["max_verstappen"]) == 2
    assert extra["stints"] == {"3": [{"compound": "SOFT", "from": 1, "to": 14, "age": 3}]}
    assert extra["weather"] == {"air": 26.1, "track": 30.1, "rain": False}
    assert results._gp_cacheable(d)


def test_부가_정보를_못_받으면_영구_캐시하지_않는다(api):
    jolpi, openf1, _, _ = api
    openf1["stints"] = RuntimeError("429 rate-limited")
    d = results._fetch_gp_detail(2026, 23)
    assert d["partial"] is True and d["race_extra"]["stints"] == {}
    assert d["race_extra"]["pit"]                                # 받은 것은 그대로 준다
    assert d["sessions"]["fp1"]                                  # 프랙티스 결과도 살아 있다
    assert results._gp_complete(d) and not results._gp_cacheable(d)

    openf1["stints"] = []
    jolpi["2026/23/pitstops"] = results.JolpicaBusy("429")
    d = results._fetch_gp_detail(2026, 23)
    assert d["partial"] is True and d["race_extra"]["pit"] == {}


def test_스틴트가_원래_없는_것은_실패가_아니다(api):
    """OpenF1 은 0건이면 빈 목록 → 데이터가 없는 레이스로 보고 캐시한다."""
    _, openf1, _, _ = api
    openf1["stints"] = []
    openf1["weather"] = []
    d = results._fetch_gp_detail(2026, 23)
    assert "partial" not in d and d["race_extra"]["stints"] == {} and d["race_extra"]["weather"] is None
    assert results._gp_cacheable(d)


def test_OpenF1_이전_시즌은_피트스톱만(api):
    jolpi, _, calls, cache = api
    cache["races_2022.json"] = [{"round": 1, "name": "Bahrain Grand Prix", "circuit": "Bahrain",
                                 "date": "2022-03-20", "has_sprint": False}]
    for kind in ("results", "qualifying", "pitstops"):
        jolpi[f"2022/1/{kind}"] = jolpi[f"2026/23/{kind}"]
    d = results._fetch_gp_detail(2022, 1)
    assert d["race_extra"]["pit"] and d["race_extra"]["stints"] == {}
    assert not [c for c in calls if c.startswith("openf1:")]
    assert results._gp_cacheable(d)


def test_레이스_전에는_부가_정보를_묻지_않는다(api):
    jolpi, _, calls, _ = api
    jolpi["2026/23/results"] = {"RaceTable": {"Races": []}}
    d = results._fetch_gp_detail(2026, 23)
    assert "race" not in d["sessions"] and d["race_extra"] == {"pit": {}, "stints": {}, "weather": None}
    assert "jolpi:2026/23/pitstops" not in calls and "openf1:stints" not in calls


# --- 캐시 판정과 API -----------------------------------------------------------
def test_예전_구조의_캐시는_다시_받는다(app_client, api):
    client, _ = app_client
    _, _, calls, cache = api
    old = {"year": 2026, "round": 23, "name": "Abu Dhabi Grand Prix",
           "sessions": {"race": [{"pos": "1"}], "fp1": [{"pos": 1}]}}      # v 없음(예전 구조)
    cache["gp_2026_23.json"] = old
    assert results._gp_complete(old) and not results._gp_cacheable(old)

    body = client.get("/api/results/2026/23").json()
    assert body["v"] == results.GP_SCHEMA and body["race_extra"]["pit"]
    assert cache["gp_2026_23.json"]["v"] == results.GP_SCHEMA          # 새 구조로 덮어썼다

    calls.clear()
    client.get("/api/results/2026/23")
    assert calls == []                                                  # 이제는 캐시에서


def test_다시_받기에_실패하면_예전_캐시를_준다(app_client, api):
    client, _ = app_client
    jolpi, _, _, cache = api
    old = {"year": 2026, "round": 23, "name": "Abu Dhabi Grand Prix",
           "sessions": {"race": [{"pos": "1"}], "fp1": [{"pos": 1}]}}
    cache["gp_2026_23.json"] = old
    jolpi["2026/23/results"] = results.JolpicaBusy("429")
    assert client.get("/api/results/2026/23").json() == old
    assert cache["gp_2026_23.json"] == old


def test_덜_받은_상세는_잠깐만_기억한다(app_client, api, monkeypatch):
    """영구 캐시는 안 하지만, 열 때마다 외부 API 를 다시 두드리지도 않는다."""
    client, _ = app_client
    _, openf1, calls, cache = api
    openf1["stints"] = RuntimeError("429 rate-limited")
    assert client.get("/api/results/2026/23").json()["partial"] is True
    assert "gp_2026_23.json" not in cache

    calls.clear()
    client.get("/api/results/2026/23")
    assert calls == []                                                  # GP_RETRY_SEC 안 → 그대로

    openf1["stints"] = []                                               # 시간이 지나고 제한도 풀렸다
    monkeypatch.setattr(results, "GP_RETRY_SEC", 0)
    body = client.get("/api/results/2026/23").json()
    assert "partial" not in body and cache["gp_2026_23.json"]["v"] == results.GP_SCHEMA


@pytest.mark.parametrize("path", [
    "/api/results/2021", "/api/results/2099", "/api/results/-1",
    "/api/results/2026/0", "/api/results/2026/31", "/api/results/2021/1", "/api/results/2099/1",
])
def test_범위_밖의_연도와_라운드는_외부_호출_없이_404(app_client, api, path):
    client, _ = app_client
    _, _, calls, _ = api
    r = client.get(path)
    assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert calls == []


def test_GP_결과에_그_시즌의_드라이버_사진이_실린다(app_client, api):
    """2024년 캐시된 그랑프리라도 DB 의 2024년 유니폼 사진·은퇴 드라이버 사진이 동적으로 붙는다."""
    import db

    client, _ = app_client
    _, _, _, cache = api
    ham_2024 = "https://media.formula1.com/image/upload/c_fill,w_440,h_440,g_north/q_auto/v1740000000/common/f1/2024/mercedes/lewham01/2024mercedeslewham01right.webp"
    ric_2024 = "https://media.formula1.com/image/upload/c_fill,w_440,h_440,g_north/q_auto/v1740000000/common/f1/2024/rb/danric01/2024rbdanric01right.webp"
    with db.get_conn() as conn:
        conn.executemany(
            "INSERT INTO driver_photos (driver_id, season, image_url, updated_at) VALUES (?, ?, ?, ?)",
            [("hamilton", 2024, ham_2024, "2026-12-28T00:00:00+00:00"),
             ("ricciardo", 2024, ric_2024, "2026-12-28T00:00:00+00:00")],
        )
    cached_2024 = {
        "v": results.GP_SCHEMA, "year": 2024, "round": 12,
        "name": "British Grand Prix", "circuit": "Silverstone", "date": "2024-07-07",
        "sessions": {
            "race": [{"pos": "1", "id": "hamilton"}, {"pos": "2", "id": "ricciardo"}],
            "fp1": [{"pos": 1}],
        },
        "race_extra": {"pit": {}, "stints": {}, "weather": None},
    }
    cache["gp_2024_12.json"] = cached_2024

    body = client.get("/api/results/2024/12").json()
    assert body["driver_photos"]["hamilton"] == ham_2024
    assert body["driver_photos"]["ricciardo"] == ric_2024
    # 캐시 원본 딕셔너리에는 driver_photos 를 섞어 쓰지 않는다
    assert "driver_photos" not in cache["gp_2024_12.json"]
