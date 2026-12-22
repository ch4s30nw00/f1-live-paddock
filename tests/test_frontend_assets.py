"""프런트엔드 정적 자원 점검.

index.html 은 빌드 과정이 없는 단일 파일이라, 참조하는 파일이 빠져도 서버는 멀쩡히
뜨고 브라우저에서만 조용히 깨진다. 그래서 "참조한 파일이 저장소에 실제로 있는지"만
여기서 확인한다. (conftest 가 작업 디렉터리를 임시 폴더로 옮기므로 저장소 경로로 직접 본다.)
"""
import re

from conftest import REPO_ROOT


def _index_html():
    return (REPO_ROOT / "index.html").read_text(encoding="utf-8")


def test_index가_참조하는_static_파일이_존재한다():
    refs = set(re.findall(r'(?:src|href)="(/static/[^"$]+)"', _index_html()))
    assert "/static/ko.js" in refs                       # 한국어 표기 사전
    missing = [r for r in refs if not (REPO_ROOT / r.lstrip("/")).is_file()]
    assert not missing, f"index.html 이 참조하지만 없는 파일: {missing}"


def test_탭_버튼마다_대응하는_탭이_있다():
    html = _index_html()
    buttons = re.findall(r"""class="tab-btn[^"]*" onclick="switchTab\('([^']+)'\)""", html)
    assert buttons and buttons[0] == "tab-home"           # 첫 화면은 홈
    for tab in buttons:
        assert f'id="{tab}"' in html, f"{tab} 버튼은 있는데 탭 본문이 없음"


def test_탭마다_주소가_있다():
    """메뉴의 모든 탭이 라우팅 표(TAB_PATH)에 있어야 주소로 열 수 있다. 주소는 서로 달라야 한다."""
    html = _index_html()
    buttons = re.findall(r"""class="tab-btn[^"]*" onclick="switchTab\('([^']+)'\)""", html)
    table = re.search(r"const TAB_PATH = \{(.*?)\};", html, re.S)
    assert table, "TAB_PATH 를 찾지 못함"
    paths = dict(re.findall(r"'(tab-[a-z]+)':\s*'([a-z]*)'", table.group(1)))
    assert set(buttons) == set(paths), "메뉴 버튼과 TAB_PATH 가 어긋남"
    assert paths["tab-home"] == ""                         # 홈은 해시 없는 주소
    assert len(set(paths.values())) == len(paths)
    assert "driver" not in paths.values()                  # #driver/<id> 는 드라이버 상세가 쓴다
    assert "team" not in paths.values()                    # #team/<id> 는 팀 상세가 쓴다


def test_상세_화면은_메뉴에_없어도_탭과_주소가_있다():
    """드라이버·팀 상세는 메뉴 버튼이 없다 → 탭 영역과 route() 의 주소 처리가 따로 있어야 열린다."""
    html = _index_html()
    for kind in ("driver", "team"):
        assert f'<div id="tab-{kind}" class="tab-content">' in html
        assert re.search(rf"head === '{kind}' && \w+\.test\(parts\[1\]", html), f"route() 가 #{kind}/<id> 를 모른다"


# --- 화면 이동 ---------------------------------------------------------------
def test_뒤로_가기_버튼은_하나이고_탭_바깥에_있다():
    """상세 화면마다 따로 두면 위치와 동작이 어긋난다 → 머리글 바로 아래 하나를 같이 쓴다."""
    html = _index_html()
    assert html.count('id="back-btn"') == 1 and html.count('onclick="goBack()"') == 1
    assert html.index("</header>") < html.index('id="back-btn"') < html.index('id="tab-home"')
    assert "돌아가기</button>" not in html and "시즌 목록</button>" not in html


def test_로고는_홈으로_가는_링크다():
    assert re.search(r'<a class="brand" href="#"[^>]*>', _index_html())


def test_팀_이름은_링크로_그린다():
    """팀 이름을 글자로만 두면 표의 줄에 걸린 드라이버 화면으로 가 버린다.

    화면에 팀 이름을 내는 곳은 teamLink() 를 쓴다. 예외: 상세 화면의 머리 부분과 홈의 시즌 띠
    (버튼으로 연결), 그래프 이름표, 브라우저 탭 제목.
    """
    html = _index_html()
    assert not re.search(r"esc\(ko\.team\((?:r|d|c)\.team\)\)\}", html)
    assert html.count("teamLink(r.team)") >= 3            # 홈 순위, 포디움, 결과표
    assert "teamLink(d.team)" in html and "teamLink(c.team)" in html   # 순위·라인업, 챔피언 카드


def test_이름이_id와_다른_팀을_빠뜨리지_않는다():
    """teamIdOf() 는 '소문자 + 밑줄' 규칙으로 id 를 만든다. 규칙에서 벗어나는 팀은 표에 있어야 한다."""
    table = re.search(r"const TEAM_ID_EXCEPT = \{(.*?)\};", _index_html(), re.S).group(1)
    ids = dict(re.findall(r"'([^']+)': '([^']+)'", table))
    # 결과 탭이 다루는 시즌(2022~)의 이름: 앞은 Jolpica, 뒤는 OpenF1 프랙티스 결과
    for name, team_id in {"Alfa Romeo": "alfa", "RB F1 Team": "rb", "Haas F1 Team": "haas",
                          "Alpine F1 Team": "alpine", "Cadillac F1 Team": "cadillac",
                          "Red Bull Racing": "red_bull", "Racing Bulls": "rb", "Kick Sauber": "sauber"}.items():
        assert ids.get(name) == team_id
