"""SQLite 접근 계층.

앱 전체가 이 모듈의 get_conn() 으로만 DB를 연다. 예전에는 12곳에서 각자
sqlite3.connect("f1_database.db") 를 호출했고, 그래서 아래 문제들이 있었다.

  - 경로가 상대경로였다 → 실행 위치(CWD)가 다르면 엉뚱한 곳에 빈 DB가 생겼다.
    이제 모듈 기준 절대경로로 고정하고, 테스트·배포는 F1_DB_PATH 로 덮어쓴다.
  - conn.close() 가 평문 호출이었다 → 중간에 예외가 나면 닫히지 않고, 커밋 안 된
    쓰기 트랜잭션이 파일 잠금을 쥔 채 남았다. 이제 with 블록을 벗어나면
    커밋/롤백 후 반드시 닫힌다.
  - WAL 이 아니어서 쓰기가 읽기를 막았다 ("database is locked").
  - FK 선언은 있었지만 SQLite 는 커넥션마다 켜 줘야 실제로 강제된다.
"""
import os
import sqlite3
from contextlib import contextmanager

# 실행 위치와 무관하게 항상 같은 파일을 연다. 테스트는 임시 경로를, 배포는
# 마운트된 볼륨 경로를 F1_DB_PATH 로 주입하면 된다.
DB_PATH = os.environ.get("F1_DB_PATH") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "f1_database.db"
)


@contextmanager
def get_conn(write=False):
    """커밋·롤백·close 가 보장되는 DB 커넥션.

        with get_conn() as conn:
            conn.execute(...)      # 블록을 정상적으로 벗어나면 자동 커밋
                                   # 예외가 나면 롤백 후 그대로 전파

    트랜잭션을 BEGIN 으로 직접 여는 이유:
    파이썬 sqlite3 의 기본 모드(isolation_level="")는 INSERT/UPDATE/DELETE 앞에서만
    트랜잭션을 자동으로 열고, CREATE TABLE 같은 DDL 은 autocommit 으로 그냥 통과시킨다.
    그래서 스키마 마이그레이션이 중간에 실패해도 앞서 만든 표는 이미 커밋돼 남아버린다.
    isolation_level=None 으로 자동 개입을 끄고 BEGIN 을 명시하면 DDL 도 함께 롤백된다.

    write=True 면 시작할 때 쓰기 잠금을 잡는다. '읽어서 확인한 뒤 쓰기'를 하는 곳에 쓴다 —
    그러지 않으면 동시에 온 두 요청이 둘 다 확인을 통과한 뒤 둘 다 쓴다.
    """
    # isolation_level=None → 파이썬이 트랜잭션에 끼어들지 않는다(아래에서 직접 연다)
    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    conn.row_factory = sqlite3.Row          # r[0] 대신 r["driver_name"] 으로 읽는다
    # PRAGMA 는 트랜잭션 밖에서 실행해야 한다 (특히 journal_mode)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    # DEFERRED(기본) — 실제 읽기/쓰기 시점에 잠금을 잡는다. IMMEDIATE — 쓰기 잠금을 바로 잡는다
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    except Exception:
        conn.close()
        raise
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


# ---- app_meta: 앱 상태 key-value (표는 migrations v3 가 만든다) ----
def meta_all(conn):
    """app_meta 전체를 dict 로. 값은 전부 문자열이다."""
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM app_meta")}


def meta_set(conn, key, value):
    """값을 적는다. None 이면 그 키를 지운다(모르는 값을 옛 값으로 남겨두지 않기 위해)."""
    if value is None:
        conn.execute("DELETE FROM app_meta WHERE key = ?", (key,))
    else:
        conn.execute("""
            INSERT INTO app_meta (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (key, str(value)))


def stored_season(conn):
    """app_meta 에 적힌 순위 시즌 정보 → (year, round, total_rounds). 모르는 값은 None."""
    meta = meta_all(conn)

    def num(key):
        try:
            return int(meta[key])
        except (KeyError, ValueError):
            return None

    return num("standings_year"), num("standings_round"), num("season_rounds")
