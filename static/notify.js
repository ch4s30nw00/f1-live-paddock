// ===== 세션 시작 알림 =====
// 사이트를 열어 둔 동안(다른 탭을 보고 있어도) 세션 시작 전에 브라우저 알림을 띄운다.
// 설정은 이 브라우저에만 저장한다. 사이트를 닫아 둔 때의 알림은 .ics 캘린더 내보내기가 맡는다.
const NOTI_KEY = 'f1-session-alert';
const NOTI_LEADS = [0, 10, 30, 60];                  // 시작 몇 분 전
const NOTI_MAIN = new Set(['Race', 'Qualifying', 'Sprint', 'Sprint Qualifying', 'Sprint Shootout']);
const NOTI_GRACE = 5 * 60000;                        // 시작하고 이만큼 지났으면 알리지 않는다
let notiReg = null;

function notiLoad() {
    let s = {};
    try { s = JSON.parse(localStorage.getItem(NOTI_KEY)) || {}; } catch (e) { /* 저장소를 못 쓰는 브라우저 */ }
    return { on: s.on === true, lead: NOTI_LEADS.includes(s.lead) ? s.lead : 10,
             scope: s.scope === 'all' ? 'all' : 'main', sent: Array.isArray(s.sent) ? s.sent : [] };
}
function notiSave(s) {
    try { localStorage.setItem(NOTI_KEY, JSON.stringify(s)); return true; } catch (e) { return false; }
}

// 쓸 수 없는 이유. 쓸 수 있으면 빈 문자열
function notiBlocked() {
    if (!window.isSecureContext) return '알림은 HTTPS 주소로 접속했을 때만 쓸 수 있습니다.';
    if (!('Notification' in window)) return '이 브라우저는 알림을 지원하지 않습니다. 아이폰은 홈 화면에 추가한 뒤 쓸 수 있습니다.';
    if (Notification.permission === 'denied') return '이 사이트의 알림이 차단되어 있습니다. 브라우저의 사이트 설정에서 허용해 주세요.';
    return '';
}

// 지금 알려야 할 세션 (순수 함수). sent 는 이미 알린 세션의 열쇠 목록
const notiId = s => `${s.start}|${s.name}`;
function notiDue(sessions, cfg, now) {
    return sessions.filter(s => {
        const start = new Date(s.start).getTime();
        return (cfg.scope === 'all' || NOTI_MAIN.has(s.name)) && !cfg.sent.includes(notiId(s))
            && now >= start - cfg.lead * 60000 && now < start + NOTI_GRACE;
    });
}

async function notiShow(title, body, tag) {
    const opts = { body, tag, icon: '/static/images/icon-192.png', lang: 'ko', data: { path: '/#live' } };
    try {
        if (!notiReg && 'serviceWorker' in navigator) {
            notiReg = await navigator.serviceWorker.register('/static/sw.js');
            for (let i = 0; i < 20 && !notiReg.active; i++) await new Promise(r => setTimeout(r, 100));
        }
        if (notiReg && notiReg.active) { await notiReg.showNotification(title, opts); return true; }
    } catch (e) { notiReg = null; console.warn('서비스 워커 알림 실패, 페이지 알림으로 대신', e); }
    try { new Notification(title, opts); return true; } catch (e) { return false; }
}

async function notiTick() {
    const cfg = notiLoad();
    if (!cfg.on || notiBlocked() || Notification.permission !== 'granted' || !lastSchedule) return;
    const now = Date.now(), due = notiDue(lastSchedule.upcoming || [], cfg, now);
    if (!due.length) return;
    // 먼저 적는다 — 탭을 여러 개 열어 두었을 때 겹쳐 울리지 않게(같은 tag 라 겹쳐도 하나로 합쳐진다)
    cfg.sent = [...cfg.sent, ...due.map(notiId)].slice(-30);
    notiSave(cfg);
    for (const s of due) {
        const min = Math.round((new Date(s.start).getTime() - now) / 60000);
        await notiShow(`${ko.country(s.country)} · ${ko.session(s.name)}`,
            `${min > 0 ? `${min}분 뒤 시작합니다` : '지금 시작합니다'} · ${ko.circuit(s.circuit)}`, notiId(s));
    }
}

async function notiToggle() {
    const cfg = notiLoad();
    if (cfg.on) {
        notiSave({ ...cfg, on: false });
        toast('세션 알림을 껐습니다.', 'ok');
        return renderNoti();
    }
    if (notiBlocked()) return renderNoti();
    // 허용 창은 사용자가 버튼을 눌렀을 때만 띄운다
    const answer = Notification.permission === 'granted' ? 'granted' : await Notification.requestPermission();
    if (answer !== 'granted') {
        toast('알림이 허용되지 않아 켜지 못했습니다.', 'err');
        return renderNoti();
    }
    if (!notiSave({ ...cfg, on: true })) toast('이 브라우저에는 설정을 저장할 수 없습니다.', 'err');
    else {
        toast('세션 알림을 켰습니다.', 'ok');
        notiTick();
    }
    renderNoti();
}

async function notiTest() {
    if (!await notiShow('세션 알림 시험', '알림은 이렇게 표시됩니다.', 'f1-test')) toast('알림을 띄우지 못했습니다.', 'err');
}

function notiPick(sel) {
    const cfg = notiLoad();
    if (sel.dataset.noti === 'lead') cfg.lead = Number(sel.value); else cfg.scope = sel.value;
    notiSave(cfg);
    notiTick();
}

function renderNoti() {
    const el = document.getElementById('noti-box');
    if (!el) return;
    const cfg = notiLoad(), why = notiBlocked(), on = cfg.on && !why && Notification.permission === 'granted';
    const opt = (v, text, cur) => `<option value="${v}" ${v === cur ? 'selected' : ''}>${text}</option>`;
    el.innerHTML = `<div class="noti-row">
        <button type="button" class="${on ? 'btn-ghost noti-btn' : 'btn-post'}" data-action="noti-toggle" aria-pressed="${on}" ${why ? 'disabled' : ''}>${on ? '알림 끄기' : '세션 시작 알림 켜기'}</button>
        ${on ? `<select class="tel-select" data-noti="lead" aria-label="알림 시각">${NOTI_LEADS.map(m => opt(m, m ? `${m}분 전` : '시작할 때', cfg.lead)).join('')}</select>
            <select class="tel-select" data-noti="scope" aria-label="알릴 세션">${opt('main', '퀄리파잉 · 스프린트 · 레이스', cfg.scope)}${opt('all', '모든 세션', cfg.scope)}</select>
            <button type="button" class="btn-ghost noti-btn" data-action="noti-test">시험 알림</button>` : ''}
    </div>
    <p class="muted noti-note">${why || '이 사이트를 열어 둔 동안에만 알려 줍니다(다른 탭을 보고 있어도 됩니다). 닫아 둔 때에도 받으려면 아래 캘린더 내보내기를 쓰세요.'}</p>`;
}
