// ===== 랩타임 비교 (레이스 결과 화면) =====
// 두 드라이버의 랩타임을 선으로 겹쳐 그리고, 아래에 같은 가로축으로 타이어 구간을 깐다.
// 피트·세이프티카 랩은 선에서 뺀다(그 한 점 때문에 나머지 차이가 납작해진다). 값은 짚으면 나온다.
const LAPS_FROM = 2023;        // OpenF1 데이터가 있는 첫 시즌
const lapCache = {};           // "2026_23" → 응답
const lapSel = {};             // "2026_23" → [카 번호, 카 번호]
let lapWatch = null;

const fmtLap = s => {
    if (s === null || s === undefined) return '–';
    const m = Math.floor(s / 60), r = (s - m * 60).toFixed(3);
    return m ? `${m}:${r.padStart(6, '0')}` : r;
};

// 결과 화면이 넣는 자리. 화면에 들어올 때 비로소 받는다(첫 로드는 외부 호출이라 몇 초 걸린다)
function lapSlot(year, round) {
    if (year < LAPS_FROM) return '';
    return `<h4 class="sub-title">랩타임 비교<small>두 드라이버를 골라 페이스를 비교합니다 · 아래로 갈수록 빠른 랩</small></h4>
        <div id="lap-cmp" data-key="${Number(year)}_${Number(round)}"><p class="muted">랩타임을 불러오는 중...</p></div>`;
}

function lapMount() {
    if (lapWatch) lapWatch.disconnect();
    const el = document.getElementById('lap-cmp');
    if (!el) return;
    lapWatch = new IntersectionObserver(seen => {
        if (!seen.some(x => x.isIntersecting)) return;
        lapWatch.disconnect();
        loadLaps();
    }, { rootMargin: '300px' });
    lapWatch.observe(el);
}

async function loadLaps() {
    const el = document.getElementById('lap-cmp');
    if (!el) return;
    const key = el.dataset.key, [year, round] = key.split('_');
    if (!lapCache[key]) {
        el.innerHTML = '<p class="muted">랩타임을 불러오는 중...</p>';
        try {
            const res = await fetch(`/api/results/${year}/${round}/laps`);
            if (!res.ok) throw new Error(String(res.status));
            const d = await res.json();
            if (d.drivers.length > 1) lapCache[key] = d;
            else { if (el.isConnected) el.innerHTML = '<p class="muted">이 레이스의 랩타임 기록이 없습니다.</p>'; return; }
        } catch (e) {
            if (el.isConnected) el.innerHTML = `<p class="muted">랩타임을 불러오지 못했습니다.</p>
                <button type="button" class="btn-ghost" data-action="lap-retry">다시 시도</button>`;
            return;
        }
    }
    const now = document.getElementById('lap-cmp');            // 받는 사이에 다른 경기로 넘어갔을 수 있다
    if (now && now.dataset.key === key) renderLaps();
}

// 페이스로 볼 수 있는 랩인가: 기록이 있고 출발·피트·느린 랩이 아니다
const lapClean = (p, lap) => lap > 1 && !!p.laps[lap - 1] && !p.pit.includes(lap) && !p.slow.includes(lap);

function lapPick(sel) {
    const el = document.getElementById('lap-cmp'), key = el.dataset.key, i = Number(sel.dataset.lapPick);
    const pair = lapSel[key];
    if (pair[1 - i] === sel.value) pair[1 - i] = pair[i];     // 같은 드라이버를 고르면 자리를 맞바꾼다
    pair[i] = sel.value;
    renderLaps();
    const again = document.querySelector(`[data-lap-pick="${i}"]`);
    if (again) again.focus({ preventScroll: true });
}

function renderLaps() {
    const el = document.getElementById('lap-cmp'), key = el.dataset.key, d = lapCache[key];
    if (!d) return;
    if (!lapSel[key]) lapSel[key] = [d.drivers[0].num, d.drivers[1].num];
    const pair = lapSel[key].map(n => d.drivers.find(x => x.num === n));
    const name = x => esc(ko.driver(x.name));
    const pick = i => `<label class="lap-pick s${i}"><i></i><select class="tel-select" data-lap-pick="${i}" aria-label="비교할 드라이버 ${i + 1}">${d.drivers.map(x =>
        `<option value="${esc(x.num)}" ${x === pair[i] ? 'selected' : ''}>${esc(String(x.pos))} · ${name(x)}</option>`).join('')}</select></label>`;
    const [a, b] = pair, gaps = [];
    // 각자의 평균끼리 빼면 안 된다 — 노면이 마르는 경기에서는 서로 다른 랩이 섞인다. 둘 다 정상으로 달린 랩만 본다
    for (let lap = 1; lap <= d.total; lap++) if (lapClean(a, lap) && lapClean(b, lap)) gaps.push(a.laps[lap - 1] - b.laps[lap - 1]);
    const diff = gaps.length ? gaps.reduce((x, y) => x + y, 0) / gaps.length : null;
    const verdict = diff === null ? '비교할 만한 랩이 부족합니다.'
        : Math.abs(diff) < 0.0005 ? `둘 다 정상으로 달린 ${gaps.length}랩의 평균이 같습니다.`
            : `둘 다 정상으로 달린 ${gaps.length}랩에서 <b>${name(diff < 0 ? a : b)}</b> 쪽이 랩당 평균 <b>${Math.abs(diff).toFixed(3)}초</b> 빨랐습니다.`;
    const stat = (x, i) => `<div class="lap-stat s${i}"><i></i><b>${drvLink(x.id, name(x))}</b>
        <span>평균 ${fmtLap(x.pace)}</span><span>최고 ${x.best ? `${fmtLap(x.best.time)} (${x.best.lap}랩)` : '–'}</span></div>`;
    const stints = pair.map((x, i) => x.stints.map((s, k) => {
        const t = TYRES[s.compound] || TYRE_UNKNOWN;
        return `<tr class="no-link"><td>${k ? '' : `<span class="lap-key s${i}"></span>${name(x)}`}</td>
            <td><span class="lap-tyre" style="background:${t.bg}; color:${t.fg}">${t.ch}</span><span class="m-hide">${t.ko}</span></td>
            <td class="stat-col">${s.from}–${s.to}랩</td><td>${fmtLap(s.pace)}</td></tr>`;
    }).join('')).join('');
    el.innerHTML = `<div class="lap-picks">${pick(0)}<span class="tel-vs">VS</span>${pick(1)}</div>
        <p class="lap-verdict">${verdict}</p>
        <div class="lap-stats">${stat(a, 0)}${stat(b, 1)}</div>
        <div class="trend-wrap" id="lap-plot"></div>
        <p class="muted scn-note">선이 끊긴 곳은 출발 랩, 피트에 드나든 랩, 세이프티카 등으로 평소보다 7% 넘게 느린 랩입니다. 평균에서도 뺐습니다.</p>
        ${stints ? `<details class="lap-table"><summary>타이어별 평균 페이스</summary>
            <table><thead><tr><th>드라이버</th><th>타이어</th><th class="stat-col">구간</th><th>평균</th></tr></thead><tbody>${stints}</tbody></table></details>` : ''}`;
    lapPlot(pair, d.total);
}

function lapPlot(pair, total) {
    const wrap = document.getElementById('lap-plot'), W = Math.floor(wrap.clientWidth);
    if (!W || !total) return;
    const narrow = W < 560, m = { l: narrow ? 44 : 56, r: 10, t: 10, b: 24 }, plotH = narrow ? 200 : 280;
    const ROW = 18, GAP = 6, tyreTop = m.t + plotH + 12, H = tyreTop + 2 * (ROW + GAP) + m.b;
    const pw = W - m.l - m.r, dx = pw / total;
    const x = lap => m.l + (lap - 0.5) * dx;                       // 랩 하나가 한 칸, 점은 칸 가운데
    const shown = (i, lap) => lapClean(pair[i], lap) ? pair[i].laps[lap - 1] : null;
    const all = pair.flatMap((p, i) => p.laps.map((_, k) => shown(i, k + 1)).filter(Boolean));
    if (!all.length) { wrap.innerHTML = ''; return; }
    const lo = Math.min(...all), hi = Math.max(...all);
    const step = [0.2, 0.5, 1, 2, 5, 10].find(s => (hi - lo) / s <= 6) || 20;
    const y0 = Math.floor(lo / step) * step, y1 = Math.max(Math.ceil(hi / step) * step, y0 + step);
    const y = v => m.t + plotH - (v - y0) / (y1 - y0) * plotH;

    let grid = '';
    for (let k = 0; y0 + k * step <= y1 + 1e-6; k++) {
        const v = y0 + k * step, py = y(v).toFixed(1);
        grid += `<line class="t-grid" x1="${m.l}" x2="${W - m.r}" y1="${py}" y2="${py}"/>
            <text class="t-axis" x="${m.l - 8}" y="${py}" text-anchor="end" dominant-baseline="middle">${fmtLap(v).slice(0, -2)}</text>`;
    }
    const every = [5, 10, 20].find(n => n * dx >= 34) || 20;
    let ticks = '';
    for (let lap = every; lap <= total; lap += every) ticks += `<text class="t-axis" x="${x(lap).toFixed(1)}" y="${H - 6}" text-anchor="middle">${lap}랩</text>`;

    // 이어진 랩끼리만 선으로 잇는다. 양옆이 끊긴 한 랩은 점으로 남긴다
    const lines = pair.map((p, i) => {
        let path = '', dots = '', prev = false;
        for (let lap = 1; lap <= p.laps.length; lap++) {
            const t = shown(i, lap);
            if (t === null) { prev = false; continue; }
            const at = `${x(lap).toFixed(1)} ${y(t).toFixed(1)}`;
            path += (prev ? 'L' : 'M') + at;
            if (!prev && shown(i, lap + 1) === null) dots += `<circle class="lap-dot s${i}" r="2.5" cx="${x(lap).toFixed(1)}" cy="${y(t).toFixed(1)}"/>`;
            prev = true;
        }
        return `<path class="t-line lap-line s${i}" d="${path}"/>${dots}`;
    });
    const tyres = pair.map((p, i) => {
        const top = tyreTop + i * (ROW + GAP);
        return `<text class="t-axis" x="${m.l - 8}" y="${top + ROW / 2}" text-anchor="end" dominant-baseline="middle">${esc(p.code)}</text>` + p.stints.map(s => {
            const t = TYRES[s.compound] || TYRE_UNKNOWN, w = (s.to - s.from + 1) * dx - 2;
            return w > 0 ? `<rect x="${(m.l + (s.from - 1) * dx + 1).toFixed(1)}" y="${top}" width="${w.toFixed(1)}" height="${ROW}" rx="3" fill="${t.bg}"/>
                ${w > 14 ? `<text class="lap-ch" x="${(m.l + (s.from - 1) * dx + 1 + w / 2).toFixed(1)}" y="${top + ROW / 2}" text-anchor="middle" dominant-baseline="central" fill="${t.fg}">${t.ch}</text>` : ''}` : '';
        }).join('');
    }).join('');

    wrap.innerHTML = `<svg class="trend-svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" tabindex="0"
            aria-label="${pair.map(p => esc(ko.driver(p.name))).join(', ')} 랩타임 그래프. 좌우 화살표 키로 랩을 옮겨 볼 수 있습니다.">
            ${grid}${ticks}${lines[1]}${lines[0]}${tyres}<g class="t-hover"></g></svg><div class="trend-tip lap-tip" hidden></div>`;

    const svg = wrap.querySelector('svg'), hover = svg.querySelector('.t-hover'), tip = wrap.querySelector('.trend-tip');
    tip.classList.toggle('below', narrow);
    let at = null;
    const show = lap => {
        at = Math.min(total, Math.max(1, lap));
        const px = x(at), t = pair.map(p => p.laps[at - 1] ?? null);
        hover.innerHTML = `<line class="t-cross" x1="${px.toFixed(1)}" x2="${px.toFixed(1)}" y1="${m.t}" y2="${tyreTop + 2 * ROW + GAP}"/>`
            + pair.map((p, i) => shown(i, at) === null ? '' : `<circle class="t-dot lap-dot s${i}" r="4" cx="${px.toFixed(1)}" cy="${y(t[i]).toFixed(1)}"/>`).join('');
        const rows = pair.map((p, i) => {
            const s = p.stints.find(z => z.from <= at && at <= z.to), ty = s ? (TYRES[s.compound] || TYRE_UNKNOWN) : null;
            const note = at > p.laps.length ? '기록 없음' : p.pit.includes(at) ? '피트' : at === 1 ? '출발' : p.slow.includes(at) ? '느린 랩'
                : ty ? `${ty.ko} ${at - s.from + 1 + s.age}랩째` : '';
            return `<div class="lap-tip-row s${i}"><i></i><span>${esc(ko.driver(p.name))}</span><b>${fmtLap(t[i])}</b><small>${note}</small></div>`;
        }).join('');
        const gap = t[0] && t[1] ? `<span>${(t[0] < t[1] ? esc(pair[0].code) : esc(pair[1].code))} ${Math.abs(t[0] - t[1]).toFixed(3)}초 빠름</span>` : '';
        tip.innerHTML = `<div class="trend-tip-head">${at}랩${gap}</div>${rows}`;
        tip.hidden = false;
        if (narrow) return;
        const cx = px * svg.getBoundingClientRect().width / W, tw = tip.offsetWidth;
        tip.style.left = (cx + 12 + tw > wrap.clientWidth ? Math.max(0, cx - 12 - tw) : cx + 12) + 'px';
        tip.style.top = m.t + 'px';
    };
    const hide = () => {
        at = null;
        hover.innerHTML = '';
        if (narrow) { show(total); hover.innerHTML = ''; at = null; } else tip.hidden = true;   // 좁은 화면은 자리를 비우지 않는다
    };
    hide();
    const point = e => {
        const box = svg.getBoundingClientRect();
        show(Math.ceil(((e.clientX - box.left) * W / box.width - m.l) / dx));
    };
    svg.addEventListener('pointermove', point);
    svg.addEventListener('pointerdown', point);
    svg.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') hide(); });
    svg.addEventListener('blur', hide);
    svg.addEventListener('keydown', e => {
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
            e.preventDefault();
            show(at === null ? total : at + (e.key === 'ArrowRight' ? 1 : -1));
        } else if (e.key === 'Escape') hide();
    });
}

let lapResize = null;
window.addEventListener('resize', () => {
    clearTimeout(lapResize);
    lapResize = setTimeout(() => {
        const el = document.getElementById('lap-cmp'), d = el && lapCache[el.dataset.key];
        if (d && document.getElementById('lap-plot')) lapPlot(lapSel[el.dataset.key].map(n => d.drivers.find(x => x.num === n)), d.total);
    }, 120);
});
