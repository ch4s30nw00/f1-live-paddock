// ===== 중앙 이벤트 위임 & 앱 초기화 =====
// 인라인 onclick/onerror/onchange 등을 모두 없애고(엄격한 CSP: script-src 'self'),
// data-action · data-fallback-src · data-hide-on-error 속성으로 한곳에서 연결한다.

// 이미지 로드 실패 처리 (error 이벤트는 버블링하지 않아 캡처 단계에서 받는다)
document.addEventListener('error', e => {
    const img = e.target;
    if (!img || img.tagName !== 'IMG') return;
    if (img.dataset.hideOnError) {
        img.style.display = 'none';
        return;
    }
    const fallback = img.dataset.fallbackSrc;
    if (fallback) {
        delete img.dataset.fallbackSrc;
        img.src = fallback;
    }
}, true);

// 클릭 위임
const CLICK_ACTIONS = {
    'switch-tab': d => switchTab(d.tab),
    'go-tab': d => goTab(d.tab),
    'go-back': () => goBack(),
    'home-stand': d => setHomeStand(d.mode),
    'route': () => route(),
    'open-driver': d => openDriver(d.driver),
    'open-team': d => openTeam(d.team),
    'open-compare': d => openCompare(d.driver),
    'swap-compare': () => swapCompare(),
    'open-scenario': () => openScenario(),
    'noti-toggle': () => notiToggle(),
    'noti-test': () => notiTest(),
    'lap-retry': () => loadLaps(),
    'open-recap': d => openRecap(d.year),
    'pick-recap-year': d => pickRecapYear(Number(d.year)),
    'scn-reset': d => scnReset(Number(d.round) || 0),
    'pick-compare-year': d => pickCompareYear(Number(d.year)),
    'pick-driver-year': d => {
        pickDriverYear(Number(d.year));
        if (d.scroll) {
            const target = document.getElementById(d.scroll);
            if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
    },
    'pick-team-year': d => {
        pickTeamYear(Number(d.year));
        if (d.scroll) {
            const target = document.getElementById(d.scroll);
            if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
    },
    'trend-toggle': d => trendToggle(d.kind, Number(d.idx)),
    'ob-toggle': d => obToggle(d.on === '1'),
    'ob-step': d => obStep(Number(d.step)),
    'ob-fullscreen': () => obFullscreen(),
    'ob-cam': d => obSetCam(d.cam),
    'ob-pick': d => obPick(d.num),
    'toggle-play': () => togglePlay(),
    'radio-stop': () => radioStop(),
    'tel-metric': d => telMetric(d.metric),
    'pick-year': d => pickYear(Number(d.year)),
    'open-gp': d => openGp(Number(d.round)),
    'open-gp-home': d => openGpFromHome(Number(d.year), Number(d.round)),
    'pick-sess': d => pickSess(d.sess),
    'pick-cal-year': d => pickCalYear(Number(d.year)),
    'save-prediction': () => savePrediction(),
    'pick-lb-year': d => pickLbYear(Number(d.year)),
    'logout': () => logout(),
    'leave-site': () => leaveSite(),
    'submit-post': () => submitPost(),
    'edit-post': d => editPost(Number(d.id)),
    'delete-post': d => deletePost(Number(d.id), d.mine === '1'),
    'toggle-like': d => toggleLike(Number(d.id)),
    'toggle-comments': d => toggleComments(Number(d.id)),
    'load-more-posts': () => loadPosts(true),
    'sort-posts': d => setPostSort(d.sort),
    'submit-comment': d => submitComment(Number(d.id)),
    'delete-comment': d => deleteComment(Number(d.postId), Number(d.id), d.mine === '1'),
    'cancel-edit': () => renderPostList(),
    'save-edit': (d, el) => saveEdit(Number(d.id), el),
};

document.addEventListener('click', e => {
    const el = e.target.closest ? e.target.closest('[data-action]') : null;
    if (!el) return;
    // 표 행(tr)이나 카드 안에 있는 링크(a)를 누른 경우 링크 이동을 우선한다
    if (e.target.closest('a') && !el.matches('a')) return;
    const fn = CLICK_ACTIONS[el.dataset.action];
    if (fn) fn(el.dataset, el);
});

// 선택·입력 위임
document.addEventListener('change', e => {
    const id = e.target && e.target.id;
    if (id === 'replay-select') onSelectChange();
    else if (id === 'tel-a' || id === 'tel-b') telPick();
    else if (id === 'cmp-a' || id === 'cmp-b') onComparePick();
    else if (id === 'scn-after') navigate('scenario/' + Number(e.target.value), { replace: true });
    else if (e.target && e.target.dataset && e.target.dataset.scnPick) scnPick(e.target);
    else if (e.target && e.target.dataset && e.target.dataset.predSlot) pickPrediction(e.target);
    else if (e.target && e.target.dataset && e.target.dataset.lapPick) lapPick(e.target);
    else if (e.target && e.target.dataset && e.target.dataset.noti) notiPick(e.target);
});

document.addEventListener('input', e => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'scrub') scrubTo(t.value);
    else if (t.id === 'post-input') {
        const cc = document.getElementById('char-count');
        if (cc) cc.textContent = t.value.length + ' / 1000';
    } else if (t.id === 'post-search') {
        onPostSearchInput(t.value);
    }
});

document.addEventListener('keydown', e => {
    const t = e.target;
    // 한글을 조합하는 중의 Enter 는 글자를 확정하는 것이지 등록이 아니다. 맥에서는 이어서 진짜 Enter 가
    // 한 번 더 와서 두 번 보내게 된다. (사파리는 그 순간 isComposing 이 이미 꺼져 있어 keyCode 229 로 안다)
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter' && t && t.dataset && t.dataset.commentInput) {
        e.preventDefault();
        submitComment(Number(t.dataset.commentInput));
    }
});

// 타이어 전략 차트 툴팁 위임
document.addEventListener('mousemove', e => {
    if (e.target && e.target.closest && e.target.closest('.tyre-chart')) tyreTip(e);
});
document.addEventListener('mouseout', e => {
    const chart = e.target && e.target.closest && e.target.closest('.tyre-chart');
    if (chart && (!e.relatedTarget || !chart.contains(e.relatedTarget))) tyreTip(null);
});
document.addEventListener('focusin', e => {
    if (e.target && e.target.closest && e.target.closest('.tyre-chart')) tyreTip(e);
});
document.addEventListener('focusout', e => {
    const chart = e.target && e.target.closest && e.target.closest('.tyre-chart');
    if (chart && (!e.relatedTarget || !chart.contains(e.relatedTarget))) tyreTip(null);
});
document.addEventListener('click', e => {
    if (e.target && e.target.closest && e.target.closest('.tyre-chart')) tyreTip(e);
});

// 앱 초기화
window.addEventListener('load', () => {
    tmapInit();                             // 서킷 맵 캔버스 준비
    loadSeason();                           // 시즌 연도·오프시즌 여부 (제목과 일정 탭이 쓴다)
    loadDriverStandings();
    loadConstructorStandings();
    loadTrend();                            // 순위 화면의 포인트 추이 그래프
    loadSchedule();
    setInterval(loadSchedule, 60000);       // 1분마다 일정 갱신(카운트다운·다음 세션)
    renderNoti();                           // 세션 시작 알림 설정(일정 탭)
    setInterval(notiTick, 20000);           // 가려진 탭에서는 브라우저가 1분에 한 번으로 늦춘다
    loadCalendar();                         // 시즌 일정(라운드 카드)
    setInterval(loadCalendar, 300000);      // 5분마다 — 끝남/진행 중 표시가 따라오게
    loadRecordings();                       // 녹화 목록 로드 → 드롭다운 채우고 최신 경기 재생
    connectWS();                            // 라이브 웹소켓 접속 (세션 중이면 라이브 자동 진입)
    newsLoaded = true; loadNews(); loadVideos();   // 첫 화면(홈)이 뉴스·영상 앞부분을 보여주므로 바로 로드

    // 로그인 리다이렉트(?tab=community) / 에러(?login_error=) → 커뮤니티 탭 주소로 바꿔 놓는다
    // (에러 안내가 커뮤니티 탭 안에 있어서, 에러일 때도 그 탭으로 간다)
    const params = new URLSearchParams(location.search);
    if (params.get('tab') === 'community' || params.get('login_error')) {
        history.replaceState(null, '', location.pathname + '#community');
    } else if (params.get('tab')) {
        history.replaceState(null, '', location.pathname + location.hash);
    }
    route();                                // 주소대로 첫 화면을 연다
    const le = params.get('login_error');
    if (le) {
        const msgs = {
            google_not_configured: '구글 로그인이 아직 설정되지 않았어요.'
        };
        const m = document.getElementById('login-msg');
        if (m) m.innerHTML = `<p style="color:#ff6b6b; font-size:13px; margin:6px 0;">${msgs[le] || '로그인에 실패했어요. 다시 시도해주세요.'}</p>`;
    }
});
