"""테스트 공용 설정.

server.py 는 import 되는 순간 init_db() 실행·일정 API 호출(schedule.py) 등 부수효과가 있다.
테스트가 실제 사용자 데이터나 네트워크를 건드리지 않도록, server 를 import 하기 "전에":

  1) DB 경로를 F1_DB_PATH 로 임시 파일에 고정한다 (db.py 가 이 환경변수를 읽는다).
  2) 임시 작업 디렉터리로 이동한다 → 녹화·캐시 등 나머지 상대경로 I/O도 격리된다.
  3) requests.get/post 를 막는다 → import 시점의 외부 API 호출이 즉시·오프라인으로 끝난다.

이렇게 하면 테스트는 네트워크 없이도, 사용자의 실제 f1_database.db 를 건드리지 않고
항상 동일하게 돌아간다.
"""
import os
import sys
import pathlib
import tempfile

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

# 1)+2) 상대경로 파일 I/O와 DB를 임시 폴더로 격리
#      (StaticFiles가 요구하는 static 폴더도 만들어 둔다)
_WORKDIR = tempfile.mkdtemp(prefix="f1test_")
os.makedirs(os.path.join(_WORKDIR, "static"), exist_ok=True)
os.environ["F1_DB_PATH"] = os.path.join(_WORKDIR, "import_time.db")
os.chdir(_WORKDIR)

# 3) 네트워크 차단 — server import 시점의 외부 호출을 오프라인으로 처리
import requests  # noqa: E402


def _blocked(*args, **kwargs):
    raise RuntimeError("테스트 중에는 실제 네트워크 호출이 차단됩니다")


requests.get = _blocked
requests.post = _blocked
requests.head = _blocked

import db      # noqa: E402
import server  # noqa: E402  (위 준비가 끝난 뒤에 import 해야 한다)


@pytest.fixture
def db_path(tmp_path):
    """테스트마다 새 임시 SQLite 파일 경로."""
    return str(tmp_path / "test.db")


@pytest.fixture
def app_client(monkeypatch, db_path):
    """격리된 임시 DB에 연결된 FastAPI 테스트 클라이언트.

    db.DB_PATH 를 테스트별 임시 파일로 바꾸면 get_conn() 을 쓰는 모든 코드가
    자동으로 그 DB를 본다. (예전에는 server.sqlite3.connect 를 직접 패치해야 했고,
    그래서 community.py 가 자기 sqlite3 로 연 커넥션은 패치를 빠져나갔다.)

    반환: (client, server 모듈)
    """
    from fastapi.testclient import TestClient
    import community

    monkeypatch.setattr(db, "DB_PATH", db_path)
    community._oauth_states.clear()
    community._auth_attempts.clear()
    community._action_attempts.clear()
    server.init_db()            # 임시 DB에 테이블 생성 + 프로필 시드

    # context manager 없이 생성 → startup 이벤트(백그라운드 라이브 엔진 등)를 띄우지 않는다
    client = TestClient(server.app)
    return client, server


def make_user(server, name="테스터"):
    """임시 DB에 사용자 한 명과 유효한 세션을 만들고 (user_id, session_id) 반환."""
    from datetime import datetime, timezone, timedelta
    import community

    now = datetime.now(timezone.utc)
    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO users (google_id, name, picture, created_at) VALUES (?, ?, ?, ?)",
            (f"gid-{name}", name, "", now.isoformat()),
        )
        uid = cur.lastrowid
        sid = f"session-{uid}"
        conn.execute(
            """INSERT INTO sessions (session_id, user_id, provider, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?)""",
            (community._hash_sid(sid), uid, "google", now.isoformat(), (now + timedelta(days=7)).isoformat()),
        )
    return uid, sid


def seed_drivers(*names):
    """임시 DB에 드라이버(+소속팀)를 넣는다.

    예측 API가 '실제 그리드에 있는 드라이버인지' 검사하므로, 예측 테스트는
    이걸로 명단을 먼저 채워야 한다. 테스트에서는 순위 동기화(네트워크)가
    막혀 있어 drivers 표가 비어 있기 때문.
    """
    with db.get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO constructors (team_id, team_name, points) VALUES ('T','팀',0)")
        for i, name in enumerate(names, start=1):
            conn.execute("INSERT OR REPLACE INTO drivers (driver_number, driver_name, team_id, points) "
                         "VALUES (?, ?, 'T', 0)", (i, name))


@pytest.fixture
def race_open(monkeypatch):
    """예측 API가 보는 달력을 고정한다: 2026 시즌 1~3라운드, 시각은 테스트가 정한다.

    R1 2026-03-08 04:00Z · R2 2026-03-15 07:00Z · R3 2026-03-29 05:00Z.
    기본 '지금'은 개막 전(2026-03-01)이라 모든 라운드가 열려 있다. 반환한 함수로 시각을 옮긴다.
    """
    from datetime import datetime, timezone
    import community
    import results

    calendar = {2026: [
        {"round": 1, "name": "Australian Grand Prix", "circuit": "Albert Park Grand Prix Circuit",
         "country": "Australia", "date": "2026-03-08", "time": "04:00:00Z",
         "quali": "2026-03-07T05:00:00Z"},
        {"round": 2, "name": "Chinese Grand Prix", "circuit": "Shanghai International Circuit",
         "country": "China", "date": "2026-03-15", "time": "07:00:00Z"},
        {"round": 3, "name": "Japanese Grand Prix", "circuit": "Suzuka Circuit",
         "country": "Japan", "date": "2026-03-29", "time": "05:00:00Z"},
    ]}
    monkeypatch.setattr(results, "race_calendar", lambda year: calendar.get(year, []))
    clock = {"now": datetime(2026, 3, 1, tzinfo=timezone.utc)}
    monkeypatch.setattr(community, "_now", lambda: clock["now"])

    def set_now(text):
        clock["now"] = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)

    return set_now
