"""무거운 화면의 자료를 방문자보다 먼저 받아 둔다(캐시 예열).

시즌 결산·시나리오·포인트 추이·최근 그랑프리는 저장본이 없으면 외부 API 를 10번 가까이 불러야 해서,
처음 여는 사람이 몇 초를 기다린다. 그 기다림을 서버가 미리 치른다.

  언제:   서버가 뜬 직후 한 번, 그 뒤로는 순위 동기화(15분마다)가 끝날 때마다.
          새 라운드가 순위에 반영되면 캐시 열쇠가 바뀌므로 그때 새로 받고, 아니면 파일만 읽고 끝난다.
  천천히: 호출 한도는 방문자와 나눠 쓰는 것이라, 쓴 호출 수만큼 쉬어 간다. 제한에 걸리거나 덜 받은
          것은 줄 맨 뒤로 보내 나중에 다시 해 보고, 그래도 안 되면 다음 주기로 넘긴다.

여기서 받는 중인 것을 방문자가 열면 따로 받지 않고 이 결과를 함께 기다린다(results.single_flight).
옛 그랑프리와 드라이버·팀 상세는 가짓수가 많아 미리 받지 않는다 — 처음 열 때 받는다.
"""
import asyncio
from collections import deque

from db import get_conn, stored_season
from laps import _saved_laps, load_laps
from log_config import get_logger
from openf1 import OpenF1Busy
from results import (FIRST_RESULTS_YEAR, JolpicaBusy, _gp_cacheable, jolpica_calls, jolpica_retry_in,
                     load_gp, load_races)
from season_data import season_rounds

log = get_logger(__name__)

BOOT_DELAY = 10          # 서버가 뜨며 하는 다른 조회가 먼저 끝나게
REST_PER_CALL = 7.5      # Jolpica 호출 하나마다 쉬는 시간(초). 한도가 시간당 500회(7.2초에 한 번)다
BUSY_REST = 30           # 제한에 걸렸거나 덜 받았을 때 물러나는 시간(초). OpenF1 은 분당 횟수로 센다
TRIES = 3                # 한 번 도는 동안 한 자료를 해 보는 횟수


class Unfinished(Exception):
    """받기는 했지만 일부가 빠져 저장되지 않았다."""


def _gp(year, rnd):
    if not _gp_cacheable(load_gp(year, rnd)):
        raise Unfinished("일부만 받음")


def _laps(year, rnd):
    load_laps(year, rnd)
    if not _saved_laps(year, rnd):
        raise Unfinished("일부만 받음")


def targets():
    """[(이름, 받는 함수)] — 급한 것부터. 받는 함수는 저장본이 있으면 외부 호출 없이 끝난다."""
    with get_conn() as conn:
        year, rnd, _ = stored_season(conn)
    if not year:
        return []
    out = []
    if rnd:
        out += [(f"{year} 시즌 결과", lambda: season_rounds(year, rnd)),
                (f"{year} R{rnd} 결과", lambda: _gp(year, rnd)),
                (f"{year} R{rnd} 랩타임", lambda: _laps(year, rnd))]
    for y in range(year - 1, FIRST_RESULTS_YEAR - 1, -1):
        out += [(f"{y} 시즌 목록", lambda y=y: load_races(y)),
                (f"{y} 시즌 결과", lambda y=y: season_rounds(y, "final"))]      # recap.py 와 같은 열쇠
    return out


async def run():
    """저장되지 않은 것만 하나씩 받는다. 무엇이 실패해도 부른 쪽(순위 동기화)은 계속 돌아야 한다."""
    try:
        todo = deque((name, load, 1) for name, load in await asyncio.to_thread(targets))
    except Exception as e:
        log.warning("미리 받을 목록을 만들지 못함: %s", e)
        return
    done = []
    while todo:
        name, load, attempt = todo.popleft()
        before = jolpica_calls()
        rest = 0
        try:
            await asyncio.to_thread(load)
            if attempt > 1 or jolpica_calls() != before:
                done.append(name)
        except (JolpicaBusy, OpenF1Busy, Unfinished) as e:
            if attempt < TRIES:
                todo.append((name, load, attempt + 1))
            else:
                log.warning("미리 받기 미룸(%s), 다음 주기에 다시 시도: %s", name, e)
            rest = jolpica_retry_in() + BUSY_REST
        except Exception as e:
            log.warning("미리 받기 실패(%s), 다음 주기에 다시 시도: %s", name, e)
        # 방문자가 그사이 쓴 호출도 든다 → 바쁠수록 더 천천히 간다
        rest = max(rest, (jolpica_calls() - before) * REST_PER_CALL)
        if rest:
            await asyncio.sleep(rest)
    if done:
        log.info("미리 받음: %s", ", ".join(done))


async def _boot():
    await asyncio.sleep(BOOT_DELAY)
    await run()


def start():
    """서버가 뜰 때 한 번 부른다. 그 뒤로는 standings 가 동기화를 마칠 때마다 run() 을 부른다."""
    return [asyncio.create_task(_boot())]
