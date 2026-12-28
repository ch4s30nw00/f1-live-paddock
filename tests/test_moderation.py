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


def _callback(client, monkeypatch, info):
    monkeypatch.setattr(community.requests, "post", lambda *a, **k: _Reply({"access_token": "t"}))
    monkeypatch.setattr(community.requests, "get", lambda *a, **k: _Reply(info))
    return client.get("/auth/google/callback", follow_redirects=False,
                      params={"code": "c", "state": community._new_state()})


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
