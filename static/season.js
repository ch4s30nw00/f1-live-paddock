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
