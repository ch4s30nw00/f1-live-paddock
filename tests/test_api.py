"""API 통합 테스트 (격리된 임시 DB + FastAPI TestClient).

게시판 CRUD의 '소유자 검증'과 예측 게임의 '업서트(재투표)' 처럼, 이 프로젝트의
핵심 서버 로직이 실제 HTTP 요청으로 올바르게 동작하는지 확인한다.
"""
import pytest

import standings
from conftest import make_user, seed_drivers


# --- 순위 API 스모크 테스트 --------------------------------------------------
def test_constructor_standings_리스트_반환(app_client):
    client, _ = app_client
    r = client.get("/api/standings/constructors")
    assert r.status_code == 200
    assert isinstance(r.json(), list)


# --- 게시판: 인증 ------------------------------------------------------------
def test_글작성_로그인필요(app_client):
    client, _ = app_client
    r = client.post("/api/posts", json={"content": "안녕하세요"})
    assert r.status_code == 401
    assert r.json()["error"] == "login_required"


def test_빈내용은_거부(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)
    r = client.post("/api/posts", json={"content": "   "})   # 공백뿐
    assert r.status_code == 400
    assert r.json()["error"] == "empty"


# --- 게시판: 작성 & 조회 -----------------------------------------------------
def test_작성한_글이_목록에_나온다(app_client):
    client, server = app_client
    _, sid = make_user(server, "글쓴이")
    client.cookies.set("session_id", sid)

    r = client.post("/api/posts", json={"content": "첫 글입니다"})
    assert r.status_code == 200
    post_id = r.json()["id"]

    r = client.get("/api/posts")
    assert r.status_code == 200
    posts = r.json()
    assert len(posts) == 1
    assert posts[0]["id"] == post_id
    assert posts[0]["content"] == "첫 글입니다"
    assert posts[0]["author"] == "글쓴이"
    assert posts[0]["mine"] is True        # 작성자 본인이 조회하면 mine=True
    assert posts[0]["edited"] is False


def test_로그인안하면_mine은_false(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)
    client.post("/api/posts", json={"content": "공개 글"})

    client.cookies.clear()                 # 로그아웃 상태로 목록 조회
    posts = client.get("/api/posts").json()
    assert posts[0]["mine"] is False


# --- 게시판: 수정 (소유자만) -------------------------------------------------
def test_작성자는_자기글_수정가능(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)
    post_id = client.post("/api/posts", json={"content": "원본"}).json()["id"]

    r = client.put(f"/api/posts/{post_id}", json={"content": "수정됨"})
    assert r.status_code == 200

    posts = client.get("/api/posts").json()
    assert posts[0]["content"] == "수정됨"
    assert posts[0]["edited"] is True      # updated_at 이 채워지면 edited=True


def test_남의글은_수정_불가_403(app_client):
    client, server = app_client
    # 사용자 A가 글 작성
    _, sid_a = make_user(server, "작성자A")
    client.cookies.set("session_id", sid_a)
    post_id = client.post("/api/posts", json={"content": "A의 글"}).json()["id"]

    # 사용자 B가 수정 시도 → 403
    _, sid_b = make_user(server, "침입자B")
    client.cookies.set("session_id", sid_b)
    r = client.put(f"/api/posts/{post_id}", json={"content": "해킹"})
    assert r.status_code == 403
    assert r.json()["error"] == "forbidden"

    # 원본은 그대로여야 한다
    client.cookies.set("session_id", sid_a)
    assert client.get("/api/posts").json()[0]["content"] == "A의 글"


def test_없는글_수정은_404(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)
    r = client.put("/api/posts/99999", json={"content": "유령"})
    assert r.status_code == 404
    assert r.json()["error"] == "not_found"


# --- 게시판: 삭제 (소유자만) -------------------------------------------------
def test_작성자는_자기글_삭제가능(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)
    post_id = client.post("/api/posts", json={"content": "지울 글"}).json()["id"]

    r = client.delete(f"/api/posts/{post_id}")
    assert r.status_code == 200
    assert client.get("/api/posts").json() == []      # 목록에서 사라짐


def test_남의글은_삭제_불가_403(app_client):
    client, server = app_client
    _, sid_a = make_user(server, "작성자A")
    client.cookies.set("session_id", sid_a)
    post_id = client.post("/api/posts", json={"content": "A의 글"}).json()["id"]

    _, sid_b = make_user(server, "침입자B")
    client.cookies.set("session_id", sid_b)
    r = client.delete(f"/api/posts/{post_id}")
    assert r.status_code == 403

    client.cookies.set("session_id", sid_a)
    assert len(client.get("/api/posts").json()) == 1   # 여전히 존재


# --- 예측 게임: 저장 & 업서트(재투표) ---------------------------------------
def test_예측_저장하고_집계된다(app_client, race_open):
    client, server = app_client
    _, sid = make_user(server)
    seed_drivers("Lando Norris")
    client.cookies.set("session_id", sid)

    r = client.post("/api/predictions/2026/1", json={"driver_name": "Lando Norris"})
    assert r.status_code == 200

    tally = client.get("/api/predictions/2026/1").json()
    assert tally == [{"driver": "Lando Norris", "votes": 1}]


def test_재투표는_새_행이_아니라_갱신(app_client, race_open):
    """같은 레이스에 다시 투표하면 표가 늘지 않고 예측만 바뀌어야 한다 (UNIQUE 업서트)."""
    client, server = app_client
    _, sid = make_user(server)
    seed_drivers("Max Verstappen", "Lando Norris")
    client.cookies.set("session_id", sid)

    client.post("/api/predictions/2026/1", json={"driver_name": "Max Verstappen"})
    client.post("/api/predictions/2026/1", json={"driver_name": "Lando Norris"})  # 마음 바꿈

    tally = client.get("/api/predictions/2026/1").json()
    assert tally == [{"driver": "Lando Norris", "votes": 1}]   # 총 1표, 최신 예측만

    mine = client.get("/api/my-predictions").json()
    assert len(mine) == 1
    assert mine[0]["driver"] == "Lando Norris"


def test_예측_로그인필요(app_client):
    client, _ = app_client
    r = client.post("/api/predictions/2026/1", json={"driver_name": "Lando Norris"})
    assert r.status_code == 401


# --- 로그인 세션: DB 영속화 --------------------------------------------------
def test_세션은_서버_재시작후에도_유지된다(app_client):
    """세션이 프로세스 메모리가 아니라 DB에 있는지 확인.

    예전 구조(파이썬 dict)에서는 앱 인스턴스를 새로 만들면 세션이 통째로 날아갔다.
    새 TestClient = 재시작한 서버로 보고, 같은 쿠키가 계속 통해야 한다.
    """
    from fastapi.testclient import TestClient

    client, server = app_client
    _, sid = make_user(server, "재시작유저")
    client.cookies.set("session_id", sid)
    assert client.get("/api/me").json()["logged_in"] is True

    restarted = TestClient(server.app)          # 서버를 다시 띄운 셈
    restarted.cookies.set("session_id", sid)
    me = restarted.get("/api/me").json()
    assert me["logged_in"] is True
    assert me["name"] == "재시작유저"

    # 글쓰기 같은 인증 필요 동작도 그대로 된다
    assert restarted.post("/api/posts", json={"content": "재시작 후에도 로그인 유지"}).status_code == 200


def test_만료된_세션은_거부된다(app_client):
    from datetime import datetime, timezone, timedelta
    import community
    import db

    client, server = app_client
    uid, sid = make_user(server)
    with db.get_conn() as conn:                 # 만료 시각을 과거로 되돌린다
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        conn.execute("UPDATE sessions SET expires_at = ? WHERE session_id = ?",
                     (past, community._hash_sid(sid)))

    client.cookies.set("session_id", sid)
    assert client.get("/api/me").json()["logged_in"] is False
    assert client.post("/api/posts", json={"content": "만료된 세션"}).status_code == 401


def test_로그아웃하면_세션행이_지워진다(app_client):
    import community
    import db

    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)

    assert client.post("/auth/logout").status_code == 200
    with db.get_conn() as conn:
        left = conn.execute("SELECT COUNT(*) c FROM sessions WHERE session_id = ?",
                            (community._hash_sid(sid),)).fetchone()["c"]
    assert left == 0
    assert client.get("/api/me").json()["logged_in"] is False


def test_DB에는_세션_토큰_원문이_아니라_SHA256_해시가_저장된다(app_client):
    import community
    import db

    client, server = app_client
    uid, _ = make_user(server, "해시유저")
    resp = community._finish_login({"id": uid, "provider": "google"})
    cookie_hdr = resp.headers["set-cookie"]
    raw_sid = cookie_hdr.split("session_id=", 1)[1].split(";", 1)[0]

    with db.get_conn() as conn:
        stored = [r["session_id"] for r in conn.execute("SELECT session_id FROM sessions WHERE user_id = ?", (uid,))]
    assert raw_sid not in stored
    assert community._hash_sid(raw_sid) in stored

    # 해시값이 저장돼 있어도 쿠키 원문으로 정상 인증된다
    client.cookies.set("session_id", raw_sid)
    assert client.get("/api/me").json()["logged_in"] is True


def test_알수없는_세션쿠키는_비로그인(app_client):
    client, _ = app_client
    client.cookies.set("session_id", "no-such-session")   # 쿠키 값은 latin-1 만 가능
    assert client.get("/api/me").json()["logged_in"] is False


# --- 요청 본문 검증 (Pydantic) -----------------------------------------------
# 예전에는 await request.json() 으로 직접 파싱해서, 아래 두 경우가 전부 500 이었다.
# (클라이언트 잘못인데 서버 오류로 보고됨) 모델을 선언하면 FastAPI 가 422 로 정리한다.
def test_깨진_JSON은_422(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)

    r = client.post("/api/posts", content="{{{ 깨진 JSON".encode(),
                    headers={"content-type": "application/json"})
    assert r.status_code == 422


def test_dict가_아닌_본문은_422(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)
    assert client.post("/api/posts", json=[1, 2, 3]).status_code == 422


def test_content_타입이_틀리면_422(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)
    assert client.post("/api/posts", json={"content": 12345}).status_code == 422


def test_본문_길이는_1000자로_잘린다(app_client):
    client, server = app_client
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)

    client.post("/api/posts", json={"content": "가" * 1500})
    assert len(client.get("/api/posts").json()[0]["content"]) == 1000


# --- 예측: 실재하는 드라이버만 -----------------------------------------------
def test_그리드에_없는_드라이버는_거부(app_client, race_open):
    """예전에는 아무 문자열이나 저장돼서, 프런트가 조용히 버리는 유령 표가 쌓였다."""
    client, server = app_client
    _, sid = make_user(server)
    seed_drivers("Lando Norris")
    client.cookies.set("session_id", sid)

    r = client.post("/api/predictions/2026/1", json={"driver_name": "홍길동"})
    assert r.status_code == 400
    assert r.json()["error"] == "unknown_driver"
    assert client.get("/api/predictions/2026/1").json() == []   # 저장되지 않았다


def test_로그인_검사가_드라이버_검사보다_먼저(app_client):
    """비로그인 사용자에게는 드라이버 목록의 유효성을 알려주지 않는다."""
    client, _ = app_client
    r = client.post("/api/predictions/2026/1", json={"driver_name": "홍길동"})
    assert r.status_code == 401


# --- 세션 쿠키 Secure 플래그 -------------------------------------------------
def test_https면_Secure쿠키(app_client, monkeypatch):
    import community

    client, server = app_client
    uid, _ = make_user(server, "쿠키유저")
    monkeypatch.setitem(community.OAUTH, "base_url", "https://f1.example.com")
    resp = community._finish_login({"id": uid, "provider": "google"})
    assert "secure" in resp.headers["set-cookie"].lower()


def test_로컬_http면_Secure_없음(app_client, monkeypatch):
    """로컬 개발(http)에서 Secure 를 붙이면 브라우저가 쿠키를 버려 로그인이 안 된다."""
    import community

    client, server = app_client
    uid, _ = make_user(server, "쿠키유저2")
    monkeypatch.setitem(community.OAUTH, "base_url", "http://localhost:8000")
    resp = community._finish_login({"id": uid, "provider": "google"})
    cookie = resp.headers["set-cookie"].lower()
    assert "secure" not in cookie
    assert "httponly" in cookie          # HttpOnly 는 http 에서도 유지된다


# --- 예측 게임: 마감 잠금 ------------------------------------------------------
def _login(client, server, name="테스터"):
    uid, sid = make_user(server, name)
    client.cookies.set("session_id", sid)
    return uid


def test_레이스가_시작하면_예측을_넣을_수_없다(app_client, race_open):
    client, server = app_client
    _login(client, server)
    seed_drivers("Lando Norris", "Max Verstappen")

    race_open("2026-03-08T03:59:59")                       # 시작 1초 전
    assert client.post("/api/predictions/2026/1", json={"driver_name": "Lando Norris"}).status_code == 200

    race_open("2026-03-08T04:00:00")                       # 시작 시각부터 잠긴다
    r = client.post("/api/predictions/2026/1", json={"driver_name": "Max Verstappen"})
    assert r.status_code == 409
    assert r.json() == {"error": "locked", "deadline": "2026-03-08T04:00:00+00:00"}
    # 마감 뒤에는 바꿀 수도 없다 — 처음 예측이 그대로 남는다
    assert client.get("/api/predictions/2026/1").json() == [{"driver": "Lando Norris", "votes": 1}]

    # 다음 라운드는 아직 열려 있다
    assert client.post("/api/predictions/2026/2", json={"driver_name": "Max Verstappen"}).status_code == 200


def test_달력에_없는_레이스는_예측을_받지_않는다(app_client, race_open):
    """마감을 판정할 수 없는 레이스에 예측을 받으면, 결과를 보고 넣는 길이 열린다."""
    client, server = app_client
    _login(client, server)
    seed_drivers("Lando Norris")
    for path in ("/api/predictions/2026/99", "/api/predictions/1999/1"):
        r = client.post(path, json={"driver_name": "Lando Norris"})
        assert (r.status_code, r.json()) == (404, {"error": "unknown_race"})


def test_열린_레이스는_서버가_정한다(app_client, race_open):
    client, _ = app_client
    race = client.get("/api/predictions/open").json()["race"]
    assert (race["year"], race["round"], race["locked"]) == (2026, 1, False)
    assert race["deadline"] == "2026-03-08T04:00:00+00:00" and race["name"] == "Australian Grand Prix"
    assert race["seconds_left"] == 7 * 86400 + 4 * 3600      # 03-01 00:00 → 03-08 04:00 (서버 시계 기준)

    race_open("2026-03-08T05:00:00")                       # 레이스 중: 같은 레이스, 잠김
    race = client.get("/api/predictions/open").json()["race"]
    assert (race["round"], race["locked"], race["seconds_left"]) == (1, True, 0)

    race_open("2026-03-08T07:00:01")                       # 시작 3시간 뒤: 다음 레이스로
    race = client.get("/api/predictions/open").json()["race"]
    assert (race["round"], race["locked"]) == (2, False)

    race_open("2026-12-19T00:00:00")                       # 시즌이 끝났고 다음 시즌 달력은 아직 없다
    assert client.get("/api/predictions/open").json() == {"race": None}


def test_레이스_시작_시각(monkeypatch):
    import results
    races = [{"round": 1, "date": "2026-03-08", "time": "04:00:00Z"},
             {"round": 2, "date": "2026-03-15"},            # 시각을 모르면 그날 0시(일찍 잠그는 쪽)
             {"round": 3, "date": ""}]
    monkeypatch.setattr(results, "race_calendar", lambda year: races)
    assert results.race_start(2026, 1).isoformat() == "2026-03-08T04:00:00+00:00"
    assert results.race_start(2026, 2).isoformat() == "2026-03-15T00:00:00+00:00"
    assert results.race_start(2026, 3) is None and results.race_start(2026, 9) is None


def test_시즌_달력은_한_시간_붙잡고_실패하면_파일_캐시로(monkeypatch):
    import results
    results._calendar_cache.clear()
    calls, files = [], {}
    monkeypatch.setattr(results, "_res_cache_read", lambda name: files.get(name))
    monkeypatch.setattr(results, "_res_cache_write", lambda name, data: files.__setitem__(name, data))

    def fetch(year):
        calls.append(year)
        if year == 2027:
            raise results.JolpicaBusy("429")
        return [{"round": 1, "date": "2026-03-08", "time": "04:00:00Z"}]

    monkeypatch.setattr(results, "_fetch_year_races", fetch)
    assert results.race_calendar(2026)[0]["round"] == 1
    assert results.race_calendar(2026) and calls == [2026]              # 두 번째는 메모리에서
    files["races_2027.json"] = [{"round": 1, "date": "2027-03-14"}]
    assert results.race_calendar(2027) == files["races_2027.json"]      # 실패 → 파일 캐시
    assert results.race_calendar(2027) and calls == [2026, 2027]        # 실패도 다시 나가지 않는다
    results._calendar_cache.clear()


# --- 예측 게임: 2위·3위·폴 -------------------------------------------------------
def _mine(client):
    return {k: v for k, v in client.get("/api/my-predictions").json()[0].items()
            if k in ("driver", "second", "third", "pole")}


@pytest.fixture
def predictor(app_client, race_open):
    client, server = app_client
    seed_drivers("Max Verstappen", "Lando Norris", "George Russell", "Oscar Piastri")
    _, sid = make_user(server)
    client.cookies.set("session_id", sid)

    def post(rnd=1, **body):
        r = client.post(f"/api/predictions/2026/{rnd}", json=body)
        return r.status_code, r.json().get("error")
    return client, post


def test_포디움과_폴까지_예측한다(predictor):
    client, post = predictor
    assert post(driver_name="Max Verstappen", second="Lando Norris", third=" George Russell ",
                pole="Max Verstappen") == (200, None)                    # 우승자와 폴은 같은 사람이어도 된다
    assert _mine(client) == {"driver": "Max Verstappen", "second": "Lando Norris",
                             "third": "George Russell", "pole": "Max Verstappen"}
    # 보내지 않은 항목은 그대로, null 은 지움
    assert post(driver_name="Max Verstappen", third=None) == (200, None)
    assert _mine(client) == {"driver": "Max Verstappen", "second": "Lando Norris", "third": None,
                             "pole": "Max Verstappen"}


def test_우승자만_골라도_된다(predictor):
    client, post = predictor
    assert post(driver_name="Max Verstappen") == (200, None)
    assert _mine(client) == {"driver": "Max Verstappen", "second": None, "third": None, "pole": None}


def test_한_드라이버를_두_자리에_넣을_수_없다(predictor):
    client, post = predictor
    assert post(driver_name="Max Verstappen", second="Max Verstappen") == (400, "duplicate")
    assert post(driver_name="Max Verstappen", second="Lando Norris") == (200, None)
    assert post(driver_name="Lando Norris") == (400, "duplicate")        # 저장해 둔 2위와 겹친다
    assert post(driver_name="Max Verstappen", pole="홍길동") == (400, "unknown_driver")
    assert _mine(client)["driver"] == "Max Verstappen"


def test_폴은_퀄리파잉이_시작하면_먼저_잠긴다(predictor, race_open):
    client, post = predictor
    assert post(driver_name="Max Verstappen", pole="Lando Norris") == (200, None)
    race_open("2026-03-07T05:00:00")                                     # 퀄리파잉 시작
    race = client.get("/api/predictions/open").json()["race"]
    assert (race["locked"], race["pole_locked"], race["pole_seconds_left"]) == (False, True, 0)
    assert race["pole_deadline"] == "2026-03-07T05:00:00+00:00"
    assert post(driver_name="Max Verstappen", pole="Max Verstappen") == (409, "pole_locked")
    assert post(driver_name="Max Verstappen", pole=None) == (409, "pole_locked")
    # 우승·포디움은 아직 바꿀 수 있다(저장해 둔 폴을 그대로 보내도 된다)
    assert post(driver_name="George Russell", second="Oscar Piastri", pole="Lando Norris") == (200, None)
    assert _mine(client) == {"driver": "George Russell", "second": "Oscar Piastri", "third": None, "pole": "Lando Norris"}


def test_퀄리파잉_시각을_모르면_레이스_30시간_전에_잠근다(monkeypatch):
    import results
    races = [{"round": 1, "date": "2026-03-08", "time": "04:00:00Z"},
             {"round": 2, "date": "2026-03-15", "time": "07:00:00Z", "quali": "2026-03-14T07:00:00Z"},
             {"round": 3, "date": "", "quali": ""}]
    monkeypatch.setattr(results, "race_calendar", lambda year: races)
    assert results.quali_start(2026, 1).isoformat() == "2026-03-06T22:00:00+00:00"
    assert results.quali_start(2026, 2).isoformat() == "2026-03-14T07:00:00+00:00"
    assert results.quali_start(2026, 3) is None and results.quali_start(2026, 9) is None
    assert results._utc_text({"date": "2026-03-07"}) == "" and results._utc_text(None) == ""


# --- 예측 게임: 채점과 리더보드 -------------------------------------------------
def _predict(client, server, name, picks):
    """name 사용자가 {라운드: 드라이버} 로 예측한다. user_id 반환."""
    uid = _login(client, server, name)
    for rnd, driver in picks.items():
        assert client.post(f"/api/predictions/2026/{rnd}", json={"driver_name": driver}).status_code == 200
    return uid


ROUNDS = {"1": ["Lando Norris", "Max Verstappen", "George Russell"],
          "2": ["Max Verstappen", "Lando Norris", "Oscar Piastri"]}


def test_채점은_우승_10점_포디움_3점(app_client, race_open):
    import community
    client, server = app_client
    seed_drivers("Lando Norris", "Max Verstappen", "George Russell", "Oscar Piastri", "Lewis Hamilton")
    _predict(client, server, "가", {1: "Lando Norris", 2: "Lando Norris", 3: "Lando Norris"})
    _predict(client, server, "나", {1: "Lewis Hamilton", 2: "Oscar Piastri"})

    assert community.score_predictions(2026, ROUNDS) == 4          # 3라운드는 결과가 없어 채점 안 함
    mine = {p["round"]: p["points"] for p in client.get("/api/my-predictions").json()}   # '나'로 로그인돼 있다
    assert mine == {1: 0, 2: 3}

    client.cookies.set("session_id", "session-1")                  # '가'의 기록
    mine = {p["round"]: p["points"] for p in client.get("/api/my-predictions").json()}
    assert mine == {1: 10, 2: 3, 3: None}                          # None = 채점 전

    assert community.score_predictions(2026, ROUNDS) == 0          # 다시 채점해도 바뀌는 게 없다


def test_결과가_바뀌면_다시_채점한다(app_client, race_open):
    """레이스 뒤 실격으로 우승자가 바뀌면 점수도 따라 바뀐다."""
    import community
    client, server = app_client
    seed_drivers("Lando Norris", "Max Verstappen")
    _predict(client, server, "가", {1: "Max Verstappen"})
    community.score_predictions(2026, {"1": ["Lando Norris", "Max Verstappen", None]})
    assert client.get("/api/my-predictions").json()[0]["points"] == 3
    assert community.score_predictions(2026, {"1": ["Max Verstappen", None, None]}) == 1
    assert client.get("/api/my-predictions").json()[0]["points"] == 10


def test_우승자를_모르는_라운드는_채점하지_않는다(app_client, race_open):
    import community
    client, server = app_client
    seed_drivers("Lando Norris")
    _predict(client, server, "가", {1: "Lando Norris"})
    assert community.score_predictions(2026, {"1": [None, "Lando Norris", None]}) == 0
    assert client.get("/api/my-predictions").json()[0]["points"] is None


def test_리더보드(app_client, race_open):
    import community
    client, server = app_client
    seed_drivers("Lando Norris", "Max Verstappen", "George Russell", "Oscar Piastri", "Lewis Hamilton")
    _predict(client, server, "가", {1: "Lando Norris", 2: "Max Verstappen"})      # 10 + 10
    _predict(client, server, "나", {1: "Max Verstappen", 2: "Max Verstappen"})    # 3 + 10
    _predict(client, server, "다", {1: "Lando Norris", 2: "Oscar Piastri", 3: "Lando Norris"})   # 10 + 3, R3 채점 전
    _predict(client, server, "라", {1: "Lewis Hamilton"})                         # 0
    _predict(client, server, "마", {3: "Lando Norris"})                           # 채점된 예측 없음 → 빠진다
    community.score_predictions(2026, ROUNDS)

    client.cookies.set("session_id", "session-3")                                # '다'로 본다
    body = client.get("/api/predictions/leaderboard").json()
    assert (body["year"], body["years"], body["players"]) == (2026, [2026], 4)
    assert (body["win_points"], body["podium_points"]) == (10, 3)
    assert [(r["rank"], r["name"], r["points"], r["hits"], r["podiums"], r["played"], r["me"]) for r in body["rows"]] == [
        (1, "가", 20, 2, 0, 2, False),
        (2, "나", 13, 1, 1, 2, False),       # 점수가 같으면 같은 순위, 우승 적중이 많은 쪽이 위
        (2, "다", 13, 1, 1, 2, True),
        (4, "라", 0, 0, 0, 1, False),
    ]
    assert body["me"]["name"] == "다" and body["me"]["rank"] == 2

    client.cookies.clear()                                                       # 로그인 없이도 볼 수 있다
    body = client.get("/api/predictions/leaderboard").json()
    assert len(body["rows"]) == 4 and body["me"] is None


def test_리더보드는_상위권만_주고_내_줄은_따로(app_client, race_open, monkeypatch):
    import community
    monkeypatch.setattr(community, "LEADERBOARD_SIZE", 2)
    client, server = app_client
    seed_drivers("Lando Norris", "Max Verstappen", "Lewis Hamilton")
    _predict(client, server, "가", {1: "Lando Norris"})
    _predict(client, server, "나", {1: "Max Verstappen"})
    _predict(client, server, "다", {1: "Lewis Hamilton"})
    community.score_predictions(2026, ROUNDS)

    body = client.get("/api/predictions/leaderboard").json()                     # '다'로 로그인돼 있다
    assert [r["name"] for r in body["rows"]] == ["가", "나"] and body["players"] == 3
    assert (body["me"]["rank"], body["me"]["points"]) == (3, 0)


def test_채점된_예측이_없으면_빈_리더보드(app_client):
    client, _ = app_client
    body = client.get("/api/predictions/leaderboard").json()
    assert body["rows"] == [] and body["years"] == [] and body["me"] is None


def test_순위_동기화가_예측을_채점한다(app_client, race_open, monkeypatch):
    client, server = app_client
    seed_drivers("Kimi Antonelli")
    _predict(client, server, "가", {1: "Kimi Antonelli"})

    payload = {"MRData": {"StandingsTable": {"StandingsLists": [{"season": "2026", "round": "1", "DriverStandings": [
        {"points": "25", "wins": "1", "Driver": {"driverId": "antonelli", "permanentNumber": "12",
                                                 "givenName": "Kimi", "familyName": "Antonelli"},
         "Constructors": [{"constructorId": "mercedes", "name": "Mercedes"}]}]}]}}}

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return payload

    monkeypatch.setattr(standings.requests, "get", lambda url, **kw: Resp())
    monkeypatch.setattr(standings, "season_round_count", lambda year: 23)
    monkeypatch.setattr(standings, "_fetch_constructor_standings", lambda year, rnd: None)
    monkeypatch.setattr(standings, "season_podiums", lambda year, rnd: {
        "drivers": {}, "teams": {}, "rounds": {"1": ["Kimi Antonelli", None, None]}})
    from datetime import datetime, timezone
    assert standings.sync_standings(now=datetime(2026, 3, 9, tzinfo=timezone.utc)) is True      # 해가 바뀌어도 2026 시즌을 본다
    assert client.get("/api/my-predictions").json()[0]["points"] == 10


def test_라운드별_포디움_이름():
    import results
    race = lambda rnd, given, family: {"round": str(rnd), "Results": [{"Driver": {"givenName": given, "familyName": family}}]}
    by_pos = {1: [race(1, "Lando", "Norris"), race(2, "Max", "Verstappen")],
              2: [race(1, "Max", "Verstappen")], 3: []}
    assert results._podium_rounds(by_pos) == {"1": ["Lando Norris", "Max Verstappen", None],
                                              "2": ["Max Verstappen", None, None]}


# --- 커뮤니티 확장: 페이지네이션 · 좋아요 · 댓글 · 내 예측 그랑프리명 ----------
def test_게시판_페이지네이션(app_client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import community

    client, server = app_client
    now = {"t": datetime.now(timezone.utc)}
    monkeypatch.setattr(community, "_now", lambda: now["t"])
    _login(client, server, "작성자")

    ids = []
    for i in range(5):
        r = client.post("/api/posts", json={"content": f"글 {i}"})
        assert r.status_code == 200
        ids.append(r.json()["id"])
        now["t"] += timedelta(seconds=community.POST_GAP_SEC + 1)

    p1 = client.get("/api/posts?limit=2")
    assert p1.status_code == 200
    assert p1.headers["x-has-more"] == "1" and p1.headers["x-total-count"] == "5"
    b1 = p1.json()
    assert [x["id"] for x in b1] == [ids[4], ids[3]]

    p2 = client.get(f"/api/posts?limit=2&before={b1[-1]['id']}")
    assert p2.headers["x-has-more"] == "1"
    b2 = p2.json()
    assert [x["id"] for x in b2] == [ids[2], ids[1]]

    p3 = client.get(f"/api/posts?limit=2&before={b2[-1]['id']}")
    assert p3.headers["x-has-more"] == "0"
    assert [x["id"] for x in p3.json()] == [ids[0]]


def test_게시글_좋아요_토글(app_client):
    client, server = app_client
    _login(client, server, "글쓴이")
    pid = client.post("/api/posts", json={"content": "좋아요 테스트"}).json()["id"]

    # 비로그인은 401
    client.cookies.clear()
    assert client.post(f"/api/posts/{pid}/like").status_code == 401

    # 로그인 후 토글 ON → OFF
    _login(client, server, "팬")
    r1 = client.post(f"/api/posts/{pid}/like")
    assert r1.status_code == 200 and r1.json() == {"ok": True, "liked": True, "likes": 1}
    post = client.get("/api/posts").json()[0]
    assert (post["likes"], post["liked"]) == (1, True)

    r2 = client.post(f"/api/posts/{pid}/like")
    assert r2.status_code == 200 and r2.json() == {"ok": True, "liked": False, "likes": 0}
    assert client.post("/api/posts/99999/like").status_code == 404


def test_댓글_작성_조회_제한_삭제_연쇄정리(app_client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import community
    import manage_users

    client, server = app_client
    now = {"t": datetime.now(timezone.utc)}
    monkeypatch.setattr(community, "_now", lambda: now["t"])

    _, sid_writer = make_user(server, "글쓴이")
    _, sid_fan = make_user(server, "댓글러")
    admin_id, sid_admin = make_user(server, "관리자")
    manage_users.set_admin(admin_id, True)

    client.cookies.set("session_id", sid_writer)
    pid = client.post("/api/posts", json={"content": "본문"}).json()["id"]

    # 비로그인 댓글 작성 401
    client.cookies.clear()
    assert client.post(f"/api/posts/{pid}/comments", json={"content": "안녕"}).status_code == 401

    # 댓글 작성 + 빈 내용 거부 + 도배 방지
    client.cookies.set("session_id", sid_fan)
    assert client.post(f"/api/posts/{pid}/comments", json={"content": "  "}).status_code == 400
    r = client.post(f"/api/posts/{pid}/comments", json={"content": "첫 댓글"})
    assert r.status_code == 200
    cid1 = r.json()["id"]
    assert client.post(f"/api/posts/{pid}/comments", json={"content": "연타"}).status_code == 429

    now["t"] += timedelta(seconds=community.COMMENT_GAP_SEC + 1)
    cid2 = client.post(f"/api/posts/{pid}/comments", json={"content": "가" * 700}).json()["id"]

    comments = client.get(f"/api/posts/{pid}/comments").json()
    assert len(comments) == 2 and len(comments[1]["content"]) == 500
    assert client.get("/api/posts").json()[0]["comment_count"] == 2

    # 남의 댓글 삭제 불가(403), 관리자는 가능(200)
    client.cookies.set("session_id", sid_writer)
    assert client.delete(f"/api/comments/{cid1}").status_code == 403
    client.cookies.set("session_id", sid_admin)
    assert client.delete(f"/api/comments/{cid1}").status_code == 200

    # 글 삭제 시 남은 댓글과 좋아요도 연쇄 정리
    client.post(f"/api/posts/{pid}/like")
    client.cookies.set("session_id", sid_writer)
    assert client.delete(f"/api/posts/{pid}").status_code == 200
    assert client.get(f"/api/posts/{pid}/comments").status_code == 404
    assert client.delete(f"/api/comments/{cid2}").status_code == 404


def test_내_예측_조회에_캐시된_그랑프리명이_포함된다(app_client, race_open, monkeypatch):
    import community

    client, server = app_client
    seed_drivers("Lando Norris")
    _login(client, server, "예측러")
    assert client.post("/api/predictions/2026/1", json={"driver_name": "Lando Norris"}).status_code == 200
    monkeypatch.setattr(community, "_res_cache_read",
                        lambda name: [{"round": 1, "name": "Australian Grand Prix"}] if name == "races_2026.json" else None)
    mine = client.get("/api/my-predictions").json()
    assert mine[0]["race_name"] == "Australian Grand Prix"


def test_게시판_검색과_인기순_정렬(app_client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import community

    client, server = app_client
    now = {"t": datetime.now(timezone.utc)}
    monkeypatch.setattr(community, "_now", lambda: now["t"])

    _, sid_a = make_user(server, "맥스팬")
    _, sid_b = make_user(server, "랜도팬")
    _, sid_c = make_user(server, "샤를팬")

    client.cookies.set("session_id", sid_a)
    p1 = client.post("/api/posts", json={"content": "모나코 예선 대박"}).json()["id"]
    now["t"] += timedelta(seconds=community.POST_GAP_SEC + 1)
    p2 = client.post("/api/posts", json={"content": "100% 비 예보 실화냐"}).json()["id"]

    client.cookies.set("session_id", sid_b)
    p3 = client.post("/api/posts", json={"content": "모나코 레이스 기대됨"}).json()["id"]

    # p1 에 좋아요 2개, p3 에 좋아요 1개 → 인기순: p1, p3, p2
    for sid in (sid_b, sid_c):
        client.cookies.set("session_id", sid)
        client.post(f"/api/posts/{p1}/like")
    client.cookies.set("session_id", sid_a)
    client.post(f"/api/posts/{p3}/like")

    # 내용 검색 + 작성자 검색
    r_q = client.get("/api/posts", params={"q": "모나코"})
    assert [x["id"] for x in r_q.json()] == [p3, p1]
    assert r_q.headers["x-total-count"] == "2"
    assert [x["id"] for x in client.get("/api/posts", params={"q": "랜도팬"}).json()] == [p3]
    # % 와일드카드 이스케이프 확인 — "100%" 는 p2 만 매칭되어야 한다
    assert [x["id"] for x in client.get("/api/posts", params={"q": "100%"}).json()] == [p2]

    # 인기순 정렬 + offset 페이지네이션
    pop1 = client.get("/api/posts", params={"sort": "popular", "limit": 2})
    assert [x["id"] for x in pop1.json()] == [p1, p3]
    assert pop1.headers["x-has-more"] == "1"
    pop2 = client.get("/api/posts", params={"sort": "popular", "limit": 2, "offset": 2})
    assert [x["id"] for x in pop2.json()] == [p2]
    assert pop2.headers["x-has-more"] == "0"


# --- 예측 게임: 2위·3위·폴 채점 ----------------------------------------------------
@pytest.mark.parametrize("picks, parts, total", [
    ({"winner": "A", "second": "B", "third": "C", "pole": "P"}, (10, 5, 5, 5), 30),      # 전부 적중 + 보너스 5
    ({"winner": "A", "second": "C", "third": "B", "pole": "X"}, (10, 3, 3, 0), 16),      # 자리가 바뀌면 3점씩
    ({"winner": "B", "second": "A", "third": "X"}, (3, 3, 0, None), 6),
    ({"winner": "A"}, (10, None, None, None), 10),                                        # 우승자만 고른 예전 방식
    ({"winner": "X", "pole": "P"}, (0, None, None, 5), 5),
])
def test_항목별_채점(picks, parts, total):
    import community
    s = community._score_pick(picks, ["A", "B", "C"], "P")
    assert (s["winner"], s["second"], s["third"], s["pole"]) == parts and s["total"] == total


def test_결과를_모르는_자리는_보너스도_없다():
    import community
    s = community._score_pick({"winner": "A", "second": "B"}, ["A", "B", None], None)
    assert s["total"] == 15 and s["third"] is None


def test_폴_결과를_못_받아도_나머지는_채점하고_나중에_더한다(predictor):
    import community
    client, post = predictor
    post(driver_name="Lando Norris", second="Max Verstappen", third="George Russell", pole="Oscar Piastri")
    assert community.score_predictions(2026, ROUNDS, None) == 1
    p = client.get("/api/my-predictions").json()[0]
    assert (p["points"], p["parts"]) == (25, {"winner": 10, "second": 5, "third": 5, "pole": None, "bonus": 5})
    assert community.score_predictions(2026, ROUNDS, {"1": "Oscar Piastri"}) == 1
    assert client.get("/api/my-predictions").json()[0]["points"] == 30
    assert community.score_predictions(2026, ROUNDS, None) == 0          # 다시 실패해도 매긴 폴 점수는 남는다
    row = client.get("/api/predictions/leaderboard").json()["rows"][0]
    assert (row["points"], row["hits"], row["podiums"], row["poles"]) == (30, 1, 2, 1)


def test_합계가_10점이어도_우승자를_못_맞혔으면_적중이_아니다(predictor):
    import community
    client, post = predictor
    post(driver_name="Oscar Piastri", second="Max Verstappen", third=None, pole="Lando Norris")
    community.score_predictions(2026, ROUNDS, {"1": "Lando Norris"})
    body = client.get("/api/predictions/leaderboard").json()
    assert (body["rows"][0]["points"], body["rows"][0]["hits"], body["rows"][0]["poles"]) == (10, 0, 1)
    assert (body["exact_points"], body["pole_points"], body["perfect_bonus"]) == (5, 5, 5)


def test_퀄리파잉_1위는_라운드마다_한_번만_받는다(monkeypatch):
    import results
    files, calls = {}, []
    monkeypatch.setattr(results, "_res_cache_read", lambda name: files.get(name))
    monkeypatch.setattr(results, "_res_cache_write", lambda name, data: files.__setitem__(name, data))
    race = {"round": "1", "QualifyingResults": [{"position": "1", "Driver": {"givenName": "Lando", "familyName": "Norris"}}]}

    def fake(path):
        calls.append(path)
        if len(calls) == 1:
            raise results.JolpicaBusy("429")
        return {"RaceTable": {"Races": [race, {"round": "2"}]}}

    monkeypatch.setattr(results, "_jolpi", fake)
    assert results.season_poles(2026, 1) is None and files == {}         # 실패는 저장하지 않는다
    assert results.season_poles(2026, 1) == {"1": "Lando Norris"}
    assert results.season_poles(2026, 1) == {"1": "Lando Norris"} and len(calls) == 2
    results.season_poles(2026, 2)
    assert len(calls) == 3


@pytest.mark.parametrize("method, url", [
    ("get", "/api/posts?before={n}"),
    ("get", "/api/posts?sort=popular&offset={n}"),
    ("put", "/api/posts/{n}"),
    ("delete", "/api/posts/{n}"),
    ("post", "/api/posts/{n}/like"),
    ("get", "/api/posts/{n}/comments"),
    ("post", "/api/posts/{n}/comments"),
    ("delete", "/api/comments/{n}"),
    ("get", "/api/predictions/{n}/1"),
    ("get", "/api/predictions/2026/{n}"),
    ("post", "/api/predictions/2026/{n}"),
])
def test_DB가_담지_못하는_큰_번호는_서버_오류_대신_거절한다(app_client, method, url):
    client, server = app_client
    _login(client, server)
    body = {"json": {"content": "글", "driver_name": "Lando Norris"}} if method in ("put", "post") else {}

    def ask(n):
        return getattr(client, method)(url.format(n=n), **body).status_code

    assert ask(2**63) == 422 and ask(-1) == 422
    assert ask(2**63 - 1) in (200, 404, 409)              # 담을 수 있는 가장 큰 수는 평소대로 답한다
