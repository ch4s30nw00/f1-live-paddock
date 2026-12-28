// ===== 챔피언 시나리오 (#scenario[/<기준 라운드>]) =====
// 계산은 전부 서버(/api/scenario)가 한다. 여기서는 고른 순위를 모아 보내고 받은 대로 그린다.
const SCN_COLS = 4;            // 순위를 바꿀 수 있는 드라이버 수(기준 시점 상위)
const SCN_MAX_POS = 22;
let scnAfter = null;           // 주소의 기준 라운드. null = 서버가 정한 기본값
let scnPicks = {};             // "21r" → {드라이버 id: 순위(0 = 점수 없음)}
let scnData = null;
let scnToken = 0;

function openScenario() { navigate('scenario'); }

function scnQuery() {
    const q = new URLSearchParams();
    const after = scnAfter ?? (scnData && Object.keys(scnPicks).length ? scnData.after : null);
    if (after !== null) q.set('after', String(after));
    const picks = Object.entries(scnPicks).map(([key, placed]) =>
        `${key}:${Object.entries(placed).map(([id, pos]) => `${id}=${pos}`).join(',')}`).join(';');
    if (picks) q.set('picks', picks);
    return q.toString();
}

function showScenario(after) {
    showTab('tab-scenario');
    setPage('챔피언 시나리오');
    const next = Number.isInteger(after) && after >= 0 && after <= 40 ? after : null;
    if (next !== scnAfter) { scnAfter = next; scnPicks = {}; scnData = null; }
    if (scnData) return renderScenario();
    loadScenario();
}

async function loadScenario() {
    const token = ++scnToken, el = document.getElementById('scenario-body');
    if (!scnData) el.innerHTML = '<div class="card"><p class="muted">시즌 결과를 불러오는 중... (첫 로드는 몇 초 걸릴 수 있어요)</p></div>';
    try {
        const res = await fetch('/api/scenario?' + scnQuery());
        if (token !== scnToken) return;              // 그사이 다른 순위를 또 골랐다
        if (!res.ok) throw new Error(String(res.status));
        scnData = await res.json();
        renderScenario();
    } catch (e) {
        if (token !== scnToken) return;
        if (scnData) { toast('계산하지 못했습니다. 잠시 후 다시 시도해 주세요.', 'error'); return renderScenario(); }
        el.innerHTML = `<div class="card"><p class="muted">${e.message === '503'
            ? '기록 제공처 호출 제한으로 잠시 기다려야 합니다.' : '시즌 결과를 불러오지 못했습니다.'}</p>
            <button class="back-btn" data-action="route">다시 시도</button></div>`;
    }
}

function scnPick(sel) {
    const key = sel.dataset.scnPick, id = sel.dataset.driver;
    const placed = { ...(scnPicks[key] || {}) };
    if (sel.value === '') delete placed[id];
    else {
        const pos = Number(sel.value);
        // 고른 자리에 이미 앉혀 둔 드라이버가 있으면 그쪽을 비운다(한 자리에 한 명)
        for (const other of Object.keys(placed)) if (pos && placed[other] === pos) delete placed[other];
        placed[id] = pos;
    }
    if (Object.keys(placed).length) scnPicks[key] = placed; else delete scnPicks[key];
    loadScenario();
}

function scnReset(round) {
    if (round) { delete scnPicks[round + 'r']; delete scnPicks[round + 's']; } else scnPicks = {};
    loadScenario();
}

function scnSelect(r, kind, d) {
    const key = r.round + (kind === 'race' ? 'r' : 's');
    const at = (kind === 'race' ? r.race_positions : r.sprint_positions) || {};
    const placed = scnPicks[key] || {};
    const cur = placed[d.id] ?? at[d.id] ?? (r.done ? 0 : '');
    const opts = [];
    if (!r.done) opts.push(['', '미정']);
    for (let p = 1; p <= Math.max(SCN_MAX_POS, Number(cur) || 0); p++) opts.push([p, p + '위']);
    opts.push([0, '점수 없음']);
    return `<label class="scn-cell ${d.id in placed ? 'set' : ''}" style="--team:${teamColor(d.team)}">
        <span>${esc(d.code || ko.driver(d.name))}</span>
        <select class="tel-select" data-scn-pick="${key}" data-driver="${esc(d.id)}"
            aria-label="R${Number(r.round)} ${kind === 'race' ? '레이스' : '스프린트'} ${esc(ko.driver(d.name))} 순위">${opts.map(([v, t]) =>
        `<option value="${v}" ${v === cur ? 'selected' : ''}>${t}</option>`).join('')}</select></label>`;
}

function renderScenario() {
    const s = scnData, el = document.getElementById('scenario-body');
    if (!s || !el) return;
    if (!s.drivers.length) {
        el.innerHTML = '<div class="card"><p class="muted">아직 치른 레이스가 없습니다. 개막전이 끝나면 계산해 볼 수 있어요.</p></div>';
        return;
    }
    const focus = document.activeElement && document.activeElement.dataset.scnPick
        ? [document.activeElement.dataset.scnPick, document.activeElement.dataset.driver] : null;
    const byBase = [...s.drivers].sort((a, b) => a.base_rank - b.base_rank);
    const cols = byBase.slice(0, SCN_COLS);
    const top = s.drivers[0], second = s.drivers[1];
    const gap = second ? trendNum(top.points - second.points) : null;
    const over = s.rounds.every(r => r.done);
    const changed = s.rounds.some(r => r.changed);

    const starts = [];
    for (let n = 0; n <= s.done_round; n++) {
        if (n === s.total_rounds) continue;                 // 바꿀 라운드가 남지 않는다
        starts.push(`<option value="${n}" ${n === s.after ? 'selected' : ''}>${n ? `R${n} 종료 시점` : '개막 전'}</option>`);
    }
    const verdict = s.champion
        ? (changed ? '이대로라면 챔피언' : (over ? '실제 챔피언' : '챔피언 확정'))
        : '이대로라면 선두';
    const clinch = s.clinched_round && over
        ? `<p class="muted scn-note">실제로는 R${s.clinched_round}에서 ${s.clinched_round === s.total_rounds ? '마지막까지 간 끝에 ' : ''}챔피언이 확정됐습니다.</p>` : '';

    const rows = s.drivers.filter(d => d.rank <= 6 || d.base_rank <= SCN_COLS).map(d => {
        const move = d.base_rank - d.rank;
        return `<tr style="--team:${teamColor(d.team)}" ${drvClick(d.id) || 'class="no-link"'}>
            <td><span class="rank-badge">${d.rank}</span></td>
            <td><b>${drvLink(d.id, esc(ko.driver(d.name)))}</b>${move ? ` <span class="delta ${move > 0 ? 'up' : 'down'}">${move > 0 ? '▲' : '▼'}${Math.abs(move)}</span>` : ''}</td>
            <td class="stat-col">${trendNum(d.base_points)}</td>
            <td class="stat-col m-hide">${d.alive ? trendNum(d.max_points) : '<span class="muted">불가능</span>'}</td>
            <td class="points">${trendNum(d.points)}<small>pts</small></td></tr>`;
    }).join('');

    el.innerHTML = `<div class="card">
        <div class="source-row"><label for="scn-after">시작 시점</label>
            <select id="scn-after" class="source-select">${starts.join('')}</select></div>
        <div class="scn-verdict" style="--team:${teamColor(top.team)}">
            ${faceImg(faceOf(top.id), 'cmp-avatar')}
            <div><i>${verdict}</i><b>${drvLink(top.id, esc(ko.driver(top.name)))}</b>
            <span>${trendNum(top.points)}점${gap !== null ? ` · 2위(${esc(ko.driver(second.name))})와 ${gap}점 차` : ''}</span></div>
        </div>${clinch}
        <table><thead><tr><th>순위</th><th>드라이버</th><th class="stat-col">${s.after ? `R${s.after} 뒤` : '시작'}</th><th class="stat-col m-hide">최대 가능</th><th>결과</th></tr></thead>
        <tbody>${rows}</tbody></table>
        <p class="muted scn-note">‘최대 가능’은 남은 경기를 모두 이겼을 때의 점수입니다. 경쟁자가 한 점도 못 얻어도 1위가 될 수 없으면 ‘불가능’입니다.</p>
    </div>
    <div class="card">
        <h2>순위 바꿔 보기${changed ? '<button type="button" class="more-link" data-action="scn-reset">모두 되돌리기</button>' : ''}</h2>
        <p class="muted scn-note">${over
            ? '실제 결과가 들어 있습니다. 한 명의 순위를 바꾸면 나머지는 원래 순서대로 한 칸씩 밀리거나 올라옵니다.'
            : '끝난 라운드에는 실제 결과가 들어 있고, 남은 라운드는 고른 순위만 점수로 셉니다.'}</p>
        ${s.rounds.map(r => `<div class="scn-round ${r.changed ? 'changed' : ''}">
            <div class="scn-gp"><span class="gp-round">R${Number(r.round)}</span><b>${esc(ko.gp(r.name))}</b>
                ${r.done ? '' : '<small>예정</small>'}${r.changed ? `<button type="button" class="btn-ghost" data-action="scn-reset" data-round="${Number(r.round)}">되돌리기</button>` : ''}</div>
            ${r.sprint ? `<div class="scn-line"><i>스프린트</i><div class="scn-cells">${cols.map(d => scnSelect(r, 'sprint', d)).join('')}</div></div>` : ''}
            <div class="scn-line"><i>레이스</i><div class="scn-cells">${cols.map(d => scnSelect(r, 'race', d)).join('')}</div></div>
        </div>`).join('')}
    </div>`;
    if (focus) {                                            // 다시 그려도 키보드 위치를 잃지 않게
        const back = [...el.querySelectorAll('[data-scn-pick]')].find(x => x.dataset.scnPick === focus[0] && x.dataset.driver === focus[1]);
        if (back) back.focus({ preventScroll: true });
    }
}

// ===== 시즌 결산 (#recap[/<연도>]) =====
const recapCache = {};         // 연도 → 응답
let recapToken = 0;

function openRecap(year) { navigate('recap' + (year ? '/' + Number(year) : '')); }
function pickRecapYear(year) { navigate('recap/' + Number(year), { replace: true }); }

async function showRecap(year) {
    showTab('tab-recap');
    setPage('시즌 결산');
    const y = Number.isInteger(year) && year > 2000 ? year : null;
    const el = document.getElementById('recap-body'), token = ++recapToken;
    const key = y || 'now';
    if (recapCache[key]) { renderRecap(recapCache[key]); return restoreScroll(); }
    el.innerHTML = '<div class="card"><p class="muted">시즌 기록을 모으는 중... (첫 로드는 몇 초 걸릴 수 있어요)</p></div>';
    try {
        const res = await fetch('/api/recap' + (y ? '?year=' + y : ''));
        if (!res.ok) throw new Error(String(res.status));
        const d = await res.json();
        recapCache[key] = recapCache[d.year] = d;
        if (token !== recapToken || !curPath().startsWith('recap')) return;      // 그사이 다른 화면으로 넘어갔다
        renderRecap(d);
        restoreScroll();
    } catch (e) {
        if (token !== recapToken) return;
        const msg = { 503: '기록 제공처 호출 제한으로 잠시 기다려야 합니다.', 404: '결산을 볼 수 없는 시즌입니다.' }[e.message];
        el.innerHTML = `<div class="card"><p class="muted">${msg || '시즌 기록을 불러오지 못했습니다.'}</p>
            ${e.message === '404' ? '<button class="back-btn" data-action="open-recap">최근 시즌 보기</button>'
                : '<button class="back-btn" data-action="route">다시 시도</button>'}</div>`;
    }
}

// 기록 하나의 상위권: 1위는 크게, 나머지는 한 줄씩
function recapBoard(title, rows, unit, note = '') {
    if (!rows || !rows.length) return '';
    return `<div class="rc-board" style="--team:${teamColor(rows[0].team)}">
        <h3>${title}</h3>${note ? `<small>${note}</small>` : ''}
        <ol>${rows.map(x => `<li class="${x.rank === 1 ? 'first' : ''}"><i>${x.rank}</i>
            <span>${drvLink(x.id, esc(ko.driver(x.name)))}</span><b>${trendNum(x.value)}${unit}</b></li>`).join('')}</ol></div>`;
}

function recapH2h(t) {
    const h = t.h2h;
    if (!h) return '';
    const [a, b] = h.drivers;
    return `<div class="h2h-box rc-h2h">
        <div class="h2h-head"><h3>${teamBadge(t.name, 'sm')}${teamLink(t.name)}</h3><span class="muted">${trendNum(t.points)}점</span></div>
        <div class="h2h-names"><span>${drvLink(a.id, esc(ko.driver(a.name)))}</span><span>${drvLink(b.id, esc(ko.driver(b.name)))}</span></div>
        ${cmpBarRow('레이스', h.race[0], h.race[1])}
        ${cmpBarRow('출발 그리드', h.grid[0], h.grid[1])}
        ${cmpBarRow('포인트', a.points, b.points, trendNum(a.points), trendNum(b.points))}
    </div>`;
}

function renderRecap(d) {
    const el = document.getElementById('recap-body');
    document.getElementById('h-recap').textContent = d.year ? `${d.year} 시즌 ${d.finished ? '결산' : '중간 결산'}` : '시즌 결산';
    if (d.year) setPage(`${d.year} 시즌 결산`);
    document.getElementById('recap-years').innerHTML = d.years.map(y =>
        `<button type="button" class="year-chip ${y === d.year ? 'active' : ''}" data-action="pick-recap-year" data-year="${Number(y)}">${Number(y)}</button>`).join('');
    if (!d.races) {
        el.innerHTML = '<div class="card"><p class="muted">아직 치른 레이스가 없습니다.</p></div>';
        return;
    }
    const gpLink = (round, name) => `<a class="name-link" href="#results/${Number(d.year)}/${Number(round)}">R${Number(round)}${name ? ' ' + esc(ko.gp(name)) : ''}</a>`;
    const champ = d.top[0], second = d.top[1], team = d.top_teams[0];
    const fact = (label, value, sub) => `<div class="fact"><i>${label}</i><b>${value}</b><span>${sub}</span></div>`;
    const name = x => drvLink(x.id, esc(ko.driver(x.name)));
    const moments = [];
    const cb = d.comeback_win, g = d.biggest_gains[0];
    if (cb) moments.push(fact('가장 뒤에서 출발한 우승', name(cb), `${gpLink(cb.round, cb.gp)} · ${cb.grid}번 그리드 → 1위`));
    if (g) moments.push(fact('한 경기 최다 순위 상승', name(g), `${gpLink(g.round, g.gp)} · ${g.grid}번 그리드 → ${g.pos}위 (▲${g.gain})`));
    const streak = (label, s, unit) => { if (s) moments.push(fact(label, `${name(s)} ${s.length}${unit}`, `R${s.from} – R${s.to}`)); };
    streak('최다 연승', d.win_streak, '연승');
    streak('최다 연속 포디움', d.podium_streak, '경기');
    streak('최다 연속 득점', d.points_streak, '경기');
    const b = d.boards;

    el.innerHTML = `<div class="card">
        <div class="champ-wrap">
            <div class="champ clickable" style="--team:${teamColor(champ.team)}" ${drvClick(champ.id)}>
                ${faceImg(faceOf(champ.id), 'cmp-avatar')}
                <div class="champ-text"><div class="champ-label">${d.finished ? '드라이버 챔피언' : '드라이버 선두'}</div>
                <div class="champ-name">${name(champ)}</div>
                <div class="champ-meta">${teamLink(champ.team)} · ${trendNum(champ.points)}점 · ${champ.wins}승${second ? ` · 2위와 ${trendNum(champ.points - second.points)}점 차` : ''}</div></div>
            </div>
            ${team ? `<div class="champ" style="--team:${teamColor(team.name)}">${teamBadge(team.name, 'lg')}
                <div class="champ-text"><div class="champ-label">${d.finished ? '컨스트럭터 챔피언' : '컨스트럭터 선두'}</div>
                <div class="champ-name">${teamLink(team.name)}</div><div class="champ-meta">${trendNum(team.points)}점</div></div></div>` : ''}
        </div>
        <div class="fact-grid rc-facts">
            ${fact('치른 경기', `레이스 ${d.races}회`, d.sprints ? `스프린트 ${d.sprints}회` : '스프린트 없음')}
            ${fact('우승자', `${d.winners}명`, `포디움에 오른 드라이버 ${d.podium_drivers}명`)}
            ${fact('완주율', d.finish_rate === null ? '-' : d.finish_rate + '%', `점수를 얻은 드라이버 ${d.scorers}명`)}
        </div>
    </div>
    ${moments.length ? `<div class="card"><h2>인상적인 순간</h2><div class="fact-grid rc-facts">${moments.join('')}</div></div>` : ''}
    <div class="card"><h2>기록 순위</h2><div class="rc-boards">
        ${recapBoard('우승', b.wins, '회')}${recapBoard('포디움', b.podiums, '회')}
        ${recapBoard('1번 그리드 출발', b.poles, '회')}${recapBoard('패스티스트 랩', b.fastest, '회')}
        ${recapBoard('순위 상승', b.gained, '계단', '완주한 레이스에서 그리드보다 올라온 계단의 합')}
        ${recapBoard('득점한 레이스', b.scored, '회')}${recapBoard('미완주', b.retired, '회')}
    </div></div>
    <div class="card"><h2>팀 동료 맞대결</h2>
        <p class="muted scn-note">팀마다 가장 많이 출전한 두 드라이버가 함께 나온 레이스만 비교합니다.</p>
        <div class="rc-h2hs">${d.teammates.map(recapH2h).join('')}</div></div>`;
}
