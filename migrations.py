"""스키마 버전 관리.

SQLite 의 `PRAGMA user_version` 에 "지금까지 적용된 마이그레이션 번호"를 적어두고,
서버가 뜰 때 아직 적용되지 않은 것만 순서대로 실행한다.

예전 방식과 뭐가 다른가:

    # 전: 스키마를 바꿀 방법이 두 가지뿐이었다
    cursor.execute("DROP TABLE IF EXISTS driver_profiles")      # 데이터를 버리거나
    try:
        cursor.execute("ALTER TABLE posts ADD COLUMN user_id")  # 예외로 이미 있는지 떠보거나
    except sqlite3.OperationalError:
        pass

둘 다 "지금 이 DB가 어느 버전인지" 모르는 채로 매번 추측한다. 사용자 데이터가 든
표(posts/users/predictions)에 컬럼을 하나만 더 붙여도 이 방식으로는 감당이 안 된다.

새 마이그레이션 추가하는 법:

    1. 아래에 _vN_설명(cur) 함수를 쓴다.
    2. MIGRATIONS 리스트 끝에 (N, "한 줄 설명", _vN_설명) 을 추가한다.
    3. 이미 배포된 마이그레이션은 절대 고치지 않는다 — 남의 DB에는 이미 적용돼 있어서
       고쳐봐야 다시 실행되지 않는다. 항상 새 번호를 붙인다.

전부 한 트랜잭션에서 돌기 때문에(SQLite 는 DDL 도 트랜잭션이고 user_version 도
롤백된다), 중간에 하나라도 실패하면 아무것도 적용되지 않은 상태로 되돌아간다.

주의: 표를 통째로 재작성해야 하는 마이그레이션(컬럼 삭제·타입 변경·제약 변경)은
`PRAGMA foreign_keys=OFF` 가 필요한데, 이 PRAGMA 는 트랜잭션 안에서 바뀌지 않는다.
그럴 때는 get_conn() 밖에서 전용 커넥션을 열어 처리해야 한다.
"""


from log_config import get_logger

log = get_logger(__name__)


def _columns(cur, table):
    """표의 컬럼 이름 집합. 예외로 떠보는 대신 이걸로 있는지 확인한다."""
    return {row[1] for row in cur.execute(f"PRAGMA table_info({table})")}


def _v1_baseline(cur):
    """기준선: 지금까지 init_db() 가 즉석에서 만들던 표들을 그대로 정의한다.

    이미 돌고 있던 DB(테이블은 있지만 user_version 이 0)와 빈 DB 양쪽 모두
    같은 상태로 맞추기 위해 전부 IF NOT EXISTS 로 쓴다.
    """
    # constructors / drivers: 외부 API 순위 캐시 (sync_standings 가 주기적으로 갈아끼운다)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS constructors (
        team_id TEXT PRIMARY KEY, team_name TEXT NOT NULL, points INTEGER DEFAULT 0
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS drivers (
        driver_number INTEGER PRIMARY KEY, driver_name TEXT NOT NULL, team_id TEXT, points INTEGER DEFAULT 0,
        FOREIGN KEY (team_id) REFERENCES constructors(team_id)
    )""")

    # posts: 커뮤니티 게시판 (사용자 데이터)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        author TEXT NOT NULL,
        provider TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TEXT NOT NULL,
        user_id INTEGER,
        updated_at TEXT
    )""")
    # 옛 스키마로 만들어진 posts 보정 (user_id: 소유자 판별, updated_at: 수정 표시).
    # 옛 글은 user_id 가 NULL 로 남아 수정·삭제 불가로 취급된다.
    existing = _columns(cur, "posts")
    for name, decl in (("user_id", "user_id INTEGER"), ("updated_at", "updated_at TEXT")):
        if name not in existing:
            cur.execute(f"ALTER TABLE posts ADD COLUMN {decl}")

    # users: OAuth 로그인 사용자
    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        google_id TEXT UNIQUE,
        name TEXT NOT NULL,
        picture TEXT,
        created_at TEXT NOT NULL
    )""")

    # sessions: 로그인 세션. 예전에는 파이썬 dict 에만 있어서 서버를 재시작하면
    # 전원 로그아웃됐고, 워커를 2개 이상 띄우면 요청이 어디로 가느냐에 따라 로그인이 풀렸다.
    cur.execute("""
    CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        provider TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at)")

    # predictions: 예측 게임 (레이스별 우승자 예측, 사용자당 1개)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS predictions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        year INTEGER NOT NULL,
        round INTEGER NOT NULL,
        predicted_winner TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id),
        UNIQUE(user_id, year, round)
    )""")


def _v2_predictions_race_index(cur):
    """레이스별 예측 집계용 인덱스.

    /api/predictions/{year}/{round} 는 year+round 로 거르고 predicted_winner 로 묶는데,
    기존 UNIQUE(user_id, year, round) 인덱스는 선두 컬럼이 user_id 라서 이 쿼리에
    쓰이지 못하고 매번 전체 스캔한다. 세 컬럼을 다 담아 커버링 인덱스로 만든다.
    """
    cur.execute("""
    CREATE INDEX IF NOT EXISTS idx_predictions_race
    ON predictions(year, round, predicted_winner)""")


def _v3_app_meta(cur):
    """앱 상태를 담는 key-value 표.

    drivers/constructors 는 "어느 시즌의 몇 라운드까지 반영된 순위인지"를 스스로
    알지 못한다(순위 캐시일 뿐이라 연도 컬럼이 없다). 예전에는 코드에 2026 이 박혀
    있어서 문제가 안 됐지만, 시즌이 바뀌면 화면 제목·오프시즌 판정·결과 탭 연도
    목록이 전부 이 값을 필요로 한다. 순위를 동기화할 때 같은 트랜잭션에서 함께 적는다.
    """
    cur.execute("""
    CREATE TABLE IF NOT EXISTS app_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""")


def _v4_driver_id(cur):
    """drivers 에 Jolpica driverId 컬럼.

    드라이버 상세 페이지는 외부 API를 driverId("antonelli", "max_verstappen")로 조회한다.
    카 넘버는 시즌마다 바뀔 수 있고(챔피언의 1번) 이름은 표기가 출처마다 달라서 키로 못 쓴다.
    drivers 는 순위를 동기화할 때마다 다시 채워지는 캐시라, 기존 행은 NULL 로 두면
    다음 동기화에서 채워진다.
    """
    if "driver_id" not in _columns(cur, "drivers"):
        cur.execute("ALTER TABLE drivers ADD COLUMN driver_id TEXT")


def _v5_wins_podiums(cur):
    """drivers / constructors 에 시즌 우승·포디움 횟수.

    NULL 은 '0회'가 아니라 '아직 모름'이다 — 포디움은 순위 응답에 없어 레이스 결과를
    따로 세야 하는데, 그 조회가 실패한 동기화에서는 값을 비워 두고 화면이 '–'로 보여준다.
    """
    for table in ("drivers", "constructors"):
        existing = _columns(cur, table)
        for name in ("wins", "podiums"):
            if name not in existing:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {name} INTEGER")


def _v6_prediction_points(cur):
    """predictions 에 채점 결과(points).

    NULL = 아직 채점 전(레이스가 안 끝났거나 결과를 못 받음), 0 = 채점했고 빗나감.
    리더보드를 매번 결과 캐시에서 다시 계산하지 않고 DB에 적어 두는 이유: 결과 캐시는
    지워져도 되는 파일이지만 점수는 사용자 데이터라 캐시와 운명을 같이하면 안 된다.
    """
    if "points" not in _columns(cur, "predictions"):
        cur.execute("ALTER TABLE predictions ADD COLUMN points INTEGER")


def _v7_user_admin(cur):
    """users.is_admin: 다른 사람의 글을 지울 수 있는 관리자. 지정은 manage_users.py 로만 한다."""
    if "is_admin" not in _columns(cur, "users"):
        cur.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")


def _v8_post_comments_and_likes(cur):
    """게시글 댓글(post_comments)과 좋아요(post_likes)."""
    cur.execute("""
    CREATE TABLE IF NOT EXISTS post_comments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        author TEXT NOT NULL,
        provider TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""")
    cur.execute("""
    CREATE INDEX IF NOT EXISTS idx_post_comments_post
    ON post_comments(post_id, id)""")
    cur.execute("""
    CREATE INDEX IF NOT EXISTS idx_post_comments_user_time
    ON post_comments(user_id, created_at)""")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS post_likes (
        post_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (post_id, user_id),
        FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""")


def _v9_driver_photos(cur):
    """시즌별 자동 수집 드라이버 프로필 사진(OpenF1 headshot_url).

    driver_id 기준으로 저장해 새 시즌(2027+)에서 카 넘버가 바뀌거나 이적·신인이
    생겨도 자동으로 사진이 갱신되고, 과거 시즌·은퇴 드라이버 사진도 함께 유지된다.
    """
    cur.execute("""
    CREATE TABLE IF NOT EXISTS driver_photos (
        driver_id TEXT NOT NULL,
        season INTEGER NOT NULL,
        image_url TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (driver_id, season)
    )""")
    cur.execute("""
    CREATE INDEX IF NOT EXISTS idx_driver_photos_driver
    ON driver_photos(driver_id, season DESC)""")


def _v10_prediction_extras(cur):
    """predictions 에 2위·3위·폴(퀄리파잉 1위) 예측. NULL = 고르지 않음(우승자만 예측)."""
    have = _columns(cur, "predictions")
    for col in ("predicted_p2", "predicted_p3", "predicted_pole"):
        if col not in have:
            cur.execute(f"ALTER TABLE predictions ADD COLUMN {col} TEXT")


def _v11_prediction_part_points(cur):
    """predictions 에 항목별 점수. points 는 이들의 합(+ 포디움 완전 적중 보너스).

    NULL = 그 항목을 고르지 않았거나 아직 채점 전. 합계만으로는 '우승자를 맞혔는지'를 알 수
    없어서(10점은 여러 조합으로 나온다) 따로 적는다. 예전 예측은 우승자만 있었으므로 그대로 옮긴다.
    """
    have = _columns(cur, "predictions")
    for col in ("points_winner", "points_p2", "points_p3", "points_pole"):
        if col not in have:
            cur.execute(f"ALTER TABLE predictions ADD COLUMN {col} INTEGER")
    cur.execute("UPDATE predictions SET points_winner = points WHERE points_winner IS NULL")


# (버전, 설명, 실행함수) — 순서대로 적용된다. 기존 항목 수정 금지, 추가만.
MIGRATIONS = [
    (1, "기준선: 순위·게시판·사용자·예측 표 + 세션 표 도입", _v1_baseline),
    (2, "predictions 레이스별 집계용 커버링 인덱스", _v2_predictions_race_index),
    (3, "app_meta: 순위가 어느 시즌·라운드 것인지 기록", _v3_app_meta),
    (4, "drivers.driver_id: 드라이버 상세 조회용 Jolpica ID", _v4_driver_id),
    (5, "drivers/constructors 에 시즌 우승·포디움 횟수", _v5_wins_podiums),
    (6, "predictions.points: 예측 채점 결과", _v6_prediction_points),
    (7, "users.is_admin: 게시글을 관리하는 관리자", _v7_user_admin),
    (8, "post_comments / post_likes: 게시글 댓글과 좋아요", _v8_post_comments_and_likes),
    (9, "driver_photos: 시즌별 자동 수집 드라이버 프로필 사진", _v9_driver_photos),
    (10, "predictions: 2위·3위·폴 예측", _v10_prediction_extras),
    (11, "predictions: 항목별 점수", _v11_prediction_part_points),
]

def latest_version():
    return MIGRATIONS[-1][0] if MIGRATIONS else 0


def run_migrations(conn):
    """아직 적용되지 않은 마이그레이션을 순서대로 실행하고 최종 버전을 반환."""
    cur = conn.cursor()
    current = cur.execute("PRAGMA user_version").fetchone()[0]
    latest = latest_version()
    if current >= latest:
        return current          # 이미 최신 — 할 일 없음

    for version, desc, apply in MIGRATIONS:
        if version <= current:
            continue
        apply(cur)
        # user_version 은 파라미터 바인딩이 안 되지만, 값은 이 파일이 정하는 정수라 안전하다
        cur.execute(f"PRAGMA user_version = {int(version)}")
        log.info("마이그레이션 v%d 적용 — %s", version, desc)

    log.info("스키마 버전 %d → %d", current, latest)
    return latest
