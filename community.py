"""커뮤니티: 구글 OAuth 로그인 + 게시판(CRUD) + 우승자 예측 게임.

OAuth 설정(OAUTH)은 이 기능들만 쓰므로 이 모듈이 소유한다.
로그인 세션은 DB의 sessions 표에 저장한다 — 예전에는 파이썬 dict 였고, 그래서
서버를 재시작하면 전원 로그아웃되고 워커를 2개 이상 띄우면 로그인이 오락가락했다.
DB 접근은 전부 db.get_conn() 을 거친다(테이블 생성은 server.init_db()).

키(Client ID/Secret)는 oauth_config.json 또는 환경변수로 주입.
키가 없으면 해당 로그인은 '설정 필요' 상태로 비활성.
"""
import os
import json
import asyncio
import hashlib
import threading
import time as _time
import secrets
import requests
from urllib.parse import urlencode
from datetime import datetime, timezone, timedelta
from typing import Annotated, Optional

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse, JSONResponse
from pydantic import Field

from db import delete_user, get_conn, stored_season
from log_config import get_logger
from results import race_start, quali_start, open_race, _res_cache_read
from schemas import (PostBody, CommentBody, PredictionBody, PostOut, CommentOut, MeOut,
                     PredictionTally, MyPrediction, OpenRaceOut, Leaderboard)

log = get_logger(__name__)
router = APIRouter()

# 주소로 받아 SQL 에 그대로 넘기는 번호. SQLite 정수는 64비트라서 더 큰 수를 넘기면 서버 오류(500)가 난다
# → 받는 자리에서 422 로 거절한다.
DbInt = Annotated[int, Field(ge=0, le=2**63 - 1)]


def site_url():
    """배포된 사이트의 주소(https://도메인). 도메인을 정하지 않았으면 빈 문자열.

    SITE_DOMAIN(.env)에 도메인이 있으면 그것이 곧 사이트 주소다. Caddy 가 그 도메인에
    HTTPS 를 붙이므로 https 로 잡는다. (":80" 처럼 포트만 있으면 도메인이 아니다)
    """
    domain = (os.environ.get("SITE_DOMAIN") or "").strip().rstrip("/")
    if not domain or domain.startswith(":"):
        return ""
    return domain if "://" in domain else "https://" + domain


def _load_oauth():
    cfg = {"google": {"client_id": "", "client_secret": ""},
           "base_url": "http://localhost:8000"}
    try:
        with open("oauth_config.json", "r", encoding="utf-8") as f:
            data = json.load(f)
        cfg["base_url"] = data.get("base_url", cfg["base_url"])
        cfg["google"].update({k: v for k, v in data.get("google", {}).items() if v})
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    # 환경변수가 있으면 우선
    cfg["google"]["client_id"] = os.environ.get("GOOGLE_CLIENT_ID") or cfg["google"]["client_id"]
    cfg["google"]["client_secret"] = os.environ.get("GOOGLE_CLIENT_SECRET") or cfg["google"]["client_secret"]
    # 배포: 도메인을 정했으면 그 주소가 우선이다. .env 와 oauth_config.json 두 곳에 따로 적으면
    # 한쪽만 고쳤을 때 로그인 복귀 주소가 어긋난다.
    cfg["base_url"] = site_url() or cfg["base_url"]
    return cfg


OAUTH = _load_oauth()
# 개인정보 안내에 띄울 문의 주소. 비어 있으면 화면이 '준비 중'으로 알린다.
CONTACT_EMAIL = (os.environ.get("CONTACT_EMAIL") or "").strip()
DEFAULT_NAME = "구글유저"      # 구글이 이름을 주지 않을 때
# 도배 방지: 한 사람이 글을 쓸 수 있는 최소 간격(초)과 한 시간 최대 개수
POST_GAP_SEC = 15
POST_PER_HOUR = 10
POST_PAGE_SIZE = 20
COMMENT_GAP_SEC = 5
COMMENT_PER_HOUR = 30
SESSION_TTL = 7 * 24 * 3600    # 로그인 유지 기간(초) — 쿠키와 DB 만료를 같은 값으로 맞춘다
OAUTH_STATE_TTL = 600          # OAuth state 유효 기간(10분)
OAUTH_STATE_MAX = 1000         # 메모리 보호: 동시에 보관할 최대 state 수
OAUTH_STATE_COOKIE = "oauth_state"
AUTH_RATE_WINDOW = 300         # 로그인·콜백 시도 제한 구간(5분)
AUTH_RATE_MAX = 15             # 구간 내 IP당 최대 시도 횟수
AUTH_BUCKETS_MAX = 2000        # 메모리 보호: 동시에 추적할 최대 IP 수
LIKE_RATE_WINDOW = 60          # 좋아요 토글 제한 구간(1분)
LIKE_RATE_MAX = 30             # 1분당 사용자별 최대 좋아요 토글 횟수
EDIT_RATE_WINDOW = 60          # 글 수정 제한 구간(1분)
EDIT_RATE_MAX = 10             # 1분당 사용자별 최대 수정 횟수
PRED_RATE_WINDOW = 60          # 예측 저장 제한 구간(1분)
PRED_RATE_MAX = 15             # 1분당 사용자별 최대 예측 변경 횟수
ACTION_BUCKETS_MAX = 2000      # 메모리 보호: 동시에 추적할 최대 (동작, 사용자) 수
_oauth_lock = threading.Lock()
_oauth_states = {}             # state -> 생성시각(CSRF 방지, 삽입순 유지)
_auth_attempts = {}            # ip -> [시도시각, ...]
_action_attempts = {}          # (kind, uid) -> [시도시각, ...]


def _now():
    return datetime.now(timezone.utc)


def _hash_sid(sid):
    """쿠키 세션 토큰을 DB 저장·조회용 SHA-256 해시로 변환한다.

    DB 파일이나 백업이 유출되더라도 만료 전 로그인 세션을 바로 재사용하지 못하게 한다.
    """
    return "sha256:" + hashlib.sha256(sid.encode("utf-8")).hexdigest()


def _user_by_sid(sid):
    """세션 ID로 로그인 사용자를 찾는다. 없거나 만료됐으면 None.

    만료 비교는 문자열로 한다 — created_at/expires_at 을 모두 UTC ISO 8601 로
    통일해 저장하므로 사전순 비교가 곧 시간순 비교다.
    """
    if not sid:
        return None
    with get_conn() as conn:
        row = conn.execute("""
            SELECT u.id, s.provider, u.name, u.picture, u.is_admin
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.session_id = ? AND s.expires_at > ?
        """, (_hash_sid(sid), _now().isoformat())).fetchone()
    if not row:
        return None
    return {"id": row["id"], "provider": row["provider"],
            "name": row["name"], "picture": row["picture"], "is_admin": bool(row["is_admin"])}


def _current_user(request: Request):
    return _user_by_sid(request.cookies.get("session_id"))


def _new_state():
    """OAuth state 발급. 만료된 항목을 비우고 상한(OAUTH_STATE_MAX)을 넘으면 가장 오래된 것부터 버린다."""
    st = secrets.token_urlsafe(24)
    now = _time.time()
    with _oauth_lock:
        for k, v in list(_oauth_states.items()):
            if now - v > OAUTH_STATE_TTL:
                _oauth_states.pop(k, None)
        while len(_oauth_states) >= OAUTH_STATE_MAX:
            _oauth_states.pop(next(iter(_oauth_states)), None)
        _oauth_states[st] = now
    return st


def _consume_state(state, cookie_state):
    """콜백의 state 가 (1) 로그인을 시작한 브라우저의 쿠키와 일치하고
    (2) 서버에 발급 기록이 있으며 (3) 유효 기간(10분) 안인지 한 번에 검증·소비한다.
    """
    if not state or not cookie_state:
        return False
    if not secrets.compare_digest(state, cookie_state):
        return False
    now = _time.time()
    with _oauth_lock:
        created = _oauth_states.pop(state, None)
    return created is not None and (now - created) <= OAUTH_STATE_TTL


def _client_ip(request: Request):
    """요청자 IP. 앞단 Caddy 뒤에서는 uvicorn --proxy-headers 가 실제 클라이언트 IP 로 채워 준다."""
    return (request.client.host if request.client else "") or "unknown"


def _auth_rate_wait(ip):
    """IP별 OAuth 시도 제한. 통과면 0, 초과면 기다릴 초(올림)."""
    now = _time.time()
    cutoff = now - AUTH_RATE_WINDOW
    with _oauth_lock:
        bucket = [t for t in _auth_attempts.get(ip, ()) if t > cutoff]
        if len(bucket) >= AUTH_RATE_MAX:
            _auth_attempts[ip] = bucket
            left = bucket[0] + AUTH_RATE_WINDOW - now
            return max(1, int(left) + 1)
        if not bucket and len(_auth_attempts) >= AUTH_BUCKETS_MAX:
            # 오래된 버킷부터 정리해 메모리 상한 유지
            for k in list(_auth_attempts):
                if not any(t > cutoff for t in _auth_attempts[k]):
                    _auth_attempts.pop(k, None)
            while len(_auth_attempts) >= AUTH_BUCKETS_MAX:
                _auth_attempts.pop(next(iter(_auth_attempts)), None)
        bucket.append(now)
        _auth_attempts[ip] = bucket
    return 0


def _rate_limited_response(request: Request, wait: int):
    log.warning("OAuth 요청 제한(429): ip=%s path=%s retry_in=%ds",
                _client_ip(request), request.url.path, wait)
    return JSONResponse({"error": "too_many_requests", "retry_in": wait},
                        status_code=429, headers={"Retry-After": str(wait)})


def _action_rate_wait(kind, uid, window, limit):
    """사용자별 쓰기 동작(좋아요·수정·예측) 슬라이딩 윈도우 제한. 통과면 0, 초과면 대기 초."""
    now = _time.time()
    cutoff = now - window
    key = (kind, uid)
    with _oauth_lock:
        bucket = [t for t in _action_attempts.get(key, ()) if t > cutoff]
        if len(bucket) >= limit:
            _action_attempts[key] = bucket
            left = bucket[0] + window - now
            return max(1, int(left) + 1)
        if not bucket and len(_action_attempts) >= ACTION_BUCKETS_MAX:
            for k in list(_action_attempts):
                if not any(t > cutoff for t in _action_attempts[k]):
                    _action_attempts.pop(k, None)
            while len(_action_attempts) >= ACTION_BUCKETS_MAX:
                _action_attempts.pop(next(iter(_action_attempts)), None)
        bucket.append(now)
        _action_attempts[key] = bucket
    return 0


def _too_fast_response(wait: int):
    return JSONResponse({"error": "too_fast", "retry_in": wait},
                        status_code=429, headers={"Retry-After": str(wait)})


def _cookie_secure():
    """HTTPS 로 서비스 중일 때만 Secure 를 붙인다.

    무조건 True 로 두면 로컬 http://localhost 개발에서 브라우저가 쿠키를 버려
    로그인이 안 된다. base_url 이 https 인지로 판단한다(배포는 Caddy 뒤 https).
    """
    return OAUTH["base_url"].startswith("https://")


def _finish_login(user):
    """세션을 DB에 만들고 쿠키를 심어 커뮤니티 탭으로 돌려보낸다."""
    sid = secrets.token_urlsafe(24)
    now = _now()
    with get_conn() as conn:
        # 새 세션을 만드는 김에 만료된 세션도 치운다 (별도 정리 작업 불필요)
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now.isoformat(),))
        conn.execute("""
            INSERT INTO sessions (session_id, user_id, provider, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?)
        """, (_hash_sid(sid), user["id"], user["provider"], now.isoformat(),
              (now + timedelta(seconds=SESSION_TTL)).isoformat()))
    resp = RedirectResponse("/?tab=community")
    resp.set_cookie("session_id", sid, httponly=True, samesite="lax",
                    secure=_cookie_secure(), max_age=SESSION_TTL)
    return resp


@router.get("/api/auth_status")
async def auth_status():
    """프런트가 어떤 로그인이 설정됐는지, 문의 주소가 무엇인지 파악하는 용도."""
    return {"google": bool(OAUTH["google"]["client_id"]), "contact": CONTACT_EMAIL}


# 아래 핸들러들이 async 가 아닌 이유: sqlite 호출은 동기(블로킹)라서 async 로 두면
# 이벤트 루프를 잡아먹고, 같은 루프에서 도는 라이브 타이밍 웹소켓 방송이 함께 끊긴다.
# 평범한 def 로 선언하면 FastAPI 가 스레드풀에서 실행해 준다.
# 요청 본문(Pydantic 모델)을 받는 핸들러만 async 로 두고, DB 작업은
# asyncio.to_thread 로 넘긴다 — news.py/results.py 가 외부 API에 쓰는 방식과 같다.
@router.get("/api/me", response_model=MeOut)
def api_me(request: Request):
    u = _current_user(request)
    return {"logged_in": bool(u), **(u or {})}


@router.post("/auth/logout")
def logout(request: Request):
    sid = request.cookies.get("session_id")
    if sid:
        with get_conn() as conn:
            conn.execute("DELETE FROM sessions WHERE session_id = ?", (_hash_sid(sid),))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("session_id")
    return resp


@router.delete("/api/me")
def leave(request: Request):
    """회원 탈퇴: 내 정보와 글·댓글·좋아요·예측을 바로 모두 지운다. 다른 기기의 로그인도 함께 풀린다."""
    u = _current_user(request)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    posts = delete_user(u["id"])
    # 이름은 적지 않는다. 번호는 백업을 복원했을 때 탈퇴한 회원을 다시 지우는 데 쓴다(docs/DEPLOY.md).
    log.info("회원 %s번 탈퇴 (글 %s개 삭제)", u["id"], posts or 0)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("session_id")
    return resp


# ---- 구글 OAuth ----
@router.get("/auth/google/login")
async def google_login(request: Request):
    wait = _auth_rate_wait(_client_ip(request))
    if wait:
        return _rate_limited_response(request, wait)
    cid = OAUTH["google"]["client_id"]
    if not cid:
        return RedirectResponse("/?login_error=google_not_configured")
    st = _new_state()
    params = urlencode({
        "client_id": cid,
        "redirect_uri": OAUTH["base_url"] + "/auth/google/callback",
        "response_type": "code",
        "scope": "openid profile",      # 이메일은 쓰지 않으므로 요청하지도 않는다
        "state": st,
        "prompt": "select_account",
    })
    resp = RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + params)
    # Login CSRF 방지: 로그인을 시작한 바로 그 브라우저에만 state 쿠키를 심어 둔다
    resp.set_cookie(OAUTH_STATE_COOKIE, st, httponly=True, samesite="lax",
                    secure=_cookie_secure(), max_age=OAUTH_STATE_TTL, path="/auth/google")
    return resp


def _public_name(info):
    """화면에 공개되는 이름. 이메일은 어떤 경우에도 이름으로 쓰지 않는다."""
    name = (info.get("name") or "").strip()
    return name if name and "@" not in name else DEFAULT_NAME


def _clear_state_cookie(resp):
    resp.delete_cookie(OAUTH_STATE_COOKIE, path="/auth/google")
    return resp


@router.get("/auth/google/callback")
def google_callback(request: Request, code: str = None, state: str = None):
    wait = _auth_rate_wait(_client_ip(request))
    if wait:
        return _rate_limited_response(request, wait)
    # 구글 토큰 교환(requests)도 DB도 전부 블로킹이라 스레드풀로 보낸다
    cookie_state = request.cookies.get(OAUTH_STATE_COOKIE)
    if not code or not _consume_state(state, cookie_state):
        return _clear_state_cookie(RedirectResponse("/?login_error=google"))
    try:
        tok = requests.post("https://oauth2.googleapis.com/token", data={
            "code": code,
            "client_id": OAUTH["google"]["client_id"],
            "client_secret": OAUTH["google"]["client_secret"],
            "redirect_uri": OAUTH["base_url"] + "/auth/google/callback",
            "grant_type": "authorization_code",
        }, timeout=8).json()
        at = tok.get("access_token")
        if not at:
            return _clear_state_cookie(RedirectResponse("/?login_error=google_token"))
        info = requests.get("https://www.googleapis.com/oauth2/v2/userinfo",
                            headers={"Authorization": f"Bearer {at}"}, timeout=8).json()
    except Exception as e:
        log.warning("구글 로그인 오류: %s", e)
        return _clear_state_cookie(RedirectResponse("/?login_error=google"))

    google_id = info.get("id")
    if not google_id:                   # 오류 응답이면 id 가 없다 → 주인 없는 회원을 만들지 않는다
        return _clear_state_cookie(RedirectResponse("/?login_error=google"))
    name = _public_name(info)
    picture = info.get("picture", "")

    with get_conn() as conn:
        row = conn.execute("SELECT id FROM users WHERE google_id = ?", (google_id,)).fetchone()
        if row:
            user_id = row["id"]
        else:
            cur = conn.execute(
                "INSERT INTO users (google_id, name, picture, created_at) VALUES (?, ?, ?, ?)",
                (google_id, name, picture, _now().isoformat()))
            user_id = cur.lastrowid

    user = {"id": user_id, "provider": "google", "name": name, "picture": picture}
    return _clear_state_cookie(_finish_login(user))


# ---- 게시판 (CRUD: POST 작성 / GET 목록 / PUT 수정 / DELETE 삭제) ----
def _post_owner_error(conn, post_id, uid):
    """소유자 검증. 문제 없으면 None, 아니면 에러 코드 반환."""
    row = conn.execute("SELECT user_id FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not row:
        return "not_found"
    if row["user_id"] is None or row["user_id"] != uid:   # user_id가 NULL인 옛 글은 아무도 못 고친다
        return "forbidden"
    return None


def _owner_error_response(err):
    return JSONResponse({"error": err}, status_code=404 if err == "not_found" else 403)


def _like_escape(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/api/posts", response_model=list[PostOut])
def get_posts(request: Request, response: Response,
              before: Optional[DbInt] = None, offset: DbInt = 0,
              limit: int = POST_PAGE_SIZE, q: str = "", sort: str = "latest"):
    u = _current_user(request)
    uid = u.get("id") if u else None
    page_limit = max(1, min(limit, 100))
    sort_mode = "popular" if sort == "popular" else "latest"
    query = (q or "").strip()[:100]

    where_parts, params = [], []
    if query:
        pat = f"%{_like_escape(query)}%"
        where_parts.append("(p.content LIKE ? ESCAPE '\\' OR p.author LIKE ? ESCAPE '\\')")
        params.extend([pat, pat])

    base_where = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM posts p {base_where}", params).fetchone()[0]
        if sort_mode == "popular":
            rows = conn.execute(f"""
                SELECT p.id, p.author, p.provider, p.content, p.created_at, p.user_id, p.updated_at,
                       (SELECT COUNT(*) FROM post_likes l WHERE l.post_id = p.id) AS likes,
                       (SELECT COUNT(*) FROM post_comments c WHERE c.post_id = p.id) AS comment_count
                FROM posts p
                {base_where}
                ORDER BY likes DESC, p.id DESC
                LIMIT ? OFFSET ?
            """, [*params, page_limit + 1, offset]).fetchall()
        else:
            page_parts = list(where_parts)
            page_params = list(params)
            if before is not None:
                page_parts.append("p.id < ?")
                page_params.append(before)
            page_where = f"WHERE {' AND '.join(page_parts)}" if page_parts else ""
            rows = conn.execute(f"""
                SELECT p.id, p.author, p.provider, p.content, p.created_at, p.user_id, p.updated_at,
                       (SELECT COUNT(*) FROM post_likes l WHERE l.post_id = p.id) AS likes,
                       (SELECT COUNT(*) FROM post_comments c WHERE c.post_id = p.id) AS comment_count
                FROM posts p
                {page_where}
                ORDER BY p.id DESC
                LIMIT ?
            """, [*page_params, page_limit + 1]).fetchall()
        has_more = len(rows) > page_limit
        rows = rows[:page_limit]
        liked_ids = set()
        if uid is not None and rows:
            pids = [r["id"] for r in rows]
            ph = ",".join("?" * len(pids))
            liked_ids = {r["post_id"] for r in conn.execute(
                f"SELECT post_id FROM post_likes WHERE user_id = ? AND post_id IN ({ph})",
                [uid, *pids])}
    response.headers["X-Has-More"] = "1" if has_more else "0"
    response.headers["X-Total-Count"] = str(total)
    return [{"id": r["id"], "author": r["author"], "provider": r["provider"],
             "content": r["content"], "created_at": r["created_at"],
             "mine": uid is not None and r["user_id"] == uid,
             "can_delete": uid is not None and (r["user_id"] == uid or u["is_admin"]),
             "edited": bool(r["updated_at"]),
             "likes": r["likes"], "liked": r["id"] in liked_ids,
             "comment_count": r["comment_count"]} for r in rows]


def _rate_wait(conn, table, uid, now, gap_sec, per_hour):
    """도배 방지: 다음 작성까지 남은 초. 지금 쓸 수 있으면 0."""
    since = (now - timedelta(hours=1)).isoformat()
    times = [datetime.fromisoformat(r["created_at"]) for r in conn.execute(
        f"SELECT created_at FROM {table} WHERE user_id = ? AND created_at > ? ORDER BY created_at DESC",
        (uid, since))]
    if not times:
        return 0
    free = times[0] + timedelta(seconds=gap_sec)
    if len(times) >= per_hour:         # 한도를 채운 글들 중 가장 오래된 것이 한 시간을 넘겨야 한다
        free = max(free, times[per_hour - 1] + timedelta(hours=1))
    left = (free - now).total_seconds()
    return int(left) + 1 if left > 0 else 0


def _post_wait(conn, uid, now):
    return _rate_wait(conn, "posts", uid, now, POST_GAP_SEC, POST_PER_HOUR)


def _comment_wait(conn, uid, now):
    return _rate_wait(conn, "post_comments", uid, now, COMMENT_GAP_SEC, COMMENT_PER_HOUR)


def _create_post(sid, content):
    # 검사 순서는 기존과 동일하게 로그인 → 내용 (비로그인에게 검증 결과를 알려주지 않는다)
    u = _user_by_sid(sid)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    if not content:
        return JSONResponse({"error": "empty"}, status_code=400)
    with get_conn(write=True) as conn:      # 확인과 쓰기 사이에 다른 요청이 끼어들지 못하게
        # 로그인을 확인한 직후 다른 탭에서 탈퇴했을 수 있다. 다른 표와 달리 posts 에는 회원을 가리키는
        # 외래키가 없어서, 그대로 넣으면 본인도 지울 수 없는 글이 이름과 함께 남는다.
        if not conn.execute("SELECT 1 FROM users WHERE id = ?", (u["id"],)).fetchone():
            return JSONResponse({"error": "login_required"}, status_code=401)
        now = _now()
        wait = _post_wait(conn, u["id"], now)
        if wait:
            return JSONResponse({"error": "too_fast", "retry_in": wait}, status_code=429,
                                headers={"Retry-After": str(wait)})
        cur = conn.execute(
            "INSERT INTO posts (author, provider, content, created_at, user_id) VALUES (?, ?, ?, ?, ?)",
            (u["name"], u["provider"], content, now.isoformat(), u["id"]))
        post_id = cur.lastrowid
    return {"ok": True, "id": post_id}


@router.post("/api/posts")
async def create_post(body: PostBody, request: Request):
    return await asyncio.to_thread(
        _create_post, request.cookies.get("session_id"), body.content)


def _update_post(sid, post_id, content):
    u = _user_by_sid(sid)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    wait = _action_rate_wait("edit", u["id"], EDIT_RATE_WINDOW, EDIT_RATE_MAX)
    if wait:
        return _too_fast_response(wait)
    if not content:
        return JSONResponse({"error": "empty"}, status_code=400)
    with get_conn() as conn:
        err = _post_owner_error(conn, post_id, u.get("id"))
        if err:
            return _owner_error_response(err)
        conn.execute("UPDATE posts SET content = ?, updated_at = ? WHERE id = ?",
                     (content, _now().isoformat(), post_id))
    return {"ok": True}


@router.put("/api/posts/{post_id}")
async def update_post(post_id: DbInt, body: PostBody, request: Request):
    return await asyncio.to_thread(
        _update_post, request.cookies.get("session_id"), post_id, body.content)


@router.delete("/api/posts/{post_id}")
def delete_post(post_id: DbInt, request: Request):
    u = _current_user(request)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    with get_conn() as conn:
        err = _post_owner_error(conn, post_id, u.get("id"))
        by_admin = err == "forbidden" and u["is_admin"]      # 관리자는 남의 글도 지운다(고치지는 못한다)
        if err and not by_admin:
            return _owner_error_response(err)
        conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
    if by_admin:
        log.info("관리자 %s번이 게시글 %s번을 삭제", u["id"], post_id)
    return {"ok": True}


# ---- 게시글 좋아요 & 댓글 ----
@router.post("/api/posts/{post_id}/like")
def toggle_post_like(post_id: DbInt, request: Request):
    u = _current_user(request)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    wait = _action_rate_wait("like", u["id"], LIKE_RATE_WINDOW, LIKE_RATE_MAX)
    if wait:
        return _too_fast_response(wait)
    with get_conn(write=True) as conn:
        if not conn.execute("SELECT 1 FROM posts WHERE id = ?", (post_id,)).fetchone():
            return JSONResponse({"error": "not_found"}, status_code=404)
        cur = conn.execute("DELETE FROM post_likes WHERE post_id = ? AND user_id = ?",
                           (post_id, u["id"]))
        if cur.rowcount:
            liked = False
        else:
            conn.execute(
                "INSERT INTO post_likes (post_id, user_id, created_at) VALUES (?, ?, ?)",
                (post_id, u["id"], _now().isoformat()))
            liked = True
        likes = conn.execute("SELECT COUNT(*) FROM post_likes WHERE post_id = ?", (post_id,)).fetchone()[0]
    return {"ok": True, "liked": liked, "likes": likes}


@router.get("/api/posts/{post_id}/comments", response_model=list[CommentOut])
def get_post_comments(post_id: DbInt, request: Request):
    u = _current_user(request)
    uid = u.get("id") if u else None
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM posts WHERE id = ?", (post_id,)).fetchone():
            return JSONResponse({"error": "not_found"}, status_code=404)
        rows = conn.execute("""
            SELECT id, post_id, user_id, author, provider, content, created_at
            FROM post_comments
            WHERE post_id = ?
            ORDER BY id ASC
        """, (post_id,)).fetchall()
    return [{"id": r["id"], "post_id": r["post_id"], "author": r["author"],
             "provider": r["provider"], "content": r["content"], "created_at": r["created_at"],
             "mine": uid is not None and r["user_id"] == uid,
             "can_delete": uid is not None and (r["user_id"] == uid or u["is_admin"])} for r in rows]


def _create_comment(sid, post_id, content):
    u = _user_by_sid(sid)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    if not content:
        return JSONResponse({"error": "empty"}, status_code=400)
    with get_conn(write=True) as conn:
        if not conn.execute("SELECT 1 FROM posts WHERE id = ?", (post_id,)).fetchone():
            return JSONResponse({"error": "not_found"}, status_code=404)
        now = _now()
        wait = _comment_wait(conn, u["id"], now)
        if wait:
            return JSONResponse({"error": "too_fast", "retry_in": wait}, status_code=429,
                                headers={"Retry-After": str(wait)})
        cur = conn.execute("""
            INSERT INTO post_comments (post_id, user_id, author, provider, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (post_id, u["id"], u["name"], u["provider"], content, now.isoformat()))
        cid = cur.lastrowid
    return {"ok": True, "id": cid, "comment": {
        "id": cid, "post_id": post_id, "author": u["name"], "provider": u["provider"],
        "content": content, "created_at": now.isoformat(), "mine": True, "can_delete": True}}


@router.post("/api/posts/{post_id}/comments")
async def create_comment(post_id: DbInt, body: CommentBody, request: Request):
    return await asyncio.to_thread(
        _create_comment, request.cookies.get("session_id"), post_id, body.content)


@router.delete("/api/comments/{comment_id}")
def delete_comment(comment_id: DbInt, request: Request):
    u = _current_user(request)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    with get_conn() as conn:
        row = conn.execute("SELECT user_id FROM post_comments WHERE id = ?", (comment_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "not_found"}, status_code=404)
        by_admin = row["user_id"] != u["id"] and u["is_admin"]
        if row["user_id"] != u["id"] and not by_admin:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        conn.execute("DELETE FROM post_comments WHERE id = ?", (comment_id,))
    if by_admin:
        log.info("관리자 %s번이 댓글 %s번을 삭제", u["id"], comment_id)
    return {"ok": True}


# ---- 예측 게임 ----
@router.get("/api/predictions/{year}/{round}", response_model=list[PredictionTally])
def get_predictions(year: DbInt, round: DbInt):
    """해당 레이스의 예측 현황 조회"""
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT predicted_winner, COUNT(*) as count
            FROM predictions
            WHERE year = ? AND round = ?
            GROUP BY predicted_winner
            ORDER BY count DESC
        """, (year, round)).fetchall()
    return [{"driver": r["predicted_winner"], "votes": r["count"]} for r in rows]


# 예측 점수
WIN_POINTS = 10          # 우승자를 맞혔다
EXACT_POINTS = 5         # 2위(3위)를 자리까지 맞혔다
PODIUM_POINTS = 3        # 고른 드라이버가 포디움에는 들었지만 자리가 다르다
POLE_POINTS = 5          # 퀄리파잉 1위를 맞혔다
PERFECT_BONUS = 5        # 1·2·3위를 순서까지 모두 맞혔다
LEADERBOARD_SIZE = 20


@router.get("/api/predictions/open", response_model=OpenRaceOut)
def get_open_race():
    """지금 예측을 받는(또는 막 마감된) 레이스. 화면이 직접 일정에서 고르지 않게 서버가 정한다."""
    return {"race": open_race(_now())}


def _save_prediction(sid, year, round, picks):
    """picks: {"winner": 이름, 그리고 보낸 것만 "second" · "third" · "pole": 이름 또는 None(지움)}"""
    u = _user_by_sid(sid)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    wait = _action_rate_wait("pred", u["id"], PRED_RATE_WINDOW, PRED_RATE_MAX)
    if wait:
        return _too_fast_response(wait)
    if not picks.get("winner"):
        return JSONResponse({"error": "empty"}, status_code=400)
    # 마감: 레이스가 시작하면 예측을 넣지도 바꾸지도 못한다. 화면에서 버튼을 숨기는 것만으로는
    # 부족하다 — 결과를 보고 나서 API를 직접 불러 '맞힌 예측'을 만들 수 있다.
    # 달력에 없는 레이스(없는 라운드, 달력을 못 받은 시즌)는 마감을 판정할 수 없으므로 받지 않는다.
    start = race_start(year, round)
    if start is None:
        return JSONResponse({"error": "unknown_race"}, status_code=404)
    if _now() >= start:
        return JSONResponse({"error": "locked", "deadline": start.isoformat()}, status_code=409)
    pole_closed = _now() >= quali_start(year, round)
    now = _now().isoformat()
    with get_conn(write=True) as conn:
        old = conn.execute("""
            SELECT predicted_p2 AS second, predicted_p3 AS third, predicted_pole AS pole
            FROM predictions WHERE user_id = ? AND year = ? AND round = ?
        """, (u["id"], year, round)).fetchone()
        final = {**(dict(old) if old else {"second": None, "third": None, "pole": None}), **picks}
        # 폴은 퀄리파잉이 시작하면 잠긴다. 우승·포디움은 레이스 시작까지 계속 바꿀 수 있으므로,
        # 저장해 둔 폴을 그대로 보내는 것은 괜찮다.
        if pole_closed and final["pole"] != (old["pole"] if old else None):
            return JSONResponse({"error": "pole_locked"}, status_code=409)
        podium = [final[k] for k in ("winner", "second", "third") if final[k]]
        if len(podium) != len(set(podium)):          # 한 드라이버가 1위이면서 2위일 수는 없다
            return JSONResponse({"error": "duplicate"}, status_code=400)
        # 예전에는 아무 문자열이나 저장돼서, 프런트가 렌더링할 때 조용히 버리는
        # 유령 표가 DB에 쌓였다. 실제 그리드에 있는 드라이버만 받는다.
        for name in {v for v in picks.values() if v}:
            if not conn.execute("SELECT 1 FROM drivers WHERE driver_name = ?", (name,)).fetchone():
                return JSONResponse({"error": "unknown_driver"}, status_code=400)
        conn.execute("""
            INSERT INTO predictions (user_id, year, round, predicted_winner, predicted_p2, predicted_p3,
                                     predicted_pole, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, year, round) DO UPDATE SET
                predicted_winner = excluded.predicted_winner,
                predicted_p2 = excluded.predicted_p2,
                predicted_p3 = excluded.predicted_p3,
                predicted_pole = excluded.predicted_pole,
                updated_at = excluded.updated_at
        """, (u["id"], year, round, final["winner"], final["second"], final["third"], final["pole"], now, now))
    return {"ok": True}


@router.post("/api/predictions/{year}/{round}")
async def save_prediction(year: DbInt, round: DbInt, body: PredictionBody, request: Request):
    """현재 사용자의 예측 저장 (우승자 + 선택: 2위·3위·폴)"""
    picks = {"winner": body.driver_name,
             **{k: getattr(body, k) for k in ("second", "third", "pole") if k in body.model_fields_set}}
    return await asyncio.to_thread(_save_prediction, request.cookies.get("session_id"), year, round, picks)


@router.get("/api/my-predictions", response_model=list[MyPrediction])
def get_my_predictions(request: Request):
    """현재 사용자의 모든 예측 조회"""
    u = _current_user(request)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT year, round, predicted_winner, predicted_p2, predicted_p3, predicted_pole,
                   updated_at, points, points_winner, points_p2, points_p3, points_pole
            FROM predictions
            WHERE user_id = ?
            ORDER BY year DESC, round DESC
        """, (u["id"],)).fetchall()
    names = {}
    for year in {r["year"] for r in rows}:
        cached = _res_cache_read(f"races_{year}.json") or []
        for race in cached:
            if race.get("round") is not None:
                names[(year, int(race["round"]))] = race.get("name", "")
    return [{"year": r["year"], "round": r["round"], "driver": r["predicted_winner"],
             "second": r["predicted_p2"], "third": r["predicted_p3"], "pole": r["predicted_pole"],
             "updated_at": r["updated_at"], "points": r["points"],
             "parts": None if r["points"] is None else {
                 "winner": r["points_winner"], "second": r["points_p2"], "third": r["points_p3"],
                 "pole": r["points_pole"],
                 "bonus": r["points"] - sum(r[k] or 0 for k in ("points_winner", "points_p2", "points_p3", "points_pole"))},
             "race_name": names.get((r["year"], r["round"]), "")} for r in rows]


def _score_pick(picks, podium, pole):
    """예측 하나의 항목별 점수 (순수 함수).

    picks: {"winner", "second", "third", "pole"} 이름 / podium: [1위, 2위, 3위] / pole: 퀄리파잉 1위
    반환: {"winner", "second", "third", "pole", "total"}. 고르지 않은 항목과 결과를 모르는 폴은 None.
    """
    out = {}
    for i, (key, exact) in enumerate((("winner", WIN_POINTS), ("second", EXACT_POINTS), ("third", EXACT_POINTS))):
        name = picks.get(key)
        out[key] = None if not name else exact if name == podium[i] else PODIUM_POINTS if name in podium else 0
    out["pole"] = None if not picks.get("pole") or not pole else POLE_POINTS if picks["pole"] == pole else 0
    perfect = all(podium) and [picks.get(k) for k in ("winner", "second", "third")] == list(podium)
    out["total"] = sum(v or 0 for v in out.values()) + (PERFECT_BONUS if perfect else 0)
    return out


def score_predictions(year, rounds, poles=None):
    """끝난 레이스의 예측을 채점해 predictions 에 적는다. 반환: 점수가 바뀐 예측 수.

    rounds: {"라운드": [1위, 2위, 3위 이름]} (results.season_podiums 의 rounds)
    poles:  {"라운드": 퀄리파잉 1위 이름} (results.season_poles). 못 받았으면 None — 폴은 전에 매긴
            점수를 그대로 두고, 다음 동기화에서 다시 본다.
    순위 동기화가 돌 때마다 시즌 전체를 다시 채점한다 — 레이스 뒤 실격·페널티로 결과가
    바뀌면 점수도 따라 바뀌어야 하고, 예측 수가 적어 다시 계산해도 부담이 없다.
    """
    changed = 0
    with get_conn(write=True) as conn:
        rows = conn.execute("""
            SELECT id, round, predicted_winner AS winner, predicted_p2 AS second, predicted_p3 AS third,
                   predicted_pole AS pole, points, points_winner, points_p2, points_p3, points_pole
            FROM predictions WHERE year = ?
        """, (year,)).fetchall()
        for r in rows:
            podium = (list(rounds.get(str(r["round"])) or []) + [None, None, None])[:3]
            if not podium[0]:                # 우승자를 모르면 그 라운드는 채점하지 않는다
                continue
            pole = (poles or {}).get(str(r["round"]))
            s = _score_pick(dict(r), podium, pole)
            if not pole and r["points_pole"] is not None:
                s["pole"], s["total"] = r["points_pole"], s["total"] + r["points_pole"]
            new = (s["total"], s["winner"], s["second"], s["third"], s["pole"])
            if new == (r["points"], r["points_winner"], r["points_p2"], r["points_p3"], r["points_pole"]):
                continue
            conn.execute("""
                UPDATE predictions SET points = ?, points_winner = ?, points_p2 = ?, points_p3 = ?, points_pole = ?
                WHERE id = ?
            """, (*new, r["id"]))
            changed += 1
    return changed


def _leaderboard(sid, year):
    u = _user_by_sid(sid)
    with get_conn() as conn:
        years = [r["year"] for r in conn.execute(
            "SELECT DISTINCT year FROM predictions WHERE points IS NOT NULL ORDER BY year DESC")]
        if year not in years:
            # 기본: 지금 순위 시즌에 채점된 예측이 있으면 그 시즌, 없으면 가장 최근 시즌
            season = stored_season(conn)[0]
            year = season if season in years else (years[0] if years else season)
        rows = conn.execute("""
            SELECT u.id, u.name,
                   SUM(p.points) AS points,
                   SUM(COALESCE(p.points_winner, 0) = ?) AS hits,
                   SUM((COALESCE(p.points_winner, 0) = ?) + (COALESCE(p.points_p2, 0) > 0)
                       + (COALESCE(p.points_p3, 0) > 0)) AS podiums,
                   SUM(COALESCE(p.points_pole, 0) > 0) AS poles,
                   COUNT(*) AS played
            FROM predictions p JOIN users u ON u.id = p.user_id
            WHERE p.year = ? AND p.points IS NOT NULL
            GROUP BY u.id
            ORDER BY points DESC, hits DESC, played ASC, u.id ASC
        """, (WIN_POINTS, PODIUM_POINTS, year)).fetchall()

    board, mine, rank = [], None, 0
    for i, r in enumerate(rows):
        if i == 0 or r["points"] != rows[i - 1]["points"]:
            rank = i + 1                     # 점수가 같으면 같은 순위(1, 1, 3 …)
        row = {"rank": rank, "name": r["name"], "points": r["points"], "hits": r["hits"],
               "podiums": r["podiums"], "poles": r["poles"], "played": r["played"], "me": bool(u and r["id"] == u["id"])}
        if row["me"]:
            mine = row
        if i < LEADERBOARD_SIZE:
            board.append(row)
    return {"year": year, "years": years, "win_points": WIN_POINTS, "podium_points": PODIUM_POINTS,
            "exact_points": EXACT_POINTS, "pole_points": POLE_POINTS, "perfect_bonus": PERFECT_BONUS,
            "players": len(rows), "rows": board, "me": mine}


@router.get("/api/predictions/leaderboard", response_model=Leaderboard)
def get_leaderboard(request: Request, year: Optional[int] = None):
    """시즌별 예측 리더보드. 로그인하지 않아도 볼 수 있다."""
    return _leaderboard(request.cookies.get("session_id"), year)
