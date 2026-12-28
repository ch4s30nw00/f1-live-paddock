// 한국어 표기 사전(static/ko.js). 로드에 실패해도 화면이 죽지 않게 영문 그대로 내보내는 대체품을 둔다.
if (!window.ko) {
    const same = x => x || '';
    window.ko = { driver: same, team: same, gp: same, circuit: same, country: same, session: same, label: same, nationality: same };
}

let newsLoaded = false;
// ===== 주소(해시) 라우팅 =====
// 화면마다 주소가 있다 — 새로고침·뒤로 가기·링크 공유가 되게. 서버 설정 없이 되도록 해시를 쓴다.
//   (없음)=홈  #news  #results[/연도[/라운드[/세션]]]  #drivers  #constructors  #lineup
//   #schedule[/연도]  #live  #community  #driver/<id>[/연도]  #team/<id>[/연도]  #privacy
// 화면을 바꾸는 코드는 DOM을 직접 건드리지 않고 navigate() 로 주소만 바꾼다. 실제로 그리는 것은 route() 하나다.
const TAB_PATH = { 'tab-home': '', 'tab-news': 'news', 'tab-results': 'results', 'tab-drivers': 'drivers',
                   'tab-constructors': 'constructors', 'tab-lineup': 'lineup', 'tab-schedule': 'schedule',
                   'tab-live': 'live', 'tab-community': 'community' };
const PATH_TAB = Object.fromEntries(Object.entries(TAB_PATH).map(([tab, path]) => [path || 'home', tab]));
const SITE_TITLE = document.title;
const tabLast = {};        // 탭별로 마지막에 보던 주소 (다른 탭에 갔다 돌아오면 보던 화면 그대로)

function curPath() { return location.hash.replace(/^#\/?/, ''); }

// path 로 이동한다. replace: 뒤로 가기에 남기지 않는다(세션·연도 칩처럼 같은 화면 안의 전환)
// 새 화면으로 갈 때는 방문 기록에 둘을 적어 둔다 — 떠나는 화면의 스크롤 위치(y)와,
// 새 화면의 뒤로 가기 버튼에 쓸 떠나온 화면 이름(from).
function navigate(path, opts = {}) {
    restoreY = 0;
    if (path !== curPath()) {
        const url = location.pathname + location.search + (path ? '#' + path : '');
        if (opts.replace) history.replaceState(history.state, '', url);
        else {
            history.replaceState({ ...history.state, y: window.scrollY }, '');
            history.pushState({ from: pageLabel }, '', url);
        }
    }
    route();
    if (!opts.replace) window.scrollTo(0, 0);
}

// ----- 화면 이름과 뒤로 가기 버튼 -----
let pageLabel = '홈';      // 지금 화면의 이름 (브라우저 탭 제목, 다음 화면의 뒤로 가기 문구)
let backTo = null;         // 상세 화면이면 기록이 없을 때 갈 윗 화면 { path, label }, 아니면 null
let restoreY = 0;          // 뒤로 왔을 때 되돌릴 스크롤 위치 (내용이 늦게 차는 화면은 그린 뒤에 맞춘다)

function setPage(label) {
    pageLabel = label;
    document.title = label === '홈' ? SITE_TITLE : `${label} · ${SITE_TITLE}`;
}

// 상세 화면에서만 보인다. 이 사이트 안에서 왔으면 바로 앞 화면으로, 링크로 바로 열었으면 윗 화면으로.
function renderBack() {
    const btn = document.getElementById('back-btn');
    btn.hidden = !backTo;
    if (backTo) btn.textContent = '← ' + ((history.state || {}).from || backTo.label);
}
function goBack() {
    if ((history.state || {}).from) history.back();
    else if (backTo) { navigate(backTo.path, { replace: true }); window.scrollTo(0, 0); }
}

function restoreScroll() {
    if (!restoreY) return;
    window.scrollTo(0, restoreY);
    if (Math.abs(window.scrollY - restoreY) < 2) restoreY = 0;
}
for (const ev of ['wheel', 'touchmove']) window.addEventListener(ev, () => { restoreY = 0; }, { passive: true });

// 버튼이 아닌 곳(홈의 '더 보기' 등)에서 탭을 여는 용도 — 그 탭의 첫 화면으로 간다
function goTab(tabId) { navigate(TAB_PATH[tabId] || ''); }

// 화면 안 링크(<a href="#...">)는 전부 navigate() 로 보낸다. 표의 줄이나 카드에도 누르면 가는 곳이
// 있으므로, 줄보다 먼저(capture) 받아서 링크만 따라간다. Ctrl·Shift 클릭(새 탭·새 창)은 브라우저에 맡긴다.
document.addEventListener('click', e => {
    const a = e.target.closest && e.target.closest('a[href^="#"]');
    if (!a) return;
    e.stopPropagation();
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    navigate(a.getAttribute('href').slice(1));
}, true);

// 메뉴 버튼: 다른 탭에서 오면 그 탭에서 마지막에 보던 화면으로, 이미 그 탭이면 첫 화면으로
function switchTab(tabId) {
    const active = document.querySelector('.tab-content.active');
    const here = active && active.id === tabId;
    navigate(here ? TAB_PATH[tabId] : (tabLast[tabId] ?? TAB_PATH[tabId]));
}

// 상세 화면은 메뉴에 없다 → 그 화면이 속한 메뉴를 켜 둔다
const MENU_OF = { 'tab-driver': 'tab-drivers', 'tab-team': 'tab-constructors', 'tab-compare': 'tab-drivers', 'tab-scenario': 'tab-drivers', 'tab-recap': 'tab-results' };

// 탭 본문과 메뉴 버튼의 활성 표시만 바꾼다(주소는 건드리지 않는다)
// 메뉴가 화면보다 길 때 가려진 쪽을 표시한다 (CSS 의 .more-l · .more-r)
function navFade() {
    const nav = document.querySelector('.nav-tabs'), max = nav.scrollWidth - nav.clientWidth;
    nav.classList.toggle('more-l', nav.scrollLeft > 4);
    nav.classList.toggle('more-r', nav.scrollLeft < max - 4);
}
document.querySelector('.nav-tabs').addEventListener('scroll', navFade, { passive: true });
window.addEventListener('resize', navFade);

function showTab(tabId) {
    document.querySelectorAll('.tab-content').forEach(el => el.classList.toggle('active', el.id === tabId));
    const menu = MENU_OF[tabId] || tabId;
    document.querySelectorAll('.tab-btn').forEach(b => {
        const on = b.dataset.tab === menu;
        b.classList.toggle('active', on);
        on ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current');
        if (!on) return;
        setPage(b.textContent.trim());
        // 좁은 화면에서는 메뉴가 가로로 밀린다 → 켜진 메뉴가 보이게 (페이지는 움직이지 않는다)
        const nav = b.parentElement, left = b.offsetLeft - nav.offsetLeft;
        if (left < nav.scrollLeft || left + b.offsetWidth > nav.scrollLeft + nav.clientWidth) {
            nav.scrollLeft = left - (nav.clientWidth - b.offsetWidth) / 2;
        }
    });
    navFade();
    // 뉴스 탭은 처음 열 때만 로드(유튜브 iframe을 미리 안 불러오도록)
    if (tabId === 'tab-news' && !newsLoaded) { newsLoaded = true; loadNews(); loadVideos(); }
    if (tabId === 'tab-community' && !communityLoaded) { communityLoaded = true; loadCommunity(); }
    // 포인트 추이 그래프는 너비를 재서 그린다 → 탭이 보이는 순간에 그려야 한다
    if (TREND_KIND[tabId]) trendPlot(TREND_KIND[tabId]);
}

function route() {
    const path = curPath();
    const parts = path.split('/').filter(Boolean);
    const head = parts[0] || 'home';
    backTo = null;
    if (head === 'driver' && DRV_ID.test(parts[1] || '')) {
        backTo = { path: 'drivers', label: '드라이버 순위' };
        renderBack();
        return showDriver(parts[1], Number(parts[2]));
    }
    if (head === 'team' && DRV_ID.test(parts[1] || '')) {
        backTo = { path: 'constructors', label: '컨스트럭터 순위' };
        renderBack();
        return showTeam(parts[1], Number(parts[2]));
    }
    if (head === 'compare') {
        backTo = { path: 'drivers', label: '드라이버 순위' };
        renderBack();
        return showCompare(parts[1], parts[2], Number(parts[3]));
    }
    if (head === 'scenario') {
        backTo = { path: 'drivers', label: '드라이버 순위' };
        renderBack();
        return showScenario(parts[1] === undefined ? null : Number(parts[1]));
    }
    if (head === 'recap') {
        backTo = { path: 'results', label: '경기 결과' };
        renderBack();
        return showRecap(Number(parts[1]));
    }
    if (head === 'privacy') {                      // 메뉴가 아니라 바닥글에서 연다
        backTo = { path: '', label: '홈' };
        renderBack();
        showTab('tab-privacy');
        setPage('이용 안내 · 개인정보');
        return loadContact();
    }
    const tabId = PATH_TAB[head];
    if (!tabId) {
        // 모르는 주소 → 홈으로 고쳐 놓는다
        history.replaceState(null, '', location.pathname + location.search);
        renderBack();
        return showTab('tab-home');
    }
    tabLast[tabId] = path;
    showTab(tabId);
    if (tabId === 'tab-results') routeResults(parts[1], parts[2], parts[3]);
    if (tabId === 'tab-schedule') routeSchedule(parts[1]);
    renderBack();
}
// 뒤로/앞으로 가기, 주소창에서 직접 고친 경우
window.addEventListener('hashchange', () => {
    const y = restoreY = (history.state || {}).y || 0;
    route();                     // 이미 받아 둔 화면이면 이 안에서 위치까지 맞추고 restoreY 를 비운다
    window.scrollTo(0, y);
    restoreScroll();
});

// 재생 컨트롤 아이콘 — 이모지는 OS마다 크기·정렬이 달라 SVG로 고정한다
const ICON_PAUSE = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>';
const ICON_PLAY  = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5.5v13l11-6.5-11-6.5Z"/></svg>';
const ICON_FLAG  = '<svg class="rc-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 21V4"/><path d="M5 4h13l-2.5 4L18 12H5"/></svg>';
const ICON_WARN  = '<svg class="rc-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4 2.5 20h19L12 4Z"/><path d="M12 10v4M12 17.5v.01"/></svg>';
const ICON_INFO  = '<svg class="rc-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8v.01"/></svg>';
const ICON_RADIO = '<svg class="rc-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 10h16v9H4z"/><path d="M18 10 8 4"/><circle cx="9" cy="14.5" r="2"/><path d="M15 13h3M15 16h3"/></svg>';

function esc(s) { return (s || '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }

// 다크 테마 토스트 알림 & 커스텀 확인 대화상자 (브라우저 기본 alert/confirm 대체)
function toast(msg, kind = 'info') {
    const root = document.getElementById('toast-root');
    if (!root) return;
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.textContent = msg;
    root.appendChild(el);
    setTimeout(() => { el.remove(); }, 3200);
}

let confirmResolver = null;
function askConfirm(message, okLabel = '삭제') {
    const modal = document.getElementById('confirm-modal');
    const msgEl = document.getElementById('confirm-msg');
    const okBtn = document.getElementById('confirm-ok');
    const cancelBtn = document.getElementById('confirm-cancel');
    if (!modal) return Promise.resolve(false);
    msgEl.textContent = message;
    okBtn.textContent = okLabel;
    modal.hidden = false;
    cancelBtn.focus();
    return new Promise(resolve => {
        const done = val => {
            modal.hidden = true;
            confirmResolver = null;
            resolve(val);
        };
        confirmResolver = done;
        okBtn.onclick = () => done(true);
        cancelBtn.onclick = () => done(false);
        modal.onclick = e => { if (e.target === modal) done(false); };
    });
}
document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && confirmResolver) { e.preventDefault(); confirmResolver(false); }
});

// 뉴스·영상은 한 번 받아서 뉴스 탭(전체)과 홈(앞의 몇 개)에 같이 그린다
const HOME_NEWS = 4, HOME_VIDEOS = 4;

function safeHttpUrl(url) {
    const u = (url || '').trim();
    return /^https?:\/\//i.test(u) ? u : '';
}

function newsItemHtml(n) {
    const d = new Date(n.date);
    const ds = isNaN(d) ? '' : d.toLocaleDateString('ko-KR', { month: '2-digit', day: '2-digit' });
    const link = safeHttpUrl(n.link);
    const imgUrl = safeHttpUrl((n.image || '').replace(/\/w_\d+\//, '/w_320/'));  // F1 CDN 썸네일 축소
    const thumb = imgUrl
        ? `<img class="news-thumb" src="${esc(imgUrl)}" loading="lazy" data-hide-on-error="1">`
        : '';
    return `<a class="news-item" href="${esc(link || '#')}" target="_blank" rel="noopener noreferrer">
        ${thumb}
        <div class="news-text">
            <span class="news-title">${esc(n.title)}</span>
            <span class="news-date">${ds}</span>
        </div>
    </a>`;
}

function videoCardHtml(v) {
    return `<a class="video-card" href="https://www.youtube.com/watch?v=${esc(v.id)}" target="_blank" rel="noopener">
        <div class="video-thumb">
            <img src="https://i.ytimg.com/vi/${esc(v.id)}/hqdefault.jpg" loading="lazy" alt="">
        </div>
        <div class="video-title">${esc(v.title)}</div>
    </a>`;
}

async function loadNews() {
    const full = document.getElementById('news-list'), home = document.getElementById('home-news');
    const fail = msg => { full.innerHTML = home.innerHTML = `<p class="muted">${msg}</p>`; };
    try {
        const items = await (await fetch('/api/news')).json();
        if (!items.length) return fail('뉴스를 불러오지 못했습니다.');
        full.innerHTML = items.map(newsItemHtml).join('');
        home.innerHTML = items.slice(0, HOME_NEWS).map(newsItemHtml).join('');
    } catch (e) { fail('뉴스 로드 실패'); }
}

async function loadVideos() {
    const full = document.getElementById('video-grid'), home = document.getElementById('home-videos');
    const fail = msg => { full.innerHTML = home.innerHTML = `<p class="muted">${msg}</p>`; };
    try {
        const vids = await (await fetch('/api/videos')).json();
        if (!vids.length) return fail('영상을 불러오지 못했습니다.');
        full.innerHTML = vids.map(videoCardHtml).join('');
        home.innerHTML = vids.slice(0, HOME_VIDEOS).map(videoCardHtml).join('');
    } catch (e) { fail('영상 로드 실패'); }
}
