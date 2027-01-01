"""앱 진입점.

이 파일은 앱을 조립하기만 한다: DB 를 준비하고, 기능별 라우터를 붙이고,
백그라운드 태스크를 띄운다. 기능은 각 모듈에 있다.

  standings.py                시즌 순위 동기화(Jolpica → DB)와 순위 API
  schedule.py                 일정, 시즌 상태(오프시즌·챔피언), 캘린더 API
  live.py                     라이브 타이밍 엔진과 웹소켓
  replay.py                   녹화 파일 보관과 다시보기 API
  results.py                  경기 결과
  drivers.py · teams.py       드라이버·팀 상세
  progress.py                 포인트 추이
  community.py · news.py      로그인·게시판·예측 게임 / 뉴스·영상
  middleware.py               모든 응답에 붙는 캐시·보안 머리말

공용 저수준 유틸은 openf1.py · db.py 에 있어서 어느 모듈도 server 를 역참조하지 않는다.
"""
import os
import sys
import asyncio
import hashlib
from contextlib import asynccontextmanager
from html import escape

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.staticfiles import NotModifiedResponse

from db import get_conn, stored_season
from log_config import configure_logging, get_logger
from middleware import ResponseHeaders
from migrations import run_migrations
from openf1 import _utcnow

# Windows 콘솔(cp949)이 못 찍는 문자가 로그에 섞여도 태스크가 죽지 않게 한다
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

configure_logging()
log = get_logger("server")
STARTED_AT = _utcnow()

# 기능 모듈. 불러오면서 로그를 찍는 것이 있어(공식 피드 로드, 일정 로드) 위의 stdout 설정 뒤에 둔다.
import live
import replay
import schedule
import standings
import warm
from news import router as news_router
from community import router as community_router, site_url
from results import router as results_router
from drivers import router as drivers_router
from teams import router as teams_router
from progress import router as progress_router
from scenario import router as scenario_router
from recap import router as recap_router
from laps import router as laps_router


def _as_tasks(val):
    if val is None:
        return []
    return list(val) if isinstance(val, (list, tuple)) else [val]


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """백그라운드 태스크를 띄우고 종료 시 정리한다. 각 모듈이 자기 루프를 알고, 여기서는 시작만 시킨다."""
    tasks = [
        *_as_tasks(standings.start(after_sync=warm.run)),   # 15분마다 순위 재동기화 → 새 라운드 자료 미리 받기
        *_as_tasks(warm.start()),                   # 서버가 뜬 직후 한 번 미리 받기
        *_as_tasks(schedule.start()),               # 6시간마다 일정 갱신
        # 피드 워처가 일정을 봐야 한다. SCHEDULE 은 갱신 때마다 새 목록으로 바뀌므로
        # 값이 아니라 읽는 방법을 넘긴다.
        *_as_tasks(live.start(lambda: schedule.SCHEDULE)),  # 라이브 엔진 + 공식 피드 워처
        # 사이드카가 없는 기존 녹화의 요약을 백그라운드에서 미리 만든다.
        # (스레드로 넘겨서 서버 기동과 라이브 방송을 막지 않는다)
        asyncio.create_task(asyncio.to_thread(replay.warm_recording_meta)),
    ]
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()


# API 문서(/docs·/redoc·/openapi.json)는 기본 비공개. 로컬 개발에서 필요할 때만 ENABLE_DOCS=1 로 연다.
_ENABLE_DOCS = os.environ.get("ENABLE_DOCS", "").strip().lower() in ("1", "true", "yes")
app = FastAPI(
    lifespan=_lifespan,
    docs_url="/docs" if _ENABLE_DOCS else None,
    redoc_url="/redoc" if _ENABLE_DOCS else None,
    openapi_url="/openapi.json" if _ENABLE_DOCS else None,
)

# 모든 응답에 캐시·보안 머리말을 붙인다 (middleware.py)
app.add_middleware(ResponseHeaders)

# 드라이버 사진(.webp) 등 정적 파일 서빙
STATIC = StaticFiles(directory="static")
app.mount("/static", STATIC, name="static")


# 데이터베이스 초기화: 스키마 마이그레이션 + 참조 데이터 적재 + 첫 순위 동기화
def init_db():
    with get_conn() as conn:
        run_migrations(conn)          # 사용자 데이터가 든 표는 버전 순서대로 이관한다
        year = stored_season(conn)[0] or _utcnow().year
        standings.load_driver_profiles(conn.cursor(), year)

    standings.sync_standings()


# 서버 시작 시 DB 초기화 + 첫 순위 동기화
init_db()


OG_IMAGE = 'content="/static/images/og-preview.jpg"'      # 공유 미리보기 그림(og:image, twitter:image)
OG_TYPE = '<meta property="og:type" content="website">'


def _shareable(html, site):
    """공유 미리보기의 주소를 전체 주소로 바꾼다.

    링크를 받은 쪽(카카오톡·디스코드 등)의 서버는 이 화면을 밖에서 읽는다. 그림 주소가 '/static/…' 처럼
    앞부분이 없으면 어느 사이트의 것인지 몰라 그림을 빼고 보여 주는 곳이 있다.
    """
    site = escape(site, quote=True)
    return (html.replace(OG_IMAGE, OG_IMAGE.replace('"/', f'"{site}/'))
                .replace(OG_TYPE, f'{OG_TYPE}\n    <meta property="og:url" content="{site}/">'))


# 홈 화면. 정적 파일과 같은 방법으로 보낸다 → 브라우저가 가진 것과 같으면 본문 없이 304 로 답한다.
# HEAD 에도 답한다: 가동 감시 서비스와 링크 미리보기는 HEAD 로 묻는 일이 많고, 405 면 죽은 것으로 본다.
@app.api_route("/", methods=["GET", "HEAD"])
def get_homepage(request: Request):
    site = site_url()
    if not site:                                   # 도메인이 없으면 적을 주소도 없다 → 파일 그대로
        return STATIC.file_response("index.html", os.stat("index.html"), request.scope)
    with open("index.html", encoding="utf-8") as f:
        html = _shareable(f.read(), site)
    page = HTMLResponse(html, headers={"ETag": f'"{hashlib.sha256(html.encode()).hexdigest()[:32]}"'})
    if STATIC.is_not_modified(page.headers, request.headers):
        return NotModifiedResponse(page.headers)
    return page


ROBOTS_TXT = "User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /auth/\n"


@app.api_route("/robots.txt", methods=["GET", "HEAD"])
def get_robots():
    return PlainTextResponse(ROBOTS_TXT)


@app.api_route("/favicon.ico", methods=["GET", "HEAD"])
def get_favicon():
    return RedirectResponse("/static/images/icon.svg", status_code=301)


def _git_commit():
    """지금 실행 중인 코드의 커밋(앞 7자리). 알 수 없으면 None.

    배포 스크립트가 '새 버전이 정말 떴는지' 확인하는 데 쓴다. 컨테이너에는 git 이 없어서
    .git 파일을 직접 읽는다(저장소 폴더가 통째로 마운트된다). 서버가 뜰 때 한 번만 읽는다 —
    그 뒤에 폴더의 코드가 바뀌어도 메모리에 올라온 것은 이 커밋이다.
    """
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".git")
    try:
        with open(os.path.join(root, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
        if not head.startswith("ref:"):
            return head[:7] or None                       # detached HEAD — 커밋 해시가 그대로 있다
        ref = head.split(":", 1)[1].strip()
        try:
            with open(os.path.join(root, *ref.split("/")), encoding="utf-8") as f:
                return f.read().strip()[:7] or None
        except FileNotFoundError:                         # 묶인 참조(packed-refs)에만 있는 경우
            with open(os.path.join(root, "packed-refs"), encoding="utf-8") as f:
                for line in f:
                    sha, _, name = line.strip().partition(" ")
                    if name == ref:
                        return sha[:7]
    except OSError:
        pass
    return None


RUNNING_COMMIT = _git_commit()


@app.api_route("/api/health", methods=["GET", "HEAD"])
def health():
    """배포·모니터링용 상태 확인. DB만 본다.

    외부 API(OpenF1·Jolpica)는 부르지 않는다 — 남의 서버가 느리거나 죽었다고 이 서버를
    죽은 것으로 판정해 재시작하면 상황만 나빠진다.
    """
    try:
        with get_conn() as conn:
            schema = conn.execute("PRAGMA user_version").fetchone()[0]
            year, rnd, _ = stored_season(conn)
    except Exception as e:
        log.error("상태 확인 실패(DB): %s", e)
        return JSONResponse({"ok": False, "error": "db"}, status_code=503)
    return {
        "ok": True,
        "commit": RUNNING_COMMIT,
        "schema": schema,
        "standings": {"year": year, "round": rnd},
        "runtime": {
            "uptime_sec": max(0, int((_utcnow() - STARTED_AT).total_seconds())),
            "live_mode": live.STATE.get("mode", "replay"),
            "ws_clients": len(live.CLIENTS),
            "engine_restarts": live.ENGINE_RESTARTS,
            "standings_synced_at": standings.LAST_SYNC_AT,
            "schedule_refreshed_at": schedule.LAST_REFRESH_AT,
            "schedule_sessions": len(schedule.SCHEDULE),
        },
    }


app.include_router(news_router)
app.include_router(community_router)
app.include_router(results_router)
app.include_router(drivers_router)
app.include_router(teams_router)
app.include_router(progress_router)
app.include_router(scenario_router)
app.include_router(recap_router)
app.include_router(laps_router)
app.include_router(standings.router)
app.include_router(schedule.router)
app.include_router(live.router)
app.include_router(replay.router)
