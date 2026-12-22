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


# --- 화면 ---------------------------------------------------------------------
def test_화면의_시점_버튼이_그리기_코드에_모두_있다():
    html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    js = (REPO_ROOT / "static" / "onboard3d.js").read_text(encoding="utf-8")
    cams = re.findall(r"\['(\w+)', '[^']+'\]", re.search(r"const OB_CAMS = (\[.*?\]\]);|const OB_CAMS = (.*?);", html).group(0))
    defined = set(re.findall(r"^        (\w+): \{ eye:", js, re.M))
    assert len(cams) == 4 and set(cams) == defined


def test_3D_코드는_켤_때만_불러오고_외부_주소를_쓰지_않는다():
    html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    assert "s.src = '/static/onboard3d.js'" in html and '<script src="/static/onboard3d.js"' not in html
    js = (REPO_ROOT / "static" / "onboard3d.js").read_text(encoding="utf-8")
    assert "http" not in js and "import " not in js


def test_셰이더가_쓰는_재질이_모두_정의돼_있다():
    """없는 이름을 쓰면 GLSL 에 undefined 가 들어가 3D 화면 전체가 뜨지 않는다."""
    js = (REPO_ROOT / "static" / "onboard3d.js").read_text(encoding="utf-8")
    names = set(re.findall(r"(\w+): \d+", re.search(r"const M = \{(.*?)\};", js, re.S).group(1)))
    assert set(re.findall(r"\bM\.([A-Z]+)\b", js)) <= names
