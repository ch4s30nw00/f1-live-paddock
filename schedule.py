"""시즌 일정과 시즌 상태.

일정 탭의 카운트다운, 라운드 카드, 홈 화면의 오프시즌 판정, 라이브 엔진의 피드 수신
시간창이 전부 여기서 받은 세션 목록(SCHEDULE)을 쓴다.

일정 받기:
  - 올해 일정을 받고, 올해 남은 세션이 없으면 내년 일정까지 이어 붙인다.
    → 시즌이 끝나도 "다음 세션"이 비지 않고 내년 개막까지 카운트다운된다.
  - 시작 시 1회 + 6시간마다 다시 받는다(서버를 안 껐다 켜도 새 일정이 들어온다).
  - 라이브 세션 중엔 OpenF1 이 401 로 막히므로, 성공할 때마다 파일로 캐시해 두고
    실패하면 캐시를 쓴다 → 라이브 중 재시작해도 일정 탭이 안 깨진다.

시즌 상태(_season_info):
  순위 시즌(DB, standings.py 가 기록)과 일정을 합쳐 '지금이 시즌 중인지, 끝났는지'를 정한다.
  오프시즌 = 다음 세션이 없거나, 다음 세션이 순위 시즌과 다른 해의 것일 때.

SCHEDULE 은 갱신될 때마다 새 목록으로 통째로 바뀐다. 다른 모듈은 값을 복사해 두지 말고
schedule.SCHEDULE 로 그때그때 읽어야 한다.

server.py 는 router 를 등록하고 start() 를 부르기만 한다.
"""
import json
import re
import asyncio
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

from db import get_conn, stored_season
from log_config import get_logger
from openf1 import _get, _utcnow, _epoch
from results import FIRST_RESULTS_YEAR, cached_race_rounds
from schemas import SeasonInfo, Calendar
from teams import team_logo

log = get_logger(__name__)
router = APIRouter()

SCHED_CACHE = "schedule_cache.json"
SCHEDULE_REFRESH_SEC = 6 * 3600
LAST_REFRESH_AT = None          # 마지막 일정 로드·갱신 시각(UTC ISO)


def _meeting_names(year):
    """{meeting_key: "Bahrain Grand Prix"} — 일정 화면의 카드 제목용. 실패하면 빈 dict.

    세션 목록에는 그랑프리 이름이 없다. 이름은 '있으면 좋은 것'이라 실패해도 일정은 쓴다
    (화면이 국가명으로 대신한다).
    """
    try:
        return {m["meeting_key"]: m.get("meeting_name") or ""
                for m in _get("meetings", {"year": year}) if m.get("meeting_key") is not None}
    except Exception as e:
        log.warning("%s 그랑프리 이름 조회 실패(국가명으로 대신): %s", year, e)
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
            log.warning("%s 일정 조회 실패(올해 일정만 사용): %s", now.year + 1, e)
    return sched


def _save_schedule_cache(sched):
    try:
        with open(SCHED_CACHE, "w", encoding="utf-8") as f:
            json.dump(sched, f, ensure_ascii=False)
    except OSError as e:
        log.warning("일정 캐시 저장 실패: %s", e)


def _load_schedule():
    """시작 시 일정 로드. 실패하면 이전에 저장해 둔 캐시, 그것도 없으면 빈 목록."""
    global LAST_REFRESH_AT
    try:
        sched = _fetch_schedule()
        if not sched:
            raise RuntimeError("빈 응답")
        _save_schedule_cache(sched)
        LAST_REFRESH_AT = _utcnow().isoformat()
        log.info("일정 로드 완료: %d 세션 (캐시 저장)", len(sched))
        return sched
    except Exception as e:
        # OpenF1 접근 실패(라이브 세션 차단 등) → 이전에 저장해 둔 캐시 사용
        try:
            with open(SCHED_CACHE, "r", encoding="utf-8") as f:
                sched = json.load(f)
            LAST_REFRESH_AT = _utcnow().isoformat()
            log.warning("OpenF1 일정 접근 실패 → 캐시 사용 (%d 세션): %s", len(sched), e)
            return sched
        except Exception:
            log.warning("일정 로드 실패 (캐시도 없음): %s", e)
            return []


SCHEDULE = _load_schedule()


async def _schedule_refresher():
    """6시간마다 일정을 다시 받는다. 실패하면 기존 일정을 그대로 둔다."""
    global SCHEDULE, LAST_REFRESH_AT
    while True:
        await asyncio.sleep(SCHEDULE_REFRESH_SEC)
        try:
            sched = await asyncio.to_thread(_fetch_schedule)
            if sched:
                SCHEDULE = sched
                _save_schedule_cache(sched)
                LAST_REFRESH_AT = _utcnow().isoformat()
        except Exception as e:
            log.warning("일정 갱신 실패, 기존 일정 유지: %s", e)


def start():
    """서버가 뜰 때 한 번 부른다: 일정 새로고침 루프를 백그라운드로 띄운다."""
    return [asyncio.create_task(_schedule_refresher())]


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
        year, rnd, total = stored_season(conn)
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
@router.get("/api/season", response_model=SeasonInfo)
def get_season():
    return _season_info()


@router.get("/api/schedule")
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


@router.get("/api/calendar", response_model=Calendar)
async def get_calendar(year: Optional[int] = None):
    now = _utcnow()
    years = sorted({_sched_year(s) for s in SCHEDULE}, reverse=True)
    if year not in years:
        year = _calendar_default_year(now)
    return {"year": year, "years": years, "rounds": _calendar_rounds(year, now) if year else []}


def _ics_escape(text):
    """RFC 5545 TEXT 값 이스케이프."""
    s = str(text or "")
    return s.replace("\\", "\\\\").replace("\r\n", "\\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def _ics_dt(iso):
    """ISO 시각 → UTC ICS 시각(YYYYMMDDTHHMMSSZ)."""
    dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _build_ics(year, rounds, now=None):
    """라운드 목록을 RFC 5545 iCalendar(.ics) 문자열로 직렬화한다."""
    stamp = (now or _utcnow()).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    cal_name = f"F1 {year} Schedule" if year else "F1 Schedule"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//F1 Live Paddock//Schedule//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(cal_name)}",
    ]
    for r in rounds:
        gp = r.get("name") or (f"{r.get('country', '')} Grand Prix".strip() if not r.get("testing") else "Pre-Season Testing")
        loc = ", ".join(x for x in (r.get("circuit"), r.get("country")) if x)
        tag = f"r{r['round']}" if r.get("round") is not None else "test"
        for idx, s in enumerate(r.get("sessions") or []):
            slug = re.sub(r"[^a-z0-9]+", "-", (s.get("name") or "").lower()).strip("-") or str(idx)
            uid = f"f1-{year or 0}-{tag}-{slug}-{_ics_dt(s['start'])}@f1-live-paddock"
            summary = f"F1 {gp} - {s.get('name', '')}".strip(" -")
            desc = f"{gp} ({s.get('name', '')})" + (f" · Round {r['round']}" if r.get("round") is not None else "")
            lines.extend([
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{stamp}",
                f"DTSTART:{_ics_dt(s['start'])}",
                f"DTEND:{_ics_dt(s['end'])}",
                f"SUMMARY:{_ics_escape(summary)}",
                *( [f"LOCATION:{_ics_escape(loc)}"] if loc else [] ),
                f"DESCRIPTION:{_ics_escape(desc)}",
                "END:VEVENT",
            ])
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


@router.get("/api/calendar.ics")
async def get_calendar_ics(year: Optional[int] = None, round: Optional[int] = None):
    """시즌 전체 또는 특정 라운드의 일정을 iCalendar(.ics) 파일로 내려준다."""
    now = _utcnow()
    years = sorted({_sched_year(s) for s in SCHEDULE}, reverse=True)
    if year is None:
        year = _calendar_default_year(now)
    elif year not in years:
        return JSONResponse({"error": "not_found"}, status_code=404)
    rounds = _calendar_rounds(year, now) if year else []
    if round is not None:
        rounds = [r for r in rounds if r.get("round") == round]
        if not rounds:
            return JSONResponse({"error": "not_found"}, status_code=404)
    filename = f"f1-{year or 'schedule'}{f'-r{round}' if round is not None else ''}.ics"
    return Response(
        content=_build_ics(year, rounds, now),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
