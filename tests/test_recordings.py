"""녹화 목록·다시보기 API 테스트.

핵심은 "20MB짜리 녹화를 다시 파싱하지 않는가"다. 그래서 몇몇 테스트는
사이드카를 만든 뒤 원본을 일부러 깨뜨려 놓고, 그래도 응답이 나오는지 본다.
원본을 읽었다면 깨진 파일 때문에 실패할 테니까.
"""
import io
import json
import os

import pytest
from fastapi.testclient import TestClient

import replay
import server


def _write_recording(rec_dir, key, name, frames=3, step=1.0):
    path = os.path.join(rec_dir, f"{key}_{name}.json")
    with io.open(path, "w", encoding="utf-8") as f:
        json.dump({
            "session": name, "session_key": key, "step": step,
            "drivers": {"1": {"acronym": "NOR"}},
            "frames": [{"t": i} for i in range(frames)],
        }, f, ensure_ascii=False)
    return path


@pytest.fixture
def rec_dir(tmp_path, monkeypatch):
    """격리된 녹화 폴더를 replay.REC_DIR 로 물린다."""
    d = tmp_path / "recordings"
    d.mkdir()
    monkeypatch.setattr(replay, "REC_DIR", str(d))
    return str(d)


@pytest.fixture
def client():
    return TestClient(server.app)


def test_목록이_사이드카를_만든다(rec_dir, client):
    path = _write_recording(rec_dir, 11307, "Spain_Race", frames=5, step=2.0)
    assert not os.path.exists(replay._meta_path(path))

    r = client.get("/api/recordings")
    assert r.status_code == 200
    assert r.json() == [{"key": 11307, "session": "Spain_Race", "frames": 5, "duration": 8.0}]
    assert os.path.exists(replay._meta_path(path))     # 다음부터 읽을 사이드카


def test_두번째_호출은_원본을_읽지_않는다(rec_dir, client):
    """사이드카 생성 후 원본을 깨뜨려도 목록이 나와야 한다 = 원본을 안 읽는다는 증거."""
    path = _write_recording(rec_dir, 11315, "Austria_Race", frames=4)
    client.get("/api/recordings")                       # 사이드카 생성
    io.open(path, "w", encoding="utf-8").write("{{{ 깨진 JSON")

    r = client.get("/api/recordings")
    assert r.json() == [{"key": 11315, "session": "Austria_Race", "frames": 4, "duration": 3.0}]


def test_사이드카는_녹화목록에_안_섞인다(rec_dir, client):
    _write_recording(rec_dir, 11307, "Spain_Race")
    client.get("/api/recordings")                       # .meta.json 생성됨
    files = replay._recording_files()
    assert len(files) == 1
    assert not any(f.endswith(replay.META_SUFFIX) for f in files)


def test_리플레이는_원본을_그대로_돌려준다(rec_dir, client):
    path = _write_recording(rec_dir, 11326, "Britain_Race", frames=7)
    original = io.open(path, encoding="utf-8").read()

    r = client.get("/api/replay", params={"key": "11326"})
    assert r.status_code == 200
    assert r.text == original                           # 파싱·재직렬화 없이 그대로
    assert r.json()["session_key"] == 11326
    assert len(r.json()["frames"]) == 7


def test_모르는_key는_폴백(rec_dir, client, monkeypatch):
    _write_recording(rec_dir, 11307, "Spain_Race")
    monkeypatch.setattr(replay, "FALLBACK_FILE", "없는파일.json")
    monkeypatch.setattr(replay, "FALLBACK", {"session": "폴백", "step": 0.5, "drivers": {}, "frames": []})

    r = client.get("/api/replay", params={"key": "99999"})
    assert r.status_code == 200
    assert r.json()["session"] == "폴백"


def test_prune가_사이드카도_지운다(rec_dir, client, monkeypatch):
    monkeypatch.setattr(replay, "KEEP_RECORDINGS", 2)
    paths = [_write_recording(rec_dir, k, f"R{k}") for k in (1, 2, 3)]
    for i, p in enumerate(paths):                        # mtime 을 벌려 최신순을 확정
        os.utime(p, (1_700_000_000 + i * 100,) * 2)
    client.get("/api/recordings")                        # 사이드카 생성
    for p in paths:
        replay.build_meta(p)

    replay.prune_recordings()

    assert not os.path.exists(paths[0])                   # 가장 오래된 것
    assert not os.path.exists(replay._meta_path(paths[0]))
    assert os.path.exists(paths[2]) and os.path.exists(replay._meta_path(paths[2]))


def test_latest_recording은_더_최신인_사이드카를_고르지_않는다(rec_dir):
    """회귀: 사이드카는 녹화보다 나중에 만들어져 mtime 이 더 최신이다.
    '.json' 으로만 거르면 사이드카가 뽑혀 엔진이 KeyError('drivers') 로 죽었다."""
    path = _write_recording(rec_dir, 11326, "Britain_Race", frames=4)
    os.utime(path, (1_700_000_000,) * 2)                 # 녹화는 옛날
    replay.build_meta(path)                             # 사이드카는 방금(더 최신)
    assert os.path.getmtime(replay._meta_path(path)) > os.path.getmtime(path)

    rec = replay.latest_recording()
    assert rec["session_key"] == 11326
    assert rec["drivers"] == {"1": {"acronym": "NOR"}}   # 사이드카에는 없는 필드
    assert len(rec["frames"]) == 4


def test_latest_recording은_깨진_최신_파일을_건너뛴다(rec_dir):
    good = _write_recording(rec_dir, 11307, "Good_Race", frames=2)
    os.utime(good, (1_700_000_000,) * 2)
    bad = os.path.join(rec_dir, "99999_Bad_Race.json")   # 더 최신이지만 깨짐
    io.open(bad, "w", encoding="utf-8").write("깨진 파일")
    empty = _write_recording(rec_dir, 88888, "Empty_Race", frames=0)   # 최신이지만 프레임 없음
    assert os.path.getmtime(empty) > os.path.getmtime(good)

    assert replay.latest_recording()["session_key"] == 11307


def test_latest_recording은_녹화가_없으면_None(rec_dir):
    assert replay.latest_recording() is None


def test_깨진_녹화는_목록에서_조용히_빠진다(rec_dir, client):
    _write_recording(rec_dir, 11307, "Good_Race", frames=2)
    bad = os.path.join(rec_dir, "99999_Bad_Race.json")
    io.open(bad, "w", encoding="utf-8").write("깨진 파일")

    r = client.get("/api/recordings")
    assert r.status_code == 200
    assert [m["key"] for m in r.json()] == [11307]
