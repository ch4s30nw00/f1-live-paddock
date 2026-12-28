// 경기 결과 탭: 연도 선택 → GP 목록 → 세션별 결과
let resultsLoaded = false;
// 연도 목록은 /api/season 이 준다(applySeason). 아래는 그 전에 잠깐 쓰는 기본값.
let RES_YEARS = [];
for (let y = new Date().getFullYear(); y >= 2022; y--) RES_YEARS.push(y);
let resYear = RES_YEARS[0];
let curGp = null, curSess = null;
let curGpKey = null;   // curGp 가 어느 그랑프리인지("연도_라운드") — 세션만 바꿀 때 다시 받지 않게
let resToken = 0;      // 늦게 온 응답이 그사이 바뀐 화면을 덮어쓰지 않게
const resCache = {};   // year -> GP 목록
const gpCache = {};    // "year_round" -> 상세(완료된 주말만)
const SESS_ORDER = ['fp1', 'fp2', 'fp3', 'sprint_quali', 'sprint', 'qualifying', 'race'];
const SESS_LABEL = { fp1: 'FP1', fp2: 'FP2', fp3: 'FP3', sprint_quali: '스프린트 퀄리',
                     sprint: '스프린트', qualifying: '퀄리파잉', race: '레이스' };

function renderYearChips() {
    document.getElementById('year-row').innerHTML = RES_YEARS.map(y =>
        `<button class="year-chip ${y === resYear ? 'active' : ''}" data-action="pick-year" data-year="${y}">${y}</button>`).join('');
}

// 주소 #results[/연도[/라운드[/세션]]] 대로 결과 탭을 그린다
function routeResults(year, round, sess) {
    resultsLoaded = true;
    const y = Number(year), r = Number(round);
    const yearOk = Number.isInteger(y) && y >= 2022 && y <= new Date().getFullYear() + 1;
    resYear = yearOk ? y : RES_YEARS[0];          // 연도가 없는 주소(#results)는 최신 시즌
    renderYearChips();
    const list = { path: 'results/' + resYear, label: `${resYear} 경기 결과` };
    setPage(list.label);
    if (yearOk && Number.isInteger(r) && r > 0) {
        backTo = list;
        showGp(r, SESS_ORDER.includes(sess) ? sess : null);
    } else loadYearRaces();
}

// 홈: 가장 최근에 끝난 그랑프리의 결과 상위 10
const HOME_GP_ROWS = 10;

async function loadHomeGp() {
    const el = document.getElementById('home-gp');
    const year = (SEASON && SEASON.year) || new Date().getFullYear();
    try {
        if (!resCache[year] || !resCache[year].length) {
            resCache[year] = await (await fetch('/api/results/' + year)).json();
        }
        const today = new Date().toISOString().slice(0, 10);
        const done = resCache[year].filter(r => r.date && r.date <= today).reverse();   // 최신순
        // 방금 끝난 주말은 결과가 아직 안 올라왔을 수 있다 → 그 앞 라운드까지 본다
        for (const r of done.slice(0, 2)) {
            const ck = year + '_' + r.round;
            const d = gpCache[ck] || await (await fetch(`/api/results/${year}/${r.round}`)).json();
            const avail = SESS_ORDER.filter(k => ((d.sessions || {})[k] || []).length);
            if (!avail.length) continue;
            if (d.sessions.race) gpCache[ck] = d;
            const key = avail.includes('race') ? 'race' : avail[avail.length - 1];
            document.getElementById('home-gp-title').textContent = `R${d.round} · ${ko.gp(d.name)}`;
            const more = document.getElementById('home-gp-more');
            more.style.display = '';
            more.onclick = () => openGpFromHome(year, d.round);
            el.innerHTML = `<p class="home-gp-sub">${esc(ko.circuit(d.circuit))} · ${SESS_LABEL[key]} 결과 상위 ${HOME_GP_ROWS}</p>
                ${sessionTable(key, d.sessions[key].slice(0, HOME_GP_ROWS), year, { compact: true })}`;
            return;
        }
        el.innerHTML = '<p class="muted">아직 등록된 결과가 없습니다.</p>';
    } catch (e) {
        console.error("홈 최근 그랑프리 로드 실패", e);
        el.innerHTML = '<p class="muted">결과를 불러오지 못했습니다.</p>';
    }
}

// 다른 화면(홈·일정·드라이버 페이지)에서 그 그랑프리의 결과로 바로 간다
function openGpFromHome(year, round) { navigate(`results/${Number(year)}/${Number(round)}`); }

// 아래 셋은 주소만 바꾼다 — 그리는 것은 routeResults() 가 한다
// (목록에서 연도만 바꾸는 것은 같은 화면 안의 전환, 그랑프리 결과에서 누르면 목록으로 나가는 이동이다)
function pickYear(y) { navigate('results/' + Number(y), { replace: !backTo }); }
function openGp(rnd) { navigate(`results/${resYear}/${Number(rnd)}`); }
function pickSess(k) { if (curGp) navigate(`results/${resYear}/${Number(curGp.round)}/${k}`, { replace: true }); }

async function loadYearRaces() {
    const body = document.getElementById('results-body');
    const token = ++resToken, year = resYear;
    if (!resCache[year]) {
        body.innerHTML = '<p class="muted">시즌 목록 불러오는 중...</p>';
        let list;
        try {
            list = await (await fetch('/api/results/' + year)).json();
        } catch (e) {
            if (token === resToken) body.innerHTML = '<p class="muted">시즌 목록 로드 실패</p>';
            return;
        }
        resCache[year] = list;
        if (token !== resToken) return;        // 그사이 다른 화면으로 넘어갔다
    }
    renderRaces();
}

function renderRaces() {
    const races = resCache[resYear] || [];
    const body = document.getElementById('results-body');
    if (!races.length) { body.innerHTML = '<p class="muted">이 시즌의 일정을 불러오지 못했습니다.</p>'; return; }
    const now = Date.now();
    body.innerHTML = races.map(r => {
        // 주말 시작(금요일 ≈ 레이스 이틀 전)부터 클릭 허용 — 그 전엔 '예정'으로 표시
        const started = now >= new Date(r.date + 'T00:00:00Z').getTime() - 2 * 86400000;
        const ds = new Date(r.date + 'T12:00:00Z').toLocaleDateString('ko-KR', { month: '2-digit', day: '2-digit' });
        return `<div class="gp-row ${started ? '' : 'gp-future'}" ${started ? `data-action="open-gp" data-round="${r.round}"` : ''}>
            <span class="gp-round">R${r.round}</span>
            <div class="gp-name"><b>${esc(ko.gp(r.name))}</b> <span>· ${esc(ko.circuit(r.circuit))}</span>${r.has_sprint ? '<span class="sprint-badge">스프린트</span>' : ''}</div>
            <span class="gp-date">${ds}${started ? '' : ' · 예정'}</span>
        </div>`;
    }).join('');
}

async function showGp(rnd, sess) {
    const body = document.getElementById('results-body');
    const token = ++resToken, year = resYear, ck = year + '_' + rnd;
    let d = gpCache[ck] || (curGpKey === ck ? curGp : null);
    if (!d) {
        body.innerHTML = '<p class="muted">결과 불러오는 중... (첫 로드는 몇 초 걸릴 수 있어요)</p>';
        try {
            d = await (await fetch(`/api/results/${year}/${rnd}`)).json();
        } catch (e) {
            if (token === resToken) body.innerHTML = '<p class="muted">결과 로드 실패</p>';
            return;
        }
        if (d.sessions && d.sessions.race) gpCache[ck] = d;   // 완료된 주말만 프런트에도 캐시
        if (token !== resToken) return;        // 그사이 다른 화면으로 넘어갔다
    }
    const avail = SESS_ORDER.filter(k => ((d.sessions || {})[k] || []).length);
    if (!avail.length) {
        curGp = null; curGpKey = null;
        // 서버가 기록 제공처에서 못 받아 오면 이름이 빈 채로 온다 → '결과 없음' 과 구분한다
        body.innerHTML = d.name
            ? '<p class="muted">아직 등록된 결과가 없습니다. 세션 종료 후 다시 확인해주세요.</p>'
            : `<p class="muted">결과를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.</p>
               <button class="back-btn" data-action="route">다시 시도</button>`;
        return;
    }
    curGp = d; curGpKey = ck;
    // 주소에 세션이 있으면 그 세션, 없으면 레이스(아직이면 가장 최근에 끝난 세션)
    curSess = avail.includes(sess) ? sess : (avail.includes('race') ? 'race' : avail[avail.length - 1]);
    renderGp();
    if (curPath().startsWith('results')) { setPage(`${year} ${ko.gp(d.name)}`); restoreScroll(); }
}

function renderGp() {
    const d = curGp;
    const avail = SESS_ORDER.filter(k => (d.sessions[k] || []).length);
    document.getElementById('results-body').innerHTML = `
        <h3 class="gp-title">R${d.round} · ${esc(ko.gp(d.name))}<span>${esc(ko.circuit(d.circuit))}${gpDate(d.date)}</span></h3>
        <div class="session-chips">${avail.map(k =>
            `<button class="sess-chip ${k === curSess ? 'active' : ''}" data-action="pick-sess" data-sess="${k}">${SESS_LABEL[k]}</button>`).join('')}</div>
        ${sessionView(curSess, d, resYear)}`;
    lapMount();
}

function gpDate(date) {
    const t = date ? new Date(date + 'T12:00:00Z') : null;
    return t && !isNaN(t) ? ' · ' + t.toLocaleDateString('ko-KR', { year: 'numeric', month: 'long', day: 'numeric' }) : '';
}

// 세션 하나의 전체 화면: (레이스·스프린트면) 요약 → 결과표 → (레이스면) 타이어 전략
function sessionView(key, d, year) {
    const rows = d.sessions[key];
    const extra = (key === 'race' && d.race_extra) || {};   // 예전 캐시에는 race_extra 가 없다
    const isRace = key === 'race' || key === 'sprint';
    return (isRace ? raceSummary(key, rows, extra, year, d.driver_photos) : '')
        + sessionTable(key, rows, year, { extra })
        + (key === 'race' ? tyreChart(rows, extra) + lapSlot(year, d.round) : '');
}

// ----- 결과 화면 보조 -----
const lapSecs = t => {                                    // "1:18.811" → 78.811 (못 읽으면 NaN)
    const m = String(t || '').match(/^(?:(\d+):)?(\d+(?:\.\d+)?)$/);
    return m ? Number(m[1] || 0) * 60 + Number(m[2]) : NaN;
};
const isClassified = r => /^\d+$/.test(String(r.pos));    // 숫자 순위 = 완주(분류)
const drvIdOf = year => {
    // 레이스·예선 행에는 id 가 실려 온다. 프랙티스(OpenF1)는 id 가 없어 카 넘버로 순위표와
    // 맞추는데, 번호는 시즌이 다르면 다른 사람일 수 있어 순위 시즌과 같은 해에만 건다.
    const same = !!(SEASON && SEASON.year && year === SEASON.year);
    return r => r.id || (same ? (allDrivers.find(x => String(x.number) === String(r.num)) || {}).id : null);
};

const STATUS_KO = {
    'Finished': '완주', 'Retired': '리타이어', 'Disqualified': '실격', 'Excluded': '제외',
    'Did not start': '출발 못함', 'Did not qualify': '예선 탈락', 'Withdrew': '기권',
    'Not classified': '미분류', 'Accident': '사고', 'Collision': '충돌', 'Collision damage': '충돌 손상',
    'Spun off': '스핀', 'Engine': '엔진', 'Power Unit': '파워 유닛', 'Gearbox': '기어박스',
    'Hydraulics': '유압', 'Brakes': '브레이크', 'Suspension': '서스펜션', 'Electrical': '전기 계통',
    'Puncture': '펑처', 'Overheating': '과열', 'Illness': '건강 문제',
    'Fuel pressure': '연료 압력', 'Fuel system': '연료 계통', 'Fuel leak': '연료 누출',
    'Water leak': '냉각수 누출', 'Water pressure': '수압', 'Oil leak': '오일 누출', 'Oil pressure': '유압',
    'Cooling system': '냉각 계통', 'Turbo': '터보', 'ERS': 'ERS', 'Battery': '배터리', 'Clutch': '클러치',
    'Transmission': '변속기', 'Driveshaft': '구동축', 'Differential': '디퍼렌셜', 'Steering': '조향 장치',
    'Throttle': '스로틀', 'Exhaust': '배기', 'Wheel': '휠', 'Wheel nut': '휠 너트', 'Tyre': '타이어',
    'Front wing': '프런트 윙', 'Rear wing': '리어 윙', 'Undertray': '플로어', 'Vibrations': '진동',
    'Damage': '차량 손상', 'Debris': '파편', 'Mechanical': '기계 결함', 'Technical': '기술 결함',
    'DNS': '출발 못함', 'DNF': '리타이어', 'DSQ': '실격',
};

// 시간/상태 칸: 완주 시간·갭은 그대로, 랩 뒤진 차는 '+N랩', 나머지는 사유를 한글로
function raceTimeCell(r, leaderLaps) {
    const t = String(r.time || ''), st = r.status || t;
    if (/^[+\d]/.test(t) && !/lap/i.test(t)) return esc(t);
    if (st === 'Lapped' || /^\+?\d+ laps?$/i.test(st)) {
        const behind = leaderLaps - Number(r.laps);
        return behind > 0 ? `+${behind}랩` : '랩 뒤짐';
    }
    return esc(STATUS_KO[st] || st || '-');
}

// 그리드 대비 순위 변동. 피트 출발(0)과 미완주는 세지 않는다.
function gridDelta(r) {
    const g = Number(r.grid);
    if (!g || !isClassified(r)) return '';
    const d = g - Number(r.pos);
    if (d > 0) return `<span class="delta up" title="${d}계단 상승">▲${d}</span>`;
    if (d < 0) return `<span class="delta down" title="${-d}계단 하락">▼${-d}</span>`;
    return '<span class="delta same" title="변동 없음">–</span>';
}

function raceSummary(key, rows, extra, year, photos) {
    const idOf = drvIdOf(year);
    const photoOf = id => (photos && id && photos[id]) || faceOf(id);
    const name = r => drvLink(idOf(r), esc(ko.driver(r.driver)));
    const done = rows.filter(isClassified);
    const podium = done.slice(0, 3).map((r, i) => {
        const id = idOf(r);
        return `<div class="podium-row p${i + 1} ${id ? 'clickable' : ''}" ${drvClick(id)}>
            <span class="podium-pos">${i + 1}</span>
            ${faceImg(photoOf(id), 'podium-photo')}
            <div class="podium-text">
                <b>${name(r)}</b>
                <small>${teamBadge(r.team)}${teamLink(r.team)}</small>
                <span class="podium-time only-m">${esc(r.time || '')}</span>
            </div>
            <span class="podium-time m-hide">${esc(r.time || '')}</span>
        </div>`;
    }).join('');

    const facts = [];
    const fact = (label, value, sub) => facts.push(`<div class="fact"><i>${label}</i><b>${value}</b><span>${sub}</span></div>`);
    const pole = rows.find(r => String(r.grid) === '1');
    if (pole) fact(key === 'race' ? '폴 포지션' : '1번 그리드', name(pole),
                   isClassified(pole) ? `결과 ${pole.pos}위` : esc(STATUS_KO[pole.status] || pole.status || '미완주'));
    const fl = rows.find(r => r.fl_rank === 1);
    if (fl) fact('패스티스트 랩', name(fl), `${esc(fl.fl_time)}${fl.fl_lap ? ` · ${esc(String(fl.fl_lap))}랩` : ''}`);
    const mover = done.filter(r => Number(r.grid) > 0)
        .map(r => ({ r, d: Number(r.grid) - Number(r.pos) })).sort((a, b) => b.d - a.d)[0];
    if (mover && mover.d > 0) fact('최다 순위 상승', name(mover.r), `${mover.r.grid}번 그리드 → ${mover.r.pos}위 (▲${mover.d})`);
    const out = rows.length - done.length;
    fact('완주', `${done.length} / ${rows.length}대`, out ? `미완주 ${out}대` : '전원 완주');
    // 피트스톱 시간은 피트레인 진입~진출 기준(정지 시간이 아니다). 1분 넘는 값은 적기 등이라 뺀다.
    let quick = null;
    for (const [id, stops] of Object.entries(extra.pit || {})) {
        for (const p of stops) {
            const sec = Number(p.duration);
            if (sec > 0 && sec < 60 && (!quick || sec < quick.sec)) quick = { id, sec, p };
        }
    }
    if (quick) {
        const who = rows.find(r => r.id === quick.id);
        fact('가장 빠른 피트스톱', `${esc(quick.p.duration)}초`,
             `${who ? name(who) : ''}${quick.p.lap ? ` · ${quick.p.lap}랩` : ''} · 피트레인 통과 기준`);
    }
    const w = extra.weather;
    if (w && (w.air !== null || w.track !== null)) {
        fact('날씨', w.rain ? '비' : '건조',
             [w.air !== null ? `기온 ${Math.round(w.air)}°` : '', w.track !== null ? `노면 ${Math.round(w.track)}°` : ''].filter(Boolean).join(' · '));
    }
    return `<div class="result-top ${podium ? 'has-podium' : ''}">${podium ? `<div class="podium">${podium}</div>` : ''}<div class="fact-grid">${facts.join('')}</div></div>`;
}

// 타이어 전략 차트 (레이스, OpenF1 스틴트가 있을 때만). 드라이버는 결과 순서대로.
const TYRES = {
    SOFT:         { ko: '소프트',       ch: 'S', bg: '#e8002d', fg: '#ffffff' },
    MEDIUM:       { ko: '미디엄',       ch: 'M', bg: '#ffd12e', fg: '#17130a' },
    HARD:         { ko: '하드',         ch: 'H', bg: '#f0f0f0', fg: '#17130a' },
    INTERMEDIATE: { ko: '인터미디어트', ch: 'I', bg: '#43b02a', fg: '#0b1a07' },
    WET:          { ko: '웨트',         ch: 'W', bg: '#2f8fe0', fg: '#ffffff' },
};
const TYRE_UNKNOWN = { ko: '알 수 없음', ch: '?', bg: '#5a5a66', fg: '#ffffff' };

function tyreChart(rows, extra) {
    const stints = extra.stints || {};
    const list = rows.filter(r => (stints[String(r.num)] || []).length);
    if (!list.length) return '';
    const total = Math.max(...list.map(r => Math.max(...stints[String(r.num)].map(s => s.to))));
    const used = new Set();
    const body = list.map(r => {
        const ss = stints[String(r.num)], nm = ko.driver(r.driver);
        let last = 0;
        const segs = ss.map(s => {
            const t = TYRES[s.compound] || TYRE_UNKNOWN, laps = s.to - s.from + 1, share = laps / total;
            used.add(TYRES[s.compound] ? s.compound : 'UNKNOWN');
            last = s.to;
            // 글자가 구간 안에 들어갈 때만 찍는다(넘치면 잘리느니 안 찍고 툴팁·범례에 맡긴다)
            const label = share >= 0.14 ? `${t.ch} ${laps}` : share >= 0.05 ? t.ch : '';
            const tip = `${nm}\n${t.ko} · ${s.from}–${s.to}랩 (${laps}랩)\n${s.age ? `사용 ${s.age}랩 된 타이어로 시작` : '새 타이어'}`;
            return `<div class="ty-seg" tabindex="0" style="flex:${laps} 1 0; background:${t.bg}; color:${t.fg};" data-tip="${esc(tip)}" aria-label="${esc(tip.replace(/\n/g, ', '))}">${label}</div>`;
        }).join('');
        const rest = total - last;                       // 중도 탈락한 차는 남은 랩만큼 비워 둔다
        return `<div class="ty-row">
            <div class="ty-name" title="${esc(nm)}"><b>${esc(String(r.pos))}</b>${drvLink(r.id, `<span class="ty-full">${esc(nm)}</span><span class="ty-code">${esc(r.code || nm)}</span>`)}</div>
            <div class="ty-bar">${segs}${rest > 0 ? `<div style="flex:${rest} 1 0"></div>` : ''}</div>
        </div>`;
    }).join('');
    const ticks = [];
    for (let lap = 10; lap <= total * 0.88; lap += 10) ticks.push(`<span style="left:${lap / total * 100}%">${lap}</span>`);
    const legend = [...Object.keys(TYRES), 'UNKNOWN'].filter(k => used.has(k)).map(k => {
        const t = TYRES[k] || TYRE_UNKNOWN;
        return `<span><i style="background:${t.bg}"></i>${t.ko} (${t.ch})</span>`;
    }).join('');
    return `<h4 class="sub-title">타이어 전략<small>구간 너비 = 그 타이어로 달린 랩 수 · 구간이 바뀌는 곳이 피트스톱</small></h4>
        <div class="tyre-chart">
            <div class="ty-legend">${legend}</div>
            ${body}
            <div class="ty-row"><div></div><div class="ty-axis">${ticks.join('')}<span style="left:100%; transform:translateX(-100%)">${total}랩</span></div></div>
            <div class="ty-tip" id="ty-tip" role="tooltip"></div>
        </div>`;
}

function tyreTip(ev) {
    const tip = document.getElementById('ty-tip');
    if (!tip) return;
    const seg = ev && ev.target.closest ? ev.target.closest('.ty-seg') : null;
    if (!seg) { tip.style.display = 'none'; return; }
    tip.textContent = seg.dataset.tip;
    tip.style.display = 'block';
    const box = tip.parentElement.getBoundingClientRect(), r = seg.getBoundingClientRect();
    // 마우스면 커서 옆, 키보드 포커스면 구간 아래. 차트 밖으로 나가지 않게 가둔다.
    const x = (ev.clientX ? ev.clientX : r.left + r.width / 2) - box.left + 12;
    const y = (ev.clientY ? ev.clientY : r.bottom) - box.top + 14;
    tip.style.left = Math.max(0, Math.min(x, box.width - tip.offsetWidth)) + 'px';
    tip.style.top = Math.min(y, box.height - tip.offsetHeight) + 'px';
}


// 세션 결과표. opts.compact = 홈용(열을 줄인다), opts.extra = 레이스 부가 정보(피트스톱 등)
function sessionTable(key, rows, year, opts = {}) {
    const idOf = drvIdOf(year);
    const extra = opts.extra || {};
    let head, cells, cut = () => '';
    if (rows[0].q1 !== undefined) {                       // 퀄리파잉 · 스프린트 퀄리
        const Q = ['q1', 'q2', 'q3'];
        // 구간별 최고 기록(퍼플 표시)과, 각자 마지막으로 달린 구간
        const best = Q.map(k => Math.min(...rows.map(r => lapSecs(r[k])).filter(v => v > 0)));
        const seg = r => r.q3 ? 2 : r.q2 ? 1 : r.q1 ? 0 : -1;
        const qcell = (r, i) => !r[Q[i]] ? '<td class="m-hide">-</td>'
            : `<td class="m-hide${lapSecs(r[Q[i]]) === best[i] ? ' best" title="이 구간 최고 기록' : ''}">${esc(r[Q[i]])}</td>`;
        // 좁은 화면용: 세 칸을 다 보여 줄 자리가 없다 → 마지막으로 달린 구간의 기록만 (어느 구간인지는 탈락 구분선이 알려 준다)
        const lastCell = r => { const i = seg(r); return i < 0 ? '<td class="only-m-cell">-</td>'
            : `<td class="only-m-cell${lapSecs(r[Q[i]]) === best[i] ? ' best' : ''}">${esc(r[Q[i]])}</td>`; };
        const gap = r => {
            const i = seg(r);
            const d = i < 0 ? NaN : lapSecs(r[Q[i]]) - best[i];
            return d > 0.0005 ? '+' + d.toFixed(3) : '-';
        };
        const tag = key === 'sprint_quali' ? 'SQ' : 'Q';
        head = `<th>P</th><th>드라이버</th><th>팀</th><th class="m-hide">${tag}1</th><th class="m-hide">${tag}2</th><th class="m-hide">${tag}3</th><th class="only-m-cell">기록</th>${opts.compact ? '' : '<th title="마지막으로 달린 구간의 1위와의 차이">갭</th>'}`;
        cells = r => qcell(r, 0) + qcell(r, 1) + qcell(r, 2) + lastCell(r) + (opts.compact ? '' : `<td class="drv-num">${gap(r)}</td>`);
        // 탈락 구분선: 앞 줄보다 일찍 끝난 첫 줄 위에 긋는다
        cut = (r, prev) => (!opts.compact && prev && seg(r) >= 0 && seg(r) < seg(prev))
            ? `<tr class="cut-row no-link"><td colspan="8">${tag}${seg(r) + 1} 탈락</td></tr>` : '';
    } else if (key === 'race' || key === 'sprint') {      // 레이스 · 스프린트
        const leaderLaps = Math.max(...rows.map(r => Number(r.laps) || 0));
        const pit = (!opts.compact && key === 'race' && Object.keys(extra.pit || {}).length) ? extra.pit : null;
        const hasFl = !opts.compact && rows.some(r => r.fl_time);
        const pitCell = r => {
            const stops = pit[r.id] || [];
            const tip = stops.map(p => `${p.lap ? p.lap + '랩 ' : ''}${p.duration}초`).join(' · ');
            return `<td class="m-hide"${tip ? ` title="${esc(tip)}"` : ''}>${stops.length}</td>`;
        };
        const flCell = r => !r.fl_time ? '<td class="m-hide">-</td>'
            : `<td class="m-hide${r.fl_rank === 1 ? ' best' : ''}" title="${r.fl_lap ? esc(String(r.fl_lap)) + '랩' : ''}">${esc(r.fl_time)}${r.fl_rank === 1 ? '<span class="fl-tag">FL</span>' : ''}</td>`;
        head = `<th>P</th><th>드라이버</th><th>팀</th><th class="m-hide">그리드</th><th class="m-hide">랩</th><th>시간/상태</th>${pit ? '<th class="m-hide" title="피트스톱 횟수">피트</th>' : ''}${hasFl ? '<th class="m-hide">베스트 랩</th>' : ''}<th>포인트</th>`;
        cells = r => `<td class="m-hide">${Number(r.grid) ? r.grid : (String(r.grid) === '0' ? '피트' : '-')}${gridDelta(r)}</td><td class="m-hide">${r.laps || '-'}</td><td>${raceTimeCell(r, leaderLaps)}</td>${pit ? pitCell(r) : ''}${hasFl ? flCell(r) : ''}<td class="points">${r.points || '0'}</td>`;
    } else {                                              // 프랙티스
        head = '<th>P</th><th>드라이버</th><th>팀</th><th>베스트 랩</th><th>갭</th><th class="m-hide">랩수</th>';
        cells = r => `<td>${r.time || esc(STATUS_KO[r.status] || r.status || '-')}</td><td>${r.gap || '-'}</td><td class="m-hide">${r.laps ?? '-'}</td>`;
    }
    return `<div class="table-scroll"><table class="res-table"><thead><tr>${head}</tr></thead><tbody>` + rows.map((r, i) => `${cut(r, rows[i - 1])}
        <tr ${drvClick(idOf(r)) || 'class="no-link"'}>
            <td><span class="rank-badge">${esc(String(r.pos))}</span></td>
            <td class="drv-cell" style="font-weight:bold;">${drvLink(idOf(r), esc(ko.driver(r.driver)))} <span class="drv-num m-hide" style="font-weight:normal;">#${esc(String(r.num))}</span></td>
            <td><span class="team-cell">${teamBadge(r.team, 'sm')}<span class="m-hide">${teamLink(r.team)}</span></span></td>${cells(r)}
        </tr>`).join('') + '</tbody></table></div>';
}
