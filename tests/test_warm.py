"""첫 로딩 줄이기: 같은 요청 합치기(results.single_flight), 안전한 저장, 미리 받기(warm.py)."""
import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import db
import drivers
import results
import standings
import teams
import warm
from openf1 import OpenF1Busy
from results import JolpicaBusy


def _together(n, work):
    """n 개의 스레드가 한꺼번에 work() 를 부른다 → 결과(또는 예외) 목록."""
    gate = threading.Barrier(n)

    def go(_):
        gate.wait(5)
        try:
            return work()
        except Exception as e:
            return e
    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(go, range(n)))


# --- 같은 요청 합치기 ---------------------------------------------------------
def test_동시에_온_같은_요청은_한_번만_받는다():
    calls = []

    def work():
        calls.append(1)
        time.sleep(0.1)
        return {"v": 1}
    assert _together(8, lambda: results.single_flight("k", work)) == [{"v": 1}] * 8
    assert len(calls) == 1 and results._flights == {}
    results.single_flight("k", work)                     # 끝난 뒤에는 새로 한다(저장본 확인은 work 의 몫)
    assert len(calls) == 2


def test_열쇠가_다르면_서로_기다리지_않는다():
    gate = threading.Barrier(2)                          # 둘이 동시에 돌아야만 지나간다
    with ThreadPoolExecutor(2) as ex:
        assert list(ex.map(lambda k: results.single_flight(k, lambda: gate.wait(5) >= 0), "ab")) == [True, True]


def test_실패도_함께_받고_다음_요청은_다시_해_본다():
    calls = []

    def boom():
        calls.append(1)
        time.sleep(0.1)
        raise JolpicaBusy("limit")
    got = _together(5, lambda: results.single_flight("k", boom))
    assert all(isinstance(e, JolpicaBusy) for e in got) and len(calls) == 1
    assert results.single_flight("k", lambda: "ok") == "ok"


def test_저장본이_없는_자료를_여럿이_열어도_한_번만_받는다(monkeypatch, tmp_path):
    monkeypatch.setattr(results, "RESULTS_DIR", str(tmp_path))
    calls = []

    def fetch():
        calls.append(1)
        time.sleep(0.05)
        return [1, 2]
    assert _together(8, lambda: drivers._cached("x.json", "s", fetch)) == [[1, 2]] * 8
    assert len(calls) == 1
    assert drivers._refresh("x.json", "s", fetch) == [1, 2] and len(calls) == 1     # 차례를 잡았더니 이미 저장돼 있다


def test_그랑프리와_랩타임을_함께_열어도_상세는_한_번만_받는다(app_client, monkeypatch, tmp_path):
    client, _ = app_client
    monkeypatch.setattr(results, "RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(results, "_gp_recent", {})
    calls = []

    def detail(year, rnd):
        calls.append((year, rnd))
        time.sleep(0.1)
        return {"v": results.GP_SCHEMA, "year": year, "round": rnd, "name": "GP", "date": "2026-05-01",
                "sessions": {"race": [{"pos": "1", "num": "3"}], "fp1": [{}]}}
    monkeypatch.setattr(results, "_fetch_gp_detail", detail)
    monkeypatch.setattr("laps._openf1_meeting_key", lambda y, d: None)
    urls = iter(["/api/results/2026/5", "/api/results/2026/5/laps"] * 2)
    lock = threading.Lock()

    def go():
        with lock:
            url = next(urls)
        return client.get(url).status_code
    assert _together(4, go) == [200] * 4
    assert calls == [(2026, 5)] and (tmp_path / "gp_2026_5.json").is_file()


# --- 저장 --------------------------------------------------------------------
def test_저장하는_동안에는_옛_파일이_그대로_보인다(monkeypatch, tmp_path):
    monkeypatch.setattr(results, "RESULTS_DIR", str(tmp_path))
    results._res_cache_write("a.json", {"v": 1})
    seen = []
    dump = json.dump

    def slow(data, f, **kw):
        f.write('{"v": ')                                # 쓰다 만 순간
        f.flush()
        seen.append(results._res_cache_read("a.json"))
        f.seek(0)
        f.truncate()
        dump(data, f, **kw)
    monkeypatch.setattr(results.json, "dump", slow)
    results._res_cache_write("a.json", {"v": 2})
    assert seen == [{"v": 1}] and results._res_cache_read("a.json") == {"v": 2}


def test_저장에_실패하면_옛_파일을_남기고_찌꺼기를_치운다(monkeypatch, tmp_path):
    monkeypatch.setattr(results, "RESULTS_DIR", str(tmp_path))
    results._res_cache_write("a.json", {"v": 1})
    results._res_cache_write("a.json", {"v": object()})   # JSON 으로 못 쓰는 값
    assert results._res_cache_read("a.json") == {"v": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["a.json"]


# --- 시즌 목록 ----------------------------------------------------------------
def test_올해_목록은_한_시간에_한_번만_지난_시즌은_한_번만_받는다(app_client, monkeypatch, tmp_path):
    client, _ = app_client
    monkeypatch.setattr(results, "RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(results, "_calendar_cache", {})
    calls = []
    monkeypatch.setattr(results, "_fetch_year_races", lambda y: calls.append(y) or [{"round": 1, "date": f"{y}-03-01"}])
    now = results._utcnow().year
    for _ in range(3):
        for y in (now, now - 1):
            assert client.get(f"/api/results/{y}").json() == [{"round": 1, "date": f"{y}-03-01"}]
    assert sorted(calls) == [now - 1, now]


# --- 미리 받기 ----------------------------------------------------------------
@pytest.fixture
def steps(monkeypatch):
    """warm.run 이 한 일을 차례로 적는다. 쉬는 시간은 실제로 쉬지 않고 초만 적는다."""
    log = []

    async def sleep(sec):
        log.append(sec)
    monkeypatch.setattr(warm.asyncio, "sleep", sleep)
    monkeypatch.setattr(warm, "jolpica_retry_in", lambda: 40)
    return log


def _call(steps, name, error=None, calls=1):
    def load():
        results._jolpi_calls += calls
        steps.append(name)
        if error and error[0]:
            raise error.pop(0)
    return name, load


def test_받은_것이_있을_때만_쉬어_간다(steps, monkeypatch):
    monkeypatch.setattr(warm, "targets", lambda: [_call(steps, "가", calls=8), _call(steps, "저장돼 있음", calls=0), _call(steps, "나")])
    asyncio.run(warm.run())
    assert steps == ["가", 8 * warm.REST_PER_CALL, "저장돼 있음", "나", warm.REST_PER_CALL]


@pytest.mark.parametrize("busy", [JolpicaBusy("429"), OpenF1Busy("429"), warm.Unfinished("일부만")])
def test_막히거나_덜_받으면_쉬었다가_맨_뒤에서_다시_한다(steps, monkeypatch, busy):
    monkeypatch.setattr(warm, "targets", lambda: [_call(steps, "가", [busy, None]), _call(steps, "나", calls=0)])
    asyncio.run(warm.run())
    assert steps == ["가", 40 + warm.BUSY_REST, "나", "가", warm.REST_PER_CALL]


def test_계속_막히거나_실패해도_나머지는_받고_끝난다(steps, monkeypatch):
    monkeypatch.setattr(warm, "targets", lambda: [
        _call(steps, "막힘", [JolpicaBusy("429")] * warm.TRIES, calls=0),
        _call(steps, "고장", [RuntimeError("down")], calls=0), _call(steps, "나", calls=0)])
    asyncio.run(warm.run())
    assert [s for s in steps if isinstance(s, str)] == ["막힘", "고장", "나", "막힘", "막힘"]

    def broken():
        raise RuntimeError("db")
    monkeypatch.setattr(warm, "targets", broken)
    asyncio.run(warm.run())                              # 순위 동기화 루프를 죽이지 않는다


def test_덜_받은_그랑프리는_받은_것으로_치지_않는다(monkeypatch):
    detail = {"v": results.GP_SCHEMA, "year": 2026, "round": 5, "sessions": {"race": [{}], "fp1": [{}]}}
    monkeypatch.setattr(warm, "load_gp", lambda y, r: detail)
    warm._gp(2026, 5)
    detail["partial"] = True
    with pytest.raises(warm.Unfinished):
        warm._gp(2026, 5)


def test_순위를_동기화할_때마다_부른다(monkeypatch):
    order, naps = [], iter([None, None, asyncio.CancelledError()])

    async def sleep(sec):
        stop = next(naps)
        if stop:
            raise stop

    async def after():
        order.append("미리 받기")
    monkeypatch.setattr(standings.asyncio, "sleep", sleep)
    monkeypatch.setattr(standings, "sync_standings", lambda: order.append("동기화"))
    monkeypatch.setattr(standings, "backfill_recent_driver_photos", lambda: None)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(standings._standings_refresher(after))
    assert order == ["동기화", "미리 받기"] * 2


def test_미리_받은_뒤에는_화면이_외부를_부르지_않는다(app_client, steps, monkeypatch, tmp_path):
    """미리 받는 열쇠와 화면이 찾는 열쇠가 어긋나면 받아 놓고도 다시 받게 된다."""
    client, _ = app_client
    monkeypatch.setattr(results, "RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(results, "_gp_recent", {})
    monkeypatch.setattr(results, "_calendar_cache", {})
    with db.get_conn() as conn:
        for k, v in (("standings_year", 2024), ("standings_round", 2), ("season_rounds", 24)):
            db.meta_set(conn, k, v)
    calls = []
    who = {"Driver": {"driverId": "norris", "givenName": "Lando", "familyName": "Norris", "code": "NOR"},
           "Constructor": {"constructorId": "mclaren", "name": "McLaren"}, "points": "25", "position": "1",
           "positionText": "1", "grid": "1", "number": "4", "status": "Finished"}

    def jolpi(path):
        calls.append(path)
        results._jolpi_calls += 1
        year = path[:4]
        race = {"round": "2", "raceName": "GP", "date": f"{year}-03-09", "time": "15:00:00Z",
                "Circuit": {"circuitName": "C", "Location": {"country": "X"}}}
        if "/results" in path:
            race["Results"] = [who]
        return {"total": "1", "RaceTable": {"Races": [race] if "sprint" not in path else []}}
    monkeypatch.setattr(results, "_jolpi", jolpi)
    monkeypatch.setattr(teams, "_jolpi", jolpi)
    monkeypatch.setattr(results, "_openf1_meeting_key", lambda *a: 1)
    monkeypatch.setattr(results, "_openf1_session_keys", lambda mk: {"race": 7})
    monkeypatch.setattr(results, "_openf1_practice_results", lambda *a: {"fp1": [{"pos": 1}]})
    monkeypatch.setattr(results, "_openf1_race_extra", lambda sk: ({}, None))
    monkeypatch.setattr("laps._openf1_meeting_key", lambda *a: 1)
    monkeypatch.setattr("laps._openf1_session_keys", lambda mk: {"race": 7})
    monkeypatch.setattr("laps._get", lambda path, params: calls.append("laps") or [
        {"driver_number": 4, "lap_number": n, "lap_duration": 90.0} for n in (1, 2)])

    asyncio.run(warm.run())
    assert calls and "laps" in calls and "2022/results.json?limit=100&offset=0" in calls
    calls.clear()
    asyncio.run(warm.run())                              # 두 번째부터는 파일만 읽는다
    for url in ("/api/results/2024/2", "/api/results/2024/2/laps", "/api/recap", "/api/recap?year=2023",
                "/api/recap?year=2022", "/api/standings/progress", "/api/results/2023"):
        r = client.get(url)
        assert r.status_code == 200 and r.json(), url
    assert client.get("/api/standings/progress").json()["drivers"][0]["points"] == [25]
    assert calls == []


def test_순위가_아직_없으면_받을_것도_없다(app_client):
    assert warm.targets() == []
