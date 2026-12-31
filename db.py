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
import re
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


# ---- 회원 삭제 (화면의 '회원 탈퇴'와 manage_users.py 공용) ----
def delete_user(user_id):
    """회원과 그 사람이 남긴 것을 모두 지운다. 그런 회원이 없으면 None, 있으면 지운 글 수.

    글을 지우면 거기 달린 다른 사람의 댓글·좋아요도 함께 지워진다(ON DELETE CASCADE).
    한 트랜잭션이라 중간에 실패하면 하나도 지워지지 않는다.
    """
    with get_conn(write=True) as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
            return None
        for table in ("sessions", "predictions", "post_comments", "post_likes"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        posts = conn.execute("DELETE FROM posts WHERE user_id = ?", (user_id,)).rowcount
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return posts


# ---- 드라이버 프로필·사진 조회 (standings · drivers · teams · schedule 공용) ----
DEFAULT_DRIVER_IMAGE = "/static/images/default.svg"
_PHOTO_URL_BAD = re.compile(r"[\s<>\"']")
_F1_THUMB_RE = re.compile(r"\.transform/1col/image\.(png|jpg|jpeg|webp)$", re.I)


def safe_photo_url(url):
    """저장·표시 가능한 드라이버 사진 주소만 통과시키고 1col 썸네일은 2col 로 높인다."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not u or _PHOTO_URL_BAD.search(u):
        return None
    if not (u.startswith("https://") or (u.startswith("/") and not u.startswith("//"))):
        return None
    if ("media.formula1.com/" in u or "www.formula1.com/" in u) and _F1_THUMB_RE.search(u):
        u = _F1_THUMB_RE.sub(r".transform/2col/image.\1", u)
    return u


def driver_profile_index(conn):
    """driver_profiles 를 (driver_id 기준 dict, 구형 #번호 기준 dict) 로 읽는다."""
    by_id, by_num = {}, {}
    rows = conn.execute(
        "SELECT driver_id, driver_number, image_url, car_model, career_bio, season FROM driver_profiles"
    ).fetchall()
    for r in rows:
        item = dict(r)
        if item["driver_id"].startswith("#"):
            if item["driver_number"] is not None:
                by_num[item["driver_number"]] = item
        else:
            by_id[item["driver_id"]] = item
    return by_id, by_num


def lookup_driver_profile(by_id, by_num, driver_id, driver_number=None):
    """driver_id 가 우선. driver_id 없는 구형 픽스처 행만 번호로 보조 매칭한다."""
    if driver_id and driver_id in by_id:
        return by_id[driver_id]
    if driver_number is not None and driver_number in by_num:
        return by_num[driver_number]
    return None


def resolve_driver_photos(conn, driver_ids, season=None, numbers=None):
    """여러 driver_id 의 프로필 사진 URL 을 우선순위에 따라 한 번에 결정한다.

    우선순위:
      1) 해당 시즌(season)에 정확히 일치하는 로컬 큐레이션 프로필(driver_profiles)
      2) 해당 시즌에 OpenF1 에서 자동 수집한 사진(driver_photos) → 내년(2027+) 새 유니폼·신인 자동 반영
      3) 같은 driver_id 의 가장 최근 시즌 OpenF1 사진 → 과거·은퇴 드라이버 및 개막 직전 안전망
      4) 이전 시즌 로컬 프로필(같은 driver_id) → 외부 API 장애 시 안전망
      5) 기본 실루엣(/static/images/default.svg)
    """
    ids = [did for did in dict.fromkeys(driver_ids) if did]
    cur_year = season if season is not None else stored_season(conn)[0]
    by_id, by_num = driver_profile_index(conn)

    season_photos = {}
    latest_photos = {}
    if ids:
        marks = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT driver_id, season, image_url FROM driver_photos "
            f"WHERE driver_id IN ({marks}) ORDER BY season DESC",
            ids,
        ).fetchall()
        for r in rows:
            did, yr, url = r["driver_id"], r["season"], safe_photo_url(r["image_url"])
            if not url:
                continue
            if did not in latest_photos:
                latest_photos[did] = url
            if cur_year is not None and yr == cur_year and did not in season_photos:
                season_photos[did] = url

    nums = numbers or {}
    out = {}
    for did in ids:
        prof = lookup_driver_profile(by_id, by_num, did, nums.get(did))
        prof_img = safe_photo_url(prof["image_url"]) if prof else None
        if prof and cur_year is not None and prof["season"] == cur_year and prof_img:
            out[did] = prof_img
        elif did in season_photos:
            out[did] = season_photos[did]
        elif did in latest_photos:
            out[did] = latest_photos[did]
        elif prof_img:
            out[did] = prof_img
        else:
            out[did] = DEFAULT_DRIVER_IMAGE
    return out


def resolve_driver_photo(conn, driver_id, season=None, driver_number=None):
    """단일 드라이버의 프로필 사진 URL."""
    if not driver_id:
        return DEFAULT_DRIVER_IMAGE
    nums = {driver_id: driver_number} if driver_number is not None else None
    return resolve_driver_photos(conn, [driver_id], season=season, numbers=nums).get(
        driver_id, DEFAULT_DRIVER_IMAGE
    )


def driver_photos_by_year(conn, driver_id):
    """드라이버의 시즌별 프로필 사진 맵 {'2024': url, '2025': url, '2026': url}.

    2024 시즌부터는 팀·시즌별 유니폼 사진이 구분되므로 연도 선택 시 사진 전환에 쓴다.
    (2023 이전 OpenF1 주소는 F1 CDN 이 현재 연도 사진으로 덮어쓰므로 연도 전환 맵에서는 제외)
    """
    if not driver_id:
        return {}
    out = {}
    rows = conn.execute(
        "SELECT season, image_url FROM driver_photos WHERE driver_id = ? AND season >= 2024 ORDER BY season",
        (driver_id,),
    ).fetchall()
    for r in rows:
        url = safe_photo_url(r["image_url"])
        if url:
            out[str(r["season"])] = url
    by_id, _ = driver_profile_index(conn)
    prof = by_id.get(driver_id)
    if prof and prof.get("season"):
        url = safe_photo_url(prof["image_url"])
        if url:
            out[str(prof["season"])] = url
    return out
