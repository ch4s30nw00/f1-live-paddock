"""스키마 마이그레이션 테스트.

여기서 확인하려는 것은 "새 DB가 잘 만들어지나"가 아니라, 이미 돌고 있던 DB가
데이터를 잃지 않고 새 스키마로 넘어가는가다. 배포된 서버를 업데이트할 때
실제로 벌어지는 일이 그거라서.
"""
import sqlite3

import pytest

import db
import migrations


def _fresh(path):
    """빈 파일에 마이그레이션만 적용한 DB."""
    with db.get_conn() as conn:
        migrations.run_migrations(conn)


def _tables(conn):
    return {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


def test_빈DB에_전부_적용된다(monkeypatch, db_path):
    monkeypatch.setattr(db, "DB_PATH", db_path)
    _fresh(db_path)
    with db.get_conn() as conn:
        assert _version(conn) == migrations.latest_version()
        assert {"posts", "users", "sessions", "predictions", "drivers", "constructors"} <= _tables(conn)


def test_두번_돌려도_안전하다(monkeypatch, db_path):
    """서버는 부팅할 때마다 run_migrations 를 부른다 — 두 번째부터는 아무 일도 없어야 한다."""
    monkeypatch.setattr(db, "DB_PATH", db_path)
    _fresh(db_path)
    with db.get_conn() as conn:
        conn.execute("INSERT INTO users (google_id, name, picture, created_at) VALUES ('g','유저','','t')")

    with db.get_conn() as conn:
        assert migrations.run_migrations(conn) == migrations.latest_version()
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] == 1


def test_구버전DB가_데이터를_지키며_올라온다(monkeypatch, db_path):
    """user_version=0 + 옛 posts 스키마(user_id·updated_at 없음) + sessions 없음."""
    legacy = sqlite3.connect(db_path)
    legacy.executescript("""
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author TEXT NOT NULL,
            provider TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            google_id TEXT UNIQUE,
            name TEXT NOT NULL,
            picture TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO users (google_id, name, picture, created_at) VALUES ('g1','옛유저','','2025-01-01');
        INSERT INTO posts (author, provider, content, created_at)
            VALUES ('옛유저','google','옛날 글','2025-01-01');
    """)
    legacy.commit()
    assert legacy.execute("PRAGMA user_version").fetchone()[0] == 0
    legacy.close()

    monkeypatch.setattr(db, "DB_PATH", db_path)
    with db.get_conn() as conn:
        migrations.run_migrations(conn)

    with db.get_conn() as conn:
        assert _version(conn) == migrations.latest_version()
        # 옛 데이터 그대로
        row = conn.execute("SELECT author, content, user_id, updated_at FROM posts").fetchone()
        assert row["content"] == "옛날 글"
        assert row["user_id"] is None        # 소유자를 알 수 없는 옛 글 → 수정·삭제 불가
        assert row["updated_at"] is None
        assert conn.execute("SELECT name FROM users").fetchone()["name"] == "옛유저"
        # 새로 생긴 것들
        assert "sessions" in _tables(conn)


def test_중간에_실패하면_전부_롤백된다(monkeypatch, db_path):
    """all-or-nothing: v3 이 터지면 v1·v2 도 적용되지 않은 채로 남아야 한다."""
    monkeypatch.setattr(db, "DB_PATH", db_path)

    def _boom(cur):
        cur.execute("CREATE TABLE 흔적 (x INTEGER)")   # 롤백되어야 할 흔적
        raise sqlite3.OperationalError("일부러 터뜨림")

    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS + [(3, "터지는 것", _boom)])

    with pytest.raises(sqlite3.OperationalError):
        with db.get_conn() as conn:
            migrations.run_migrations(conn)

    with db.get_conn() as conn:
        assert _version(conn) == 0                    # 버전이 오르지 않았다
        assert "흔적" not in _tables(conn)
        assert "posts" not in _tables(conn)           # v1 조차 남지 않았다


def test_이미_최신이면_건너뛴다(monkeypatch, db_path):
    monkeypatch.setattr(db, "DB_PATH", db_path)
    _fresh(db_path)

    def _should_not_run(cur):
        raise AssertionError("이미 적용된 마이그레이션이 다시 실행됐다")

    # 버전 번호는 그대로 두고 실행 내용만 '터지는 함수'로 바꾼다 →
    # 다시 실행되면 테스트가 깨지고, 건너뛰면 통과한다.
    monkeypatch.setattr(
        migrations, "MIGRATIONS",
        [(v, desc, _should_not_run) for v, desc, _ in migrations.MIGRATIONS])
    with db.get_conn() as conn:
        assert migrations.run_migrations(conn) == migrations.latest_version()


def test_이미_채점된_우승자_예측은_항목별_점수로_옮겨진다(monkeypatch, db_path):
    """v10 까지의 DB 에는 합계(points)만 있다. 옮기지 않으면 리더보드의 적중 횟수가 0이 된다."""
    monkeypatch.setattr(db, "DB_PATH", db_path)
    every = migrations.MIGRATIONS
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in every if m[0] <= 9])
    _fresh(db_path)
    with db.get_conn() as conn:
        conn.execute("INSERT INTO users (id, google_id, name, picture, created_at) VALUES (1,'g','유저','','t')")
        conn.executemany("""INSERT INTO predictions (user_id, year, round, predicted_winner, created_at, updated_at, points)
                            VALUES (1, 2026, ?, 'A', 't', 't', ?)""", [(1, 10), (2, 3), (3, None)])
    monkeypatch.setattr(migrations, "MIGRATIONS", every)
    _fresh(db_path)
    with db.get_conn() as conn:
        rows = conn.execute("SELECT points, points_winner, points_pole FROM predictions ORDER BY round").fetchall()
    assert [tuple(r) for r in rows] == [(10, 10, None), (3, 3, None), (None, None, None)]
