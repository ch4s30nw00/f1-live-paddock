// 시즌 정보 — 화면의 연도·'최종 순위' 표기·오프시즌 카드는 전부 여기서 나온다.
// (예전엔 2026 이 HTML과 JS에 박혀 있어 시즌이 바뀌면 손으로 고쳐야 했다)
let SEASON = null;

async function loadSeason() {
    try {
        const res = await fetch('/api/season');
        if (!res.ok) return;
        SEASON = await res.json();
    } catch (e) { console.error("시즌 정보 로드 실패", e); }
    if (SEASON) applySeason();
    loadHomeGp();          // 시즌 연도가 정해진 뒤에 최근 그랑프리를 찾는다(실패했으면 달력 연도로)
}

function applySeason() {
    const s = SEASON;
    const y = s.year ? s.year + ' ' : '';
    const word = s.final ? '최종 순위' : '순위';
    const set = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
    set('h-drivers', `${y}드라이버 챔피언십 ${word}`);
    set('h-constructors', `${y}컨스트럭터 팀 ${word}`);
    set('h-lineup', `${y}그리드 드라이버 라인업`);

    // 결과 탭 연도 — 사용자가 아직 탭을 열지 않았을 때만 기본 선택을 바꾼다
    if (s.result_years && s.result_years.length) {
        RES_YEARS = s.result_years;
        if (!resultsLoaded) resYear = RES_YEARS[0];
        else if (curPath() === 'results') route();    // 연도 없는 주소 = 최신 시즌 → 그 시즌이 바뀌었을 수 있다
        else renderYearChips();
    }

    set('home-stand-title', `${y}챔피언십 ${word}`);
    renderOffseason();
    renderHomeSeason();
    if (lastSchedule) renderSchedule(lastSchedule);   // '예정된 세션 없음' 문구를 시즌에 맞게
    if (calData) renderCalendar();                    // '결과 보기' 버튼은 결과 탭이 다루는 시즌에만
}

function renderOffseason() {
    const s = SEASON;
    const card = document.getElementById('offseason-card');
    if (!s || !s.offseason) { card.style.display = 'none'; return; }
    card.style.display = '';
    document.getElementById('offseason-title').textContent = `${s.year} 시즌 종료`;

    let body = '';
    if (s.final && s.champion) {
        const c = s.champion, t = s.constructor_champion;
        body = `<div class="champ-wrap">
            <div class="champ ${c.id ? 'clickable' : ''}" style="--team:${teamColor(c.team)}" ${drvClick(c.id)}>
                <img src="${esc(c.image_url)}" alt="${esc(ko.driver(c.name))}"
                     data-fallback-src="/static/images/default.svg">
                <div class="champ-text">
                    <div class="champ-label">드라이버 챔피언</div>
                    <div class="champ-name">${drvLink(c.id, esc(ko.driver(c.name)))}</div>
                    <div class="champ-meta">${teamLink(c.team)} · ${c.points} pts</div>
                </div>
            </div>` + (t ? `
            <div class="champ ${t.id ? 'clickable' : ''}" ${teamClick(t.id)}>
                ${teamBadge(t.team, 'lg', t.logo)}
                <div class="champ-text">
                    <div class="champ-label">컨스트럭터 챔피언</div>
                    <div class="champ-name">${teamLink(t.team)}</div>
                    <div class="champ-meta">${t.points} pts</div>
                </div>
            </div>` : '') + `</div>`;
    } else {
        body = '<p class="muted">마지막 레이스 결과를 반영해 최종 순위를 집계하는 중입니다.</p>';
    }
    document.getElementById('offseason-body').innerHTML = body;

    const o = s.opener;
    document.getElementById('offseason-note').innerHTML = o
        ? `<b>${s.next_season} 시즌 개막전</b> · ${esc(ko.country(o.country))} (${esc(ko.circuit(o.circuit))}) · ${fmtWhen(o.start)}`
        : `${s.next_season} 시즌 일정은 아직 발표되지 않았습니다.`;
}

// 홈 맨 위 띠 — 오프시즌에만: 지난 시즌 챔피언과 다음 시즌 개막전을 한 줄로
function renderHomeSeason() {
    const s = SEASON, el = document.getElementById('home-season');
    if (!s || !s.offseason) { el.style.display = 'none'; return; }
    const parts = [`<b>${s.year} 시즌 종료</b>`];
    if (s.final && s.champion) {
        const champ = esc(ko.driver(s.champion.name));
        parts.push(`<span><i>드라이버 챔피언</i> ${s.champion.id
            ? `<button class="link-btn" ${drvClick(s.champion.id)}>${champ}</button>` : champ}</span>`);
        if (s.constructor_champion) {
            const ct = s.constructor_champion, ctName = esc(ko.team(ct.team));
            parts.push(`<span><i>컨스트럭터 챔피언</i> ${ct.id
                ? `<button class="link-btn" ${teamClick(ct.id)}>${ctName}</button>` : ctName}</span>`);
        }
    } else {
        parts.push('<span>최종 순위 집계 중</span>');
    }
    if (s.opener) {
        const when = new Date(s.opener.start).toLocaleDateString('ko-KR', { month: 'long', day: 'numeric' });
        parts.push(`<span><i>${s.next_season} 개막전</i> ${esc(ko.country(s.opener.country))} · ${when}</span>`);
    }
    parts.push(`<button class="more-link" data-action="open-recap" data-year="${Number(s.year)}">${s.year} 결산</button>`);
    parts.push(`<button class="more-link" data-action="go-tab" data-tab="tab-schedule">${s.next_season} 일정</button>`);
    el.innerHTML = parts.join('');
    el.style.display = '';
}

// 오프시즌에 예측 게임이 비어 있는 이유를 알려주는 문구 (시즌 중이면 빈 문자열)
function offseasonPredictionMsg() {
    if (!SEASON || !SEASON.offseason) return '';
    return `${SEASON.year} 시즌이 끝났습니다. ${SEASON.next_season} 시즌 개막전 라운드가 확정되면 예측이 열립니다.`;
}

// 일정 탭: 다음 세션 카운트다운 + 다가오는 세션 목록
let countdownTimer = null;

function fmtWhen(iso) {
    return new Date(iso).toLocaleString('ko-KR', {
        month: '2-digit', day: '2-digit', weekday: 'short',
        hour: '2-digit', minute: '2-digit'
    });
}

// ===== 시즌 일정: 그랑프리별 라운드 카드 =====
let calYear = null;      // 사용자가 고른 시즌. null 이면 서버가 정한 기본 시즌(남은 세션이 있는 시즌)
let calData = null;

async function loadCalendar() {
    try {
        const res = await fetch('/api/calendar' + (calYear ? '?year=' + calYear : ''));
        if (!res.ok) return;
        calData = await res.json();
        renderCalendar();
    } catch (e) { console.error("시즌 일정 로드 실패", e); }
}

function pickCalYear(y) { navigate('schedule/' + Number(y), { replace: true }); }

// 주소 #schedule[/연도] — 연도가 없으면 서버가 정한 기본 시즌
function routeSchedule(year) {
    const y = Number(year), next = Number.isInteger(y) && y > 2000 ? y : null;
    if (next !== calYear || !calData) { calYear = next; loadCalendar(); }
}

// "3월 12일 – 14일", 달이 바뀌면 "3월 31일 – 4월 2일". 끝은 마지막 세션의 '시작' 날짜로 잡는다
// (종료 시각으로 잡으면 현지 자정을 넘겨 끝나는 레이스가 하루 더 긴 것처럼 보인다)
function rdDates(a, b) {
    const s = new Date(a), e = new Date(b);
    const md = d => `${d.getMonth() + 1}월 ${d.getDate()}일`;
    if (s.toDateString() === e.toDateString()) return md(s);
    return s.getMonth() === e.getMonth() ? `${md(s)} – ${e.getDate()}일` : `${md(s)} – ${md(e)}`;
}

function rdSessTime(iso) {
    return new Date(iso).toLocaleString('ko-KR', {
        month: 'numeric', day: 'numeric', weekday: 'short', hour: '2-digit', minute: '2-digit', hour12: false
    });
}

function renderCalendar() {
    const d = calData, grid = document.getElementById('calendar-grid');
    document.getElementById('h-calendar').textContent = d.year ? `${d.year} 시즌 일정` : '시즌 일정';
    const icsBtn = document.getElementById('cal-ics-btn');
    if (icsBtn) {
        if (d.year && d.rounds.length) {
            icsBtn.href = `/api/calendar.ics?year=${Number(d.year)}`;
            icsBtn.style.display = '';
        } else {
            icsBtn.style.display = 'none';
        }
    }
    const yr = document.getElementById('cal-years');
    yr.style.display = d.years.length > 1 ? '' : 'none';
    yr.innerHTML = d.years.map(y =>
        `<button class="year-chip ${y === d.year ? 'active' : ''}" data-action="pick-cal-year" data-year="${Number(y)}">${Number(y)}</button>`).join('');
    if (!d.rounds.length) {
        grid.innerHTML = `<p class="muted">${d.year ? '이 시즌의 일정이 아직 없습니다.' : '일정을 불러오지 못했습니다.'}</p>`;
        return;
    }
    const now = Date.now();
    const STATUS = { done: '종료', live: '진행 중', upcoming: '' };
    grid.innerHTML = d.rounds.map(r => {
        const name = r.testing ? ko.gp(r.name || 'Pre-Season Testing')
            : (r.name ? ko.gp(r.name) : ko.country(r.country) + ' 그랑프리');
        const status = r.status === 'next' ? (r.testing ? '다음 일정' : '다음 그랑프리') : STATUS[r.status];
        // 끝난 그랑프리는 세션 시각 대신 결과로 가는 버튼을 둔다
        const sessions = r.status === 'done' ? '' : `<div class="rd-sessions">${r.sessions.map(x => {
            const st = new Date(x.start).getTime(), en = new Date(x.end).getTime();
            const cls = now > en ? 'past' : (now >= st ? 'now' : '');
            return `<div class="rd-sess ${x.name === 'Race' ? 'main' : ''} ${cls}">
                <span>${esc(ko.session(x.name))}</span><span>${cls === 'now' ? '진행 중' : rdSessTime(x.start)}</span></div>`;
        }).join('')}</div>`;
        const link = r.status === 'done' && r.results_round && RES_YEARS.includes(d.year)
            ? `<div class="rd-foot"><button class="more-link" data-action="open-gp-home" data-year="${Number(d.year)}" data-round="${Number(r.results_round)}">결과 보기</button></div>`
            : (r.status !== 'done' && !r.testing && r.round
                ? `<div class="rd-foot"><a class="ics-mini" href="/api/calendar.ics?year=${Number(d.year)}&round=${Number(r.round)}" download>일정 추가 (.ics)</a></div>` : '');
        return `<div class="rd-card is-${r.status}">
            <div class="rd-top">
                <span class="rd-round">${r.testing ? '테스트' : 'R' + Number(r.round)}</span>
                ${r.sprint ? '<span class="sprint-badge">스프린트</span>' : ''}
                <span class="rd-status">${status}</span>
            </div>
            <div class="rd-name">${esc(name)}</div>
            <div class="rd-place">${esc(ko.country(r.country))} · ${esc(ko.circuit(r.circuit))}</div>
            <div class="rd-dates">${rdDates(r.start, (r.sessions[r.sessions.length - 1] || r).start)}</div>
            ${sessions}${link}
        </div>`;
    }).join('');
}

async function loadSchedule() {
    try {
        const res = await fetch('/api/schedule');
        const data = await res.json();
        renderSchedule(data);
    } catch (e) { console.error("일정 로드 실패", e); }
}

let lastSchedule = null;   // 시즌 정보가 나중에 도착하면 같은 데이터로 다시 그린다

// 일정 탭의 카운트다운 내용을 홈의 '다음 세션' 카드에 그대로 비춘다(계산은 한 곳에서만)
function mirrorCountdown() {
    const copy = (from, to) => {
        const a = document.getElementById(from), b = document.getElementById(to);
        if (a && b) { b.innerHTML = a.innerHTML; b.style.color = a.style.color; }
    };
    copy('cd-session', 'home-cd-session');
    copy('cd-timer', 'home-cd-timer');
    copy('cd-when', 'home-cd-when');
}

function renderSchedule(data) {
    lastSchedule = data;
    // 다음 세션 카운트다운 (세션 목록은 아래 시즌 일정 카드가 대신한다)
    if (countdownTimer) clearInterval(countdownTimer);
    const next = data.next;
    const cdSession = document.getElementById('cd-session');
    const cdTimer = document.getElementById('cd-timer');
    const cdWhen = document.getElementById('cd-when');
    if (!next) {
        const off = SEASON && SEASON.offseason;
        cdSession.innerText = off ? `${SEASON.year} 시즌 종료` : '예정된 세션 없음';
        cdTimer.innerText = '--:--:--';
        cdWhen.innerText = off ? `${SEASON.next_season} 시즌 일정이 발표되면 카운트다운이 시작됩니다` : '';
        mirrorCountdown();
        return;
    }
    cdSession.innerText = `${ko.country(next.country)} · ${ko.session(next.name)}`;
    const target = new Date(next.start).getTime();
    const endT = new Date(next.end).getTime();

    function tick() {
        const now = Date.now();
        if (now >= target && now <= endT) {           // 진행 중
            cdTimer.innerHTML = '<span class="dot dot-live"></span> 진행 중';
            cdTimer.style.color = '#ff2d2d';
            cdWhen.innerText = '세션 진행 중 · 종료 후 다시보기로 제공됩니다';
            return;
        }
        if (now > endT) {                              // 끝남 → 일정 새로고침
            clearInterval(countdownTimer);
            loadSchedule();
            return;
        }
        const diff = target - now;                     // 시작 전 카운트다운
        const d = Math.floor(diff / 86400000);
        const h = Math.floor(diff % 86400000 / 3600000);
        const mi = Math.floor(diff % 3600000 / 60000);
        const s = Math.floor(diff % 60000 / 1000);
        cdTimer.style.color = '#fff';
        cdTimer.innerText = (d > 0 ? d + '일 ' : '') +
            String(h).padStart(2, '0') + ':' + String(mi).padStart(2, '0') + ':' + String(s).padStart(2, '0');
        cdWhen.innerText = fmtWhen(next.start) + ' 시작';
    }
    const tickAll = () => { tick(); mirrorCountdown(); };
    tickAll();
    countdownTimer = setInterval(tickAll, 1000);
}
