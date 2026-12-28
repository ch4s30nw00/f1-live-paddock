// 커뮤니티: 로그인 상태 + 게시판
let communityLoaded = false;

async function loadCommunity() {
    // 하나가 실패해도 나머지는 뜨도록 병렬 + 개별 실행
    renderAuth();
    loadPredictions();
    loadPosts();
}

let nextRace = null;       // 서버가 정한 '지금 예측을 받는 레이스' (마감 시각·잠김 여부 포함)
let predReloadTimer = null;
let currentMe = { logged_in: false };

function renderMyPredictions(preds) {
    const el = document.getElementById('my-predictions-section');
    if (!el) return;
    if (!preds) { el.innerHTML = ''; return; }
    if (!preds.length) {
        el.innerHTML = '<div class="my-pred-box"><div class="my-pred-head"><h3>내 예측 기록</h3></div><p class="muted" style="margin:0;">아직 참여한 예측이 없습니다.</p></div>';
        return;
    }
    const scored = preds.filter(p => p.points !== null && p.points !== undefined);
    const totalPts = scored.reduce((a, p) => a + Number(p.points), 0);
    const hits = scored.filter(p => p.points === 10).length;
    const pods = scored.filter(p => p.points === 3).length;
    const raceLabel = p => {
        if (p.race_name) return ko.gp(p.race_name);
        if (calData && calData.year === p.year) {
            const r = (calData.rounds || []).find(x => x.round === p.round);
            if (r && r.name) return ko.gp(r.name);
        }
        return `${p.year} 시즌 라운드 ${p.round}`;
    };
    const badge = pts => {
        if (pts === null || pts === undefined) return '<span class="pred-pts-tag wait">채점 대기</span>';
        if (pts >= 10) return `<span class="pred-pts-tag win">+${Number(pts)}점 · 우승 적중</span>`;
        if (pts > 0) return `<span class="pred-pts-tag podium">+${Number(pts)}점 · 포디움</span>`;
        return '<span class="pred-pts-tag miss">0점</span>';
    };
    el.innerHTML = `<div class="my-pred-box">
        <div class="my-pred-head">
            <h3>내 예측 기록</h3>
            <span class="my-pred-summary">${preds.length}회 참여 · 적중 ${hits} · 포디움 ${pods} · 누적 <b>${totalPts}점</b></span>
        </div>
        <div class="my-pred-list">${preds.map(p => `
            <div class="my-pred-row">
                <span class="my-pred-round">${Number(p.year)} R${Number(p.round)}</span>
                <span class="my-pred-race">${esc(raceLabel(p))}</span>
                <span class="my-pred-pick">${esc(ko.driver(p.driver))}</span>
                ${badge(p.points)}
            </div>`).join('')}
        </div>
    </div>`;
}

async function loadPredictions() {
    const el = document.getElementById('prediction-section');
    loadLeaderboard();
    // 내 예측 기록은 오프시즌에도 로그인한 사용자에게 보여 준다
    let myPreds = null;
    try {
        const myRes = await fetch('/api/my-predictions');
        if (myRes.ok) myPreds = await myRes.json();
    } catch (e) { /* 비로그인 */ }
    renderMyPredictions(myPreds);

    try {
        // 1. 지금 다루는 레이스 — 서버가 정한다(마감 판정도 서버가 한다)
        nextRace = (await (await fetch('/api/predictions/open')).json()).race;
        if (!nextRace) {
            el.innerHTML = `<p class="muted">${offseasonPredictionMsg() || '예측할 다음 레이스가 아직 없습니다.'}</p>`;
            return;
        }
        const { year, round } = nextRace;

        // 2. 예측 현황 로드
        const predictions = await (await fetch(`/api/predictions/${year}/${round}`)).json();

        // 3. 내 예측 찾기
        const myPred = (myPreds || []).find(p => p.year === year && p.round === round);
        const myVote = myPred ? myPred.driver : null;

        await renderPredictions(predictions, myVote);

        // 마감 시각이 지나면 스스로 잠긴 화면으로 바꾼다(setTimeout 한계 때문에 하루 안쪽일 때만).
        // 남은 시간은 서버가 준 값을 쓴다 — 기기 시계가 틀려도 잠김 여부가 어긋나지 않게.
        clearTimeout(predReloadTimer);
        const left = nextRace.seconds_left * 1000;
        if (!nextRace.locked && left < 86400000) predReloadTimer = setTimeout(loadPredictions, left + 1500);
    } catch (e) {
        console.error("예측 로드 실패:", e);
        el.innerHTML = '<p class="muted">예측 로드 실패</p>';
    }
}

// "2일 3시간", "5시간 12분", "8분"
function timeLeft(ms) {
    const m = Math.max(0, Math.floor(ms / 60000));
    const d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60), mi = m % 60;
    if (d) return `${d}일 ${h}시간`;
    if (h) return `${h}시간 ${mi}분`;
    return `${mi}분`;
}

async function renderPredictions(predictions, myVote) {
    const el = document.getElementById('prediction-section');
    if (!nextRace) {
        el.innerHTML = '<p class="muted">다음 레이스가 없습니다.</p>';
        return;
    }

    const me = await (await fetch('/api/me')).json();
    const driverList = allDrivers.map(d => d.name);
    const locked = nextRace.locked;       // 잠김 여부는 서버가 정한다
    const canVote = me.logged_in && !locked;

    let html = `<p class="prediction-subtitle">R${Number(nextRace.round)} · ${esc(ko.gp(nextRace.name))} (${esc(ko.circuit(nextRace.circuit))}) 우승자 예측</p>`;
    html += locked
        ? `<div class="pred-deadline locked"><b>예측 마감</b><span>레이스가 시작되어 더 이상 바꿀 수 없습니다. 레이스가 끝나면 자동으로 채점됩니다.</span></div>`
        : `<div class="pred-deadline"><span>마감 <b>${fmtWhen(nextRace.deadline)}</b> (레이스 시작)</span><span>${timeLeft(nextRace.seconds_left * 1000)} 남음</span></div>`;
    html += '<div class="prediction-table">';

    for (const [idx, driver] of driverList.entries()) {
        const pred = predictions.find(p => p.driver === driver);
        const votes = pred ? pred.votes : 0;
        const isMyVote = myVote === driver;
        html += `<div class="prediction-row ${isMyVote ? 'my-vote' : ''}">
            <span class="prediction-driver">${drvLink(allDrivers[idx].id, esc(ko.driver(driver)))}${isMyVote && !canVote ? '<span class="mini-tag gold">내 예측</span>' : ''}</span>
            <span class="prediction-votes">${votes} 표</span>
            ${canVote ? `<button class="btn-vote ${isMyVote ? 'active' : ''}" data-action="submit-vote" data-idx="${idx}">
                ${isMyVote ? '✓ 선택됨' : '투표'}
            </button>` : ''}
        </div>`;
    }

    html += '</div>';
    if (!me.logged_in && !locked) {
        html += '<p class="muted" style="margin-top:10px;">로그인 후 우승자를 예측할 수 있습니다.</p>';
    }

    el.innerHTML = html;
}

async function submitVote(idx) {
    // 버튼은 순번만 넘긴다(이름을 onclick 문자열에 넣으면 작은따옴표에서 깨진다).
    // 서버가 받는 키는 영문 이름 그대로다.
    const driverName = (allDrivers[idx] || {}).name;
    if (!nextRace || !driverName) return;
    try {
        const res = await fetch(`/api/predictions/${nextRace.year}/${nextRace.round}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ driver_name: driverName })
        });
        if (res.ok) {
            toast(`${ko.driver(driverName)} 우승 예측을 저장했습니다.`, 'ok');
            loadPredictions();  // 새로고침
        } else if (res.status === 401) {
            toast('로그인이 필요합니다.', 'err');
        } else if (res.status === 409) {
            toast('예측이 마감되었습니다. 레이스가 시작된 뒤에는 바꿀 수 없습니다.', 'err');
            loadPredictions();  // 잠긴 화면으로
        } else if (res.status === 404) {
            toast('이 레이스는 아직 예측을 받을 수 없습니다.', 'err');
        } else if (res.status === 429) {
            toast('요청이 너무 빠릅니다. 잠시 후 다시 시도해 주세요.', 'err');
        } else {
            toast('예측을 저장하지 못했습니다.', 'err');
        }
    } catch (e) {
        console.error("예측 저장 실패:", e);
        toast('예측 저장 중 오류가 발생했습니다.', 'err');
    }
}

// ===== 예측 리더보드 =====
let lbYear = null;         // 사용자가 고른 시즌. null 이면 서버 기본값

function pickLbYear(y) { lbYear = y; loadLeaderboard(); }

async function loadLeaderboard() {
    const el = document.getElementById('leaderboard-section');
    try {
        const d = await (await fetch('/api/predictions/leaderboard' + (lbYear ? '?year=' + lbYear : ''))).json();
        document.getElementById('h-leaderboard').textContent = d.year && d.rows.length ? `${d.year} 예측 리더보드` : '예측 리더보드';
        const rule = `<p class="muted" style="margin:0 0 var(--s4);">우승자를 맞히면 <b>${Number(d.win_points)}점</b>, 고른 드라이버가 2·3위면 <b>${Number(d.podium_points)}점</b>. 레이스가 끝나면 자동으로 채점됩니다.</p>`;
        if (!d.rows.length) {
            el.innerHTML = rule + '<p class="muted">아직 채점된 예측이 없습니다. 예측한 레이스가 끝나면 여기에 순위가 나옵니다.</p>';
            return;
        }
        const years = d.years.length > 1 ? `<div class="year-row">${d.years.map(y =>
            `<button class="year-chip ${y === d.year ? 'active' : ''}" data-action="pick-lb-year" data-year="${Number(y)}">${Number(y)}</button>`).join('')}</div>` : '';
        // 이름은 사용자가 정한 값이라 반드시 esc() 를 거친다
        const row = r => `<tr class="no-link ${r.me ? 'lb-me' : ''}">
            <td><span class="rank-badge ${r.rank <= 3 ? 'r' + Number(r.rank) : ''}">${Number(r.rank)}</span></td>
            <td class="lb-name">${esc(r.name)}${r.me ? '<span class="mini-tag gold">나</span>' : ''}</td>
            ${statCell(r.hits)}${statCell(r.podiums)}<td class="stat-col lb-played">${Number(r.played)}</td>
            <td class="points">${Number(r.points)}<small>pts</small></td>
        </tr>`;
        const mineBelow = d.me && !d.rows.some(r => r.me)
            ? `<tr class="no-link lb-gap"><td colspan="6">⋯</td></tr>${row(d.me)}` : '';
        el.innerHTML = rule + years + `<table class="lb-table">
            <thead><tr><th>순위</th><th>이름</th><th class="stat-col">적중</th><th class="stat-col">포디움</th><th class="stat-col lb-played">참여</th><th>점수</th></tr></thead>
            <tbody>${d.rows.map(row).join('')}${mineBelow}</tbody>
        </table>` + (d.players > d.rows.length ? `<p class="muted" style="margin-top:var(--s3);">참여 ${Number(d.players)}명 중 상위 ${d.rows.length}명</p>` : '');
    } catch (e) {
        console.error("리더보드 로드 실패:", e);
        el.innerHTML = '<p class="muted">리더보드를 불러오지 못했습니다.</p>';
    }
}

async function renderAuth() {
    const box = document.getElementById('auth-box');
    let me, status;
    try {
        me = await (await fetch('/api/me')).json();
        status = await (await fetch('/api/auth_status')).json();
    } catch (e) { box.innerHTML = '<p class="muted">로그인 상태 확인 실패</p>'; return; }
    currentMe = me;

    if (me.logged_in) {
        box.innerHTML = `
            <div class="user-row">
                ${me.picture ? `<img class="user-avatar" src="${esc(me.picture)}" data-hide-on-error="1">` : ''}
                <span class="user-name">${esc(me.name)}</span>
                <span class="post-badge badge-${esc(me.provider)}">${esc(me.provider)}</span>
                ${me.is_admin ? '<span class="mini-tag gold">관리자</span>' : ''}
                <button class="btn-logout" data-action="logout">로그아웃</button>
            </div>
            <div class="write-area">
                <textarea id="post-input" placeholder="F1 이야기를 남겨보세요... (최대 1000자)" maxlength="1000"></textarea>
                <div class="write-foot">
                    <span class="char-count" id="char-count">0 / 1000</span>
                    <button class="btn-post" data-action="submit-post">등록</button>
                </div>
            </div>`;
    } else {
        const g = status.google
            ? `<a class="btn-login btn-google" href="/auth/google/login"><svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="#4285F4" d="M23 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.2a5.3 5.3 0 0 1-2.3 3.5v2.9h3.7c2.2-2 3.4-5 3.4-8.6Z"/><path fill="#34A853" d="M12 23.5c3.1 0 5.7-1 7.6-2.8l-3.7-2.9c-1 .7-2.3 1.1-3.9 1.1-3 0-5.5-2-6.4-4.7H1.8v3C3.7 20.9 7.6 23.5 12 23.5Z"/><path fill="#FBBC05" d="M5.6 14.2a6.9 6.9 0 0 1 0-4.4v-3H1.8a11.5 11.5 0 0 0 0 10.4l3.8-3Z"/><path fill="#EA4335" d="M12 4.8c1.7 0 3.2.6 4.4 1.7l3.3-3.3C17.7 1.3 15.1.2 12 .2 7.6.2 3.7 2.8 1.8 6.8l3.8 3C6.5 7 9 4.8 12 4.8Z"/></svg> 구글로 로그인</a>`
            : `<button class="btn-login btn-google disabled" disabled><svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="#4285F4" d="M23 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.2a5.3 5.3 0 0 1-2.3 3.5v2.9h3.7c2.2-2 3.4-5 3.4-8.6Z"/><path fill="#34A853" d="M12 23.5c3.1 0 5.7-1 7.6-2.8l-3.7-2.9c-1 .7-2.3 1.1-3.9 1.1-3 0-5.5-2-6.4-4.7H1.8v3C3.7 20.9 7.6 23.5 12 23.5Z"/><path fill="#FBBC05" d="M5.6 14.2a6.9 6.9 0 0 1 0-4.4v-3H1.8a11.5 11.5 0 0 0 0 10.4l3.8-3Z"/><path fill="#EA4335" d="M12 4.8c1.7 0 3.2.6 4.4 1.7l3.3-3.3C17.7 1.3 15.1.2 12 .2 7.6.2 3.7 2.8 1.8 6.8l3.8 3C6.5 7 9 4.8 12 4.8Z"/></svg> 구글 (설정 필요)</button>`;
        const warn = !status.google
            ? '<p style="color:#ffcc00; font-size:12px; margin-top:10px;">아직 OAuth 키가 설정되지 않았어요. (OAUTH_SETUP.md 참고)</p>' : '';
        box.innerHTML = `<p style="color:var(--text-2); margin:6px 0;">로그인하면 글을 남길 수 있어요.</p>
            <div class="login-row">${g}</div>
            <p class="muted" style="margin:var(--s3) 0 0;">구글 계정의 이름이 글과 리더보드에 공개됩니다. <a href="#privacy" style="color:inherit;">저장하는 정보 보기</a></p>${warn}`;
    }
}

// 개인정보 안내의 문의 주소 (서버의 CONTACT_EMAIL)
async function loadContact() {
    const el = document.getElementById('contact-line');
    try {
        const c = (await (await fetch('/api/auth_status')).json()).contact || '';
        el.innerHTML = /^[^\s@"'<>]+@[^\s@"'<>]+$/.test(c) ? `<a href="mailto:${esc(c)}">${esc(c)}</a>`
            : '문의 주소를 준비하고 있습니다.';
    } catch (e) { el.textContent = '문의 주소를 불러오지 못했습니다.'; }
}

// 작성자 이름 → 아바타 색 (팀 컬러 팔레트에서 이름 해시로 고정 선택)
const AVATAR_COLORS = ['#e10600', '#3671c6', '#ff8000', '#229971', '#6692ff', '#b6babd', '#52e252', '#ff87bc', '#a55ecf', '#00a0dd'];
function avatarColor(name) {
    let h = 0;
    for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    return AVATAR_COLORS[h % AVATAR_COLORS.length];
}

const POST_PAGE_SIZE = 20;
let postItems = [];
let postHasMore = false;
let postTotal = 0;
let postSort = 'latest';
let postQuery = '';
let postSearchTimer = null;
const postComments = {};
const openComments = new Set();

function setPostSort(mode) {
    const next = mode === 'popular' ? 'popular' : 'latest';
    if (next === postSort) return;
    postSort = next;
    const latestBtn = document.getElementById('sort-latest');
    const popBtn = document.getElementById('sort-popular');
    if (latestBtn) latestBtn.classList.toggle('active', postSort === 'latest');
    if (popBtn) popBtn.classList.toggle('active', postSort === 'popular');
    loadPosts(false);
}

function onPostSearchInput(val) {
    postQuery = (val || '').trim();
    clearTimeout(postSearchTimer);
    postSearchTimer = setTimeout(() => loadPosts(false), 250);
}

function renderPostList() {
    const el = document.getElementById('post-list');
    const moreWrap = document.getElementById('post-more-wrap');
    document.getElementById('post-count').textContent = postTotal ? `${postTotal}개` : '';
    if (!postItems.length) {
        const emptyMsg = postQuery
            ? `"${esc(postQuery)}" 검색 결과가 없습니다.`
            : '아직 글이 없어요. 첫 글을 남겨보세요!';
        el.innerHTML = `<p class="muted" style="padding:12px;">${emptyMsg}</p>`;
        if (moreWrap) moreWrap.hidden = true;
        return;
    }
    el.innerHTML = postItems.map(p => `
        <div class="post" data-post-id="${Number(p.id)}">
            <div class="post-avatar" style="background:${avatarColor(p.author)}">${esc((p.author || '?')[0])}</div>
            <div class="post-main">
                <div class="post-head">
                    <span class="post-author">${esc(p.author)}</span>
                    <span class="post-badge badge-${esc(p.provider)}">${esc(p.provider)}</span>
                    ${p.edited ? '<span class="post-edited">(수정됨)</span>' : ''}
                    <span class="post-date">${fmtPostDate(p.created_at)}</span>
                    ${p.can_delete ? `<span class="post-actions">
                        ${p.mine ? `<button class="btn-ghost" data-action="edit-post" data-id="${Number(p.id)}">수정</button>` : ''}
                        <button class="btn-ghost danger" data-action="delete-post" data-id="${Number(p.id)}" data-mine="${p.mine ? '1' : '0'}">${p.mine ? '삭제' : '관리자 삭제'}</button>
                    </span>` : ''}
                </div>
                <div class="post-body" id="post-body-${Number(p.id)}">${esc(p.content)}</div>
                <div class="post-foot">
                    <button type="button" class="post-react ${p.liked ? 'liked' : ''}" id="like-btn-${Number(p.id)}" data-action="toggle-like" data-id="${Number(p.id)}" aria-pressed="${Boolean(p.liked)}">${p.liked ? '♥' : '♡'} <span>${Number(p.likes || 0)}</span></button>
                    <button type="button" class="post-react" id="cmt-btn-${Number(p.id)}" data-action="toggle-comments" data-id="${Number(p.id)}">댓글 <span>${Number(p.comment_count || 0)}</span></button>
                </div>
                <div id="comments-${Number(p.id)}" class="comments-box" ${openComments.has(p.id) ? '' : 'hidden'}></div>
            </div>
        </div>`).join('');
    for (const pid of openComments) {
        if (postComments[pid]) renderComments(pid);
    }
    if (moreWrap) {
        moreWrap.hidden = !postHasMore;
        moreWrap.innerHTML = postHasMore
            ? `<button type="button" class="btn-more" data-action="load-more-posts">${postSort === 'popular' ? '글 더 보기' : '이전 글 더 보기'}</button>` : '';
    }
}

async function loadPosts(append = false) {
    const el = document.getElementById('post-list');
    try {
        const params = new URLSearchParams({ limit: String(POST_PAGE_SIZE), sort: postSort });
        if (postQuery) params.set('q', postQuery);
        if (append && postItems.length) {
            if (postSort === 'popular') params.set('offset', String(postItems.length));
            else params.set('before', String(postItems[postItems.length - 1].id));
        }
        const res = await fetch('/api/posts?' + params.toString());
        if (!res.ok) throw new Error('posts');
        const page = await res.json();
        postHasMore = res.headers.get('X-Has-More') === '1';
        postTotal = Number(res.headers.get('X-Total-Count')) || (append ? postItems.length + page.length : page.length);
        postItems = append ? postItems.concat(page) : page;
        renderPostList();
    } catch (e) {
        if (!append) el.innerHTML = '<p class="muted">게시글 로드 실패</p>';
        else toast('이전 글을 불러오지 못했습니다.', 'err');
    }
}

async function toggleLike(postId) {
    try {
        const res = await fetch(`/api/posts/${Number(postId)}/like`, { method: 'POST' });
        if (res.status === 401) { toast('로그인 후 좋아요를 누를 수 있어요.', 'err'); return; }
        if (res.status === 429) { toast('요청이 너무 빠릅니다. 잠시 후 다시 시도해 주세요.', 'err'); return; }
        if (!res.ok) { toast('좋아요 처리에 실패했습니다.', 'err'); return; }
        const data = await res.json();
        const item = postItems.find(x => x.id === postId);
        if (item) { item.liked = data.liked; item.likes = data.likes; }
        const btn = document.getElementById(`like-btn-${postId}`);
        if (btn) {
            btn.classList.toggle('liked', data.liked);
            btn.setAttribute('aria-pressed', String(Boolean(data.liked)));
            btn.innerHTML = `${data.liked ? '♥' : '♡'} <span>${Number(data.likes)}</span>`;
        }
    } catch (e) { toast('좋아요 처리 중 오류가 발생했습니다.', 'err'); }
}

function renderComments(postId) {
    const box = document.getElementById(`comments-${postId}`);
    if (!box) return;
    const list = postComments[postId] || [];
    const rows = list.length ? list.map(c => `
        <div class="comment-item">
            <div class="comment-head">
                <span class="comment-author">${esc(c.author)}</span>
                <span class="post-date">${fmtPostDate(c.created_at)}</span>
                ${c.can_delete ? `<button type="button" class="btn-ghost danger" data-action="delete-comment" data-post-id="${Number(postId)}" data-id="${Number(c.id)}" data-mine="${c.mine ? '1' : '0'}">${c.mine ? '삭제' : '관리자 삭제'}</button>` : ''}
            </div>
            <div class="comment-body">${esc(c.content)}</div>
        </div>`).join('') : '<p class="muted" style="margin:0;">아직 댓글이 없습니다.</p>';
    const form = currentMe.logged_in ? `
        <div class="comment-form">
            <input type="text" id="cmt-input-${Number(postId)}" maxlength="500" placeholder="댓글을 남겨보세요..." data-comment-input="${Number(postId)}">
            <button type="button" class="btn-post" style="padding:6px 14px;" data-action="submit-comment" data-id="${Number(postId)}">등록</button>
        </div>` : '<p class="muted" style="margin:var(--s2) 0 0;">로그인하면 댓글을 남길 수 있어요.</p>';
    box.innerHTML = rows + form;
}

async function toggleComments(postId) {
    const box = document.getElementById(`comments-${postId}`);
    if (!box) return;
    if (openComments.has(postId)) {
        openComments.delete(postId);
        box.hidden = true;
        return;
    }
    openComments.add(postId);
    box.hidden = false;
    box.innerHTML = '<p class="muted" style="margin:0;">댓글 불러오는 중...</p>';
    try {
        const res = await fetch(`/api/posts/${Number(postId)}/comments`);
        if (!res.ok) throw new Error('comments');
        postComments[postId] = await res.json();
        renderComments(postId);
    } catch (e) {
        box.innerHTML = '<p class="muted" style="margin:0;">댓글을 불러오지 못했습니다.</p>';
    }
}

async function submitComment(postId) {
    const input = document.getElementById(`cmt-input-${postId}`);
    const content = ((input && input.value) || '').trim();
    if (!content) return;
    try {
        const res = await fetch(`/api/posts/${Number(postId)}/comments`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ content })
        });
        if (res.status === 401) { toast('로그인이 필요합니다.', 'err'); return; }
        if (res.status === 429) {
            const sec = Number((await res.json()).retry_in) || 0;
            toast(`댓글을 너무 자주 남기고 있어요. ${sec}초 뒤에 다시 시도해 주세요.`, 'err');
            return;
        }
        if (!res.ok) { toast('댓글을 등록하지 못했습니다.', 'err'); return; }
        const data = await res.json();
        postComments[postId] = [...(postComments[postId] || []), data.comment];
        const item = postItems.find(x => x.id === postId);
        if (item) item.comment_count = (item.comment_count || 0) + 1;
        const btn = document.getElementById(`cmt-btn-${postId}`);
        if (btn) btn.innerHTML = `댓글 <span>${Number((item && item.comment_count) || postComments[postId].length)}</span>`;
        renderComments(postId);
        toast('댓글을 등록했습니다.', 'ok');
    } catch (e) { toast('댓글 등록 중 오류가 발생했습니다.', 'err'); }
}

async function deleteComment(postId, commentId, mine = true) {
    const ok = await askConfirm(mine ? '이 댓글을 삭제할까요?' : '다른 사람의 댓글입니다. 관리자 권한으로 삭제할까요?');
    if (!ok) return;
    try {
        const res = await fetch(`/api/comments/${Number(commentId)}`, { method: 'DELETE' });
        if (!res.ok) { toast(res.status === 401 ? '로그인이 필요합니다.' : '댓글을 삭제할 수 없습니다.', 'err'); return; }
        postComments[postId] = (postComments[postId] || []).filter(c => c.id !== commentId);
        const item = postItems.find(x => x.id === postId);
        if (item) item.comment_count = Math.max(0, (item.comment_count || 1) - 1);
        const btn = document.getElementById(`cmt-btn-${postId}`);
        if (btn) btn.innerHTML = `댓글 <span>${Number((item && item.comment_count) || 0)}</span>`;
        renderComments(postId);
        toast('댓글을 삭제했습니다.', 'ok');
    } catch (e) { toast('댓글 삭제 중 오류가 발생했습니다.', 'err'); }
}

function fmtPostDate(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return '';
    const sec = (Date.now() - d.getTime()) / 1000;
    if (sec < 60) return '방금 전';
    if (sec < 3600) return `${Math.floor(sec / 60)}분 전`;
    if (sec < 86400) return `${Math.floor(sec / 3600)}시간 전`;
    return d.toLocaleString('ko-KR', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}

async function submitPost() {
    const ta = document.getElementById('post-input');
    const content = (ta.value || '').trim();
    if (!content) return;
    const res = await fetch('/api/posts', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content })
    });
    // 등록되지 않았으면 쓴 글을 지우지 않는다 → 그대로 다시 누를 수 있게
    if (res.status === 401) { toast('로그인이 필요합니다.', 'err'); return; }
    if (res.status === 429) {
        const sec = Number((await res.json()).retry_in) || 0;
        toast(`글을 너무 자주 올리고 있어요. ${sec >= 60 ? Math.ceil(sec / 60) + '분' : sec + '초'} 뒤에 다시 등록해 주세요.`, 'err');
        return;
    }
    if (!res.ok) { toast('글을 등록하지 못했습니다. 잠시 후 다시 시도해 주세요.', 'err'); return; }
    ta.value = '';
    const cc = document.getElementById('char-count');
    if (cc) cc.textContent = '0 / 1000';
    toast('글을 등록했습니다.', 'ok');
    loadPosts();
}

async function deletePost(id, mine = true) {
    const ok = await askConfirm(mine ? '이 글을 삭제할까요?' : '다른 사람의 글입니다. 관리자 권한으로 삭제할까요? 되돌릴 수 없습니다.');
    if (!ok) return;
    const res = await fetch(`/api/posts/${id}`, { method: 'DELETE' });
    if (!res.ok) { toast(res.status === 401 ? '로그인이 필요합니다.' : '삭제할 수 없습니다.', 'err'); return; }
    openComments.delete(id);
    delete postComments[id];
    toast('글을 삭제했습니다.', 'ok');
    loadPosts();
}

function editPost(id) {
    const body = document.getElementById(`post-body-${id}`);
    if (!body || body.dataset.editing) return;
    body.dataset.editing = '1';
    const orig = body.textContent;
    body.innerHTML = `
        <div class="write-area" style="margin-top:4px;">
            <textarea maxlength="1000">${esc(orig)}</textarea>
            <div class="write-foot">
                <button class="btn-ghost" data-action="cancel-edit">취소</button>
                <button class="btn-post" style="padding:6px 16px;" data-action="save-edit" data-id="${id}">저장</button>
            </div>
        </div>`;
}

async function saveEdit(id, btn) {
    const ta = btn.closest('.write-area').querySelector('textarea');
    const content = (ta.value || '').trim();
    if (!content) return;
    const res = await fetch(`/api/posts/${id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content })
    });
    if (res.status === 429) { toast('요청이 너무 빠릅니다. 잠시 후 다시 시도해 주세요.', 'err'); return; }
    if (!res.ok) { toast('수정할 수 없습니다.', 'err'); return; }
    toast('글을 수정했습니다.', 'ok');
    loadPosts();
}

async function logout() {
    await fetch('/auth/logout', { method: 'POST' });
    currentMe = { logged_in: false };
    openComments.clear();
    renderAuth();
    loadPredictions();
    loadPosts();                            // 수정·삭제 버튼이 남아 있지 않게
    toast('로그아웃했습니다.', 'info');
}
