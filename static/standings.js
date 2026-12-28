// ===== 드라이버 상세 페이지 =====
// 주소는 #driver/<id> — 새로고침·뒤로가기·링크 공유가 되게 해시로 둔다.
// id 는 Jolpica driverId("antonelli", "max_verstappen"). onclick 에 넣기 전에 형식을 확인한다.
const DRV_ID = /^[a-z0-9_]{1,40}$/;
let drvCur = null;              // 지금 보고 있는 드라이버(/api/drivers/<id> 응답)
let drvYear = null;             // 선택한 시즌
let drvHistory = null;          // null=불러오는 중, 'fail', 또는 응답
let drvDefault = null;          // 주소에 연도가 없을 때 보여 줄 시즌
let drvToken = 0;               // 늦게 온 응답이 다른 드라이버 화면을 덮어쓰지 않게
const drvSeasons = {};          // "id_year" -> 시즌 성적

function drvClick(id) { return DRV_ID.test(id || '') ? `data-action="open-driver" data-driver="${id}"` : ''; }
function openDriver(id) { if (DRV_ID.test(id || '')) navigate('driver/' + id); }
// 이름 → 상세 화면 링크. html 은 이미 esc() 를 거친 것. id 를 모르면 링크 없이 글자만 낸다.
function drvLink(id, html) { return DRV_ID.test(id || '') ? `<a class="name-link" href="#driver/${id}">${html}</a>` : html; }
function teamLink(name, html = esc(ko.team(name))) {
    const id = teamIdOf(name);
    return id ? `<a class="name-link" href="#team/${id}">${html}</a>` : html;
}

const fmtPts = v => (v === null || v === undefined) ? '-' : String(v);
// 패스티스트 랩 기록은 2004년부터만 있다 → 그 전 시즌은 0 이 아니라 '기록 없음'
const FL_FROM = 2004;
const flCount = (year, n) => year >= FL_FROM ? n : '-';

// 시즌 이력은 연도마다 순위표를 따로 받아야 해서, 기록 제공처의 호출 제한에 걸리면 일부만 온다.
// 서버가 알려 준 시간(retry_in) 뒤에 화면이 알아서 다시 물어 나머지를 채운다.
// 제한이 오래 걸려 있으면(몇 분 이상) 기다리게 하지 않고 '다시 열어 달라'고만 알린다.
const HIST_TRIES = 8, HIST_WAIT_MAX = 150;
function histRetryDelay(h, tries) {
    if (!h || h === 'fail' || h.complete || tries >= HIST_TRIES) return 0;
    const wait = Math.max(h.retry_in || 0, 4) + 1;        // 제한이 아닌 실패(네트워크 등)도 잠깐 뒤 다시
    return wait <= HIST_WAIT_MAX ? wait * 1000 : 0;
}
// 받다 만 이력인가 (스스로 이어 받는 중이면 아니다) → 화면을 다시 열 때 새로 받는다
const histStale = h => h === 'fail' || !!(h && !h.complete && !h.retrying);
function histNote(h) {
    if (h.complete) return '';
    const text = h.retrying
        ? `나머지 ${h.missing.length}개 시즌을 이어서 받는 중입니다…`
        : `${h.missing.length}개 시즌은 기록 제공처의 호출 제한으로 아직 받지 못했습니다. 잠시 후 다시 열면 채워집니다.`;
    return `<p class="muted" style="margin:var(--s3) 0 0;">${text}</p>`;
}
const drvMsg = text => `<div class="card"><p class="muted">${text}</p></div>`;
// 실패 안내 + 다시 시도 (id 는 route() 의 정규식을 통과한 값만 들어온다)
const drvRetry = (id, text) => `<div class="card"><p class="muted" style="margin:0 0 var(--s3);">${text}</p>
    <button class="back-btn" style="margin:0;" data-action="route">다시 시도</button></div>`;

function drvPhotoForYear(d, year) {
    const photos = d && d.photos;
    if (photos && year && photos[String(year)]) return photos[String(year)];
    return (d && d.image_url) || '/static/images/default.svg';
}

function drvSeasonTeam(d, year) {
    if (!d || !year) return null;
    const s = drvSeasons[d.id + '_' + year];
    if (s && s.teams && s.teams.length) return s.teams[s.teams.length - 1];
    if (drvHistory && drvHistory !== 'fail' && drvHistory.seasons) {
        const h = drvHistory.seasons.find(x => x.year === year);
        if (h && h.teams && h.teams.length) return h.teams[h.teams.length - 1];
    }
    return null;
}

function drvHeroState(d, year) {
    const curYear = (SEASON && SEASON.year) || drvDefault;
    const isPast = Boolean(year && curYear && year !== curYear);
    const seasonTeam = drvSeasonTeam(d, year);
    const activeTeam = (isPast && seasonTeam) ? seasonTeam : (d.team || seasonTeam);
    const activeTeamId = (activeTeam && activeTeam === d.team && d.team_id) ? d.team_id : teamIdOf(activeTeam);
    const teamName = activeTeam ? esc(ko.team(activeTeam)) : '';
    let teamHtml = '';
    if (activeTeam) {
        const btn = TEAM_ID.test(activeTeamId || '') ? `<button class="link-btn" ${teamClick(activeTeamId)}>${teamName}</button>` : teamName;
        const suffix = (isPast || d.on_grid === false) && year
            ? ` · <span class="mini-tag">${Number(year)} 시즌</span>`
            : (d.number ? ` · #${Number(d.number)}` : '');
        teamHtml = `${teamBadge(activeTeam)}<span>${btn}${suffix}</span>`;
    } else if (d.on_grid === false) {
        teamHtml = '<span>현재 그리드에 없는 드라이버</span>';
    }
    return { team: activeTeam, teamHtml, photoUrl: drvPhotoForYear(d, year) };
}

function drvHeroHtml(d, year = null) {
    const name = ko.driver(d.name);
    const sub = [name !== d.name ? d.name : '', d.code || ''].filter(Boolean).join(' · ');
    const facts = [];
    if (d.nationality) facts.push(`<span><i>국적</i>${esc(ko.nationality(d.nationality))}</span>`);
    if (d.date_of_birth) {
        const b = new Date(d.date_of_birth + 'T00:00:00'), now = new Date();
        if (!isNaN(b)) {
            let age = now.getFullYear() - b.getFullYear();
            if (now < new Date(now.getFullYear(), b.getMonth(), b.getDate())) age--;
            facts.push(`<span><i>생년월일</i>${b.toLocaleDateString('ko-KR')} (${age}세)</span>`);
        }
    }
    if (d.car_model) facts.push(`<span><i>머신</i>${esc(d.car_model)}</span>`);
    const st = drvHeroState(d, year);
    return `<div class="card drv-hero" id="drv-hero" style="--team:${teamColor(st.team)}">
        <img class="drv-photo" src="${esc(st.photoUrl)}" alt=""
             data-fallback-src="/static/images/default.svg">
        <div class="drv-id">
            <div class="drv-team" id="drv-hero-team"${st.teamHtml ? '' : ' hidden'}>${st.teamHtml}</div>
            <div class="drv-name">${esc(name)}</div>
            ${sub ? `<div class="drv-en">${esc(sub)}</div>` : ''}
            ${facts.length ? `<div class="drv-facts">${facts.join('')}</div>` : ''}
            ${d.career_bio ? `<p class="drv-bio">${esc(d.career_bio)}</p>` : ''}
            ${DRV_ID.test(d.id || '') ? `<div class="drv-actions"><button type="button" class="btn-ghost" data-action="open-compare" data-driver="${esc(d.id)}">다른 드라이버와 비교</button></div>` : ''}
        </div>
    </div>`;
}

function updateDriverHero() {
    const d = drvCur;
    const hero = document.getElementById('drv-hero');
    if (!d || !hero) return;
    const st = drvHeroState(d, drvYear);
    hero.style.setProperty('--team', teamColor(st.team));
    const photo = hero.querySelector('.drv-photo');
    if (photo && photo.getAttribute('src') !== st.photoUrl) photo.setAttribute('src', st.photoUrl);
    const teamEl = document.getElementById('drv-hero-team');
    if (teamEl) {
        teamEl.innerHTML = st.teamHtml;
        teamEl.hidden = !st.teamHtml;
    }
}

// year: 주소의 연도. 없거나 뛰지 않은 해면 기본 시즌
async function showDriver(id, year) {
    showTab('tab-driver');
    if (drvCur && drvCur.id === id) {              // 이미 그려 둔 드라이버 → 시즌만 바꾼다
        setPage(ko.driver(drvCur.name));
        setDriverYear(drvCur.years.includes(year) ? year : drvDefault);
        if (histStale(drvHistory)) loadDriverHistory(id, drvToken);
        return restoreScroll();
    }

    const el = document.getElementById('driver-page');
    const token = ++drvToken;
    drvCur = null; drvHistory = null;
    // 통산 기록은 처음 열 때 몇 초 걸린다 → 순위표에서 이미 아는 정보로 머리 부분부터 그린다
    const known = allDrivers.find(x => x.id === id);
    setPage(known ? ko.driver(known.name) : '드라이버');
    el.innerHTML = (known ? drvHeroHtml(known) : '') + drvMsg('기록을 불러오는 중...');

    let d;
    try {
        const res = await fetch('/api/drivers/' + id);
        if (token !== drvToken) return;
        if (!res.ok) {
            el.innerHTML = res.status === 404 ? drvMsg('드라이버를 찾을 수 없습니다.')
                : drvRetry(id, res.status === 503
                    ? '기록 제공처의 호출 제한에 걸렸습니다. 잠시 후 다시 시도해 주세요.'
                    : '기록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.');
            return;
        }
        d = await res.json();
    } catch (e) {
        if (token === drvToken) el.innerHTML = drvRetry(id, '기록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.');
        return;
    }
    if (token !== drvToken) return;
    drvCur = d;
    const here = curPath().startsWith('driver/');   // 받는 사이에 다른 화면으로 갔으면 제목을 건드리지 않는다
    if (d.name && here) setPage(ko.driver(d.name));
    drvDefault = d.season ? d.season.year : (d.years[d.years.length - 1] || null);
    drvYear = d.years.includes(year) ? year : drvDefault;
    if (d.season) drvSeasons[id + '_' + d.season.year] = d.season;
    renderDriver();
    if (here) restoreScroll();
    if (drvYear && !drvSeasons[id + '_' + drvYear]) setDriverYear(drvYear);
    loadDriverHistory(id, token);
}

function renderDriver() {
    const d = drvCur, c = d.career;
    const tile = (value, label, cls = '') => `<div class="stat ${cls}"><b>${value}</b><span>${label}</span></div>`;
    document.getElementById('driver-page').innerHTML = drvHeroHtml(d, drvYear) + `
        <div class="stat-grid">
            <div class="stat gold"><b id="drv-titles">…</b><span>월드 챔피언</span></div>
            ${tile(c.races, '그랑프리 출전')}${tile(c.wins, '우승')}${tile(c.podiums, '포디움')}${tile(c.poles, '폴 포지션')}
        </div>
        <div class="card" id="drv-season-card">
            <h2 id="drv-season-title">시즌 기록</h2>
            <div class="chip-scroll" id="drv-years"></div>
            <div id="drv-season"></div>
        </div>
        <div class="card">
            <h2>시즌별 기록</h2>
            <div id="drv-history"><p class="muted">불러오는 중...</p></div>
        </div>`;
    renderDriverSeason();
    renderDriverHistory();
}

// 리타이어 등 숫자가 아닌 결과 표기 (Jolpica positionText)
const POS_TEXT = { R: '리타이어', D: '실격', E: '제외', W: '기권', F: '예선 탈락', N: '미분류' };
function posBadge(pos) {
    if (pos === undefined || pos === null || pos === '') return '<span class="pos-badge out">-</span>';
    const n = Number(pos);
    if (!Number.isInteger(n)) return `<span class="pos-badge out">${esc(POS_TEXT[pos] || String(pos))}</span>`;
    return `<span class="pos-badge ${n <= 3 ? 'p' + n : ''}">${n}</span>`;
}

// 표 안의 그랑프리 이름. 좁은 화면에서는 '그랑프리' 를 떼고 나라·도시 이름만 보여 준다
function gpCell(name) { const full = ko.gp(name), m = full.match(/^(.+) 그랑프리$/); return m ? `${esc(m[1])}<span class="m-hide"> 그랑프리</span>` : esc(full); }

function renderDriverSeason() {
    const d = drvCur;
    if (!d) return;
    const years = [...d.years].reverse();                 // 최신 시즌부터
    document.getElementById('drv-years').innerHTML = years.map(y =>
        `<button class="year-chip ${y === drvYear ? 'active' : ''}" data-action="pick-driver-year" data-year="${y}">${y}</button>`).join('');
    document.getElementById('drv-season-title').textContent = drvYear ? `${drvYear} 시즌` : '시즌 기록';
    const el = document.getElementById('drv-season');
    const s = drvSeasons[d.id + '_' + drvYear];
    if (!drvYear) { el.innerHTML = '<p class="muted">레이스 출전 기록이 없습니다.</p>'; return; }
    if (s === undefined) { el.innerHTML = '<p class="muted">불러오는 중...</p>'; return; }
    if (s === null) { el.innerHTML = '<p class="muted">이 시즌 기록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.</p>'; return; }

    // 출전 시즌 목록에는 프랙티스만 뛴 해도 들어 있다 → 0 으로 가득한 표 대신 한 줄로 알린다
    if (!s.rounds.length) { el.innerHTML = '<p class="muted">이 시즌에는 예선·레이스 출전 기록이 없습니다. (프랙티스만 참가한 시즌)</p>'; return; }

    const st = s.stats;
    const tile = (value, label) => `<div class="stat"><b>${value}</b><span>${label}</span></div>`;
    const linkable = RES_YEARS.includes(s.year);          // 결과 탭이 다루는 시즌이면 줄을 눌러 그 그랑프리로
    const rows = s.rounds.map(r => {
        const sprint = r.sprint_pos !== undefined
            ? `${posBadge(r.sprint_pos)}${r.sprint_points ? ` <span class="drv-num">+${fmtPts(r.sprint_points)}</span>` : ''}`
            : '<span class="pos-badge out">-</span>';
        return `<tr ${linkable ? `data-action="open-gp-home" data-year="${s.year}" data-round="${Number(r.round)}"` : 'class="no-link"'}>
            <td class="drv-num m-hide">R${Number(r.round)}</td>
            <td class="team-gp" style="font-weight:600;">${gpCell(r.name)}</td>
            <td class="m-hide">${r.quali_pos || '-'}</td>
            <td class="m-hide">${r.grid ? r.grid : (r.pos !== undefined ? '피트' : '-')}</td>
            <td>${posBadge(r.pos)}${r.fastest_lap ? '<span class="fl-tag" title="패스티스트 랩">FL</span>' : ''}</td>
            <td>${sprint}</td>
            <td class="points">${r.pos !== undefined ? fmtPts(r.points) : '-'}</td>
        </tr>`;
    }).join('');
    el.innerHTML = `
        <div class="stat-grid small">
            ${tile(s.position ? s.position + '<small>위</small>' : '-', '챔피언십 순위')}
            ${tile(fmtPts(s.points ?? (st.race_points + st.sprint_points)), '포인트')}
            ${tile(st.wins, '우승')}${tile(st.podiums, '포디움')}${tile(st.poles, '폴 포지션')}
            ${tile(flCount(s.year, st.fastest_laps), '패스티스트 랩')}${tile(st.top10, '톱10')}${tile(st.dnf, '미완주')}
        </div>
        <p class="muted" style="margin:0 0 var(--s3);">${s.teams.length ? s.teams.map(t => teamLink(t)).join(' → ') + ' · ' : ''}${st.races}경기 출전${st.sprints ? ` · 스프린트 ${st.sprints}회(${fmtPts(st.sprint_points)}점)` : ''}</p>
        <div class="table-scroll"><table class="res-table">
            <thead><tr><th class="m-hide">R</th><th>그랑프리</th><th class="m-hide">퀄리파잉</th><th class="m-hide">그리드</th><th>결과</th><th>스프린트</th><th>포인트</th></tr></thead>
            <tbody>${rows}</tbody></table></div>`;
}

// 시즌 칩: 주소에 연도를 남긴다 → 경기 결과에 갔다 돌아와도 보던 시즌 그대로
function pickDriverYear(year) { if (drvCur) navigate(`driver/${drvCur.id}/${Number(year)}`, { replace: true }); }

async function setDriverYear(year) {
    const d = drvCur;
    if (!d) return;
    drvYear = year;
    const key = d.id + '_' + year, token = drvToken;
    updateDriverHero();
    renderDriverSeason();
    renderDriverHistory();                                // 고른 시즌 줄 표시
    if (drvSeasons[key]) return;
    try {
        const res = await fetch(`/api/drivers/${d.id}/seasons/${year}`);
        drvSeasons[key] = res.ok ? await res.json() : null;
    } catch (e) { drvSeasons[key] = null; }
    if (token === drvToken && drvYear === year) {
        updateDriverHero();
        renderDriverSeason();
    }
    if (drvSeasons[key] === null) delete drvSeasons[key];  // 실패는 기억하지 않는다 → 다시 누르면 재시도
}

async function loadDriverHistory(id, token, tries = 0) {
    let h = 'fail';
    try {
        const res = await fetch(`/api/drivers/${id}/history`);
        if (res.ok) h = await res.json();
    } catch (e) { /* 아래에서 실패로 표시 */ }
    if (token !== drvToken) return;
    if (h === 'fail' && tries) return;                    // 이어 받다 실패 → 받아 둔 화면을 그대로 둔다
    const delay = histRetryDelay(h, tries);
    if (delay) {
        h.retrying = true;
        setTimeout(() => { if (token === drvToken) loadDriverHistory(id, token, tries + 1); }, delay);
    }
    drvHistory = h;
    updateDriverHero();
    renderDriverHistory();
    if (curPath().startsWith('driver/')) restoreScroll();
}

function renderDriverHistory() {
    const el = document.getElementById('drv-history'), titles = document.getElementById('drv-titles');
    const h = drvHistory;
    if (!el || h === null) return;
    if (h === 'fail') {
        titles.textContent = '-';
        el.innerHTML = '<p class="muted">시즌별 기록을 불러오지 못했습니다. 잠시 후 다시 열어 주세요.</p>';
        return;
    }
    // 일부 시즌을 못 받았으면 우승 횟수가 더 있을 수 있다 → '+' 를 붙인다
    titles.textContent = h.complete ? h.titles : (h.titles ? h.titles + '+' : '-');
    const note = histNote(h);
    if (!h.seasons.length) { el.innerHTML = '<p class="muted">챔피언십 순위 기록이 없습니다.</p>' + note; return; }
    el.innerHTML = `<div class="table-scroll"><table class="res-table">
        <thead><tr><th>시즌</th><th>팀</th><th>순위</th><th>우승</th><th>포인트</th></tr></thead>
        <tbody>${h.seasons.map(s => `
            <tr class="${s.year === drvYear ? 'picked' : ''}" data-action="pick-driver-year" data-year="${s.year}" data-scroll="drv-season-card">
                <td style="font-weight:700;">${s.year}${s.final ? '' : '<span class="mini-tag">진행 중</span>'}</td>
                <td>${s.teams.map(t => teamLink(t)).join(' · ')}</td>
                <td>${posBadge(s.position)}${s.final && s.position === 1 ? '<span class="mini-tag gold">챔피언</span>' : ''}</td>
                <td>${s.wins}</td>
                <td class="points">${fmtPts(s.points)}</td>
            </tr>`).join('')}</tbody></table></div>` + note;
}

// ===== 팀 상세 페이지 =====
// 주소는 #team/<id>. id 는 Jolpica constructorId("ferrari", "red_bull").
// 짜임은 드라이버 상세와 같다: 본문(통산·기본 시즌) → 시즌별 이력은 따로 받아 채운다.
const TEAM_ID = DRV_ID;
let teamCur = null;             // 지금 보고 있는 팀(/api/teams/<id> 응답)
let teamYear = null;            // 선택한 시즌
let teamDefault = null;         // 주소에 연도가 없을 때 보여 줄 시즌
let teamHistory = null;         // null=불러오는 중, 'fail', 또는 응답
let teamToken = 0;              // 늦게 온 응답이 다른 팀 화면을 덮어쓰지 않게
const teamSeasons = {};         // "id_year" -> 시즌 성적

function teamClick(id) { return TEAM_ID.test(id || '') ? `data-action="open-team" data-team="${id}"` : ''; }
function openTeam(id) { if (TEAM_ID.test(id || '')) navigate('team/' + id); }
// 팀 이름만 아는 곳(순위·결과·지난 시즌 기록)에서 팀 id 를 찾는다. 모르면 빈 문자열.
// 기록 제공처(Jolpica)의 id 는 대개 이름을 소문자로 바꾸고 빈칸을 _ 로 바꾼 것이다. 거기서 벗어나는
// 것과, 프랙티스 결과(OpenF1)가 다르게 부르는 이름만 적어 둔다.
const TEAM_ID_EXCEPT = {
    'Alfa Romeo': 'alfa', 'Alpine F1 Team': 'alpine', 'Aston Butterworth': 'butterworth',
    'Cadillac F1 Team': 'cadillac', 'Euro Brun': 'eurobrun', 'Haas F1 Team': 'haas', 'Embassy Hill': 'hill',
    'Talbot-Lago': 'lago', 'Leyton House': 'leyton', 'Lotus': 'lotus_racing', 'Manor Marussia': 'manor',
    'Andrea Moda': 'moda', 'RB F1 Team': 'rb', 'De Tomaso': 'tomaso', 'Christensen': 'vhristensen',
    'Red Bull Racing': 'red_bull', 'Racing Bulls': 'rb', 'RB': 'rb', 'Kick Sauber': 'sauber',
    'Alpine': 'alpine', 'Haas': 'haas', 'Cadillac': 'cadillac',
};
function teamIdOf(name) {
    if (!name) return '';
    const id = (allTeams.find(t => t.team === name) || {}).id || TEAM_ID_EXCEPT[name]
        || name.toLowerCase().replace(/ /g, '_');
    return TEAM_ID.test(id) ? id : '';
}

const teamRetry = (id, text) => `<div class="card"><p class="muted" style="margin:0 0 var(--s3);">${text}</p>
    <button class="back-btn" style="margin:0;" data-action="route">다시 시도</button></div>`;

// t: /api/teams 응답, 또는 순위표의 한 줄({id, team, rank, points}) — 아는 만큼만 그린다
function teamHeroHtml(t) {
    const en = t.name || t.team || '';
    const name = ko.team(en);
    const st = t.standing || (t.rank ? { rank: t.rank, points: t.points } : null);
    const line = st ? `컨스트럭터 ${st.rank}위 · ${st.points} pts`
        : (t.on_grid === false ? '현재 그리드에 없는 팀' : '');
    const facts = [];
    if (t.nationality) facts.push(`<span><i>국적</i>${esc(ko.nationality(t.nationality))}</span>`);
    if (t.years && t.years.length) {
        const first = t.years[0], last = t.years[t.years.length - 1];
        facts.push(`<span><i>참가</i>${first === last ? first : `${first}–${t.on_grid ? '현재' : last}`} (${t.years.length}시즌)</span>`);
    }
    const drivers = (t.drivers || []).map(d => `
        <button class="team-drv" ${drvClick(d.id)}>
            <img src="${esc(d.image_url || '/static/images/default.svg')}" alt=""
                 data-fallback-src="/static/images/default.svg">
            <span><b>${esc(ko.driver(d.name))}</b><small>#${Number(d.number)} · ${Number(d.points)} pts</small></span>
        </button>`).join('');
    return `<div class="card drv-hero">
        ${teamBadge(en, 'lg', t.logo)}
        <div class="drv-id">
            ${line ? `<div class="drv-team">${line}</div>` : ''}
            <div class="drv-name">${esc(name)}</div>
            ${name !== en ? `<div class="drv-en">${esc(en)}</div>` : ''}
            ${facts.length ? `<div class="drv-facts">${facts.join('')}</div>` : ''}
            ${drivers ? `<div class="team-drivers">${drivers}</div>` : ''}
        </div>
    </div>`;
}

async function showTeam(id, year) {
    showTab('tab-team');
    if (teamCur && teamCur.id === id) {            // 이미 그려 둔 팀 → 시즌만 바꾼다
        setPage(ko.team(teamCur.name));
        setTeamYear(teamCur.years.includes(year) ? year : teamDefault);
        if (histStale(teamHistory)) loadTeamHistory(id, teamToken);
        return restoreScroll();
    }

    const el = document.getElementById('team-page');
    const token = ++teamToken;
    teamCur = null; teamHistory = null;
    // 통산 기록은 처음 열 때 몇 초 걸린다 → 순위표에서 이미 아는 정보로 머리 부분부터 그린다
    const known = allTeams.find(x => x.id === id);
    setPage(known ? ko.team(known.team) : '팀');
    el.innerHTML = (known ? teamHeroHtml(known) : '') + drvMsg('기록을 불러오는 중...');

    const failText = '기록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.';
    let t;
    try {
        const res = await fetch('/api/teams/' + id);
        if (token !== teamToken) return;
        if (!res.ok) {
            el.innerHTML = res.status === 404 ? drvMsg('팀을 찾을 수 없습니다.')
                : teamRetry(id, res.status === 503
                    ? '기록 제공처의 호출 제한에 걸렸습니다. 잠시 후 다시 시도해 주세요.' : failText);
            return;
        }
        t = await res.json();
    } catch (e) {
        if (token === teamToken) el.innerHTML = teamRetry(id, failText);
        return;
    }
    if (token !== teamToken) return;
    teamCur = t;
    const here = curPath().startsWith('team/');     // 받는 사이에 다른 화면으로 갔으면 제목을 건드리지 않는다
    if (t.name && here) setPage(ko.team(t.name));
    teamDefault = t.season ? t.season.year : (t.years[t.years.length - 1] || null);
    teamYear = t.years.includes(year) ? year : teamDefault;
    if (t.season) teamSeasons[id + '_' + t.season.year] = t.season;
    renderTeam();
    if (here) restoreScroll();
    if (teamYear && !teamSeasons[id + '_' + teamYear]) setTeamYear(teamYear);
    loadTeamHistory(id, token);
}

function renderTeam() {
    const t = teamCur, c = t.career;
    const tile = (value, label) => `<div class="stat"><b>${value}</b><span>${label}</span></div>`;
    document.getElementById('team-page').innerHTML = teamHeroHtml(t) + `
        <div class="stat-grid">
            <div class="stat gold"><b id="team-titles">…</b><span>컨스트럭터 챔피언</span></div>
            ${tile(c.races, '그랑프리 출전')}${tile(c.wins, '우승')}${tile(c.podiums, '포디움')}${tile(c.poles, '폴 포지션')}
        </div>
        <div class="card" id="team-season-card">
            <h2 id="team-season-title">시즌 기록</h2>
            <div class="chip-scroll" id="team-years"></div>
            <div id="team-season"></div>
        </div>
        <div class="card">
            <h2>시즌별 기록</h2>
            <div id="team-history"><p class="muted">불러오는 중...</p></div>
        </div>`;
    renderTeamSeason();
    renderTeamHistory();
}

function renderTeamSeason() {
    const t = teamCur;
    if (!t) return;
    const years = [...t.years].reverse();                 // 최신 시즌부터
    document.getElementById('team-years').innerHTML = years.map(y =>
        `<button class="year-chip ${y === teamYear ? 'active' : ''}" data-action="pick-team-year" data-year="${y}">${y}</button>`).join('');
    document.getElementById('team-season-title').textContent = teamYear ? `${teamYear} 시즌` : '시즌 기록';
    const el = document.getElementById('team-season');
    const s = teamSeasons[t.id + '_' + teamYear];
    if (!teamYear) { el.innerHTML = '<p class="muted">레이스 출전 기록이 없습니다.</p>'; return; }
    if (s === undefined) { el.innerHTML = '<p class="muted">불러오는 중...</p>'; return; }
    if (s === null) { el.innerHTML = '<p class="muted">이 시즌 기록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.</p>'; return; }
    if (!s.rounds.length) { el.innerHTML = '<p class="muted">이 시즌에는 레이스 출전 기록이 없습니다.</p>'; return; }

    const st = s.stats;
    const tile = (value, label) => `<div class="stat"><b>${value}</b><span>${label}</span></div>`;
    // 좁은 화면에서는 성만 (한글 이름도 영문 이름도 마지막 낱말이 성이다)
    const who = c => { const full = ko.driver(c.name); return `<span class="m-hide">${esc(full)}</span><span class="only-m">${esc(full.split(' ').pop())}</span>`; };
    const car = c => `<span class="team-car">${posBadge(c.pos)}<span>${drvLink(c.id, who(c))}</span>${c.fastest_lap ? '<span class="fl-tag" style="margin-left:0;" title="패스티스트 랩">FL</span>' : ''}</span>`;
    const drivers = s.drivers.map(d => `
        <tr ${drvClick(d.id) || 'class="no-link"'}>
            <td style="font-weight:700;">${drvLink(d.id, esc(ko.driver(d.name)))}</td>
            <td>${d.races}</td><td>${d.wins}</td><td>${d.podiums}</td>
            <td class="m-hide">${posBadge(d.best_finish)}</td>
            <td class="points">${fmtPts(d.points)}</td>
        </tr>`).join('');
    const linkable = RES_YEARS.includes(s.year);          // 결과 탭이 다루는 시즌이면 줄을 눌러 그 그랑프리로
    const rows = s.rounds.map(r => `
        <tr ${linkable ? `data-action="open-gp-home" data-year="${s.year}" data-round="${Number(r.round)}"` : 'class="no-link"'}>
            <td class="drv-num m-hide">R${Number(r.round)}</td>
            <td class="team-gp" style="font-weight:600;">${gpCell(r.name)}</td>
            <td><div class="team-cars">${r.cars.length ? r.cars.map(car).join('') : '<span class="pos-badge out">-</span>'}</div></td>
            <td class="m-hide">${r.sprint.length
                ? r.sprint.map(c => `<span title="${esc(ko.driver(c.name))}">${posBadge(c.pos)}</span>`).join(' ')
                : '<span class="pos-badge out">-</span>'}</td>
            <td class="points">${fmtPts(r.points)}</td>
        </tr>`).join('');
    // 1958년 전에는 컨스트럭터 챔피언십이 없었다 → 순위 타일 대신 그 사실을 알린다
    const noTitle = s.position === null && s.points === null;
    const h2hBlock = teamH2hHtml(s.h2h);
    el.innerHTML = `
        <div class="stat-grid small">
            ${tile(s.position ? s.position + '<small>위</small>' : '-', '챔피언십 순위')}
            ${tile(fmtPts(s.points ?? (st.race_points + st.sprint_points)), '포인트')}
            ${tile(st.wins, '우승')}${tile(st.podiums, '포디움')}${tile(st.one_twos, '원투 피니시')}
            ${tile(st.poles, '폴 포지션')}${tile(flCount(s.year, st.fastest_laps), '패스티스트 랩')}${tile(st.dnf, '미완주')}
        </div>
        <p class="muted" style="margin:0 0 var(--s3);">${st.races}경기 출전${st.sprints ? ` · 스프린트 ${st.sprints}회(${fmtPts(st.sprint_points)}점)` : ''}${noTitle && s.year < 1958 ? ' · 컨스트럭터 챔피언십은 1958년에 시작됐습니다' : ''}</p>
        ${h2hBlock}
        <div class="table-scroll" style="margin-bottom:var(--s5);"><table class="res-table">
            <thead><tr><th>드라이버</th><th>출전</th><th>우승</th><th>포디움</th><th class="m-hide">최고 순위</th><th>포인트</th></tr></thead>
            <tbody>${drivers}</tbody></table></div>
        <div class="table-scroll"><table class="res-table">
            <thead><tr><th class="m-hide">R</th><th>그랑프리</th><th>결과</th><th class="m-hide">스프린트</th><th>포인트</th></tr></thead>
            <tbody>${rows}</tbody></table></div>`;
}

function teamH2hHtml(h2h) {
    if (!h2h || !h2h.drivers || h2h.drivers.length < 2) return '';
    const [a, b] = h2h.drivers;
    const barRow = (label, va, vb, fmtA = va, fmtB = vb, lowerBetter = false) => {
        const na = Number(va), nb = Number(vb);
        const hasNum = va !== null && vb !== null && !Number.isNaN(na) && !Number.isNaN(nb);
        const leadA = hasNum && (lowerBetter ? na < nb : na > nb);
        const leadB = hasNum && (lowerBetter ? nb < na : nb > na);
        let pctA = 50, pctB = 50;
        if (hasNum && na + nb > 0) {
            pctA = lowerBetter ? (nb / (na + nb)) * 100 : (na / (na + nb)) * 100;
            pctB = 100 - pctA;
        }
        return `<div class="h2h-row">
            <span class="h2h-val ${leadA ? 'lead' : ''}">${esc(String(fmtA))}</span>
            <div class="h2h-mid">
                <span class="h2h-label">${label}</span>
                <div class="h2h-bar"><div class="h2h-fill-a" style="width:${pctA.toFixed(1)}%"></div><div class="h2h-fill-b" style="width:${pctB.toFixed(1)}%"></div></div>
            </div>
            <span class="h2h-val right ${leadB ? 'lead' : ''}">${esc(String(fmtB))}</span>
        </div>`;
    };
    const avgRow = (a.avg_finish != null && b.avg_finish != null)
        ? barRow('평균 완주 순위', a.avg_finish, b.avg_finish, 'P' + a.avg_finish, 'P' + b.avg_finish, true) : '';
    return `<div class="h2h-box">
        <div class="h2h-head"><h3>팀 동료 맞대결 (H2H)</h3><span class="muted">함께 출전한 ${Number(h2h.shared_races)}경기 기준</span></div>
        <div class="h2h-names">
            <span>${drvLink(a.id, esc(ko.driver(a.name)))}</span>
            <span>${drvLink(b.id, esc(ko.driver(b.name)))}</span>
        </div>
        ${barRow('레이스', h2h.race[0], h2h.race[1])}
        ${barRow('출발 그리드', h2h.grid[0], h2h.grid[1])}
        ${barRow('시즌 포인트', a.points, b.points, fmtPts(a.points), fmtPts(b.points))}
        ${avgRow}
    </div>`;
}

function pickTeamYear(year) { if (teamCur) navigate(`team/${teamCur.id}/${Number(year)}`, { replace: true }); }

async function setTeamYear(year) {
    const t = teamCur;
    if (!t) return;
    teamYear = year;
    const key = t.id + '_' + year, token = teamToken;
    renderTeamSeason();
    renderTeamHistory();                                  // 고른 시즌 줄 표시
    if (teamSeasons[key]) return;
    try {
        const res = await fetch(`/api/teams/${t.id}/seasons/${year}`);
        teamSeasons[key] = res.ok ? await res.json() : null;
    } catch (e) { teamSeasons[key] = null; }
    if (token === teamToken && teamYear === year) renderTeamSeason();
    if (teamSeasons[key] === null) delete teamSeasons[key];   // 실패는 기억하지 않는다 → 다시 누르면 재시도
}

async function loadTeamHistory(id, token, tries = 0) {
    let h = 'fail';
    try {
        const res = await fetch(`/api/teams/${id}/history`);
        if (res.ok) h = await res.json();
    } catch (e) { /* 아래에서 실패로 표시 */ }
    if (token !== teamToken) return;
    if (h === 'fail' && tries) return;                    // 이어 받다 실패 → 받아 둔 화면을 그대로 둔다
    const delay = histRetryDelay(h, tries);
    if (delay) {
        h.retrying = true;
        setTimeout(() => { if (token === teamToken) loadTeamHistory(id, token, tries + 1); }, delay);
    }
    teamHistory = h;
    renderTeamHistory();
    if (curPath().startsWith('team/')) restoreScroll();
}

function renderTeamHistory() {
    const el = document.getElementById('team-history'), titles = document.getElementById('team-titles');
    const h = teamHistory;
    if (!el || h === null) return;
    if (h === 'fail') {
        titles.textContent = '-';
        el.innerHTML = '<p class="muted">시즌별 기록을 불러오지 못했습니다. 잠시 후 다시 열어 주세요.</p>';
        return;
    }
    // 일부 시즌을 못 받았으면 우승 횟수가 더 있을 수 있다 → '+' 를 붙인다
    titles.textContent = h.complete ? h.titles : (h.titles ? h.titles + '+' : '-');
    let note = histNote(h);
    const early = teamCur ? teamCur.years.filter(y => y < h.first_title_year).length : 0;
    if (early) note += `<p class="muted" style="margin:var(--s3) 0 0;">컨스트럭터 챔피언십은 ${h.first_title_year}년에 시작돼, 그 전 ${early}개 시즌은 순위가 없습니다.</p>`;
    if (!h.seasons.length) { el.innerHTML = '<p class="muted">챔피언십 순위 기록이 없습니다.</p>' + note; return; }
    el.innerHTML = `<div class="table-scroll"><table class="res-table">
        <thead><tr><th>시즌</th><th>순위</th><th>우승</th><th>포인트</th></tr></thead>
        <tbody>${h.seasons.map(s => `
            <tr class="${s.year === teamYear ? 'picked' : ''}" data-action="pick-team-year" data-year="${s.year}" data-scroll="team-season-card">
                <td style="font-weight:700;">${s.year}${s.final ? '' : '<span class="mini-tag">진행 중</span>'}</td>
                <td>${posBadge(s.position)}${s.final && s.position === 1 ? '<span class="mini-tag gold">챔피언</span>' : ''}</td>
                <td>${s.wins}</td>
                <td class="points">${fmtPts(s.points)}</td>
            </tr>`).join('')}</tbody></table></div>` + note;
}

let allDrivers = [];
let allTeams = [];

// 홈: 챔피언십 순위 상위 5 (드라이버/컨스트럭터 전환)
const HOME_STAND = 5;
let homeStandMode = 'drivers';

function setHomeStand(mode) {
    homeStandMode = mode;
    document.getElementById('home-stand-d').classList.toggle('active', mode === 'drivers');
    document.getElementById('home-stand-c').classList.toggle('active', mode === 'constructors');
    renderHomeStandings();
}

function renderHomeStandings() {
    const el = document.getElementById('home-standings');
    const isD = homeStandMode === 'drivers';
    document.getElementById('home-stand-more').onclick = () => goTab(isD ? 'tab-drivers' : 'tab-constructors');
    const rows = (isD ? allDrivers : allTeams).slice(0, HOME_STAND);
    if (!rows.length) { el.innerHTML = '<p class="muted">순위를 불러오지 못했습니다.</p>'; return; }
    el.innerHTML = rows.map(r => `
        <div class="home-stand-row ${r.id ? 'clickable' : ''}" style="--team:${teamColor(r.team)}" ${isD ? drvClick(r.id) : teamClick(r.id)}>
            <span class="rank-badge">${r.rank}</span>
            ${isD ? faceImg(r.image_url, 'avatar home-stand-mark') : `<span class="home-stand-mark">${teamBadge(r.team, '', r.logo)}</span>`}
            <div class="home-stand-name">${isD
                ? `${drvLink(r.id, esc(ko.driver(r.name)))}<small>${teamLink(r.team)}</small>`
                : teamLink(r.team)}</div>
            <span class="points">${r.points}<small>pts</small></span>
        </div>`).join('');
}

/* 팀 컬러 — 타이밍 보드는 OpenF1이 색을 주지만 순위·라인업은 팀 '이름'만 온다.
   이름으로 색을 찾아 카드 띠와 표의 팀 컬러 바에 쓴다.
   'red bull' 을 'rb' 보다 먼저 두어야 레드불이 RB로 잡히지 않는다. */
const TEAM_COLORS = [
    ['mercedes', '#00D7B6'], ['ferrari', '#E8002D'], ['mclaren', '#FF8000'],
    ['red bull', '#3671C6'], ['racing bulls', '#6692FF'], ['williams', '#64C4FF'],
    ['aston', '#229971'], ['alpine', '#FF87BC'], ['haas', '#E6E6E6'],
    ['audi', '#00E701'], ['sauber', '#00E701'], ['cadillac', '#C9A227'],
    ['rb', '#6692FF'],
];
function teamColor(name) {
    const s = (name || '').toLowerCase();
    for (const [key, color] of TEAM_COLORS) if (s.includes(key)) return color;
    return '#5a5a66';
}

// 팀 표식: 로고 파일이 있으면 로고(순위 API 가 주소를 준다), 없으면 팀 컬러 사각형. 큰 자리만 약자 타일.
const TEAM_CODES = [
    ['red bull', 'RBR'], ['racing bulls', 'RB'], ['alphatauri', 'AT'], ['toro rosso', 'STR'],
    ['alfa romeo', 'ALF'], ['sauber', 'SAU'], ['mercedes', 'MER'], ['ferrari', 'FER'], ['mclaren', 'MCL'],
    ['williams', 'WIL'], ['aston', 'AMR'], ['alpine', 'ALP'], ['haas', 'HAA'], ['audi', 'AUD'],
    ['cadillac', 'CAD'], ['renault', 'REN'], ['racing point', 'RPM'], ['force india', 'SFI'],
    ['lotus', 'LOT'], ['rb', 'RB'],
];
function teamCode(name) {
    const s = (name || '').toLowerCase();
    for (const [key, code] of TEAM_CODES) if (s.includes(key)) return code;
    return (name || '').replace(/[^A-Za-z]/g, '').slice(0, 3).toUpperCase() || '–';
}
// 바탕색이 밝으면 검은 글자, 어두우면 흰 글자
function inkOn(hex) {
    const n = parseInt(hex.slice(1), 16), r = n >> 16, g = (n >> 8) & 255, b = n & 255;
    return (r * 299 + g * 587 + b * 114) / 1000 > 150 ? '#0b0b0d' : '#fff';
}
function teamBadge(name, size = '', logo = '') {
    const src = logo || (allTeams.find(t => t.team === name) || {}).logo;
    if (src) return `<img class="team-logo ${size}" src="${esc(src)}" alt="" loading="lazy">`;
    const color = teamColor(name);
    if (size === 'lg') return `<span class="team-tile" style="--team:${color}; --badge-ink:${inkOn(color)}" aria-hidden="true">${esc(teamCode(name))}</span>`;
    const slot = allTeams.some(t => t.logo) ? 'slot' : '';
    return `<span class="team-mark ${size} ${slot}" style="--team:${color}" aria-hidden="true"></span>`;
}
// 드라이버 얼굴 사진. 지금 그리드에 없는 드라이버(지난 시즌 결과 등)는 기본 그림.
const DEFAULT_FACE = '/static/images/default.svg';
function faceOf(id) { return (allDrivers.find(d => d.id === id) || {}).image_url || DEFAULT_FACE; }
function faceImg(src, cls = 'avatar') {
    return `<img class="${cls}" src="${esc(src || DEFAULT_FACE)}" alt="" loading="lazy" data-fallback-src="${DEFAULT_FACE}">`;
}

// 순위표의 우승·포디움 칸. null 은 '0회'가 아니라 '아직 집계 못 함' → '–'
function statCell(n, cls = '') {
    if (n === null || n === undefined) return `<td class="stat-col zero ${cls}" title="아직 집계되지 않았습니다">–</td>`;
    return `<td class="stat-col ${Number(n) ? '' : 'zero'} ${cls}">${Number(n)}</td>`;
}

async function loadDriverStandings() {
    try {
        const response = await fetch('/api/standings/drivers');
        allDrivers = await response.json();
        renderHomeStandings();
        renderDriverStandings();
        populateCompareSelects();
        if (curPath().startsWith('compare') && (!cmpA || !cmpB)) showCompare(cmpA, cmpB, cmpYear);
        if (communityLoaded && nextRace) loadPredictions();                     // 드라이버 고르는 칸을 채운다
        if (curPath().startsWith('recap')) route();
        if (curPath().startsWith('scenario') && scnData) renderScenario();      // 얼굴 사진이 이제 도착했다
    } catch (e) { console.error("드라이버 순위 및 라인업 로드 실패", e); }
}

function renderDriverStandings() {
        const tableBody = document.getElementById('driver-table');
        const lineupGrid = document.getElementById('lineup-grid');

        tableBody.innerHTML = '';
        lineupGrid.innerHTML = '';

        allDrivers.forEach(d => {
            const color = teamColor(d.team);          // 색은 영문 팀명으로 찾는다
            const name = esc(ko.driver(d.name)), team = teamLink(d.team);
            // 누르면 드라이버 상세 페이지로. (예전엔 이름·소개글을 onclick 문자열에 끼워 넣어
            // 작은따옴표 하나로 깨졌다 — 지금은 형식을 확인한 id 만 넣는다)
            const open = drvClick(d.id);

            // 순위표 탭 테이블 행
            tableBody.innerHTML += `
                <tr style="--team:${color}" ${open}>
                    <td><span class="rank-badge">${d.rank}</span></td>
                    <td class="drv-num stand-num">#${d.number}</td>
                    <td style="font-weight:700;"><div class="who">${faceImg(d.image_url)}<div>${drvLink(d.id, name)}<span class="stand-team-sub">${team}${d.wins == null ? '' : ` · ${Number(d.wins)}승 · 포디움 ${Number(d.podiums) || 0}`}</span></div></div></td>
                    <td class="stand-team"><span class="team-cell">${teamBadge(d.team)}${team}</span></td>
                    ${statCell(d.wins, 'stand-stat')}${statCell(d.podiums, 'stand-stat')}
                    <td class="points">${d.points}<small>pts</small></td>
                </tr>`;

            // 라인업 탭 카드 — 상단 팀 컬러 띠 + 이름/소속/포인트 위계
            lineupGrid.innerHTML += `
                <div class="driver-card" style="--team:${color}" ${open}>
                    <img src="${esc(d.image_url)}" alt="${name}" loading="lazy"
                         data-fallback-src="/static/images/default.svg">
                    <div class="dc-name">${drvLink(d.id, name)}</div>
                    <div class="dc-meta">${teamBadge(d.team, 'sm')}<span>${team} · #${d.number}</span></div>
                    <div class="dc-foot">
                        <div class="dc-pts">${d.points}<span>pts</span></div>
                        <div class="dc-car">${esc(d.car_model)}</div>
                    </div>
                </div>`;
        });
}

async function loadConstructorStandings() {
    try {
        const response = await fetch('/api/standings/constructors');
        const teams = await response.json();
        allTeams = teams;
        renderHomeStandings();
        // 로고 파일이 있는 팀이 있으면, 그 전에 사각형으로 그려 둔 화면을 로고로 다시 그린다
        if (teams.some(t => t.logo)) {
            if (allDrivers.length) renderDriverStandings();
            if (SEASON) loadHomeGp();
            if (curGp && document.querySelector('#results-body .gp-title')) renderGp();
        }
        const tableBody = document.getElementById('constructor-table');
        tableBody.innerHTML = '';
        teams.forEach(t => {
            tableBody.innerHTML += `
                <tr style="--team:${teamColor(t.team)}" ${teamClick(t.id) || 'class="no-link"'}>
                    <td><span class="rank-badge">${t.rank}</span></td>
                    <td style="font-weight:700;"><span class="team-cell">${teamBadge(t.team, '', t.logo)}${teamLink(t.team)}</span></td>
                    ${statCell(t.wins)}${statCell(t.podiums)}
                    <td class="points">${t.points}<small>pts</small></td>
                </tr>`;
        });
    } catch (e) { console.error("컨스트럭터 순위 로드 실패", e); }
}

// ===== 포인트 추이 그래프 (순위 화면) =====
// 라운드별 누적 포인트를 선으로 그린다. 드라이버 22명을 전부 색칠하면 읽을 수 없어서
// 고른 것만(처음엔 상위 5) 팀 컬러로 그리고 나머지는 회색으로 깔아 둔다.
// 같은 팀 두 번째 드라이버는 색이 같으므로 점선으로 구분하고, 선 끝마다 약자를 붙인다.
const TREND_KIND = { 'tab-drivers': 'drivers', 'tab-constructors': 'teams' };
const TREND_TOP = 5;
const trendSel = { drivers: null, teams: null };     // 고른 id 집합. null = 아직 안 건드림(상위 5)
let trendData = null;
let trendTries = 0;

async function loadTrend() {
    try {
        const res = await fetch('/api/standings/progress');
        const d = await res.json();
        if (!res.ok) {
            // 기록 제공처 호출 제한 등 → 서버가 알려 준 시간 뒤에 몇 번만 다시 묻는다
            if (++trendTries <= 3) setTimeout(loadTrend, (Math.max(d.retry_in || 0, 10) + 1) * 1000);
            return;
        }
        trendData = d;
        for (const kind of ['drivers', 'teams']) { trendChips(kind); trendPlot(kind); }
    } catch (e) { console.error('포인트 추이 로드 실패', e); }
}

// 그릴 선 목록(최종 점수순). 색은 영문 팀명으로 찾는다.
function trendSeries(kind) {
    if (kind === 'teams') {
        return trendData.teams.map(t => ({ id: t.id, label: ko.team(t.name), code: teamCode(t.name),
                                           color: teamColor(t.name), dash: false, points: t.points }));
    }
    const seen = {};
    return trendData.drivers.map(d => {
        const dash = !!seen[d.team_id];
        seen[d.team_id] = true;
        const family = d.name.split(' ').pop();
        return { id: d.id, label: ko.driver(d.name).split(' ').pop(), code: d.code || family.slice(0, 3).toUpperCase(),
                 color: teamColor(d.team), dash, points: d.points };
    });
}
function trendPicked(kind, all) { return trendSel[kind] || new Set(all.slice(0, TREND_TOP).map(s => s.id)); }
function trendSwatch(s) {
    return `<svg class="trend-swatch" viewBox="0 0 16 8" aria-hidden="true"><line x1="1.5" y1="4" x2="14.5" y2="4" stroke="${s.color}" stroke-width="2.5" stroke-linecap="round" ${s.dash ? 'stroke-dasharray="3.5 3.5"' : ''}/></svg>`;
}
const trendNum = v => Number.isInteger(v) ? String(v) : v.toFixed(1);
function trendReady(kind) {
    const d = trendData;
    return !!(d && d.rounds && d.rounds.length >= 2 && d[kind] && d[kind].length);
}

function trendChips(kind) {
    const card = document.getElementById(`trend-card-${kind}`);
    card.hidden = !trendReady(kind);
    if (card.hidden) return;
    const all = trendSeries(kind), sel = trendPicked(kind, all);
    document.getElementById(`trend-chips-${kind}`).innerHTML = all.map((s, i) =>
        `<button type="button" class="trend-chip ${sel.has(s.id) ? 'on' : ''}" aria-pressed="${sel.has(s.id)}" data-action="trend-toggle" data-kind="${kind}" data-idx="${i}">${trendSwatch(s)}${esc(s.label)}</button>`).join('');
}

function trendToggle(kind, i) {
    const all = trendSeries(kind), s = all[i];
    const sel = trendSel[kind] = new Set(trendPicked(kind, all));
    sel.has(s.id) ? sel.delete(s.id) : sel.add(s.id);
    // 칩은 다시 만들지 않고 표시만 바꾼다(좁은 화면에서 가로로 밀어 둔 위치가 유지되게)
    const btn = document.getElementById(`trend-chips-${kind}`).children[i];
    btn.classList.toggle('on', sel.has(s.id));
    btn.setAttribute('aria-pressed', sel.has(s.id));
    trendPlot(kind);
}

// 눈금 간격을 1·2·5 × 10ⁿ 으로 맞춘다
function trendStep(raw) {
    const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1))));
    const f = Math.max(raw, 1) / p;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
}

function trendPlot(kind) {
    if (!trendReady(kind)) return;
    const wrap = document.getElementById(`trend-wrap-${kind}`);
    const W = Math.floor(wrap.clientWidth);
    if (!W) return;                      // 탭이 가려져 있다 → 보일 때 showTab 이 다시 부른다
    const rounds = trendData.rounds, n = rounds.length;
    const all = trendSeries(kind), sel = trendPicked(kind, all);
    const on = all.filter(s => sel.has(s.id)), off = all.filter(s => !sel.has(s.id));
    const H = W < 560 ? 250 : 340;
    const m = { l: 36, r: 46, t: 10, b: 26 };
    const pw = W - m.l - m.r, ph = H - m.t - m.b, dx = pw / (n - 1);
    // 세로축은 고른 선에 맞춘다(하위 팀끼리 고르면 그 범위로 확대된다). 벗어나는 회색 선은 잘린다.
    const peak = Math.max(1, ...(on.length ? on : all).map(s => Math.max(...s.points)));
    const step = trendStep(peak / 5), top = Math.ceil(peak / step) * step;
    const x = i => m.l + i * dx;
    const y = v => m.t + ph - v / top * ph;
    const path = s => s.points.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join('');

    let grid = '';
    for (let v = 0; v <= top + 1e-9; v += step) {
        grid += `<line class="${v ? 't-grid' : 't-base'}" x1="${m.l}" x2="${m.l + pw}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}"/>`
              + `<text class="t-axis" x="${m.l - 8}" y="${y(v).toFixed(1)}" text-anchor="end" dominant-baseline="middle">${trendNum(v)}</text>`;
    }
    const every = Math.max(1, Math.ceil(34 / dx));
    let ticks = '';
    for (let i = 0; i < n; i += every) {
        ticks += `<text class="t-axis" x="${x(i).toFixed(1)}" y="${H - 8}" text-anchor="middle">R${rounds[i].round}</text>`;
    }

    // 선 끝 약자: 겹치면 아래로 밀고, 바닥을 넘으면 다시 위로 민다. 옮겨진 약자는 가는 선으로 잇는다.
    const GAP = 13, last = n - 1;
    const labs = on.map(s => ({ s, y0: y(s.points[last]) })).sort((a, b) => a.y0 - b.y0);
    labs.forEach((l, i) => { l.y = i ? Math.max(l.y0, labs[i - 1].y + GAP) : l.y0; });
    for (let i = labs.length - 1; i >= 0; i--) {
        const max = i === labs.length - 1 ? m.t + ph : labs[i + 1].y - GAP;
        if (labs[i].y > max) labs[i].y = max;
    }
    const ex = x(last);
    const ends = labs.map(l => {
        const lead = Math.abs(l.y - l.y0) > 2
            ? `<path class="t-lead" stroke="${l.s.color}" d="M${(ex + 5).toFixed(1)} ${l.y0.toFixed(1)}L${(ex + 10).toFixed(1)} ${l.y.toFixed(1)}"/>` : '';
        return `${lead}<text class="t-lab" x="${(ex + 12).toFixed(1)}" y="${l.y.toFixed(1)}" dominant-baseline="middle">${esc(l.s.code)}</text>`;
    }).join('');

    const shown = on.map(s => `${s.label} ${trendNum(s.points[last])}점`).join(', ');
    const what = kind === 'teams' ? '컨스트럭터' : '드라이버';
    wrap.innerHTML = `
        <svg class="trend-svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" tabindex="0"
             aria-label="${trendData.year} 시즌 ${what} 라운드별 누적 포인트 그래프. ${esc(shown ? '표시 중: ' + shown : '고른 선이 없습니다')}. 좌우 화살표 키로 라운드를 옮겨 볼 수 있습니다.">
            <defs><clipPath id="trend-clip-${kind}"><rect x="${m.l - 2}" y="${m.t - 4}" width="${pw + 4}" height="${ph + 5}"/></clipPath></defs>
            ${grid}${ticks}
            <g clip-path="url(#trend-clip-${kind})">
                ${off.map(s => `<path class="t-ctx" d="${path(s)}"/>`).join('')}
                ${on.slice().reverse().map(s => `<path class="t-line" stroke="${s.color}" ${s.dash ? 'stroke-dasharray="5 4"' : ''} d="${path(s)}"/>`).join('')}
            </g>
            ${on.slice().reverse().map(s => `<circle class="t-dot" r="4" fill="${s.color}" cx="${ex.toFixed(1)}" cy="${y(s.points[last]).toFixed(1)}"/>`).join('')}
            ${ends}
            <g class="t-hover"></g>
        </svg>
        <div class="trend-tip" hidden></div>`;

    // ---- 마우스·터치·키보드로 라운드를 짚으면 그 라운드의 점수를 보여 준다 ----
    const svg = wrap.querySelector('svg'), hover = svg.querySelector('.t-hover'), tip = wrap.querySelector('.trend-tip');
    // 좁은 화면에서는 떠 있는 상자가 그래프를 다 가린다 → 그래프 아래에 고정해 두고,
    // 짚은 라운드가 없을 때는 마지막 라운드 값을 보여 준다(자리가 들썩이지 않게).
    const below = W < 560;
    tip.classList.toggle('below', below);
    let at = null;
    const readout = i => {
        const r = rounds[i];
        const rows = on.slice().sort((a, b) => b.points[i] - a.points[i]).map(s => {
            const gain = s.points[i] - (i ? s.points[i - 1] : 0);
            return `<div class="trend-tip-row">${trendSwatch(s)}<span>${esc(s.label)}</span><b>${trendNum(s.points[i])}</b><i>+${trendNum(gain)}</i></div>`;
        }).join('');
        tip.innerHTML = `<div class="trend-tip-head">R${r.round} · ${esc(ko.gp(r.name))}${r.sprint ? '<span>스프린트 포함</span>' : ''}</div>${rows}`;
        tip.hidden = false;
    };
    const show = i => {
        at = Math.min(last, Math.max(0, i));
        const px = x(at);
        hover.innerHTML = `<line class="t-cross" x1="${px.toFixed(1)}" x2="${px.toFixed(1)}" y1="${m.t}" y2="${m.t + ph}"/>`
            + on.map(s => `<circle class="t-dot" r="4" fill="${s.color}" cx="${px.toFixed(1)}" cy="${y(s.points[at]).toFixed(1)}"/>`).join('');
        readout(at);
        if (below) return;
        // 누적 그래프는 왼쪽 위가 비어 있다 → 십자선 왼쪽에 두고, 자리가 없을 때만 오른쪽에 둔다
        const scale = svg.getBoundingClientRect().width / W, tw = tip.offsetWidth, cx = px * scale;
        let left = cx - 12 - tw;
        if (left < 0) left = Math.min(cx + 12, wrap.clientWidth - tw);
        tip.style.left = Math.max(0, left) + 'px';
        tip.style.top = m.t + 'px';
    };
    const hide = () => {
        at = null;
        hover.innerHTML = '';
        if (below) readout(last); else tip.hidden = true;
    };
    hide();
    const point = e => {
        const box = svg.getBoundingClientRect();
        show(Math.round(((e.clientX - box.left) * W / box.width - m.l) / dx));
    };
    svg.addEventListener('pointermove', point);
    svg.addEventListener('pointerdown', point);
    // 터치는 손을 떼는 순간 leave 가 온다 → 짚은 라운드를 그대로 두고, 다른 곳을 누르면(blur) 지운다
    svg.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') hide(); });
    svg.addEventListener('blur', hide);
    svg.addEventListener('keydown', e => {
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
            e.preventDefault();
            show(at === null ? last : at + (e.key === 'ArrowRight' ? 1 : -1));
        } else if (e.key === 'Escape') hide();
    });
}

let trendResize = null;
window.addEventListener('resize', () => {
    clearTimeout(trendResize);
    trendResize = setTimeout(() => {
        const active = document.querySelector('.tab-content.active');
        if (active && TREND_KIND[active.id]) trendPlot(TREND_KIND[active.id]);
    }, 120);
});

// ===== 임의 드라이버 1:1 비교 (#compare/<idA>/<idB>[/<year>]) =====
let cmpA = null;
let cmpB = null;
let cmpYear = null;
let cmpToken = 0;
let cmpData = null;
const cmpCache = {};

function openCompare(idA) {
    const ids = allDrivers.map(d => d.id).filter(id => DRV_ID.test(id || ''));
    const a = DRV_ID.test(idA || '') ? idA : (ids[0] || '');
    const b = ids.find(id => id !== a) || '';
    if (a && b) navigate(`compare/${a}/${b}`);
    else navigate('compare');
}

function populateCompareSelects() {
    const selA = document.getElementById('cmp-a');
    const selB = document.getElementById('cmp-b');
    if (!selA || !selB) return;
    const list = allDrivers.filter(d => DRV_ID.test(d.id || '')).map(d => ({
        id: d.id, label: `${ko.driver(d.name)} (${ko.team(d.team)})`
    }));
    const addExtra = (id, name) => {
        if (id && DRV_ID.test(id) && !list.some(x => x.id === id)) {
            list.push({ id, label: name ? ko.driver(name) : id });
        }
    };
    addExtra(cmpA, cmpData && cmpData.a && cmpData.a.id === cmpA ? cmpData.a.name : '');
    addExtra(cmpB, cmpData && cmpData.b && cmpData.b.id === cmpB ? cmpData.b.name : '');
    const opts = list.map(x => `<option value="${esc(x.id)}">${esc(x.label)}</option>`).join('');
    selA.innerHTML = opts;
    selB.innerHTML = opts;
    if (cmpA) selA.value = cmpA;
    if (cmpB) selB.value = cmpB;
}

function onComparePick() {
    const a = (document.getElementById('cmp-a') || {}).value;
    const b = (document.getElementById('cmp-b') || {}).value;
    if (!DRV_ID.test(a || '') || !DRV_ID.test(b || '')) return;
    if (a === b) {
        toast('서로 다른 두 드라이버를 골라 주세요.', 'info');
        populateCompareSelects();
        return;
    }
    navigate(`compare/${a}/${b}`);
}

function swapCompare() {
    if (DRV_ID.test(cmpA || '') && DRV_ID.test(cmpB || '')) {
        navigate(`compare/${cmpB}/${cmpA}${cmpYear ? '/' + Number(cmpYear) : ''}`, { replace: true });
    }
}

function pickCompareYear(y) {
    if (DRV_ID.test(cmpA || '') && DRV_ID.test(cmpB || '')) {
        navigate(`compare/${cmpA}/${cmpB}/${Number(y)}`, { replace: true });
    }
}

function cmpBarRow(label, va, vb, fmtA = va, fmtB = vb, lowerBetter = false) {
    const na = Number(va), nb = Number(vb);
    const hasNum = va !== null && va !== undefined && vb !== null && vb !== undefined && !Number.isNaN(na) && !Number.isNaN(nb);
    const leadA = hasNum && (lowerBetter ? na < nb : na > nb);
    const leadB = hasNum && (lowerBetter ? nb < na : nb > na);
    let pctA = 50, pctB = 50;
    if (hasNum && na + nb > 0) {
        pctA = lowerBetter ? (nb / (na + nb)) * 100 : (na / (na + nb)) * 100;
        pctB = 100 - pctA;
    }
    return `<div class="h2h-row">
        <span class="h2h-val ${leadA ? 'lead' : ''}">${esc(String(fmtA ?? '-'))}</span>
        <div class="h2h-mid">
            <span class="h2h-label">${label}</span>
            <div class="h2h-bar"><div class="h2h-fill-a" style="width:${pctA.toFixed(1)}%"></div><div class="h2h-fill-b" style="width:${pctB.toFixed(1)}%"></div></div>
        </div>
        <span class="h2h-val right ${leadB ? 'lead' : ''}">${esc(String(fmtB ?? '-'))}</span>
    </div>`;
}

async function showCompare(idA, idB, year) {
    showTab('tab-compare');
    setPage('드라이버 1:1 비교');
    const ids = allDrivers.map(d => d.id).filter(id => DRV_ID.test(id || ''));
    const a = DRV_ID.test(idA || '') ? idA : (ids[0] || '');
    const b = DRV_ID.test(idB || '') && idB !== a ? idB : (ids.find(id => id !== a) || '');
    const y = Number.isInteger(year) && year >= 1950 && year <= 2100 ? year : null;
    cmpA = a || null;
    cmpB = b || null;
    cmpYear = y;
    populateCompareSelects();

    const el = document.getElementById('compare-body');
    if (!a || !b) {
        el.innerHTML = '<div class="card"><p class="muted">드라이버 목록을 불러오는 중입니다...</p></div>';
        return;
    }
    if (a === b) {
        el.innerHTML = '<div class="card"><p class="muted">서로 다른 두 드라이버를 골라 주세요.</p></div>';
        return;
    }
    const key = `${a}|${b}|${y || ''}`;
    if (cmpCache[key]) {
        cmpData = cmpCache[key];
        cmpYear = cmpData.year;
        populateCompareSelects();
        renderCompare();
        return;
    }
    const token = ++cmpToken;
    el.innerHTML = '<div class="card"><p class="muted">비교 기록을 불러오는 중...</p></div>';
    try {
        const q = new URLSearchParams({ a, b });
        if (y) q.set('year', String(y));
        const res = await fetch('/api/compare?' + q.toString());
        if (token !== cmpToken) return;
        if (!res.ok) {
            el.innerHTML = res.status === 503
                ? '<div class="card"><p class="muted">기록 제공처 호출 제한으로 잠시 기다려야 합니다.</p><button class="back-btn" data-action="route">다시 시도</button></div>'
                : '<div class="card"><p class="muted">비교 기록을 불러오지 못했습니다.</p><button class="back-btn" data-action="route">다시 시도</button></div>';
            return;
        }
        cmpData = await res.json();
        cmpCache[key] = cmpData;
        cmpYear = cmpData.year;
        populateCompareSelects();
        renderCompare();
    } catch (e) {
        if (token === cmpToken) {
            el.innerHTML = '<div class="card"><p class="muted">비교 기록을 불러오지 못했습니다.</p><button class="back-btn" data-action="route">다시 시도</button></div>';
        }
    }
}

function renderCompare() {
    const el = document.getElementById('compare-body');
    const d = cmpData;
    if (!el || !d) return;
    const { a, b, year, shared_years: shared, h2h } = d;
    setPage(`${ko.driver(a.name)} vs ${ko.driver(b.name)}`);

    const card = (p, side) => {
        const sTeams = (p.season && p.season.teams) || [];
        const showTeam = (year && sTeams.length) ? sTeams[sTeams.length - 1] : p.team;
        return `
        <div class="cmp-card ${side}" style="--team:${teamColor(showTeam)}">
            ${faceImg(drvPhotoForYear(p, year), 'cmp-avatar')}
            <div class="cmp-info">
                <div class="cmp-name">${drvLink(p.id, esc(ko.driver(p.name)))}</div>
                <div class="cmp-sub">${showTeam ? `${teamBadge(showTeam, 'sm')}${teamLink(showTeam)}` : '현재 그리드 외'}${p.number ? ` · #${Number(p.number)}` : ''}</div>
            </div>
        </div>`;
    };

    const ca = a.career || {}, cb = b.career || {};
    const careerHtml = `<div class="card">
        <h2>통산 기록 비교</h2>
        <div class="h2h-box" style="margin-bottom:0;">
            <div class="h2h-names">
                <span>${drvLink(a.id, esc(ko.driver(a.name)))}</span>
                <span>${drvLink(b.id, esc(ko.driver(b.name)))}</span>
            </div>
            ${cmpBarRow('그랑프리 출전', ca.races, cb.races)}
            ${cmpBarRow('우승', ca.wins, cb.wins)}
            ${cmpBarRow('포디움', ca.podiums, cb.podiums)}
            ${cmpBarRow('폴 포지션', ca.poles, cb.poles)}
        </div>
    </div>`;

    const yearsHtml = (shared && shared.length) ? `<div class="chip-scroll">${shared.map(y =>
        `<button type="button" class="year-chip ${y === year ? 'active' : ''}" data-action="pick-compare-year" data-year="${Number(y)}">${Number(y)}</button>`).join('')}</div>` : '';

    let seasonBody = '';
    if (!year) {
        seasonBody = '<p class="muted">두 드라이버가 함께 출전한 공통 시즌이 없습니다.</p>';
    } else if (!a.season || !b.season) {
        seasonBody = `<p class="muted">${Number(year)} 시즌 기록을 모두 불러오지 못했습니다.</p>`;
    } else {
        const sa = a.season, sb = b.season, sta = sa.stats, stb = sb.stats;
        const ptsA = sa.points ?? (sta.race_points + sta.sprint_points);
        const ptsB = sb.points ?? (stb.race_points + stb.sprint_points);
        const h2hRows = h2h ? `
            ${cmpBarRow(`같은 라운드 레이스 (${Number(h2h.shared_races)}경기)`, h2h.race[0], h2h.race[1])}
            ${cmpBarRow('같은 라운드 퀄리파잉', h2h.quali[0], h2h.quali[1])}
            ${h2h.avg_finish[0] != null && h2h.avg_finish[1] != null
                ? cmpBarRow('평균 완주 순위', h2h.avg_finish[0], h2h.avg_finish[1], 'P' + h2h.avg_finish[0], 'P' + h2h.avg_finish[1], true) : ''}` : '';
        seasonBody = `<div class="h2h-box" style="margin-bottom:0;">
            <div class="h2h-names">
                <span>${drvLink(a.id, esc(ko.driver(a.name)))}</span>
                <span>${drvLink(b.id, esc(ko.driver(b.name)))}</span>
            </div>
            ${h2hRows}
            ${sa.position != null && sb.position != null
                ? cmpBarRow('챔피언십 순위', sa.position, sb.position, sa.position + '위', sb.position + '위', true) : ''}
            ${cmpBarRow('시즌 포인트', ptsA, ptsB, fmtPts(ptsA), fmtPts(ptsB))}
            ${cmpBarRow('우승', sta.wins, stb.wins)}
            ${cmpBarRow('포디움', sta.podiums, stb.podiums)}
            ${cmpBarRow('폴 포지션', sta.poles, stb.poles)}
            ${cmpBarRow('패스티스트 랩', sta.fastest_laps, stb.fastest_laps, flCount(year, sta.fastest_laps), flCount(year, stb.fastest_laps))}
            ${cmpBarRow('미완주(DNF)', sta.dnf, stb.dnf, sta.dnf, stb.dnf, true)}
        </div>`;
    }

    el.innerHTML = `
        <div class="cmp-versus">${card(a, 'left')}<span class="cmp-vs-badge">VS</span>${card(b, 'right')}</div>
        ${careerHtml}
        <div class="card">
            <h2>${year ? `${Number(year)} 시즌 맞대결` : '공통 시즌 맞대결'}</h2>
            ${yearsHtml}
            ${seasonBody}
        </div>`;
}
