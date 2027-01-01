"""시즌 순위: Jolpica 에서 받아 DB 에 반영하고, 화면에 내준다.

"지금이 몇 년 시즌인가"를 코드에 박아두지 않는다. 예전에는 2026 이 순위 URL·일정 조회·
화면 제목에 전부 하드코딩돼 있어서, 새 시즌이 시작돼도 작년 순위를 계속 받아왔다.

기준은 '달력'이 아니라 '데이터'다:
  순위 시즌 = 순위 데이터가 실제로 있는 가장 최근 시즌 (app_meta 에 기록, db.stored_season 으로 읽는다)
  → 1~3월처럼 새해인데 아직 1라운드 전이면 작년 최종 순위를 그대로 보여준다.

흐름:
  sync_standings()  서버가 뜰 때 한 번 + 15분마다. 드라이버·컨스트럭터 순위, 우승·포디움 횟수,
                    시즌 중 이적한 드라이버의 현재 팀을 한 트랜잭션으로 갈아 끼운다.
                    실패하면 기존 데이터를 그대로 둔다.
  /api/standings/*  DB 만 읽는다(외부 호출 없음).

드라이버 프로필(사진·차량·소개)은 data/driver_profiles.json 이 원본인 참조 데이터라
순위 시즌이 바뀔 때 이 모듈이 다시 적재한다.

server.py 는 router 를 등록하고 init_db() 와 start() 에서 이 모듈을 부르기만 한다.
"""
import os
import re
import json
import time
import asyncio
import concurrent.futures
import unicodedata

import requests
from fastapi import APIRouter

from db import (
    DEFAULT_DRIVER_IMAGE,
    driver_profile_index,
    get_conn,
    lookup_driver_profile,
    meta_all,
    meta_set,
    resolve_driver_photo,
    resolve_driver_photos,
    safe_photo_url,
    stored_season,
)
from log_config import get_logger
from openf1 import _get as openf1_get, _utcnow
from results import JOLPICA, season_round_count, season_podiums, season_poles, current_teams
from schemas import DriverStanding, ConstructorStanding
from teams import team_logo

log = get_logger(__name__)
router = APIRouter()

LAST_SYNC_AT = None             # 마지막 순위 동기화 성공 시각(UTC ISO)
LAST_SYNC_OK = None             # 직전 순위 동기화 결과(True/False/None)
OPENF1_PHOTO_START_YEAR = 2023  # OpenF1 /v1/drivers 가 존재하는 첫 시즌
CLOUDINARY_MIN_YEAR = 2024      # F1 CDN 연도·팀별 정식 유니폼 사진이 존재하는 첫 시즌
PHOTO_SYNC_VERSION = 2          # 사진 수집 규칙 버전(올리면 기존 캐시·백필을 1회 재수집)
PHOTO_SESSION_SCAN_MAX = 4      # 최신·개막·중반·후반 세션을 골고루 훑어 시즌 중 교체 드라이버까지 찾는다
PHOTO_OPENF1_DELAY = 0.6        # OpenF1 호출 제한(초당 3회)을 넘지 않도록 사진 동기화 호출 간격(초)
PHOTO_BACKFILL_DELAY = 5.0      # 부팅 직후 schedule/live 의 OpenF1 호출과 겹치지 않게 백필을 늦춘다
_FOM_CODE_RE = re.compile(r"/([a-z]{6}\d{2})\.png", re.I)
_CLOUDINARY_PORTRAIT = (
    "https://media.formula1.com/image/upload/c_fill,w_440,h_440,g_north/q_auto/"
    "v1740000000/common/f1/{year}/{team}/{code}/{year}{team}{code}right.webp"
)


# 드라이버 프로필 원본. 실행 위치(CWD)와 무관하게 찾도록 모듈 기준 절대경로로 둔다.
PROFILES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "data", "driver_profiles.json")


_safe_photo_url = safe_photo_url


def _norm_name(text):
    """악센트·대소문자·기호를 걷어낸 비교용 이름 ('Pérez' → 'perez')."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(text))
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", ascii_only.lower()).strip()


def _extract_standing_targets(standings_items):
    """Jolpica DriverStandings 항목에서 사진 매칭에 쓸 드라이버 목록을 뽑는다."""
    targets = []
    seen = set()
    for item in standings_items or []:
        info = item.get("Driver") or {}
        did = (info.get("driverId") or "").strip().lower()
        if not did or did in seen:
            continue
        seen.add(did)
        try:
            num = int(info.get("permanentNumber"))
        except (TypeError, ValueError):
            num = None
        targets.append({
            "driver_id": did,
            "code": (info.get("code") or "").strip().upper(),
            "number": num,
            "given": _norm_name(info.get("givenName")),
            "family": _norm_name(info.get("familyName")),
        })
    return targets


def _match_openf1_driver(item, targets):
    """OpenF1 드라이버 한 건을 같은 시즌의 Jolpica driver_id 에 연결한다. 못 찾으면 None."""
    acronym = (item.get("name_acronym") or "").strip().upper()
    first = _norm_name(item.get("first_name"))
    last = _norm_name(item.get("last_name"))
    full = _norm_name(item.get("full_name")) or f"{first} {last}".strip()
    try:
        num = int(item.get("driver_number"))
    except (TypeError, ValueError):
        num = None

    # 1) FIA 3글자 코드 일치 (같은 시즌 안에서 유일할 때)
    if acronym:
        hits = [t for t in targets if t["code"] == acronym]
        if len(hits) == 1:
            return hits[0]["driver_id"]

    # 2) 정규화한 전체 이름 일치
    if full:
        hits = [t for t in targets if f'{t["given"]} {t["family"]}'.strip() == full]
        if len(hits) == 1:
            return hits[0]["driver_id"]

    # 3) 성(familyName) 일치 (같은 성이 여럿이면 번호·이름 첫 글자로 구분)
    if last:
        hits = [t for t in targets if t["family"] == last]
        if len(hits) == 1:
            return hits[0]["driver_id"]
        if len(hits) > 1:
            by_num = [t for t in hits if num is not None and t["number"] == num]
            if len(by_num) == 1:
                return by_num[0]["driver_id"]
            if first:
                by_first = [t for t in hits if t["given"].startswith(first[:1])]
                if len(by_first) == 1:
                    return by_first[0]["driver_id"]

    # 4) 같은 시즌 카 넘버 + 이름 토큰 겹침 (번호만 보고 다른 사람에게 붙이지 않는다)
    if num is not None and full:
        tokens = set(full.split())
        hits = [t for t in targets if t["number"] == num
                and tokens & set(f'{t["given"]} {t["family"]}'.split())]
        if len(hits) == 1:
            return hits[0]["driver_id"]
    return None


def _profiles_for(year):
    """year 시즌에 쓸 프로필 → (실제로 고른 시즌, 목록).

    파일은 {"2026": [...], "2027": [...]} 처럼 시즌별로 나뉘어 있다. 해당 시즌이
    아직 없으면 그 이전 시즌 중 가장 최근 것을 쓴다 — 새 시즌 데이터를 채우기 전에도
    사진과 소개가 통째로 비지 않게 하기 위해서다(차량 모델명만 한 해 묵는다).
    """
    try:
        with open(PROFILES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        log.warning("드라이버 프로필 파일 로드 실패: %s", e)
        return None, []
    seasons = sorted(int(k) for k in data if k.isdigit())
    if not seasons:
        return None, []
    older = [y for y in seasons if y <= year]
    pick = older[-1] if older else seasons[0]
    return pick, data[str(pick)]


def load_driver_profiles(cursor, year):
    """드라이버 프로필 적재 (원본: data/driver_profiles.json).

    이 표만 마이그레이션이 아니라 부팅할 때마다(그리고 순위 시즌이 바뀔 때) 통째로
    다시 만든다. 사용자가 쓴 게 아니라 '파일이 원본인 참조 데이터'라서 버려도 잃을 게
    없고, 파일을 고치면 다음 재시작에 바로 반영되기 때문이다.

    기본키는 driver_id 다. 카 넘버는 새 시즌에 바뀔 수 있어서(챔피언 1번 등) driver_id 로
    묶어야 사람이 어긋나지 않는다. driver_id 가 빠진 구형 항목만 '#<번호>' 로 받아 호환한다.
    """
    cursor.execute("DROP TABLE IF EXISTS driver_profiles")
    cursor.execute("""
    CREATE TABLE driver_profiles (
        driver_id TEXT PRIMARY KEY,
        driver_number INTEGER,
        image_url TEXT NOT NULL,
        car_model TEXT NOT NULL,
        career_bio TEXT NOT NULL,
        season INTEGER NOT NULL
    )""")

    picked, profiles = _profiles_for(year)
    rows = []
    for p in profiles:
        num = p.get("number")
        did = (p.get("driver_id") or "").strip().lower()
        key = did if did else f"#{num}"
        rows.append((key, num, p["image"], p["car"], p["bio"], picked))
    cursor.executemany(
        "INSERT OR REPLACE INTO driver_profiles VALUES (?, ?, ?, ?, ?, ?)",
        rows)
    log.info("driver_profiles 참조 데이터 %d건 적재 (%s 시즌용, 원본 %s)",
             len(rows), year, picked if picked else "없음")


def _pick_photo_sessions(sessions, now_iso, limit=PHOTO_SESSION_SCAN_MAX):
    """시즌 전체에서 드라이버 사진을 고르게 찾을 세션 키 순서를 고른다.

    마지막 레이스만 보면 시즌 초반에 교체된 드라이버(예: 2023 데 브리스, 2024 리카도,
    2025 두한)를 놓친다. 최신 → 개막 → 중반 → 3/4 시점 순으로 최대 limit 개만 골라
    호출 수를 아끼면서 시즌 전체 출전자를 덮는다.
    """
    started = [s for s in sessions if (s.get("date_start") or "") <= now_iso]
    pool = started if started else sessions
    n = len(pool)
    if not n:
        return []
    order = [n - 1, 0, n // 2, (3 * n) // 4, n // 4]
    keys = []
    for idx in order:
        if 0 <= idx < n:
            sk = pool[idx].get("session_key")
            if sk is not None and sk not in keys:
                keys.append(sk)
                if len(keys) >= limit:
                    break
    return keys


def _team_slug_candidates(team_name):
    """OpenF1 team_name → F1 Cloudinary 팀 경로 후보('Haas F1 Team' → ['haasf1team', 'haas'])."""
    slug = re.sub(r"[^a-z0-9]+", "", (team_name or "").lower())
    if not slug:
        return []
    out = [slug]
    if slug.endswith("f1team") and len(slug) > 6:
        out.append(slug[:-6])
    return out


def _resolve_season_portrait(year, team_name, headshot_url):
    """2024+ 시즌은 연도·팀별 F1 정식 유니폼 사진(440x440)을 우선 사용하고, 없으면 OpenF1 2col 로 대체한다."""
    fallback = _safe_photo_url(headshot_url)
    if not fallback:
        return None
    if year and year >= CLOUDINARY_MIN_YEAR and team_name:
        m = _FOM_CODE_RE.search(headshot_url or "")
        if m:
            code = m.group(1).lower()
            for slug in _team_slug_candidates(team_name):
                cand = _CLOUDINARY_PORTRAIT.format(year=year, team=slug, code=code)
                try:
                    r = requests.head(cand, timeout=4)
                    if r.status_code == 200:
                        return cand
                except Exception:
                    break
    return fallback


def sync_season_driver_photos(year, standings_items, done_round=None, now=None, force=False):
    """OpenF1 /v1/drivers 에서 해당 시즌 드라이버 headshot_url 을 받아 driver_photos 에 저장한다.

    같은 시즌·라운드에서 이미 확인했으면 외부 호출을 건너뛴다.
    네트워크 오류·호출 제한이 나도 예외를 삼키고 0을 반환해 순위 동기화를 방해하지 않는다.
    """
    if not year or year < OPENF1_PHOTO_START_YEAR:
        return 0
    targets = _extract_standing_targets(standings_items)
    if not targets:
        return 0

    now = now or _utcnow()
    stamp_key = f"photos_stamp_v{PHOTO_SYNC_VERSION}_{year}"
    stamp = f"{year}-{done_round}"
    if not force:
        with get_conn() as conn:
            if meta_all(conn).get(stamp_key) == stamp:
                return 0

    try:
        sessions = openf1_get("sessions", {"year": year, "session_name": "Race"}) or []
        if not sessions:
            if PHOTO_OPENF1_DELAY > 0:
                time.sleep(PHOTO_OPENF1_DELAY)
            sessions = openf1_get("sessions", {"year": year}) or []
        session_keys = _pick_photo_sessions(sessions, now.isoformat())
        if not session_keys:
            return 0

        raw_matched = {}
        remaining = {t["driver_id"]: t for t in targets}
        for sk in session_keys:
            if not remaining:
                break
            if PHOTO_OPENF1_DELAY > 0:
                time.sleep(PHOTO_OPENF1_DELAY)
            openf1_drivers = openf1_get("drivers", {"session_key": sk}) or []
            for item in openf1_drivers:
                raw_url = item.get("headshot_url")
                if not _safe_photo_url(raw_url):
                    continue
                did = _match_openf1_driver(item, list(remaining.values()))
                if did and did not in raw_matched:
                    raw_matched[did] = (item.get("team_name") or "", raw_url)
                    remaining.pop(did, None)

        matched = {}
        if raw_matched:
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = {
                    did: ex.submit(_resolve_season_portrait, year, team_name, raw_url)
                    for did, (team_name, raw_url) in raw_matched.items()
                }
                for did, fut in futs.items():
                    url = fut.result()
                    if url:
                        matched[did] = url

        ts = now.isoformat()
        with get_conn() as conn:
            if matched:
                conn.executemany(
                    """INSERT INTO driver_photos (driver_id, season, image_url, updated_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(driver_id, season) DO UPDATE
                       SET image_url = excluded.image_url, updated_at = excluded.updated_at""",
                    [(did, year, url, ts) for did, url in matched.items()],
                )
            meta_set(conn, stamp_key, stamp)
        if matched:
            log.info("드라이버 사진 자동 동기화: %s 시즌 %d명 (미매칭 %d명)",
                     year, len(matched), len(remaining))
        return len(matched)
    except Exception as e:
        log.warning("드라이버 사진 동기화 실패(%s 시즌): %s", year, e)
        return 0


def backfill_recent_driver_photos(cur_year=None, now=None):
    """과거 시즌(2023 ~ 현재-1)의 드라이버 사진을 OpenF1 에서 한 번만 채워 둔다.

    한 번 채운 시즌은 app_meta 에 기록해 재시작 후 다시 부르지 않는다.
    """
    now = now or _utcnow()
    if cur_year is None:
        with get_conn() as conn:
            cur_year = stored_season(conn)[0] or now.year
    total = 0
    for y in range(OPENF1_PHOTO_START_YEAR, cur_year):
        flag_key = f"photos_backfilled_v{PHOTO_SYNC_VERSION}_{y}"
        with get_conn() as conn:
            if meta_all(conn).get(flag_key) == "1":
                continue
        try:
            st = _fetch_driver_standings(y)
            if not st:
                continue
            saved = sync_season_driver_photos(y, st.get("DriverStandings"), st.get("round"), now=now, force=True)
            total += saved
            if saved > 0:
                with get_conn() as conn:
                    meta_set(conn, flag_key, "1")
        except Exception as e:
            log.warning("과거 시즌(%s) 드라이버 사진 백필 실패: %s", y, e)
    return total


def _fetch_driver_standings(year):
    """year 시즌 드라이버 순위(Jolpica).

    반환: {"season", "round", "DriverStandings": [...]} / 아직 결과가 없는 시즌이면 None.
    API 실패(네트워크·비정상 응답)는 예외로 올린다 — '결과 없음'과 구분해야
    호출측이 작년 순위로 잘못 되돌아가지 않는다.
    """
    r = requests.get(f"{JOLPICA}/{year}/driverStandings.json?limit=100", timeout=8)
    r.raise_for_status()
    lists = r.json()["MRData"]["StandingsTable"]["StandingsLists"]
    if not lists or not lists[0].get("DriverStandings"):
        return None
    return lists[0]


def _current_constructor(item, teams_now):
    """순위 한 줄(item)에서 그 드라이버의 현재 팀(Constructor dict)을 고른다.

    한 팀에서만 뛰었으면 그 팀. 여러 팀이면 최근 레이스로 확인한 팀(teams_now), 확인을
    못 했으면 목록의 마지막(가장 나중에 합류한 팀 — 대개 현재 팀이다).
    """
    teams = item["Constructors"]
    if len(teams) > 1:
        now = teams_now.get(item["Driver"].get("driverId"))
        for c in teams:
            if c["constructorId"] == now:
                return c
    return teams[-1]


def _fetch_constructor_standings(year, rnd):
    """year 시즌 rnd 라운드 기준 공식 컨스트럭터 순위(순위순). 쓸 수 없으면 None.

    반환: [{"id": "red_bull", "name": "Red Bull", "points": 485, "wins": 5}, ...]
    None 이면 호출측이 '소속 드라이버 점수 합'으로 대신한다 — 순위표가 비는 것보다는 낫다.
    드라이버 순위와 라운드가 다르면(레이스 직후 한쪽만 갱신된 경우) 쓰지 않는다.
    """
    try:
        r = requests.get(f"{JOLPICA}/{year}/constructorStandings.json?limit=100", timeout=8)
        r.raise_for_status()
        lists = r.json()["MRData"]["StandingsTable"]["StandingsLists"]
        rows = lists[0].get("ConstructorStandings") if lists else None
        if not rows:
            return None
        if rnd is not None and str(lists[0].get("round")) != str(rnd):
            log.warning("컨스트럭터 순위 라운드 불일치(R%s ≠ R%s), 드라이버 합으로 대체",
                        lists[0].get("round"), rnd)
            return None
        return [{"id": c["Constructor"]["constructorId"], "name": c["Constructor"]["name"],
                 "points": int(c["points"]), "wins": int(c.get("wins", 0))} for c in rows]
    except Exception as e:
        log.warning("컨스트럭터 순위 조회 실패, 드라이버 합으로 대체: %s", e)
        return None


# 드라이버/컨스트럭터 순위를 Jolpica에서 받아 DB에 반영 (시작 시 + 주기적)
def sync_standings(now=None):
    """순위 데이터가 있는 가장 최근 시즌을 DB에 반영한다.

    올해 시즌을 먼저 보고, 아직 1라운드 전이라 비어 있으면 작년(최종 순위)으로 간다.
    올해 조회가 '실패'한 경우에는 작년으로 가지 않고 기존 데이터를 유지한다 — 시즌
    중에 일시적 오류로 작년 순위가 덮어써지면 안 되기 때문이다.
    """
    global LAST_SYNC_AT, LAST_SYNC_OK
    now = now or _utcnow()
    try:
        year = standings = None
        for y in (now.year, now.year - 1):
            standings = _fetch_driver_standings(y)
            if standings:
                year = y
                break
        if not standings:
            log.warning("순위 데이터가 있는 시즌이 없음, 기존 데이터 유지")
            LAST_SYNC_OK = False
            return False

        total_rounds = season_round_count(year)       # 모르면 None
        try:
            done_round = int(standings.get("round"))
        except (TypeError, ValueError):
            done_round = None

        # 우승·포디움 횟수. 못 받으면 None → 포디움은 비워 두고 우승은 순위 응답의 값으로 채운다
        podium = season_podiums(year, done_round)
        pod_drivers = podium["drivers"] if podium else {}
        pod_teams = podium["teams"] if podium else {}
        # 공식 컨스트럭터 순위. 팀 점수를 '소속 드라이버 합'으로 내면 시즌 중 팀을 옮긴
        # 드라이버의 점수가 통째로 한 팀에 붙어 공식 값과 달라진다(순위가 뒤바뀌기도 한다).
        official = _fetch_constructor_standings(year, done_round)
        team_ids = {}                                 # DB team_id → Jolpica constructorId
        team_wins = {}                                # 공식 순위·포디움 집계가 다 없을 때 쓸 팀 우승 수(드라이버 합)
        official_wins = {c["id"].upper(): c["wins"] for c in official} if official else {}

        # 시즌 중 팀을 옮긴 드라이버는 가장 최근 레이스의 팀을 현재 팀으로 쓴다
        moved = [item["Driver"]["driverId"] for item in standings["DriverStandings"]
                 if len(item["Constructors"]) > 1 and item["Driver"].get("driverId")]
        teams_now = current_teams(year, done_round, moved) if moved else {}

        with get_conn() as conn:
            cursor = conn.cursor()
            prev_year = stored_season(conn)[0]
            # drivers 가 constructors 를 참조하므로 자식(drivers)을 먼저 지운다
            cursor.execute("DELETE FROM drivers")
            cursor.execute("DELETE FROM constructors")

            for c in official or []:                  # 순위순으로 넣는다 — 동점일 때 이 순서가 남는다
                team_ids[c["id"].upper()] = c["id"]
                cursor.execute("INSERT INTO constructors (team_id, team_name, points) VALUES (?, ?, ?)",
                               (c["id"].upper(), c["name"], c["points"]))

            for item in standings["DriverStandings"]:
                points = int(item["points"])
                driver_info = item["Driver"]
                d_id = driver_info.get("driverId")
                d_number = int(driver_info.get("permanentNumber", 0))
                d_name = f"{driver_info['givenName']} {driver_info['familyName']}"

                constructor_info = _current_constructor(item, teams_now)
                c_id = constructor_info["constructorId"].upper()
                c_name = constructor_info["name"]

                try:
                    wins = int(item.get("wins"))
                except (TypeError, ValueError):
                    wins = None
                if wins is None and podium:
                    wins = pod_drivers.get(d_id, {}).get("wins", 0)
                podiums = pod_drivers.get(d_id, {}).get("podiums", 0) if podium else None
                team_ids[c_id] = constructor_info["constructorId"]
                if wins is not None:
                    team_wins[c_id] = team_wins.get(c_id, 0) + wins

                if official:
                    # 점수는 공식 값을 이미 넣었다. 공식 목록에 없는 팀만 0점으로 만들어 둔다(FK)
                    cursor.execute("INSERT OR IGNORE INTO constructors (team_id, team_name, points) "
                                   "VALUES (?, ?, 0)", (c_id, c_name))
                else:
                    # 공식 순위를 못 받았을 때만: 팀 점수 = 소속 드라이버 점수의 합(근사값).
                    # 첫 드라이버는 팀 행을 만들고, 같은 팀의 두 번째 드라이버는 점수를 더한다.
                    cursor.execute("""
                        INSERT INTO constructors (team_id, team_name, points) VALUES (?, ?, ?)
                        ON CONFLICT(team_id) DO UPDATE SET points = points + excluded.points
                    """, (c_id, c_name, points))
                cursor.execute(
                    "INSERT INTO drivers (driver_number, driver_name, team_id, points, driver_id, wins, podiums) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", (d_number, d_name, c_id, points, d_id, wins, podiums))

            # 팀 우승: 공식 순위 → 레이스 결과로 센 값 → 소속 드라이버 합(근사) 순으로 믿는다.
            # 팀 포디움은 레이스 결과로만 알 수 있어, 집계를 못 받았으면 비워 둔다.
            for c_id, jolpica_id in team_ids.items():
                row = pod_teams.get(jolpica_id, {})
                t_podiums = row.get("podiums", 0) if podium else None
                if c_id in official_wins:
                    t_wins = official_wins[c_id]
                elif podium:
                    t_wins = row.get("wins", 0)
                else:
                    t_wins = team_wins.get(c_id)
                cursor.execute("UPDATE constructors SET wins = ?, podiums = ? WHERE team_id = ?",
                               (t_wins, t_podiums, c_id))

            # 이 순위가 어느 시즌·몇 라운드 것인지 같은 트랜잭션에 적는다
            meta_set(conn, "standings_year", year)
            meta_set(conn, "standings_round", done_round)
            meta_set(conn, "season_rounds", total_rounds)
            if year != prev_year:                     # 시즌이 바뀌면 프로필도 그 시즌 것으로
                load_driver_profiles(cursor, year)

        LAST_SYNC_AT = _utcnow().isoformat()
        LAST_SYNC_OK = True
        log.info("순위 동기화 완료 (Jolpica %s 시즌, R%s/%s)", year, done_round, total_rounds or "?")
        # 시즌별 드라이버 사진(OpenF1 headshot_url) 자동 동기화. 실패해도 순위 반영은 성공으로 둔다
        sync_season_driver_photos(year, standings["DriverStandings"], done_round, now=now)
        # 끝난 레이스의 예측 채점. 순위 반영과는 별개라 실패해도 동기화는 성공으로 둔다
        if podium and podium.get("rounds"):
            try:
                from community import score_predictions
                changed = score_predictions(year, podium["rounds"], season_poles(year, done_round))
                if changed:
                    log.info("예측 채점: %d건 반영", changed)
            except Exception as e:
                log.warning("예측 채점 실패(다음 동기화에서 다시 시도): %s", e)
        return True
    except Exception as e:
        LAST_SYNC_OK = False
        log.warning("순위 동기화 실패: %s, 기존 데이터 유지", e)
        return False


async def _standings_refresher(after_sync=None):
    """15분마다 순위를 다시 받아온다 → 경기 끝나고 Jolpica에 결과가 올라오면 자동 반영."""
    while True:
        await asyncio.sleep(900)
        await asyncio.to_thread(sync_standings)
        if after_sync:
            await after_sync()
        # 부팅 시 일시적 429 로 못 채운 과거 시즌이 남아 있으면 다음 주기에 자동으로 이어서 채운다
        await asyncio.to_thread(backfill_recent_driver_photos)


async def _delayed_photo_backfill():
    """부팅 직후 다른 OpenF1 호출이 끝난 뒤 과거 시즌 사진 백필을 한 번 실행한다."""
    await asyncio.sleep(PHOTO_BACKFILL_DELAY)
    await asyncio.to_thread(backfill_recent_driver_photos)


def start(after_sync=None):
    """서버가 뜰 때 한 번 부른다: 순위 새로고침 루프와 과거 시즌 사진 1회 백필을 띄운다.

    after_sync: 동기화를 마칠 때마다 기다려 부를 코루틴 함수(새 라운드 자료 미리 받기).
    """
    return [
        asyncio.create_task(_standings_refresher(after_sync)),
        asyncio.create_task(_delayed_photo_backfill()),
    ]


# 드라이버 순위 조회 (프로필·사진은 driver_id 기준, 구형 #번호 픽스처 호환)
@router.get("/api/standings/drivers", response_model=list[DriverStanding])
def get_driver_standings():
    # async 가 아닌 이유: DB 호출은 동기(블로킹)라서 async 로 두면 이벤트 루프를
    # 잡아먹고, 같은 루프에서 도는 라이브 타이밍 웹소켓 방송이 함께 끊긴다.
    # 평범한 def 로 선언하면 FastAPI 가 스레드풀에서 실행해 준다. (아래 동일)
    with get_conn() as conn:
        year = stored_season(conn)[0]
        label = f"{year} 시즌" if year else "이번 시즌"
        rows = conn.execute("""
            SELECT
                d.driver_id,
                d.driver_number,
                d.driver_name,
                c.team_name AS team_name,
                d.points,
                d.wins,
                d.podiums
            FROM drivers d
            JOIN constructors c ON d.team_id = c.team_id
            ORDER BY d.points DESC
        """).fetchall()
        by_id, by_num = driver_profile_index(conn)
        numbers = {r["driver_id"]: r["driver_number"] for r in rows if r["driver_id"]}
        photos = resolve_driver_photos(conn, list(numbers), season=year, numbers=numbers)

    out = []
    for idx, r in enumerate(rows, 1):
        did = r["driver_id"]
        num = r["driver_number"]
        prof = lookup_driver_profile(by_id, by_num, did, num)
        same_season = bool(prof and (year is None or prof["season"] == year))
        if did:
            image_url = photos.get(did, DEFAULT_DRIVER_IMAGE)
        else:
            image_url = (safe_photo_url(prof["image_url"]) if prof else None) or DEFAULT_DRIVER_IMAGE
        out.append({
            "id": did,
            "rank": idx, "number": num, "name": r["driver_name"],
            "team": r["team_name"], "points": r["points"],
            "wins": r["wins"], "podiums": r["podiums"],
            "image_url": image_url,
            "car_model": prof["car_model"] if same_season else f"{label} 머신",
            "career_bio": prof["career_bio"] if same_season else f"{label} 그리드 드라이버",
        })
    return out


# 컨스트럭터(팀) 순위 조회
@router.get("/api/standings/constructors", response_model=list[ConstructorStanding])
def get_constructor_standings():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT team_id, team_name, points, wins, podiums FROM constructors ORDER BY points DESC, rowid"
        ).fetchall()
    # team_id 는 Jolpica constructorId 의 대문자다 → 소문자가 팀 페이지 주소(#team/<id>)
    return [{"id": r["team_id"].lower(), "rank": idx + 1, "team": r["team_name"], "points": r["points"],
             "wins": r["wins"], "podiums": r["podiums"], "logo": team_logo(r["team_id"].lower())}
            for idx, r in enumerate(rows)]
