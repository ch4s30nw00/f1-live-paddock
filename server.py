import os
import sys
import json
import asyncio
import requests
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from db import get_conn, meta_set, stored_season
from migrations import run_migrations
from openf1 import _get, _utcnow, _stamp, _epoch   # OpenF1 호출·시간 헬퍼(공용)
from results import JOLPICA, FIRST_RESULTS_YEAR, season_round_count, cached_race_rounds, season_podiums, current_teams
from typing import Optional
from schemas import DriverStanding, ConstructorStanding, RecordingMeta, SeasonInfo, Calendar

# Windows 콘솔(cp949)이 못 찍는 문자가 로그에 섞여도 태스크가 죽지 않게 한다
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")


app = FastAPI()

# 드라이버 사진(.webp) 등 정적 파일 서빙
app.mount("/static", StaticFiles(directory="static"), name="static")


# ============================================================================
# 시즌
#   "지금이 몇 년 시즌인가"를 코드에 박아두지 않는다. 예전에는 2026 이 순위 URL·
#   일정 조회·화면 제목에 전부 하드코딩돼 있어서, 시즌이 끝나면 일정이 비고
#   새 시즌이 시작돼도 작년 순위를 계속 받아왔다.
#
#   기준은 '달력'이 아니라 '데이터'다:
#     - 순위 시즌 = 순위 데이터가 실제로 있는 가장 최근 시즌 (app_meta 에 기록)
#       → 1~3월처럼 새해인데 아직 1라운드 전이면 작년 최종 순위를 그대로 보여준다.
#     - 오프시즌 = 다음 세션이 없거나, 다음 세션이 순위 시즌과 다른 해의 것일 때.
# ============================================================================
_stored_season = stored_season      # 드라이버 상세(drivers.py)와 같이 쓰려고 db.py 로 옮겼다


# 데이터베이스 초기화: 스키마 마이그레이션 + 참조 데이터 적재 + 첫 순위 동기화
def init_db():
    with get_conn() as conn:
        run_migrations(conn)          # 사용자 데이터가 든 표는 버전 순서대로 이관한다
        year = _stored_season(conn)[0] or _utcnow().year
        _load_driver_profiles(conn.cursor(), year)

    sync_standings()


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
        print(f"드라이버 프로필 파일 로드 실패: {e}")
        return None, []
    seasons = sorted(int(k) for k in data if k.isdigit())
    if not seasons:
        return None, []
    older = [y for y in seasons if y <= year]
    pick = older[-1] if older else seasons[0]
    return pick, data[str(pick)]


def _load_driver_profiles(cursor, year):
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
    print(f"driver_profiles 참조 데이터 {len(profiles)}건 적재 "
          f"({year} 시즌용, 원본 {picked if picked else '없음'})")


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
            print(f"컨스트럭터 순위 라운드 불일치(R{lists[0].get('round')} ≠ R{rnd}), 드라이버 합으로 대체")
            return None
        return [{"id": c["Constructor"]["constructorId"], "name": c["Constructor"]["name"],
                 "points": int(c["points"]), "wins": int(c.get("wins", 0))} for c in rows]
    except Exception as e:
        print(f"컨스트럭터 순위 조회 실패, 드라이버 합으로 대체: {e}")
        return None


# 드라이버/컨스트럭터 순위를 Jolpica에서 받아 DB에 반영 (시작 시 + 주기적)
def sync_standings(now=None):
    """순위 데이터가 있는 가장 최근 시즌을 DB에 반영한다.

    올해 시즌을 먼저 보고, 아직 1라운드 전이라 비어 있으면 작년(최종 순위)으로 간다.
    올해 조회가 '실패'한 경우에는 작년으로 가지 않고 기존 데이터를 유지한다 — 시즌
    중에 일시적 오류로 작년 순위가 덮어써지면 안 되기 때문이다.
    """
    now = now or _utcnow()
    try:
        year = standings = None
        for y in (now.year, now.year - 1):
            standings = _fetch_driver_standings(y)
            if standings:
                year = y
                break
        if not standings:
            print("순위 데이터가 있는 시즌이 없음, 기존 데이터 유지")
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
            prev_year = _stored_season(conn)[0]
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
                _load_driver_profiles(cursor, year)

        print(f"순위 동기화 완료 (Jolpica {year} 시즌, R{done_round}/{total_rounds or '?'})")
        # 끝난 레이스의 예측 채점. 순위 반영과는 별개라 실패해도 동기화는 성공으로 둔다
        if podium and podium.get("rounds"):
            try:
                from community import score_predictions
                changed = score_predictions(year, podium["rounds"])
                if changed:
                    print(f"예측 채점: {changed}건 반영")
            except Exception as e:
                print(f"예측 채점 실패(다음 동기화에서 다시 시도): {e}")
        return True
    except Exception as e:
        print(f"순위 동기화 실패: {e}, 기존 데이터 유지")
        return False


async def _standings_refresher():
    """15분마다 순위를 다시 받아온다 → 경기 끝나고 Jolpica에 결과가 올라오면 자동 반영."""
    while True:
        await asyncio.sleep(900)
        await asyncio.to_thread(sync_standings)


@app.on_event("startup")
async def _start_standings_refresher():
    asyncio.create_task(_standings_refresher())
    # 사이드카가 없는 기존 녹화의 요약을 백그라운드에서 미리 만든다.
    # (스레드로 넘겨서 서버 기동과 라이브 방송을 막지 않는다)
    asyncio.create_task(asyncio.to_thread(_warm_recording_meta))


# 서버 시작 시 DB 초기화 + 첫 순위 동기화
init_db()


# 홈 화면
@app.get("/")
async def get_homepage():
    return FileResponse("index.html")


def _git_commit():
    """지금 실행 중인 코드의 커밋(앞 7자리). 알 수 없으면 None.

    배포 스크립트가 '새 버전이 정말 떴는지' 확인하는 데 쓴다. 컨테이너에는 git 이 없어서
    .git 파일을 직접 읽는다(저장소 폴더가 통째로 마운트된다). 서버가 뜰 때 한 번만 읽는다 —
    그 뒤에 폴더의 코드가 바뀌어도 메모리에 올라온 것은 이 커밋이다.
    """
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".git")
    try:
        with open(os.path.join(root, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
        if not head.startswith("ref:"):
            return head[:7] or None                       # detached HEAD — 커밋 해시가 그대로 있다
        ref = head.split(":", 1)[1].strip()
        try:
            with open(os.path.join(root, *ref.split("/")), encoding="utf-8") as f:
                return f.read().strip()[:7] or None
        except FileNotFoundError:                         # 묶인 참조(packed-refs)에만 있는 경우
            with open(os.path.join(root, "packed-refs"), encoding="utf-8") as f:
                for line in f:
                    sha, _, name = line.strip().partition(" ")
                    if name == ref:
                        return sha[:7]
    except OSError:
        pass
    return None


RUNNING_COMMIT = _git_commit()


@app.get("/api/health")
def health():
    """배포·모니터링용 상태 확인. DB만 본다.

    외부 API(OpenF1·Jolpica)는 부르지 않는다 — 남의 서버가 느리거나 죽었다고 이 서버를
    죽은 것으로 판정해 재시작하면 상황만 나빠진다.
    """
    try:
        with get_conn() as conn:
            schema = conn.execute("PRAGMA user_version").fetchone()[0]
            year, rnd, _ = _stored_season(conn)
    except Exception as e:
        print(f"상태 확인 실패(DB): {e}")
        return JSONResponse({"ok": False, "error": "db"}, status_code=503)
    return {"ok": True, "commit": RUNNING_COMMIT, "schema": schema,
            "standings": {"year": year, "round": rnd}}


# 드라이버 순위 조회 (프로필은 driver_number 기준 LEFT JOIN)
@app.get("/api/standings/drivers", response_model=list[DriverStanding])
def get_driver_standings():
    # async 가 아닌 이유: DB 호출은 동기(블로킹)라서 async 로 두면 이벤트 루프를
    # 잡아먹고, 같은 루프에서 도는 라이브 타이밍 웹소켓 방송이 함께 끊긴다.
    # 평범한 def 로 선언하면 FastAPI 가 스레드풀에서 실행해 준다. (아래 동일)
    with get_conn() as conn:
        year = _stored_season(conn)[0]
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
@app.get("/api/standings/constructors", response_model=list[ConstructorStanding])
def get_constructor_standings():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT team_id, team_name, points, wins, podiums FROM constructors ORDER BY points DESC, rowid"
        ).fetchall()
    # team_id 는 Jolpica constructorId 의 대문자다 → 소문자가 팀 페이지 주소(#team/<id>)
    return [{"id": r["team_id"].lower(), "rank": idx + 1, "team": r["team_name"], "points": r["points"],
             "wins": r["wins"], "podiums": r["podiums"], "logo": team_logo(r["team_id"].lower())}
            for idx, r in enumerate(rows)]


# ============================================================================
# 라이브 타이밍 엔진
#   하나의 백그라운드 태스크가: 세션 자동감지 → 라이브 폴링 → 전체 보드 방송
#     → 세션 종료 후 OpenF1 백필로 다시보기 생성(최근 3개 보관)
#     → 세션 없으면 폴백 리플레이
# ============================================================================
import re
import time as _time
import traceback
import xml.etree.ElementTree as ET
import concurrent.futures
from datetime import timedelta

REC_DIR = "recordings"          # 녹화 저장 폴더

# F1 공식 SignalR 피드 (FastF1) — 라이브 중 OpenF1 401 우회용
try:
    from f1feed import FEED
except Exception as _e:
    print(f"f1feed 로드 실패(FastF1 미설치?): {_e}")
    FEED = None

# 세션 종료 후 다시보기 백필용
try:
    from build_recordings import backfill_race
except Exception as _e:
    print(f"build_recordings 로드 실패: {_e}")
    backfill_race = None

LIVE_POLL_SEC = 3.0             # 라이브일 때 폴링/방송 주기(초)
IDLE_CHECK_SEC = 20.0          # 유휴(리플레이) 중 라이브 세션 확인 주기(초)
STALE_SEC = 300.0             # 이만큼 데이터가 끊기면 세션 종료로 판단(연기·연장 흡수)
KEEP_RECORDINGS = 3             # 보관할 최근 녹화 개수
BACKFILL_DELAY_SEC = 600        # 세션 종료 후 첫 백필 시도까지 대기(초)
BACKFILL_RETRY_SEC = 600        # OpenF1에 데이터가 아직 없을 때 재시도 간격(초)
BACKFILL_MAX_TRIES = 12         # 재시도 상한 — 약 2시간 기다려도 없으면 포기

os.makedirs(REC_DIR, exist_ok=True)

# --- 서버 공유 상태 ----------------------------------------------------------
CLIENTS = set()                 # 접속 중인 웹소켓들
STATE = {
    "mode": "replay",           # "live" | "replay"
    "session": "",
    "session_key": None,
    "session_start": None,      # 라이브 세션 시작 epoch(경과시간 계산용)
    "drivers": {},              # num(str) -> {acronym, name, team, color}
    "cars": [],                 # 마지막 보드(신규 접속자에게 즉시 전송)
}

# 최후의 폴백: 바레인 2024 리플레이
# 엔진(live_engine)은 파싱된 dict 가 필요해서 메모리에 올려두고,
# /api/replay 는 파싱 없이 원본 파일을 그대로 흘려보내려고 경로도 같이 들고 있는다.
FALLBACK_FILE = "live_replay.json"
try:
    with open(FALLBACK_FILE, "r", encoding="utf-8") as f:
        FALLBACK = json.load(f)
except FileNotFoundError:
    FALLBACK = None


# --- 포맷 헬퍼 (OpenF1 호출·시간 헬퍼는 openf1.py 로 분리) --------------------
def _fmt_gap(g):
    if g is None: return "-"
    if isinstance(g, str): return g
    if g == 0: return "LEADER"
    return f"+{g:.3f}"

def _fmt_int(v, pos):
    if pos == 1 or v is None: return "—"
    if isinstance(v, str): return v
    return f"+{v:.3f}"

def _latest_by(rows, key="driver_number", datekey="date"):
    """시간이 섞인 행 목록에서 드라이버별 '가장 최근' 행만 남깁니다."""
    out = {}
    for r in rows:
        k = r.get(key)
        if k is None:
            continue
        if k not in out or (r.get(datekey, "") > out[k].get(datekey, "")):
            out[k] = r
    return out

def _sector_colors(laps):
    """완주한 랩들을 시간순으로 훑어 섹터별 퍼플/그린/옐로 판정 -> {num: (s1,s2,s3)}."""
    events = []
    for lp in laps:
        n = lp.get("driver_number"); ds = lp.get("date_start")
        if n is None or not ds:
            continue
        t0 = _epoch(ds)
        s1 = lp.get("duration_sector_1"); s2 = lp.get("duration_sector_2"); s3 = lp.get("duration_sector_3")
        if s1: events.append((t0 + s1, n, 0, s1))
        if s1 and s2: events.append((t0 + s1 + s2, n, 1, s2))
        if lp.get("lap_duration"): events.append((t0 + lp["lap_duration"], n, 2, s3 or 0))
    events.sort(key=lambda e: e[0])
    sb = [None, None, None]; pb = {}; st = {}
    for t, n, s, dur in events:
        if not dur or dur <= 0:
            continue
        pb.setdefault(n, [None, None, None]); st.setdefault(n, [None, None, None])
        if sb[s] is None or dur < sb[s]:
            col = "purple"; sb[s] = dur; pb[n][s] = dur
        elif pb[n][s] is None or dur <= pb[n][s]:
            col = "green"; pb[n][s] = dur
        else:
            col = "yellow"
        st[n][s] = col
    return {n: tuple(v) for n, v in st.items()}


# --- 세션 감지 & 라이브 보드 조립 --------------------------------------------
def _fetch_latest_session():
    s = _get("sessions", {"session_key": "latest"})
    return (s[0] if isinstance(s, list) else s) if s else None

def _load_drivers(sk):
    out = {}
    for d in _get("drivers", {"session_key": sk}):
        n = d.get("driver_number")
        if n is None:
            continue
        out[str(n)] = {
            "acronym": d.get("name_acronym") or str(n),
            "name": d.get("full_name") or str(n),
            "team": d.get("team_name") or "",
            "color": d.get("team_colour") or "888888",
        }
    return out

_laps_cache = {"t": 0.0, "colors": {}}   # 섹터색은 15초마다만 갱신
_prev_cars = {}                          # 샘플 빠진 드라이버는 직전 값 유지

def _build_live_board(sk, drivers):
    """(cars, fresh) 반환. fresh=최근 표본이 실제로 들어왔는지(라이브 여부 판단용)."""
    now = _utcnow()
    hi = _stamp(now + timedelta(seconds=2))   # 상한 시각(살짝 여유) — 미래/주차샘플 배제
    car = _get("car_data", {"session_key": sk}, date_after=_stamp(now - timedelta(seconds=15)), date_before=hi)
    iv  = _get("intervals", {"session_key": sk}, date_after=_stamp(now - timedelta(seconds=45)), date_before=hi)
    pos = _get("position", {"session_key": sk}, date_after=_stamp(now - timedelta(minutes=10)), date_before=hi)
    loc = _get("location", {"session_key": sk}, date_after=_stamp(now - timedelta(seconds=15)), date_before=hi)
    fresh = bool(car) or bool(iv)
    lc = _latest_by(car); li = _latest_by(iv); lp = _latest_by(pos); ll = _latest_by(loc)

    if _time.time() - _laps_cache["t"] > 15:
        try:
            _laps_cache["colors"] = _sector_colors(_get("laps", {"session_key": sk}))
            _laps_cache["t"] = _time.time()
        except Exception:
            pass
    colors = _laps_cache["colors"]

    cars = []
    for numstr in drivers:
        n = int(numstr)
        prev = _prev_cars.get(n, {})
        cd = lc.get(n); ivv = li.get(n); pp = lp.get(n)
        posv = pp["position"] if pp else prev.get("pos")
        sc = colors.get(n, (None, None, None))
        # 서킷 맵 좌표 — (0,0)은 '수신 없음' 표본이라 직전 값 유지
        ld = ll.get(n)
        if ld and not (ld.get("x") == 0 and ld.get("y") == 0):
            x, y = ld.get("x"), ld.get("y")
        else:
            x, y = prev.get("x"), prev.get("y")
        cars.append({
            "num": n,
            "pos": posv,
            "speed": cd["speed"] if cd else prev.get("speed", 0),
            "rpm": cd["rpm"] if cd else prev.get("rpm", 0),
            "gear": cd.get("n_gear") if cd else prev.get("gear", 0),
            "gap": _fmt_gap(ivv["gap_to_leader"]) if ivv else prev.get("gap", "-"),
            "int": _fmt_int(ivv["interval"], posv or 99) if ivv else prev.get("int", "—"),
            "s1": sc[0], "s2": sc[1], "s3": sc[2],
            "x": x, "y": y,
        })
    cars.sort(key=lambda c: c["pos"] if c["pos"] else 99)
    _prev_cars.clear(); _prev_cars.update({c["num"]: c for c in cars})
    return cars, fresh


# --- 다시보기 백필 (라이브 녹화 대체) -----------------------------------------
# 라이브 중 방송 프레임을 그대로 저장하는 방식은 제거했다. 인증 없는 공식
# 피드는 순위 외 데이터(인터벌·텔레메트리)가 빠질 수 있어 녹화 품질이 낮고,
# 세션이 끝나면 OpenF1에 풀 데이터가 올라오므로 종료 후 내려받는 쪽이 항상
# 품질이 좋다. 데이터가 올라올 때까지 일정 간격으로 재시도한다.
_replay_refresh = {"flag": False}   # 백필 완료 → 엔진이 최신 다시보기를 다시 고르게 함

async def _backfill_after_session(session_key, name):
    """세션 종료 후 OpenF1 과거 데이터로 다시보기 파일을 만든다(본선 레이스만)."""
    if backfill_race is None or not session_key:
        return
    if "race" not in name.lower():      # 다시보기 슬롯은 본선 레이스만 채운다
        return
    label = name.split("·")[0].strip() or str(session_key)
    print(f"백필 예약: {label} (key {session_key}), OpenF1 데이터 대기")
    await asyncio.sleep(BACKFILL_DELAY_SEC)
    for attempt in range(1, BACKFILL_MAX_TRIES + 1):
        try:
            path = await asyncio.to_thread(backfill_race, session_key, label)
        except Exception as e:
            print(f"백필 시도 {attempt}/{BACKFILL_MAX_TRIES} 실패: {e}")
            path = None
        if path:
            print(f"백필 완료: {path}")
            _build_meta(path)                 # 새 녹화의 요약을 바로 만들어 둔다
            _prune_recordings()
            _replay_refresh["flag"] = True
            return
        await asyncio.sleep(BACKFILL_RETRY_SEC)
    print(f"백필 포기 (key {session_key}): OpenF1에 데이터가 올라오지 않음")

def _prune_recordings():
    files = [os.path.join(REC_DIR, f) for f in os.listdir(REC_DIR)
             if f.endswith(".json") and not f.endswith(META_SUFFIX)]
    files.sort(key=os.path.getmtime, reverse=True)
    for old in files[KEEP_RECORDINGS:]:
        try:
            os.remove(old); print(f"오래된 녹화 삭제: {old}")
        except OSError:
            pass
        try:
            os.remove(_meta_path(old))        # 사이드카도 같이 정리
        except OSError:
            pass

def _latest_recording():
    """재생할 수 있는 가장 최근 녹화(파싱된 dict). 없으면 None.

    후보는 반드시 _recording_files() 로 고른다. 예전에는 여기서 '.json' 으로만 걸러서
    요약 사이드카(.meta.json)까지 후보에 들어갔고, 사이드카는 녹화보다 나중에 만들어져
    mtime 이 더 최신이라 항상 그쪽이 뽑혔다. 사이드카에는 drivers/frames 가 없어서
    엔진이 KeyError 로 죽었다.

    깨졌거나 프레임이 없는 파일은 건너뛰고 그다음으로 최근 것을 본다.
    """
    try:
        files = _recording_files()
    except OSError:
        return None
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            print(f"녹화 로드 실패, 다음 후보로 ({path}): {e}")
            continue
        if isinstance(data, dict) and isinstance(data.get("frames"), list) and data["frames"]:
            return data
        print(f"재생할 프레임이 없는 녹화, 다음 후보로 ({path})")
    return None


# --- 방송 & 엔진 루프 --------------------------------------------------------
async def _broadcast(msg):
    for ws in list(CLIENTS):
        try:
            await ws.send_json(msg)
        except Exception:
            CLIENTS.discard(ws)

async def _send_meta(ws=None):
    msg = {"type": "meta", "session": STATE["session"],
           "drivers": STATE["drivers"], "live": STATE["mode"] == "live"}
    if ws is not None:
        await ws.send_json(msg)
    else:
        await _broadcast(msg)

async def live_engine():
    """세션 감지는 '스케줄'이 아니라 '데이터 흐름'으로 판단한다.
    - 최근 데이터가 들어오면 LIVE(폴링·방송).
    - STALE_SEC 만큼 끊기면 세션 종료로 보고 백필을 예약한 뒤 다시보기로 전환.
    이 방식이라 경기 연기·연장·red flag 로 공식 시각을 넘겨도 라이브가 이어진다."""
    print("라이브 엔진 시작: 데이터 흐름 기반 세션 감지")
    replay = None
    replay_i = 0
    last_check = 0.0     # 유휴 중 마지막으로 라이브를 확인한 시각
    # 마지막으로 신선한 데이터를 받은 시각. 0 이 아니라 '지금'으로 시작하는 이유:
    # 라이브 도중 엔진이 재시작되면 0 은 곧바로 "STALE_SEC 넘게 끊김"으로 읽혀서
    # 진행 중인 세션을 끝난 것으로 처리해 버린다.
    last_fresh = _time.time()

    while True:
        nowt = _time.time()

        # ============================ LIVE ============================
        if STATE["mode"] == "live":
            sk, name = STATE["session_key"], STATE["session"]
            if STATE.get("source") == "feed" and FEED:
                try:
                    cars, fresh = FEED.build_board()
                except Exception as e:
                    print("피드 보드 조립 오류:", e)
                    cars, fresh = None, False
            else:
                try:
                    cars, fresh = await asyncio.to_thread(_build_live_board, sk, STATE["drivers"])
                except Exception as e:
                    print("라이브 폴링 오류:", e)
                    cars, fresh = None, False

            if fresh:
                last_fresh = nowt
                # 피드 소스는 드라이버 명단(DriverList)이 뒤늦게 채워질 수 있음
                if STATE.get("source") == "feed" and FEED:
                    dm = FEED.drivers_meta()
                    if dm and dm != STATE["drivers"]:
                        STATE["drivers"] = dm
                        await _send_meta()
                STATE["cars"] = cars
                st = STATE.get("session_start")
                elapsed = max(0.0, _utcnow().timestamp() - st) if st else None
                await _broadcast({"type": "frame", "live": True, "session": name,
                                  "elapsed": elapsed, "cars": cars})
                await asyncio.sleep(LIVE_POLL_SEC)
            elif nowt - last_fresh > STALE_SEC:
                # 데이터가 오래 끊김 → 세션 종료로 판단, 백필 예약 후 다시보기로
                print(f"{name}: {int(STALE_SEC)}s간 데이터 없음 → 세션 종료, 백필 예약")
                asyncio.create_task(_backfill_after_session(sk, name))
                STATE["mode"] = "replay"; replay = None; last_check = 0.0
            else:
                await asyncio.sleep(LIVE_POLL_SEC)   # 일시적 끊김(피트·중계 지연) — 계속 대기

        # ========================= 유휴/리플레이 =========================
        else:
            # 0) F1 공식 피드(FastF1)가 신선한 데이터를 받고 있으면 즉시 LIVE 진입
            if FEED and FEED.is_fresh():
                w = FEED.window or {}
                sk = w.get("session_key") or int(nowt)
                name = FEED.session_name()
                STATE.update(mode="live", session_key=sk, session=name, source="feed")
                try:
                    STATE["session_start"] = _epoch(w["start"]) if w.get("start") else None
                except Exception:
                    STATE["session_start"] = None
                STATE["drivers"] = FEED.drivers_meta()
                _prev_cars.clear()
                last_fresh = nowt
                await _send_meta()
                print(f"LIVE 전환(F1 공식 피드): {name}")
                continue

            # 폴백 재생 중에는 과도한 호출을 막으려 주기적으로만 라이브를 확인
            if nowt - last_check > IDLE_CHECK_SEC:
                last_check = nowt
                try:
                    session = await asyncio.to_thread(_fetch_latest_session)
                    if session:
                        sk = session["session_key"]
                        probe = await asyncio.to_thread(
                            _get, "car_data", {"session_key": sk},
                            _stamp(_utcnow() - timedelta(seconds=90)))
                        if probe:      # 최근 90초 내 데이터 존재 → 라이브 진입
                            name = f'{session.get("country_name","")} · {session.get("session_name","")}'
                            STATE.update(mode="live", session_key=sk, session=name, source="openf1")
                            try:
                                STATE["session_start"] = _epoch(session["date_start"])
                            except Exception:
                                STATE["session_start"] = None
                            STATE["drivers"] = await asyncio.to_thread(_load_drivers, sk)
                            _prev_cars.clear()
                            last_fresh = nowt
                            await _send_meta()
                            print(f"LIVE 전환: {name} (key {sk})")
                            continue
                except Exception as e:
                    print("세션 확인 오류:", e)

            # 백필이 새 다시보기를 만들었으면 최신 녹화로 다시 고른다
            if _replay_refresh["flag"]:
                _replay_refresh["flag"] = False
                replay = None

            if replay is None:
                # 20MB JSON 파싱은 수 초가 걸린다 → 스레드로 넘겨 이벤트 루프를 막지 않는다
                replay = await asyncio.to_thread(_latest_recording) or FALLBACK
                replay_i = 0
                STATE["mode"] = "replay"
                STATE["session"] = (replay.get("session", "") + " (다시보기)") if replay else "리플레이 없음"
                STATE["drivers"] = replay.get("drivers", {}) if replay else {}
                await _send_meta()
                print(f"REPLAY 모드: {STATE['session']}")

            if replay and replay.get("frames"):
                frame = replay["frames"][replay_i % len(replay["frames"])]
                replay_i += 1
                STATE["cars"] = frame["cars"]
                await _broadcast({"type": "frame", "live": False,
                                  "session": STATE["session"], "cars": frame["cars"]})
                await asyncio.sleep(replay.get("step", 0.5))
            else:
                await asyncio.sleep(3.0)


async def _feed_watcher():
    """세션 시작 5분 전 ~ 종료 30분 후 사이에만 F1 공식 피드 수신기를 돌린다."""
    if FEED is None:
        return
    while True:
        try:
            now = _utcnow().timestamp()
            win = None
            for s in SCHEDULE:
                if _epoch(s["start"]) - 300 <= now <= _epoch(s["end"]) + 1800:
                    win = s
                    break
            if win:
                FEED.ensure_started(win)
            else:
                FEED.ensure_stopped()
        except Exception as e:
            print("피드 워처 오류:", e)
        await asyncio.sleep(30)


@app.get("/api/feed_status")
async def feed_status():
    """F1 공식 피드 수신 상태 (라이브 테스트/디버깅용)."""
    if FEED is None:
        return {"error": "f1feed 모듈이 로드되지 않음"}
    return FEED.status()


ENGINE_RESTART_SEC = 5.0        # 엔진이 예외로 죽었을 때 다시 띄우기까지 대기(초)

async def _engine_supervisor():
    """live_engine 이 예외로 끝나면 다시 띄운다.

    엔진은 create_task 로 띄운 백그라운드 태스크라, 처리 안 된 예외가 하나만 나도
    아무 흔적 없이 끝나고 그 뒤로는 방송도 라이브 감지도 영영 멈춘다(서버는 멀쩡해
    보인다). 원인을 로그로 남기고 잠시 뒤 재시작한다.
    """
    while True:
        try:
            await live_engine()
            print("라이브 엔진이 예기치 않게 종료됨 → 재시작")
        except asyncio.CancelledError:
            raise                           # 서버 종료 — 그대로 끝낸다
        except Exception:
            print("라이브 엔진 오류 → 재시작 예정:")
            traceback.print_exc()
        await asyncio.sleep(ENGINE_RESTART_SEC)


@app.on_event("startup")
async def _start_engine():
    asyncio.create_task(_engine_supervisor())
    asyncio.create_task(_feed_watcher())


@app.websocket("/ws/f1")
async def ws_f1(websocket: WebSocket):
    await websocket.accept()
    CLIENTS.add(websocket)
    print(f"WS 접속 (총 {len(CLIENTS)}명)")
    try:
        await _send_meta(websocket)                 # 접속 즉시 현재 메타 + 마지막 보드
        if STATE["cars"]:
            await websocket.send_json({"type": "frame", "live": STATE["mode"] == "live",
                                       "session": STATE["session"], "cars": STATE["cars"]})
        while True:
            await websocket.receive_text()          # 클라는 안 보냄 → 끊길 때까지 대기
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        CLIENTS.discard(websocket)
        print(f"WS 접속 종료 (총 {len(CLIENTS)}명)")


# ============================================================================
# 시즌 일정 (일정 탭 카운트다운 · 피드 수신 시간창 · 오프시즌 판정)
#   - 올해 일정을 받고, 올해 남은 세션이 없으면 내년 일정까지 이어 붙인다.
#     → 시즌이 끝나도 "다음 세션"이 비지 않고 내년 개막까지 카운트다운된다.
#   - 시작 시 1회 + 6시간마다 다시 받는다(서버를 안 껐다 켜도 새 일정이 들어온다).
#   - 라이브 세션 중엔 OpenF1이 401로 막히므로, 성공할 때마다 파일로 캐시해두고
#     실패하면 캐시를 쓴다 → 라이브 중 재시작해도 일정 탭이 안 깨진다.
# ============================================================================
SCHED_CACHE = "schedule_cache.json"
SCHEDULE_REFRESH_SEC = 6 * 3600


def _meeting_names(year):
    """{meeting_key: "Bahrain Grand Prix"} — 일정 화면의 카드 제목용. 실패하면 빈 dict.

    세션 목록에는 그랑프리 이름이 없다. 이름은 '있으면 좋은 것'이라 실패해도 일정은 쓴다
    (화면이 국가명으로 대신한다).
    """
    try:
        return {m["meeting_key"]: m.get("meeting_name") or ""
                for m in _get("meetings", {"year": year}) if m.get("meeting_key") is not None}
    except Exception as e:
        print(f"{year} 그랑프리 이름 조회 실패(국가명으로 대신): {e}")
        return {}


def _fetch_sessions(year):
    """OpenF1 에서 year 시즌 세션 목록(시작 시각순). 취소된 세션은 뺀다."""
    raw = [s for s in _get("sessions", {"year": year})
           if s.get("date_start") and s.get("date_end") and not s.get("is_cancelled")]
    names = _meeting_names(year) if raw else {}
    return sorted(
        [
            {
                "session_key": s["session_key"],
                "name": s.get("session_name", ""),
                "country": s.get("country_name", ""),
                "circuit": s.get("circuit_short_name", ""),
                "start": s.get("date_start"),
                "end": s.get("date_end"),
                "year": year,
                "meeting_key": s.get("meeting_key"),          # 그랑프리 단위로 묶는 열쇠
                "meeting": names.get(s.get("meeting_key"), ""),
            }
            for s in raw
        ],
        key=lambda x: x["start"],
    )


def _fetch_schedule(now=None):
    """올해 일정 + (올해 남은 세션이 없으면) 내년 일정. 올해 조회 실패는 예외."""
    now = now or _utcnow()
    ts = now.timestamp()
    sched = _fetch_sessions(now.year)
    if not any(_epoch(s["end"]) >= ts for s in sched):
        try:
            sched += _fetch_sessions(now.year + 1)
        except Exception as e:      # 내년 일정은 '있으면 좋은 것' — 실패해도 올해 것은 쓴다
            print(f"{now.year + 1} 일정 조회 실패(올해 일정만 사용): {e}")
    return sched


def _save_schedule_cache(sched):
    try:
        with open(SCHED_CACHE, "w", encoding="utf-8") as f:
            json.dump(sched, f, ensure_ascii=False)
    except OSError as e:
        print(f"일정 캐시 저장 실패: {e}")


def _load_schedule():
    """시작 시 일정 로드. 실패하면 이전에 저장해 둔 캐시, 그것도 없으면 빈 목록."""
    try:
        sched = _fetch_schedule()
        if not sched:
            raise RuntimeError("빈 응답")
        _save_schedule_cache(sched)
        print(f"일정 로드 완료: {len(sched)} 세션 (캐시 저장)")
        return sched
    except Exception as e:
        # OpenF1 접근 실패(라이브 세션 차단 등) → 이전에 저장해 둔 캐시 사용
        try:
            with open(SCHED_CACHE, "r", encoding="utf-8") as f:
                sched = json.load(f)
            print(f"OpenF1 일정 접근 실패 → 캐시 사용 ({len(sched)} 세션): {e}")
            return sched
        except Exception:
            print(f"일정 로드 실패 (캐시도 없음): {e}")
            return []


SCHEDULE = _load_schedule()


async def _schedule_refresher():
    """6시간마다 일정을 다시 받는다. 실패하면 기존 일정을 그대로 둔다."""
    global SCHEDULE
    while True:
        await asyncio.sleep(SCHEDULE_REFRESH_SEC)
        try:
            sched = await asyncio.to_thread(_fetch_schedule)
            if sched:
                SCHEDULE = sched
                _save_schedule_cache(sched)
        except Exception as e:
            print(f"일정 갱신 실패, 기존 일정 유지: {e}")


@app.on_event("startup")
async def _start_schedule_refresher():
    asyncio.create_task(_schedule_refresher())


def _sched_year(s):
    """세션이 속한 시즌. 옛 캐시 파일에는 year 가 없어 시작 시각에서 읽는다."""
    return s.get("year") or int(s["start"][:4])


def _season_info(now=None):
    """순위 시즌(DB)과 일정을 합쳐 '지금 어느 시즌의 어떤 시점인지'를 정리한다."""
    now = now or _utcnow()
    ts = now.timestamp()
    upcoming = [s for s in SCHEDULE if _epoch(s["end"]) >= ts]
    nxt = upcoming[0] if upcoming else None

    with get_conn() as conn:
        year, rnd, total = _stored_season(conn)
        # 오프시즌: 순위 시즌의 세션이 더 남아 있지 않다.
        #   - 다음 세션이 아예 없거나(내년 일정 미발표)
        #   - 다음 세션이 다른 해의 것(내년 개막 대기, 또는 새해인데 1라운드 전)
        # 일정을 아예 못 받은 경우(SCHEDULE 비어 있음)는 '모름'이라 오프시즌으로 보지 않는다.
        # 시즌 중에 일정 조회가 실패했다고 선두를 챔피언으로 내걸면 안 된다.
        offseason = bool(year and SCHEDULE and (nxt is None or _sched_year(nxt) != year))
        # 최종 확정: 마지막 레이스 직후 몇 시간은 순위가 아직 한 라운드 뒤처져 있다.
        # 그 사이엔 '종료'지만 '확정'은 아니다. 총 라운드 수를 모르면 종료만으로 본다.
        final = offseason and (total is None or (rnd or 0) >= total)

        champion = team = None
        if final:
            d = conn.execute("""
                SELECT d.driver_id, d.driver_number, d.driver_name, c.team_name, d.points,
                       COALESCE(p.image_url, '/static/images/default.svg') AS image_url
                FROM drivers d
                JOIN constructors c ON d.team_id = c.team_id
                LEFT JOIN driver_profiles p ON d.driver_number = p.driver_number
                ORDER BY d.points DESC LIMIT 1
            """).fetchone()
            if d:
                champion = {"id": d["driver_id"], "name": d["driver_name"], "team": d["team_name"],
                            "number": d["driver_number"], "points": d["points"],
                            "image_url": d["image_url"]}
            c = conn.execute(
                "SELECT team_id, team_name, points FROM constructors ORDER BY points DESC, rowid LIMIT 1"
            ).fetchone()
            if c:
                team = {"id": c["team_id"].lower(), "team": c["team_name"], "points": c["points"],
                        "logo": team_logo(c["team_id"].lower())}

    next_season = opener = None
    if offseason:
        next_season = _sched_year(nxt) if nxt else year + 1
        race = next((s for s in upcoming
                     if _sched_year(s) == next_season and s["name"] == "Race"), None)
        if race:
            opener = {"country": race["country"], "circuit": race["circuit"],
                      "start": race["start"]}

    top = year or now.year
    return {
        "year": year, "round": rnd, "total_rounds": total,
        "offseason": offseason, "final": final,
        "champion": champion, "constructor_champion": team,
        "next_season": next_season, "opener": opener,
        "result_years": list(range(top, FIRST_RESULTS_YEAR - 1, -1)),
    }


# def 인 이유는 위 순위 API와 같다(DB 호출이 블로킹 → 스레드풀에서 실행).
@app.get("/api/season", response_model=SeasonInfo)
def get_season():
    return _season_info()


# 녹화 파일은 한 개가 20MB쯤 된다. 목록을 보여주려고 매번 통째로 파싱하면
# 파일당 1.5~2.5초가 걸리고, 그동안 이벤트 루프가 멈춰 라이브 보드 방송까지 끊긴다.
# 그래서 요약 정보(key/session/frames/duration)만 담은 수백 바이트짜리 사이드카를
# 녹화 옆에 두고, 목록은 그것만 읽는다.
META_SUFFIX = ".meta.json"


def _meta_path(rec_path):
    return rec_path[:-len(".json")] + META_SUFFIX


def _recording_files():
    files = [os.path.join(REC_DIR, f) for f in os.listdir(REC_DIR)
             if f.endswith(".json") and not f.endswith(META_SUFFIX)]   # 사이드카는 녹화가 아니다
    files.sort(key=os.path.getmtime, reverse=True)   # 최신순
    return files


def _build_meta(rec_path):
    """녹화를 한 번 파싱해 요약을 뽑고 사이드카로 저장한다. 실패하면 None."""
    try:
        with open(rec_path, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception as e:
        print(f"녹화 메타 생성 실패 ({rec_path}): {e}")
        return None
    frames = d.get("frames", [])
    meta = {
        "key": d.get("session_key"),
        "session": d.get("session", ""),
        "frames": len(frames),
        "duration": max(0, len(frames) - 1) * d.get("step", LIVE_POLL_SEC),
    }
    try:
        with open(_meta_path(rec_path), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
    except OSError as e:
        print(f"녹화 메타 저장 실패 ({rec_path}): {e}")    # 저장만 실패해도 값은 쓴다
    return meta


def _read_meta(rec_path):
    """녹화 요약. 사이드카가 있으면 그것만 읽고(수백 바이트),
    없으면 이번 한 번만 원본을 파싱해 사이드카를 만들어 둔다."""
    try:
        with open(_meta_path(rec_path), "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return _build_meta(rec_path)


def _warm_recording_meta():
    """사이드카가 없는 기존 녹화들을 미리 만들어 둔다(첫 방문자가 비용을 물지 않게)."""
    try:
        targets = [p for p in _recording_files() if not os.path.exists(_meta_path(p))]
    except OSError:
        return
    for p in targets:
        _build_meta(p)
    if targets:
        print(f"녹화 메타 사이드카 {len(targets)}건 생성")


# async 가 아닌 이유: 파일 I/O 는 동기(블로킹)라서 async 로 두면 이벤트 루프를 잡아먹고
# 라이브 타이밍 방송이 함께 끊긴다. def 로 두면 FastAPI 가 스레드풀에서 실행한다.
@app.get("/api/recordings", response_model=list[RecordingMeta])
def list_recordings():
    """저장된 녹화 목록(최신순, 최대 KEEP_RECORDINGS개). 드롭다운 채우기용."""
    out = []
    for p in _recording_files()[:KEEP_RECORDINGS]:
        meta = _read_meta(p)
        if meta:
            out.append(meta)
    return out


@app.get("/api/replay")
def get_replay(key: str = None):
    """다시보기 소스 전체를 반환. key 없거나 'test' → 바레인 폴백,
    key=세션키 → 해당 녹화. 프런트가 통째로 받아 로컬에서 재생/스크럽.

    파일을 파싱하지 않고 FileResponse 로 그대로 흘려보낸다. 예전에는 20MB JSON을
    파싱해서 다시 JSON으로 직렬화해 돌려줬는데, 어차피 내용을 건드리지 않으므로
    낭비였다(요청당 수 초 + 수십 MB 메모리).
    """
    if key and key != "test":
        for p in _recording_files():
            meta = _read_meta(p)
            if meta and str(meta.get("key")) == str(key):
                return FileResponse(p, media_type="application/json")
    if os.path.exists(FALLBACK_FILE):
        return FileResponse(FALLBACK_FILE, media_type="application/json")
    return FALLBACK or {"session": "", "step": 0.5, "drivers": {}, "frames": []}


@app.get("/api/schedule")
async def get_schedule():
    now = _utcnow().timestamp()
    upcoming = [s for s in SCHEDULE if _epoch(s["end"]) >= now]   # 아직 안 끝난 세션들
    nxt = upcoming[0] if upcoming else None
    live_now = None
    if nxt and _epoch(nxt["start"]) - 120 <= now <= _epoch(nxt["end"]) + 900:
        live_now = nxt
    return {"next": nxt, "live_now": live_now, "upcoming": upcoming[:8]}


# ---- 시즌 일정: 세션을 그랑프리(미팅) 단위로 묶은 것 — 일정 화면의 라운드 카드 ----
MEETING_GAP_SEC = 5 * 86400     # 같은 서킷이라도 이만큼 떨어지면 다른 행사(테스트 2회, 테스트→개막전)


def _calendar_default_year(now):
    """보여줄 시즌: 남은 세션이 있으면 그 시즌, 없으면 일정에 있는 가장 최근 시즌."""
    ts = now.timestamp()
    nxt = next((s for s in SCHEDULE if _epoch(s["end"]) >= ts), None)
    if nxt:
        return _sched_year(nxt)
    return max((_sched_year(s) for s in SCHEDULE), default=None)


def _calendar_rounds(year, now=None):
    """SCHEDULE 의 year 시즌 세션 → 그랑프리별 묶음(시작순)."""
    ts = (now or _utcnow()).timestamp()
    groups = []
    for s in SCHEDULE:
        if _sched_year(s) != year:
            continue
        # 옛 캐시 파일에는 meeting_key 가 없다 → 서킷 이름으로 대신한다
        key = s.get("meeting_key") or s.get("circuit")
        last = groups[-1] if groups else None
        if last and last["key"] == key and _epoch(s["start"]) - _epoch(last["items"][-1]["start"]) < MEETING_GAP_SEC:
            last["items"].append(s)
        else:
            groups.append({"key": key, "items": [s]})

    race_rounds = cached_race_rounds(year)
    rounds, seq, next_marked = [], 0, False
    for g in groups:
        items = g["items"]
        first, last = items[0], items[-1]
        race = next((x for x in items if x["name"] == "Race"), None)
        testing = race is None                       # 레이스가 없는 행사 = 테스트
        if not testing:
            seq += 1
        end = max(_epoch(x["end"]) for x in items)
        if end < ts:
            status = "done"
        elif _epoch(first["start"]) <= ts:
            status = "live"
        else:
            status = "upcoming" if next_marked else "next"
        if status != "done":
            next_marked = True                       # '다음'은 아직 안 끝난 첫 행사 하나뿐
        rounds.append({
            "round": None if testing else seq,
            "results_round": race_rounds.get(race["start"][:10]) if race else None,
            "name": next((x.get("meeting") for x in items if x.get("meeting")), ""),
            "country": first.get("country", ""),
            "circuit": first.get("circuit", ""),
            "start": first["start"],
            "end": max(items, key=lambda x: _epoch(x["end"]))["end"],
            "sprint": any(x["name"].startswith("Sprint") for x in items),
            "testing": testing,
            "status": status,
            "sessions": [{"name": x["name"], "start": x["start"], "end": x["end"]} for x in items],
        })
    return rounds


@app.get("/api/calendar", response_model=Calendar)
async def get_calendar(year: Optional[int] = None):
    now = _utcnow()
    years = sorted({_sched_year(s) for s in SCHEDULE}, reverse=True)
    if year not in years:
        year = _calendar_default_year(now)
    return {"year": year, "years": years, "rounds": _calendar_rounds(year, now) if year else []}


# ============================================================================
# 기능별 라우터 등록 (뉴스·커뮤니티·결과는 별도 모듈로 분리)
#   공용 저수준 유틸은 openf1.py 에 있어 이 세 모듈은 server 를 역참조하지 않는다.
# ============================================================================
from news import router as news_router
from community import router as community_router
from results import router as results_router
from drivers import router as drivers_router
from teams import router as teams_router, team_logo
from progress import router as progress_router

app.include_router(news_router)
app.include_router(community_router)
app.include_router(results_router)
app.include_router(drivers_router)
app.include_router(teams_router)
app.include_router(progress_router)
