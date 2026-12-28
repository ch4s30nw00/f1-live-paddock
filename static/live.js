// 라이브 타이밍 보드: 드라이버 메타(약칭·팀컬러)를 저장해두고 프레임마다 갱신
let driverMeta = {};
// 보기 소스 선택 상태 (다시보기 전용 — 최근 GP 레이스)
let uiSel = null;          // 현재 선택된 녹화 세션키
let userPicked = false;    // 사용자가 직접 골랐는지(자동선택 억제)
let recordings = [];       // /api/recordings 목록

// 표를 0.5초마다 다시 그린다 → 이름을 누르는 사이에 그 칸이 사라지지 않게, 누르고 있는 동안은 멈춘다
let boardPress = false;
window.addEventListener('pointerdown', e => { boardPress = !!(e.target.closest && e.target.closest('#board-body a')); });
for (const ev of ['pointerup', 'pointercancel']) window.addEventListener(ev, () => setTimeout(() => { boardPress = false; }, 0));

// 보드에는 약자만 온다. 순위 시즌의 약자와 맞을 때만 드라이버 화면으로 잇는다
function drvIdOfCode(code) { return (((trendData || {}).drivers || []).find(d => d.code === code) || {}).id || ''; }

function renderLiveBoard(cars) {
    if (boardPress) return;
    const body = document.getElementById('board-body');
    // 텔레메트리(속도·RPM·기어)가 전혀 없는 소스(no-auth 라이브 등)면 그 열들을 숨김
    const hasTelemetry = cars.some(c => (c.speed || 0) > 0 || (c.rpm || 0) > 0);
    document.getElementById('timing-table').classList.toggle('no-telem', !hasTelemetry);
    const seg = (s) => `<span class="seg ${s || ''}"></span>`;
    obDrivers(cars);
    body.innerHTML = cars.map(c => {
        const m = driverMeta[c.num] || { acronym: '#' + c.num, team: '', color: '888888' };
        return `
            <tr data-num="${Number(c.num)}" class="${ob.on && String(c.num) === ob.num ? 'ob-sel' : ''}">
                <td class="pos-num">${c.pos ?? '-'}</td>
                <td><div class="drv"><span class="team-bar" style="background:#${m.color}"></span>${drvLink(drvIdOfCode(m.acronym), esc(m.acronym))}</div></td>
                <td class="gap-col">${c.gap}</td>
                <td class="int-col">${c.int}</td>
                <td class="spd">${c.speed}<small> km/h</small></td>
                <td class="rpm-col">${c.rpm.toLocaleString()}</td>
                <td class="gear-col">${c.gear || '-'}</td>
                <td><div class="sectors">${seg(c.s1)}${seg(c.s2)}${seg(c.s3)}</div></td>
            </tr>`;
    }).join('');
}

// ---- 서킷 맵: 캔버스에 트랙 외곽선 + 드라이버 위치 점을 그린다 --------
//  · 다시보기: 리플레이 파일의 track(외곽선)과 각 차의 x/y를 사용
//  · 라이브: 외곽선이 없으므로 차들이 지나간 궤적을 쌓아 트랙을 그린다
//  · 프레임 사이(step)에는 점을 선형 보간해 부드럽게 움직인다
const tmap = {
    ctx: null, track: null, trails: {}, dots: {}, bounds: null,
    raf: null, visible: false,
};

function tmapInit() {
    const cv = document.getElementById('trackmap');
    tmap.ctx = cv.getContext('2d');
    new ResizeObserver(tmapResize).observe(document.getElementById('trackmap-wrap'));
    tmapResize();
}

function tmapResize() {
    const wrap = document.getElementById('trackmap-wrap');
    const cv = document.getElementById('trackmap');
    const dpr = window.devicePixelRatio || 1;
    cv.width = Math.max(1, Math.round(wrap.clientWidth * dpr));
    cv.height = Math.max(1, Math.round(wrap.clientHeight * dpr));
}

// 소스를 바꿀 때(다시보기 선택·라이브 진입) 맵 상태 초기화
function tmapReset(track) {
    tmap.track = (track && track.length >= 10) ? track : null;
    tmap.trails = {};
    tmap.dots = {};
    tmap.bounds = tmap.track ? tmapCalcBounds(tmap.track) : null;
    tmapShow(false);   // 좌표 있는 첫 프레임이 오면 다시 켠다
}

function tmapCalcBounds(pts) {
    let minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
    for (const p of pts) {
        if (p[0] < minx) minx = p[0];
        if (p[0] > maxx) maxx = p[0];
        if (p[1] < miny) miny = p[1];
        if (p[1] > maxy) maxy = p[1];
    }
    // 표본이 몇 개뿐일 때 과도한 확대 방지 (좌표 단위는 0.1m)
    if (maxx - minx < 500) { minx -= 250; maxx += 250; }
    if (maxy - miny < 500) { miny -= 250; maxy += 250; }
    return { minx, miny, maxx, maxy };
}

function tmapShow(on) {
    const wrap = document.getElementById('trackmap-wrap');
    if (tmap.visible === on && wrap.style.display === (on ? '' : 'none')) return;
    wrap.style.display = on ? '' : 'none';
    tmap.visible = on;
    if (on) {
        tmapResize();
        if (!tmap.raf) tmap.raf = requestAnimationFrame(tmapDraw);
    }
}

// 새 프레임 수신: 각 점의 목표 좌표를 갱신 (dur초 동안 보간 이동)
function tmapUpdate(cars, dur) {
    const now = performance.now();
    let any = false;
    for (const c of cars) {
        if (c.x == null || c.y == null) continue;
        any = true;
        const m = driverMeta[c.num] || {};
        let d = tmap.dots[c.num];
        if (!d) d = tmap.dots[c.num] = { x: c.x, y: c.y };
        const cur = tmapDotPos(d, now);
        d.fx = cur[0]; d.fy = cur[1];          // 보간 시작 = 현재 표시 위치
        d.x = c.x; d.y = c.y;                  // 보간 목표 = 새 좌표
        d.t0 = now; d.dur = Math.max(50, dur * 1000);
        d.color = '#' + (m.color || '888888');
        d.acr = m.acronym || ('#' + c.num);
        d.pos = c.pos; d.num = String(c.num);
        if (!tmap.track) {                     // 외곽선 없음 → 궤적을 쌓아 트랙 형성
            const tr = tmap.trails[c.num] || (tmap.trails[c.num] = []);
            const last = tr[tr.length - 1];
            if (!last || last[0] !== c.x || last[1] !== c.y) {
                tr.push([c.x, c.y]);
                if (tr.length > 800) tr.shift();
            }
            tmap.bounds = null;                // 궤적이 자라면 범위 재계산
        }
    }
    if (any) tmapShow(true);
    else if (!tmap.track) tmapShow(false);     // 위치 데이터가 없는 소스 → 맵 숨김
}

function tmapDotPos(d, now) {
    if (d.t0 == null) return [d.x, d.y];
    const k = Math.min(1, (now - d.t0) / d.dur);
    return [d.fx + (d.x - d.fx) * k, d.fy + (d.y - d.fy) * k];
}

function tmapDraw() {
    tmap.raf = requestAnimationFrame(tmapDraw);
    if (!tmap.visible) return;
    const cv = document.getElementById('trackmap'), ctx = tmap.ctx;
    const w = cv.width, h = cv.height;
    ctx.clearRect(0, 0, w, h);

    if (!tmap.bounds) {                        // 라이브: 궤적+점으로 범위 계산
        const pts = [];
        for (const n in tmap.trails) pts.push(...tmap.trails[n]);
        for (const n in tmap.dots) pts.push([tmap.dots[n].x, tmap.dots[n].y]);
        if (pts.length < 2) return;
        tmap.bounds = tmapCalcBounds(pts);
    }
    // 좌표계 → 캔버스 변환 (비율 유지, 가운데 정렬, y축 반전)
    const b = tmap.bounds;
    const pad = Math.min(w, h) * 0.09;
    const s = Math.min((w - pad * 2) / (b.maxx - b.minx),
                       (h - pad * 2) / (b.maxy - b.miny));
    const ox = (w - (b.maxx - b.minx) * s) / 2;
    const oy = (h - (b.maxy - b.miny) * s) / 2;
    const X = x => ox + (x - b.minx) * s;
    const Y = y => h - (oy + (y - b.miny) * s);

    const lw = Math.max(6, Math.min(w, h) / 34);   // 트랙 두께(화면 크기 비례)
    ctx.lineJoin = ctx.lineCap = 'round';
    if (tmap.track) {
        ctx.beginPath();
        tmap.track.forEach((p, i) => i ? ctx.lineTo(X(p[0]), Y(p[1])) : ctx.moveTo(X(p[0]), Y(p[1])));
        ctx.closePath();
        ctx.strokeStyle = '#34353f'; ctx.lineWidth = lw; ctx.stroke();
        ctx.strokeStyle = '#53545f'; ctx.lineWidth = Math.max(1.5, lw * 0.12); ctx.stroke();
    } else {
        ctx.strokeStyle = 'rgba(130,131,145,0.25)';
        ctx.lineWidth = lw * 0.8;
        for (const n in tmap.trails) {
            const tr = tmap.trails[n];
            if (tr.length < 2) continue;
            ctx.beginPath();
            tr.forEach((p, i) => i ? ctx.lineTo(X(p[0]), Y(p[1])) : ctx.moveTo(X(p[0]), Y(p[1])));
            ctx.stroke();
        }
    }

    // 드라이버 점 + 약칭 (순위 역순으로 그려 앞 순위가 위에 오게)
    const now = performance.now();
    const r = Math.max(4, lw * 0.42);
    const fs = Math.round(Math.max(10, r * 1.9));
    ctx.font = `bold ${fs}px Arial`;
    const dots = Object.values(tmap.dots)
        .sort((a, b) => (b.pos || 99) - (a.pos || 99));
    const dot = (px, py, color) => {
        ctx.beginPath();
        ctx.arc(px, py, r, 0, Math.PI * 2);
        ctx.fillStyle = color; ctx.fill();
        ctx.lineWidth = Math.max(1, r * 0.28);
        ctx.strokeStyle = '#0f0f11'; ctx.stroke();
    };
    const under = [];                          // 먼저 그린(뒤 순위) 차들의 점과 약칭 자리
    for (const d of dots) {
        const [x, y] = tmapDotPos(d, now);
        const px = X(x), py = Y(y);
        const tx = px + r + 3, ty = py + r * 0.9;
        const box = [tx - 2, ty - fs * 0.86, tx + ctx.measureText(d.acr).width + 2, ty + fs * 0.2];
        // 차가 붙어 달리면 약칭이 겹쳐 둘 다 못 읽게 된다 → 겹치는 부분만 지우고 앞 순위의 약칭을 쓴다.
        // (자리를 옮겨 피하게도 해 봤지만, 맵이 좁아 이름표가 쉴 새 없이 옮겨 다녀서 쓰지 않는다.)
        const cut = [];
        for (const o of under) {
            const c = [Math.max(box[0], o.box[0]), Math.max(box[1], o.box[1]), Math.min(box[2], o.box[2]), Math.min(box[3], o.box[3])];
            if (c[0] < c[2] && c[1] < c[3]) cut.push(c);
        }
        ctx.fillStyle = '#0b0b0d';             // 맵 바탕색 (--bg)
        for (const c of cut) ctx.fillRect(c[0], c[1], c[2] - c[0], c[3] - c[1]);
        for (const o of under)                 // 지운 자리에 다른 차의 점이 걸쳐 있었으면 다시 찍는다
            if (cut.some(c => o.px + r > c[0] && o.px - r < c[2] && o.py + r > c[1] && o.py - r < c[3])) dot(o.px, o.py, o.color);
        under.push({ px, py, color: d.color, box });

        if (ob.on && d.num === ob.num) {       // 3D 로 보고 있는 차
            ctx.beginPath(); ctx.arc(px, py, r * 1.9, 0, Math.PI * 2);
            ctx.strokeStyle = '#fff'; ctx.lineWidth = Math.max(1.5, r * 0.4); ctx.stroke();
        }
        dot(px, py, d.color);
        ctx.lineWidth = 3; ctx.strokeStyle = 'rgba(15,15,17,0.85)';
        ctx.strokeText(d.acr, tx, ty);
        ctx.fillStyle = d.color;
        ctx.fillText(d.acr, tx, ty);
    }
}

// ---- 3D 온보드: 그리기는 static/onboard3d.js 가 한다. 처음 켤 때만 불러온다 --------
const OB_CAMS = [['onboard', '온보드'], ['cockpit', '운전석'], ['face', '헬멧'], ['chase', '뒤에서'], ['front', '앞에서'], ['heli', '위에서']];
const ob = { on: false, num: null, cam: 'onboard', view: null, data: null, order: [], loading: null };

function obMsg(text) {
    const el = document.getElementById('ob-msg');
    el.hidden = !text;
    if (text) el.textContent = text;
}

function obToggle(on) {
    ob.on = on;
    for (const [id, sel] of [['view-2d', !on], ['view-3d', on]]) {
        const b = document.getElementById(id);
        b.classList.toggle('active', sel); b.setAttribute('aria-pressed', sel);
    }
    document.getElementById('ob-wrap').hidden = !on;
    document.getElementById('board-body').classList.toggle('ob-on', on);
    if (on) { obCams(); obSync(); }
    else {
        if (document.fullscreenElement) document.exitFullscreen();
        if (ob.view) ob.view.stop();
    }
    if (player.data) renderLiveBoard(player.data.frames[player.idx].cars);     // 고른 줄 표시를 맞춘다
}

function obScript() {
    if (!ob.loading) ob.loading = new Promise((ok, fail) => {
        const s = document.createElement('script');
        s.src = '/static/onboard3d.js'; s.onload = ok;
        s.onerror = () => { ob.loading = null; s.remove(); fail(new Error('onboard3d.js')); };
        document.head.appendChild(s);
    });
    return ob.loading;
}

// 지금 고른 경기를 3D 화면에 맞춘다(켤 때, 경기를 바꿀 때)
async function obSync() {
    if (!ob.on) return;
    const data = player.data;
    if (!data || liveMode) {
        if (ob.view) ob.view.stop();
        ob.data = null;
        return obMsg(liveMode ? '3D 온보드는 다시보기에서 볼 수 있어요. 라이브 중에는 차 위치가 드문드문 와서 온보드로 그릴 수 없습니다.'
            : '다시보기를 고르면 3D 화면이 나옵니다.');
    }
    if (ob.data !== data) {
        obMsg('서킷을 만드는 중...');
        try {
            await obScript();
            await new Promise(r => setTimeout(r, 30));          // 안내 글이 먼저 보이게
            if (!ob.on || player.data !== data) return;
            if (!ob.view) ob.view = Onboard3D.create(document.getElementById('ob-gl'), document.getElementById('ob-hud'), {
                clock: obClock, name: d => ko.driver(d.name || d.acronym),
                lost: () => obMsg('그래픽 장치 연결이 끊겼습니다. 페이지를 새로고침해 주세요.'),
            });
        } catch (e) { console.error('3D 온보드 준비 실패', e); return obMsg('3D 화면을 불러오지 못했습니다. 잠시 후 다시 켜 주세요.'); }
        if (!ob.view) return obMsg('이 브라우저에서는 3D(WebGL2)를 쓸 수 없습니다.');
        if (!ob.view.setReplay(data)) { ob.view.stop(); return obMsg('이 다시보기에는 서킷 좌표가 없어 3D 로 볼 수 없습니다.'); }
        ob.data = data;
        if (!data.drivers[ob.num]) ob.num = null;
    }
    ob.view.setCamera(ob.cam);
    obPick(ob.num || (player.data.frames[player.idx].cars[0] || {}).num);
    obMsg('');
    ob.view.start();
}

// 재생 위치(프레임 번호, 소수). 한 칸 안에서 얼마나 지났는지는 마지막으로 그린 시각으로 센다
function obClock() {
    const step = (player.data && player.data.step) || 1;
    const k = player.playing ? Math.min(1, (performance.now() - player.at) / (step * 1000)) : 0;
    return { t: player.idx + k, playing: player.playing };
}

function obPick(num) {
    if (num == null) return;
    ob.num = String(num);
    if (ob.view) ob.view.setDriver(ob.num);
    document.querySelectorAll('#board-body tr[data-num]').forEach(tr => tr.classList.toggle('ob-sel', tr.dataset.num === ob.num));
    let sel = null;
    document.querySelectorAll('#ob-drivers .ob-drv').forEach(b => { b.classList.toggle('active', b.dataset.num === ob.num); if (b.dataset.num === ob.num) sel = b; });
    if (sel) { const box = sel.parentElement; box.scrollLeft = sel.offsetLeft - box.offsetLeft - (box.clientWidth - sel.offsetWidth) / 2; }
}
function obStep(d) {
    const i = ob.order.indexOf(ob.num), n = ob.order.length;
    if (n) obPick(ob.order[Math.min(n - 1, Math.max(0, i + d))]);
}
function obSetCam(cam) { ob.cam = cam; if (ob.view) ob.view.setCamera(cam); obCams(); }
function obCams() {
    document.getElementById('ob-cams').innerHTML = OB_CAMS.map(([id, name]) =>
        `<button class="tel-chip ${ob.cam === id ? 'active' : ''}" data-action="ob-cam" data-cam="${id}">${name}</button>`).join('');
}
function obFullscreen() {
    const el = document.getElementById('ob-wrap');
    if (document.fullscreenElement) document.exitFullscreen();
    else if (el.requestFullscreen) el.requestFullscreen().catch(() => { });
}
// 드라이버 고르기 버튼(순위 순). 순서가 바뀐 때만 다시 그린다 → 누르는 도중 버튼이 바뀌지 않게
function obDrivers(cars) {
    if (!ob.on) return;
    const order = cars.map(c => String(c.num));
    const box = document.getElementById('ob-drivers');
    if (box.childElementCount && order.join() === ob.order.join()) return;
    ob.order = order;
    // 순위가 바뀌면 버튼도 자리를 옮긴다. 보고 있던 차의 버튼이 줄 밖으로 밀려나면 다시 가운데로 데려온다
    // (사용자가 줄을 밀어 다른 차를 찾는 중이면 — 그 버튼이 이미 안 보이던 때면 — 건드리지 않는다).
    const seen = b => !!b && b.offsetLeft - box.offsetLeft >= box.scrollLeft - 2
        && b.offsetLeft - box.offsetLeft + b.offsetWidth <= box.scrollLeft + box.clientWidth + 2;
    const was = !box.childElementCount || seen(box.querySelector('.ob-drv.active'));
    box.innerHTML = order.map(n => {
        const m = driverMeta[n] || {};
        return `<button class="ob-drv ${n === ob.num ? 'active' : ''}" data-num="${Number(n)}" style="--team:#${esc(m.color || '888888')}" data-action="ob-pick" title="${esc(ko.driver(m.name || ''))}"><i></i>${esc(m.acronym || '#' + n)}</button>`;
    }).join('');
    const sel = box.querySelector('.ob-drv.active');
    if (was && sel && !seen(sel)) box.scrollLeft = sel.offsetLeft - box.offsetLeft - (box.clientWidth - sel.offsetWidth) / 2;
}
// 보드의 줄을 눌러도 그 차로 바뀐다(이름 링크는 드라이버 페이지로 간다)
document.getElementById('board-body').addEventListener('click', e => {
    const tr = e.target.closest('tr[data-num]');
    if (ob.on && tr && !e.target.closest('a')) obPick(tr.dataset.num);
});
document.addEventListener('fullscreenchange', () => {
    document.getElementById('ob-full').textContent = document.fullscreenElement ? '전체 화면 끝내기' : '전체 화면';
});

// 다시보기 로컬 플레이어 (녹화 전체를 받아 브라우저에서 재생·스크럽)
const player = { data: null, idx: 0, at: 0, timer: null, playing: false };

function fmtClock(sec) {
    sec = Math.max(0, Math.floor(sec));
    const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
    const mm = String(m).padStart(2, '0'), ss = String(s).padStart(2, '0');
    return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

function playerRenderFrame() {
    if (!player.data || !player.data.frames.length) return;
    const f = player.data.frames[player.idx];
    player.at = performance.now();
    if (f) {
        renderLiveBoard(f.cars);
        // 재생 중엔 다음 프레임까지 보간, 스크럽/일시정지 땐 바로 이동
        tmapUpdate(f.cars, player.playing ? (player.data.step || 0.5) : 0.12);
    }
    const step = player.data.step || 0.5;
    const total = (player.data.frames.length - 1) * step;
    document.getElementById('scrub').value = player.idx;
    document.getElementById('time-label').innerText = `${fmtClock(player.idx * step)} / ${fmtClock(total)}`;
    rcUpdate(player.idx * step);   // 현재 시점의 레이스 컨트롤 배너 갱신
    telDraw();                     // 텔레메트리 차트 플레이헤드 갱신
}

function playerTick() {
    if (!player.data) return;
    player.idx++;
    if (player.idx >= player.data.frames.length) player.idx = 0;   // 끝나면 처음부터 반복
    playerRenderFrame();
}

function playerPlay() {
    if (!player.data) return;
    player.playing = true;
    player.at = performance.now();
    document.getElementById('play-btn').innerHTML = ICON_PAUSE;
    if (player.timer) clearInterval(player.timer);
    player.timer = setInterval(playerTick, (player.data.step || 0.5) * 1000);
}

function playerPause() {
    player.playing = false;
    document.getElementById('play-btn').innerHTML = ICON_PLAY;
    if (player.timer) { clearInterval(player.timer); player.timer = null; }
}

function togglePlay() { player.playing ? playerPause() : playerPlay(); }

function scrubTo(v) {
    if (!player.data) return;
    player.idx = Math.min(player.data.frames.length - 1, Math.max(0, parseInt(v, 10) || 0));
    playerRenderFrame();
}

// 타이밍 보드 · 3D 온보드 키보드 단축키 (타이밍 보드 탭이 열려 있고 입력 칸 밖일 때만)
document.addEventListener('keydown', e => {
    if (confirmResolver || e.ctrlKey || e.metaKey || e.altKey) return;
    const tab = document.getElementById('tab-live');
    if (!tab || !tab.classList.contains('active')) return;
    const tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (e.target && e.target.isContentEditable)) return;

    if ((e.code === 'Space' || e.key === 'k' || e.key === 'K') && player.data && !liveMode) {
        e.preventDefault();
        togglePlay();
    } else if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && player.data && !liveMode) {
        e.preventDefault();
        const step = player.data.step || 1;
        const jump = Math.max(1, Math.round((e.shiftKey ? 15 : 5) / step));
        scrubTo(player.idx + (e.key === 'ArrowRight' ? jump : -jump));
    } else if (ob.on && e.key >= '1' && e.key <= String(OB_CAMS.length)) {
        obSetCam(OB_CAMS[Number(e.key) - 1][0]);
    } else if (ob.on && (e.key === '[' || e.key === ',')) {
        obStep(-1);
    } else if (ob.on && (e.key === ']' || e.key === '.')) {
        obStep(1);
    } else if (ob.on && (e.key === 'f' || e.key === 'F')) {
        e.preventDefault();
        obFullscreen();
    }
});

// ---- 레이스 컨트롤 배너 + 팀 라디오 ------------------------------------
const FLAG_STYLE = {   // flag 값 → [배경, 글자색, 아이콘]
    'YELLOW': ['#ffd400', '#111', ICON_FLAG], 'DOUBLE YELLOW': ['#ffd400', '#111', ICON_FLAG],
    'RED': ['#e10600', '#fff', ICON_FLAG], 'GREEN': ['#28a745', '#fff', ICON_FLAG],
    'CLEAR': ['#28a745', '#fff', ICON_FLAG], 'BLUE': ['#3671c6', '#fff', ICON_FLAG],
    'CHEQUERED': ['#e8e8e8', '#111', ICON_FLAG], 'BLACK AND WHITE': ['#e8e8e8', '#111', ICON_WARN],
};
const RC_SHOW_SEC = 30;   // 메시지 발생 후 배너를 띄워두는 시간(초)

function rcUpdate(curT) {
    const el = document.getElementById('rc-banner');
    const list = (player.data && player.data.race_control) || [];
    let m = null;
    for (const r of list) { if (r.t <= curT) m = r; else break; }
    if (!m || curT - m.t > RC_SHOW_SEC) { el.style.display = 'none'; return; }
    const isSC = /safety/i.test(m.category || '') || /SAFETY CAR|VIRTUAL/i.test(m.msg);
    let [bg, fg, icon] = FLAG_STYLE[(m.flag || '').toUpperCase()] || ['#33333c', '#ddd', ICON_INFO];
    if (isSC) { bg = '#ff8000'; fg = '#111'; icon = ICON_WARN; }
    const who = m.num && driverMeta[String(m.num)] ? ` · ${driverMeta[String(m.num)].acronym}` : '';
    el.style.background = bg; el.style.color = fg;
    el.innerHTML = `<b>${icon}${esc((m.flag || m.category || 'RACE CONTROL') + who)}</b><span>${esc(m.msg)}</span>`;
    el.style.display = '';
}

const radioAudio = { el: null };

function radioMarkersRender() {
    const wrap = document.getElementById('radio-marks');
    wrap.innerHTML = '';
    const data = player.data;
    const list = (data && data.radio) || [];
    wrap.style.display = list.length ? '' : 'none';
    if (!list.length) return;
    const total = (data.frames.length - 1) * (data.step || 0.5);
    list.forEach((r, i) => {
        const drv = (data.drivers || {})[String(r.num)] || {};
        const d = document.createElement('div');
        d.className = 'radio-mark';
        d.style.left = (r.t / total * 100).toFixed(2) + '%';
        d.style.background = '#' + (drv.color || '888888');
        d.title = `${drv.acronym || r.num} 팀 라디오 · ${fmtClock(r.t)} (클릭해서 듣기)`;
        d.onclick = () => playRadio(i);
        wrap.appendChild(d);
    });
}

function playRadio(i) {
    const r = ((player.data || {}).radio || [])[i];
    if (!r) return;
    radioStop();
    const drv = ((player.data || {}).drivers || {})[String(r.num)] || {};
    const a = new Audio(r.url);
    radioAudio.el = a;
    const st = document.getElementById('radio-status');
    st.innerHTML = `${ICON_RADIO} ${esc(drv.acronym || String(r.num))} 무전 <button class="radio-stop" data-action="radio-stop">정지</button>`;
    st.style.display = '';
    a.onended = radioStop;
    a.onerror = radioStop;
    a.play().catch(radioStop);
}

function radioStop() {
    if (radioAudio.el) { radioAudio.el.pause(); radioAudio.el = null; }
    const st = document.getElementById('radio-status');
    if (st) { st.style.display = 'none'; st.innerHTML = ''; }
}

// ---- 텔레메트리 비교 차트 -----------------------------------------------
// 리플레이 프레임에 이미 있는 드라이버별 속도/갭을 시리즈로 뽑아 캔버스에
// 직접 그린다. 시리즈 색은 팀 컬러(같은 팀이면 두 번째는 점선), 값 라벨과
// 범례로 색 없이도 구분 가능하게 한다.
const tel = { a: null, b: null, metric: 'speed', cache: {}, bound: false, hoverIdx: null };
const TEL_PAD = { l: 46, r: 62, t: 12, b: 24 };
const TEL_METRICS = {
    speed: { fmt: v => Math.round(v) + ' km/h', tick: v => String(Math.round(v)) },
    gap:   { fmt: v => v === 0 ? '리더' : '+' + v.toFixed(3) + '초', tick: v => v < 10 ? v.toFixed(1) : String(Math.round(v)) },
};

function telParseGap(g) {
    if (g === 'LEADER') return 0;
    if (typeof g !== 'string') return null;
    const m = g.match(/^\+(\d+(?:\.\d+)?)$/);
    return m ? parseFloat(m[1]) : null;      // "+1 LAP" 등 문자열 갭은 결측 처리
}

function telSeries(num, metric) {
    const key = num + ':' + metric;
    if (tel.cache[key]) return tel.cache[key];
    const frames = player.data.frames;
    const out = new Array(frames.length).fill(null);
    for (let i = 0; i < frames.length; i++) {
        const c = frames[i].cars.find(c => c.num === num);
        if (c) out[i] = metric === 'gap' ? telParseGap(c.gap) : (c.speed ?? null);
    }
    return (tel.cache[key] = out);
}

// 그래프의 가로 범위(프레임 번호). 속도는 한 랩에도 몇 번씩 오르내려 경기 전체를 한 화면에
// 그리면 색 덩어리가 된다 → 지금 재생 위치의 앞뒤 1분만. 갭은 천천히 변하므로 경기 전체.
function telRange() {
    const last = player.data.frames.length - 1;
    if (tel.metric !== 'speed') return [0, last];
    const half = Math.round(60 / (player.data.step || 0.5));
    if (last <= half * 2) return [0, last];
    const i0 = Math.max(0, Math.min(last - half * 2, player.idx - half));
    return [i0, i0 + half * 2];
}

function telInit(data) {
    const card = document.getElementById('tel-card');
    if (!data || !data.frames || data.frames.length < 20) { card.style.display = 'none'; return; }
    card.style.display = '';
    tel.cache = {}; tel.hoverIdx = null;
    const order = data.frames[data.frames.length - 1].cars.map(c => c.num);   // 최종 순위순
    const opt = n => { const d = (data.drivers || {})[String(n)] || {};
        return `<option value="${n}">${esc(d.acronym || n)} · ${esc(ko.team(d.team || ''))}</option>`; };
    const selA = document.getElementById('tel-a'), selB = document.getElementById('tel-b');
    selA.innerHTML = order.map(opt).join('');
    selB.innerHTML = order.map(opt).join('');
    tel.a = order[0]; tel.b = order.length > 1 ? order[1] : order[0];
    selA.value = tel.a; selB.value = tel.b;
    if (!tel.bound) { telBind(); tel.bound = true; }
    telDraw();
}

function telPick() {
    tel.a = parseInt(document.getElementById('tel-a').value, 10);
    tel.b = parseInt(document.getElementById('tel-b').value, 10);
    telDraw();
}

function telMetric(m) {
    tel.metric = m;
    document.getElementById('tel-m-speed').classList.toggle('active', m === 'speed');
    document.getElementById('tel-m-gap').classList.toggle('active', m === 'gap');
    telDraw();
}

function telDraw() {
    const card = document.getElementById('tel-card');
    if (card.style.display === 'none' || !player.data) return;
    const cv = document.getElementById('tel-canvas');
    const dpr = window.devicePixelRatio || 1;
    const W = cv.clientWidth, H = cv.clientHeight;
    if (!W) return;
    if (cv.width !== Math.round(W * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    const data = player.data, step = data.step || 0.5;
    const sA = telSeries(tel.a, tel.metric), sB = telSeries(tel.b, tel.metric);
    const dA = (data.drivers || {})[String(tel.a)] || {}, dB = (data.drivers || {})[String(tel.b)] || {};
    const colA = '#' + (dA.color || '3671c6');
    const colB = '#' + (dB.color || 'b6babd');
    const sameCol = colA.toLowerCase() === colB.toLowerCase();

    document.getElementById('tel-legend').innerHTML =
        `<span><span class="chip" style="background:${colA}"></span>${esc(dA.acronym || tel.a)}</span>` +
        `<span><span class="chip" style="background:${colB}"></span>${esc(dB.acronym || tel.b)}${sameCol ? ' (점선)' : ''}</span>`;

    let vmax = 0;
    for (const s of [sA, sB]) for (const v of s) if (v !== null && v > vmax) vmax = v;
    if (vmax <= 0) vmax = 1;
    vmax *= 1.06;

    const [i0, i1] = telRange();
    const px = i => TEL_PAD.l + (W - TEL_PAD.l - TEL_PAD.r) * ((i - i0) / Math.max(1, i1 - i0));
    const py = v => TEL_PAD.t + (H - TEL_PAD.t - TEL_PAD.b) * (1 - v / vmax);

    // 그리드·축 (배경으로 물러나게)
    ctx.font = '11px sans-serif'; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    for (let k = 0; k <= 4; k++) {
        const v = vmax * k / 4, y = py(v);
        ctx.strokeStyle = '#26262d'; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(TEL_PAD.l, y); ctx.lineTo(W - TEL_PAD.r, y); ctx.stroke();
        ctx.fillStyle = '#8a8a95';
        ctx.fillText(TEL_METRICS[tel.metric].tick(v), TEL_PAD.l - 8, y);
    }
    ctx.textBaseline = 'top';
    for (let k = 0; k <= 4; k++) {
        const i = Math.round(i0 + (i1 - i0) * k / 4);
        ctx.textAlign = k === 0 ? 'left' : k === 4 ? 'right' : 'center';   // 양 끝 눈금은 안쪽으로 — 오른쪽 끝은 선 이름표 자리다
        ctx.fillStyle = '#8a8a95';
        ctx.fillText(fmtClock(i * step), px(i), H - TEL_PAD.b + 7);
    }

    // 시리즈 라인 (결측 구간은 끊어서 그린다)
    const line = (s, col, dash) => {
        ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.setLineDash(dash ? [6, 4] : []);
        ctx.beginPath();
        let pen = false;
        for (let i = i0; i <= i1; i++) {
            if (s[i] === null) { pen = false; continue; }
            if (!pen) { ctx.moveTo(px(i), py(s[i])); pen = true; }
            else ctx.lineTo(px(i), py(s[i]));
        }
        ctx.stroke(); ctx.setLineDash([]);
    };
    line(sA, colA, false);
    line(sB, colB, sameCol);

    // 라인 끝 직접 라벨 (색 점 + 잉크색 약칭, 겹치면 위아래로 분리)
    const lastIdx = s => { let i = i1; while (i >= i0 && s[i] === null) i--; return i < i0 ? -1 : i; };
    const la = lastIdx(sA), lb = lastIdx(sB);
    let dyA = 0, dyB = 0;
    if (la >= 0 && lb >= 0 && Math.abs(py(sA[la]) - py(sB[lb])) < 14) {
        const aUp = py(sA[la]) <= py(sB[lb]);
        dyA = aUp ? -7 : 7; dyB = aUp ? 7 : -7;
    }
    const label = (s, li, col, acr, dy) => {
        if (li < 0) return;
        const x = px(li), y = py(s[li]) + dy;
        ctx.fillStyle = col; ctx.beginPath(); ctx.arc(x + 6, y, 3.5, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = '#ddd'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
        ctx.fillText(acr, x + 13, y);
    };
    label(sA, la, colA, dA.acronym || String(tel.a), dyA);
    label(sB, lb, colB, dB.acronym || String(tel.b), dyB);

    // 현재 재생 위치
    const xph = px(player.idx);
    ctx.strokeStyle = 'rgba(255,255,255,.35)'; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(xph, TEL_PAD.t); ctx.lineTo(xph, H - TEL_PAD.b); ctx.stroke();

    // 호버 크로스헤어 + 값 포인트 (포인트에 배경색 링을 둘러 라인과 분리)
    if (tel.hoverIdx !== null && tel.hoverIdx >= i0 && tel.hoverIdx <= i1) {
        const xi = px(tel.hoverIdx);
        ctx.strokeStyle = '#666'; ctx.setLineDash([3, 3]);
        ctx.beginPath(); ctx.moveTo(xi, TEL_PAD.t); ctx.lineTo(xi, H - TEL_PAD.b); ctx.stroke();
        ctx.setLineDash([]);
        for (const [s, col] of [[sA, colA], [sB, colB]]) {
            const v = s[tel.hoverIdx];
            if (v === null) continue;
            ctx.fillStyle = col;
            ctx.beginPath(); ctx.arc(xi, py(v), 4.5, 0, Math.PI * 2); ctx.fill();
            ctx.strokeStyle = '#17171b'; ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(xi, py(v), 5.5, 0, Math.PI * 2); ctx.stroke();
        }
    }
}

function telFrameAt(clientX) {
    const cv = document.getElementById('tel-canvas');
    const rect = cv.getBoundingClientRect();
    const [i0, i1] = telRange();
    const f = i0 + (clientX - rect.left - TEL_PAD.l) / (cv.clientWidth - TEL_PAD.l - TEL_PAD.r) * (i1 - i0);
    return Math.max(i0, Math.min(i1, Math.round(f)));
}

function telBind() {
    const cv = document.getElementById('tel-canvas');
    const tip = document.getElementById('tel-tip');
    cv.addEventListener('mousemove', e => {
        if (!player.data) return;
        const i = telFrameAt(e.clientX);
        tel.hoverIdx = i;
        const m = TEL_METRICS[tel.metric];
        const row = num => {
            const d = (player.data.drivers || {})[String(num)] || {};
            const v = telSeries(num, tel.metric)[i];
            return `<div><span class="chip" style="background:#${d.color || '888888'}"></span>${esc(d.acronym || String(num))} ${v === null ? '—' : m.fmt(v)}</div>`;
        };
        tip.innerHTML = `<div style="color:var(--text-2); margin-bottom:3px;">${fmtClock(i * (player.data.step || 0.5))}</div>` + row(tel.a) + row(tel.b);
        tip.style.display = '';
        const wrap = cv.parentElement.getBoundingClientRect();
        let tx = e.clientX - wrap.left + 14;
        if (tx > wrap.width - 160) tx = e.clientX - wrap.left - 160;
        tip.style.left = tx + 'px';
        tip.style.top = Math.max(0, e.clientY - wrap.top - 10) + 'px';
        telDraw();
    });
    cv.addEventListener('mouseleave', () => { tel.hoverIdx = null; tip.style.display = 'none'; telDraw(); });
    cv.addEventListener('click', e => { if (player.data) scrubTo(telFrameAt(e.clientX)); });
    window.addEventListener('resize', () => telDraw());
}

function stopReplayPlayer() {
    if (player.timer) { clearInterval(player.timer); player.timer = null; }
    player.data = null; player.playing = false;
    radioStop();
    radioMarkersRender();                                       // 마커 비우기
    document.getElementById('rc-banner').style.display = 'none';
    document.getElementById('tel-card').style.display = 'none';
}

async function startReplayPlayer(key) {
    try {
        const res = await fetch('/api/replay?key=' + encodeURIComponent(key));
        const data = await res.json();
        if (!data.frames || !data.frames.length) return;
        player.data = data;
        driverMeta = data.drivers || {};
        tmapReset(data.track || null);
        player.idx = 0;
        const scrub = document.getElementById('scrub');
        scrub.max = data.frames.length - 1;
        scrub.value = 0;
        radioStop();
        radioMarkersRender();      // 타임라인에 팀 라디오 마커 표시
        telInit(data);             // 텔레메트리 비교 차트 준비
        document.getElementById('live-title').innerHTML = '다시보기 · ' + esc(ko.label(data.session || ''));
        const st = document.getElementById('ws-status');
        st.innerHTML = '<span class="dot dot-blue"></span>다시보기 재생 중 · ' + esc(ko.label(data.session || ''));
        st.style.color = '#ffcc00';
        playerRenderFrame();
        playerPlay();
        obSync();
    } catch (e) { console.error("다시보기 로드 실패", e); }
}

// 라이브 수신 (F1 공식 피드 → 서버 웹소켓 /ws/f1)
let liveMode = false, liveAvailable = false, liveSession = '', liveDriverMeta = {};

function enterLive() {
    stopReplayPlayer();
    tmapReset(null);       // 라이브는 외곽선이 없음 → 궤적 누적 모드
    liveMode = true;
    uiSel = '__live__';
    const dd = document.getElementById('replay-select');
    if (dd) dd.value = '__live__';
    document.getElementById('player-bar').style.display = 'none';   // 라이브엔 스크럽 없음
    obSync();                                                       // 3D 는 다시보기 전용 → 안내로 바꾼다
    document.getElementById('live-title').innerHTML = '<span class="dot dot-live"></span>라이브 · ' + esc(ko.label(liveSession));
    const st = document.getElementById('ws-status');
    st.innerHTML = '<span class="dot dot-live"></span>LIVE · ' + esc(ko.label(liveSession));
    st.style.color = '#ff2d2d';
}

function exitLive() {
    liveMode = false;
    document.getElementById('player-bar').style.display = '';
    userPicked = false;          // 세션 종료 → 최신 다시보기 자동 재생
    loadRecordings();            // 목록 갱신 (방금 세션의 다시보기는 백필 완료 후 추가됨)
}

function connectWS() {
    let ws;
    try {
        const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
        ws = new WebSocket(proto + location.host + '/ws/f1');
    } catch (e) { return; }
    ws.onmessage = (ev) => {
        let msg;
        try { msg = JSON.parse(ev.data); } catch (e) { return; }
        if (msg.type === 'meta') {
            liveAvailable = !!msg.live;
            liveSession = msg.session || '';
            if (msg.live && msg.drivers) liveDriverMeta = msg.drivers;
            if (!msg.live) loadRecordings();       // 백필로 새 다시보기가 생겼을 수 있음
            buildDropdown();
            if (liveAvailable) autoSelect();
            else if (liveMode) exitLive();
        } else if (msg.type === 'frame') {
            if (msg.live) {
                if (!liveAvailable) {          // meta를 놓쳤어도 프레임으로 감지
                    liveAvailable = true;
                    liveSession = msg.session || liveSession;
                    buildDropdown();
                    autoSelect();
                }
                if (liveMode) {
                    driverMeta = liveDriverMeta;
                    renderLiveBoard(msg.cars || []);
                    tmapUpdate(msg.cars || [], 3.0);   // 라이브 폴링 주기만큼 보간
                }
            } else if (liveMode) {             // 라이브 종료 신호
                liveAvailable = false;
                exitLive();
            }
        }
    };
    ws.onclose = () => {
        if (liveMode) { liveAvailable = false; exitLive(); }
        setTimeout(connectWS, 5000);           // 자동 재접속
    };
    ws.onerror = () => { try { ws.close(); } catch (e) { } };
}

// 보기 소스 드롭다운 (라이브 + 최근 GP 레이스 다시보기)
function buildDropdown() {
    const sel = document.getElementById('replay-select');
    if (!sel) return;
    const liveOpt = liveAvailable
        ? `<option value="__live__">● 라이브 · ${esc(ko.label(liveSession))}</option>` : '';
    if (!recordings.length && !liveOpt) {
        sel.innerHTML = '<option disabled selected>다시보기 준비 중 (녹화 없음)</option>';
        return;
    }
    sel.innerHTML = liveOpt + recordings.map((r, i) =>
        `<option value="${esc(String(r.key))}">최근경기 ${i + 1} · ${esc(ko.label(r.session))} (${fmtClock(r.duration)})</option>`
    ).join('');
    if (uiSel) sel.value = uiSel;
}

function autoSelect() {
    if (userPicked) return;
    if (liveAvailable) {                       // 라이브가 있으면 라이브 우선
        if (!liveMode) enterLive();
        return;
    }
    if (recordings[0] && String(recordings[0].key) !== uiSel) {
        applySelection(String(recordings[0].key));
    }
}

function onSelectChange() {
    userPicked = true;
    applySelection(document.getElementById('replay-select').value);
}

function applySelection(sel) {
    if (sel === '__live__') { enterLive(); return; }
    if (liveMode) {                            // 라이브 → 다시보기 수동 전환
        liveMode = false;
        document.getElementById('player-bar').style.display = '';
    }
    uiSel = sel;
    const dd = document.getElementById('replay-select');
    if (dd) dd.value = sel;
    startReplayPlayer(sel);
}

async function loadRecordings() {
    try {
        const res = await fetch('/api/recordings');
        recordings = await res.json();
    } catch (e) { recordings = []; }
    buildDropdown();
    autoSelect();
}
