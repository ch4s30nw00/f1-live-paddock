"""3D 온보드: 다시보기 생성기가 만드는 위치 데이터와, 화면·그리기 코드의 약속."""
import re

import build_live_replay as blr
from conftest import REPO_ROOT


# --- 위치 보간 ----------------------------------------------------------------
def test_좌표는_표본_사이를_보간한다():
    s = blr.Lerp([(10.0, (0, 0, 0)), (11.0, (100, -50, 10))])
    assert s.at(9.0) is None                       # 첫 표본 전에는 모른다
    assert s.at(10.0) == (0, 0, 0)
    assert s.at(10.25) == (25, -12.5, 2.5)
    assert s.at(11.0) == (100, -50, 10)
    assert s.at(99.0) == (100, -50, 10)            # 마지막 표본 뒤에는 그 자리에 둔다


def test_수신이_끊긴_동안은_지어내지_않는다():
    s = blr.Lerp([(0.0, (0, 0, 0)), (60.0, (6000, 0, 0))])
    assert s.at(30.0) == (0, 0, 0)
    assert s.at(60.0) == (6000, 0, 0)


# --- 서킷 외곽선 ---------------------------------------------------------------
def _lap(num, start, dur, **extra):
    return {"driver_number": num, "date_start": f"2026-01-01T00:{start // 60:02d}:{start % 60:02d}+00:00",
            "lap_duration": dur, **extra}


def _samples(t0, start, dur, x, hz=4):
    """start 초부터 dur 초 동안 초당 hz 번, x 좌표가 x 로 고정된 위치 표본."""
    return [(t0 + start + i / hz, (x, i, 7)) for i in range(int(dur * hz) + 1)]


def test_외곽선은_피트에_들르지_않은_가장_빠른_랩이고_높이가_들어_있다():
    t0 = blr.iso("2026-01-01T00:00:00")
    loc = {1: _samples(t0, 0, 100, 111) + _samples(t0, 100.1, 90, 222), 2: _samples(t0, 0, 80, 333)}
    laps = [_lap(1, 0, 100.0), _lap(1, 101, 89.0), _lap(2, 0, 80.0, is_pit_out_lap=True)]
    track = blr.track_outline(loc, laps, t0, t0 + 300)
    assert {p[0] for p in track} == {222} and all(len(p) == 3 and p[2] == 7 for p in track)
    assert 50 <= len(track) <= 1000


def test_구간을_벗어났거나_수신이_빈_랩으로는_외곽선을_만들지_않는다():
    t0 = blr.iso("2026-01-01T00:00:00")
    loc = {1: _samples(t0, 0, 90, 1), 2: _samples(t0, 0, 90, 2, hz=1)}
    assert blr.track_outline(loc, [_lap(1, 0, 90.0)], t0 + 10, t0 + 300) == []
    assert blr.track_outline(loc, [_lap(2, 0, 90.0)], t0, t0 + 300) == []


# --- 타이어 컴파운드 ------------------------------------------------------------
def _stint(num, k, lap, compound):
    return {"driver_number": num, "stint_number": k, "lap_start": lap, "compound": compound}


def _lap_at(num, lap, sec):
    return {"driver_number": num, "lap_number": lap,
            "date_start": f"2026-01-01T{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}+00:00"}


def test_타이어는_스틴트_첫_랩이_시작된_시각에_바뀐다():
    t0 = blr.iso("2026-01-01T00:00:00")
    laps = [_lap_at(1, 2, 95), _lap_at(1, 21, 1800), _lap_at(4, 15, 1300)]
    stints = [_stint(4, 2, 15, "HARD"), _stint(1, 2, 21, "hard"), _stint(1, 1, 1, "MEDIUM"), _stint(4, 1, 1, "SOFT")]
    assert blr.tyre_changes(stints, laps, t0 + 5) == {"1": [[0.0, "M"], [1795.0, "H"]], "4": [[0.0, "S"], [1295.0, "H"]]}


def test_타이어_기록이_모자라면_지어내지_않는다():
    t0 = blr.iso("2026-01-01T00:00:00")
    laps = [_lap_at(1, 10, 900), _lap_at(1, 20, 1800), _lap_at(1, 30, 2700), _lap_at(1, 40, 3600)]
    stints = [_stint(1, 1, 1, "SOFT"),
              _stint(1, 2, 10, "SOFT"),          # 같은 컴파운드로 갈아 끼움: 색이 그대로라 적지 않는다
              _stint(1, 3, 20, None),            # 컴파운드를 모른다
              _stint(1, 4, 25, "HARD"),          # 그 랩이 언제 시작됐는지 모른다
              _stint(1, 5, 40, "INTERMEDIATE"),
              _stint(1, 6, 30, "WET"),           # 시각이 앞 기록보다 이르다
              _stint(2, 1, 1, "UNKNOWN")]        # 아는 컴파운드가 하나도 없는 드라이버는 통째로 빠진다
    assert blr.tyre_changes(stints, laps, t0) == {"1": [[0.0, "S"], [3600.0, "I"]]}
    assert blr.tyre_changes([], laps, t0) == {}


def test_구간이_시작되기_전에_갈아_끼운_타이어는_처음부터_표시한다():
    """경기 중반만 잘라 만든 다시보기: 첫 스틴트가 아니라 그때 끼고 있던 타이어가 나와야 한다."""
    t0 = blr.iso("2026-01-01T00:00:00")
    laps = [_lap_at(1, 20, 1800), _lap_at(1, 30, 2700), _lap_at(3, 20, 1800)]
    stints = [_stint(1, 1, 1, "SOFT"), _stint(1, 2, 20, "HARD"), _stint(1, 3, 30, "MEDIUM"),
              _stint(3, 1, 1, None), _stint(3, 2, 20, "HARD")]
    assert blr.tyre_changes(stints, laps, t0 + 2000) == {"1": [[0.0, "H"], [700.0, "M"]], "3": [[0.0, "H"]]}
    # 처음부터 보는 다시보기에서 첫 타이어를 모르면, 아는 시점부터만 표시한다
    assert blr.tyre_changes(stints, laps, t0)["3"] == [[1800.0, "H"]]


# --- 화면 ---------------------------------------------------------------------
JS = (REPO_ROOT / "static" / "onboard3d.js").read_text(encoding="utf-8")


def _table(name, close):
    """JS 소스에서 `const 이름 = ... 닫는 글자;` 한 덩어리를 잘라 온다."""
    return re.search(rf"const {name} = (.*?\n    {re.escape(close)});", JS, re.S).group(1)


def test_화면의_시점_버튼이_그리기_코드에_모두_있다():
    live_js = (REPO_ROOT / "static" / "live.js").read_text(encoding="utf-8")
    js = JS
    cams = re.findall(r"\['(\w+)', '[^']+'\]", re.search(r"const OB_CAMS = (\[.*?\]\]);|const OB_CAMS = (.*?);", live_js).group(0))
    defined = set(re.findall(r"^        (\w+): \{ eye:", js, re.M))
    assert len(cams) == 6 and set(cams) == defined


def test_3D_코드는_켤_때만_불러오고_외부_주소를_쓰지_않는다():
    html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    live_js = (REPO_ROOT / "static" / "live.js").read_text(encoding="utf-8")
    assert "s.src = '/static/onboard3d.js'" in live_js and '<script src="/static/onboard3d.js"' not in html
    js = (REPO_ROOT / "static" / "onboard3d.js").read_text(encoding="utf-8")
    assert "http" not in js and "import " not in js


def test_셰이더가_쓰는_재질이_모두_정의돼_있다():
    """없는 이름을 쓰면 GLSL 에 undefined 가 들어가 3D 화면 전체가 뜨지 않는다."""
    js = (REPO_ROOT / "static" / "onboard3d.js").read_text(encoding="utf-8")
    names = set(re.findall(r"(\w+): \d+", re.search(r"const M = \{(.*?)\};", js, re.S).group(1)))
    assert set(re.findall(r"\bM\.([A-Z]+)\b", js)) <= names


TEAMS_2026 = ["McLaren", "Red Bull Racing", "Mercedes", "Ferrari", "Williams", "Aston Martin", "Alpine",
              "Racing Bulls", "Audi", "Haas F1 Team", "Cadillac"]


def test_팀마다_도색_그림이_있다():
    """표에 없는 팀은 조용히 '팀 색 한 가지'로 칠해진다. 2026 시즌 11개 팀 이름이 각각 정확히 한 줄에 걸려야 한다."""
    table = _table("LIVERIES", "]")
    rows = re.findall(r"^        \[/(.+?)/i, \[[^\]]+\], '#[0-9a-f]{6}', \(S, n\) => \{$", table, re.M)
    assert len(rows) == 11
    for team in TEAMS_2026:
        assert sum(bool(re.search(pat, team, re.I)) for pat in rows) == 1, team


def test_도색_붓질이_없는_자리를_부르지_않는다():
    """없는 자리 이름을 부르면 그 차를 칠하다 멈춰 3D 화면 전체가 뜨지 않는다."""
    sites = set(re.findall(r"(\w+): s =>", _table("SITE", "}")))
    charts = set(re.findall(r"(\w+): \[", _table("ATLAS", "}")))
    paint = _table("LIVERIES", "]") + re.search(r"function plainSkin\(S, n\) \{.*?\n    \}", JS, re.S).group(0)
    used = set(re.findall(r"\bS\.(?:fill|line|fade)\('(\w+)'", paint)) | set(re.findall(r"\bS\.(?:name|num)\((?:'[^']*'|n), '(\w+)'", paint))
    assert len(used) >= 8 and used <= sites | {"rwTop", "rwBack"}, used - sites
    for name in set(re.findall(r"\bS\.patch\('(\w+)'", paint)):
        assert name in charts or {name + "R", name + "L"} <= charts, name
    skin = re.search(r"\n    class Skin \{\n(.*?)\n    \}\n", JS, re.S).group(1)
    brushes = set(re.findall(r"^        (\w+)\(", skin, re.M))
    assert set(re.findall(r"\bS\.(\w+)\(", paint)) <= brushes


GRID_2026 = "NOR PIA VER HAD RUS ANT LEC HAM ALB SAI ALO STR GAS COL LAW LIN HUL BOR BEA CAM PER BOT".split()


def test_헬멧은_올해_드라이버마다_그림이_있다():
    table = _table("HELMETS", "}")
    rows = re.findall(r"^        ([A-Z]{3}): \[(.+?), \(L, n\) => \{$", table, re.M)
    names = [name for name, _ in rows]
    assert len(names) == len(set(names)) and set(GRID_2026) <= set(names)
    for name, head in rows:                       # 바탕 · 바이저 위 · 바이저 아래 · 바이저 띠, 색 네 가지
        colours = [c.strip() for c in head.split(",")]
        assert len(colours) == 4, name
        assert all(c == "WHITE_LID" or re.fullmatch(r"'#[0-9a-f]{6}'", c) for c in colours), name
    # 표에 없는 드라이버는 팀 색 헬멧으로 그린다
    assert "HELMETS[h.key] || [h.color," in JS and "function plainLid(L, n)" in JS


def test_헬멧_그림이_없는_붓질을_부르지_않는다():
    """없는 이름을 부르면 그 헬멧을 칠하다 멈춰 3D 화면 전체가 뜨지 않는다."""
    lid = re.search(r"\n    class Lid \{\n(.*?)\n    \}\n", JS, re.S).group(1)
    brushes = set(re.findall(r"^        (\w+)\(", lid, re.M))
    painters = _table("HELMETS", "}") + re.search(r"function plainLid\(L, n\) \{.*?\n    \}", JS, re.S).group(0)
    used = set(re.findall(r"\bL\.(\w+)\(", painters))
    assert len(used) > 20 and used <= brushes, used - brushes
    assert set(re.findall(r"\bthis\.(\w+)\(", lid)) <= brushes
    for helper in set(re.findall(r"(?<![.\w])(sx|curve|rounded|iris|jack)\(", painters)):
        assert re.search(rf"^    (?:function {helper}\(|const {helper} = )", JS, re.M), helper


# 2026년 차와 헬멧에 실제로 붙어 있지만 이 사이트에는 적지 않는 상표: 주류, 가상자산·차액거래, 도박·복권, 담배
LEFT_OUT = ["Heineken", "Player 0.0", "Jack Daniel", "Peroni", "Michelob", "Glenfiddich", "Singha", "Jim Beam", "Johnnie Walker",
            "OKX", "Gate", "Kraken", "Coinbase", "Circle", "eToro", "NEXO", "ZOOMEX", "BingX", "Core Scientific", "Crypto.com", "Bybit", "FxPro",
            "allwyn", "betway", "Jackpot City", "Stake", "VELO", "ZYN"]


def test_후원사는_로고_없이_이름만_적는다():
    """후원사·팀 로고 그림은 그리지 않는다. 글자는 이름을 적는 붓으로만 찍고, 헬멧 무늬에는 드라이버 번호만 넘긴다."""
    painters = _table("HELMETS", "}")
    texts = re.findall(r"\bL\.(?:num|top)\(([^,]+),", painters)
    assert len(texts) >= 15 and set(texts) == {"n"}
    liveries = _table("LIVERIES", "]")
    for block in (painters, _table("LID_NAMES", "}"), liveries):
        assert "fillText" not in block and "strokeText" not in block and "drawImage" not in block
    # 붓 두 개(차의 Skin.write, 헬멧의 Lid.name)는 모든 이름을 같은 평범한 글꼴로 찍는다
    assert re.search(r"NAME_FONT = '700 100px Arial, Helvetica, sans-serif'", JS)
    assert len(re.findall(r"`700 \$\{px\}px Arial, Helvetica, sans-serif`", JS)) == 2
    for team in liveries.split("\n        [/")[1:]:
        assert len(re.findall(r"\bS\.name\('", team)) >= 8, team[:30]


def test_적지_않기로_한_상표가_들어_있지_않다():
    names = re.findall(r"\b[SL]\.names?\('([^']+)'", JS)
    assert len(names) > 150 and len(set(names)) > 60
    for name in set(names):
        for brand in LEFT_OUT:
            assert not re.search(rf"(?<![a-z]){re.escape(brand)}(?![a-z])", name, re.I), (name, brand)


def test_헬멧마다_후원사_이름이_있다():
    table = _table("LID_NAMES", "}")
    keys = set(re.findall(r"\b([A-Z]{3}): ", table))
    assert set(GRID_2026) <= keys <= set(re.findall(r"^        ([A-Z]{3}): \[", _table("HELMETS", "}"), re.M))
    lid = re.search(r"\n    class Lid \{\n(.*?)\n    \}\n", JS, re.S).group(1)
    brushes = set(re.findall(r"^        (\w+)\(", lid, re.M))
    start = JS.index("const STRIP = ")
    assert set(re.findall(r"\bL\.(\w+)\(", JS[start:JS.index("function helmetOf", start)])) <= brushes & {"name", "names"}


def test_서킷_분위기_표가_어긋나지_않는다():
    themes = _table("THEMES", "]")
    keys = re.findall(r"\{ key: '(\w+)', re: /", themes)
    assert len(keys) == len(set(keys)) >= 24
    assert set(re.findall(r"trees: '(\w+)'", themes)) <= {"pine", "leaf", "palm"}
    marks = set(re.findall(r"mark: '(\w+)'", themes))
    assert marks and all(re.search(rf"^            {m}\(\) \{{", JS, re.M) for m in marks)
    # 같은 나라에 서킷이 여럿이면 랩 길이 구간이 빈틈없이 이어져야 한다
    for country in ["united states", "spain"]:
        spans = sorted((int(a), int(float(b))) for a, b in
                       re.findall(rf"re: /{country}[^/]*/i, lap: \[(\d+), ([\de]+)\]", themes))
        assert len(spans) >= 2 and spans[0][0] == 0 and spans[-1][1] >= 9e9
        assert all(a[1] == b[0] for a, b in zip(spans, spans[1:])), country


def test_타이어_글자가_녹화와_화면에서_같다():
    letters = set(re.findall(r"(\w): \[", re.search(r"const TYRE = \{(.*?)\};", JS).group(1)))
    assert letters == set(blr.COMPOUND_LETTER.values())
