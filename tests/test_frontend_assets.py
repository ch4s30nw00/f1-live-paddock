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
