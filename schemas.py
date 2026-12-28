"""API 요청·응답 스키마 (Pydantic).

FastAPI 프로젝트인데 그동안 모델을 하나도 안 쓰고 이렇게 처리했다.

    body = await request.json()
    content = (body.get("content") or "").strip()[:1000]

이 방식의 실제 문제:
  - 본문이 깨진 JSON이면 json() 이 예외를 던져 500 이 나갔다. 클라이언트 잘못인데
    서버 오류로 보고된다. 모델을 선언하면 FastAPI 가 422 로 정리해 준다.
  - 본문이 dict 가 아니면(예: `[1,2]`) .get() 에서 AttributeError → 역시 500.
  - /docs 의 자동 문서에 "본문에 뭘 넣어야 하는지"가 전혀 안 나왔다.

응답 모델(response_model)은 "지금 핸들러가 실제로 돌려주는 모양"을 그대로 옮긴 것이다.
선언하지 않은 필드는 응답에서 조용히 빠지므로, 프런트가 쓰는 필드와 어긋나지 않게
index.html 의 사용처를 확인하고 맞췄다.
"""
from typing import Optional, Union

from pydantic import BaseModel, field_validator

MAX_POST_LEN = 1000
MAX_COMMENT_LEN = 500


# ---------- 요청 본문 ----------
class PostBody(BaseModel):
    """게시글 작성·수정 본문."""
    content: str = ""

    @field_validator("content")
    @classmethod
    def _trim(cls, v: str) -> str:
        # 빈 값 판정은 핸들러에서 한다 — 로그인 검사를 먼저 통과시키기 위해서.
        # (여기서 min_length 로 막으면 비로그인 사용자가 401 대신 422 를 받는다)
        return v.strip()[:MAX_POST_LEN]


class CommentBody(BaseModel):
    """댓글 작성 본문."""
    content: str = ""

    @field_validator("content")
    @classmethod
    def _trim(cls, v: str) -> str:
        return v.strip()[:MAX_COMMENT_LEN]


class PredictionBody(BaseModel):
    """예측 본문. driver_name = 우승자(필수). 나머지는 골라도 되고 안 골라도 된다.

    보내지 않은 항목은 전에 저장한 값을 그대로 두고, null(또는 빈 문자열)을 보내면 지운다.
    """
    driver_name: str = ""
    second: Optional[str] = None
    third: Optional[str] = None
    pole: Optional[str] = None            # 퀄리파잉 1위

    @field_validator("second", "third", "pole")
    @classmethod
    def _trim_extra(cls, v: Optional[str]) -> Optional[str]:
        return (v or "").strip() or None

    @field_validator("driver_name")
    @classmethod
    def _trim(cls, v: str) -> str:
        return v.strip()


# ---------- 응답 ----------
class DriverStanding(BaseModel):
    id: Optional[str] = None      # Jolpica driverId — 상세 페이지 주소에 쓴다(아직 모르면 None)
    rank: int
    number: int
    name: str
    team: str
    points: int
    wins: Optional[int] = None    # 시즌 우승 횟수. None = 아직 모름(0회와 다르다)
    podiums: Optional[int] = None
    image_url: str
    car_model: str
    career_bio: str


class ConstructorStanding(BaseModel):
    id: Optional[str] = None      # Jolpica constructorId — 팀 페이지 주소에 쓴다
    logo: Optional[str] = None    # 로고 파일 주소. 파일이 없으면 None(화면이 약자로 표시)
    rank: int
    team: str
    points: int
    wins: Optional[int] = None
    podiums: Optional[int] = None


class PostOut(BaseModel):
    id: int
    author: str
    provider: str
    content: str
    created_at: str
    mine: bool
    can_delete: bool        # 내 글이거나 내가 관리자
    edited: bool
    likes: int = 0
    liked: bool = False
    comment_count: int = 0


class CommentOut(BaseModel):
    id: int
    post_id: int
    author: str
    provider: str
    content: str
    created_at: str
    mine: bool
    can_delete: bool


class MeOut(BaseModel):
    logged_in: bool
    id: Optional[int] = None
    provider: Optional[str] = None
    name: Optional[str] = None
    picture: Optional[str] = None
    is_admin: bool = False


class PredictionTally(BaseModel):
    driver: str
    votes: int


class PredictionParts(BaseModel):
    """항목별 점수. None = 고르지 않았거나(폴은) 아직 결과를 모름."""
    winner: Optional[int] = None
    second: Optional[int] = None
    third: Optional[int] = None
    pole: Optional[int] = None
    bonus: int = 0                        # 1·2·3위를 순서까지 모두 맞힌 보너스


class MyPrediction(BaseModel):
    year: int
    round: int
    driver: str                           # 우승자 예측
    second: Optional[str] = None
    third: Optional[str] = None
    pole: Optional[str] = None
    updated_at: str
    points: Optional[int] = None          # None = 아직 채점 전
    parts: Optional[PredictionParts] = None
    race_name: str = ""                   # 캐시에 있으면 그랑프리 영문명, 없으면 빈 문자열


class OpenRace(BaseModel):
    year: int
    round: int
    name: str
    circuit: str
    country: str
    deadline: str                         # 레이스 시작(UTC ISO) — 이 시각부터 예측을 못 바꾼다
    locked: bool
    seconds_left: int = 0                 # 마감까지 남은 시간(서버 시계 기준). 잠겼으면 0
    pole_deadline: str = ""               # 퀄리파잉 시작 — 폴 예측은 이때 먼저 잠긴다
    pole_locked: bool = False
    pole_seconds_left: int = 0


class OpenRaceOut(BaseModel):
    race: Optional[OpenRace] = None       # 다룰 레이스가 없으면(오프시즌) None


class LeaderboardRow(BaseModel):
    rank: int
    name: str
    points: int
    hits: int                             # 우승자를 맞힌 횟수
    podiums: int                          # 우승 적중 말고, 고른 드라이버가 포디움에 든 횟수
    poles: int = 0                        # 폴을 맞힌 횟수
    played: int                           # 채점된 예측 수
    me: bool = False


class Leaderboard(BaseModel):
    year: Optional[int] = None
    years: list[int] = []                 # 채점된 예측이 있는 시즌(최신순)
    win_points: int
    podium_points: int
    exact_points: int = 0
    pole_points: int = 0
    perfect_bonus: int = 0
    players: int = 0                      # 그 시즌에 채점된 예측이 있는 사람 수
    rows: list[LeaderboardRow] = []       # 상위권
    me: Optional[LeaderboardRow] = None   # 로그인했고 채점된 예측이 있으면 내 줄(상위권 밖이어도)


class RecordingMeta(BaseModel):
    # key 는 녹화 파일에서 온 값이라 타입을 강제하지 않는다(정수/문자 모두 실재).
    key: Optional[Union[int, str]] = None
    session: str = ""
    frames: int = 0
    duration: float = 0.0


class ChampionDriver(BaseModel):
    id: Optional[str] = None
    name: str
    team: str
    number: int
    points: int
    image_url: str


class ChampionTeam(BaseModel):
    id: Optional[str] = None
    logo: Optional[str] = None
    team: str
    points: int


class SeasonOpener(BaseModel):
    country: str
    circuit: str
    start: str


class SeasonInfo(BaseModel):
    """지금 화면이 어느 시즌을 보여주고 있는지 (프런트의 제목·오프시즌 화면용)."""
    year: Optional[int] = None            # 순위 시즌. 한 번도 동기화 못 했으면 None
    round: Optional[int] = None           # 순위에 반영된 마지막 라운드
    total_rounds: Optional[int] = None
    offseason: bool = False               # 시즌이 끝났고 다음 시즌은 아직 시작 전
    final: bool = False                   # 순위가 최종 확정됐는지 (오프시즌 + 전 라운드 반영)
    champion: Optional[ChampionDriver] = None           # final 일 때만
    constructor_champion: Optional[ChampionTeam] = None  # final 일 때만
    next_season: Optional[int] = None     # offseason 일 때만
    opener: Optional[SeasonOpener] = None  # 다음 시즌 첫 레이스(일정이 나왔을 때만)
    result_years: list[int] = []          # 결과 탭 연도 목록(최신순)


class CalendarSession(BaseModel):
    name: str
    start: str
    end: str


class CalendarRound(BaseModel):
    """일정 화면의 카드 하나 = 그랑프리(또는 테스트) 한 번."""
    round: Optional[int] = None           # 시즌 안에서의 순번. 테스트는 None
    results_round: Optional[int] = None   # 결과 탭의 라운드(레이스 날짜로 맞춘 것). 못 맞추면 None
    name: str = ""                        # "Bahrain Grand Prix". 모르면 빈 문자열(화면이 국가명으로 대신)
    country: str = ""
    circuit: str = ""
    start: str
    end: str
    sprint: bool = False
    testing: bool = False
    status: str                           # done | live | next | upcoming
    sessions: list[CalendarSession] = []


class Calendar(BaseModel):
    year: Optional[int] = None            # 보여주는 시즌. 일정을 못 받았으면 None
    years: list[int] = []                 # 고를 수 있는 시즌(최신순)
    rounds: list[CalendarRound] = []
