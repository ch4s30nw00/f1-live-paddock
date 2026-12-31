"""공개 운영에 필요한 것들: 이름으로 이메일이 새지 않는지, 도배 방지, 관리자 삭제, 회원 관리 명령."""
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

import community
import db
import manage_users
from conftest import REPO_ROOT, make_user


def _login(client, sid):
    client.cookies.clear()
    client.cookies.set("session_id", sid)


@pytest.fixture
def clock(monkeypatch):
    """community 의 시계. clock["now"] 를 바꿔 시간을 옮긴다(세션 만료 전인 지금부터 시작)."""
    c = {"now": datetime.now(timezone.utc)}
    monkeypatch.setattr(community, "_now", lambda: c["now"])
    return c


# --- 이메일이 이름으로 공개되지 않는다 ------------------------------------------
def test_구글에_이메일_권한을_요청하지_않는다(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setitem(community.OAUTH["google"], "client_id", "cid")
    r = client.get("/auth/google/login", follow_redirects=False)
    scope = parse_qs(urlparse(r.headers["location"]).query)["scope"][0].split()
    assert set(scope) == {"openid", "profile"}


@pytest.mark.parametrize("info, shown", [
    ({"name": "홍길동", "email": "a@example.com"}, "홍길동"),
    ({"email": "a@example.com"}, community.DEFAULT_NAME),
    ({"name": "", "email": "a@example.com"}, community.DEFAULT_NAME),
    ({"name": " a@example.com "}, community.DEFAULT_NAME),       # 이름 칸에 이메일을 적어 둔 계정
])
def test_이메일은_이름으로_쓰지_않는다(info, shown):
    assert community._public_name(info) == shown


class _Reply:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def _callback(client, monkeypatch, info, *, cookie_state="MATCH"):
    monkeypatch.setattr(community.requests, "post", lambda *a, **k: _Reply({"access_token": "t"}))
    monkeypatch.setattr(community.requests, "get", lambda *a, **k: _Reply(info))
    st = community._new_state()
    client.cookies.clear()
    if cookie_state == "MATCH":
        client.cookies.set(community.OAUTH_STATE_COOKIE, st)
    elif cookie_state is not None:
        client.cookies.set(community.OAUTH_STATE_COOKIE, cookie_state)
    return client.get("/auth/google/callback", follow_redirects=False,
                      params={"code": "c", "state": st})


def test_이름_없는_계정으로_로그인해도_이메일이_저장되지_않는다(app_client, monkeypatch):
    client, _ = app_client
    r = _callback(client, monkeypatch, {"id": "g1", "email": "secret@example.com"})
    assert r.headers["location"] == "/?tab=community"
    with db.get_conn() as conn:
        assert [tuple(x) for x in conn.execute("SELECT google_id, name FROM users")] == [("g1", community.DEFAULT_NAME)]


def test_구글_오류_응답으로는_회원을_만들지_않는다(app_client, monkeypatch):
    client, _ = app_client
    r = _callback(client, monkeypatch, {"error": {"code": 401}})
    assert "login_error" in r.headers["location"]
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


# --- OAuth 보안: state 쿠키 바인딩 · 만료 · 상한 · IP 레이트 리밋 -------------
def test_OAuth_로그인은_state_쿠키를_심고_콜백에서_일치해야만_통과한다(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setitem(community.OAUTH["google"], "client_id", "cid")

    r = client.get("/auth/google/login", follow_redirects=False)
    st = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    set_cookie = r.headers["set-cookie"]
    assert f"{community.OAUTH_STATE_COOKIE}={st}" in set_cookie
    assert "httponly" in set_cookie.lower() and "path=/auth/google" in set_cookie.lower()

    # 쿠키 없이 콜백 호출(Login CSRF 시나리오) → 차단
    r_no_cookie = _callback(client, monkeypatch, {"id": "g2", "name": "공격"}, cookie_state=None)
    assert "login_error=google" in r_no_cookie.headers["location"]

    # 다른 브라우저의 state 쿠키 → 차단
    r_wrong = _callback(client, monkeypatch, {"id": "g3", "name": "공격"}, cookie_state="other-state")
    assert "login_error=google" in r_wrong.headers["location"]

    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


def test_만료되었거나_재사용한_OAuth_state는_거부한다(app_client, monkeypatch):
    client, _ = app_client
    now = {"t": 1000.0}
    monkeypatch.setattr(community._time, "time", lambda: now["t"])
    monkeypatch.setattr(community.requests, "post", lambda *a, **k: _Reply({"access_token": "t"}))
    monkeypatch.setattr(community.requests, "get", lambda *a, **k: _Reply({"id": "g1", "name": "유저"}))

    # 유효 기간(10분) 초과 후 콜백 → 다른 로그인이 청소하지 않았어도 거부
    st = community._new_state()
    now["t"] += community.OAUTH_STATE_TTL + 1
    client.cookies.set(community.OAUTH_STATE_COOKIE, st)
    r = client.get("/auth/google/callback", follow_redirects=False, params={"code": "c", "state": st})
    assert "login_error=google" in r.headers["location"]

    # 정상 사용 후 같은 state 재사용(리플레이) → 거부
    st2 = community._new_state()
    client.cookies.set(community.OAUTH_STATE_COOKIE, st2)
    assert client.get("/auth/google/callback", follow_redirects=False,
                      params={"code": "c", "state": st2}).headers["location"] == "/?tab=community"
    client.cookies.set(community.OAUTH_STATE_COOKIE, st2)
    assert "login_error=google" in client.get("/auth/google/callback", follow_redirects=False,
                                              params={"code": "c", "state": st2}).headers["location"]


def test_OAuth_state_개수는_상한을_넘지_않는다(app_client, monkeypatch):
    monkeypatch.setattr(community, "OAUTH_STATE_MAX", 3)
    issued = [community._new_state() for _ in range(5)]
    assert len(community._oauth_states) == 3
    assert issued[0] not in community._oauth_states and issued[1] not in community._oauth_states
    assert all(s in community._oauth_states for s in issued[2:])


def test_OAuth_로그인과_콜백에_IP_레이트_리밋이_적용된다(app_client, monkeypatch):
    client, _ = app_client
    now = {"t": 5000.0}
    monkeypatch.setattr(community._time, "time", lambda: now["t"])
    monkeypatch.setattr(community, "AUTH_RATE_MAX", 3)
    monkeypatch.setitem(community.OAUTH["google"], "client_id", "cid")

    for _ in range(3):
        assert client.get("/auth/google/login", follow_redirects=False).status_code == 307

    blocked = client.get("/auth/google/login", follow_redirects=False)
    assert blocked.status_code == 429 and blocked.json()["error"] == "too_many_requests"
    assert int(blocked.headers["retry-after"]) >= 1

    # 콜백도 같은 IP 제한을 공유
    cb_blocked = client.get("/auth/google/callback", follow_redirects=False, params={"code": "c", "state": "s"})
    assert cb_blocked.status_code == 429

    # 제한 구간(5분)이 지나면 다시 허용
    now["t"] += community.AUTH_RATE_WINDOW + 1
    assert client.get("/auth/google/login", follow_redirects=False).status_code == 307


# --- 도배 방지 ---------------------------------------------------------------
def test_연달아_쓰면_막고_기다리면_풀린다(app_client, clock):
    client, server = app_client
    _login(client, make_user(server)[1])
    assert client.post("/api/posts", json={"content": "1"}).status_code == 200
    clock["now"] += timedelta(seconds=5)
    r = client.post("/api/posts", json={"content": "2"})
    assert (r.status_code, r.json()["error"]) == (429, "too_fast")
    assert 10 <= r.json()["retry_in"] <= 11 and r.headers["retry-after"] == str(r.json()["retry_in"])
    assert len(client.get("/api/posts").json()) == 1           # 막힌 글은 저장되지 않았다

    clock["now"] += timedelta(seconds=r.json()["retry_in"])     # 알려 준 만큼 기다리면 된다
    assert client.post("/api/posts", json={"content": "2"}).status_code == 200


def test_한_시간_한도를_넘기면_막는다(app_client, clock):
    client, server = app_client
    _login(client, make_user(server)[1])
    for i in range(community.POST_PER_HOUR):
        assert client.post("/api/posts", json={"content": str(i)}).status_code == 200
        clock["now"] += timedelta(minutes=1)
    r = client.post("/api/posts", json={"content": "넘침"})
    assert r.status_code == 429
    clock["now"] += timedelta(seconds=r.json()["retry_in"])
    assert client.post("/api/posts", json={"content": "다음"}).status_code == 200


def test_제한은_사람마다_따로다(app_client, clock):
    client, server = app_client
    for name in ("가", "나"):
        _login(client, make_user(server, name)[1])
        assert client.post("/api/posts", json={"content": name}).status_code == 200


# --- 관리자 ------------------------------------------------------------------
def test_관리자는_남의_글을_지울_수_있지만_고칠_수는_없다(app_client):
    client, server = app_client
    _, writer = make_user(server, "글쓴이")
    admin_id, admin = make_user(server, "운영자")
    _login(client, writer)
    pid = client.post("/api/posts", json={"content": "문제 글"}).json()["id"]

    _login(client, admin)
    assert client.get("/api/posts").json()[0]["can_delete"] is False
    assert client.delete(f"/api/posts/{pid}").status_code == 403       # 아직 관리자가 아니다

    assert manage_users.set_admin(admin_id, True)
    assert client.get("/api/me").json()["is_admin"] is True            # 다시 로그인하지 않아도 적용된다
    post = client.get("/api/posts").json()[0]
    assert (post["mine"], post["can_delete"]) == (False, True)
    assert client.put(f"/api/posts/{pid}", json={"content": "바꿈"}).status_code == 403
    assert client.delete(f"/api/posts/{pid}").status_code == 200
    assert client.get("/api/posts").json() == []
    assert client.delete(f"/api/posts/{pid}").status_code == 404


def test_관리자를_해제하면_바로_못_지운다(app_client):
    client, server = app_client
    _, writer = make_user(server, "글쓴이")
    admin_id, admin = make_user(server, "운영자")
    _login(client, writer)
    pid = client.post("/api/posts", json={"content": "글"}).json()["id"]
    manage_users.set_admin(admin_id, True)
    manage_users.set_admin(admin_id, False)
    _login(client, admin)
    assert client.delete(f"/api/posts/{pid}").status_code == 403


def test_비로그인은_지울_수_없다(app_client):
    client, server = app_client
    _login(client, make_user(server)[1])
    pid = client.post("/api/posts", json={"content": "글"}).json()["id"]
    client.cookies.clear()
    assert client.get("/api/posts").json()[0]["can_delete"] is False
    assert client.delete(f"/api/posts/{pid}").status_code == 401


# --- 회원 관리 명령 -----------------------------------------------------------
def test_회원_관리_명령(app_client, capsys):
    client, server = app_client
    uid, sid = make_user(server, "나갈사람")
    other, _ = make_user(server, "남을사람")
    _login(client, sid)
    client.post("/api/posts", json={"content": "글"})
    with db.get_conn() as conn:
        conn.execute("INSERT INTO predictions (user_id, year, round, predicted_winner, created_at, updated_at) "
                     "VALUES (?, 2026, 1, 'X', '', '')", (uid,))

    assert manage_users.main(["admin", str(uid)]) == 0
    assert manage_users.main(["list"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"글 1개\s+\[관리자\] 나갈사람", out) and "모두 2명" in out

    assert manage_users.main(["delete", str(uid)]) == 1                 # --yes 없이는 지우지 않는다
    assert len(manage_users.list_users()) == 2
    assert manage_users.main(["delete", str(uid), "--yes"]) == 0
    assert [u["id"] for u in manage_users.list_users()] == [other]
    assert client.get("/api/posts").json() == [] and client.get("/api/me").json()["logged_in"] is False
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == 0
    assert manage_users.main(["admin", "999"]) == 1                     # 없는 회원


# --- 회원 탈퇴 ---------------------------------------------------------------
def _user_tables(conn):
    """회원 번호가 든 모든 표. 표가 새로 생겨도 탈퇴할 때 빠뜨리지 않게 DB 에서 직접 찾는다."""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return [t for t in tables if any(c[1] == "user_id" for c in conn.execute(f"PRAGMA table_info({t})"))]


def test_탈퇴하면_내_것만_모두_지워진다(app_client, monkeypatch):
    client, server = app_client
    uid, sid = make_user(server, "나갈사람")
    other, other_sid = make_user(server, "남을사람")
    lines = []
    monkeypatch.setattr(community.log, "info", lambda msg, *a: lines.append(msg % a))

    _login(client, other_sid)
    kept = client.post("/api/posts", json={"content": "남는 글"}).json()["id"]
    _login(client, sid)
    gone = client.post("/api/posts", json={"content": "지워질 글"}).json()["id"]
    assert client.post(f"/api/posts/{kept}/comments", json={"content": "지워질 댓글"}).status_code == 200
    assert client.post(f"/api/posts/{kept}/like").status_code == 200
    _login(client, other_sid)
    assert client.post(f"/api/posts/{gone}/comments", json={"content": "글과 함께 지워질 댓글"}).status_code == 200
    now = community._now().isoformat()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO sessions VALUES (?, ?, 'google', ?, '2999-01-01')",
                     (community._hash_sid("other-device"), uid, now))
        for who in (uid, other):
            conn.execute("INSERT INTO predictions (user_id, year, round, predicted_winner, created_at, updated_at) "
                         "VALUES (?, 2026, 1, 'X', '', '')", (who,))
        tables = _user_tables(conn)
        for t in tables:              # 모든 표에 지울 것이 실제로 있어야 이 시험이 뜻이 있다
            assert conn.execute(f"SELECT COUNT(*) FROM {t} WHERE user_id = ?", (uid,)).fetchone()[0], t

    _login(client, sid)
    r = client.delete("/api/me")
    assert r.status_code == 200 and 'session_id=""' in r.headers["set-cookie"]
    for used in (sid, "other-device"):                                  # 다른 기기의 로그인도 풀린다
        _login(client, used)
        assert client.get("/api/me").json()["logged_in"] is False
    with db.get_conn() as conn:
        for t in tables:
            assert conn.execute(f"SELECT COUNT(*) FROM {t} WHERE user_id = ?", (uid,)).fetchone()[0] == 0, t
        assert [r["id"] for r in conn.execute("SELECT id FROM users")] == [other]
        assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == 1
    posts = client.get("/api/posts").json()
    assert [(p["id"], p["likes"], p["comment_count"]) for p in posts] == [(kept, 0, 0)]
    assert client.get(f"/api/posts/{gone}/comments").status_code == 404
    assert any(f"회원 {uid}번 탈퇴" in x for x in lines) and "나갈사람" not in "".join(lines)


def test_탈퇴는_로그인한_본인만_이_사이트에서만_할_수_있다(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.clear()
    assert client.delete("/api/me").status_code == 401
    _login(client, sid)
    assert client.delete("/api/me", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/me").json()["logged_in"] is True


def test_탈퇴한_뒤_다시_로그인하면_새_회원이다(app_client, monkeypatch):
    client, _ = app_client
    _callback(client, monkeypatch, {"id": "g1", "name": "홍길동"})
    first = client.get("/api/me").json()["id"]
    manage_users.set_admin(first, True)
    assert client.delete("/api/me").status_code == 200
    _callback(client, monkeypatch, {"id": "g1", "name": "홍길동"})
    me = client.get("/api/me").json()
    assert me["logged_in"] and me["id"] != first and me["is_admin"] is False


def test_글을_올리는_사이에_탈퇴하면_주인_없는_글이_남지_않는다(app_client, monkeypatch):
    client, server = app_client
    uid, sid = make_user(server)
    user = community._user_by_sid(sid)
    db.delete_user(uid)
    monkeypatch.setattr(community, "_user_by_sid", lambda _sid: user)       # 로그인을 확인한 직후에 탈퇴한 상황
    assert community._create_post(sid, "늦은 글").status_code == 401
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


def test_탈퇴_버튼은_확인을_받고_지운다():
    code = (REPO_ROOT / "static" / "community.js").read_text(encoding="utf-8")
    assert 'data-action="leave-site"' in code
    leave = re.search(r"async function leaveSite\(\) \{.*?\n\}\n", code, re.S).group(0)
    assert leave.index("askConfirm(") < leave.index("if (!ok) return;") < leave.index("method: 'DELETE'")
    html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    assert "회원 탈퇴" in html.split("<h3>보관과 삭제</h3>")[1].split("</p>")[0]


# --- 안내 문구 ---------------------------------------------------------------
def test_모든_화면_아래에_비공식_안내와_개인정보_링크가_있다():
    html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    core_js = (REPO_ROOT / "static" / "core.js").read_text(encoding="utf-8")
    foot = re.search(r'<footer class="site-foot">(.*?)</footer>', html, re.S).group(1)
    assert "비공식" in foot and 'href="#privacy"' in foot
    assert '<div id="tab-privacy" class="tab-content">' in html and "head === 'privacy'" in core_js


def test_문의_주소는_설정에서_온다(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(community, "CONTACT_EMAIL", "help@example.com")
    assert client.get("/api/auth_status").json()["contact"] == "help@example.com"


def test_좋아요_수정_예측에도_사용자별_레이트_리밋이_적용된다(app_client, race_open, monkeypatch):
    from conftest import seed_drivers

    client, server = app_client
    now = {"t": 9000.0}
    monkeypatch.setattr(community._time, "time", lambda: now["t"])
    monkeypatch.setattr(community, "LIKE_RATE_MAX", 2)
    monkeypatch.setattr(community, "EDIT_RATE_MAX", 2)
    monkeypatch.setattr(community, "PRED_RATE_MAX", 2)
    seed_drivers("Lando Norris", "Max Verstappen")

    _login(client, make_user(server, "연타유저")[1])
    pid = client.post("/api/posts", json={"content": "원본"}).json()["id"]

    # 좋아요 2회 통과 → 3회째 429
    assert client.post(f"/api/posts/{pid}/like").status_code == 200
    assert client.post(f"/api/posts/{pid}/like").status_code == 200
    r_like = client.post(f"/api/posts/{pid}/like")
    assert r_like.status_code == 429 and r_like.json()["error"] == "too_fast" and "retry-after" in r_like.headers

    # 글 수정 2회 통과 → 3회째 429
    assert client.put(f"/api/posts/{pid}", json={"content": "수정1"}).status_code == 200
    assert client.put(f"/api/posts/{pid}", json={"content": "수정2"}).status_code == 200
    assert client.put(f"/api/posts/{pid}", json={"content": "수정3"}).status_code == 429

    # 예측 저장 2회 통과 → 3회째 429
    assert client.post("/api/predictions/2026/1", json={"driver_name": "Lando Norris"}).status_code == 200
    assert client.post("/api/predictions/2026/1", json={"driver_name": "Max Verstappen"}).status_code == 200
    assert client.post("/api/predictions/2026/1", json={"driver_name": "Lando Norris"}).status_code == 429

    # 제한 구간(1분)이 지나면 다시 허용
    now["t"] += 61.0
    assert client.post(f"/api/posts/{pid}/like").status_code == 200
    assert client.put(f"/api/posts/{pid}", json={"content": "수정3"}).status_code == 200
    assert client.post("/api/predictions/2026/1", json={"driver_name": "Lando Norris"}).status_code == 200


def test_feed_status는_관리자만_조회할_수_있다(app_client):
    client, server = app_client
    assert client.get("/api/feed_status").status_code == 401

    uid, sid = make_user(server, "일반유저")
    _login(client, sid)
    assert client.get("/api/feed_status").status_code == 403

    manage_users.set_admin(uid, True)
    assert client.get("/api/feed_status").status_code == 200


def test_운영_기본값에서_API_문서_경로는_비공개다(app_client):
    client, _ = app_client
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path


def test_외부_RSS_링크는_http_https만_허용한다():
    import news
    assert news._safe_http_url("https://www.formula1.com/en/latest/article.html") == "https://www.formula1.com/en/latest/article.html"
    assert news._safe_http_url("http://example.com/a") == "http://example.com/a"
    for bad in ("javascript:alert(1)", "data:text/html,<h1>x</h1>", "vbscript:x", "/relative/path", ""):
        assert news._safe_http_url(bad) == "", bad


def test_개인정보_안내가_회원_번호로_저장하는_것을_모두_적는다(app_client):
    """회원 번호가 든 표가 새로 생기면 안내에도 적어야 한다(여기에 이름을 더하면서 안내를 고친다)."""
    told = {"sessions": "로그인 쿠키", "posts": "작성한 글", "post_comments": "댓글",
            "post_likes": "좋아요", "predictions": "레이스 예측"}
    with db.get_conn() as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        stored = {t for t in tables
                  if any(c[1] == "user_id" for c in conn.execute(f"PRAGMA table_info({t})"))}
    assert stored == set(told)

    html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    listed = html.split("<h3>저장하는 정보</h3>")[1].split("</ul>")[0]
    for table, words in told.items():
        assert words in listed, f"개인정보 안내에 없는 저장 정보: {table}"
