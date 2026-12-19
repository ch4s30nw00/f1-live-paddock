"""라이브 타이밍 엔진 테스트.

이 프로젝트의 간판 기능인데 그동안 테스트가 하나도 없었다. 포맷 헬퍼(_fmt_gap 등)는
test_helpers.py 가 덮고 있으므로, 여기서는 그 위의 조립 로직을 본다.

  - _build_live_board: OpenF1 표본 여러 종류를 하나의 보드로 합치는 부분.
    특히 "표본이 빠진 드라이버는 직전 값을 유지한다" 같은 규칙은 실제 중계에서
    화면이 깜빡이지 않게 하는 핵심인데, 눈으로 확인하기 어려워 테스트가 필요하다.
  - ws_f1: 접속 즉시 현재 상태를 밀어주는지, 접속자 목록에서 제대로 빠지는지.

OpenF1 호출(_get)은 전부 가짜로 바꿔서 네트워크 없이 돈다.
"""
import asyncio
import json
import os

import pytest
from fastapi.testclient import TestClient

import server


@pytest.fixture(autouse=True)
def 엔진_상태_초기화():
    """모듈 전역 캐시를 테스트마다 비운다 (안 그러면 앞 테스트 값이 새어든다)."""
    server._prev_cars.clear()
    server._laps_cache["t"] = 0.0
    server._laps_cache["colors"] = {}
    saved = dict(server.STATE)
    server.CLIENTS.clear()
    yield
    server.STATE.clear()
    server.STATE.update(saved)
    server.CLIENTS.clear()
    server._prev_cars.clear()


def fake_get(samples):
    """path -> 표본 리스트 로 응답하는 가짜 _get."""
    def _inner(path, params=None, date_after=None, date_before=None, extra=""):
        return samples.get(path, [])
    return _inner


DRIVERS = {"1": {"acronym": "NOR"}, "16": {"acronym": "LEC"}}


def test_보드_조립_기본(monkeypatch):
    monkeypatch.setattr(server, "_get", fake_get({
        "car_data": [{"driver_number": 1, "speed": 300, "rpm": 11000, "n_gear": 7, "date": "2026-01-01T00:00:01"},
                     {"driver_number": 16, "speed": 280, "rpm": 10500, "n_gear": 6, "date": "2026-01-01T00:00:01"}],
        "intervals": [{"driver_number": 1, "gap_to_leader": 0, "interval": 0, "date": "2026-01-01T00:00:01"},
                      {"driver_number": 16, "gap_to_leader": 1.234, "interval": 1.234, "date": "2026-01-01T00:00:01"}],
        "position": [{"driver_number": 1, "position": 1, "date": "2026-01-01T00:00:01"},
                     {"driver_number": 16, "position": 2, "date": "2026-01-01T00:00:01"}],
        "location": [{"driver_number": 1, "x": 100, "y": 200, "date": "2026-01-01T00:00:01"},
                     {"driver_number": 16, "x": 300, "y": 400, "date": "2026-01-01T00:00:01"}],
        "laps": [],
    }))
    cars, fresh = server._build_live_board(9999, DRIVERS)

    assert fresh is True
    assert [c["num"] for c in cars] == [1, 16]          # 순위순 정렬
    assert cars[0]["speed"] == 300 and cars[0]["gear"] == 7
    assert cars[0]["gap"] == "LEADER"                    # gap_to_leader 0 → LEADER
    assert cars[1]["gap"] == "+1.234"
    assert (cars[0]["x"], cars[0]["y"]) == (100, 200)


def test_표본이_없으면_fresh_False(monkeypatch):
    monkeypatch.setattr(server, "_get", fake_get({}))
    cars, fresh = server._build_live_board(9999, DRIVERS)
    assert fresh is False
    assert len(cars) == 2                                # 보드는 그려지되(빈 값), 라이브는 아님


def test_순위_없는_차는_뒤로_정렬(monkeypatch):
    monkeypatch.setattr(server, "_get", fake_get({
        "car_data": [{"driver_number": 16, "speed": 280, "rpm": 1, "n_gear": 6, "date": "d"}],
        "position": [{"driver_number": 16, "position": 5, "date": "d"}],
    }))
    cars, _ = server._build_live_board(9999, DRIVERS)
    assert cars[0]["num"] == 16                          # 순위 있는 차가 앞
    assert cars[1]["num"] == 1 and cars[1]["pos"] is None


def test_표본_빠진_드라이버는_직전값_유지(monkeypatch):
    """중계 표본은 자주 비는데, 그때마다 0으로 떨어지면 화면이 깜빡인다."""
    monkeypatch.setattr(server, "_get", fake_get({
        "car_data": [{"driver_number": 1, "speed": 305, "rpm": 11500, "n_gear": 8, "date": "d"}],
        "position": [{"driver_number": 1, "position": 1, "date": "d"}],
        "intervals": [{"driver_number": 1, "gap_to_leader": 0, "interval": 0, "date": "d"}],
    }))
    server._build_live_board(9999, {"1": {}})

    monkeypatch.setattr(server, "_get", fake_get({}))    # 다음 사이클엔 표본 없음
    cars, fresh = server._build_live_board(9999, {"1": {}})

    assert fresh is False
    assert cars[0]["speed"] == 305                        # 0 으로 떨어지지 않는다
    assert cars[0]["gear"] == 8
    assert cars[0]["gap"] == "LEADER"
    assert cars[0]["pos"] == 1


def test_좌표_0_0은_무시하고_직전값_유지(monkeypatch):
    """(0,0)은 '수신 없음' 표본이라 그대로 쓰면 차가 트랙 밖으로 순간이동한다."""
    monkeypatch.setattr(server, "_get", fake_get({
        "car_data": [{"driver_number": 1, "speed": 300, "rpm": 1, "n_gear": 7, "date": "d"}],
        "location": [{"driver_number": 1, "x": 111, "y": 222, "date": "d"}],
    }))
    server._build_live_board(9999, {"1": {}})

    monkeypatch.setattr(server, "_get", fake_get({
        "car_data": [{"driver_number": 1, "speed": 300, "rpm": 1, "n_gear": 7, "date": "d"}],
        "location": [{"driver_number": 1, "x": 0, "y": 0, "date": "d"}],
    }))
    cars, _ = server._build_live_board(9999, {"1": {}})
    assert (cars[0]["x"], cars[0]["y"]) == (111, 222)


def test_laps_조회가_터져도_보드는_나온다(monkeypatch):
    """섹터색은 부가 정보라, 실패해도 보드 전체가 죽으면 안 된다."""
    def flaky(path, params=None, date_after=None, date_before=None, extra=""):
        if path == "laps":
            raise RuntimeError("429 rate-limited")
        if path == "car_data":
            return [{"driver_number": 1, "speed": 250, "rpm": 1, "n_gear": 5, "date": "d"}]
        return []
    monkeypatch.setattr(server, "_get", flaky)

    cars, fresh = server._build_live_board(9999, {"1": {}})
    assert fresh is True
    assert cars[0]["speed"] == 250
    assert cars[0]["s1"] is None                          # 섹터색만 비어 있다


# --- 엔진 루프 ---------------------------------------------------------------
class _Stop(Exception):
    """무한 루프인 엔진을 테스트에서 원하는 지점에 멈추기 위한 신호."""


def test_유휴_엔진은_사이드카가_더_최신이어도_녹화를_재생한다(tmp_path, monkeypatch):
    """회귀: 엔진이 녹화 대신 .meta.json 을 집어 KeyError('drivers') 로 죽던 문제.
    엔진 루프를 실제로 돌려 첫 프레임 방송까지 가는지 본다."""
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir()
    rec = rec_dir / "11326_United_Kingdom_Race.json"
    cars = [{"num": 1, "pos": 1, "speed": 300}]
    rec.write_text(json.dumps({
        "session": "United Kingdom · Race", "session_key": 11326, "step": 0.01,
        "drivers": {"1": {"acronym": "NOR"}},
        "frames": [{"cars": cars}],
    }, ensure_ascii=False), encoding="utf-8")
    os.utime(rec, (1_700_000_000,) * 2)                   # 녹화는 옛날
    monkeypatch.setattr(server, "REC_DIR", str(rec_dir))
    server._build_meta(str(rec))                          # 사이드카는 방금(더 최신)

    monkeypatch.setattr(server, "FEED", None)             # 공식 피드 없음
    monkeypatch.setattr(server, "_fetch_latest_session", lambda: None)   # 라이브 세션 없음
    monkeypatch.setattr(server, "FALLBACK", None)
    server.STATE.update({"mode": "replay", "session": "", "drivers": {}, "cars": []})

    sent = []

    async def fake_broadcast(msg):
        sent.append(msg)
        if msg["type"] == "frame":
            raise _Stop                                   # 첫 프레임까지 왔으면 충분

    monkeypatch.setattr(server, "_broadcast", fake_broadcast)

    with pytest.raises(_Stop):
        asyncio.run(server.live_engine())

    assert [m["type"] for m in sent] == ["meta", "frame"]
    assert sent[0]["session"] == "United Kingdom · Race (다시보기)"
    assert sent[0]["drivers"] == {"1": {"acronym": "NOR"}}
    assert sent[1]["cars"] == cars and sent[1]["live"] is False


def test_엔진이_예외로_죽으면_다시_띄운다(monkeypatch):
    """백그라운드 태스크는 예외 하나로 조용히 끝난다 → 감독 루프가 재시작해야 한다."""
    calls = []

    async def flaky_engine():
        calls.append(1)
        if len(calls) == 1:
            raise KeyError("drivers")                     # 첫 실행은 죽는다
        raise asyncio.CancelledError                      # 두 번째에서 서버 종료 흉내

    monkeypatch.setattr(server, "live_engine", flaky_engine)
    monkeypatch.setattr(server, "ENGINE_RESTART_SEC", 0)

    with pytest.raises(asyncio.CancelledError):           # 취소는 삼키지 않고 전파
        asyncio.run(server._engine_supervisor())
    assert len(calls) == 2                                # 죽은 뒤 한 번 더 띄웠다


# --- 웹소켓 ------------------------------------------------------------------
def test_접속하면_현재_상태를_즉시_받는다():
    server.STATE.update({"mode": "live", "session": "Spain · Race",
                         "drivers": {"1": {"acronym": "NOR"}},
                         "cars": [{"num": 1, "pos": 1, "speed": 300}]})
    with TestClient(server.app).websocket_connect("/ws/f1") as ws:
        meta = ws.receive_json()
        assert meta["type"] == "meta"
        assert meta["session"] == "Spain · Race"
        assert meta["live"] is True
        assert meta["drivers"] == {"1": {"acronym": "NOR"}}

        frame = ws.receive_json()
        assert frame["type"] == "frame"
        assert frame["cars"] == [{"num": 1, "pos": 1, "speed": 300}]


def test_보드가_비어있으면_meta만_보낸다():
    server.STATE.update({"mode": "replay", "session": "리플레이", "drivers": {}, "cars": []})
    with TestClient(server.app).websocket_connect("/ws/f1") as ws:
        meta = ws.receive_json()
        assert meta["type"] == "meta"
        assert meta["live"] is False


def test_접속자_목록에_등록되고_끊으면_빠진다():
    server.STATE.update({"mode": "replay", "session": "", "drivers": {}, "cars": []})
    assert len(server.CLIENTS) == 0
    with TestClient(server.app).websocket_connect("/ws/f1") as ws:
        ws.receive_json()
        assert len(server.CLIENTS) == 1
    assert len(server.CLIENTS) == 0
