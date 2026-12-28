"""챔피언 시나리오 — 남은(또는 이미 치른) 레이스의 순위를 바꾸면 누가 챔피언이 되는지.

  기준점(after): 그 라운드까지의 점수에서 시작한다. 시즌 중에는 마지막으로 끝난 라운드,
                 시즌이 끝났으면 '아직 챔피언이 정해지지 않았던 마지막 라운드'로 되감는다.
  바꾼 순위(picks): "21r:antonelli=1,russell=0;21s:norris=2"
                 21 = 라운드, r = 레이스 / s = 스프린트, 0 = 점수 없음(리타이어).
  이미 치른 라운드는 실제 결과가 바탕이다. 누군가를 옮기면 나머지는 원래 순서대로 빈자리를
  채운다. 아직 안 치른 라운드는 바탕이 없으므로 고른 드라이버만 점수를 얻는다.
  손대지 않은 라운드는 실제로 받은 점수를 그대로 쓴다(단축된 레이스의 절반 점수 등).

server.py 는 이 모듈의 router 를 등록만 한다.
"""
import re
from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from db import get_conn, stored_season
from log_config import get_logger
from progress import _num
from results import race_calendar
from season_data import load_error, season_rounds

log = get_logger(__name__)
router = APIRouter()

RACE_POINTS = (25, 18, 15, 12, 10, 8, 6, 4, 2, 1)
SPRINT_POINTS = (8, 7, 6, 5, 4, 3, 2, 1)
MAX_POS = 30                 # 한 레이스에 이보다 많이 나오지 않는다
PICKS_MAX_LEN = 4000
_PICK_KEY = re.compile(r"(\d{1,2})([rs])")
_PICK_ITEM = re.compile(r"([a-z0-9_]{1,40})=(\d{1,2})")


class BadPicks(ValueError):
    """picks 문자열을 읽을 수 없거나 앞뒤가 안 맞는다."""


def parse_picks(text):
    """"21r:antonelli=1,russell=0" → {(21, "race"): {"antonelli": 1, "russell": 0}}"""
    out = {}
    for part in filter(None, (text or "").split(";")):
        head, _, body = part.partition(":")
        key = _PICK_KEY.fullmatch(head)
        if not key:
            raise BadPicks(part)
        placed = {}
        for item in body.split(","):
            m = _PICK_ITEM.fullmatch(item)
            if not m or int(m[2]) > MAX_POS or m[1] in placed:
                raise BadPicks(item)
            placed[m[1]] = int(m[2])
        taken = [p for p in placed.values() if p]
        slot = (int(key[1]), "race" if key[2] == "r" else "sprint")
        if len(taken) != len(set(taken)) or slot in out:      # 한 자리에 두 명 / 같은 세션이 두 번
            raise BadPicks(part)
        out[slot] = placed
    return out


def _place(rows, placed):
    """실제 결과(rows)에 고른 순위(placed)를 얹은 {순위: 드라이버 id}."""
    order = [r["id"] for r in sorted((r for r in rows if r["pos"]), key=lambda r: r["pos"])
             if r["id"] not in placed]
    out = {p: d for d, p in placed.items() if p}
    pos = 1
    for d in order:
        while pos in out:
            pos += 1
        out[pos] = d
    return out


def _session(rows, placed, table):
    """한 세션의 ({드라이버: 순위}, {드라이버: 점수})."""
    if not placed:
        return ({r["id"]: r["pos"] for r in rows if r["pos"]},
                {r["id"]: r["points"] for r in rows if r["points"]})
    at = _place(rows, placed)
    return ({d: p for p, d in at.items()},
            {d: table[p - 1] for p, d in at.items() if p <= len(table)})


class Tally:
    """드라이버별 점수와 레이스 순위 횟수(동점일 때 우승 → 2위 → … 횟수로 가린다)."""

    def __init__(self):
        self.points, self.finishes = {}, {}

    def copy(self):
        t = Tally()
        t.points = dict(self.points)
        t.finishes = {d: list(c) for d, c in self.finishes.items()}
        return t

    def add(self, positions, points, race=True):
        for d, p in points.items():
            self.points[d] = self.points.get(d, 0) + p
        if race:                                  # 동점 규정은 레이스 순위만 본다(스프린트 제외)
            for d, p in positions.items():
                if p <= MAX_POS:
                    self.finishes.setdefault(d, [0] * MAX_POS)[p - 1] += 1

    def key(self, d):
        return (self.points.get(d, 0), self.finishes.get(d) or [0] * MAX_POS)

    def ranked(self, ids):
        return sorted(ids, key=lambda d: (self.key(d), d), reverse=True)


def _tally_until(rounds, after):
    t = Tally()
    for r in rounds:
        if r["round"] <= after:
            t.add(*_session(r["sprint"], None, SPRINT_POINTS), race=False)
            t.add(*_session(r["race"], None, RACE_POINTS))
    return t


def _alive(tally, ids, left):
    """남은 세션을 전부 이기고 경쟁자는 0점이라고 쳤을 때 1위가 될 수 있는 드라이버들.

    left: 남은 세션의 종류 목록(["race", "sprint", ...])
    """
    out = []
    top = max((tally.points.get(d, 0) for d in ids), default=0)
    gain = sum((RACE_POINTS if k == "race" else SPRINT_POINTS)[0] for k in left)
    for d in ids:
        if tally.points.get(d, 0) + gain < top:       # 점수만 봐도 안 되는 드라이버(대부분)는 바로 거른다
            continue
        best = tally.copy()
        for kind in left:
            best.add({d: 1}, {d: (RACE_POINTS if kind == "race" else SPRINT_POINTS)[0]}, race=kind == "race")
        if all(best.key(d) >= best.key(o) for o in ids if o != d):
            out.append(d)
    return out


def _sessions_left(slots, after):
    return [k for s in slots if s["round"] > after for k in (["race", "sprint"] if s["sprint"] else ["race"])]


def _slots(rounds, calendar):
    """시즌의 모든 라운드(치른 것 + 달력에 남은 것)."""
    out = {r["round"]: {"round": r["round"], "name": r["name"], "date": r["date"],
                        "sprint": bool(r["sprint"]), "done": bool(r["race"])} for r in rounds}
    for c in calendar:
        slot = out.setdefault(c["round"], {"round": c["round"], "name": c.get("name", ""),
                                           "date": c.get("date", ""), "sprint": False, "done": False})
        slot["sprint"] = slot["sprint"] or bool(c.get("has_sprint"))
    return [out[n] for n in sorted(out)]


def build_scenario(rounds, calendar, after=None, picks=None):
    """시나리오 계산 전체 (네트워크·DB 없는 순수 함수)."""
    picks = picks or {}
    slots = _slots(rounds, calendar)
    by_round = {r["round"]: r for r in rounds}
    info = {}
    for r in rounds:                                  # 뒤 라운드가 덮는다 → 지금 팀
        for x in r["sprint"] + r["race"]:
            info[x["id"]] = {k: x[k] for k in ("id", "name", "code", "team_id", "team")}
    ids = sorted(info)
    done = max((s["round"] for s in slots if s["done"]), default=0)

    # 챔피언이 정해진 라운드: 그 라운드까지의 점수에서 가능한 사람이 한 명만 남은 첫 라운드
    clinched_round = next((s["round"] for s in slots if s["done"]
                           and len(_alive(_tally_until(rounds, s["round"]), ids,
                                          _sessions_left(slots, s["round"]))) == 1), None)
    if after is None:
        after = done
        if clinched_round and not _sessions_left(slots, done):      # 끝난 시즌은 확정 직전으로 되감는다
            after = clinched_round - 1
    after = max(0, min(after, done))

    open_slots = {(s["round"], k) for s in slots if s["round"] > after
                  for k in (("race", "sprint") if s["sprint"] else ("race",))}
    unknown = {d for placed in picks.values() for d in placed} - set(ids)
    if unknown or not set(picks) <= open_slots:
        raise BadPicks("모르는 드라이버이거나 바꿀 수 없는 라운드")

    base = _tally_until(rounds, after)
    left = _sessions_left(slots, after)
    alive = set(_alive(base, ids, left))
    max_left = sum((RACE_POINTS if k == "race" else SPRINT_POINTS)[0] for k in left)

    final, out_rounds = base.copy(), []
    for s in slots:
        if s["round"] <= after:
            continue
        r = by_round.get(s["round"], {"race": [], "sprint": []})
        row = {**s}
        for kind, table in (("sprint", SPRINT_POINTS), ("race", RACE_POINTS)):
            if kind == "sprint" and not s["sprint"]:
                row["sprint_positions"] = None
                continue
            positions, points = _session(r[kind], picks.get((s["round"], kind)), table)
            final.add(positions, points, race=kind == "race")
            row["race_positions" if kind == "race" else "sprint_positions"] = positions
        row["changed"] = any((s["round"], k) in picks for k in ("race", "sprint"))
        out_rounds.append(row)

    base_rank = {d: i + 1 for i, d in enumerate(base.ranked(ids))}
    drivers = [{**info[d], "rank": i + 1, "points": _num(final.points.get(d, 0)),
                "base_rank": base_rank[d], "base_points": _num(base.points.get(d, 0)),
                "max_points": _num(base.points.get(d, 0) + max_left), "alive": d in alive}
               for i, d in enumerate(final.ranked(ids))]
    # 아직 안 치렀고 고르지도 않은 라운드가 있으면 '지금까지 고른 대로면'일 뿐 확정이 아니다
    undecided = _sessions_undecided(slots, after, picks)
    still = _alive(final, ids, undecided)
    return {"after": after, "done_round": done, "total_rounds": len(slots),
            "clinched_round": clinched_round, "max_left": max_left,
            "champion": still[0] if len(still) == 1 else None,
            "leader": drivers[0]["id"] if drivers else None,
            "rounds": out_rounds, "drivers": drivers}


def _sessions_undecided(slots, after, picks):
    return [k for s in slots if s["round"] > after and not s["done"]
            for k in (("race", "sprint") if s["sprint"] else ("race",)) if (s["round"], k) not in picks]


# def 인 이유: 외부 API·파일·DB 가 전부 블로킹이라 스레드풀에서 돌린다.
@router.get("/api/scenario")
def api_scenario(after: Optional[int] = Query(None, ge=0, le=40),
                 picks: str = Query("", max_length=PICKS_MAX_LEN)):
    """순위 시즌의 챔피언 시나리오. 아직 치른 라운드가 없으면 rounds·drivers 가 빈 목록."""
    try:
        chosen = parse_picks(picks)
    except BadPicks:
        return JSONResponse({"error": "bad_picks"}, status_code=400)
    with get_conn() as conn:
        year, rnd, _ = stored_season(conn)
    if not year or not rnd:
        return {"year": year, "after": 0, "done_round": 0, "total_rounds": 0, "clinched_round": None,
                "max_left": 0, "champion": None, "leader": None, "rounds": [], "drivers": []}
    try:
        rounds = season_rounds(year, rnd)
    except Exception as e:
        log.warning("%s 시즌 결과 로드 실패(시나리오): %s", year, e)
        return load_error(e)
    try:
        return {"year": year, **build_scenario(rounds, race_calendar(year), after, chosen)}
    except BadPicks:
        return JSONResponse({"error": "bad_picks"}, status_code=400)
