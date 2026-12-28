"""레이스 랩타임 (laps.py) — 페이스 계산, 캐시, 데이터가 없는 레이스."""
import pytest

import laps


def _lap(num, lap, time, out=False):
    return {"driver_number": num, "lap_number": lap, "lap_duration": time, "is_pit_out_lap": out}


RACE = [{"num": "3", "id": "max_verstappen", "code": "VER", "driver": "Max Verstappen", "team": "Red Bull", "pos": "1"},
        {"num": "18", "id": "stroll", "code": "STR", "driver": "Lance Stroll", "team": "Aston Martin", "pos": "R"}]
ROWS = [_lap(3, 1, 99.0), _lap(3, 2, 90.0), _lap(3, 3, 91.0), _lap(3, 4, 93.0), _lap(3, 5, 110.0, out=True),
        _lap(3, 6, 88.0), _lap(3, 7, 130.0), _lap(3, 8, None), _lap(3, 9, 89.0)]
STINTS = {"3": [{"compound": "SOFT", "from": 1, "to": 4, "age": 0}, {"compound": "HARD", "from": 5, "to": 12, "age": 2}]}


def test_출발_피트_세이프티카_랩은_페이스에서_뺀다():
    d = laps._build_laps(ROWS, RACE, STINTS)
    assert d["total"] == 9 and len(d["drivers"]) == 1            # 기록이 없는 스트롤은 빠진다
    v = d["drivers"][0]
    assert v["laps"] == [99.0, 90.0, 91.0, 93.0, 110.0, 88.0, 130.0, None, 89.0]
    assert v["slow"] == [7]
    assert v["pit"] == [4, 5]                                     # 들어간 랩과 나온 랩
    assert v["clean"] == 4 and v["pace"] == 89.5                  # 2·3·6·9랩
    assert v["best"] == {"lap": 6, "time": 88.0}
    assert [(s["compound"], s["to"], s["pace"]) for s in v["stints"]] == [("SOFT", 4, 90.5), ("HARD", 9, 88.5)]


def test_중간에_빠진_랩은_빈칸으로_자리를_지킨다():
    d = laps._build_laps([_lap(3, 1, 99.0), _lap(3, 3, 90.0)], RACE, {})
    assert d["drivers"][0]["laps"] == [99.0, None, 90.0] and d["drivers"][0]["stints"] == []


def test_한_랩만_돈_드라이버():
    d = laps._build_laps([_lap(18, 1, None)], RACE, {})["drivers"][0]
    assert (d["pace"], d["best"], d["clean"]) == (None, None, 0)


@pytest.fixture
def source(app_client, monkeypatch):
    client, _ = app_client
    files, calls = {}, []
    gp = {"v": laps._fetch_gp_detail.__globals__["GP_SCHEMA"], "year": 2026, "round": 5, "name": "GP", "date": "2026-05-01",
          "sessions": {"race": RACE, "fp1": [{}]}, "race_extra": {"stints": STINTS}}
    monkeypatch.setattr(laps, "_res_cache_read", lambda name: files.get(name))
    monkeypatch.setattr(laps, "_res_cache_write", lambda name, data: files.__setitem__(name, data))
    monkeypatch.setattr(laps, "_fetch_gp_detail", lambda y, r: gp)
    monkeypatch.setattr(laps, "_openf1_meeting_key", lambda y, d: 1)
    monkeypatch.setattr(laps, "_openf1_session_keys", lambda mk: {"race": 77})
    monkeypatch.setattr(laps, "_get", lambda path, params: calls.append((path, params)) or ROWS)
    return client, gp, files, calls


def test_한_번_받으면_다시_나가지_않는다(source):
    client, _, files, calls = source
    for _ in range(2):
        body = client.get("/api/results/2026/5/laps").json()
        assert body["drivers"][0]["id"] == "max_verstappen"
    assert calls == [("laps", {"session_key": 77})] and "laps_2026_5.json" in files


def test_덜_받은_그랑프리는_캐시하지_않는다(source):
    client, gp, files, _ = source
    gp["partial"] = True
    assert client.get("/api/results/2026/5/laps").json()["total"] == 9 and files == {}


def test_데이터가_없는_레이스(source, monkeypatch):
    client, gp, files, calls = source
    assert client.get("/api/results/2022/5/laps").json()["drivers"] == []       # OpenF1 이전
    gp["sessions"] = {}
    assert client.get("/api/results/2026/5/laps").json()["drivers"] == []       # 아직 안 치른 레이스
    assert calls == [] and files == {}
    assert client.get("/api/results/2026/99/laps").status_code == 404

    def boom(y, r):
        raise RuntimeError("429 rate-limited")
    monkeypatch.setattr(laps, "_fetch_gp_detail", boom)
    assert client.get("/api/results/2026/5/laps").status_code == 502
