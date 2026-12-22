/* 3D 온보드 — 다시보기 데이터(차 위치·서킷 외곽선)를 WebGL2 로 그린다.
 *
 * 외부 라이브러리와 이미지 없이 전부 코드로 만든다. index.html 은 3D 를 처음 켤 때만 이 파일을 부른다.
 *
 *   const view = Onboard3D.create(glCanvas, hudCanvas, { clock, name });
 *   view.setReplay(data);  view.setDriver(44);  view.setCamera('onboard');  view.start();
 *
 * 핵심은 차를 (x, y) 가 아니라 '서킷을 따라간 거리 s 와 옆으로 벗어난 거리 d' 로 바꿔 움직이는 것이다.
 * 프레임은 1초 간격이라 시속 300km 면 한 칸이 80m 다. 두 좌표를 직선으로 이으면 코너를 가로질러
 * 잔디밭으로 달리지만, s 와 d 를 이으면 차가 항상 노면을 따라간다.
 *
 * 노면 폭·연석·벽·관중석·나무는 데이터에 없어서 서킷 모양을 보고 지어낸 것이다(실제 배치와 다르다).
 *
 * 좌표: 데이터는 0.1m 단위의 (x 동, y 북, z 높이). 화면은 1m 단위의 (X 동, Y 위, Z 남).
 */
(() => {
    'use strict';

    const DS = 3;               // 서킷 중심선 표본 간격(m)
    const HALF = 6.5;           // 노면 절반 폭(m)
    const KERB = 1.1;           // 연석 폭
    const WALL = 14;            // 중심선에서 벽까지(넓은 곳)
    const GRID_FRONT = 9.2, GRID_SIDE = 3;      // 첫 그리드 칸의 차 가운데에서 스타트 라인까지, 좌우로 엇갈린 폭
    const HIDE_LAT = 45;        // 이보다 멀리 벗어난 차는 그리지 않는다(차고에 들어간 차 등)

    // 재질 번호 — 조각 셰이더의 분기와 맞춘다
    const M = { MATTE: 0, ROAD: 1, KERB: 2, GROUND: 3, WALL: 4, PAINT: 5, GLOSS: 6, CROWD: 7, GLOW: 8,
                FENCE: 9, WINDOWS: 10, HELMET: 11, SHADOW: 12, PIT: 13 };

    // ---------------------------------------------------------------- 수학
    const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
    const lerp = (a, b, k) => a + (b - a) * k;
    const smooth = (a, b, v) => { const k = clamp((v - a) / (b - a), 0, 1); return k * k * (3 - 2 * k); };
    const mod = (a, n) => ((a % n) + n) % n;
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const norm = v => { const l = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0] / l, v[1] / l, v[2] / l]; };
    const add3 = (a, b, k) => [a[0] + b[0] * k, a[1] + b[1] * k, a[2] + b[2] * k];
    function mul(a, b) {                        // 열 우선 4x4 곱
        const o = new Float32Array(16);
        for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++)
            o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
        return o;
    }
    function perspective(fovy, aspect, near, far) {
        const f = 1 / Math.tan(fovy / 2), n = 1 / (near - far);
        return new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) * n, -1, 0, 0, 2 * far * near * n, 0]);
    }
    const basis = (r, u, f, p) => new Float32Array([r[0], r[1], r[2], 0, u[0], u[1], u[2], 0, f[0], f[1], f[2], 0, p[0], p[1], p[2], 1]);
    function viewOf(eye, fwd, upHint) {
        const r = norm(cross(fwd, upHint)), u = cross(r, fwd);
        const d = v => -(v[0] * eye[0] + v[1] * eye[1] + v[2] * eye[2]);
        return { r, u, m: new Float32Array([r[0], u[0], -fwd[0], 0, r[1], u[1], -fwd[1], 0, r[2], u[2], -fwd[2], 0, d(r), d(u), -d(fwd), 1]) };
    }
    // 같은 서킷은 항상 같은 풍경이 나오게 씨앗이 고정된 난수를 쓴다
    function rng(seed) {
        return () => {
            seed = (seed + 0x6D2B79F5) | 0;
            let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
            t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
            return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
        };
    }
    const hex = h => { const n = parseInt(String(h).replace('#', ''), 16) || 0x888888; return [(n >> 16) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255]; };

    // 고리 모양 배열을 이웃과 평균 내어 부드럽게
    function blurRing(a, passes) {
        const n = a.length;
        for (let p = 0; p < passes; p++) {
            const b = Float64Array.from(a);
            for (let i = 0; i < n; i++) a[i] = (b[(i + n - 1) % n] + 2 * b[i] + b[(i + 1) % n]) / 4;
        }
        return a;
    }

    // ---------------------------------------------------------------- 서킷 중심선
    // pts: [[X, Y, Z], ...] 닫힌 고리 → DS 간격 표본 + 진행 방향·오른쪽 방향·곡률
    function makeLine(pts, blur) {
        const n = pts.length, dense = [];
        for (let i = 0; i < n; i++) {           // Catmull-Rom 으로 촘촘히
            const a = pts[(i + n - 1) % n], b = pts[i], c = pts[(i + 1) % n], d = pts[(i + 2) % n];
            const steps = Math.max(2, Math.ceil(Math.hypot(c[0] - b[0], c[2] - b[2]) / 1.5));
            for (let j = 0; j < steps; j++) {
                const t = j / steps, t2 = t * t, t3 = t2 * t;
                dense.push([0, 1, 2].map(k => 0.5 * (2 * b[k] + (c[k] - a[k]) * t
                    + (2 * a[k] - 5 * b[k] + 4 * c[k] - d[k]) * t2 + (3 * b[k] - a[k] - 3 * c[k] + d[k]) * t3)));
            }
        }
        const m = dense.length, acc = new Float64Array(m + 1);
        for (let i = 0; i < m; i++) {
            const a = dense[i], b = dense[(i + 1) % m];
            acc[i + 1] = acc[i] + Math.hypot(b[0] - a[0], b[2] - a[2]);
        }
        const N = Math.max(30, Math.round(acc[m] / DS));
        const x = new Float64Array(N), y = new Float64Array(N), z = new Float64Array(N);
        for (let i = 0, j = 0; i < N; i++) {
            const s = acc[m] * i / N;
            while (acc[j + 1] < s) j++;
            const k = (s - acc[j]) / ((acc[j + 1] - acc[j]) || 1), a = dense[j], b = dense[(j + 1) % m];
            x[i] = lerp(a[0], b[0], k); y[i] = lerp(a[1], b[1], k); z[i] = lerp(a[2], b[2], k);
        }
        blurRing(x, blur); blurRing(z, blur); blurRing(y, 14);
        // 진행 방향(수평)과 곡률(+ 가 오른쪽으로 도는 코너)
        const fx = new Float64Array(N), fz = new Float64Array(N), slope = new Float64Array(N), curv = new Float64Array(N);
        let L = 0;
        for (let i = 0; i < N; i++) {
            const a = (i + N - 1) % N, b = (i + 1) % N;
            const dx = x[b] - x[a], dz = z[b] - z[a], l = Math.hypot(dx, dz) || 1;
            fx[i] = dx / l; fz[i] = dz / l; slope[i] = (y[b] - y[a]) / l;
            L += Math.hypot(x[b] - x[i], z[b] - z[i]);
        }
        const ds = L / N;
        for (let i = 0; i < N; i++) {
            const a = (i + N - 1) % N, b = (i + 1) % N;
            curv[i] = (fx[a] * fz[b] - fz[a] * fx[b]) / (2 * ds);
        }
        blurRing(curv, 6);
        return { N, L, ds, x, y, z, fx, fz, slope, curv };
    }

    // s 위치의 값들(이웃 표본 사이 보간)
    function lineAt(T, s) {
        const f = mod(s, T.L) / T.ds, i = Math.floor(f) % T.N, j = (i + 1) % T.N, k = f - Math.floor(f);
        const fx = lerp(T.fx[i], T.fx[j], k), fz = lerp(T.fz[i], T.fz[j], k), l = Math.hypot(fx, fz) || 1;
        return { i, x: lerp(T.x[i], T.x[j], k), y: lerp(T.y[i], T.y[j], k), z: lerp(T.z[i], T.z[j], k),
                 fx: fx / l, fz: fz / l, slope: lerp(T.slope[i], T.slope[j], k), curv: lerp(T.curv[i], T.curv[j], k) };
    }

    // 점 → (s, d). from 부터 count 칸만 본다(서킷이 스스로 가까워지는 곳에서 옆 길로 튀지 않게)
    function project(T, X, Z, from, count) {
        let best = Infinity, bi = 0;
        for (let c = 0; c < count; c++) {
            const i = mod(from + c, T.N), dx = X - T.x[i], dz = Z - T.z[i], q = dx * dx + dz * dz;
            if (q < best) { best = q; bi = i; }
        }
        const dx = X - T.x[bi], dz = Z - T.z[bi];
        return { s: bi * T.ds + clamp(dx * T.fx[bi] + dz * T.fz[bi], -T.ds, T.ds),
                 d: -dx * T.fz[bi] + dz * T.fx[bi], dist: Math.sqrt(best) };
    }

    // ---------------------------------------------------------------- 녹화 → 차마다 s·d·속도 배열
    function readReplay(data) {
        const src = (data.track || []).filter(p => p && p.length >= 2);
        if (src.length < 30) return null;
        let cx = 0, cy = 0, cz = 0;
        for (const p of src) { cx += p[0]; cy += p[1]; cz += p[2] || 0; }
        cx /= src.length; cy /= src.length; cz /= src.length;
        const toX = v => (v - cx) * 0.1, toZ = v => -(v - cy) * 0.1;
        const pts = [];
        for (const p of src) {
            const q = [toX(p[0]), ((p[2] || 0) - cz) * 0.1, toZ(p[1])], l = pts[pts.length - 1];
            if (!l || Math.hypot(q[0] - l[0], q[2] - l[2]) > 1.5) pts.push(q);
        }
        while (pts.length > 10) {               // 랩의 끝점이 첫 점을 지나쳤으면 잘라 고리를 깔끔히 닫는다
            const a = pts[0], b = pts[1], e = pts[pts.length - 1];
            if ((e[0] - a[0]) * (b[0] - a[0]) + (e[2] - a[2]) * (b[2] - a[2]) < 0
                && Math.hypot(e[0] - a[0], e[2] - a[2]) > 1.5) break;
            pts.pop();
        }

        const frames = data.frames, F = frames.length, step = data.step || 1, cars = {};
        for (const num in data.drivers) cars[num] = {
            num, x: new Float32Array(F).fill(NaN), z: new Float32Array(F).fill(NaN),
            s: new Float64Array(F).fill(NaN), d: new Float32Array(F).fill(NaN),
            speed: new Uint16Array(F), rpm: new Uint16Array(F), gear: new Uint8Array(F), pos: new Uint8Array(F) };
        frames.forEach((f, i) => {
            for (const c of f.cars) {
                const o = cars[c.num];
                if (!o) continue;
                if (c.x != null && c.y != null) { o.x[i] = toX(c.x); o.z[i] = toZ(c.y); }
                o.speed[i] = c.speed || 0; o.rpm[i] = c.rpm || 0; o.gear[i] = c.gear || 0; o.pos[i] = c.pos || 0;
            }
        });
        const list = Object.values(cars);

        const place = T => {
            const reach = Math.ceil(110 * step / T.ds), back = Math.ceil(25 / T.ds);
            for (const o of list) {
                let last = null;
                for (let i = 0; i < F; i++) {
                    if (Number.isNaN(o.x[i])) { last = null; continue; }
                    let p = last ? project(T, o.x[i], o.z[i], Math.floor(mod(last.s, T.L) / T.ds) - back, back + reach) : null;
                    if (!p || p.dist > HIDE_LAT) p = project(T, o.x[i], o.z[i], 0, T.N);
                    // 바퀴 수를 이어서 센다. 첫 값은 스타트 라인 앞이면 음수(그리드)
                    let ds = p.s - (last ? mod(last.s, T.L) : 0);
                    ds -= Math.round(ds / T.L) * T.L;
                    p.s = (last ? last.s : 0) + ds;
                    o.s[i] = p.s; o.d[i] = p.d; last = p;
                }
            }
        };

        // 외곽선은 한 대가 달린 '레이싱 라인'이라 코너마다 노면 가장자리에 붙어 있다.
        // 모든 차가 지나간 폭의 한가운데로 옮겨 노면 중심선으로 쓴다.
        let T = makeLine(pts, 3);
        place(T);
        const bin = 4, B = Math.ceil(T.N / bin), bag = Array.from({ length: B }, () => []);
        for (const o of list) for (let i = 1; i < F; i++)
            if (Math.abs(o.d[i]) < 9 && o.s[i] - o.s[i - 1] > 8 * step) bag[Math.floor(mod(o.s[i], T.L) / T.ds / bin) % B].push(o.d[i]);
        const shift = new Float64Array(B);
        bag.forEach((b, i) => {
            if (b.length < 12) return;
            b.sort((p, q) => p - q);
            shift[i] = clamp((b[Math.floor(b.length * 0.04)] + b[Math.floor(b.length * 0.96)]) / 2, -4, 4);
        });
        blurRing(shift, 6);
        const moved = [];
        for (let b = 0; b < B; b++) {
            const i = Math.min(T.N - 1, Math.round((b + 0.5) * bin)), d = shift[b];
            moved.push([T.x[i] - T.fz[i] * d, T.y[i], T.z[i] + T.fx[i] * d]);
        }
        // 첫 점은 스타트 라인이어야 한다 → 원래 첫 점을 새 선에 옮겨 그만큼 돌린다
        const start = [T.x[0] - T.fz[0] * shift[0], T.z[0] + T.fx[0] * shift[0]];
        T = makeLine(moved, 3);
        const turn = s => {                     // 중심선의 첫 점을 s 만큼 앞으로 옮긴다
            const off = mod(Math.round(s / T.ds), T.N);
            for (const k of ['x', 'y', 'z', 'fx', 'fz', 'slope', 'curv']) { const a = T[k]; T[k] = Float64Array.from(a, (_, i) => a[(i + off) % T.N]); }
            place(T);
        };
        turn(project(T, start[0], start[1], 0, T.N).s);
        // 위치 표본은 랩 기록보다 늦게 찍혀서 외곽선의 첫 점이 실제 라인에서 수백 m 어긋난다.
        // 레이스 출발 전이 녹화에 있으면 그리드에 선 차들로 라인을 바로잡는다.
        const still = i => list.filter(o => !Number.isNaN(o.s[i]) && o.speed[i] < 5 && Math.abs(o.s[i + 1] - o.s[i]) < 2);
        let grid = null;
        for (let i = 0; i < Math.min(15 / step, F - 2) && !grid; i++) if (still(i).length >= 10) grid = i;
        if (grid != null) {
            const spot = o => { const s = mod(o.s[grid], T.L); return s > T.L / 2 ? s - T.L : s; };
            const row = still(grid).filter(o => Math.abs(o.d[grid]) < HALF + 1).sort((a, b) => spot(b) - spot(a));
            if (row.length >= 8 && spot(row[0]) - spot(row[row.length - 1]) < 260) {
                turn(spot(row[0]) + GRID_FRONT);
                row.forEach((o, k) => { o.side = k % 2 ? GRID_SIDE : -GRID_SIDE; o.from = o.s[grid]; });
            }
        }

        // 실제로 많이 달린 자리(고무가 묻어 어두운 레이싱 라인)
        T.rubber = new Float64Array(T.N);
        const rn = new Float64Array(T.N);
        for (const o of list) for (let i = 1; i < F; i++)
            if (Math.abs(o.d[i]) < 8 && o.s[i] - o.s[i - 1] > 12 * step) {
                const j = Math.floor(mod(o.s[i], T.L) / T.ds) % T.N; T.rubber[j] += o.d[i]; rn[j]++;
            }
        for (let i = 0; i < T.N; i++) T.rubber[i] = rn[i] ? T.rubber[i] / rn[i] : 0;
        blurRing(T.rubber, 12);
        T.pit = findPit(T, list, F, step);
        return { T, cars, list, F, step, frames, drivers: data.drivers, session: data.session || '' };
    }

    // 피트레인: 스타트 라인 근처에서 노면 밖을 천천히 지나간 자리를 모으면 드러난다
    function findPit(T, list, F, step) {
        const w = 10, B = Math.ceil(T.L / w), sum = [new Float64Array(B), new Float64Array(B)], cnt = [new Float64Array(B), new Float64Array(B)];
        for (const o of list) for (let i = 1; i < F; i++) {
            const v = (o.s[i] - o.s[i - 1]) / step, a = Math.abs(o.d[i]);
            if (!(a > HALF + 2.5 && a < 40 && v > 4 && v < 35)) continue;
            const side = o.d[i] > 0 ? 1 : 0, b = Math.floor(mod(o.s[i], T.L) / w) % B;
            sum[side][b] += a; cnt[side][b]++;
        }
        const near = side => { let c = 0; for (let b = -30; b <= 30; b++) c += cnt[side][mod(b, B)]; return c; };
        const side = near(1) > near(0) ? 1 : 0;
        const walk = dir => {
            let end = 0, gap = 0;
            for (let b = 0; b < B / 3 && gap < 5; b++) { if (cnt[side][mod(b * dir, B)] >= 2) { end = b; gap = 0; } else gap++; }
            return end;
        };
        const lo = walk(-1), hi = walk(1);
        if ((lo + hi) * w < 120) return null;
        const lat = [];
        for (let b = -lo; b <= hi; b++) { const q = mod(b, B); lat.push(cnt[side][q] ? sum[side][q] / cnt[side][q] : NaN); }
        for (let i = 0; i < lat.length; i++) if (Number.isNaN(lat[i])) lat[i] = i ? lat[i - 1] : HALF + 3;
        for (let p = 0; p < 4; p++) for (let i = 1; i < lat.length - 1; i++) lat[i] = (lat[i - 1] + lat[i] * 2 + lat[i + 1]) / 4;
        return { sign: side ? 1 : -1, from: -lo * w, to: (hi + 1) * w,
                 at: s => { const f = clamp((s + lo * w) / w - 0.5, 0, lat.length - 1), i = Math.floor(f); return lerp(lat[i], lat[Math.min(i + 1, lat.length - 1)], f - i); } };
    }

    // 시각 t(프레임 번호, 소수 가능)의 차 위치. 거리는 뒤로 가지 않는 3차 보간(속도가 매끄럽게 이어진다)
    function carAt(R, o, t) {
        const i = clamp(Math.floor(t), 0, R.F - 1), j = Math.min(i + 1, R.F - 1), k = clamp(t - i, 0, 1);
        const a = o.s[i], b = o.s[j];
        if (Number.isNaN(a)) return null;
        if (Number.isNaN(b) || Math.abs(b - a) > 130 * R.step) return { s: a, d: o.d[i], v: 0 };
        const h = Math.max(i - 1, 0), g = Math.min(j + 1, R.F - 1), dl = b - a;
        const slopeOf = (p, q, span) => Number.isNaN(p) || Number.isNaN(q) || Math.abs(q - p) > 240 * R.step ? dl : (q - p) / span;
        let m0 = slopeOf(o.s[h], b, (j - h) || 1), m1 = slopeOf(a, o.s[g], (g - i) || 1);
        if (dl <= 0) m0 = m1 = 0; else { m0 = clamp(m0, 0, 3 * dl); m1 = clamp(m1, 0, 3 * dl); }
        const k2 = k * k, k3 = k2 * k;
        const s = a * (2 * k3 - 3 * k2 + 1) + m0 * (k3 - 2 * k2 + k) + b * (3 * k2 - 2 * k3) + m1 * (k3 - k2);
        const ds = a * (6 * k2 - 6 * k) + m0 * (3 * k2 - 4 * k + 1) + b * (6 * k - 6 * k2) + m1 * (3 * k2 - 2 * k);
        const e = k * k * (3 - 2 * k);
        return { s, d: lerp(o.d[i], o.d[j], e), dv: (o.d[j] - o.d[i]) * 6 * k * (1 - k), v: Math.max(0, ds) / R.step };
    }

    // ---------------------------------------------------------------- 메시 만들기
    class Mesh {
        constructor() { this.p = []; this.c = []; this.m = []; this.u = []; this.i = []; }
        v(p, c, m, u = 0, w = 0) { this.p.push(p[0], p[1], p[2]); this.c.push(c[0], c[1], c[2]); this.m.push(m); this.u.push(u, w); return this.m.length - 1; }
        tri(a, b, c) { this.i.push(a, b, c); }
        quad(a, b, c, d, col, m, uv = [[0, 0], [1, 0], [1, 1], [0, 1]]) {
            const q = [a, b, c, d].map((p, i) => this.v(p, col, m, uv[i][0], uv[i][1]));
            this.i.push(q[0], q[1], q[2], q[0], q[2], q[3]);
        }
        // 기울어진 상자: 가운데 c, 세 방향의 절반 길이 벡터
        box3(c, r, u, f, col, m) {
            const P = (a, b, d) => [0, 1, 2].map(k => c[k] + r[k] * a + u[k] * b + f[k] * d);
            const size = v => 2 * Math.hypot(v[0], v[1], v[2]);
            const W = size(r), H = size(u), D = size(f);
            const face = (a, b, d, e, w, h) => this.quad(a, b, d, e, col, m, [[0, 0], [w, 0], [w, h], [0, h]]);
            face(P(-1, -1, 1), P(1, -1, 1), P(1, 1, 1), P(-1, 1, 1), W, H); face(P(1, -1, -1), P(-1, -1, -1), P(-1, 1, -1), P(1, 1, -1), W, H);
            face(P(1, -1, 1), P(1, -1, -1), P(1, 1, -1), P(1, 1, 1), D, H); face(P(-1, -1, -1), P(-1, -1, 1), P(-1, 1, 1), P(-1, 1, -1), D, H);
            face(P(-1, 1, 1), P(1, 1, 1), P(1, 1, -1), P(-1, 1, -1), W, D); face(P(-1, -1, -1), P(1, -1, -1), P(1, -1, 1), P(-1, -1, 1), W, D);
        }
        box(x, y, z, w, h, d, col, m) { this.box3([x, y, z], [w / 2, 0, 0], [0, h / 2, 0], [0, 0, d / 2], col, m); }
        // 단면(타원에 가까운 둥근 네모)을 z 를 따라 이어 붙인 몸통. secs: [z, x, y, 폭, 높이]
        loft(secs, col, m, pow = 0.62, seg = 16) {
            const rows = secs.map(([z, x, y, w, h]) => {
                const row = [];
                for (let k = 0; k < seg; k++) {
                    const a = k / seg * Math.PI * 2, c = Math.cos(a), s = Math.sin(a);
                    row.push(this.v([x + Math.sign(c) * Math.abs(c) ** pow * w / 2, y + Math.sign(s) * Math.abs(s) ** pow * h / 2, z], col, m));
                }
                return row;
            });
            for (let r = 0; r + 1 < rows.length; r++) for (let k = 0; k < seg; k++) {
                const n = (k + 1) % seg;
                this.i.push(rows[r][k], rows[r][n], rows[r + 1][n], rows[r][k], rows[r + 1][n], rows[r + 1][k]);
            }
            for (const [row, sec] of [[rows[0], secs[0]], [rows[rows.length - 1], secs[secs.length - 1]]]) {
                const c = this.v([sec[1], sec[2], sec[0]], col, m), ring = row.map(i => this.v([this.p[i * 3], this.p[i * 3 + 1], this.p[i * 3 + 2]], col, m));
                for (let k = 0; k < seg; k++) this.i.push(c, ring[k], ring[(k + 1) % seg]);
            }
        }
        tube(path, r, col, m, seg = 8) {
            const rows = path.map((p, i) => {
                const f = norm(add3(path[Math.min(i + 1, path.length - 1)], path[Math.max(i - 1, 0)], -1));
                const a = norm(cross(f, Math.abs(f[1]) > 0.9 ? [1, 0, 0] : [0, 1, 0])), b = cross(a, f);
                return Array.from({ length: seg }, (_, k) => {
                    const t = k / seg * Math.PI * 2;
                    return this.v(add3(add3(p, a, Math.cos(t) * r), b, Math.sin(t) * r), col, m);
                });
            });
            for (let i = 0; i + 1 < rows.length; i++) for (let k = 0; k < seg; k++) {
                const n = (k + 1) % seg;
                this.i.push(rows[i][k], rows[i][n], rows[i + 1][n], rows[i][k], rows[i + 1][n], rows[i + 1][k]);
            }
        }
        ball(c, r, col, m, sx = 1, sy = 1, sz = 1) {
            const R = 10, S = 16, at = (a, b) => [c[0] + Math.sin(a) * Math.cos(b) * r * sx, c[1] + Math.cos(a) * r * sy, c[2] + Math.sin(a) * Math.sin(b) * r * sz];
            const id = [];
            for (let i = 0; i <= R; i++) for (let j = 0; j <= S; j++) id.push(this.v(at(i / R * Math.PI, j / S * Math.PI * 2), col, m, j / S, i / R));
            for (let i = 0; i < R; i++) for (let j = 0; j < S; j++) {
                const a = i * (S + 1) + j, b = a + S + 1;
                this.i.push(id[a], id[a + 1], id[b + 1], id[a], id[b + 1], id[b]);
            }
        }
        upload(gl) {
            const n = this.m.length, N = new Float32Array(n * 3), P = this.p, I = this.i;
            for (let t = 0; t < I.length; t += 3) {
                const a = I[t] * 3, b = I[t + 1] * 3, c = I[t + 2] * 3;
                const ux = P[b] - P[a], uy = P[b + 1] - P[a + 1], uz = P[b + 2] - P[a + 2];
                const vx = P[c] - P[a], vy = P[c + 1] - P[a + 1], vz = P[c + 2] - P[a + 2];
                const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
                for (const k of [a, b, c]) { N[k] += nx; N[k + 1] += ny; N[k + 2] += nz; }
            }
            const buf = new ArrayBuffer(n * 28), f = new Float32Array(buf), i8 = new Int8Array(buf), u8 = new Uint8Array(buf);
            for (let i = 0; i < n; i++) {
                const q = i * 7, l = Math.hypot(N[i * 3], N[i * 3 + 1], N[i * 3 + 2]) || 1;
                f[q] = P[i * 3]; f[q + 1] = P[i * 3 + 1]; f[q + 2] = P[i * 3 + 2];
                for (let k = 0; k < 3; k++) { i8[i * 28 + 12 + k] = N[i * 3 + k] / l * 127; u8[i * 28 + 16 + k] = clamp(this.c[i * 3 + k], 0, 1) * 255; }
                i8[i * 28 + 15] = this.m[i]; u8[i * 28 + 19] = 255;
                f[q + 5] = this.u[i * 2]; f[q + 6] = this.u[i * 2 + 1];
            }
            const vao = gl.createVertexArray(), vb = gl.createBuffer(), ib = gl.createBuffer();
            gl.bindVertexArray(vao);
            gl.bindBuffer(gl.ARRAY_BUFFER, vb); gl.bufferData(gl.ARRAY_BUFFER, buf, gl.STATIC_DRAW);
            gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ib); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(I), gl.STATIC_DRAW);
            [[0, 3, gl.FLOAT, false, 0], [1, 4, gl.BYTE, true, 12], [2, 4, gl.UNSIGNED_BYTE, true, 16], [3, 2, gl.FLOAT, false, 20]]
                .forEach(([l, s, t, nz, o]) => { gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, s, t, nz, 28, o); });
            gl.bindVertexArray(null);
            return { vao, vb, ib, count: I.length };
        }
    }

    // ---------------------------------------------------------------- F1 차 (앞이 +z, 바닥이 y=0, 원점은 축간 가운데)
    const AXLE = 1.8, WHEEL_R = 0.36;
    const WHEELS = [[-0.82, AXLE, 0.31], [0.82, AXLE, 0.31], [-0.79, -AXLE, 0.41], [0.79, -AXLE, 0.41]];

    function carMesh() {
        const g = new Mesh(), P = M.PAINT, G = M.GLOSS, W = [1, 1, 1], C = [0.07, 0.07, 0.08], K = [0.12, 0.12, 0.13];
        // 노즈~콕핏, 엔진 커버
        g.loft([[2.72, 0, 0.27, 0.13, 0.07], [2.5, 0, 0.3, 0.2, 0.13], [2.1, 0, 0.37, 0.28, 0.21], [1.7, 0, 0.44, 0.38, 0.3],
                [1.2, 0, 0.47, 0.5, 0.4], [0.7, 0, 0.47, 0.6, 0.47], [0.3, 0, 0.47, 0.72, 0.52], [-0.3, 0, 0.47, 0.76, 0.56]], W, P);
        g.loft([[-0.22, 0, 0.74, 0.3, 0.5], [-0.45, 0, 0.72, 0.36, 0.6], [-0.9, 0, 0.62, 0.44, 0.62], [-1.5, 0, 0.5, 0.36, 0.5], [-2.1, 0, 0.4, 0.16, 0.26]], W, P);
        g.loft([[-0.19, 0, 0.88, 0.2, 0.15], [-0.225, 0, 0.88, 0.2, 0.15]], [0.01, 0.01, 0.01], M.MATTE);              // 흡기구
        g.box(0, 0.8, -1.35, 0.018, 0.34, 1.1, W, P);                                                               // 상어 지느러미
        // 사이드포드
        for (const s of [-1, 1]) {
            g.loft([[0.62, s * 0.56, 0.45, 0.36, 0.3], [0.45, s * 0.58, 0.43, 0.46, 0.36], [-0.1, s * 0.57, 0.4, 0.48, 0.38],
                    [-0.8, s * 0.47, 0.34, 0.4, 0.32], [-1.5, s * 0.32, 0.27, 0.22, 0.2]], W, P);
            g.loft([[0.66, s * 0.57, 0.46, 0.3, 0.2], [0.6, s * 0.57, 0.46, 0.3, 0.2]], [0.01, 0.01, 0.01], M.MATTE);
            g.box(s * 0.62, 0.74, 0.62, 0.17, 0.09, 0.05, C, G);                                                    // 거울
            g.box(s * 0.62, 0.74, 0.592, 0.14, 0.06, 0.01, [0.55, 0.62, 0.7], G);
            g.box3([s * 0.47, 0.68, 0.6], [0.1, 0.03, 0], [0, 0.008, 0], [0, 0, 0.02], C, G);
            g.box(s * 0.36, 0.72, 0.05, 0.1, 0.07, 0.72, C, G);                                                     // 콕핏 옆 보호대
            // 서스펜션
            for (const [z, x0, y0, y1] of [[AXLE, 0.18, 0.5, 0.42], [AXLE, 0.18, 0.34, 0.26], [-AXLE, 0.12, 0.44, 0.44], [-AXLE, 0.12, 0.26, 0.24]])
                for (const dz of [-0.22, 0.2]) g.tube([[s * x0, y0, z + dz], [s * 0.7, y1, z]], 0.016, C, G, 6);
        }
        g.loft([[0.52, 0, 0.71, 0.3, 0.05], [0.2, 0, 0.735, 0.42, 0.05], [-0.18, 0, 0.745, 0.42, 0.05]], [0.015, 0.015, 0.02], M.MATTE);  // 콕핏 구멍
        // 바닥판·디퓨저
        g.box(0, 0.07, -0.45, 1.5, 0.03, 2.9, C, G);
        g.box3([0, 0.17, -2.1], [0.5, 0, 0], [0, 0.012, 0], [0, -0.09, 0.28], C, G);
        // 앞날개
        g.box3([0, 0.12, 2.6], [0.98, 0, 0], [0, 0.012, 0.002], [0, 0.012, 0.13], C, G);
        for (const s of [-1, 1]) {
            g.box3([s * 0.56, 0.17, 2.42], [0.42, 0.012, 0], [0, 0.009, 0.004], [0, -0.03, 0.09], W, P);
            g.box3([s * 0.56, 0.225, 2.27], [0.42, 0.018, 0], [0, 0.009, 0.004], [0, -0.035, 0.08], W, P);
            g.box(s * 0.985, 0.19, 2.44, 0.02, 0.24, 0.52, W, P);
            g.box(s * 0.09, 0.2, 2.5, 0.025, 0.12, 0.22, C, G);
        }
        // 뒷날개
        g.box3([0, 0.86, -2.36], [0.5, 0, 0], [0, 0.014, 0], [0, -0.02, 0.15], C, G);
        g.box3([0, 0.96, -2.5], [0.5, 0, 0], [0, 0.01, 0.004], [0, -0.055, 0.09], W, P);
        for (const s of [-1, 1]) g.box(s * 0.51, 0.72, -2.4, 0.02, 0.58, 0.46, W, P);
        g.box(0, 0.48, -2.38, 0.96, 0.02, 0.14, C, G);
        g.box(0, 0.62, -2.34, 0.05, 0.5, 0.14, C, G);
        g.box(0, 0.34, -2.52, 0.08, 0.16, 0.04, [1, 0.05, 0.03], M.GLOW);                                           // 후미등
        // 헤일로
        const ring = [];
        for (let i = 0; i <= 16; i++) { const a = i / 16 * Math.PI; ring.push([Math.cos(a) * 0.36, 0.8 + Math.sin(a) * 0.17, -0.24 + Math.sin(a) * 0.8]); }
        g.tube(ring, 0.021, K, G, 10);
        g.tube([[0, 0.965, 0.555], [0, 0.88, 0.63], [0, 0.68, 0.76]], 0.016, K, G);
        // 스티어링 휠과 장갑
        g.box3([0, 0.685, 0.44], [0.13, 0, 0], [0, 0.055, -0.02], [0, 0.004, 0.012], K, M.MATTE);
        g.box3([0, 0.705, 0.421], [0.045, 0, 0], [0, 0.022, -0.008], [0, 0.002, 0.004], [0.2, 0.9, 0.5], M.GLOW);
        g.box(0, 1.03, -0.36, 0.2, 0.05, 0.1, C, G);                                                                // T-카메라
        return g;
    }
    function helmetMesh() {
        const g = new Mesh();
        g.ball([0, 0.845, 0.0], 0.14, [1, 1, 1], M.HELMET, 0.93, 1, 1.12);
        for (const s of [-1, 1]) g.ball([s * 0.13, 0.69, 0.41], 0.042, [1, 1, 1], M.HELMET);                       // 장갑
        return g;
    }
    function wheelMesh() {                      // 축이 x, 가운데가 원점, 폭 1
        const g = new Mesh(), S = 28, T = [0.045, 0.045, 0.05];
        const ringAt = (x, r, c, m) => Array.from({ length: S }, (_, k) => { const a = k / S * Math.PI * 2; return g.v([x, Math.sin(a) * r, Math.cos(a) * r], c, m); });
        const join = (a, b) => { for (let k = 0; k < S; k++) { const n = (k + 1) % S; g.i.push(a[k], a[n], b[n], a[k], b[n], b[k]); } };
        join(ringAt(-0.42, WHEEL_R, T, M.MATTE), ringAt(0.42, WHEEL_R, T, M.MATTE));
        for (const s of [-1, 1]) {
            join(ringAt(s * 0.42, WHEEL_R, T, M.MATTE), ringAt(s * 0.5, WHEEL_R * 0.92, T, M.MATTE));
            join(ringAt(s * 0.5, WHEEL_R * 0.92, T, M.MATTE), ringAt(s * 0.5, WHEEL_R * 0.7, T, M.MATTE));
            join(ringAt(s * 0.5, WHEEL_R * 0.7, [0.75, 0.75, 0.78], M.GLOSS), ringAt(s * 0.5, WHEEL_R * 0.66, [0.75, 0.75, 0.78], M.GLOSS));
            const c = g.v([s * 0.44, 0, 0], [0.13, 0.13, 0.14], M.GLOSS);
            const rim = Array.from({ length: 20 }, (_, k) => { const a = k / 20 * Math.PI * 2, d = k % 4 < 2 ? 0.1 : 0.3; return g.v([s * 0.49, Math.sin(a) * WHEEL_R * 0.66, Math.cos(a) * WHEEL_R * 0.66], [d, d, d * 1.04], M.GLOSS); });
            for (let k = 0; k < 20; k++) g.i.push(c, rim[k], rim[(k + 1) % 20]);
        }
        return g;
    }
    function shadowMesh() {
        const g = new Mesh();
        g.quad([-1.35, 0.02, 3.1], [1.35, 0.02, 3.1], [1.35, 0.02, -2.9], [-1.35, 0.02, -2.9], [0, 0, 0], M.SHADOW, [[-1, 1], [1, 1], [1, -1], [-1, -1]]);
        return g;
    }

    // ---------------------------------------------------------------- 서킷과 주변 풍경
    const DESERT = /bahrain|saudi|qatar|emirates|abu dhabi/i, CITY = /monaco|singapore|azerbaijan|vegas|saudi/i;

    function worldMesh(R) {
        const T = R.T, N = T.N, g = new Mesh(), rand = rng(Math.round(T.L * 10));
        // 녹화에는 나라 이름만 있다. 미국은 서킷이 셋인데 6km 가 넘는 곳은 라스베이거스뿐이다
        const desert = DESERT.test(R.session), city = CITY.test(R.session) || (/united states/i.test(R.session) && T.L > 5900);
        const GROUND = desert ? [0.66, 0.56, 0.4] : [0.25, 0.4, 0.17], TARMAC = [0.36, 0.36, 0.38];
        const pit = T.pit, inPit = i => {      // 이 표본이 피트 구간이면 스타트 라인 기준 거리, 아니면 null
            if (!pit) return null;
            const s = i * T.ds, r = s > T.L / 2 ? s - T.L : s;
            return r >= pit.from && r <= pit.to ? r : null;
        };
        const at = (i, d, h) => [T.x[i] - T.fz[i] * d, T.y[i] + h, T.z[i] + T.fx[i] * d];

        // 벽까지의 거리: 옆에 다른 구간이 지나가거나 코너 안쪽이 좁으면 당긴다
        const wall = { '-1': new Float64Array(N), '1': new Float64Array(N) };
        const skip = Math.ceil(60 / T.ds);
        for (const sg of [-1, 1]) {
            const w = wall[sg];
            for (let i = 0; i < N; i++) {
                let lim = WALL;
                search: for (let d = 9; d <= 27; d += 3) {
                    const p = at(i, sg * d, 0);
                    for (let j = 0; j < N; j += 2) {
                        const gap = Math.abs(i - j);
                        if (Math.min(gap, N - gap) < skip) continue;
                        const dx = p[0] - T.x[j], dz = p[2] - T.z[j];
                        if (dx * dx + dz * dz < 64) { lim = Math.min(lim, (d + 6) / 2); break search; }
                    }
                }
                const c = T.curv[i] * sg;       // 양수면 이쪽이 코너 안쪽
                if (c > 0) lim = Math.min(lim, 0.8 / c);
                w[i] = Math.max(HALF + KERB + 0.3, lim);
            }
            const src = Float64Array.from(w);
            for (let i = 0; i < N; i++) for (let k = -5; k <= 5; k++) w[i] = Math.min(w[i], src[mod(i + k, N)]);
            blurRing(w, 8);
            if (pit && pit.sign === sg) for (let i = 0; i < N; i++) { const r = inPit(i); if (r != null) w[i] = Math.max(w[i], pit.at(r) + 4.5); }
        }

        // 코너 근처일수록 1 (연석·포장된 런오프)
        const corner = blurRing(Float64Array.from(T.curv, c => smooth(1 / 300, 1 / 120, Math.abs(c))), 40);
        const kerbOn = i => Math.abs(T.curv[i]) > 1 / 260;
        const mix = (a, b, k) => [0, 1, 2].map(q => lerp(a[q], b[q], k));

        const strip = (d0, d1, h0, h1, colOf, matOf, only) => {
            for (let i = 0; i < N; i++) {
                if (only && !only(i)) continue;
                const j = (i + 1) % N, s = i * T.ds, e = s + T.ds, c = colOf(i), c2 = colOf(j), m = matOf(i);
                const q = [g.v(at(i, d0(i), h0), c, m, d0(i), s), g.v(at(i, d1(i), h1), c, m, d1(i), s),
                           g.v(at(j, d1(j), h1), c2, m, d1(j), e), g.v(at(j, d0(j), h0), c2, m, d0(j), e)];
                g.i.push(q[0], q[1], q[2], q[0], q[2], q[3]);
            }
        };
        const K = v => () => v;
        // 노면: 색의 빨강 칸에 레이싱 라인 위치를 실어 보낸다(셰이더가 고무 자국을 그린다)
        strip(K(-HALF), K(HALF), 0, 0, i => [clamp(T.rubber[i] / 16 + 0.5, 0, 1), 0, 0], K(M.ROAD));
        for (const sg of [-1, 1]) {
            const w = wall[sg], soil = i => mix(GROUND, TARMAC, inPit(i) != null && pit.sign === sg ? 1 : corner[i] * 0.85);
            strip(K(sg * HALF), K(sg * (HALF + KERB)), 0, 0.05, i => kerbOn(i) ? [1, 1, 1] : soil(i), i => kerbOn(i) ? M.KERB : M.GROUND);
            strip(K(sg * (HALF + KERB)), i => sg * w[i], -0.02, -0.08, soil, K(M.GROUND));
            strip(i => sg * w[i], i => sg * (w[i] + 7), -0.08, -0.7, K(GROUND), K(M.GROUND));
        }

        // 가장 가까운 노면 거리(풍경을 놓을 때 쓴다)
        const nearest = (x, z) => { let b = Infinity, k = 0; for (let j = 0; j < N; j += 3) { const dx = x - T.x[j], dz = z - T.z[j], q = dx * dx + dz * dz; if (q < b) { b = q; k = j; } } return [Math.sqrt(b), k]; };
        const clear = (p, r) => nearest(p[0], p[2])[0] > r;

        // 벽과 철망. 세로 면이라 양쪽에서 보인다. 다른 구간의 노면 위에 서는 벽은 뺀다
        for (const sg of [-1, 1]) for (let i = 0; i < N; i++) {
            const j = (i + 1) % N, w = wall[sg], a = at(i, sg * w[i], 0), s = i * T.ds, e = s + T.ds;
            if (!clear(a, HALF + 0.6)) continue;
            const put = (d0, d1, lo, hi, m) => g.quad(at(i, sg * d0, lo), at(j, sg * d1, lo), at(j, sg * d1, hi), at(i, sg * d0, hi), [1, 1, 1], m, [[s, 0], [e, 0], [e, hi - lo], [s, hi - lo]]);
            const r = pit && pit.sign === sg ? inPit(i) : null;
            put(w[i], w[j], -0.7, 1.05, M.WALL);
            if (r == null) put(w[i], w[j], 1.05, 3.4, M.FENCE);
            else if (pit.at(r) > HALF + 6 && r > pit.from + 60 && r < pit.to - 60) {   // 노면과 피트레인 사이의 낮은 벽
                const m = (HALF + pit.at(r) - 3) / 2;
                put(m, m, -0.1, 1.05, M.WALL);
            }
        }
        if (pit) {                              // 피트레인 노면과 피트 건물
            const mid = i => { const r = inPit(i); return pit.sign * (r == null ? WALL : pit.at(r)); };
            strip(i => mid(i) - 3.2, i => mid(i) + 3.2, 0.0, 0.0, K([0.5, 0.5, 0.5]), K(M.PIT), i => inPit(i) != null && inPit((i + 1) % N) != null);
            for (let s = Math.max(pit.from + 90, -200); s < Math.min(pit.to - 90, 160); s += 12) {
                const q = lineAt(T, s), d = pit.sign * (pit.at(s) + 4.6 + 6), y = T.y[q.i];
                const c = [q.x - q.fz * d, y + 4, q.z + q.fx * d];
                if (Math.abs(q.curv) > 1 / 400 || !clear(c, HALF + 9)) continue;
                g.box3(c, [-q.fz * 6, 0, q.fx * 6], [0, 4.4, 0], [q.fx * 6, 0, q.fz * 6], [0.82, 0.83, 0.86], M.WINDOWS);
                const door = pit.sign * (pit.at(s) + 4.55);
                g.box3([q.x - q.fz * door, y + 1.5, q.z + q.fx * door], [-q.fz * 0.04, 0, q.fx * 0.04], [0, 1.6, 0], [q.fx * 4.6, 0, q.fz * 4.6], [0.09, 0.09, 0.1], M.GLOSS);
            }
        }

        // 스타트 라인 위의 구조물(신호등)
        {
            const q = lineAt(T, 14), r = [-q.fz, 0, q.fx], f = [q.fx, 0, q.fz], base = [q.x, q.y, q.z];
            const L0 = -Math.min(wall[-1][q.i], 11), R0 = Math.min(wall[1][q.i], 11);
            for (const d of [L0, R0]) g.box3(add3([base[0], base[1] + 3.4, base[2]], r, d), add3([0, 0, 0], r, 0.2), [0, 4, 0], add3([0, 0, 0], f, 0.2), [0.2, 0.2, 0.23], M.GLOSS);
            g.box3(add3([base[0], base[1] + 7.1, base[2]], r, (L0 + R0) / 2), add3([0, 0, 0], r, (R0 - L0) / 2), [0, 0.6, 0], add3([0, 0, 0], f, 0.35), [0.1, 0.1, 0.12], M.GLOSS);
            for (let k = -2; k <= 2; k++) g.box3(add3(add3([base[0], base[1] + 7.1, base[2]], r, k * 1.3), f, -0.38), add3([0, 0, 0], r, 0.26), [0, 0.26, 0], add3([0, 0, 0], f, 0.03), [0.35, 0.02, 0.02], M.GLOSS);
        }

        // 관중석: 스타트 직선의 피트 반대편 + 급한 코너 바깥쪽
        const stand = (s, sg, len) => {
            const q = lineAt(T, s), w = wall[sg][q.i] + 4, r = [-q.fz * sg, 0, q.fx * sg], f = [q.fx, 0, q.fz], o = [q.x, q.y, q.z];
            for (const e of [-len / 2, 0, len / 2]) for (const d of [w, w + 8, w + 16]) if (!clear(add3(add3(o, r, d), f, e), HALF + 5)) return;
            const P = (d, h, e) => { const p = add3(add3(o, r, w + d), f, e); p[1] += h; return p; };
            const a = -len / 2, b = len / 2;
            g.quad(P(0, 1.6, a), P(0, 1.6, b), P(13, 9, b), P(13, 9, a), [1, 1, 1], M.CROWD, [[0, 0], [len, 0], [len, 15], [0, 15]]);
            g.quad(P(0, -1, a), P(0, -1, b), P(0, 1.6, b), P(0, 1.6, a), [0.3, 0.32, 0.36], M.MATTE);
            g.quad(P(13, -1, a), P(13, -1, b), P(13, 12, b), P(13, 12, a), [0.42, 0.44, 0.48], M.MATTE);
            for (const e of [a, b]) g.quad(P(0, -1, e), P(13, -1, e), P(13, 9, e), P(0, 1.6, e), [0.36, 0.38, 0.42], M.MATTE);
            g.quad(P(3, 12.4, a), P(3, 12.4, b), P(13.4, 11.8, b), P(13.4, 11.8, a), [0.88, 0.89, 0.92], M.MATTE);
        };
        const opp = pit ? -pit.sign : 1;
        for (let s = -190; s <= 190; s += 48) if (Math.abs(lineAt(T, s).curv) < 1 / 500) stand(s, opp, 44);
        const peaks = [];
        for (let i = 0; i < N; i++) if (Math.abs(T.curv[i]) > 1 / 150) peaks.push(i);
        peaks.sort((a, b) => Math.abs(T.curv[b]) - Math.abs(T.curv[a]));
        const used = [];
        for (const i of peaks) {
            if (used.length >= 9) break;
            if (used.some(u => Math.min(Math.abs(u - i), N - Math.abs(u - i)) < 220 / T.ds)) continue;
            used.push(i);
            const out = T.curv[i] > 0 ? -1 : 1;
            stand((i * T.ds) - 45, out, 34); stand((i * T.ds) + 45, out, 34);
            for (let k = 1; k <= 3; k++) {      // 코너 앞 거리 표지판: 줄 수 × 50m
                const q = lineAt(T, i * T.ds - 25 - k * 50);
                if (Math.abs(q.curv) > 1 / 300) continue;
                const r = [-q.fz, 0, q.fx], f = [q.fx, 0, q.fz], c = add3([q.x, q.y + 1.5, q.z], r, out * (wall[out][q.i] - 0.7));
                g.box3(c, add3([0, 0, 0], r, 0.5), [0, 0.7, 0], add3([0, 0, 0], f, 0.03), [0.94, 0.94, 0.94], M.MATTE);
                for (let n = 0; n < k; n++) g.box3(add3([c[0], c[1] - 0.42 + n * 0.42, c[2]], f, -0.05), add3([0, 0, 0], r, 0.4), [0, 0.1, 0], add3([0, 0, 0], f, 0.02), [0.85, 0.08, 0.06], M.MATTE);
            }
        }

        // 지형: 노면 근처는 노면보다 낮게, 멀어질수록 완만한 언덕
        let x0 = Infinity, x1 = -Infinity, z0 = Infinity, z1 = -Infinity;
        for (let i = 0; i < N; i++) { x0 = Math.min(x0, T.x[i]); x1 = Math.max(x1, T.x[i]); z0 = Math.min(z0, T.z[i]); z1 = Math.max(z1, T.z[i]); }
        const PAD = 420, cell = Math.max(x1 - x0 + PAD * 2, z1 - z0 + PAD * 2) / 170;
        const groundAt = (x, z) => {
            let W = 0, H = 0, low = Infinity, near = Infinity;
            for (let j = 0; j < N; j += 5) {
                const dx = x - T.x[j], dz = z - T.z[j], q = dx * dx + dz * dz, w = 1 / (q * q + 1);
                W += w; H += w * T.y[j];
                if (q < near) near = q;
                if (q < 45 * 45 && T.y[j] < low) low = T.y[j];
            }
            const d = Math.sqrt(near), avg = H / W, hill = (Math.sin(x * 0.006 + 1.3) * Math.cos(z * 0.0051) + 0.8) * (desert ? 5 : 11) * smooth(90, 420, d);
            return [lerp((low === Infinity ? avg : low) - 0.9, avg - 0.9 + hill, smooth(30, 110, d)), d];
        };
        const nx = Math.ceil((x1 - x0 + PAD * 2) / cell), nz = Math.ceil((z1 - z0 + PAD * 2) / cell), first = g.m.length;
        for (let a = 0; a <= nz; a++) for (let b = 0; b <= nx; b++) {
            const x = x0 - PAD + b * cell, z = z0 - PAD + a * cell;
            g.v([x, groundAt(x, z)[0], z], GROUND, M.GROUND, 99, 0);
        }
        for (let a = 0; a < nz; a++) for (let b = 0; b < nx; b++) {
            const i = first + a * (nx + 1) + b;
            g.i.push(i, i + 1, i + nx + 2, i, i + nx + 2, i + nx + 1);
        }

        // 나무 또는 건물
        for (let k = 0, put = 0; k < 6000 && put < (city ? 260 : desert ? 320 : 1100); k++) {
            const i = Math.floor(rand() * N), sg = rand() < 0.5 ? -1 : 1, off = (city ? 30 : 22) + rand() ** 1.6 * 170;
            const p = at(i, sg * off, 0), [d] = nearest(p[0], p[2]);
            if (d < (city ? 27 : 20) || (pit && inPit(i) != null && sg === pit.sign && off < 50) || (inPit(i) != null && off < 40)) continue;
            const y = groundAt(p[0], p[2])[0];
            put++;
            if (city) {
                const h = 8 + rand() ** 2 * 50, w = 6 + rand() * 9, t = rand() * 0.18 + 0.55, a = rand() * 0.6 + Math.atan2(T.fz[i], T.fx[i]);
                g.box3([p[0], y + h / 2 - 1, p[2]], [Math.cos(a) * w, 0, Math.sin(a) * w], [0, h / 2, 0], [-Math.sin(a) * w * 0.7, 0, Math.cos(a) * w * 0.7], [t, t * 0.98, t * 0.94], M.WINDOWS);
                continue;
            }
            const h = (desert ? 5 : 6) + rand() * 7, t = 0.8 + rand() * 0.45, col = desert ? [0.3 * t, 0.36 * t, 0.17 * t] : [0.13 * t, 0.27 * t, 0.1 * t];
            g.box(p[0], y + h * 0.14, p[2], 0.45, h * 0.34, 0.45, [0.24, 0.17, 0.11], M.MATTE);
            for (const [b, top, r] of [[0.22, 0.75, 0.27], [0.5, 1, 0.19]]) {
                const tip = g.v([p[0], y + h * top, p[2]], col, M.MATTE), ring = [];
                for (let n = 0; n < 7; n++) { const a = n / 7 * Math.PI * 2 + k; ring.push(g.v([p[0] + Math.cos(a) * h * r, y + h * b, p[2] + Math.sin(a) * h * r], [col[0] * 0.6, col[1] * 0.6, col[2] * 0.6], M.MATTE)); }
                for (let n = 0; n < 7; n++) g.tri(tip, ring[n], ring[(n + 1) % 7]);
            }
        }
        return g;
    }

    // ---------------------------------------------------------------- 셰이더
    const VS = `#version 300 es
    layout(location=0) in vec3 aP; layout(location=1) in vec4 aN; layout(location=2) in vec4 aC; layout(location=3) in vec2 aU;
    uniform mat4 uVP, uM;
    out vec3 vW, vN, vC; out vec2 vU; flat out int vM;
    void main() {
        vec4 w = uM * vec4(aP, 1.0);
        vW = w.xyz; vN = mat3(uM) * aN.xyz; vC = aC.rgb; vU = aU; vM = int(aN.w * 127.0 + 0.5);
        gl_Position = uVP * w;
    }`;
    const FS = `#version 300 es
    precision highp float;
    in vec3 vW, vN, vC; in vec2 vU; flat in int vM;
    uniform vec3 uEye, uTeam, uHelm;
    uniform float uLap;
    out vec4 o;
    const vec3 SUN = normalize(vec3(0.45, 0.72, 0.38));
    const vec3 HAZE = vec3(0.70, 0.78, 0.87);
    float hash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
    float noise(vec2 p) {
        vec2 i = floor(p), f = fract(p); f = f * f * (3.0 - 2.0 * f);
        return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
    }
    // 가는 줄무늬가 멀리서 반짝이지 않게 화면 픽셀 크기만큼 번지게 한다
    float band(float v, float a, float b, float w) { return smoothstep(a - w, a + w, v) - smoothstep(b - w, b + w, v); }
    void main() {
        vec3 V = uEye - vW; float dist = length(V); V /= dist;
        vec3 n = normalize(vN); if (dot(n, V) < 0.0) n = -n;
        vec3 c = vC; float gloss = 0.0, lit = 1.0, near = exp(-dist / 45.0);
        if (vM == ${M.ROAD}) {
            float u = vU.x, s = vU.y, w = max(fwidth(u), 0.01), line = (vC.r - 0.5) * 16.0;
            c = vec3(0.235, 0.238, 0.25) * (0.93 + 0.14 * noise(vW.xz * 0.3));
            c *= 1.0 + (noise(vW.xz * 9.0) - 0.5) * 0.34 * near + (noise(vec2(u * 5.0, s * 0.35)) - 0.5) * 0.2 * exp(-dist / 120.0);
            c *= 1.0 - 0.3 * exp(-pow((u - line) / 1.7, 2.0));
            float paint = band(abs(u), ${(HALF - 0.32).toFixed(2)}, ${(HALF - 0.12).toFixed(2)}, w);
            float back = uLap - s, ws = max(fwidth(s), 0.01);                // 스타트 라인까지 남은 거리
            if (back < 170.0 && back > 6.0) {                                 // 출발 그리드 칸
                float slot = floor((back - 6.0) / 8.0), side = mod(slot, 2.0) < 0.5 ? -3.0 : 3.0, q = mod(back - 6.0, 8.0);
                paint = max(paint, band(q, 0.3, 0.5, ws) * band(u - side, -1.3, 1.3, w));
                paint = max(paint, band(q, 0.3, 2.2, ws) * band(abs(u - side), 1.1, 1.3, w));
            }
            float chk = mod(floor(u * 1.25) + floor(s * 1.25), 2.0);
            if (s < 1.6) paint = max(paint, chk);
            c = mix(c, vec3(0.86), clamp(paint, 0.0, 1.0));
            gloss = 0.05;
        } else if (vM == ${M.PIT}) {
            c = vec3(0.3, 0.305, 0.32) * (0.9 + 0.2 * noise(vW.xz * 6.0) * near);
        } else if (vM == ${M.KERB}) {
            float w = fwidth(vU.y), t = vU.y / 3.0, k = clamp((0.25 - abs(fract(t) - 0.5)) / max(w / 3.0, 0.02) + 0.5, 0.0, 1.0);
            c = mix(vec3(0.88), vec3(0.8, 0.07, 0.06), mix(k, 0.5, smoothstep(1.2, 3.0, w)));
        } else if (vM == ${M.GROUND}) {
            float g = noise(vW.xz * 0.05) * 0.5 + noise(vW.xz * 0.4) * 0.5;
            c *= 0.82 + 0.32 * g + (noise(vW.xz * 7.0) - 0.5) * 0.4 * near;
            if (abs(vU.x) < 50.0 && c.g > c.r) c *= 1.0 + 0.07 * sign(sin(vU.y * 0.52));       // 잔디 깎은 결
        } else if (vM == ${M.WALL}) {
            float id = floor(vU.x / 14.0), h = hash(vec2(id, 3.0)), y = vU.y;
            vec3 ad = h < 0.22 ? vec3(0.78, 0.07, 0.07) : h < 0.4 ? vec3(0.08, 0.2, 0.5) : h < 0.52 ? vec3(0.05, 0.4, 0.32) : h < 0.62 ? vec3(0.9, 0.65, 0.08) : vec3(0.86, 0.87, 0.89);
            float w = max(fwidth(vU.x), 0.02), q = mod(vU.x, 14.0);
            c = ad * (y < 0.9 ? 0.55 : 1.0);
            c = mix(c, h < 0.62 ? vec3(0.94) : vec3(0.15), band(y, 1.15, 1.42, 0.02) * band(q, 3.0, 11.0, w) * step(0.35, hash(vec2(floor(vU.x * 1.4), id))));
            c = mix(c, vec3(0.3), band(q, 0.0, 0.18, w));
        } else if (vM == ${M.FENCE}) {
            vec2 w = max(fwidth(vU), vec2(0.004));
            float post = 1.0 - smoothstep(0.06, 0.06 + w.x, abs(mod(vU.x, 6.0) - 3.0));
            float wire = max(1.0 - smoothstep(0.012, 0.012 + w.x, abs(fract(vU.x * 2.5) - 0.5) / 2.5), 1.0 - smoothstep(0.012, 0.012 + w.y, abs(fract(vU.y * 2.5) - 0.5) / 2.5));
            float a = max(post * 0.9, wire * 0.45 * exp(-dist / 40.0)) + 0.05;
            c = vec3(0.32, 0.34, 0.37);
            o = vec4(mix(c, HAZE, 1.0 - exp(-dist / 900.0)), a * exp(-dist / 260.0)); return;
        } else if (vM == ${M.CROWD}) {
            vec2 p = vec2(vU.x * 1.7, vU.y * 1.1), id = floor(p); float h = hash(id), r = length(fract(p) - vec2(0.5, 0.45));
            vec3 shirt = h < 0.2 ? vec3(0.8, 0.12, 0.1) : h < 0.35 ? vec3(0.95, 0.5, 0.08) : h < 0.5 ? vec3(0.12, 0.22, 0.5) : h < 0.6 ? vec3(0.1, 0.55, 0.45) : h < 0.85 ? vec3(0.85) : vec3(0.18);
            c = mix(mix(vec3(0.32, 0.34, 0.38), shirt, smoothstep(0.42, 0.34, r) * step(0.12, h)), vec3(0.5, 0.42, 0.41), smoothstep(0.3, 1.2, fwidth(p.x)));
        } else if (vM == ${M.WINDOWS}) {
            vec2 p = vU / vec2(2.6, 3.1), q = fract(p), w = fwidth(p);
            float win = band(q.x, 0.16, 0.84, w.x) * band(q.y, 0.3, 0.82, w.y) * (1.0 - smoothstep(0.4, 1.0, max(w.x, w.y))) * step(abs(n.y), 0.5);
            c = mix(c, vec3(0.16, 0.22, 0.3) * (0.7 + 0.7 * hash(floor(p))), win); gloss = win * 0.3;
        } else if (vM == ${M.PAINT}) { c = uTeam; gloss = 0.55; }
        else if (vM == ${M.GLOSS}) gloss = 0.4;
        else if (vM == ${M.HELMET}) {
            float b = vU.y;
            c = mix(uHelm, vec3(0.95), band(b, 0.2, 0.3, 0.01)); gloss = 0.7;
            if (b > 0.36 && b < 0.58 && vU.x > 0.02 && vU.x < 0.48) c = vec3(0.03, 0.04, 0.07);
        } else if (vM == ${M.GLOW}) { o = vec4(c * 1.15, 1.0); return; }
        else if (vM == ${M.SHADOW}) { float a = smoothstep(1.0, 0.35, abs(vU.x)) * smoothstep(1.0, 0.72, abs(vU.y)); o = vec4(0.0, 0.0, 0.0, a * 0.55); return; }
        float day = max(dot(n, SUN), 0.0);
        vec3 light = mix(vec3(0.30, 0.29, 0.27), vec3(0.46, 0.52, 0.60), n.y * 0.5 + 0.5) + vec3(0.92, 0.86, 0.74) * day * 0.78;
        vec3 rgb = c * light;
        if (gloss > 0.0) {
            vec3 r = reflect(-V, n); float f = pow(1.0 - max(dot(n, V), 0.0), 4.0);
            vec3 sky = mix(vec3(0.24, 0.24, 0.25), mix(HAZE, vec3(0.33, 0.52, 0.8), clamp(r.y, 0.0, 1.0)), smoothstep(-0.08, 0.1, r.y));
            rgb = mix(rgb, sky, gloss * (0.1 + 0.6 * f)) + vec3(1.0, 0.95, 0.85) * pow(max(dot(r, SUN), 0.0), 60.0) * gloss * 1.1;
        }
        o = vec4(mix(rgb, HAZE, 1.0 - exp(-pow(dist / 1100.0, 1.4))), 1.0);
    }`;
    const SKY_VS = `#version 300 es
    uniform vec3 uR, uU, uF; out vec3 vD;
    void main() { vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0); vD = uF + uR * p.x + uU * p.y; gl_Position = vec4(p, 1.0, 1.0); }`;
    const SKY_FS = `#version 300 es
    precision highp float; in vec3 vD; out vec4 o;
    float hash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
    float noise(vec2 p) { vec2 i = floor(p), f = fract(p); f = f * f * (3.0 - 2.0 * f); return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y); }
    void main() {
        vec3 d = normalize(vD); float y = max(d.y, 0.0);
        vec3 c = mix(vec3(0.70, 0.78, 0.87), vec3(0.24, 0.45, 0.76), pow(y, 0.55));
        if (d.y > 0.02) { vec2 p = d.xz / (d.y + 0.12) * 1.6; float n = noise(p) * 0.55 + noise(p * 2.3) * 0.3 + noise(p * 5.1) * 0.15; c = mix(c, vec3(0.97), smoothstep(0.52, 0.8, n) * smoothstep(0.02, 0.2, d.y) * 0.75); }
        float s = max(dot(d, normalize(vec3(0.45, 0.72, 0.38))), 0.0);
        c += vec3(1.0, 0.9, 0.7) * (pow(s, 900.0) * 1.5 + pow(s, 12.0) * 0.16);
        o = vec4(c, 1.0);
    }`;

    function program(gl, vs, fs) {
        const p = gl.createProgram();
        for (const [t, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
            const s = gl.createShader(t);
            gl.shaderSource(s, src); gl.compileShader(s);
            if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error('셰이더 오류: ' + gl.getShaderInfoLog(s));
            gl.attachShader(p, s);
        }
        gl.linkProgram(p);
        if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error('셰이더 연결 오류: ' + gl.getProgramInfoLog(p));
        const u = {};
        for (let i = 0, n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i < n; i++) { const a = gl.getActiveUniform(p, i); u[a.name] = gl.getUniformLocation(p, a.name); }
        return { p, u };
    }

    // ---------------------------------------------------------------- 카메라
    // eye: 차 기준 위치(오른쪽, 위, 앞), look: 바라보는 방향의 아래 기울기, fov: 세로 화각(도)
    const CAMERAS = {
        onboard: { eye: [0, 1.13, -0.3], down: 0.115, fov: 58 },
        cockpit: { eye: [0, 0.835, 0.02], down: 0.0, fov: 64, hideHelmet: true },
        chase: { eye: [0, 2.3, -7.6], down: 0.13, fov: 56, loose: true },
        heli: { eye: [0, 24, -24], down: 0.72, fov: 48, loose: true },
    };

    // ---------------------------------------------------------------- 화면 하나
    function create(canvas, hud, opt) {
        const gl = canvas.getContext('webgl2', { antialias: true, alpha: false, powerPreference: 'high-performance' });
        if (!gl) return null;
        const main = program(gl, VS, FS), sky = program(gl, SKY_VS, SKY_FS), empty = gl.createVertexArray();
        const car = carMesh().upload(gl), helmet = helmetMesh().upload(gl), wheel = wheelMesh().upload(gl), shadow = shadowMesh().upload(gl);
        const ctx = hud.getContext('2d');
        const calm = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
        const st = { R: null, world: null, num: null, cam: 'onboard', raf: 0, t: 0, last: 0, spin: {}, eye: null, map: null, lost: false };

        function setReplay(data) {
            if (st.world) { gl.deleteVertexArray(st.world.vao); gl.deleteBuffer(st.world.vb); gl.deleteBuffer(st.world.ib); st.world = null; }
            st.R = readReplay(data); st.eye = null; st.spin = {}; st.map = null;
            if (!st.R) return false;
            st.world = worldMesh(st.R).upload(gl);
            st.t = opt.clock().t;
            if (!st.R.cars[st.num]) st.num = null;
            return true;
        }

        // 재생기는 1초마다 한 칸씩 간다. 그 사이를 매끄럽게 흐르는 자체 시계로 따라간다
        function tick(now) {
            const c = opt.clock(), dt = Math.min(0.5, (now - st.last) / 1000);
            st.last = now;
            if (!c.playing || Math.abs(c.t - st.t) > 1.6) st.t = c.t;
            else st.t += dt / st.R.step * (1 + clamp((c.t - st.t) * 0.5, -0.3, 0.3));
            st.t = clamp(st.t, 0, st.R.F - 1);
            return { dt, playing: c.playing };
        }

        // 위치 데이터는 거의 레이싱 라인 위에 붙어 있어서 나란히 달리는 차가 한 자리에 겹친다.
        // 앞뒤로 겹치는 차끼리는 옆으로 벌리고, 출발 그리드에서는 좌우로 엇갈려 세운다.
        function spread() {
            const all = [];
            for (const o of st.R.list) {
                const a = carAt(st.R, o, st.t);
                if (!a || Math.abs(a.d) > HIDE_LAT) continue;
                if (o.side) a.d += o.side * (1 - smooth(10, 180, a.s - o.from));
                all.push({ o, a, push: 0 });
            }
            const L = st.R.T.L;
            for (let i = 0; i < all.length; i++) for (let j = i + 1; j < all.length; j++) {
                const p = all[i], q = all[j], gap = mod(p.a.s - q.a.s + L / 2, L) - L / 2;
                if (Math.abs(gap) > 9) continue;
                const want = p.a.d < q.a.d - 1 ? -2.4 : p.a.d > q.a.d + 1 ? 2.4 : Number(p.o.num) < Number(q.o.num) ? -2.4 : 2.4, diff = p.a.d - q.a.d;
                if (Math.abs(diff) > 2.4) continue;
                const k = (want - diff) / 2 * (1 - smooth(4.8, 9, Math.abs(gap)));
                p.push += k; q.push -= k;
            }
            return all.map(({ o, a, push }) => { a.d += clamp(push, -4, 4); return pose(o, a); });
        }

        function pose(o, a) {
            const q = lineAt(st.R.T, a.s), yaw = a.v > 3 ? clamp((a.dv || 0) / st.R.step / a.v, -0.2, 0.2) : 0;
            const f = norm([q.fx - q.fz * yaw, q.slope, q.fz + q.fx * yaw]);
            const r0 = norm(cross(f, [0, 1, 0])), u0 = cross(r0, f);
            const roll = clamp(a.v * a.v * q.curv / 45, -1, 1) * 0.022;            // 코너 바깥쪽으로 살짝 기운다
            const r = norm(add3(r0, u0, roll)), u = cross(r, f);
            return { o, s: a.s, d: a.d, v: a.v, curv: q.curv, f, r, u, p: [q.x - q.fz * a.d, q.y + (Math.abs(a.d) > HALF ? 0.03 : 0), q.z + q.fx * a.d] };
        }

        function cameraOf(me, now, dt, playing) {
            const C = CAMERAS[st.cam], shake = calm || !playing || C.loose ? 0 : Math.min(1, me.v / 85) * 0.006;
            const j = k => (Math.sin(now * 0.041 * k) + Math.sin(now * 0.067 * k + k)) * shake;
            let eye, fwd;
            if (C.loose) {                      // 뒤따르는 카메라: 차의 방향을 조금 늦게 따라간다
                if (!st.eye || !playing) st.eye = me.f.slice();
                st.eye = norm(add3(st.eye, add3(me.f, st.eye, -1), 1 - Math.exp(-dt * 5)));
                const flat = norm([st.eye[0], st.eye[1] * 0.5, st.eye[2]]);
                eye = add3([me.p[0], me.p[1] + C.eye[1], me.p[2]], flat, C.eye[2]);
                fwd = norm([flat[0], flat[1] - C.down, flat[2]]);
            } else {
                st.eye = null;
                eye = add3(add3(add3(me.p, me.r, C.eye[0]), me.u, C.eye[1] + j(1) * 0.7), me.f, C.eye[2]);
                fwd = norm(add3(add3(me.f, me.u, -C.down + j(1.3) * 0.5), me.r, clamp(me.curv * 6, -0.16, 0.16) + j(0.7) * 0.3));
            }
            return { eye, fwd, up: C.loose ? [0, 1, 0] : me.u, fov: C.fov * Math.PI / 180, C };
        }

        function resize() {
            const dpr = Math.min(window.devicePixelRatio || 1, 2), w = canvas.clientWidth, h = canvas.clientHeight;
            const gs = Math.min(dpr, Math.sqrt(2.4e6 / Math.max(1, w * h)));          // 큰 화면에서는 해상도를 조금 낮춰 부드러움을 지킨다
            const set = (cv, k) => { const a = Math.max(1, Math.round(w * k)), b = Math.max(1, Math.round(h * k)); if (cv.width !== a || cv.height !== b) { cv.width = a; cv.height = b; } };
            set(canvas, gs); set(hud, dpr);
            return { w, h, dpr };
        }

        function draw(now) {
            st.raf = requestAnimationFrame(draw);
            if (!st.R || st.lost || !canvas.clientWidth) { st.last = now; return; }
            const { dt, playing } = tick(now), size = resize(), R = st.R;
            const poses = spread();
            const me = poses.find(p => p.o.num === String(st.num));
            if (!me) { gl.clearColor(0.05, 0.05, 0.06, 1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); drawHud(size, null, poses, null); return; }

            const cam = cameraOf(me, now, dt, playing), view = viewOf(cam.eye, cam.fwd, cam.up);
            const fov = size.w < size.h ? cam.fov * 1.25 : cam.fov, th = Math.tan(fov / 2), asp = canvas.width / canvas.height;
            const VP = mul(perspective(fov, asp, 0.08, 4000), view.m);
            gl.viewport(0, 0, canvas.width, canvas.height);
            gl.clear(gl.DEPTH_BUFFER_BIT);
            gl.disable(gl.DEPTH_TEST); gl.disable(gl.BLEND);
            gl.useProgram(sky.p);
            gl.uniform3fv(sky.u.uF, cam.fwd); gl.uniform3fv(sky.u.uR, view.r.map(v => v * th * asp)); gl.uniform3fv(sky.u.uU, view.u.map(v => v * th));
            gl.bindVertexArray(empty); gl.drawArrays(gl.TRIANGLES, 0, 3);

            gl.enable(gl.DEPTH_TEST);
            gl.useProgram(main.p);
            const U = main.u;
            gl.uniformMatrix4fv(U.uVP, false, VP); gl.uniform3fv(U.uEye, cam.eye); gl.uniform1f(U.uLap, R.T.L);
            const put = (m, M4) => { gl.uniformMatrix4fv(U.uM, false, M4); gl.bindVertexArray(m.vao); gl.drawElements(gl.TRIANGLES, m.count, gl.UNSIGNED_INT, 0); };

            const seen = poses.filter(p => p === me || Math.hypot(p.p[0] - cam.eye[0], p.p[2] - cam.eye[2]) < 700);
            for (const p of seen) {
                const near = Math.hypot(p.p[0] - cam.eye[0], p.p[2] - cam.eye[2]) < 220, n = Number(p.o.num);
                const d = R.drivers[p.o.num] || {};
                gl.uniform3fv(U.uTeam, hex(d.color));
                gl.uniform3fv(U.uHelm, [0.5 + 0.45 * Math.sin(n * 2.1), 0.5 + 0.45 * Math.sin(n * 2.1 + 2), 0.5 + 0.45 * Math.sin(n * 2.1 + 4)]);
                put(car, basis(p.r, p.u, p.f, p.p));
                if (!(p === me && cam.C.hideHelmet) && near) put(helmet, basis(p.r, p.u, p.f, p.p));
                st.spin[n] = ((st.spin[n] || 0) + p.v * dt / WHEEL_R * (playing ? 1 : 0)) % (Math.PI * 2);
                const c = Math.cos(st.spin[n]), s = Math.sin(st.spin[n]);
                const steer = clamp(Math.atan(p.curv * AXLE * 2) * 1.6, -0.35, 0.35);
                for (const [x, z, w] of WHEELS) {
                    let r = p.r, f = p.f;
                    if (z > 0) { r = norm(add3(p.r, p.f, -steer)); f = norm(add3(p.f, p.r, steer)); }
                    const up = [0, 1, 2].map(k => p.u[k] * c + f[k] * s), fw = [0, 1, 2].map(k => f[k] * c - p.u[k] * s);
                    put(wheel, basis(r.map(v => v * w), up, fw, add3(add3(add3(p.p, p.r, x), p.u, WHEEL_R), p.f, z)));
                }
            }
            // 풍경은 차 다음에(차에 가려진 부분을 다시 칠하지 않게), 비치는 것(철망·그림자)은 섞어서
            gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
            put(st.world, basis([1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, 0]));
            gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(-2, -2); gl.depthMask(false);
            for (const p of seen) put(shadow, basis(p.r, p.u, p.f, p.p));
            gl.depthMask(true); gl.disable(gl.POLYGON_OFFSET_FILL); gl.disable(gl.BLEND);
            gl.bindVertexArray(null);
            drawHud(size, me, poses, { VP, eye: cam.eye });
        }

        // ------------------------------------------------ 글자·계기판·작은 지도 (2D 캔버스)
        function box(x, y, w, h, r) { ctx.beginPath(); ctx.roundRect ? ctx.roundRect(x, y, w, h, r) : ctx.rect(x, y, w, h); }
        function text(s, x, y, size, color, align = 'left', weight = 700) { ctx.font = `${weight} ${size}px system-ui, sans-serif`; ctx.textAlign = align; ctx.fillStyle = color; ctx.fillText(s, x, y); }

        function drawHud({ w, h, dpr }, me, poses, cam) {
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, w, h);
            const R = st.R, small = w < 560;
            if (!me) {
                text(st.num == null ? '드라이버를 골라 주세요' : '이 드라이버는 지금 트랙에 없습니다', w / 2, h / 2, 15, '#c9c9d2', 'center', 600);
                drawMap(w, small, poses, null); return;
            }
            // 앞에 보이는 차들의 이름표
            const tags = [];
            for (const p of poses) {
                if (p === me && st.cam !== 'heli') continue;
                const X = p.p[0], Y = p.p[1] + 1.55, Z = p.p[2], m = cam.VP, cw = m[3] * X + m[7] * Y + m[11] * Z + m[15];
                if (cw < 2 || cw > 420) continue;
                const sx = ((m[0] * X + m[4] * Y + m[8] * Z + m[12]) / cw * 0.5 + 0.5) * w, sy = (0.5 - (m[1] * X + m[5] * Y + m[9] * Z + m[13]) / cw * 0.5) * h;
                if (sx > -40 && sx < w + 40 && sy > 0 && sy < h) tags.push({ p, cw, sx, sy });
            }
            tags.sort((a, b) => a.cw - b.cw);
            const placed = [];
            for (const t of tags.slice(0, 8)) {
                const y = t.sy - 8;
                if (placed.some(q => Math.abs(q.x - t.sx) < 46 && Math.abs(q.y - y) < 17)) continue;
                placed.push({ x: t.sx, y });
                const d = R.drivers[t.p.o.num] || {};
                ctx.globalAlpha = clamp(1.25 - t.cw / 420, 0.35, 1);
                ctx.fillStyle = 'rgba(12,12,15,.82)'; box(t.sx - 22, y - 14, 44, 17, 3); ctx.fill();
                ctx.fillStyle = '#' + (d.color || '888888'); ctx.fillRect(t.sx - 22, y - 14, 3, 17);
                text(d.acronym || t.p.o.num, t.sx + 1, y - 1, 11, '#fff', 'center');
                ctx.globalAlpha = 1;
            }

            const i = clamp(Math.floor(st.t), 0, R.F - 1), j = Math.min(i + 1, R.F - 1), k = st.t - i, o = me.o, d = R.drivers[o.num] || {};
            const row = R.frames[i].cars.find(c => String(c.num) === o.num) || {};
            // 왼쪽 아래: 순위·이름·간격
            const pw = small ? Math.min(158, w - 132 - 32) : 214, ph = small ? 50 : 58, px = 12, py = h - ph - 12;
            ctx.fillStyle = 'rgba(12,12,15,.78)'; box(px, py, pw, ph, 6); ctx.fill();
            ctx.fillStyle = '#' + (d.color || '888888'); ctx.fillRect(px, py + 6, 4, ph - 12);
            text(String(row.pos || '-'), px + (small ? 24 : 30), py + ph / 2 + 9, small ? 22 : 27, '#fff', 'center', 800);
            const nx = px + (small ? 42 : 54);
            text(small ? (d.acronym || o.num) : opt.name(d), nx, py + ph / 2 - 4, small ? 14 : 15, '#fff');
            text(row.pos === 1 ? '선두' : `앞차 ${row.int || '-'}`, nx, py + ph / 2 + 14, 12, '#b5b5c0', 'left', 500);

            // 오른쪽 아래: 속도·기어·회전수
            const speed = Math.round(lerp(o.speed[i], o.speed[j], k)), rpm = lerp(o.rpm[i], o.rpm[j], k), gw = small ? 132 : 176, gx = w - gw - 12, gh = small ? 58 : 70, gy = h - gh - 12;
            ctx.fillStyle = 'rgba(12,12,15,.78)'; box(gx, gy, gw, gh, 6); ctx.fill();
            const lamps = 12, on = clamp((rpm - 8000) / 4000, 0, 1) * lamps, lw = (gw - 20) / lamps;
            for (let q = 0; q < lamps; q++) {
                ctx.fillStyle = q < on ? (q < 4 ? '#2fd45b' : q < 8 ? '#ff3b30' : '#5b7cff') : 'rgba(255,255,255,.13)';
                box(gx + 10 + q * lw, gy + 9, lw - 3, 5, 2); ctx.fill();
            }
            text(String(speed), gx + gw * 0.52, gy + gh - 12, small ? 28 : 36, '#fff', 'right', 800);
            text('km/h', gx + gw * 0.52 + 5, gy + gh - 13, 11, '#b5b5c0', 'left', 500);
            text(o.gear[i] ? String(o.gear[i]) : 'N', gx + gw - 14, gy + gh - 12, small ? 26 : 32, '#ffd400', 'right', 800);
            drawMap(w, small, poses, me);
        }

        function drawMap(w, small, poses, me) {
            const T = st.R.T, S = small ? 92 : 138, pad = 10;
            if (!st.map || st.map.S !== S) {
                let a = Infinity, b = -Infinity, c = Infinity, d = -Infinity;
                for (let i = 0; i < T.N; i++) { a = Math.min(a, T.x[i]); b = Math.max(b, T.x[i]); c = Math.min(c, T.z[i]); d = Math.max(d, T.z[i]); }
                const k = (S - pad * 2) / Math.max(b - a, d - c), path = new Path2D();
                const X = x => pad + (S - pad * 2 - (b - a) * k) / 2 + (x - a) * k, Y = z => pad + (S - pad * 2 - (d - c) * k) / 2 + (z - c) * k;
                for (let i = 0; i < T.N; i += 2) path[i ? 'lineTo' : 'moveTo'](X(T.x[i]), Y(T.z[i]));
                path.closePath();
                st.map = { S, X, Y, path };
            }
            const m = st.map;
            ctx.save(); ctx.translate(w - S - 12, 12);
            ctx.fillStyle = 'rgba(12,12,15,.62)'; box(0, 0, S, S, 6); ctx.fill();
            ctx.lineJoin = 'round'; ctx.lineWidth = 3; ctx.strokeStyle = 'rgba(255,255,255,.55)'; ctx.stroke(m.path);
            for (const p of poses) if (p !== me) { ctx.fillStyle = '#' + ((st.R.drivers[p.o.num] || {}).color || '888888'); ctx.beginPath(); ctx.arc(m.X(p.p[0]), m.Y(p.p[2]), 2.4, 0, 7); ctx.fill(); }
            if (me) {
                ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(m.X(me.p[0]), m.Y(me.p[2]), 5, 0, 7); ctx.fill();
                ctx.fillStyle = '#' + ((st.R.drivers[me.o.num] || {}).color || '888888'); ctx.beginPath(); ctx.arc(m.X(me.p[0]), m.Y(me.p[2]), 3.4, 0, 7); ctx.fill();
            }
            ctx.restore();
        }

        // 그래픽 장치를 잃으면(절전·드라이버 재시작) 그리기를 멈추고 알린다
        canvas.addEventListener('webglcontextlost', e => { e.preventDefault(); st.lost = true; if (opt.lost) opt.lost(); });

        return {
            setReplay,
            setDriver(num) { st.num = num == null ? null : String(num); st.eye = null; },
            setCamera(name) { if (CAMERAS[name]) { st.cam = name; st.eye = null; } },
            start() { if (!st.raf) { st.last = performance.now(); st.raf = requestAnimationFrame(draw); } },
            stop() { cancelAnimationFrame(st.raf); st.raf = 0; },
            state: st,
        };
    }

    window.Onboard3D = { create, CAMERAS, _: { readReplay, carAt, lineAt } };
})();
