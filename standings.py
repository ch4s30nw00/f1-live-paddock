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
import json
import asyncio

import requests
from fastapi import APIRouter

from db import get_conn, meta_set, stored_season
from log_config import get_logger
from openf1 import _utcnow
from results import JOLPICA, season_round_count, season_podiums, current_teams
from schemas import DriverStanding, ConstructorStanding
from teams import team_logo

log = get_logger(__name__)
router = APIRouter()

LAST_SYNC_AT = None             # 마지막 순위 동기화 성공 시각(UTC ISO)
LAST_SYNC_OK = None             # 직전 순위 동기화 결과(True/False/None)


# 드라이버 프로필 원본. 실행 위치(CWD)와 무관하게 찾도록 모듈 기준 절대경로로 둔다.
PROFILES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "data", "driver_profiles.json")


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

    drivers 를 참조하는 FK는 일부러 걸지 않는다. drivers 는 15분마다 통째로
    DELETE 후 재삽입되는 '캐시'라서, FK를 걸면
      (1) 순위에 아직 없는 드라이버의 프로필을 넣을 수 없고
      (2) sync_standings 의 DELETE FROM drivers 가 FK 위반으로 실패한다.
    프로필이 없는 드라이버는 조회 쿼리의 LEFT JOIN + COALESCE 가 이미 처리한다.
    """
    cursor.execute("DROP TABLE IF EXISTS driver_profiles")
    cursor.execute("""
    CREATE TABLE driver_profiles (
        driver_number INTEGER PRIMARY KEY,
        image_url TEXT NOT NULL,
        car_model TEXT NOT NULL,
        career_bio TEXT NOT NULL
    )""")

    picked, profiles = _profiles_for(year)
    # number 는 외부 API의 공식 카 넘버와 일치해야 한다
    cursor.executemany(
        "INSERT OR REPLACE INTO driver_profiles VALUES (?, ?, ?, ?)",
        [(p["number"], p["image"], p["car"], p["bio"]) for p in profiles])
    log.info("driver_profiles 참조 데이터 %d건 적재 (%s 시즌용, 원본 %s)",
             len(profiles), year, picked if picked else "없음")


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
        # 끝난 레이스의 예측 채점. 순위 반영과는 별개라 실패해도 동기화는 성공으로 둔다
        if podium and podium.get("rounds"):
            try:
                from community import score_predictions
                changed = score_predictions(year, podium["rounds"])
                if changed:
                    log.info("예측 채점: %d건 반영", changed)
            except Exception as e:
                log.warning("예측 채점 실패(다음 동기화에서 다시 시도): %s", e)
        return True
    except Exception as e:
        LAST_SYNC_OK = False
        log.warning("순위 동기화 실패: %s, 기존 데이터 유지", e)
        return False


async def _standings_refresher():
    """15분마다 순위를 다시 받아온다 → 경기 끝나고 Jolpica에 결과가 올라오면 자동 반영."""
    while True:
        await asyncio.sleep(900)
        await asyncio.to_thread(sync_standings)


def start():
    """서버가 뜰 때 한 번 부른다: 순위 새로고침 루프를 백그라운드로 띄운다."""
    return [asyncio.create_task(_standings_refresher())]


# 드라이버 순위 조회 (프로필은 driver_number 기준 LEFT JOIN)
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
                d.podiums,
                COALESCE(p.image_url, '/static/images/default.svg') AS image_url,
                COALESCE(p.car_model, ?) AS car_model,
                COALESCE(p.career_bio, ?) AS career_bio
            FROM drivers d
            JOIN constructors c ON d.team_id = c.team_id
            LEFT JOIN driver_profiles p ON d.driver_number = p.driver_number
            ORDER BY d.points DESC
        """, (f"{label} 머신", f"{label} 그리드 드라이버")).fetchall()

    return [
        {
            "id": r["driver_id"],
            "rank": idx + 1, "number": r["driver_number"], "name": r["driver_name"],
            "team": r["team_name"], "points": r["points"],
            "wins": r["wins"], "podiums": r["podiums"],
            "image_url": r["image_url"], "car_model": r["car_model"], "career_bio": r["career_bio"]
        }
        for idx, r in enumerate(rows)
    ]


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
