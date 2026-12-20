"""라이브 타이밍 엔진 테스트.

이 프로젝트의 간판 기능인데 그동안 테스트가 하나도 없었다. 포맷 헬퍼(_fmt_gap 등)는
test_helpers.py 가 덮고 있으므로, 여기서는 그 위의 조립 로직을 본다.

  - _build_live_board: OpenF1 표본 여러 종류를 하나의 보드로 합치는 부분.
    특히 "표본이 빠진 드라이버는 직전 값을 유지한다" 같은 규칙은 실제 중계에서
    화면이 깜빡이지 않게 하는 핵심인데, 눈으로 확인하기 어려워 테스트가 필요하다.
  - ws_f1: 접속 즉시 현재 상태를 밀어주는지, 접속자 목록에서 제대로 빠지는지.
  - _feed_watcher: 세션 시간창에 맞춰 공식 피드 수신기를 켜고 끄는지.

엔진은 live.py, 녹화 파일은 replay.py 에 있다(예전에는 전부 server.py 였다).

OpenF1 호출(_get)은 전부 가짜로 바꿔서 네트워크 없이 돈다.
"""
import asyncio
import json
import os
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import live
import replay
import server


@pytest.fixture(autouse=True)
def 엔진_상태_초기화():
    """모듈 전역 캐시를 테스트마다 비운다 (안 그러면 앞 테스트 값이 새어든다)."""
    live._prev_cars.clear()
    live._laps_cache["t"] = 0.0
    live._laps_cache["colors"] = {}
    saved = dict(live.STATE)
    live.CLIENTS.clear()
    yield
    live.STATE.clear()
    live.STATE.update(saved)
    live.CLIENTS.clear()
    live._prev_cars.clear()


def fake_get(samples):
    """path -> 표본 리스트 로 응답하는 가짜 _get."""
    def _inner(path, params=None, date_after=None, date_before=None, extra=""):
        return samples.get(path, [])
    return _inner


DRIVERS = {"1": {"acronym": "NOR"}, "16": {"acronym": "LEC"}}


def test_보드_조립_기본(monkeypatch):
    monkeypatch.setattr(live, "_get", fake_get({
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
    cars, fresh = live._build_live_board(9999, DRIVERS)

    assert fresh is True
    assert [c["num"] for c in cars] == [1, 16]          # 순위순 정렬
    assert cars[0]["speed"] == 300 and cars[0]["gear"] == 7
    assert cars[0]["gap"] == "LEADER"                    # gap_to_leader 0 → LEADER
    assert cars[1]["gap"] == "+1.234"
    assert (cars[0]["x"], cars[0]["y"]) == (100, 200)


def test_표본이_없으면_fresh_False(monkeypatch):
    monkeypatch.setattr(live, "_get", fake_get({}))
    cars, fresh = live._build_live_board(9999, DRIVERS)
    assert fresh is False
    assert len(cars) == 2                                # 보드는 그려지되(빈 값), 라이브는 아님


def test_순위_없는_차는_뒤로_정렬(monkeypatch):
    monkeypatch.setattr(live, "_get", fake_get({
        "car_data": [{"driver_number": 16, "speed": 280, "rpm": 1, "n_gear": 6, "date": "d"}],
        "position": [{"driver_number": 16, "position": 5, "date": "d"}],
    }))
    cars, _ = live._build_live_board(9999, DRIVERS)
    assert cars[0]["num"] == 16                          # 순위 있는 차가 앞
    assert cars[1]["num"] == 1 and cars[1]["pos"] is None


def test_표본_빠진_드라이버는_직전값_유지(monkeypatch):
    """중계 표본은 자주 비는데, 그때마다 0으로 떨어지면 화면이 깜빡인다."""
    monkeypatch.setattr(live, "_get", fake_get({
        "car_data": [{"driver_number": 1, "speed": 305, "rpm": 11500, "n_gear": 8, "date": "d"}],
        "position": [{"driver_number": 1, "position": 1, "date": "d"}],
        "intervals": [{"driver_number": 1, "gap_to_leader": 0, "interval": 0, "date": "d"}],
    }))
    live._build_live_board(9999, {"1": {}})

    monkeypatch.setattr(live, "_get", fake_get({}))    # 다음 사이클엔 표본 없음
    cars, fresh = live._build_live_board(9999, {"1": {}})

    assert fresh is False
    assert cars[0]["speed"] == 305                        # 0 으로 떨어지지 않는다
    assert cars[0]["gear"] == 8
    assert cars[0]["gap"] == "LEADER"
    assert cars[0]["pos"] == 1


def test_좌표_0_0은_무시하고_직전값_유지(monkeypatch):
    """(0,0)은 '수신 없음' 표본이라 그대로 쓰면 차가 트랙 밖으로 순간이동한다."""
    monkeypatch.setattr(live, "_get", fake_get({
        "car_data": [{"driver_number": 1, "speed": 300, "rpm": 1, "n_gear": 7, "date": "d"}],
        "location": [{"driver_number": 1, "x": 111, "y": 222, "date": "d"}],
    }))
    live._build_live_board(9999, {"1": {}})

    monkeypatch.setattr(live, "_get", fake_get({
        "car_data": [{"driver_number": 1, "speed": 300, "rpm": 1, "n_gear": 7, "date": "d"}],
        "location": [{"driver_number": 1, "x": 0, "y": 0, "date": "d"}],
    }))
    cars, _ = live._build_live_board(9999, {"1": {}})
    assert (cars[0]["x"], cars[0]["y"]) == (111, 222)


def test_laps_조회가_터져도_보드는_나온다(monkeypatch):
    """섹터색은 부가 정보라, 실패해도 보드 전체가 죽으면 안 된다."""
    def flaky(path, params=None, date_after=None, date_before=None, extra=""):
        if path == "laps":
            raise RuntimeError("429 rate-limited")
        if path == "car_data":
            return [{"driver_number": 1, "speed": 250, "rpm": 1, "n_gear": 5, "date": "d"}]
        return []
    monkeypatch.setattr(live, "_get", flaky)

    cars, fresh = live._build_live_board(9999, {"1": {}})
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
    monkeypatch.setattr(replay, "REC_DIR", str(rec_dir))
    replay.build_meta(str(rec))                          # 사이드카는 방금(더 최신)

    monkeypatch.setattr(live, "FEED", None)             # 공식 피드 없음
    monkeypatch.setattr(live, "_fetch_latest_session", lambda: None)   # 라이브 세션 없음
    monkeypatch.setattr(replay, "FALLBACK", None)
    live.STATE.update({"mode": "replay", "session": "", "drivers": {}, "cars": []})

    sent = []

    async def fake_broadcast(msg):
        sent.append(msg)
        if msg["type"] == "frame":
            raise _Stop                                   # 첫 프레임까지 왔으면 충분

    monkeypatch.setattr(live, "_broadcast", fake_broadcast)

    with pytest.raises(_Stop):
        asyncio.run(live.live_engine())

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

    monkeypatch.setattr(live, "live_engine", flaky_engine)
    monkeypatch.setattr(live, "ENGINE_RESTART_SEC", 0)

    with pytest.raises(asyncio.CancelledError):           # 취소는 삼키지 않고 전파
        asyncio.run(live._engine_supervisor())
    assert len(calls) == 2                                # 죽은 뒤 한 번 더 띄웠다


# --- 웹소켓 ------------------------------------------------------------------
def test_접속하면_현재_상태를_즉시_받는다():
    live.STATE.update({"mode": "live", "session": "Spain · Race",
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
    live.STATE.update({"mode": "replay", "session": "리플레이", "drivers": {}, "cars": []})
    with TestClient(server.app).websocket_connect("/ws/f1") as ws:
        meta = ws.receive_json()
        assert meta["type"] == "meta"
        assert meta["live"] is False


def test_접속자_목록에_등록되고_끊으면_빠진다():
    live.STATE.update({"mode": "replay", "session": "", "drivers": {}, "cars": []})
    assert len(live.CLIENTS) == 0
    with TestClient(server.app).websocket_connect("/ws/f1") as ws:
        ws.receive_json()
        assert len(live.CLIENTS) == 1
    assert len(live.CLIENTS) == 0


# --- 피드 워처 ---------------------------------------------------------------
SESSIONS = [
    {"session_key": 1, "start": "2026-03-08T04:00:00+00:00", "end": "2026-03-08T06:00:00+00:00"},
    {"session_key": 2, "start": "2026-03-15T07:00:00+00:00", "end": "2026-03-15T09:00:00+00:00"},
]


class _FakeFeed:
    """ensure_started / ensure_stopped 가 불린 순서를 적어 두는 가짜 수신기."""

    def __init__(self):
        self.calls = []

    def ensure_started(self, win):
        self.calls.append(("start", win["session_key"]))

    def ensure_stopped(self):
        self.calls.append(("stop", None))


def _run_watcher(monkeypatch, get_schedule, now, loops=1, between=lambda: None):
    """피드 워처를 loops 바퀴만 돌린다. 바퀴 사이(대기 자리)에 between 을 부른다."""
    feed = _FakeFeed()
    monkeypatch.setattr(live, "FEED", feed)
    monkeypatch.setattr(live, "_utcnow", lambda: now)
    waits = []

    async def fake_sleep(sec):
        waits.append(sec)
        if len(waits) >= loops:
            raise _Stop
        between()

    monkeypatch.setattr(live.asyncio, "sleep", fake_sleep)
    with pytest.raises(_Stop):
        asyncio.run(live._feed_watcher(get_schedule))
    return feed.calls


def test_세션_시작_5분_전부터_수신기를_켠다(monkeypatch):
    now = datetime(2026, 3, 8, 3, 56, tzinfo=timezone.utc)          # 시작 4분 전
    assert _run_watcher(monkeypatch, lambda: SESSIONS, now) == [("start", 1)]


def test_세션이_끝나고_30분까지는_켜_둔다(monkeypatch):
    now = datetime(2026, 3, 8, 6, 29, tzinfo=timezone.utc)          # 종료 29분 뒤(연장·지연 흡수)
    assert _run_watcher(monkeypatch, lambda: SESSIONS, now) == [("start", 1)]


def test_세션_시간창_밖이면_수신기를_끈다(monkeypatch):
    now = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)         # 두 세션 사이
    assert _run_watcher(monkeypatch, lambda: SESSIONS, now) == [("stop", None)]


def test_일정이_새로_바뀌면_다음_바퀴부터_새_일정을_본다(monkeypatch):
    """일정은 6시간마다 통째로 새 목록이 된다. 워처가 처음 받은 목록을 쥐고 있으면
    그 뒤에 생긴 세션을 영영 못 본다 → 매 바퀴 다시 읽어야 한다."""
    now = datetime(2026, 3, 15, 8, 0, tzinfo=timezone.utc)          # 2번 세션 도중
    current = {"schedule": SESSIONS[:1]}                             # 처음엔 1번 세션만 안다

    def refreshed():
        current["schedule"] = SESSIONS                               # 갱신으로 2번 세션이 들어온다

    calls = _run_watcher(monkeypatch, lambda: current["schedule"], now, loops=2, between=refreshed)
    assert calls == [("stop", None), ("start", 2)]


def test_일정을_읽다_터져도_워처는_죽지_않는다(monkeypatch):
    def boom():
        raise RuntimeError("일정 없음")

    now = datetime(2026, 3, 8, 5, 0, tzinfo=timezone.utc)
    assert _run_watcher(monkeypatch, boom, now, loops=2) == []       # 두 바퀴째까지 돌았다


def test_수신기가_없으면_워처는_바로_끝난다(monkeypatch):
    monkeypatch.setattr(live, "FEED", None)                          # FastF1 미설치(CI 환경)
    asyncio.run(live._feed_watcher(lambda: SESSIONS))                # 무한 루프에 들어가지 않는다
