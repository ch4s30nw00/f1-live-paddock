"""프런트엔드 정적 자원·모듈·CSP 준수 점검.

index.html 은 빌드 과정 없이 static/ 의 스타일시트와 기능별 JS 모듈을 불러온다.
참조 파일이 빠지거나, 인라인 스크립트·핸들러가 다시 섞여 엄격한 CSP(script-src 'self')에서
막히지 않는지, 모든 data-action 이 중앙 위임 표에 연결되어 있는지를 여기서 확인한다.
(conftest 가 작업 디렉터리를 임시 폴더로 옮기므로 저장소 경로로 직접 본다.)
"""
import re

from conftest import REPO_ROOT

JS_MODULES = ("core.js", "standings.js", "live.js", "results.js", "laps.js", "schedule.js", "notify.js", "season.js", "community.js", "app.js")


def _index_html():
    return (REPO_ROOT / "index.html").read_text(encoding="utf-8")


def _style_css():
    return (REPO_ROOT / "static" / "style.css").read_text(encoding="utf-8")


def _js(name):
    return (REPO_ROOT / "static" / name).read_text(encoding="utf-8")


def _all_js():
    return "\n".join(_js(name) for name in JS_MODULES)


def test_index가_참조하는_static_파일이_존재한다():
    refs = set(re.findall(r'(?:src|href)="(/static/[^"$]+)"', _index_html()))
    assert {"/static/style.css", "/static/ko.js", "/static/core.js", "/static/app.js"} <= refs
    missing = [r for r in refs if not (REPO_ROOT / r.lstrip("/")).is_file()]
    assert not missing, f"index.html 이 참조하지만 없는 파일: {missing}"


def test_인라인_스크립트와_스타일과_이벤트_속성이_없다():
    """엄격한 CSP(script-src 'self', style-src-elem 'self') 아래에서 막힐 인라인 코드를 금지한다."""
    html = _index_html()
    assert "<style" not in html, "index.html 에 인라인 <style> 이 남아 있다"
    inline_scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    assert not inline_scripts, f"index.html 에 인라인 <script> 가 남아 있다: {inline_scripts}"
    assert not re.search(r"\bon[a-z]+\s*=", html), "index.html 에 인라인 이벤트 속성(on*=)이 남아 있다"

    for name in JS_MODULES:
        src = _js(name)
        assert not re.search(r'\bon(?:click|change|input|error|keydown|mousemove|mouseleave|focusin|focusout)\s*=\s*"', src), \
            f"static/{name} 의 HTML 템플릿에 인라인 이벤트 속성이 남아 있다"


def test_모든_data_action이_이벤트_위임_표에_등록돼_있다():
    """오타나 빠뜨린 액션 때문에 버튼이 조용히 먹통이 되는 일을 막는다."""
    app_js = _js("app.js")
    table = re.search(r"const CLICK_ACTIONS = \{(.*?)\n\};", app_js, re.S)
    assert table, "CLICK_ACTIONS 를 찾지 못함"
    registered = set(re.findall(r"'([a-z0-9-]+)':", table.group(1)))

    used = set(re.findall(r'data-action="([a-z0-9-]+)"', _index_html() + "\n" + _all_js()))
    assert used and used <= registered, f"미등록 data-action: {used - registered}"


def test_탭_버튼마다_대응하는_탭이_있다():
    html = _index_html()
    buttons = re.findall(r'class="tab-btn[^"]*" data-action="switch-tab" data-tab="([^"]+)"', html)
    assert buttons and buttons[0] == "tab-home"           # 첫 화면은 홈
    for tab in buttons:
        assert f'id="{tab}"' in html, f"{tab} 버튼은 있는데 탭 본문이 없음"


def test_탭마다_주소가_있다():
    """메뉴의 모든 탭이 라우팅 표(TAB_PATH)에 있어야 주소로 열 수 있다. 주소는 서로 달라야 한다."""
    html = _index_html()
    buttons = re.findall(r'class="tab-btn[^"]*" data-action="switch-tab" data-tab="([^"]+)"', html)
    table = re.search(r"const TAB_PATH = \{(.*?)\};", _js("core.js"), re.S)
    assert table, "TAB_PATH 를 찾지 못함"
    paths = dict(re.findall(r"'(tab-[a-z]+)':\s*'([a-z]*)'", table.group(1)))
    assert set(buttons) == set(paths), "메뉴 버튼과 TAB_PATH 가 어긋남"
    assert paths["tab-home"] == ""                         # 홈은 해시 없는 주소
    assert len(set(paths.values())) == len(paths)
    assert "driver" not in paths.values()                  # #driver/<id> 는 드라이버 상세가 쓴다
    assert "team" not in paths.values()                    # #team/<id> 는 팀 상세가 쓴다


def test_상세_화면은_메뉴에_없어도_탭과_주소가_있다():
    """드라이버·팀 상세는 메뉴 버튼이 없다 → 탭 영역과 route() 의 주소 처리가 따로 있어야 열린다."""
    html, core = _index_html(), _js("core.js")
    for kind in ("driver", "team"):
        assert f'<div id="tab-{kind}" class="tab-content">' in html
        assert re.search(rf"head === '{kind}' && \w+\.test\(parts\[1\]", core), f"route() 가 #{kind}/<id> 를 모른다"


# --- 화면 이동 ---------------------------------------------------------------
def test_뒤로_가기_버튼은_하나이고_탭_바깥에_있다():
    """상세 화면마다 따로 두면 위치와 동작이 어긋난다 → 머리글 바로 아래 하나를 같이 쓴다."""
    html = _index_html()
    assert html.count('id="back-btn"') == 1 and html.count('data-action="go-back"') == 1
    assert html.index("</header>") < html.index('id="back-btn"') < html.index('id="tab-home"')
    assert "돌아가기</button>" not in html and "시즌 목록</button>" not in html


def test_로고는_홈으로_가는_링크다():
    assert re.search(r'<a class="brand" href="#"[^>]*>', _index_html())


def test_팀_이름은_링크로_그린다():
    """팀 이름을 글자로만 두면 표의 줄에 걸린 드라이버 화면으로 가 버린다.

    화면에 팀 이름을 내는 곳은 teamLink() 를 쓴다. 예외: 상세 화면의 머리 부분과 홈의 시즌 띠
    (버튼으로 연결), 그래프 이름표, 브라우저 탭 제목.
    """
    code = _all_js()
    assert not re.search(r"esc\(ko\.team\((?:r|d|c)\.team\)\)\}", code)
    assert code.count("teamLink(r.team)") >= 3            # 홈 순위, 포디움, 결과표
    assert "teamLink(d.team)" in code and "teamLink(c.team)" in code   # 순위·라인업, 챔피언 카드


def test_이름이_id와_다른_팀을_빠뜨리지_않는다():
    """teamIdOf() 는 '소문자 + 밑줄' 규칙으로 id 를 만든다. 규칙에서 벗어나는 팀은 표에 있어야 한다."""
    table = re.search(r"const TEAM_ID_EXCEPT = \{(.*?)\};", _js("standings.js"), re.S).group(1)
    ids = dict(re.findall(r"'([^']+)': '([^']+)'", table))
    # 결과 탭이 다루는 시즌(2022~)의 이름: 앞은 Jolpica, 뒤는 OpenF1 프랙티스 결과
    for name, team_id in {"Alfa Romeo": "alfa", "RB F1 Team": "rb", "Haas F1 Team": "haas",
                          "Alpine F1 Team": "alpine", "Cadillac F1 Team": "cadillac",
                          "Red Bull Racing": "red_bull", "Racing Bulls": "rb", "Kick Sauber": "sauber"}.items():
        assert ids.get(name) == team_id


# --- 보기 좋게, 읽기 쉽게 ----------------------------------------------------
def _token(css, name):
    return re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", css).group(1)


def _luminance(color):
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_보조_글자색도_바탕과_명암비가_충분하다():
    """작은 보조 글씨(--text-2 · --text-3)가 바탕과 카드 위에서 4.5:1(WCAG AA)을 넘어야 한다."""
    css = _style_css()
    for text in ("text-2", "text-3"):
        for bg in ("bg", "surface", "surface-2", "surface-3"):
            ratio = _contrast(_token(css, text), _token(css, bg))
            assert ratio >= 4.5, f"--{text} / --{bg} 명암비 {ratio:.2f}"
    # 단계가 뭉개지지 않게: 본문 > 보조 > 흐린 글자
    lum = [_luminance(_token(css, t)) for t in ("text", "text-2", "text-3")]
    assert lum[0] > lum[1] > lum[2]


def test_색은_토큰으로만_정한다():
    """회색 글자를 인라인으로 직접 적으면 토큰을 바꿔도 따라오지 않는다."""
    assert not re.search(r"color:\s?#(?:555|666|777|888|999|aaa)\b", _style_css() + "\n" + _index_html())


def test_브라우저가_그리는_부분도_어두운_테마를_따른다():
    html, css = _index_html(), _style_css()
    assert re.search(r":root \{\s*color-scheme: dark;", css)          # 스크롤바·선택 상자
    assert '<meta name="color-scheme" content="dark">' in html
    assert '<meta name="theme-color"' in html and '<meta name="description"' in html
    assert re.search(r'<link rel="icon" href="data:image/svg\+xml,[^"]+">', html)   # 그림 파일 없이 주소 안에 그린 아이콘


def test_좁은_화면에서는_결과표의_덜_중요한_칸을_접는다():
    css, results_js = _style_css(), _js("results.js")
    assert re.search(r"@media \(max-width: 640px\) \{[^@]*?\.m-hide \{ display: none !important; \}", css, re.S)
    table = re.search(r"function sessionTable\(.*?\n\}\n", results_js, re.S).group(0)
    for head in ("그리드", "랩", "베스트 랩", "랩수"):                  # 레이스·프랙티스에서 접는 칸
        assert f'<th class="m-hide">{head}</th>' in table
    assert '<th>시간/상태</th>' in table and '<th>포인트</th>' in table   # 기록과 포인트는 언제나 보인다
    assert '<th class="only-m-cell">기록</th>' in table                 # 퀄리파잉: 세 칸 대신 한 칸
    assert 'class="m-hide">${teamLink(r.team)}' in table                # 팀은 표시만 남긴다


def test_경기_선택_상자가_좁은_화면에서_넘치지_않는다():
    """flex 안의 select 는 min-width 가 없으면 가장 긴 항목만큼 넓어져 카드를 뚫고 나간다."""
    rule = re.search(r"\.source-select \{([^}]*)\}", _style_css()).group(1)
    assert "min-width: 0" in rule


def test_텔레메트리_속도는_지금_위치_둘레만_그린다():
    """경기 전체의 속도를 한 화면에 그리면 선이 겹쳐 색 덩어리가 된다."""
    live_js = _js("live.js")
    rng = re.search(r"function telRange\(\) \{.*?\n\}\n", live_js, re.S).group(0)
    assert "tel.metric !== 'speed'" in rng and "player.idx" in rng
    draw = re.search(r"function telDraw\(\) \{.*?\n\}\n", live_js, re.S).group(0)
    assert "telRange()" in draw and "for (let i = i0; i <= i1; i++)" in draw
    assert "telRange()" in re.search(r"function telFrameAt\(.*?\n\}\n", live_js, re.S).group(0)   # 누른 자리도 같은 범위로 읽는다


def test_커뮤니티_알림은_브라우저_기본_팝업_대신_토스트와_모달을_쓴다():
    html, code = _index_html(), _all_js()
    assert not re.search(r"\b(?:alert|confirm)\s*\(", html + "\n" + code), "브라우저 기본 alert/confirm 이 남아 있다"
    assert 'id="toast-root"' in html and 'id="confirm-modal"' in html
    assert "function toast(" in code and "function askConfirm(" in code


def test_확장_UI_요소가_갖춰져_있다():
    html, code = _index_html(), _all_js()
    assert 'id="my-predictions-section"' in html and "function renderMyPredictions(" in code
    assert 'id="post-more-wrap"' in html and "function toggleLike(" in code and "function toggleComments(" in code
    assert 'id="post-search"' in html and "function setPostSort(" in code
    assert 'id="tab-compare"' in html and "function showCompare(" in code and "function renderCompare(" in code
    assert "function teamH2hHtml(" in code
    assert 'id="cal-ics-btn"' in html and "/api/calendar.ics" in code
    assert "e.code === 'Space'" in code and "obFullscreen()" in code


def test_공유_미리보기와_PWA_매니페스트가_유효하다():
    import json

    html = _index_html()
    assert '<meta property="og:image" content="/static/images/og-preview.jpg">' in html
    assert '<meta name="twitter:card" content="summary_large_image">' in html
    assert '<link rel="manifest" href="/static/manifest.json">' in html
    assert (REPO_ROOT / "static" / "images" / "og-preview.jpg").is_file()

    manifest = json.loads((REPO_ROOT / "static" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] and manifest["start_url"] == "/" and manifest["display"] == "standalone"
    assert manifest["icons"]
    for icon in manifest["icons"]:
        assert (REPO_ROOT / icon["src"].lstrip("/")).is_file(), icon["src"]


def _png(path):
    """(너비, 높이, 투명 여부). PNG 머리 부분만 읽는다."""
    head = (REPO_ROOT / path.lstrip("/")).read_bytes()[:26]
    assert head[:8] == b"\x89PNG\r\n\x1a\n", path
    return int.from_bytes(head[16:20]), int.from_bytes(head[20:24]), head[25] in (4, 6)


def test_홈_화면_아이콘은_PNG_이고_적힌_크기와_같다():
    import json

    touch = re.search(r'<link rel="apple-touch-icon" href="([^"]+)">', _index_html()).group(1)
    assert _png(touch) == (180, 180, False)               # 투명하면 아이폰이 검은 배경을 깐다

    icons = json.loads((REPO_ROOT / "static" / "manifest.json").read_text(encoding="utf-8"))["icons"]
    pngs = [i for i in icons if i["type"] == "image/png"]
    for icon in pngs:
        w, h, clear = _png(icon["src"])
        assert f"{w}x{h}" == icon["sizes"]
        assert not (clear and icon["purpose"] == "maskable"), "maskable 은 배경이 꽉 차야 한다"
    assert {(i["sizes"], i["purpose"]) for i in pngs} >= {
        ("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")}
    assert ".png'" in re.search(r"icon: '[^']+'", _js("notify.js")).group(0)


def test_챔피언_시나리오_화면은_서버_계산을_그대로_그린다():
    """점수표를 화면에도 두면 규정이 바뀔 때 서버와 어긋난다 → 계산은 /api/scenario 한 곳에서만."""
    html, code = _index_html(), _js("season.js")
    assert 'id="tab-scenario"' in html and "head === 'scenario'" in _js("core.js")
    assert "/api/scenario?" in code and "function renderScenario(" in code
    assert not re.search(r"25,\s*18,\s*15", code)


def test_시즌_결산_화면이_이어져_있다():
    html, code = _index_html(), _js("season.js")
    assert 'id="tab-recap"' in html and 'data-action="open-recap"' in html
    assert "head === 'recap'" in _js("core.js") and "function renderRecap(" in code
    assert 'data-action="open-recap"' in _js("schedule.js")            # 오프시즌 홈의 띠에서도 연다


def test_예측_화면은_네_항목을_서버_이름으로_보낸다():
    code = _js("community.js")
    for key in ("driver_name", "second", "third", "pole"):
        assert f"key: '{key}'" in code
    assert "function savePrediction(" in code and "function pickPrediction(" in code
    assert "p.points === 10" not in code          # 합계로 우승 적중을 세면 다른 조합의 10점까지 센다


def test_랩타임_비교는_레이스_화면에서만_필요할_때_받는다():
    code, results_js = _js("laps.js"), _js("results.js")
    assert "key === 'race' ? tyreChart(rows, extra) + lapSlot(" in results_js and "lapMount();" in results_js
    assert "IntersectionObserver" in code and "/laps`" in code
    assert 'tabindex="0"' in code and "ArrowRight" in code            # 키보드로도 랩을 짚는다


def test_알림_허용은_버튼을_눌렀을_때만_묻는다():
    code = _js("notify.js")
    assert code.count("requestPermission(") == 1
    toggle = re.search(r"async function notiToggle\(\) \{.*?\n\}\n", code, re.S).group(0)
    assert "requestPermission(" in toggle
    assert "notiToggle" not in _js("app.js").split("// 앱 초기화")[1]      # 화면이 뜰 때 부르지 않는다


def test_알림용_서비스_워커는_요청을_가로채지_않는다():
    """fetch 를 가로채면 배포 뒤에도 옛 화면이 남을 수 있다."""
    sw = _js("sw.js")
    assert "addEventListener('fetch'" not in sw and "caches" not in sw
    assert "notificationclick" in sw and "'/static/sw.js'" in _js("notify.js")


def test_알림이_다루는_세션_이름이_일정과_같다():
    names = set(re.findall(r"'([^']+)'", re.search(r"NOTI_MAIN = new Set\(\[(.*?)\]", _js("notify.js")).group(1)))
    assert {"Race", "Qualifying", "Sprint", "Sprint Qualifying"} <= names
    for name in names:
        assert re.search(rf"['\"]{name}['\"]\s*:", _js("ko.js")), f"ko.js 에 없는 세션 이름: {name}"


def test_한글을_조합하는_중의_엔터로는_댓글을_보내지_않는다():
    code = _js("app.js")
    handler = code[code.index("addEventListener('keydown'"):]
    guard, send = handler.index("e.isComposing || e.keyCode === 229"), handler.index("submitComment(")
    assert guard < send
