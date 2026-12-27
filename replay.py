"""다시보기: 녹화 파일 보관과 조회 API.

레이스가 끝나면 라이브 엔진(live.py)이 OpenF1 과거 데이터로 녹화 파일을 만들어
recordings/ 에 둔다. 이 모듈은 그 파일들을 다룬다:
  - 최근 것만 남기고 정리한다(prune_recordings).
  - 엔진이 유휴 중에 틀어 줄 녹화를 고른다(latest_recording).
  - 화면이 목록을 받고(/api/recordings) 하나를 통째로 내려받는다(/api/replay).

live.py 와 server.py 가 이 모듈을 쓰고, 이 모듈은 둘 다 모른다.
"""
import os
import json

from fastapi import APIRouter
from fastapi.responses import FileResponse

from log_config import get_logger
from schemas import RecordingMeta

log = get_logger(__name__)
router = APIRouter()

REC_DIR = "recordings"          # 녹화 저장 폴더
KEEP_RECORDINGS = 3             # 보관할 최근 녹화 개수
DEFAULT_STEP_SEC = 3.0          # 녹화에 step 이 없을 때의 프레임 간격(라이브 방송 주기와 같다)

os.makedirs(REC_DIR, exist_ok=True)

# 최후의 폴백: 바레인 2024 리플레이
# 엔진(live.live_engine)은 파싱된 dict 가 필요해서 메모리에 올려두고,
# /api/replay 는 파싱 없이 원본 파일을 그대로 흘려보내려고 경로도 같이 들고 있는다.
FALLBACK_FILE = "live_replay.json"
try:
    with open(FALLBACK_FILE, "r", encoding="utf-8") as f:
        FALLBACK = json.load(f)
except FileNotFoundError:
    FALLBACK = None


# 녹화 파일은 한 개가 20MB쯤 된다. 목록을 보여주려고 매번 통째로 파싱하면
# 파일당 1.5~2.5초가 걸리고, 그동안 이벤트 루프가 멈춰 라이브 보드 방송까지 끊긴다.
# 그래서 요약 정보(key/session/frames/duration)만 담은 수백 바이트짜리 사이드카를
# 녹화 옆에 두고, 목록은 그것만 읽는다.
META_SUFFIX = ".meta.json"


def _meta_path(rec_path):
    return rec_path[:-len(".json")] + META_SUFFIX


def _recording_files():
    files = [os.path.join(REC_DIR, f) for f in os.listdir(REC_DIR)
             if f.endswith(".json") and not f.endswith(META_SUFFIX)]   # 사이드카는 녹화가 아니다
    files.sort(key=os.path.getmtime, reverse=True)   # 최신순
    return files


def build_meta(rec_path):
    """녹화를 한 번 파싱해 요약을 뽑고 사이드카로 저장한다. 실패하면 None."""
    try:
        with open(rec_path, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception as e:
        log.warning("녹화 메타 생성 실패 (%s): %s", rec_path, e)
        return None
    frames = d.get("frames", [])
    meta = {
        "key": d.get("session_key"),
        "session": d.get("session", ""),
        "frames": len(frames),
        "duration": max(0, len(frames) - 1) * d.get("step", DEFAULT_STEP_SEC),
    }
    try:
        with open(_meta_path(rec_path), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
    except OSError as e:
        log.warning("녹화 메타 저장 실패 (%s): %s", rec_path, e)    # 저장만 실패해도 값은 쓴다
    return meta


def _read_meta(rec_path):
    """녹화 요약. 사이드카가 있으면 그것만 읽고(수백 바이트),
    없으면 이번 한 번만 원본을 파싱해 사이드카를 만들어 둔다."""
    try:
        with open(_meta_path(rec_path), "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return build_meta(rec_path)


def warm_recording_meta():
    """사이드카가 없는 기존 녹화들을 미리 만들어 둔다(첫 방문자가 비용을 물지 않게)."""
    try:
        targets = [p for p in _recording_files() if not os.path.exists(_meta_path(p))]
    except OSError:
        return
    for p in targets:
        build_meta(p)
    if targets:
        log.info("녹화 메타 사이드카 %d건 생성", len(targets))


def prune_recordings():
    """최근 KEEP_RECORDINGS 개만 남기고 오래된 녹화를 지운다."""
    for old in _recording_files()[KEEP_RECORDINGS:]:
        try:
            os.remove(old)
            log.info("오래된 녹화 삭제: %s", old)
        except OSError:
            pass
        try:
            os.remove(_meta_path(old))        # 사이드카도 같이 정리
        except OSError:
            pass


def latest_recording():
    """재생할 수 있는 가장 최근 녹화(파싱된 dict). 없으면 None.

    후보는 반드시 _recording_files() 로 고른다. 예전에는 여기서 '.json' 으로만 걸러서
    요약 사이드카(.meta.json)까지 후보에 들어갔고, 사이드카는 녹화보다 나중에 만들어져
    mtime 이 더 최신이라 항상 그쪽이 뽑혔다. 사이드카에는 drivers/frames 가 없어서
    엔진이 KeyError 로 죽었다.

    깨졌거나 프레임이 없는 파일은 건너뛰고 그다음으로 최근 것을 본다.
    """
    try:
        files = _recording_files()
    except OSError:
        return None
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            log.warning("녹화 로드 실패, 다음 후보로 (%s): %s", path, e)
            continue
        if isinstance(data, dict) and isinstance(data.get("frames"), list) and data["frames"]:
            return data
        log.warning("재생할 프레임이 없는 녹화, 다음 후보로 (%s)", path)
    return None


# async 가 아닌 이유: 파일 I/O 는 동기(블로킹)라서 async 로 두면 이벤트 루프를 잡아먹고
# 라이브 타이밍 방송이 함께 끊긴다. def 로 두면 FastAPI 가 스레드풀에서 실행한다.
@router.get("/api/recordings", response_model=list[RecordingMeta])
def list_recordings():
    """저장된 녹화 목록(최신순, 최대 KEEP_RECORDINGS개). 드롭다운 채우기용."""
    out = []
    for p in _recording_files()[:KEEP_RECORDINGS]:
        meta = _read_meta(p)
        if meta:
            out.append(meta)
    return out


@router.get("/api/replay")
def get_replay(key: str = None):
    """다시보기 소스 전체를 반환. key 없거나 'test' → 바레인 폴백,
    key=세션키 → 해당 녹화. 프런트가 통째로 받아 로컬에서 재생/스크럽.

    파일을 파싱하지 않고 FileResponse 로 그대로 흘려보낸다. 예전에는 20MB JSON을
    파싱해서 다시 JSON으로 직렬화해 돌려줬는데, 어차피 내용을 건드리지 않으므로
    낭비였다(요청당 수 초 + 수십 MB 메모리).
    """
    if key and key != "test":
        for p in _recording_files():
            meta = _read_meta(p)
            if meta and str(meta.get("key")) == str(key):
                return FileResponse(p, media_type="application/json")
    if os.path.exists(FALLBACK_FILE):
        return FileResponse(FALLBACK_FILE, media_type="application/json")
    return FALLBACK or {"session": "", "step": 0.5, "drivers": {}, "frames": []}
