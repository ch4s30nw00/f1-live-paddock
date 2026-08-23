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
import time as _time
import secrets
import requests
from urllib.parse import urlencode
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, JSONResponse

from db import get_conn
from schemas import (PostBody, PredictionBody, PostOut, MeOut,
                     PredictionTally, MyPrediction)

router = APIRouter()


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
    return cfg


OAUTH = _load_oauth()
SESSION_TTL = 7 * 24 * 3600    # 로그인 유지 기간(초) — 쿠키와 DB 만료를 같은 값으로 맞춘다
_oauth_states = {}             # state -> 생성시각(CSRF 방지). 로그인 왕복 중에만 쓰는 값이라 메모리로 충분


def _now():
    return datetime.now(timezone.utc)


def _user_by_sid(sid):
    """세션 ID로 로그인 사용자를 찾는다. 없거나 만료됐으면 None.

    만료 비교는 문자열로 한다 — created_at/expires_at 을 모두 UTC ISO 8601 로
    통일해 저장하므로 사전순 비교가 곧 시간순 비교다.
    """
    if not sid:
        return None
    with get_conn() as conn:
        row = conn.execute("""
            SELECT u.id, s.provider, u.name, u.picture
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.session_id = ? AND s.expires_at > ?
        """, (sid, _now().isoformat())).fetchone()
    if not row:
        return None
    return {"id": row["id"], "provider": row["provider"],
            "name": row["name"], "picture": row["picture"]}


def _current_user(request: Request):
    return _user_by_sid(request.cookies.get("session_id"))


def _new_state():
    st = secrets.token_urlsafe(16)
    now = _time.time()
    _oauth_states[st] = now
    for k, v in list(_oauth_states.items()):     # 10분 지난 state 청소
        if now - v > 600:
            _oauth_states.pop(k, None)
    return st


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
        """, (sid, user["id"], user["provider"], now.isoformat(),
              (now + timedelta(seconds=SESSION_TTL)).isoformat()))
    resp = RedirectResponse("/?tab=community")
    resp.set_cookie("session_id", sid, httponly=True, samesite="lax",
                    secure=_cookie_secure(), max_age=SESSION_TTL)
    return resp


@router.get("/api/auth_status")
async def auth_status():
    """프런트가 어떤 로그인이 설정됐는지 파악하는 용도."""
    return {"google": bool(OAUTH["google"]["client_id"])}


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
            conn.execute("DELETE FROM sessions WHERE session_id = ?", (sid,))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("session_id")
    return resp


# ---- 구글 OAuth ----
@router.get("/auth/google/login")
async def google_login():
    cid = OAUTH["google"]["client_id"]
    if not cid:
        return RedirectResponse("/?login_error=google_not_configured")
    params = urlencode({
        "client_id": cid,
        "redirect_uri": OAUTH["base_url"] + "/auth/google/callback",
        "response_type": "code",
        "scope": "openid email profile",
        "state": _new_state(),
        "prompt": "select_account",
    })
    return RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + params)


@router.get("/auth/google/callback")
def google_callback(code: str = None, state: str = None):
    # 구글 토큰 교환(requests)도 DB도 전부 블로킹이라 스레드풀로 보낸다
    if not code or state not in _oauth_states:
        return RedirectResponse("/?login_error=google")
    _oauth_states.pop(state, None)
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
            return RedirectResponse("/?login_error=google_token")
        info = requests.get("https://www.googleapis.com/oauth2/v2/userinfo",
                            headers={"Authorization": f"Bearer {at}"}, timeout=8).json()
    except Exception as e:
        print("구글 로그인 오류:", e)
        return RedirectResponse("/?login_error=google")

    google_id = info.get("id")
    name = info.get("name") or info.get("email") or "구글유저"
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
    return _finish_login(user)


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


@router.get("/api/posts", response_model=list[PostOut])
def get_posts(request: Request):
    u = _current_user(request)
    uid = u.get("id") if u else None
    with get_conn() as conn:
        rows = conn.execute("""SELECT id, author, provider, content, created_at, user_id, updated_at
                               FROM posts ORDER BY id DESC LIMIT 100""").fetchall()
    return [{"id": r["id"], "author": r["author"], "provider": r["provider"],
             "content": r["content"], "created_at": r["created_at"],
             "mine": uid is not None and r["user_id"] == uid,
             "edited": bool(r["updated_at"])} for r in rows]


def _create_post(sid, content):
    # 검사 순서는 기존과 동일하게 로그인 → 내용 (비로그인에게 검증 결과를 알려주지 않는다)
    u = _user_by_sid(sid)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    if not content:
        return JSONResponse({"error": "empty"}, status_code=400)
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO posts (author, provider, content, created_at, user_id) VALUES (?, ?, ?, ?, ?)",
            (u["name"], u["provider"], content, _now().isoformat(), u.get("id")))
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
async def update_post(post_id: int, body: PostBody, request: Request):
    return await asyncio.to_thread(
        _update_post, request.cookies.get("session_id"), post_id, body.content)


@router.delete("/api/posts/{post_id}")
def delete_post(post_id: int, request: Request):
    u = _current_user(request)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    with get_conn() as conn:
        err = _post_owner_error(conn, post_id, u.get("id"))
        if err:
            return _owner_error_response(err)
        conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
    return {"ok": True}


# ---- 예측 게임 ----
@router.get("/api/predictions/{year}/{round}", response_model=list[PredictionTally])
def get_predictions(year: int, round: int):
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


def _save_prediction(sid, year, round, driver_name):
    u = _user_by_sid(sid)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    if not driver_name:
        return JSONResponse({"error": "empty"}, status_code=400)
    now = _now().isoformat()
    with get_conn() as conn:
        # 예전에는 아무 문자열이나 저장돼서, 프런트가 렌더링할 때 조용히 버리는
        # 유령 표가 DB에 쌓였다. 실제 그리드에 있는 드라이버만 받는다.
        if not conn.execute("SELECT 1 FROM drivers WHERE driver_name = ?", (driver_name,)).fetchone():
            return JSONResponse({"error": "unknown_driver"}, status_code=400)
        conn.execute("""
            INSERT INTO predictions (user_id, year, round, predicted_winner, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, year, round) DO UPDATE SET
                predicted_winner = excluded.predicted_winner,
                updated_at = excluded.updated_at
        """, (u["id"], year, round, driver_name, now, now))
    return {"ok": True}


@router.post("/api/predictions/{year}/{round}")
async def save_prediction(year: int, round: int, body: PredictionBody, request: Request):
    """현재 사용자의 예측 저장"""
    return await asyncio.to_thread(
        _save_prediction, request.cookies.get("session_id"), year, round, body.driver_name)


@router.get("/api/my-predictions", response_model=list[MyPrediction])
def get_my_predictions(request: Request):
    """현재 사용자의 모든 예측 조회"""
    u = _current_user(request)
    if not u:
        return JSONResponse({"error": "login_required"}, status_code=401)
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT year, round, predicted_winner, updated_at
            FROM predictions
            WHERE user_id = ?
            ORDER BY year DESC, round DESC
        """, (u["id"],)).fetchall()
    return [{"year": r["year"], "round": r["round"],
             "driver": r["predicted_winner"], "updated_at": r["updated_at"]} for r in rows]
