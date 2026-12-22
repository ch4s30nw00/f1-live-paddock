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
 * 노면 폭·연석·벽·관중석·건물은 데이터에 없어서 서킷 모양을 보고 지어낸 것이다(실제 배치와 다르다).
 * 낮·밤, 런오프와 연석의 색, 차 모양, 팀 도색, 헬멧 무늬는 2026년 경기 영상과 사진을 보고 맞춘 근사치다.
 * 후원사는 로고 그림을 옮겨 그리지 않고 이름만 평범한 글꼴로 적는다(주류·가상자산·도박·담배 상표는 적지 않는다).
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
                FENCE: 9, WINDOWS: 10, HELMET: 11, SHADOW: 12, PIT: 13, RUNOFF: 14, MARK: 15, SCREEN: 16, FLARE: 17 };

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

    // ---------------------------------------------------------------- 서킷별 분위기
    // 녹화에는 나라 이름만 있어서 나라와 랩 길이로 서킷을 알아낸다(미국·스페인은 서킷이 여럿이다).
    // 색과 시각은 2026년 경기 영상을 보고 고른 것이고, 건물·관중석의 실제 배치를 옮긴 것은 아니다.
    //   sun    [출발 때 해의 높이(도), 한 시간에 변하는 높이] — 밤 경기는 음수. 야스 마리나는 경기 중에 해가 진다
    //   az     해가 있는 쪽(0 이 동쪽, 값이 커질수록 남쪽 → 서쪽)
    //   verge  직선 구간의 노면 옆 바닥 / band 노면에 붙여 칠한 색 띠 / paint 코너마다 번갈아 쓰는 런오프 색
    //   wall   중심선에서 벽까지(시가지는 바짝 붙는다) / lanes 일반 도로의 차선 자국 / lamps 조명탑
    //   forest·city 나무와 건물 수 / hills 주변 언덕 높이 / mark 눈에 띄는 건물 / glow 밤하늘 아래쪽에 번지는 도시 불빛
    const GRASS = [0.23, 0.38, 0.15], DRY = [0.42, 0.41, 0.24], SAND = [0.67, 0.57, 0.41], GRAVEL = [0.7, 0.64, 0.5], TARMAC = [0.33, 0.33, 0.35],
          CEMENT = [0.52, 0.52, 0.52], RED = [0.8, 0.07, 0.06], WHITE = [0.9, 0.9, 0.9], TEAL = [0.06, 0.6, 0.58], MAROON = [0.47, 0.07, 0.25], BLUE = [0.12, 0.2, 0.62];
    const DAY = [48, 0], NIGHT = [-30, 0];
    const BASE = { key: 'default', sun: DAY, az: 0.7, ground: GRASS, verge: GRASS, paint: [GRAVEL, TARMAC], kerb: [RED, WHITE], wall: WALL,
                   trees: 'pine', forest: 1100, city: 0, hills: 11,
                   boards: [[0.78, 0.07, 0.07], [0.08, 0.2, 0.5], [0.05, 0.4, 0.32], [0.9, 0.65, 0.08], [0.86, 0.87, 0.89]] };
    const THEMES = [
        { key: 'melbourne', re: /australia/i, trees: 'leaf', forest: 900, hills: 1, wall: 11, paint: [GRAVEL, TARMAC, GRASS] },
        { key: 'shanghai', re: /china/i, trees: 'leaf', forest: 320, hills: 1, paint: [TARMAC, GRAVEL] },
        { key: 'suzuka', re: /japan/i, trees: 'leaf', forest: 1200, hills: 9 },
        { key: 'sakhir', re: /bahrain/i, sun: [1, -13], az: 2.9, ground: SAND, verge: SAND, paint: [TARMAC, BLUE, [0.72, 0.12, 0.12]], trees: 'palm', forest: 130, hills: 3, lamps: 1 },
        { key: 'jeddah', re: /saudi/i, sun: NIGHT, ground: SAND, verge: TARMAC, paint: [TARMAC, [0.1, 0.42, 0.3]], wall: 8.4, trees: 'palm', forest: 220, city: 110, hills: 0, lamps: 1 },
        { key: 'miami', re: /united states|miami/i, lap: [0, 5410], ground: [0.3, 0.36, 0.22], verge: TARMAC, paint: [[0.08, 0.6, 0.64], TARMAC, [0.9, 0.42, 0.55]], wall: 10, trees: 'palm', forest: 320, city: 30, hills: 0 },
        { key: 'austin', re: /united states/i, lap: [5410, 5900], ground: DRY, verge: DRY, paint: [[0.7, 0.1, 0.12], BLUE, TARMAC], trees: 'leaf', forest: 520, hills: 14 },
        { key: 'vegas', re: /united states|las vegas/i, lap: [5900, 9e9], sun: NIGHT, ground: [0.17, 0.17, 0.18], verge: TARMAC, paint: [TARMAC, [0.42, 0.42, 0.44]], wall: 8.4, lanes: 1,
          trees: 'palm', forest: 170, city: 330, neon: 1, hills: 0, lamps: 1, mark: 'sphere', glow: [0.2, 0.08, 0.24],
          boards: [[0.86, 0.05, 0.5], [0.07, 0.1, 0.33], [0.5, 0.68, 0.86], [0.95, 0.78, 0.05], MAROON, [0.05, 0.42, 0.2]] },
        { key: 'montreal', re: /canada/i, trees: 'leaf', forest: 1200, hills: 0, wall: 10, paint: [TARMAC, GRASS] },
        { key: 'monaco', re: /monaco/i, ground: CEMENT, verge: TARMAC, paint: [TARMAC], wall: 8.2, lanes: 1, trees: 'leaf', forest: 160, city: 330, hills: 30 },
        { key: 'barcelona', re: /spain/i, lap: [0, 5000], ground: DRY, paint: [GRAVEL, TARMAC, BLUE], forest: 520, hills: 12 },
        { key: 'madrid', re: /spain/i, lap: [5000, 9e9], ground: DRY, verge: TARMAC, paint: [TARMAC, GRAVEL], wall: 9.5, trees: 'leaf', forest: 220, city: 90, hills: 6 },
        { key: 'spielberg', re: /austria/i, forest: 1300, hills: 34, paint: [GRAVEL, TARMAC, [0.72, 0.1, 0.1]] },
        { key: 'silverstone', re: /britain|united kingdom/i, trees: 'leaf', forest: 260, hills: 2, paint: [TARMAC, GRAVEL, BLUE] },
        { key: 'spa', re: /belgium/i, forest: 1500, hills: 30, paint: [TARMAC, GRAVEL] },
        { key: 'hungaroring', re: /hungary/i, ground: [0.3, 0.4, 0.17], verge: [0.3, 0.4, 0.17], trees: 'leaf', forest: 700, hills: 16 },
        { key: 'zandvoort', re: /netherlands/i, ground: [0.5, 0.5, 0.31], forest: 320, hills: 9, paint: [GRAVEL] },
        { key: 'monza', re: /ital/i, trees: 'leaf', forest: 1700, hills: 0, paint: [GRAVEL, TARMAC] },
        { key: 'baku', re: /azerbaijan/i, sun: [30, -9], ground: CEMENT, verge: TARMAC, paint: [TARMAC], wall: 8.4, lanes: 1, trees: 'leaf', forest: 140, city: 280, hills: 3 },
        { key: 'singapore', re: /singapore/i, sun: NIGHT, ground: [0.18, 0.2, 0.18], verge: TARMAC, paint: [TARMAC], wall: 8.4, lanes: 1, trees: 'palm', forest: 240, city: 320, hills: 0, lamps: 1, glow: [0.1, 0.1, 0.16] },
        { key: 'mexico', re: /mexico/i, ground: DRY, paint: [TARMAC, [0.1, 0.42, 0.3]], trees: 'leaf', forest: 360, city: 70, hills: 2 },
        { key: 'interlagos', re: /brazil/i, trees: 'leaf', forest: 520, city: 70, hills: 18, paint: [TARMAC, GRASS] },
        { key: 'lusail', re: /qatar/i, sun: NIGHT, ground: SAND, verge: [0.72, 0.6, 0.38], paint: [[0.72, 0.6, 0.38], MAROON, [0.72, 0.6, 0.38], [0.3, 0.7, 0.64], [0.72, 0.6, 0.38], [0.2, 0.26, 0.74]],
          kerb: [[0.62, 0.12, 0.34], WHITE], trees: 'palm', forest: 130, hills: 2, lamps: 1, boards: [MAROON, MAROON, [0.1, 0.25, 0.6], [0.95, 0.78, 0.05], [0.9, 0.9, 0.92]] },
        { key: 'yas', re: /emirates|abu dhabi/i, sun: [7, -14], az: 2.7, ground: SAND, verge: [0.55, 0.56, 0.57], band: TEAL, paint: [TEAL, TEAL, [0.28, 0.6, 0.78]],
          kerb: [[0.85, 0.16, 0.26], WHITE], trees: 'palm', forest: 280, city: 30, hills: 2, lamps: 1, mark: 'hotel',
          boards: [[0.3, 0.2, 0.45], [0.9, 0.9, 0.92], [0.95, 0.78, 0.05], TEAL, [0.1, 0.12, 0.3]] },
    ];
    function themeOf(session, lap) {
        const hit = THEMES.find(t => t.re.test(session) && (!t.lap || (lap >= t.lap[0] && lap < t.lap[1])));
        return Object.assign({}, BASE, hit);
    }

    // 하늘과 빛: 낮 · 해 질 녘 · 밤 세 벌을 해의 높이에 따라 섞는다
    const LIGHTS = {
        sun:   [[0.72, 0.67, 0.58], [0.66, 0.38, 0.19], [0, 0, 0]],
        up:    [[0.46, 0.52, 0.60], [0.40, 0.38, 0.45], [0.035, 0.04, 0.06]],
        down:  [[0.30, 0.29, 0.27], [0.25, 0.21, 0.19], [0.018, 0.018, 0.024]],
        haze:  [[0.70, 0.78, 0.87], [0.80, 0.62, 0.50], [0.035, 0.04, 0.058]],
        top:   [[0.24, 0.45, 0.76], [0.22, 0.32, 0.56], [0.012, 0.016, 0.03]],
        low:   [[0.70, 0.78, 0.87], [0.95, 0.66, 0.42], [0.06, 0.065, 0.09]],
        cloud: [[0.97, 0.97, 0.97], [0.98, 0.72, 0.6], [0.05, 0.055, 0.075]],
    };
    const mix3 = (a, b, k) => [lerp(a[0], b[0], k), lerp(a[1], b[1], k), lerp(a[2], b[2], k)];
    function lightAt(theme, sec) {
        const elev = clamp(theme.sun[0] + theme.sun[1] * sec / 3600, -30, 70);
        const k = elev >= 1 ? 1 + smooth(1, 14, elev) : smooth(-8, 1, elev);      // 0 밤, 1 해 질 녘, 2 낮
        const L = { elev, night: 1 - smooth(-6, 12, elev), fog: lerp(1600, 1100, clamp(k, 0, 1)) };   // night: 조명탑이 보태는 빛
        for (const name in LIGHTS) { const [d, s, n] = LIGHTS[name]; L[name] = k >= 1 ? mix3(s, d, k - 1) : mix3(n, s, k); }
        if (theme.glow) L.low = mix3(L.low, theme.glow, L.night * 0.75);
        const e = Math.max(elev, 2) * Math.PI / 180;
        L.dir = [Math.cos(e) * Math.cos(theme.az), Math.sin(e), Math.cos(e) * Math.sin(theme.az)];
        return L;
    }

    // ---------------------------------------------------------------- F1 차의 모양 (앞이 +z, 바닥이 y=0, 원점은 헬멧 자리)
    // 2026년 규정 차를 사진과 그림으로 보고 본떴다: 축간 3.4m, 폭 1.9m, 낮고 넓은 노즈, 아래가 파인 사이드포드,
    // 흡기구에서 꼬리로 가늘어지는 엔진 커버, 앞바퀴 위 덮개와 뒷날개 아래 보조 날개 없음.
    const FRONT = 1.4, REAR = -2.0, WHEEL_R = 0.36;         // 앞축 · 뒤축의 z, 바퀴 반지름
    const HEAD_Y = 0.685;                                   // 헬멧 가운데의 높이
    const WHEELS = [[-0.81, FRONT, 0.28], [0.81, FRONT, 0.28], [-0.7625, REAR, 0.375], [0.7625, REAR, 0.375]];     // [x, z, 타이어 폭]

    // 표의 줄(첫 칸이 z) 사이를 넘치지 않는 곡선으로 잇는다. 돌려주는 함수에 z 를 주면 그 자리의 줄이 나온다
    function rail(rows) {
        const n = rows.length, w = rows[0].length, m = rows.map(() => new Array(w).fill(0));
        for (let i = 0; i < n; i++) for (let k = 1; k < w; k++) {
            const a = i ? (rows[i][k] - rows[i - 1][k]) / (rows[i][0] - rows[i - 1][0]) : null, b = i + 1 < n ? (rows[i + 1][k] - rows[i][k]) / (rows[i + 1][0] - rows[i][0]) : null;
            m[i][k] = a == null ? b : b == null ? a : a * b <= 0 ? 0 : 2 * a * b / (a + b);
        }
        const at = z => {
            let i = 0;
            while (i + 2 < n && (rows[i + 1][0] - z) * (rows[n - 1][0] - rows[0][0]) < 0) i++;
            const p = rows[i], q = rows[i + 1], h = q[0] - p[0], t = clamp((z - p[0]) / h, 0, 1), t2 = t * t, t3 = t2 * t;
            return p.map((v, k) => k ? (2 * t3 - 3 * t2 + 1) * v + (t3 - 2 * t2 + t) * h * m[i][k] + (3 * t2 - 2 * t3) * q[k] + (t3 - t2) * h * m[i + 1][k] : z);
        };
        at.rows = rows;
        return at;
    }
    // 표의 줄 사이를 d 보다 촘촘하게 나눈 z 들
    const steps = (rows, d) => rows.flatMap((r, i) => {
        if (!i) return [r[0]];
        const a = rows[i - 1][0], n = Math.max(1, Math.round(Math.abs(r[0] - a) / d));
        return Array.from({ length: n }, (_, k) => a + (r[0] - a) * (k + 1) / n);
    });

    // 몸통(노즈 → 운전석 → 흡기구 → 엔진 커버)의 단면을 앞에서 뒤로:
    // [z, 바닥 높이, 절반 폭, 가장 넓은 곳의 높이, 좁아지기 시작하는 목의 높이, 꼭대기 높이, 꼭대기의 절반 폭]
    const HULL = rail([
        [2.47, 0.128, 0.055, 0.158, 0.190, 0.192, 0.038],
        [2.42, 0.126, 0.085, 0.162, 0.205, 0.207, 0.058],
        [2.25, 0.150, 0.102, 0.190, 0.243, 0.245, 0.070],
        [1.95, 0.185, 0.118, 0.240, 0.328, 0.330, 0.082],
        [1.40, 0.170, 0.142, 0.290, 0.443, 0.445, 0.100],
        [1.00, 0.145, 0.185, 0.330, 0.508, 0.510, 0.135],
        [0.62, 0.110, 0.245, 0.350, 0.553, 0.555, 0.185],
        [0.30, 0.085, 0.295, 0.360, 0.583, 0.585, 0.225],
        [0.00, 0.080, 0.325, 0.370, 0.603, 0.605, 0.245],
        [-0.24, 0.080, 0.335, 0.390, 0.625, 0.660, 0.225],
        [-0.36, 0.080, 0.335, 0.400, 0.635, 0.720, 0.160],
        [-0.41, 0.080, 0.335, 0.405, 0.640, 0.910, 0.135],
        [-0.60, 0.080, 0.330, 0.405, 0.635, 0.925, 0.122],
        [-0.90, 0.080, 0.315, 0.390, 0.610, 0.890, 0.085],
        [-1.30, 0.090, 0.260, 0.360, 0.555, 0.825, 0.040],
        [-1.70, 0.110, 0.170, 0.320, 0.475, 0.770, 0.016],
        [-1.90, 0.130, 0.120, 0.300, 0.430, 0.745, 0.013],
        [-1.97, 0.145, 0.105, 0.292, 0.415, 0.540, 0.013],
        [-2.16, 0.200, 0.060, 0.280, 0.360, 0.410, 0.013],
    ]);
    // 사이드포드(오른쪽)의 단면: [z, 안쪽 x, 바깥쪽 x, 바닥 높이, 꼭대기 높이]. 앞은 흡입구, 뒤로 갈수록 낮아지며 몸통으로 붙는다
    const POD = rail([
        [0.34, 0.20, 0.620, 0.400, 0.595],
        [0.20, 0.20, 0.650, 0.330, 0.610],
        [-0.10, 0.20, 0.665, 0.230, 0.605],
        [-0.45, 0.20, 0.660, 0.160, 0.565],
        [-0.85, 0.20, 0.610, 0.120, 0.475],
        [-1.25, 0.16, 0.520, 0.105, 0.365],
        [-1.60, 0.11, 0.400, 0.100, 0.260],
        [-1.85, 0.08, 0.270, 0.095, 0.170],
    ]);
    // 뒷날개의 옆모습 [z, y]: 아래 날개판과 가파른 윗 날개판. 무늬에서는 앞전에서 겉면을 따라 잰 거리로 자리를 적는다(윗 날개판은 RW_GAP 부터)
    const RW = [[[-2.1, 0.742], [-2.17, 0.708], [-2.26, 0.684], [-2.35, 0.694], [-2.425, 0.728]], [[-2.395, 0.722], [-2.455, 0.772], [-2.51, 0.832], [-2.553, 0.892]]];
    const RW_GAP = 0.36;
    const HULL_Z = [-2.16, 2.47], POD_Z = [-1.85, 0.34], HULL_N = 35, POD_N = 28;
    // 앞날개 세 장(앞에서부터). 장마다 앞전·뒷전의 [가운데에서의 z, 끝으로 가며 더해지는 z, 높이, 끝으로 가며 더해지는 높이]
    const FW = [[[2.47, 0, 0.105, -0.03], [2.235, 0.04, 0.115, -0.012]], [[2.262, 0.04, 0.135, -0.012], [2.095, 0.065, 0.185, 0]], [[2.118, 0.065, 0.2, 0], [1.978, 0.1, 0.258, 0.01]]];
    // e 번째 장의 가운데에서 x 만큼 나간 곳, 앞전(c = 0)에서 뒷전(1) 사이의 z. 날개는 끝으로 갈수록 뒤로 젖혀진다
    const fwZ = (e, x, c) => { const q = Math.abs(x) / 0.9, [a, b] = FW[e]; return lerp(a[0] + a[1] * q, b[0] + b[1] * q, c) - 0.24 * q ** 1.35; };      // 고리의 점 수: 몸통은 한쪽 절반이 0~35, 사이드포드는 한 바퀴가 0~28

    // 꺾은선의 점마다, 처음부터 잰 길이의 비율(0~1)을 셋째 값으로 붙인다
    function paced(pts) {
        let L = 0;
        const out = pts.map((p, i) => { if (i) L += Math.hypot(p[0] - pts[i - 1][0], p[1] - pts[i - 1][1]); return [p[0], p[1], L]; });
        for (const p of out) p[2] /= L || 1;
        return out;
    }
    // 몸통의 고리: 바닥 가운데에서 오른쪽 옆을 타고 올라 꼭대기를 넘어 왼쪽으로 내려온다 — 점마다 [x, y, 둘레에서의 자리(0~1)]
    function hullRing(z) {
        const [, yb, hw, ys, yn, yt, tw] = HULL(z);
        const half = curve([[0, yb], [hw * 0.78, yb], [hw, lerp(yb, ys, 0.5)], [hw, ys], [lerp(tw, hw, 0.34), lerp(ys, yn, 0.5)], [tw, yn],
                            [tw, lerp(yn, yt, 0.75)], [tw * 0.8, yt], [0, yt]], 2);
        return paced(half.concat(half.slice(0, -1).reverse().map(p => [-p[0], p[1]])));
    }
    // 사이드포드의 고리(오른쪽 것): 몸통 쪽에서 시작해 바닥 → 바깥 옆면 → 윗면을 돌아 몸통 쪽으로. 아래쪽 모서리는 둥글게 파이고 위쪽은 각지다
    function podRing(z) {
        const [, xi, xo, yb, yt] = POD(z), pts = [];
        for (let k = 0; k <= POD_N; k++) {
            const a = Math.PI + k / POD_N * Math.PI * 2, c = Math.cos(a), s = Math.sin(a), p = s < 0 ? 0.85 : 0.5;
            pts.push([(xi + xo) / 2 + Math.sign(c) * Math.abs(c) ** p * (xo - xi) / 2, (yb + yt) / 2 + Math.sign(s) * Math.abs(s) ** p * (yt - yb) / 2]);
        }
        return paced(pts);
    }
    // 도색을 그릴 때는 같은 고리를 여러 번 찾으므로 5mm 간격으로 기억해 둔다
    const rings = new Map();
    function ringAt(pod, z) {
        const q = Math.round(z * 200), key = pod ? q + 1e6 : q;
        let r = rings.get(key);
        if (!r) rings.set(key, r = pod ? podRing(q / 200) : hullRing(q / 200));
        return r;
    }
    // 고리의 lo~hi 번째 점 사이에서 좌표(k = 0: x, 1: y)가 v 인 곳의 자리(0~1). 없으면 null
    function crossing(ring, k, v, lo, hi) {
        for (let i = lo; i < hi; i++) {
            const a = ring[i][k], b = ring[i + 1][k];
            if (a !== b && (a - v) * (b - v) <= 0) return lerp(ring[i][2], ring[i + 1][2], (v - a) / (b - a));
        }
        return null;
    }
    // 고리 위의 자리 t 에 있는 점 [x, y]
    function ringPoint(ring, t) {
        let i = 0;
        while (i + 2 < ring.length && ring[i + 1][2] < t) i++;
        const a = ring[i], b = ring[i + 1], k = b[2] > a[2] ? clamp((t - a[2]) / (b[2] - a[2]), 0, 1) : 0;
        return [lerp(a[0], b[0], k), lerp(a[1], b[1], k)];
    }

    // 도색 그림 한 장 안에서 부품마다 차지하는 자리 [u0, v0, u1, v1]
    const ATLAS = {
        hull: [0, 0, 1, 0.335], podR: [0, 0.34, 0.5, 0.555], podL: [0.5, 0.34, 1, 0.555],
        fw: [0, 0.56, 0.5, 0.79], rwTop: [0.5, 0.56, 1, 0.675], rwBack: [0.5, 0.675, 1, 0.79],
        rweR: [0, 0.795, 0.147, 1], rweL: [0.15, 0.795, 0.297, 1], fweR: [0.3, 0.795, 0.447, 0.875], fweL: [0.3, 0.88, 0.447, 0.96],
        halo: [0.45, 0.795, 0.75, 0.83], mirror: [0.76, 0.795, 0.8, 0.835],
    };
    const slot = (A, p, q) => [lerp(A[0], A[2], p), lerp(A[1], A[3], q)];
    const frac = (a, b, v) => (v - a) / (b - a);
    // 부품 위의 자리 → 그림 안의 자리. 차 메시와 도색 붓질이 같은 식을 쓴다.
    // t 는 고리 둘레에서의 자리, s 는 +1 오른쪽 · -1 왼쪽, c 는 뒷날개 앞전에서 겉면을 따라 잰 거리
    const UV = {
        hull: (z, t) => slot(ATLAS.hull, frac(-2.2, 2.5, z), t),
        pod: (s, z, t) => slot(s > 0 ? ATLAS.podR : ATLAS.podL, frac(-1.92, 0.4, z), t),
        fw: (x, z) => slot(ATLAS.fw, frac(-1, 1, x), frac(2.5, 1.78, z)),
        fwe: (s, z, y) => slot(s > 0 ? ATLAS.fweR : ATLAS.fweL, frac(1.76, 2.36, z), frac(0.33, 0.01, y)),
        rwTop: (x, c) => slot(ATLAS.rwTop, frac(-0.64, 0.64, x), frac(0, 0.6, c)),
        rwBack: (x, c) => slot(ATLAS.rwBack, frac(-0.64, 0.64, x), frac(0, 0.6, c)),
        rwe: (s, z, y) => slot(s > 0 ? ATLAS.rweR : ATLAS.rweL, frac(-2.63, -2.03, z), frac(0.95, 0.15, y)),
        halo: t => slot(ATLAS.halo, t, 0.5),
        spot: name => slot(ATLAS[name], 0.5, 0.5),
    };
    // 옆·위에서 본 좌표 → 그림 안의 자리. 몸통과 사이드포드의 겉면은 둥글어서 고리에서 그 높이(또는 그 폭)인 곳을 찾는다
    const SURF = {
        // 몸통 옆면: 높이 y 인 곳. 바닥보다 낮으면 바닥 가운데, 꼭대기보다 높으면 꼭대기 가운데로 붙는다
        hull(s, z, y) {
            z = clamp(z, HULL_Z[0], HULL_Z[1]);
            const r = ringAt(0, z), t = crossing(r, 1, y, 0, HULL_N) ?? (y <= r[0][1] ? 0 : 0.5);
            return UV.hull(z, s > 0 ? t : 1 - t);
        },
        // 몸통 윗면: 가운데에서 옆으로 x 만큼 나간 곳
        top(x, z) {
            z = clamp(z, HULL_Z[0], HULL_Z[1]);
            const r = ringAt(0, z), ax = Math.abs(x);
            let w = 0;
            for (let i = 1; i <= HULL_N; i++) if (r[i][0] >= r[w][0]) w = i;
            const t = crossing(r, 0, ax, w, HULL_N) ?? (ax >= r[w][0] ? r[w][2] : 0.5);
            return UV.hull(z, x >= 0 ? t : 1 - t);
        },
        pod(s, z, y) {
            z = clamp(z, POD_Z[0], POD_Z[1]);
            const r = ringAt(1, z), q = POD_N / 4;
            return UV.pod(s, z, crossing(r, 1, y, q, q * 3) ?? r[y <= r[q][1] ? q : q * 3][2]);
        },
        podTop(x, z) {
            z = clamp(z, POD_Z[0], POD_Z[1]);
            const r = ringAt(1, z), h = POD_N / 2, ax = Math.abs(x);
            return UV.pod(Math.sign(x) || 1, z, crossing(r, 0, ax, h, POD_N) ?? (ax >= r[h][0] ? r[h][2] : 1));
        },
    };
    // 몸통 윗면의 높이(가운데에서 옆으로 x 만큼 나간 곳)
    function hullTopY(z, x) {
        const r = hullRing(z), ax = Math.abs(x);
        let w = 0;
        for (let i = 1; i <= HULL_N; i++) if (r[i][0] >= r[w][0]) w = i;
        return ringPoint(r, crossing(r, 0, ax, w, HULL_N) ?? (ax >= r[w][0] ? r[w][2] : 0.5))[1];
    }

    // ---------------------------------------------------------------- 팀 도색
    // 차 한 대의 도색을 그림 한 장(Skin)에 그려 텍스처로 올린다. 색 배치와 줄무늬는 2026년 차를 사진 여러 장으로 보고 따라 그린 근사치다.
    // 후원사는 로고 그림을 옮겨 그리지 않고, 실제 차에서 눈에 띄는 자리에 이름만 평범한 글꼴로 적는다(주류·가상자산·도박·담배 상표는 적지 않는다).
    // 붓질 좌표는 차를 옆에서 본 [z, y] (몸통·사이드포드·날개 끝판) 또는 위에서 본 [x, z] (윗면·앞날개), 뒷날개는 [x, 앞전에서 잰 거리] 다.
    // 앞날개에 적는 이름은 젖혀진 날개를 따라가도록 [x, 날개 가운데 줄에서 잰 거리] 로 적는다(flap).
    const SKIN_NEAR = 2048, SKIN_FAR = 512;      // 내가 탄 차의 도색은 크게, 나머지는 작게 그린다
    const NAME_FONT = '700 100px Arial, Helvetica, sans-serif', NUM_FONT = 'italic 900 100px "Arial Black", Arial, Helvetica, sans-serif';
    const CARBON = '#0d0d10';
    // 붓질 좌표 → 그림 안의 자리. 옆면은 s(+1 오른쪽 · -1 왼쪽)마다 따로 있고, 윗면은 s 가 -1 이면 좌우를 뒤집어 그린다
    const SITE = {
        hull: s => (z, y) => SURF.hull(s, z, y), pod: s => (z, y) => SURF.pod(s, z, y),
        rwe: s => (z, y) => UV.rwe(s, z, y), fwe: s => (z, y) => UV.fwe(s, z, y),
        top: s => (x, z) => SURF.top(s * x, z), podTop: s => (x, z) => SURF.podTop(s * x, z), fw: s => (x, z) => UV.fw(s * x, z),
        // 앞날개의 맨 뒷장: 젖혀진 날개를 따라가는 좌표 (x, 날개 가운데 줄에서 앞으로 잰 거리). 앞 장에 가리지 않는 곳이다
        flap: s => (x, w) => UV.fw(s * x, fwZ(2, x, 0.58) + w),
        rwTop: s => (x, c) => UV.rwTop(s * x, c), rwBack: s => (x, c) => UV.rwBack(s * x, c),
    };
    const SIDE_VIEW = { hull: 1, pod: 1, rwe: 1, fwe: 1 };          // 옆에서 본 좌표를 쓰는 자리

    class Skin {
        constructor(size) { const c = document.createElement('canvas'); c.width = c.height = size; this.S = size; this.cv = c; this.g = c.getContext('2d'); }
        reset(base) {
            const g = this.g;
            g.setTransform(1, 0, 0, 1, 0, 0); g.globalAlpha = 1; g.lineJoin = g.lineCap = 'round';
            g.fillStyle = base; g.fillRect(0, 0, this.S, this.S);
            for (const k of ['halo', 'mirror']) this.patch(k, CARBON);
        }
        // 부품 하나를 통째로 칠한다(옆면이 두 장인 부품은 둘 다)
        patch(name, col) {
            const g = this.g, S = this.S;
            for (const A of ATLAS[name] ? [ATLAS[name]] : [ATLAS[name + 'R'], ATLAS[name + 'L']]) { g.fillStyle = col; g.fillRect(A[0] * S - 1, A[1] * S - 1, (A[2] - A[0]) * S + 2, (A[3] - A[1]) * S + 2); }
        }
        // 헤일로: 왼쪽 뒤 끝(0)에서 앞머리(0.5)를 지나 오른쪽 뒤 끝(1)까지
        halo(col, a = 0, b = 1) {
            const g = this.g, S = this.S, A = ATLAS.halo, x0 = lerp(A[0], A[2], a) * S, x1 = lerp(A[0], A[2], b) * S;
            g.fillStyle = col; g.fillRect(x0, A[1] * S - 1, x1 - x0, (A[3] - A[1]) * S + 2);
        }
        // 길: 꼭짓점 사이를 잘게 나눠 둥근 겉면을 따라가게 한다
        trace(at, pts) {
            const g = this.g, n = pts.length, S = this.S;
            g.beginPath();
            for (let i = 0; i < n; i++) {
                const a = pts[i], b = pts[(i + 1) % n], k = Math.max(1, Math.ceil(Math.hypot(b[0] - a[0], b[1] - a[1]) / 0.04));
                for (let j = i ? 1 : 0; j <= k; j++) {
                    const p = at(a[0] + (b[0] - a[0]) * j / k, a[1] + (b[1] - a[1]) * j / k);
                    if (i || j) g.lineTo(p[0] * S, p[1] * S); else g.moveTo(p[0] * S, p[1] * S);
                }
            }
            g.closePath();
            return g;
        }
        // 다각형. side 가 0 이면 좌우 대칭으로 양쪽에, +1·-1 이면 그쪽에만. col 은 색이거나, s 를 받아 색을 돌려주는 함수(fade)
        fill(where, col, pts, side = 0) {
            for (const s of side ? [side] : [1, -1]) { const g = this.trace(SITE[where](s), pts); g.fillStyle = typeof col === 'function' ? col(s) : col; g.fill(); }
        }
        // 굵기 w(m)인 줄
        line(where, col, w, pts, side = 0) {
            const n = pts.length, A = [], B = [];
            pts.forEach((p, i) => {
                const a = pts[Math.max(0, i - 1)], b = pts[Math.min(n - 1, i + 1)], l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1, nx = -(b[1] - a[1]) / l * w / 2, ny = (b[0] - a[0]) / l * w / 2;
                A.push([p[0] + nx, p[1] + ny]); B.push([p[0] - nx, p[1] - ny]);
            });
            this.fill(where, col, A.concat(B.reverse()), side);
        }
        // z 를 따라 z0 에서 z1 로 가며 바뀌는 색(몸통·사이드포드에 쓴다)
        fade(where, z0, z1, ...cols) {
            return s => {
                const S = this.S, u = z => (where === 'pod' ? UV.pod(s, z, 0) : UV.hull(z, 0))[0] * S, gr = this.g.createLinearGradient(u(z0), 0, u(z1), 0);
                cols.forEach((c, i) => gr.addColorStop(i / (cols.length - 1), c));
                return gr;
            };
        }
        // 글자를 한 자씩 겉면에 눕힌다. F(u, w) 는 글줄 가운데에서 읽는 방향으로 u, 글자 위쪽으로 w 미터 간 곳의 그림 자리, h 는 대문자 높이(m).
        // o.fit: 줄이 이보다 길면 그만큼 줄인다 · o.num: 번호 글꼴 · o.edge: 테두리 색 · o.gap: 자간
        write(str, F, h, col, o) {
            const g = this.g, S = this.S, em = h / 0.716, e = 0.012;
            g.font = o.num ? NUM_FONT : NAME_FONT; g.textAlign = 'center'; g.textBaseline = 'alphabetic'; g.lineJoin = 'round';
            const chars = [...String(str)], ws = chars.map(ch => (g.measureText(ch).width / 100 + (o.gap || 0)) * em), W = ws.reduce((a, b) => a + b, 0);
            const k = o.fit && W > o.fit ? o.fit / W : 1, m = em * k / 100 * S / (2 * e);
            let u = -W * k / 2;
            chars.forEach((ch, i) => {
                const c = u + ws[i] * k / 2;
                u += ws[i] * k;
                if (ch === ' ') return;
                const p = F(c, 0), a = F(c + e, 0), b = F(c - e, 0), q = F(c, e), r = F(c, -e);
                const ax = (a[0] - b[0]) * m, ay = (a[1] - b[1]) * m, bx = (q[0] - r[0]) * m, by = (q[1] - r[1]) * m;
                if (Math.abs(ax * by - ay * bx) < 1e-9) return;
                g.setTransform(ax, ay, -bx, -by, p[0] * S, p[1] * S);
                if (o.edge) { g.lineWidth = 14; g.strokeStyle = o.edge; g.strokeText(ch, 0, 36); }
                g.fillStyle = col; g.fillText(ch, 0, 36);
            });
            g.setTransform(1, 0, 0, 1, 0, 0);
        }
        // 이름을 (a, b) 에 가운데를 맞춰 적는다. 옆면에는 양쪽에 같은 자리로(o.side 로 한쪽만), o.rise 는 앞으로 갈수록 올라가는 기울기.
        // 윗면에서는 o.ang(도)이 읽는 방향이다: 0 은 뒤에서, 180 은 앞에서, 90 은 오른쪽에서, -90 은 왼쪽에서 읽힌다. o.both 면 좌우 두 군데에 적는다.
        // 뒷날개 윗면은 앞에서, 뒷면은 뒤에서 읽히게 적는다
        name(str, where, a, b, h, col, o = {}) {
            if (SIDE_VIEW[where]) {
                const l = Math.hypot(1, o.rise || 0), c = 1 / l, r = (o.rise || 0) / l;
                for (const s of o.side ? [o.side] : [1, -1]) { const at = SITE[where](s); this.write(str, (u, w) => at(a + s * c * u - r * w, b + s * r * u + c * w), h, col, o); }
            } else if (where === 'rwTop' || where === 'rwBack') {
                const at = SITE[where](1), d = where === 'rwTop' ? -1 : 1;
                this.write(str, (u, w) => at(a + d * u, b + w), h, col, o);
            } else {
                const t = (o.ang || 0) * RAD, dx = Math.cos(t), dz = Math.sin(t), at = SITE[where](1);
                for (const s of o.both ? [1, -1] : [1]) this.write(str, (u, w) => at(s * a + dx * u - dz * w, b + dz * u + dx * w), h, col, o);
            }
        }
        // 차 번호
        num(n, where, a, b, h, col, o = {}) { this.name(n, where, a, b, h, col, { ...o, num: true }); }
    }

    // [팀 이름, 주색(장갑에도 쓴다), 바탕색, 그리는 함수(S 그림판, n 차 번호)]
    const INK = '#101114', CHALK = '#f6f6f4';
    const LIVERIES = [
        // 맥라렌: 파파야 주황, 엔진 덮개와 사이드포드 가운데는 검정, 뒤쪽에 비스듬한 주황 면
        [/mclaren/i, [1, 0.5, 0], '#ff8000', (S, n) => {
            const P = '#ff8000', K = '#15161a';
            S.fill('hull', K, [[2.5, -1], [2.5, 0.165], [2.1, 0.2], [1.2, 0.27], [0.4, 0.33], [0.4, -1]]);
            S.fill('hull', K, [[0.4, -1], [0.4, 0.33], [-0.22, 0.5], [-0.3, 1.3], [-1.66, 1.3], [-1.19, 0.3], [-2.2, 0.3], [-2.2, -1]]);
            S.fill('hull', '#0b2c33', [[-0.37, 0.76], [-0.37, 1.3], [-0.98, 1.3], [-0.82, 0.8]]);
            S.fill('pod', K, [[0.4, -1], [0.4, 0.37], [0.05, 0.37], [-0.2, 0.7], [-1.9, 0.7], [-1.9, 0.36], [-1.24, 0.36], [-0.82, 0.2], [-0.92, 0.16], [-1.9, 0.16], [-1.9, -1]]);
            S.fill('podTop', K, [[0, 0.4], [0.36, 0.4], [0.4, -0.3], [0.3, -1.0], [0.7, -1.3], [0.7, -1.95], [0, -1.95]]);
            S.name('Gemini', 'hull', -0.98, 0.7, 0.1, CHALK);
            S.name('Mastercard', 'pod', -0.5, 0.33, 0.085, CHALK, { fit: 1 });
            S.name('DELL', 'hull', -1.47, 0.5, 0.065, INK);
            S.name('DP World', 'hull', 0.8, 0.43, 0.04, INK);
            S.name('Cisco', 'pod', 0.17, 0.47, 0.045, INK);
            S.num(n, 'hull', -1.6, 0.71, 0.08, INK);
            S.num(n, 'top', 0, 1.86, 0.1, INK, { ang: 180, fit: 0.17 });
            S.name('Hilton', 'top', 0, 1.25, 0.04, INK, { ang: 180, fit: 0.2 });
            S.patch('fw', K); S.patch('fwe', K); S.patch('rwTop', K); S.patch('rwBack', K);
            S.name('Dropbox', 'rwe', -2.33, 0.8, 0.055, INK, { fit: 0.44 });
            S.name('Mastercard', 'flap', 0.52, 0, 0.05, CHALK, { ang: 180, both: true, fit: 0.6 });
            S.name('Workday', 'fwe', 2.07, 0.14, 0.04, CHALK, { fit: 0.4 });
        }],
        // 레드불: 짙은 파랑, 노란 노즈 끝과 흡기구 위, 빨간 글자
        [/red bull/i, [0.1, 0.16, 0.42], '#16246a', (S, n) => {
            const B = '#16246a', N = '#0b1233', Y = '#ffcc00', R = '#e2001a';
            S.fill('hull', N, [[2.5, -1], [2.5, 0.16], [1.4, 0.22], [0.4, 0.24], [-2.2, 0.3], [-2.2, -1]]);
            S.fill('pod', N, [[0.4, -1], [0.4, 0.36], [-0.1, 0.24], [-0.85, 0.16], [-1.9, 0.14], [-1.9, -1]]);
            S.fill('hull', Y, [[2.5, -1], [2.5, 1.3], [2.3, 1.3], [2.22, -1]]);
            S.fill('hull', Y, [[-0.37, 0.78], [-0.37, 1.3], [-0.92, 1.3], [-0.78, 0.82]]);
            S.name('ORACLE', 'pod', -0.5, 0.31, 0.12, CHALK, { fit: 1.05 });
            S.name('Red Bull', 'hull', -1.0, 0.69, 0.1, R, { edge: CHALK });
            S.name('Ford', 'hull', -1.45, 0.5, 0.06, CHALK);
            S.name('CARLYLE', 'hull', 0.82, 0.45, 0.04, CHALK);
            S.name('1Password', 'hull', 0.8, 0.37, 0.03, CHALK);
            S.num(n, 'hull', -1.6, 0.71, 0.08, CHALK);
            S.num(n, 'top', 0, 1.9, 0.1, R, { ang: 180, fit: 0.17, edge: CHALK });
            S.name('TAG Heuer', 'top', 0, 1.25, 0.035, CHALK, { ang: 180, fit: 0.2 });
            S.patch('fw', N); S.patch('fwe', N); S.patch('rwe', B); S.patch('rwTop', N); S.patch('rwBack', N);
            S.name('Mobil 1', 'rwe', -2.33, 0.8, 0.055, CHALK, { fit: 0.44 });
            S.name('VISA', 'flap', 0.52, 0, 0.055, CHALK, { ang: 180, both: true });
            S.name('AT&T', 'fwe', 2.07, 0.14, 0.045, CHALK, { fit: 0.4 });
            S.halo(B);
        }],
        // 메르세데스: 앞은 은색, 뒤로 가며 검정, 청록 줄과 사이드포드의 비스듬한 은색 막대
        [/mercedes/i, [0, 0.82, 0.75], '#0b0c0e', (S, n) => {
            const K = '#0b0c0e', A = '#c9ced3', T = '#00d2be';
            S.fill('hull', S.fade('hull', 1.0, -0.35, A, K), [[2.5, 0.16], [2.5, 1.3], [-0.4, 1.3], [-0.4, 0.5], [0.4, 0.3], [1.2, 0.26], [2.1, 0.2]]);
            S.line('hull', T, 0.022, [[2.42, 0.165], [2.1, 0.195], [1.2, 0.255], [0.4, 0.295]]);
            for (let i = 0; i < 5; i++) { const z = -1.02 + i * 0.17, k = 0.5 + i * 0.125; S.fill('pod', A, [[z, 0.39], [z + 0.085 * k, 0.39], [z + (0.085 + 0.1) * k, 0.39 + 0.13 * k], [z + 0.1 * k, 0.39 + 0.13 * k]]); }
            S.line('pod', T, 0.025, [[0.3, 0.39], [0.1, 0.31], [-0.1, 0.255], [-0.45, 0.19], [-0.85, 0.15], [-1.6, 0.125]]);
            S.line('top', T, 0.018, [[0.27, 0.8], [0.3, 0.3], [0.3, -0.25]]);
            S.name('PETRONAS', 'pod', -0.5, 0.27, 0.095, CHALK, { fit: 1 });
            S.name('TeamViewer', 'pod', -0.05, 0.52, 0.04, CHALK);
            S.name('Microsoft', 'hull', -0.63, 0.81, 0.045, CHALK, { fit: 0.42 });
            S.name('SOLERA', 'hull', -1.02, 0.7, 0.05, CHALK, { gap: 0.25 });
            S.name('AMD', 'hull', -1.45, 0.5, 0.05, CHALK);
            S.name('Signify', 'hull', 0.8, 0.42, 0.04, INK);
            S.num(n, 'hull', -1.6, 0.71, 0.08, T);
            S.num(n, 'top', 0, 1.9, 0.1, T, { ang: 180, fit: 0.17 });
            S.name('PETRONAS', 'top', 0, 1.25, 0.03, INK, { ang: 180, fit: 0.2 });
            S.patch('fw', K); S.patch('fwe', K);
            S.fill('fw', T, [[0.8, 1.7], [1, 1.7], [1, 2.6], [0.8, 2.6]]);
            S.name('Snapdragon', 'rwe', -2.33, 0.8, 0.045, CHALK, { fit: 0.44 });
            S.name('PETRONAS', 'rwTop', 0, 0.17, 0.1, CHALK, { fit: 1 });
            S.name('PETRONAS', 'rwBack', 0, 0.48, 0.09, CHALK, { fit: 1 });
            S.name('PETRONAS', 'flap', 0.5, 0, 0.045, CHALK, { ang: 180, both: true, fit: 0.55 });
            S.name('IWC', 'fwe', 2.07, 0.14, 0.05, CHALK);
        }],
        // 페라리: 빨강, 운전석 뒤 엔진 덮개 위쪽은 하양, 날개와 아랫도리는 검정
        [/ferrari/i, [0.86, 0, 0.09], '#dc0018', (S, n) => {
            const R = '#dc0018', K = '#101012', HP = '#0a5bd3';
            S.fill('hull', K, [[2.5, -1], [2.5, 0.16], [1.4, 0.21], [0.4, 0.2], [-2.2, 0.26], [-2.2, -1]]);
            S.fill('pod', K, [[0.4, -1], [0.4, 0.36], [-0.1, 0.235], [-0.85, 0.15], [-1.9, 0.13], [-1.9, -1]]);
            S.fill('hull', CHALK, [[0.36, 0.56], [-0.35, 0.615], [-1.0, 0.6], [-1.42, 0.56], [-1.55, 1.3], [0.36, 1.3]]);
            S.name('HP', 'hull', -0.9, 0.74, 0.13, HP);
            S.name('IBM', 'hull', -0.56, 0.83, 0.04, INK);
            S.name('UniCredit', 'hull', -1.38, 0.47, 0.055, CHALK, { fit: 0.62 });
            S.name('Shell', 'pod', 0.08, 0.47, 0.065, '#ffd400');
            S.name('CEVA', 'pod', -0.6, 0.29, 0.08, CHALK, { gap: 0.1 });
            S.name('Richard Mille', 'hull', 0.82, 0.44, 0.032, CHALK);
            S.num(n, 'hull', -1.6, 0.71, 0.08, CHALK);
            S.num(n, 'top', 0, 1.8, 0.11, CHALK, { ang: 180, fit: 0.18 });
            S.patch('fw', K); S.patch('fwe', K); S.patch('rwe', K); S.patch('rwTop', K); S.patch('rwBack', K);
            S.name('HP', 'rwTop', 0, 0.17, 0.13, CHALK);
            S.name('HP', 'rwBack', 0, 0.48, 0.11, CHALK);
            S.name('V-Power', 'rwe', -2.33, 0.8, 0.05, CHALK, { fit: 0.44 });
            S.name('Ray-Ban', 'flap', 0.52, 0, 0.045, CHALK, { ang: 180, both: true });
            S.name('UniCredit', 'fwe', 2.07, 0.14, 0.04, CHALK, { fit: 0.42 });
            S.halo(R);
        }],
        // 윌리엄스: 파랑, 사이드포드 아래로 흰 띠와 하늘색 띠, 흡기구는 검정과 구릿빛
        [/williams/i, [0.07, 0.25, 0.77], '#1140c4', (S, n) => {
            const B = '#1140c4', D = '#0a1f6e', L = '#59c5f2', K = '#101114';
            S.fill('hull', K, [[2.5, -1], [2.5, 0.16], [1.4, 0.21], [0.4, 0.2], [-2.2, 0.26], [-2.2, -1]]);
            S.fill('pod', L, [[-0.95, 0.3], [0.4, 0.46], [0.4, 0.38], [-0.9, 0.2]]);
            S.fill('pod', CHALK, [[-1.6, 0.13], [0.4, 0.38], [0.4, 0.3], [-0.1, 0.2], [-0.9, 0.11]]);
            S.fill('pod', K, [[0.4, -1], [0.4, 0.3], [-0.1, 0.2], [-0.9, 0.11], [-1.9, 0.09], [-1.9, -1]]);
            S.fill('hull', K, [[-0.37, 0.8], [-0.37, 1.3], [-0.95, 1.3], [-0.8, 0.84]]);
            S.fill('hull', '#c47a3d', [[-0.37, 0.76], [-0.37, 0.8], [-0.8, 0.84], [-0.82, 0.8]]);
            S.name('ATLASSIAN', 'hull', -1.02, 0.69, 0.075, CHALK, { fit: 0.85 });
            S.name('KOMATSU', 'pod', -0.52, 0.25, 0.055, D, { rise: 0.125 });
            S.name('BARCLAYS', 'pod', -0.1, 0.395, 0.04, D, { rise: 0.125 });
            S.name('Gulf', 'hull', -1.45, 0.5, 0.06, '#ff8a1e');
            S.name('DURACELL', 'hull', -0.63, 0.87, 0.03, '#c47a3d', { fit: 0.4 });
            S.name('Stephens', 'hull', 0.82, 0.44, 0.045, CHALK);
            S.num(n, 'hull', -1.6, 0.71, 0.08, CHALK);
            S.num(n, 'top', 0, 1.86, 0.1, CHALK, { ang: 180, fit: 0.17 });
            S.name('BNY', 'top', 0, 1.25, 0.045, CHALK, { ang: 180 });
            S.patch('fw', K); S.patch('fwe', K); S.patch('rwTop', D); S.patch('rwBack', D);
            S.name('ATLASSIAN', 'rwTop', 0, 0.17, 0.09, CHALK, { fit: 1 });
            S.name('ATLASSIAN', 'rwBack', 0, 0.48, 0.085, CHALK, { fit: 1 });
            S.name('KOMATSU', 'rwe', -2.33, 0.8, 0.045, CHALK, { fit: 0.44 });
            S.name('Keeper', 'flap', 0.52, 0, 0.05, CHALK, { ang: 180, both: true });
            S.name('Stephens', 'fwe', 2.07, 0.14, 0.04, CHALK, { fit: 0.4 });
            S.halo(B);
        }],
        // 애스턴 마틴: 짙은 초록, 검은 아랫도리와 그 경계의 연두색 줄
        [/aston/i, [0, 0.42, 0.37], '#00665a', (S, n) => {
            const G = '#00665a', K = '#0d0f10', Y = '#cedc00';
            S.fill('hull', K, [[2.5, -1], [2.5, 0.16], [1.4, 0.22], [0.4, 0.26], [-2.2, 0.34], [-2.2, -1]]);
            S.line('hull', Y, 0.016, [[2.42, 0.168], [1.4, 0.228], [0.4, 0.268]]);
            S.fill('pod', K, [[0.4, -1], [0.4, 0.4], [-0.1, 0.38], [-0.9, 0.34], [-1.9, 0.3], [-1.9, -1]]);
            S.line('pod', Y, 0.016, [[0.34, 0.408], [-0.1, 0.388], [-0.9, 0.348], [-1.85, 0.308]]);
            S.name('Aramco', 'pod', -0.62, 0.25, 0.085, CHALK);
            S.name('BOSS', 'pod', 0.04, 0.48, 0.055, CHALK);
            S.name('MAADEN', 'hull', -0.98, 0.72, 0.055, CHALK, { gap: 0.1 });
            S.name('CoreWeave', 'hull', -0.63, 0.83, 0.035, CHALK, { fit: 0.42 });
            S.name('HRC', 'hull', -1.45, 0.5, 0.065, CHALK);
            S.name('Cognizant', 'hull', 0.82, 0.44, 0.04, CHALK);
            S.num(n, 'hull', -1.6, 0.71, 0.08, Y);
            S.num(n, 'top', 0, 1.86, 0.1, Y, { ang: 180, fit: 0.17 });
            S.name('Aston Martin', 'top', 0, 1.25, 0.03, CHALK, { ang: 180, fit: 0.2 });
            S.patch('fw', K); S.patch('fwe', K); S.patch('rwTop', K); S.patch('rwBack', K);
            S.name('Aramco', 'rwTop', 0, 0.17, 0.11, CHALK);
            S.name('Aramco', 'rwBack', 0, 0.48, 0.1, CHALK);
            S.name('ServiceNow', 'rwe', -2.33, 0.8, 0.045, CHALK, { fit: 0.44 });
            S.name('Aramco', 'flap', 0.52, 0, 0.055, CHALK, { ang: 180, both: true });
            S.name('Cognizant', 'fwe', 2.07, 0.14, 0.04, CHALK, { fit: 0.42 });
            S.halo(G);
        }],
        // 알핀: 파랑에 분홍(앞·뒷날개, 헤일로, 사이드포드 글자), 뒤쪽 아래는 검정
        [/alpine/i, [0.1, 0.36, 0.86], '#1a5cd8', (S, n) => {
            const B = '#1a5cd8', P = '#ff87bc', K = '#0e0f12';
            S.fill('hull', K, [[-0.9, -1], [-0.95, 0.2], [-1.5, 0.42], [-2.2, 0.5], [-2.2, -1]]);
            S.fill('pod', K, [[-0.85, -1], [-0.95, 0.17], [-1.9, 0.32], [-1.9, -1]]);
            S.fill('hull', P, [[2.5, -1], [2.5, 0.165], [1.9, 0.23], [1.3, 0.2], [1.3, -1]]);
            S.line('pod', P, 0.03, [[0.32, 0.41], [0.1, 0.325], [-0.1, 0.265], [-0.45, 0.2], [-0.9, 0.16]]);
            S.line('top', P, 0.035, [[0, 1.62], [0, 0.72]], 1);
            S.name('BWT', 'pod', -0.45, 0.34, 0.14, P);
            S.name('Eni', 'hull', -0.98, 0.7, 0.1, CHALK);
            S.name('MSC', 'pod', 0.1, 0.5, 0.04, CHALK);
            S.name('H. Moser', 'hull', 0.82, 0.44, 0.035, CHALK);
            S.num(n, 'hull', -1.6, 0.71, 0.08, CHALK);
            S.num(n, 'top', 0, 1.9, 0.1, CHALK, { ang: 180, fit: 0.17 });
            S.patch('fw', P); S.patch('fwe', P); S.patch('rwe', P); S.patch('rwTop', P); S.patch('rwBack', P);
            S.name('BWT', 'rwTop', 0, 0.17, 0.13, CHALK);
            S.name('BWT', 'rwBack', 0, 0.48, 0.11, CHALK);
            S.name('Eni', 'rwe', -2.33, 0.8, 0.07, INK);
            S.name('BWT', 'flap', 0.52, 0, 0.055, CHALK, { ang: 180, both: true });
            S.name('MSC', 'fwe', 2.07, 0.14, 0.05, INK);
            S.halo(P);
        }],
        // 레이싱 불스: 하양, 아래와 뒤로 감기는 파랑, 노란 노즈 끝과 흡기구 위, 빨간 글자
        [/racing bulls|rb f1|visa cash/i, [0.2, 0.3, 0.85], '#f3f4f6', (S, n) => {
            const B = '#1c2fbd', N = '#0d1440', Y = '#ffcc00', R = '#e2001a';
            S.fill('hull', B, [[2.5, -1], [2.5, 0.16], [1.4, 0.2], [0.4, 0.22], [0.4, -1]]);
            S.fill('hull', N, [[0.4, -1], [0.4, 0.22], [-1.2, 0.3], [-1.75, 1.3], [-2.2, 1.3], [-2.2, -1]]);
            S.fill('pod', B, [[0.4, -1], [0.4, 0.35], [-0.2, 0.22], [-0.9, 0.2], [-1.5, 0.3], [-1.9, 0.42], [-1.9, -1]]);
            S.fill('hull', Y, [[2.5, -1], [2.5, 1.3], [2.3, 1.3], [2.22, -1]]);
            S.fill('hull', Y, [[-0.37, 0.78], [-0.37, 1.3], [-0.9, 1.3], [-0.76, 0.82]]);
            S.name('VISA', 'pod', -0.4, 0.36, 0.14, B);
            S.name('Red Bull', 'hull', -1.02, 0.69, 0.09, R);
            S.name('Cash App', 'pod', 0.1, 0.52, 0.04, INK);
            S.name('Ford', 'hull', -1.45, 0.5, 0.06, CHALK);
            S.name('HUGO', 'hull', 0.82, 0.45, 0.05, R);
            S.name('Mobil', 'hull', 0.8, 0.35, 0.035, INK);
            S.num(n, 'hull', -1.62, 0.71, 0.08, CHALK);
            S.num(n, 'top', 0, 1.9, 0.1, B, { ang: 180, fit: 0.17 });
            S.name('VISA', 'top', 0, 1.25, 0.05, B, { ang: 180 });
            S.patch('fwe', B); S.patch('rwe', N); S.patch('rwTop', N); S.patch('rwBack', N);
            S.name('Cash App', 'rwTop', 0, 0.17, 0.1, CHALK);
            S.name('Cash App', 'rwBack', 0, 0.48, 0.09, CHALK);
            S.name('TUDOR', 'rwe', -2.33, 0.8, 0.055, CHALK, { fit: 0.44 });
            S.name('HUGO', 'flap', 0.52, 0, 0.055, R, { ang: 180, both: true });
            S.name('Cash App', 'fwe', 2.07, 0.14, 0.04, CHALK, { fit: 0.42 });
            S.halo(CHALK);
        }],
        // 아우디: 앞은 티타늄 은색, 엔진 덮개와 뒤는 검정, 사이드포드 뒤쪽에 비스듬한 빨강
        [/audi|sauber/i, [0.72, 0.73, 0.75], '#b7babe', (S, n) => {
            const A = '#b7babe', K = '#0e0f11', R = '#ff3a1c';
            S.fill('hull', K, [[2.5, -1], [2.5, 0.16], [1.4, 0.2], [0.4, 0.2], [0.4, -1]]);
            S.fill('hull', K, [[0.4, -1], [0.4, 0.2], [-0.3, 0.55], [-0.3, 1.3], [-2.2, 1.3], [-2.2, -1]]);
            S.fill('pod', K, [[-0.95, -1], [-1.3, 0.7], [-1.9, 0.7], [-1.9, -1]]);
            S.fill('pod', R, [[-0.5, 0.08], [-0.95, 0.62], [-1.5, 0.45], [-1.38, 0.08]]);
            S.fill('pod', K, [[0.4, -1], [0.4, 0.34], [-0.1, 0.22], [-0.5, 0.165], [-0.5, -1]]);
            S.fill('podTop', K, [[0, 0.4], [0.33, 0.4], [0.33, -0.6], [0.7, -1.15], [0.7, -1.95], [0, -1.95]]);
            S.name('Revolut', 'pod', -0.18, 0.37, 0.1, INK, { fit: 0.72 });
            S.name('Audi', 'hull', -1.0, 0.7, 0.1, R);
            S.name('Castrol', 'hull', -0.63, 0.83, 0.035, CHALK, { fit: 0.42 });
            S.name('bp', 'hull', -1.45, 0.5, 0.07, '#8dc63f');
            S.name('NinjaOne', 'hull', 0.82, 0.44, 0.035, INK);
            S.num(n, 'hull', -1.6, 0.71, 0.08, R);
            S.num(n, 'top', 0, 1.86, 0.1, R, { ang: 180, fit: 0.17 });
            S.name('adidas', 'top', 0, 1.25, 0.04, INK, { ang: 180, fit: 0.2 });
            S.patch('fwe', K); S.patch('rwe', K); S.patch('rwTop', K); S.patch('rwBack', K);
            S.fill('fw', K, [[0.62, 1.7], [1, 1.7], [1, 2.6], [0.62, 2.6]]);
            S.name('Audi', 'rwTop', 0, 0.17, 0.12, CHALK);
            S.name('Audi', 'rwBack', 0, 0.48, 0.1, R);
            S.name('Revolut', 'rwe', -2.33, 0.8, 0.05, CHALK, { fit: 0.44 });
            S.name('Revolut', 'flap', 0.36, 0, 0.05, INK, { ang: 180, both: true });
            S.name('Visit Qatar', 'fwe', 2.07, 0.14, 0.035, CHALK, { fit: 0.42 });
            S.halo(A);
        }],
        // 하스: 하양, 빨간 흡기구와 노즈 끝, 뒤로 올라가는 검은 아랫도리
        [/haas/i, [0.9, 0, 0.17], '#f5f5f5', (S, n) => {
            const K = '#111113', R = '#e6002b';
            S.fill('hull', K, [[2.5, -1], [2.5, 0.16], [1.4, 0.2], [0.4, 0.22], [-1.2, 0.36], [-2.2, 0.7], [-2.2, -1]]);
            S.fill('pod', K, [[0.4, -1], [0.4, 0.39], [-0.3, 0.26], [-1.0, 0.235], [-1.5, 0.37], [-1.9, 0.52], [-1.9, -1]]);
            S.fill('hull', R, [[2.5, -1], [2.5, 1.3], [2.16, 1.3], [2.08, -1]]);
            S.fill('hull', R, [[-0.37, 0.72], [-0.37, 1.3], [-0.98, 1.3], [-0.82, 0.78]]);
            S.line('hull', R, 0.03, [[2.1, 0.215], [1.4, 0.24], [0.42, 0.265]]);
            S.name('HAAS', 'pod', -0.45, 0.35, 0.15, K, { gap: 0.04 });
            S.name('GR', 'hull', -1.15, 0.69, 0.12, K);
            S.name('TOYOTA GAZOO Racing', 'hull', -1.2, 0.545, 0.028, K, { fit: 0.62 });
            S.name('Orion180', 'hull', 0.82, 0.44, 0.04, K);
            S.num(n, 'hull', -1.6, 0.71, 0.08, K);
            S.num(n, 'top', 0, 1.82, 0.1, K, { ang: 180, fit: 0.17 });
            S.name('Vellamo', 'top', 0, 1.25, 0.035, K, { ang: 180, fit: 0.2 });
            S.patch('fwe', K); S.patch('rwTop', R); S.patch('rwBack', R);
            S.fill('rwe', R, [[-2.7, 0.84], [-2, 0.84], [-2, 1], [-2.7, 1]]);
            S.fill('fw', K, [[0.8, 1.7], [1, 1.7], [1, 2.6], [0.8, 2.6]]);
            S.name('HAAS', 'rwTop', 0, 0.17, 0.12, CHALK);
            S.name('HAAS', 'rwBack', 0, 0.48, 0.1, CHALK);
            S.name('GR', 'flap', 0.5, 0, 0.055, K, { ang: 180, both: true });
            S.name('HAAS', 'fwe', 2.07, 0.14, 0.05, CHALK);
            S.halo(CHALK);
        }],
        // 캐딜락: 오른쪽은 검정, 왼쪽은 하양에서 은색으로
        [/cadillac/i, [0.75, 0.76, 0.78], '#0b0b0d', (S, n) => {
            const K = '#0b0b0d', all = [[2.6, -1], [2.6, 1.4], [-2.3, 1.4], [-2.3, -1]];
            S.fill('hull', S.fade('hull', 2.3, -2.1, '#ffffff', '#d6d8dc', '#8f9399'), all, -1);
            S.fill('pod', S.fade('pod', 0.3, -1.8, '#eceef0', '#a9adb3'), [[0.5, -1], [0.5, 1], [-2, 1], [-2, -1]], -1);
            S.fill('podTop', S.fade('pod', 0.3, -1.8, '#eceef0', '#a9adb3'), [[0, 0.5], [0.8, 0.5], [0.8, -2], [0, -2]], -1);
            S.fill('hull', K, [[2.5, -1], [2.5, 0.16], [1.4, 0.2], [0.4, 0.2], [-2.2, 0.26], [-2.2, -1]]);
            S.fill('hull', K, [[2.5, -1], [2.5, 1.3], [1.55, 1.3], [1.45, -1]]);
            S.fill('pod', K, [[0.4, -1], [0.4, 0.35], [-0.1, 0.235], [-0.85, 0.15], [-1.9, 0.13], [-1.9, -1]]);
            for (const s of [1, -1]) {
                const c = s > 0 ? CHALK : INK;
                S.name('TWG', 'pod', -0.5, 0.36, 0.13, c, { side: s, gap: 0.05 });
                S.name('Cadillac', 'hull', -1.0, 0.7, 0.075, c, { side: s });
                S.name('Claro', 'hull', 0.82, 0.44, 0.04, c, { side: s });
                S.num(n, 'hull', -1.6, 0.71, 0.08, c, { side: s });
            }
            S.num(n, 'top', 0, 1.9, 0.1, CHALK, { ang: 180, fit: 0.17 });
            S.name('Tommy Hilfiger', 'top', 0, 2.15, 0.022, CHALK, { ang: 180, fit: 0.17 });
            S.patch('fw', K); S.patch('fwe', K); S.patch('rweR', K); S.patch('rweL', '#e4e6e9'); S.patch('rwTop', K); S.patch('rwBack', K);
            S.name('Cadillac', 'rwTop', 0, 0.17, 0.1, CHALK);
            S.name('Cadillac', 'rwBack', 0, 0.48, 0.09, CHALK);
            S.name('IFS', 'rwe', -2.33, 0.8, 0.075, CHALK, { side: 1 });
            S.name('IFS', 'rwe', -2.33, 0.8, 0.075, INK, { side: -1 });
            S.name('Cadillac', 'flap', 0.52, 0, 0.05, CHALK, { ang: 180, both: true });
        }],
    ];
    // 표에 없는 팀: 팀 색 바탕에 검은 아랫도리와 번호
    function plainSkin(S, n) {
        S.fill('hull', CARBON, [[2.5, -1], [2.5, 0.24], [0.6, 0.3], [-2.2, 0.3], [-2.2, -1]]);
        S.fill('pod', CARBON, [[0.4, -1], [0.4, 0.3], [-1.9, 0.2], [-1.9, -1]]);
        S.patch('fw', CARBON); S.patch('fwe', CARBON);
        S.num(n, 'top', 0, 1.86, 0.1, CHALK, { ang: 180, fit: 0.17, edge: INK });
        S.num(n, 'hull', -1.6, 0.71, 0.08, CHALK, { edge: INK });
    }
    function liveryOf(d) {
        const k = LIVERIES.findIndex(l => l[0].test(d.team || ''));
        return { id: k + 1, a: k < 0 ? hex(d.color) : LIVERIES[k][1] };
    }
    // 차 한 대의 도색을 그림판 S 에 그리고 그 그림을 돌려준다
    function paintSkin(S, paint, num) {
        const row = LIVERIES[paint.id - 1];
        S.reset(row ? row[2] : css(paint.a));
        (row ? row[3] : plainSkin)(S, String(num));
        return S.cv;
    }

    // ---------------------------------------------------------------- 헬멧
    // 드라이버마다 2026년 시즌에 주로 쓴 기본 헬멧을 사진 여러 장으로 보고 색 배치와 무늬를 따라 그린다.
    // 후원사·팀 로고 그림은 그리지 않고(그 자리는 색 면으로만 둔다) 후원사 이름만 평범한 글꼴로 적는다. 경기마다 바뀐 특별 헬멧은 따르지 않는다.
    // 그림은 헬멧을 위에서 내려다보며 펼친 모양이다: 한가운데가 정수리, 위쪽이 앞(바이저), 바깥 원이 아래 테두리.
    // 자리는 경도(0 앞, +는 드라이버의 오른쪽, 180 뒤)와 위도(90 정수리, 0 바이저 축 높이, -56 아래 테두리)로 적고,
    // 정수리 둘레는 위에서 본 평면 좌표(오른쪽, 뒤쪽; 단위는 도)로도 적는다.
    const RAD = Math.PI / 180;
    const LID_MAX = 150, LID_R = 0.49;          // 그림이 덮는 범위(정수리에서 잰 각도) · 그 범위가 그림 한 변에서 차지하는 비율
    const LID_RIM = 146;                        // 헬멧 아래 테두리(위도 -56)
    const LID_NEAR = 1024, LID_FAR = 256;       // 내가 탄 차의 헬멧은 크게, 나머지는 작게 그린다
    const sx = (pts, s) => s < 0 ? pts.map(p => [-p[0], p[1]]) : pts;
    // 꺾은선의 모서리를 깎아 부드러운 곡선으로
    const chaikin = (a, b) => [[a[0] * 0.75 + b[0] * 0.25, a[1] * 0.75 + b[1] * 0.25], [a[0] * 0.25 + b[0] * 0.75, a[1] * 0.25 + b[1] * 0.75]];
    function curve(pts, n) {
        for (; n > 0; n--) { const out = [pts[0]]; for (let i = 0; i + 1 < pts.length; i++) out.push(...chaikin(pts[i], pts[i + 1])); out.push(pts[pts.length - 1]); pts = out; }
        return pts;
    }
    // 다각형의 모서리만 둥글린다(변은 곧게 남긴다). k 는 모서리에서 깎아 내는 변의 비율
    function rounded(pts, k = 0.16) {
        const mix = (p, q) => [p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k], n = pts.length;
        return pts.flatMap((p, i) => { const a = mix(p, pts[(i + n - 1) % n]), b = mix(p, pts[(i + 1) % n]); return [a, [(a[0] + 2 * p[0] + b[0]) / 4, (a[1] + 2 * p[1] + b[1]) / 4], b]; });
    }

    class Lid {
        constructor(size) {
            const mk = () => { const c = document.createElement('canvas'); c.width = c.height = size; return c.getContext('2d', { willReadFrequently: true }); };
            this.S = size; this.C = size / 2; this.K = size * LID_R / LID_MAX;                 // K: 1도가 몇 픽셀인지
            this.paint = mk(); this.shine = mk(); this.g = this.paint; this.flat = null;       // paint 는 색, shine 은 반들거림(바이저·크롬은 밝게)
        }
        reset(base) {
            for (const g of [this.paint, this.shine]) { g.setTransform(1, 0, 0, 1, 0, 0); g.globalAlpha = 1; g.lineJoin = g.lineCap = 'round'; }
            this.g = this.paint; this.flat = null;
            this.paint.fillStyle = base; this.paint.fillRect(0, 0, this.S, this.S);
            this.shine.fillStyle = 'rgb(178,178,178)'; this.shine.fillRect(0, 0, this.S, this.S);
        }
        xy(lon, lat) { const r = (90 - lat) * this.K, a = lon * RAD; return [this.C + r * Math.sin(a), this.C - r * Math.cos(a)]; }
        ink(col) { const g = this.g; g.fillStyle = g.strokeStyle = this.flat || col; return g; }
        // fn 안에서 그리는 것은 색이 아니라 반들거림(0 무광 ~ 1 거울)으로 들어간다
        gloss(v, fn) { const g = this.g, k = Math.round(v * 255); this.g = this.shine; this.flat = `rgb(${k},${k},${k})`; fn(); this.g = g; this.flat = null; }
        lgrad(a, b, ...cols) {                  // 위도 a 에서 b 로 가며 바뀌는 색
            const gr = this.g.createRadialGradient(this.C, this.C, (90 - a) * this.K, this.C, this.C, (90 - b) * this.K);
            cols.forEach((c, i) => gr.addColorStop(i / (cols.length - 1), c));
            return gr;
        }
        tgrad(y0, y1, ...cols) {                // 위에서 본 평면에서 앞뒤로 바뀌는 색
            const gr = this.g.createLinearGradient(this.C, this.C + y0 * this.K, this.C, this.C + y1 * this.K);
            cols.forEach((c, i) => gr.addColorStop(i / (cols.length - 1), c));
            return gr;
        }

        // ---- 경도·위도로 그리기
        // 꺾은선을 그림 위의 길로 옮긴다. fine 이면 변을 잘게 나눠 위도선을 따라 휘게 한다
        trace(pts, close = true, fine = true) {
            const g = this.g, n = pts.length;
            g.beginPath();
            for (let i = 0; i < (close ? n : n - 1); i++) {
                const a = pts[i], b = pts[(i + 1) % n], k = fine ? Math.max(1, Math.ceil(Math.abs(b[0] - a[0]) / 3)) : 1;
                for (let s = i ? 1 : 0; s <= k; s++) {
                    const p = this.xy(a[0] + (b[0] - a[0]) * s / k, a[1] + (b[1] - a[1]) * s / k);
                    if (i || s) g.lineTo(p[0], p[1]); else g.moveTo(p[0], p[1]);
                }
            }
            if (close) g.closePath();
            return g;
        }
        poly(col, pts) { this.ink(col); this.trace(pts).fill(); }
        both(col, pts) { this.poly(col, pts); this.poly(col, sx(pts, -1)); }
        cap(col, lat) { const g = this.ink(col); g.beginPath(); g.arc(this.C, this.C, (90 - lat) * this.K, 0, 7); g.fill(); }
        // 두 위도 사이의 띠. 경도를 주지 않으면 한 바퀴
        band(col, lo, hi, a, b) {
            if (a != null) return this.poly(col, [[a, hi], [b, hi], [b, lo], [a, lo]]);
            const g = this.ink(col);
            g.beginPath(); g.arc(this.C, this.C, (90 - lo) * this.K, 0, 7); g.arc(this.C, this.C, (90 - hi) * this.K, 0, 7); g.fill('evenodd');
        }
        // 헬멧 겉면에서 반지름 r(도)인 다각형. 위도가 낮을수록 그림이 옆으로 늘어나므로 그만큼 넓게 잡아야 헬멧 위에서 둥글다
        around(lon, lat, r, n = 14, a0 = 0, inner = 1) {
            const c = Math.max(0.25, Math.cos(lat * RAD));
            return Array.from({ length: n }, (_, k) => { const t = a0 + k / n * Math.PI * 2, q = k % 2 ? r * inner : r; return [lon + q * Math.cos(t) / c, lat + q * Math.sin(t)]; });
        }
        dot(col, lon, lat, r) { this.poly(col, this.around(lon, lat, r, 18)); }
        star(col, lon, lat, r, w = 0) {         // w 가 있으면 테두리만
            const pts = this.around(lon, lat, r, 10, Math.PI / 2, 0.42);
            if (w) this.line(col, w, pts, true); else this.poly(col, pts);
        }
        // 줄. 가는 줄은 그냥 긋고, 굵은 줄은 헬멧 겉면에서 잰 굵기가 고르도록 마디마다 네모와 동그라미를 이어 붙인다
        line(col, w, pts, close = false) {
            if (w * this.K < 2.6) { const g = this.ink(col); g.lineWidth = Math.max(1, w * this.K * 1.25); this.trace(pts, close).stroke(); return; }
            const P = [], n = pts.length, h = w / 2;
            for (let i = 0; i < (close ? n : n - 1); i++) {
                const a = pts[i], b = pts[(i + 1) % n], k = Math.max(1, Math.ceil(Math.hypot(b[0] - a[0], b[1] - a[1]) / 4));
                for (let s = i ? 1 : 0; s <= k; s++) P.push([a[0] + (b[0] - a[0]) * s / k, a[1] + (b[1] - a[1]) * s / k]);
            }
            P.forEach((p, i) => {
                this.poly(col, this.around(p[0], p[1], h, 10));
                if (!i) return;
                const q = P[i - 1], c = Math.max(0.25, Math.cos((p[1] + q[1]) / 2 * RAD)), dx = (p[0] - q[0]) * c, dy = p[1] - q[1], l = Math.hypot(dx, dy) || 1;
                const nx = -dy / l * h / c, ny = dx / l * h;
                this.poly(col, [[q[0] + nx, q[1] + ny], [p[0] + nx, p[1] + ny], [p[0] - nx, p[1] - ny], [q[0] - nx, q[1] - ny]]);
            });
        }
        pair(col, w, pts, close = false) { this.line(col, w, pts, close); this.line(col, w, sx(pts, -1), close); }
        // 번호: 위도선을 따라 글자를 하나씩 세운다(읽는 방향은 밖에서 봤을 때 왼쪽에서 오른쪽). col 이 없으면 테두리만
        num(str, lon, lat, h, col, edge, ew = 0.07) {
            const g = this.g, t = (90 - lat) * RAD, px = h * this.K, adv = h * 0.6 / Math.max(0.3, Math.cos(lat * RAD)), s = String(str);
            g.font = `italic 900 ${px}px "Arial Black", Arial, Helvetica, sans-serif`; g.textAlign = 'center'; g.textBaseline = 'middle'; g.lineJoin = 'round';
            [...s].forEach((ch, i) => {
                const a = lon + ((s.length - 1) / 2 - i) * adv, p = this.xy(a, lat);
                g.save(); g.translate(p[0], p[1]); g.rotate(a * RAD + Math.PI); g.scale(t / Math.sin(t), 1);
                if (edge) { g.lineWidth = px * ew * 2; g.strokeStyle = this.flat || edge; g.strokeText(ch, 0, 0); }
                if (col) { g.fillStyle = this.flat || col; g.fillText(ch, 0, 0); }
                g.restore();
            });
        }
        // 이름: 번호처럼 위도선을 따라 한 자씩 세우되 평범한 글꼴로 적는다(후원사 이름에 쓴다). fit(경도, 도)보다 길면 그만큼 줄인다
        name(str, lon, lat, h, col, fit = 0, edge = '') {
            const g = this.g, t = (90 - lat) * RAD, c = Math.max(0.3, Math.cos(lat * RAD)), s = [...String(str)];
            let px = h * this.K;
            g.font = `700 ${px}px Arial, Helvetica, sans-serif`;
            let ws = s.map(ch => g.measureText(ch).width / this.K / c), W = ws.reduce((a, b) => a + b, 0);
            if (fit && W > fit) { const k = fit / W; px *= k; ws = ws.map(w => w * k); W = fit; g.font = `700 ${px}px Arial, Helvetica, sans-serif`; }
            g.textAlign = 'center'; g.textBaseline = 'middle'; g.lineJoin = 'round';
            let a = lon + W / 2;
            s.forEach((ch, i) => {
                a -= ws[i] / 2;
                if (ch !== ' ') {
                    const p = this.xy(a, lat);
                    g.save(); g.translate(p[0], p[1]); g.rotate(a * RAD + Math.PI); g.scale(t / Math.sin(t), 1);
                    if (edge) { g.lineWidth = px * 0.13; g.strokeStyle = this.flat || edge; g.strokeText(ch, 0, 0); }
                    g.fillStyle = this.flat || col; g.fillText(ch, 0, 0);
                    g.restore();
                }
                a -= ws[i] / 2;
            });
        }
        names(str, lon, lat, h, col, fit = 0, edge = '') { this.name(str, lon, lat, h, col, fit, edge); this.name(str, -lon, lat, h, col, fit, edge); }
        // 앞에서 정수리를 넘어 뒤로 가는 가운데 줄. w 는 헬멧 겉면에서 잰 절반 폭(도), front·rear 는 줄이 끝나는 위도
        stripe(col, w, front, rear) {
            const d = lat => Math.asin(Math.min(1, Math.sin(w * RAD) / Math.cos(lat * RAD))) / RAD, top = 90 - w, R = [];
            for (let lat = front; lat < top; lat += 2) R.push([d(lat), lat]);
            R.push([90, top]);
            for (let lat = top - 1; lat > rear; lat -= 2) R.push([180 - d(lat), lat]);
            R.push([180 - d(rear), rear]);
            this.ink(col); this.trace(R.concat(sx(R, -1).reverse()), true, false).fill();
        }
        // 같은 줄의 한 토막(정수리를 넘지 않는 부분). back 이면 뒤통수 쪽
        slab(col, w, lo, hi, back = false) {
            const d = lat => Math.asin(Math.min(1, Math.sin(w * RAD) / Math.cos(lat * RAD))) / RAD, R = [];
            for (let lat = lo; lat < hi; lat += 2) R.push([back ? 180 - d(lat) : d(lat), lat]);
            R.push([back ? 180 - d(hi) : d(hi), hi]);
            this.ink(col); this.trace(R.concat(sx(R, -1).reverse()), true, false).fill();
        }

        // ---- 위에서 본 평면(오른쪽 x, 뒤쪽 y; 단위는 도)으로 그리기 — 정수리 둘레에 쓴다
        tp(x, y) { return [this.C + x * this.K, this.C + y * this.K]; }
        tpath(pts, close = true) {
            const g = this.g; g.beginPath();
            pts.forEach((p, i) => { const q = this.tp(p[0], p[1]); if (i) g.lineTo(q[0], q[1]); else g.moveTo(q[0], q[1]); });
            if (close) g.closePath();
            return g;
        }
        tpoly(col, pts) { this.ink(col); this.tpath(pts).fill(); }
        tboth(col, pts) { this.tpoly(col, pts); this.tpoly(col, sx(pts, -1)); }
        tline(col, w, pts, close = false) { const g = this.ink(col); g.lineWidth = Math.max(1, w * this.K); this.tpath(pts, close).stroke(); }
        tdot(col, x, y, rx, ry = rx, rot = 0, w = 0) {      // 타원. w 가 있으면 테두리만
            const g = this.ink(col), p = this.tp(x, y);
            g.beginPath(); g.ellipse(p[0], p[1], rx * this.K, ry * this.K, rot, 0, 7);
            if (w) { g.lineWidth = Math.max(1, w * this.K); g.stroke(); } else g.fill();
        }
        tstar(col, x, y, r) { this.tpoly(col, Array.from({ length: 10 }, (_, k) => { const t = -Math.PI / 2 + k * Math.PI / 5, q = k % 2 ? r * 0.42 : r; return [x + q * Math.cos(t), y + q * Math.sin(t)]; })); }
        top(str, x, y, h, col, edge, ew = 0.08) {          // 정수리의 번호(앞쪽이 글자의 위)
            const g = this.g, px = h * this.K, p = this.tp(x, y);
            g.font = `italic 900 ${px}px "Arial Black", Arial, Helvetica, sans-serif`; g.textAlign = 'center'; g.textBaseline = 'middle'; g.lineJoin = 'round';
            if (edge) { g.lineWidth = px * ew * 2; g.strokeStyle = this.flat || edge; g.strokeText(str, p[0], p[1]); }
            g.fillStyle = this.flat || col; g.fillText(str, p[0], p[1]);
        }
        // fn 이 그리는 것을 위도 lat 위쪽(정수리 원판) 안에 가둔다. half 가 -1 이면 그 앞쪽 절반, 1 이면 뒤쪽 절반만
        crown(lat, fn, half = 0) {
            const g = this.g, r = (90 - lat) * this.K;
            g.save(); g.beginPath();
            if (half) g.arc(this.C, this.C + half * r * 0.08, r, half < 0 ? Math.PI : 0, half < 0 ? Math.PI * 2 : Math.PI); else g.arc(this.C, this.C, r, 0, 7);
            g.clip(); fn(); g.restore();
        }

        // ---- 무늬
        // 미로처럼 구불구불한 줄: 겉면을 칸으로 나누고, 선이 빈칸을 하나씩 차지하며 기어간다(가던 방향을 더 자주 고른다)
        maze(col, w, cell, seed, lo = -58, hi = 84) {
            const rnd = rng(seed), rows = [];
            for (let lat = hi; lat > lo; lat -= cell) rows.push({ lat, n: Math.max(3, Math.round(360 * Math.cos(lat * RAD) / cell)), off: rnd() });
            for (const r of rows) r.used = new Uint8Array(r.n);
            const at = (r, c) => [(c + rows[r].off) / rows[r].n * 360 - 180 + (rnd() - 0.5) * cell * 0.2 / Math.max(0.3, Math.cos(rows[r].lat * RAD)), rows[r].lat + (rnd() - 0.5) * cell * 0.2];
            for (let t = rows.length * 80; t > 0; t--) {
                let r = rnd() * rows.length | 0, c = rnd() * rows[r].n | 0, dir = -1;
                if (rows[r].used[c]) continue;
                const pts = [];
                for (let len = 4 + (rnd() * 14 | 0); len > 0; len--) {
                    rows[r].used[c] = 1;
                    const p = at(r, c);
                    if (pts.length) p[0] += Math.round((pts[pts.length - 1][0] - p[0]) / 360) * 360;       // 뒤통수의 이음매를 넘어가도 끊기지 않게
                    pts.push(p);
                    const next = [];
                    [[0, 1], [0, -1], [1, 0], [-1, 0]].forEach(([dr, dc], k) => {
                        const rr = r + dr;
                        if (rr < 0 || rr >= rows.length) return;
                        const cc = dr ? mod(Math.round((c + rows[r].off) / rows[r].n * rows[rr].n - rows[rr].off), rows[rr].n) : mod(c + dc, rows[r].n);
                        if (!rows[rr].used[cc]) for (let m = k === dir ? 3 : 1; m > 0; m--) next.push([rr, cc, k]);
                    });
                    if (!next.length) break;
                    [r, c, dir] = next[rnd() * next.length | 0];
                }
                if (pts.length > 1) this.line(col, w, curve(pts, 2)); else this.dot(col, pts[0][0], pts[0][1], w * 0.7);
            }
        }
        // 양 끝이 뾰족한 굵은 줄기
        ribbon(col, pts, w) {
            const n = pts.length, A = [], B = [];
            for (let i = 0; i < n; i++) {
                const a = pts[Math.max(0, i - 1)], b = pts[Math.min(n - 1, i + 1)], c = Math.max(0.25, Math.cos(pts[i][1] * RAD));
                const dx = (b[0] - a[0]) * c, dy = b[1] - a[1], l = Math.hypot(dx, dy) || 1, h = w / 2 * Math.pow(Math.sin(Math.PI * i / (n - 1)), 0.6);
                A.push([pts[i][0] - dy / l * h / c, pts[i][1] + dx / l * h]); B.push([pts[i][0] + dy / l * h / c, pts[i][1] - dx / l * h]);
            }
            this.poly(col, A.concat(B.reverse()));
        }
        // 물결치며 흐르는 줄기 여러 가닥(불꽃이나 물감이 흐른 무늬처럼)
        streaks(cols, seed, n, w, lo = -56, hi = 80) {
            const rnd = rng(seed);
            for (let i = 0; i < n; i++) {
                const lat = lo + rnd() * (hi - lo), lon = rnd() * 360 - 180, c = Math.max(0.3, Math.cos(lat * RAD));
                const len = (18 + rnd() * 36) / c, amp = 2 + rnd() * 5, ph = rnd() * 6.28, k = (0.6 + rnd() * 0.9) * Math.PI * 2 / 18, tilt = (rnd() - 0.5) * 14, pts = [];
                for (let t = 0; t <= 18; t++) pts.push([lon + len * t / 18, clamp(lat + amp * Math.sin(ph + t * k) + tilt * t / 18, -88, 88)]);
                this.ribbon(cols[i % cols.length], pts, w * (0.5 + rnd()));
            }
        }
        // 성운: 어두운 바탕 위에 번지는 빛덩이와 작은 별
        nebula(cols, seed, n) {
            const g = this.g, rnd = rng(seed), S = this.S;
            for (let i = 0; i < n; i++) {
                const x = rnd() * S, y = rnd() * S, r = (0.05 + 0.09 * rnd()) * S, c = hex(cols[i % cols.length]).map(v => Math.round(v * 255)), gr = g.createRadialGradient(x, y, 0, x, y, r);
                gr.addColorStop(0, `rgba(${c},0.6)`); gr.addColorStop(1, `rgba(${c},0)`);
                g.fillStyle = this.flat || gr; g.fillRect(x - r, y - r, r * 2, r * 2);
            }
            g.fillStyle = this.flat || 'rgba(255,255,255,0.85)';
            for (let i = 0; i < n * 4; i++) g.fillRect(rnd() * S, rnd() * S, S / 420, S / 420);
        }
        // 정수리의 작은 네모 점들(모눈에 맞춰 흩뿌린다). r0~r1 은 정수리에서 잰 거리
        flecks(col, seed, n, size, r0, r1) {
            const rnd = rng(seed);
            for (let i = 0; i < n; i++) {
                const a = rnd() * Math.PI * 2, r = r0 + (r1 - r0) * Math.sqrt(rnd()), x = Math.round(r * Math.cos(a) / size) * size, y = Math.round(r * Math.sin(a) / size) * size;
                this.tpoly(col, [[x, y], [x + size, y], [x + size, y + size], [x, y + size]]);
            }
        }
        // 정수리의 삼각형 모자이크
        mosaic(cols, seed, r, cell) {
            const rnd = rng(seed), h = cell * 0.866, pick = () => cols[rnd() * cols.length | 0];
            for (let j = -Math.ceil(r / h); j < r / h; j++) for (let i = -Math.ceil(r / cell) - 1; i < r / cell + 1; i++) {
                const x = i * cell + (j & 1 ? cell / 2 : 0), y = j * h;
                this.tpoly(pick(), [[x, y], [x + cell, y], [x + cell / 2, y + h]]);
                this.tpoly(pick(), [[x + cell, y], [x + cell * 1.5, y + h], [x + cell / 2, y + h]]);
            }
        }

        // ---- 모든 헬멧에 공통인 부분
        // 바이저: 유리(위에서 아래로 top → bot 으로 바뀌는 색), 위쪽의 띠, 고무 테두리, 양옆 축
        visor(top, bot, strip) {
            const half = [[0, 25], [40, 25], [62, 20.5], [76, 11], [83, 3], [76, -5.5], [60, -12], [0, -14]];
            const eye = half.concat(sx(half.slice(1, -1), -1).reverse());
            const band = [[0, 25], [40, 25], [62, 20.5], [72, 13.6], [66, 8.6], [56, 13], [40, 16.6], [0, 16.6]];
            this.poly(this.lgrad(25, -14, top, bot), eye);
            this.poly(strip, band.concat(sx(band.slice(1, -1), -1).reverse()));
            this.line('#08080a', 1.2, eye, true);
            for (const s of [-1, 1]) { this.dot('#17181c', s * 87, 3, 4.4); this.dot('#50535a', s * 87, 3, 1.7); }
            this.gloss(1, () => this.poly('', eye));
        }
        // 턱 통풍구와 아래 고무 테두리
        trim() {
            this.both('#111215', [[6, -18.6], [22, -18], [22, -21.4], [6, -22]]);
            this.band('#0a0a0c', -90, -56);
            this.gloss(0.2, () => this.band('', -90, -56));
        }
        // 색(RGB)과 반들거림(A)을 한 장으로
        pixels() {
            const a = this.paint.getImageData(0, 0, this.S, this.S).data, b = this.shine.getImageData(0, 0, this.S, this.S).data;
            for (let i = 3; i < a.length; i += 4) a[i] = b[i - 3];
            return new Uint8Array(a.buffer);
        }
    }

    const WHITE_LID = '#f4f4f2';
    // 메르세데스 드라이버 정수리의 검은 원과 그 둘레의 무지갯빛 고리
    function iris(L, outer, inner) {
        const g = L.g, c = g.createConicGradient ? g.createConicGradient(0, L.C, L.C) : null;
        if (c) ['#7a3cf0', '#3a6cf0', '#22c8c0', '#3a6cf0', '#b04af0', '#7a3cf0'].forEach((h, i, a) => c.addColorStop(i / (a.length - 1), h));
        L.cap(c || '#6a4cf0', outer); L.cap('#0c0c10', inner);
    }
    // 호주 국기 귀퉁이의 영국 국기 조각(파랑 바탕에 흰·빨강 십자와 대각선). a·b 는 가운데, w·h 는 절반 크기, top 이면 정수리 평면 좌표
    function jack(L, a, b, w, h, top) {
        const fill = (c, p) => top ? L.tpoly(c, p) : L.poly(c, p), rule = (c, t, p) => top ? L.tline(c, t, p) : L.line(c, t, p);
        fill('#20398f', [[a - w, b - h], [a + w, b - h], [a + w, b + h], [a - w, b + h]]);
        for (const [c, t] of [[WHITE_LID, 1.5], ['#d8281e', 0.7]]) {
            rule(c, t * 0.8, [[a - w, b - h], [a + w, b + h]]); rule(c, t * 0.8, [[a - w, b + h], [a + w, b - h]]);
            rule(c, t * 1.3, [[a - w, b], [a + w, b]]); rule(c, t * 1.3, [[a, b - h], [a, b + h]]);
        }
    }

    // 약어: [바탕색, 바이저 위쪽 색, 바이저 아래쪽 색, 바이저 띠 색, 그리는 함수(L 그림판, n 차 번호)]
    const HELMETS = {
        // 노리스 — 형광 연두 바탕을 검정 미로 선이 정수리부터 턱까지 덮는다. 정수리에 금색 번호
        NOR: ['#d3f01f', '#22252b', '#4b5058', WHITE_LID, (L, n) => {
            L.maze('#0b1016', 4.3, 10.5, 11);
            L.tdot('#d3f01f', 0, 1, 11); L.top(n, 0, 1.5, 18, '#c9a227', '#3a2c08');
        }],
        // 피아스트리 — 산호 빨강 바탕에 형광 노랑·검정 가로 층, 아래쪽 파란 지그재그, 이마 가운데 노랑, 정수리에 줄무늬 원판과 번호·호주 국기
        PIA: ['#f0503a', '#1c3fb0', '#31b4cc', WHITE_LID, (L, n) => {
            const Y = '#e2ef3c', K = '#10142c', B = '#3a9ee0', R = '#f0503a', F = '#20398f';
            L.band(Y, 31, 46);                                                                          // 위쪽 형광 노랑 띠
            L.band(K, 1.5, 31, 84, 276); L.band(Y, -6, 1.5, 84, 276);                                   // 바이저 뒤로 검정 넓은 띠, 그 아래 노랑 줄
            L.band(Y, -19, -15, 58, 302);
            L.band(K, -41, -24, 36, 324);                                                               // 아래쪽 남색 띠와 파란 지그재그
            for (let a = 36; a < 324; a += 8) L.line(B, 1.4, [[a, -38.5], [a + 4, -26.5], [a + 8, -38.5]]);
            L.poly(Y, [[-30, -14], [30, -14], [24, -27], [-24, -27]]);                                  // 턱 위쪽 노랑
            L.both(R, [[21, 25], [40, 25], [58, 21.5], [58, 46], [21, 46]]);                            // 이마: 가운데 노랑, 관자놀이는 산호 빨강
            L.band(F, 31, 46, 150, 210);                                                                // 뒤통수 위: 호주 국기
            jack(L, 199, 38.5, 8, 6);
            for (const [a, b] of [[158, 36], [167, 42], [176, 35], [171, 38.5], [185, 41]]) L.dot(WHITE_LID, a, b, 1.3);
            for (const s of [-1, 1]) {
                jack(L, s * 43, 37, 8, 6);
                L.poly(F, sx([[90, 11], [126, 11], [126, 29], [90, 29]], s)); jack(L, s * 99, 23.5, 8, 5);       // 옆의 호주 국기
                for (const [a, b] of [[112, 16], [120, 21], [114, 26], [121, 14]]) L.dot(WHITE_LID, s * a, b, 1.2);
            }
            L.cap(R, 46); L.cap(K, 50);
            L.crown(50, () => { for (let y = -42; y <= 42; y += 7) L.tline(B, 3, [[-45, y], [45, y]]); });       // 정수리: 남색 원판에 파란 가로 줄
            L.tpoly(F, [[-14, 19], [14, 19], [14, 35], [-14, 35]]); jack(L, -7, 23.5, 7, 4.5, true);    // 원판 뒤쪽의 호주 국기
            for (const [x, y] of [[5, 23], [9.5, 28], [4.5, 31.5], [-6.5, 31]]) L.tdot(WHITE_LID, x, y, 1.1);
            L.top(n, 0, -5, 25, '#f3d12a', '#d8281e');
        }],
        // 베르스타펜 — 흰 바탕, 정수리에 빨간 원과 흰 사자 문양, 옆에 노란 원반과 빨간 면, 아래에 남색 띠, 뒤에 파란 번호
        VER: [WHITE_LID, '#5b2bd8', '#2a44dc', '#101014', (L, n) => {
            const R = '#d91e2b', D = '#a8121e', B = '#262d9e', Y = '#f6c81a';
            L.both(B, [[58, -35], [100, -27], [180, -23], [180, -56], [58, -56]]);                      // 아래 남색 띠(앞으로 갈수록 낮아진다)와 그 위의 흰 줄
            L.both(WHITE_LID, [[70, -37], [150, -31], [150, -34.5], [70, -40.5]]);
            L.both(R, [[14, -16], [46, -15], [58, -35], [40, -52], [20, -39]]);                         // 턱 양옆: 빨강 두 가지와 흰색의 각진 조각
            L.both(D, [[14, -16], [30, -15.5], [29, -29], [20, -39]]);
            L.both(WHITE_LID, [[34, -22], [46, -22], [49, -34], [39, -40]]);
            L.band(B, -56, -50.5, -58, 58);
            for (const s of [-1, 1]) {
                L.poly(R, sx([[110, 19], [142, 23], [174, 11], [146, -7], [112, -3]], s));              // 후원사 그림 자리: 모양 없이 빨간 면으로만
                L.dot(Y, s * 101, 9, 12.5);
            }
            L.band(B, 41.2, 42, -164, 164); L.band(B, 52.2, 53);                                        // 정수리 둘레의 흰 고리: 파란 가는 테두리와 빨간 별
            for (const a of [-138, -46, 46, 138]) L.star(R, a, 47, 3.3);
            L.cap(R, 54);
            L.tpoly(WHITE_LID, Array.from({ length: 28 }, (_, k) => { const t = k / 28 * Math.PI * 2, r = k % 2 ? 22 : 31; return [r * Math.sin(t), -r * Math.cos(t)]; }));   // 사자: 뾰족한 갈기
            L.tdot(R, 0, 0, 17.5);
            L.tpoly(WHITE_LID, [[0, -13], [9, -4], [5.5, 10], [0, 14], [-5.5, 10], [-9, -4]]);           // 얼굴
            L.tboth(R, [[2, -3.4], [6.4, -1.8], [2.8, 0.8]]); L.tpoly(R, [[-1.9, 6.4], [1.9, 6.4], [0, 10.2]]);
            L.num(n, 180, 40, 14, B);
        }],
        // 하자르 — 세나식 노랑에 남색 은하(보라·붉은 성운) 면, 보라 가는 줄. 정수리 앞쪽 절반은 은하, 뒤쪽 노랑 위에 큰 번호
        HAD: ['#131a45', '#191b23', '#3d4254', '#0d0d10', (L, n) => {
            const Y = '#efe41c', P = '#8b3fc2', N = '#131a45', sky = () => L.nebula(['#7b2fb0', '#c0304a', '#2a5ad0'], 6, 46);
            sky();
            L.both(P, [[24, 51], [84, 45], [150, 31], [180, 28], [180, 15.5], [150, 17.5], [86, 29.5], [36, 33.5]]);    // 위쪽 노란 줄(아래 가장자리 보라)
            L.both(Y, [[24, 51], [84, 45], [150, 31], [180, 28], [180, 18], [150, 20], [86, 32], [34, 36]]);
            L.band(Y, 26, 46, 138, 222); L.band(N, 35.6, 36.6, 138, 222); L.band(N, 39.4, 40.4, 138, 222);   // 뒤통수 위: 노랑에 짙은 가는 줄 둘
            L.both(P, [[40, -13], [90, -20], [178, -40], [178, -44], [90, -24], [42, -17]]);             // 아래쪽 노란 줄(위 가장자리 보라)
            L.both(Y, [[40, -15], [90, -22], [178, -42], [178, -50], [90, -38], [44, -50]]);
            L.poly(Y, [[-42, -15], [42, -15], [46, -50], [-46, -50]]);                                  // 턱 노랑, 맨 아래는 남색
            L.band(N, -56, -50, -72, 72);
            L.pair(P, 2, [[8, 30], [30, 50]]); L.pair(P, 2, [[21, 28], [45, 48]]);                       // 이마의 보라 사선
            L.poly(L.lgrad(-8, -56, Y, Y, '#f08a1a'), [[150, -8], [210, -8], [216, -56], [144, -56]]);  // 뒤 아래 가운데의 큰 노란 면(아래로 갈수록 주황)
            for (const s of [-1, 1]) L.dot(Y, s * 101, 9, 12);
            L.band(N, 44, 49); L.band(P, 49, 51); L.cap(Y, 51);
            L.crown(54, () => { L.cap(N, 54); sky(); }, -1);
            L.tdot('#0c0c10', 0, 16, 19, 7.5, -0.35, 1.2); L.top(n, 0, 16, 26, '#0c0c10');                // 번호와 그 둘레의 궤도
        }],
        // 러셀 — 밝은 청록 하늘색. 이마 옆에서 뒤통수로 도는 검정 띠 두 줄, 옆에 속이 빈 큰 번호, 정수리에 무지갯빛 고리
        RUS: ['#4ab6dc', '#2a1650', '#3f2080', '#0e0e12', (L, n) => {
            const K = '#0e0e12', N = '#17477e';
            L.both(K, [[22, 55], [64, 54], [150, 51], [180, 50], [180, 36], [150, 37], [70, 38], [33, 39]]);
            L.both(K, [[60, 34], [150, 32], [180, 31], [180, 24], [150, 25], [82, 27]]);
            for (const s of [-1, 1]) L.num(n, s * 130, -6, 30, null, N, 0.04);
            L.pair(N, 0.9, [[58, -29], [92, -29], [100, -36], [180, -36]]); L.pair(N, 0.9, [[64, -43], [120, -43], [128, -49], [180, -49]]);
            L.poly(K, [[-16, -37], [16, -37], [13, -51], [-13, -51]]);                                  // 턱 아래 검정 판
            iris(L, 59, 73);
        }],
        // 안토넬리 — 위는 흰색, 아래는 빨강·초록·파랑이 계단처럼 꺾이는 가로 줄(이탈리아 삼색), 이마에 파란 방패, 파란 외곽선 별
        ANT: [WHITE_LID, '#2a1650', '#3f2080', '#0e0e12', (L, n) => {
            const R = '#e8432c', G = '#2ec04e', B = '#2440a8';
            L.both(B, [[138, 31], [180, 31], [180, 10], [146, 10]]);
            L.both(R, [[84, 10], [180, 10], [180, -9], [112, -9], [104, -3], [84, -3]]);
            L.both(G, [[64, -15], [104, -15], [112, -21], [180, -21], [180, -9], [112, -9], [104, -3], [70, -3]]);
            L.both(B, [[62, -28], [180, -30], [180, -34], [62, -32]]);
            L.both(G, [[50, -38], [122, -38], [122, -43], [50, -43]]); L.both(R, [[50, -43], [180, -43], [180, -56], [50, -56]]);
            for (const s of [-1, 1]) { L.star(B, s * 152, 1, 5.5, 1.1); L.star(B, s * 122, -49.5, 4.2, 1.1); }
            L.both(B, [[24, -15], [32, -15], [36, -44], [28, -44]]); L.both(G, [[36, -16], [58, -15], [50, -40], [40, -40]]);   // 턱 옆의 파랑·초록
            L.line(R, 0.9, [[-25, 26], [25, 26], [31, 46], [0, 58.5], [-31, 46]], true);
            L.poly(B, [[-21, 28], [21, 28], [27, 45], [0, 55.5], [-27, 45]]);
            iris(L, 60, 73);
        }],
        // 르클레르 — 위 절반 빨강, 아래 절반 흰색, 청록 가는 선, 옆 경계에 큰 흰 번호, 정수리에 흰 줄
        LEC: [WHITE_LID, '#c9621c', '#ebb53a', '#c3252b', (L, n) => {
            const R = '#d42a30', C = '#38c6d6';
            L.cap(R, 4); L.both(R, [[84, 5], [180, 5], [180, -3], [120, 0]]);
            L.tpoly(WHITE_LID, [[-3.6, -42], [3.6, -42], [3.6, 16], [-3.6, 16]]);                        // 정수리 앞쪽의 흰 줄과 그 둘레의 청록 선
            L.tline(C, 0.8, [[-13, -46], [-19, -14], [-13, 30], [13, 30], [19, -14], [13, -46]]);
            L.pair(C, 0.8, [[34, 36], [84, 26], [150, 30], [180, 30]]); L.pair(C, 0.8, [[58, -20], [108, -20], [118, -27], [180, -27]]);
            L.pair(C, 0.8, [[8, -30], [44, -30], [54, -20]]);
            L.pair(R, 2.6, [[88, -24], [98, -35], [180, -35]]);                                         // 흰 면의 빨간 줄
            for (const s of [-1, 1]) L.num(n, s * 124, 0, 23, WHITE_LID, '#111114', 0.07);
        }],
        // 해밀턴 — 레몬 노랑 한 가지에 빨강 가는 각진 선, 옆에 작은 빨간 별 세 개씩, 뒤 위쪽 옆에 번호
        HAM: ['#f1e52c', '#5a5e66', '#b9bdc6', WHITE_LID, (L, n) => {
            const R = '#d8281e';
            L.pair(R, 0.8, [[26, 42], [72, 34], [122, 36], [150, 26], [180, 26]]); L.pair(R, 0.8, [[84, 19], [112, 19], [120, 12], [180, 12]]);
            L.pair(R, 0.8, [[60, -19], [102, -19], [112, -27], [180, -27]]); L.pair(R, 0.8, [[70, -35], [126, -35], [134, -43], [180, -43]]);
            L.pair(R, 0.8, [[10, -30], [40, -30], [50, -22]]);
            L.tline(R, 0.8, [[-13, -30], [-17, -6], [-12, 26], [0, 31], [12, 26], [17, -6], [13, -30]]);
            for (const s of [-1, 1]) {
                for (const a of [112, 120, 128]) { L.star(R, s * a, 4, 3.1); L.star(R, s * (a + 16), -10, 3.1); }
                L.star(R, s * 160, -19, 3.6, 0.8);
                L.num(n, s * 150, 37, 12, '#f1e52c', R, 0.08);
            }
            L.band('#0c0c0e', -56, -53.5);
        }],
        // 알본 — 유광 흰색, 정수리를 덮는 짙은 파란 돔, 옆의 크롬 조각과 검정 번개 줄, 뒤에 하늘색 번호와 작은 태국 국기
        ALB: ['#f3f4f6', '#8b9199', '#e0e4e9', '#5fc2e6', (L, n) => {
            const B = '#2a2f9a', K = '#0d0e11';
            const chrome = c => { L.both(c, [[90, 28], [128, 30], [140, 16], [120, 6], [96, 10]]); L.both(c, [[56, 44], [80, 42], [84, 32], [62, 34]]); L.both(c, [[142, -8], [170, -4], [176, -22], [150, -22]]); };
            chrome('#d6cfb8'); L.gloss(1, () => chrome(''));
            L.pair(K, 5.5, [[94, -9], [126, -9], [116, -25], [150, -25], [140, -45]]);
            L.pair(K, 0.9, [[38, -30], [80, -37], [100, -52]]); L.pair(K, 0.9, [[60, 30], [90, 6], [150, 2], [176, 20]]);
            L.tdot(B, 0, 3, 34, 44);
            L.num(n, 180, 34, 13, '#86bdea', '#2a2f9a', 0.05);
            ['#d8281e', '#f3f4f6', '#2a2f9a', '#f3f4f6', '#d8281e'].forEach((c, i) => L.poly(c, [[175.5 + i * 1.8, 20], [177.3 + i * 1.8, 20], [177.3 + i * 1.8, 25], [175.5 + i * 1.8, 25]]));
        }],
        // 사인츠 — 파란 돔 아래로 스페인 국기색: 빨강과 노랑이 각진 계단 무늬로 섞이고 옆에 빨간 번호
        SAI: ['#f6c61c', '#17181d', '#454a55', '#0d0d10', (L, n) => {
            const R = '#d9281f', B = '#2c50d8', Y = '#f6c61c';
            L.both(R, [[18, 50], [180, 50], [180, 30], [150, 30], [140, 21], [102, 21], [92, 30], [18, 30]]);
            L.both(R, [[58, -17], [180, -15], [180, -56], [58, -56]]);
            L.both(Y, [[70, -17], [90, -17], [112, -42], [92, -42]]); L.both(Y, [[122, -16], [140, -16], [160, -40], [142, -40]]);
            for (const s of [-1, 1]) L.num(n, s * 124, 3, 17, R, '#9c1710', 0.05);
            L.star(WHITE_LID, 180, -32, 5, 1.1);
            L.poly(B, [[-22, -15], [22, -15], [16, -52], [-16, -52]]);                                  // 턱: 가운데 파랑, 양옆 빨강·노랑
            L.both(R, [[22, -15], [56, -16], [58, -56], [17, -52]]); L.both(Y, [[30, -22], [50, -20], [44, -40], [30, -36]]);
            L.poly(B, [[-52, 50], [52, 50], [46, 26], [-46, 26]]); L.cap(B, 50);
        }],
        // 알론소 — 파란 돔(은빛 화살 둘)과 이마, 금빛 노랑 몸통에 하늘색 고리, 옆에 빨강–노랑–빨강 사선, 뒤 아래 파랑
        ALO: ['#f0cc22', '#1b9fb3', '#70e0d2', '#0d4a3c', (L, n) => {
            const B = '#2848c8', C = '#4ab4dc', R = '#d92a22', Y = '#f0cc22';
            L.band(C, 42, 52);
            for (const s of [-1, 1]) {
                L.poly(B, sx([[178, 9], [92, -21], [102, -56], [180, -56]], s));
                L.line(R, 2.3, sx([[176, 23], [68, -9]], s)); L.line(R, 2.3, sx([[176, 14.5], [72, -16]], s));
                L.poly(C, sx([[28, -19], [84, -23], [94, -50], [30, -50]], s)); L.poly(B, sx([[30, -50], [94, -50], [98, -56], [30, -56]], s));
            }
            L.line(C, 3, [[150, -14], [180, -30], [210, -14]]);                                          // 뒤: 하늘색 V, 아래 가운데 노란 사다리꼴
            L.poly(Y, [[164, -37], [196, -37], [201, -56], [159, -56]]);
            L.num(n, 180, 31, 12, '#101014');
            L.poly(B, [[-62, 52], [62, 52], [56, 26], [-56, 26]]); L.cap(B, 52);
            L.tboth('#c9d2e0', [[14, 2], [19.5, 12], [16.2, 12], [16.2, 28], [11.8, 28], [11.8, 12], [8.5, 12]]);   // 돔 뒤쪽 양옆의 화살
        }],
        // 스트롤 — 유광 검정에 바이저 축 뒤에서 부채꼴로 퍼지는 짙은 청록 가는 선, 뒤에 청록 번호
        STR: ['#0c0d0f', '#2f6a3a', '#c9b458', '#0d4a3c', (L, n) => {
            for (let i = 0; i < 10; i++) L.pair('#0f7260', 0.65, [[92, -3], [116 + i * 7, -54 + i * 7.4]]);
            L.num(n, 180, 40, 13, '#0f7260');
            L.gloss(0.9, () => L.cap('', -56));
        }],
        // 가슬리 — 밝은 청록 하늘색 한 가지에 같은 색조의 잔물결, 흰 가는 선의 둥근 네모, 정수리 앞에 프랑스 삼색 줄, 이마에 문장
        GAS: ['#3db8de', '#1c3fb8', '#41a2ea', '#0d0d10', (L, n) => {
            const W = '#f1fbff', D = '#1f4f9a';
            for (let lat = 74, k = 0; lat > -56; lat -= 5.5, k++) L.line(k % 2 ? '#35abd1' : '#54c5e9', 0.8, Array.from({ length: 61 }, (_, i) => [i * 6 - 180, lat + 1.3 * Math.sin(i * 0.9 + k * 1.7)]));
            L.pair(W, 0.75, rounded([[94, 30], [160, 32], [164, -4], [96, -6]]), true); L.pair(W, 0.75, rounded([[58, -18], [150, -16], [152, -42], [62, -44]]), true);
            L.pair(W, 0.75, rounded([[20, 30], [70, 36], [74, 50], [24, 54]]), true);
            L.tline(W, 0.75, rounded([[-14, -30], [14, -30], [18, 24], [-18, 24]]), true);
            ['#1f3f9a', WHITE_LID, '#d8281e'].forEach((c, i) => L.tpoly(c, [[-2.7 + i * 1.8, -37], [-0.9 + i * 1.8, -37], [-0.9 + i * 1.8, -12], [-2.7 + i * 1.8, -12]]));
            L.line(D, 0.9, [[-7, 33], [7, 33], [7, 42], [0, 47.5], [-7, 42]], true); L.line(D, 0.7, [[0, 34], [0, 46]]); L.line(D, 0.7, [[-6, 39.5], [6, 39.5]]);
        }],
        // 콜라핀토 — 흰색에 아르헨티나 국기처럼 하늘색–흰색–하늘색 가로 줄, 아래 검정, 분홍 줄, 정수리에 삼각형 모자이크와 번호
        COL: [WHITE_LID, '#1c3fb8', '#41a2ea', '#0d0d10', (L, n) => {
            const S = '#80c5ea', K = '#0e0e12', P = '#f0508c', V = '#8f9cf0', N = '#1c2470';
            L.band(K, 27, 32, 80, 280); L.band(S, 14, 27, 80, 280); L.band(S, -10, 2, 80, 280); L.band(K, -56, -10, 60, 300);
            L.band(P, -41, -35, 78, 282);
            L.poly(K, [[-62, -36], [62, -36], [62, -56], [-62, -56]]);                                  // 턱 아래 검정
            for (const s of [-1, 1]) {
                L.dot('#e8b83a', s * 122, 8, 3.2);                                                      // 흰 줄 가운데의 해
                L.poly(V, sx([[62, -12], [77, -12], [58, -47], [43, -47]], s)); L.poly(P, sx([[47, -30], [59, -30], [50, -47], [38, -47]], s));
            }
            L.poly(L.lgrad(-44, -56, P, '#e0263a'), [[168, -44], [192, -44], [192, -56], [168, -56]]);
            L.band(P, 51, 54); L.cap(N, 54);
            L.crown(54, () => L.mosaic([N, '#d83a8a', '#f07ab0', '#4a6ae0', WHITE_LID, N], 43, 38, 9));
            L.top(n, 0, 4, 20, WHITE_LID, N, 0.1);
        }],
        // 로슨 — 흰색·분홍·짙은 남색. 정수리에 은고사리와 별(뉴질랜드), 뒤쪽 분홍 띠에 번호, 옆 가운데 남색 면, 맨 아래 분홍 띠
        LAW: [WHITE_LID, '#d8641a', '#f0c23a', WHITE_LID, (L, n) => {
            const P = '#ee4fb0', N = '#1a1c3a', Q = '#f79ad2';
            L.band(P, -56, -43); L.both(P, [[40, -30], [76, -22], [82, -43], [40, -43]]);
            L.both(P, [[58, 30], [180, 30], [180, 48], [58, 48]]); L.both(WHITE_LID, [[62, 37.5], [180, 37.5], [180, 40.5], [62, 40.5]]);
            L.both(N, [[80, 23], [102, 27], [168, 23], [180, 23], [180, -17], [164, -22], [122, -14], [100, -21], [84, -10]]);
            for (const s of [-1, 1]) L.dot('#f6c81a', s * 101, 8, 11);
            L.poly(WHITE_LID, L.around(180, 4, 11, 6, Math.PI / 6));                                    // 뒤통수의 흰 육각형
            L.band(P, -31, -22, 148, 212);
            L.poly(P, [[-58, 27], [58, 27], [58, 52], [-58, 52]]); L.poly(N, [[-12, 27], [12, 27], [11, 52], [-11, 52]]);
            for (const s of [-1, 1]) for (const [a, b] of [[24, 34], [40, 44], [100, 43], [140, 34], [58, -37], [120, -50], [165, -49]]) L.line(Q, 0.8, L.around(s * a, b, 3.4, 9).slice(0, 7));   // 분홍 위의 옅은 소용돌이 결
            L.band(N, 49, 52); L.cap(WHITE_LID, 52); L.band(P, 52, 67, 62, 298);
            L.tline('#111114', 1.1, [[-3, 12], [-1, 0], [2, -16]]);                                     // 은고사리: 줄기와 양쪽 잎
            for (let i = 0; i < 8; i++) for (const s of [-1, 1]) { const t = i / 7, len = 8 * (1 - 0.7 * t); L.tdot('#111114', -3 + 5 * t + s * len * 0.42, 11 - 27 * t - len * 0.22, len / 2, 1.05, -s * 0.5); }
            for (const [x, y] of [[11, -9], [15.5, 0], [10.5, 7], [7, -1]]) L.tstar('#d8281e', x, y, 2.3);
            L.top(n, 0, 30.5, 10.5, WHITE_LID);
        }],
        // 린드블라드 — 하늘 파랑, 한 바퀴 도는 흰 고리, 옆·뒤 가운데 검정 띠, 형광 연두 줄, 정수리 뒤쪽에 노을빛, 연두 번호
        LIN: ['#35a6e8', '#191b23', '#3d4254', WHITE_LID, (L, n) => {
            const K = '#0e0e12', G = '#c9f02c', R = '#e8302a';
            L.band(K, -14, 27, 80, 280);
            for (const s of [-1, 1]) {
                L.dot('#f6c81a', s * 101, 8, 11);
                L.poly(WHITE_LID, sx([[30, -29], [122, -23], [128, -30], [36, -38]], s)); L.line(G, 1.3, sx([[36, -41], [128, -33]], s));
                L.line(G, 2, sx([[112, 23], [172, 19]], s));
            }
            L.band(R, -56, -45, -72, 72);                                                               // 턱 맨 아래 빨강
            L.line(G, 2.6, [[166, -6], [174, 13], [180, 1], [186, 13], [194, -6]]);                      // 뒤통수의 연두 문양
            L.band(WHITE_LID, 30, 44);
            L.cap(G, 46); L.cap('#2a8fd8', 47.5);                                                       // 정수리: 파란 원판, 뒤쪽은 노랑에서 빨강으로 번지는 노을빛
            L.crown(47.5, () => L.tdot(L.tgrad(8, 44, '#f6d21c', '#f08a1a', R), 0, 46, 46, 38));
            L.top(n, 0, -9, 23, G, '#12305c', 0.07);
        }],
        // 휠켄베르크 — 진주빛 흰색. 앞에서 뒤로 넘어가는 회색 줄 한가운데에 주황 줄, 옆에 검정 외곽선 별, 뒤에 번호
        HUL: ['#f1f1ee', '#4a3c22', '#b89a4a', '#6a6d70', (L, n) => {
            const G = '#8b8e91', O = '#f07a1c', K = '#18181a';
            for (const [a, b, r] of [[50, 41, 5], [76, 35, 3.4], [106, 31, 6], [142, 37, 4], [126, -4, 5], [160, 6, 4], [70, -30, 4.5], [102, -40, 3.5], [146, -35, 5], [96, 10, 3]]) for (const s of [-1, 1]) L.star(K, s * a, b, r, 0.7);
            L.pair(O, 0.8, [[94, -9], [104, -24], [114, -9], [124, -24], [134, -9], [144, -24], [154, -9]]);   // 아래 옆의 주황 외곽선 무늬
            L.stripe(G, 13, 26, -56); L.stripe(O, 5, 26, -56);
            L.slab(G, 10, -56, -14); L.slab(O, 4, -56, -14);                                            // 턱에도 이어지는 줄
            L.num(n, 180, 44, 10, '#f1f1ee', '#3a3c40', 0.09);
        }],
        // 보르톨레토 — 브라질 색. 노란 돔에 금빛 날개와 작은 국기, 옆은 흰색·초록·노랑·남색 가로 띠, 뒤에 남색 띠의 번호와 노란 큰 면
        BOR: [WHITE_LID, '#d8641a', '#f0c23a', WHITE_LID, (L, n) => {
            const Y = '#f6d21c', G = '#2fb24a', N = '#1c2a6e';
            L.band(N, 35, 37.5); L.band(G, 22, 35, 84, 276); L.band(Y, 5, 22, 84, 276); L.band(N, -10, 5, 60, 300); L.band(G, -56, -51);
            L.poly(G, [[-32, 27], [32, 27], [36, 46], [-36, 46]]);                                      // 이마의 초록 판
            L.band(N, -22, -14, -60, 60);
            L.band(N, 8, 33, 150, 210); L.poly(Y, [[152, 8], [208, 8], [204, -26], [156, -26]]); L.band(N, -32, -26, 150, 210);
            L.num(n, 180, 20.5, 15, WHITE_LID);
            L.cap(G, 52.5); L.cap(Y, 54);
            for (const s of [-1, 1]) for (let k = 0; k < 6; k++) {                                       // 날개: 깃털 여섯 장씩
                const a = (-84 + k * 15) * RAD, len = 29 - k * 2.6, c = Math.cos(a), d = Math.sin(a);
                L.tpoly(k % 2 ? '#c97f14' : '#e8a01c', sx([[2.5, 4], [2.5 + len * 0.55 * c - 2 * d, 4 + len * 0.55 * d + 2 * c], [2.5 + len * c, 4 + len * d], [2.5 + len * 0.55 * c + 2 * d, 4 + len * 0.55 * d - 2 * c]], s));
            }
            L.tpoly(G, [[-8, 17], [8, 17], [8, 27.5], [-8, 27.5]]); L.tpoly(Y, [[0, 18.2], [6.6, 22.2], [0, 26.3], [-6.6, 22.2]]); L.tdot('#20398f', 0, 22.2, 2.5);
        }],
        // 베어먼 — 로열 블루에 형광 노랑 띠와 흰 각진 줄, 뒤에 큰 번호, 정수리 양옆에 노란 면과 가운데 각진 문양
        BEA: ['#2d3fd0', '#1c3fb8', '#41a2ea', WHITE_LID, (L, n) => {
            const Y = '#e6f03a';
            L.both(Y, [[26, 47], [82, 41], [150, 45], [180, 45], [180, 31], [150, 31], [86, 28], [40, 34]]);
            L.pair(WHITE_LID, 2.3, [[84, 24], [150, 24], [166, 6], [150, -11], [84, -11]]);
            L.pair(WHITE_LID, 1.1, [[30, -31], [180, -31]]);
            L.both(Y, [[138, -35], [164, -35], [176, -51], [150, -51]]); L.both(Y, [[30, -21], [49, -19], [47, -26], [30, -27.5]]);
            L.num(n, 180, 3, 24, WHITE_LID, Y, 0.06);
            L.both(Y, [[40, 66], [140, 66], [128, 54], [52, 54]]);                                      // 정수리 양옆의 노란 면
            L.tline(Y, 2.2, [[0, -19], [13, -6], [8.5, 13], [0, 5.5], [-8.5, 13], [-13, -6]], true); L.tpoly(Y, [[0, -9.5], [5, -3.5], [0, 1], [-5, -3.5]]);
        }],
        // 카마라 — 진주빛 흰색에 앞에서 뒤 위로 휘어 올라가는 빨강 띠들, 경계를 따라 초록·노랑·파랑 가는 줄(브라질), 정수리는 흰 면에 빨강 가는 테두리
        CAM: [WHITE_LID, '#1b1c22', '#4a4d57', '#cf222b', (L, n) => {
            const R = '#cf222b', G = '#1f9a4a', Y = '#f2d21c', B = '#1c2a8e', A = '#c9b27a';
            L.both(R, [[0, 27], [50, 27], [84, 36], [120, 48], [150, 56], [180, 58], [180, 70], [150, 70], [120, 64], [84, 54], [50, 44], [0, 42]]);   // 이마에서 뒤통수 위로 올라가는 위쪽 띠
            L.pair(A, 0.6, [[50, 25.6], [84, 34.6], [120, 46.6], [150, 54.6], [180, 56.6]]);
            L.both(R, [[86, 31], [120, 43.5], [150, 51.5], [158, 24], [153, 1], [122, -7], [93, -3], [86, 10]]);   // 바이저 축 뒤의 빨강 면
            L.both(R, [[58, -42], [100, -34], [150, -25], [180, -21], [180, -50], [100, -51], [60, -49]]);   // 아래쪽 빨강 쐐기
            [G, Y, B].forEach((c, i) => L.pair(c, 0.9, curve([[150, 58 - i * 0.4], [161 + i * 1.7, 32], [160 + i * 1.7, 1], [132, -14 - i * 1.7], [92, -24 - i * 1.7], [60, -34 - i * 1.7], [34, -37 - i * 1.7]], 2)));   // 브라질 색 세 줄
            L.poly(R, [[-36, -15], [36, -15], [30, -28], [-30, -28]]);                                  // 턱 통풍구 둘레
            L.tline(R, 0.9, rounded([[-15, -38], [15, -38], [23, -2], [15, 30], [-15, 30], [-23, -2]], 0.2), true);
        }],
        // 오콘 — 빨강 한 가지에 흰 가는 선의 각진 무늬, 정수리에 흰 선으로 그린 탑과 번호
        OCO: ['#e02b22', '#17181d', '#454a55', '#b81c16', (L, n) => {
            const W = '#f6f6f4';
            L.pair(W, 0.75, [[30, 44], [76, 34], [124, 38], [150, 26], [180, 26]]); L.pair(W, 0.75, [[96, 22], [150, 18], [164, -4], [150, -24], [100, -20]], true);
            L.pair(W, 0.75, [[60, -20], [92, -20]]); L.pair(W, 0.75, [[64, -40], [126, -40], [136, -48], [180, -48]]);
            L.tline(W, 0.8, [[-7, 4], [0, -28], [7, 4]]); L.tline(W, 0.8, [[-4.4, -8], [4.4, -8]]); L.tline(W, 0.8, [[-9, 4], [9, 4]]);
            L.top(n, 0, 20, 16, W);
        }],
        // 페레스 — 유광 검정에 형광 연두 띠 둘, 금색 가는 줄, 연두 턱. 정수리는 점무늬 연두 원판, 뒤쪽 둘레에 멕시코 국기 띠
        PER: ['#0b0b0d', '#1838c8', '#3ab1ea', '#0b0b0d', (L, n) => {
            const Y = '#d6e62e', A = '#b99b4b';
            L.both(Y, [[20, 51], [70, 49], [140, 37], [178, 31], [178, 22], [140, 26], [76, 31], [30, 35]]);
            L.both(Y, [[34, -17], [90, -20], [170, -38], [170, -45], [86, -35], [34, -48]]);
            L.pair(A, 0.7, [[86, 19], [178, 15]]); L.pair(A, 0.7, [[86, 15], [178, 10]]); L.pair(A, 0.7, [[88, -8], [178, -14]]); L.pair(A, 0.7, [[88, -12], [178, -19]]);
            L.poly(Y, [[-34, -15], [34, -15], [34, -48], [-34, -48]]); L.poly(Y, [[161, -47], [199, -47], [195, -54], [165, -54]]);
            L.band(WHITE_LID, 53, 61, 150, 210); L.band('#d21f26', 53, 61, 104, 150); L.band('#0b7a3b', 53, 61, 210, 256);
            L.cap(Y, 61); L.crown(61, () => L.flecks('#0b0b0d', 11, 150, 1.5, 3, 29));
        }],
        // 보타스 — 유광 검정에 파랑·회갈색 줄기가 불꽃처럼 흐르고, 옆 가운데로 무늬 없는 검정 띠와 흰 가는 선, 정수리에 검은 원과 흰 점 고리
        BOT: ['#0b0c0f', '#17181d', '#454a55', '#0b0c0f', (L, n) => {
            const K = '#0b0c0f', E = '#cfe6ff';
            L.streaks(['#2f7fe0', '#6b5f63', '#1d4fa8', '#3a3338', '#4a9af0'], 77, 150, 6);
            L.both(K, [[28, 31], [90, 25], [178, 11], [178, -9], [100, -7], [58, -15]]);
            L.pair(E, 0.8, [[28, 31], [90, 25], [178, 11]]); L.pair(E, 0.8, [[58, -15], [100, -7], [178, -9]]);
            L.band(E, 60.2, 61); L.cap(K, 61); L.crown(61, () => L.flecks('#e8eef6', 77, 150, 1.4, 20, 28.5));
            L.top(n, 0, 12, 10, '#3a8cf0');
        }],
    };
    // 표에 없는 드라이버: 팀 색 바탕에 앞뒤로 넘어가는 흰 줄과 번호
    function plainLid(L, n) {
        L.stripe(WHITE_LID, 9, 26, -56); L.stripe('#111114', 3, 26, -56); L.slab(WHITE_LID, 7, -56, -14);
        for (const s of [-1, 1]) L.num(n, s * 124, 2, 19, WHITE_LID, '#111114', 0.07);
    }
    // 헬멧에 적는 후원사 이름. 로고 그림은 옮겨 그리지 않고, 실제 헬멧에서 눈에 띄는 자리에 이름만 평범한 글꼴로 적는다
    // (주류·가상자산·도박·담배 상표는 적지 않는다). 바이저와 테두리까지 그린 다음 맨 위에 얹는다.
    // L.name(이름, 경도, 위도, 글자 크기(도), 색, 길이 제한(도), 테두리 색) · L.names 는 양옆에 같은 자리로
    const STRIP = 20.8;                         // 바이저 위쪽 띠의 한가운데(위도)
    const energy = (L, lat, back) => { L.names('MONSTER ENERGY', 105, lat, 7.5, CHALK, 84, INK); L.name('MONSTER ENERGY', 180, back, 7, CHALK, 70, INK); };
    const bulls = (L, red, tab, edge) => {
        L.name('ORACLE', 0, STRIP, 6.5, CHALK, 60);
        L.names('Red Bull', 62, 36, 9, red, 44, CHALK);
        L.names('Mobil 1', 62, -24, 5.5, tab, 30, edge);
        L.names('Ford', 118, 30, 6, tab, 0, edge);
    };
    const arrows = (L, col, edge) => {
        L.name('PETRONAS', 0, STRIP, 6.5, CHALK, 62);
        L.names('SOLERA', 105, 38, 8, col, 50, edge); L.names('CROWDSTRIKE', 105, 27, 5, col, 50, edge); L.name('SOLERA', 180, 34, 8, col, 50, edge);
    };
    const horse = (L, col, edge, back) => {
        L.name('Richard Mille', 0, STRIP, 5, col, 60);
        L.names('UniCredit', 105, 40, 8, col, 50, edge); L.names('Bitdefender', 105, 28, 6, col, 50, edge); L.name('UniCredit', 180, back, 8, col, 50, edge);
    };
    const juniors = L => {
        L.name('Cash App', 0, STRIP, 6, INK, 60);
        L.name('VISA', 0, 42, 9, CHALK, 0, INK);
        L.names('Ford', 112, 40, 6, '#1c3fb0', 0, CHALK); L.names('HUGO', 108, 24, 7.5, '#e2001a', 0, CHALK);
        L.names('Mobil 1', 62, -24, 5.5, '#1c3fb0', 30, CHALK); L.names('Red Bull', 128, -4, 6.5, '#e2001a', 40, CHALK);
    };
    const gazoo = (L, col, edge, strip) => {
        L.name('Haas Automation', 0, STRIP, 5, strip, 62);
        L.name('HAAS', 0, 44, 9, col, 0, edge); L.names('TOYOTA GAZOO Racing', 108, 30, 6.5, col, 80, edge);
    };
    const crest = L => { L.name('CADILLAC', 0, STRIP, 5.5, CHALK, 62); L.names('CADILLAC', 108, 22, 6.5, CHALK, 56, INK); L.names('TWG', 140, 2, 7, CHALK, 0, INK); };
    const LID_NAMES = {
        NOR: L => { energy(L, 40, 10); L.name('Android', 0, -36, 6.5, INK, 0, '#d3f01f'); },
        PIA: L => { energy(L, 34, 6); L.name('Android', 0, -36, 6, CHALK, 0, INK); },
        VER: L => bulls(L, '#d5001c', '#1c3fb0', CHALK),
        HAD: L => bulls(L, '#e2001a', CHALK, '#131a45'),
        RUS: L => arrows(L, CHALK, INK),
        ANT: L => arrows(L, INK, CHALK),
        LEC: L => horse(L, CHALK, '#b01a20', 40),
        HAM: L => horse(L, INK, '', 18),
        ALB: L => {
            L.name('BARCLAYS', 0, STRIP, 6, '#0a1f6e', 60); L.name('KOMATSU', 0, 62, 8, CHALK, 84);
            L.names('ATLASSIAN', 105, 34, 7.5, '#0a1f6e', 56, CHALK); L.name('ATLASSIAN', 180, 8, 7.5, '#0a1f6e', 56, CHALK);
            L.names('DURACELL', 64, -25, 4.5, CHALK, 30, INK);
        },
        SAI: L => {
            L.name('BARCLAYS', 0, STRIP, 6, CHALK, 60); L.name('KOMATSU', 0, 62, 8, CHALK, 84);
            L.names('ATLASSIAN', 105, 36, 7.5, CHALK, 56, '#0a1f6e'); L.name('ATLASSIAN', 180, 32, 7.5, CHALK, 56, '#0a1f6e');
        },
        ALO: L => {
            L.name('ASTON MARTIN', 0, STRIP, 5.5, CHALK, 64); L.name('Aramco', 0, 40, 9, CHALK, 50, '#1b3fa0');
            L.names('Valvoline', 108, 34, 7.5, CHALK, 50, '#1b3fa0'); L.names('Finetwork', 100, 21, 5.5, CHALK, 40, '#1b3fa0');
        },
        STR: L => {
            L.name('ASTON MARTIN', 0, STRIP, 5.5, CHALK, 64); L.name('Aramco', 0, 40, 9, CHALK, 50);
            L.names('Valvoline', 108, 34, 7.5, CHALK, 50); L.names('JCB', 122, 20, 6.5, '#f7b500');
        },
        GAS: L => { L.name('MSC', 0, STRIP, 6.5, CHALK); L.name('BWT', 180, 28, 10, '#ff5fa8', 0, CHALK); L.names('Eni', 78, 32, 5.5, CHALK, 0, INK); },
        COL: L => { L.name('MSC', 0, STRIP, 6.5, CHALK); L.names('BWT', 105, 36, 10, INK, 0, CHALK); L.name('BWT', 180, 34, 10, INK, 0, CHALK); L.names('Eni', 72, -24, 5, CHALK, 0, INK); },
        LAW: juniors, LIN: juniors,
        HUL: L => { L.name('Audi', 0, STRIP, 6.5, CHALK); L.names('Revolut', 50, 38, 8, '#4a4d52', 44, CHALK); L.names('Castrol', 66, -26, 5.5, '#00843d', 32, CHALK); },
        BOR: L => {
            L.name('Audi', 0, STRIP, 6.5, INK); L.names('Revolut', 50, 36, 8, CHALK, 44, '#0a7a3a');
            L.names('Castrol', 66, -26, 5.5, '#00843d', 32, CHALK); L.names('KitKat', 100, -6, 6, '#e2001a', 30, CHALK);
        },
        BEA: L => gazoo(L, CHALK, INK, INK),
        CAM: L => { gazoo(L, INK, CHALK, CHALK); L.names('Bradesco', 100, 16, 5.5, '#cc092f', 40, CHALK); L.names('Orion180', 66, -25, 4.5, INK, 30, CHALK); },
        OCO: L => gazoo(L, CHALK, '#8a0f0c', CHALK),
        PER: crest, BOT: crest,
    };
    function helmetOf(d, num) { return { key: HELMETS[d.acronym] ? d.acronym : null, num: String(num), color: '#' + (/^[0-9a-f]{6}$/i.test(d.color || '') ? d.color : '888888') }; }
    // 헬멧 한 개를 그림판 L 에 그리고 픽셀(RGBA, A 는 반들거림)을 돌려준다
    function paintLid(L, h) {
        const row = HELMETS[h.key] || [h.color, '#191b23', '#454a55', WHITE_LID, plainLid];
        L.reset(row[0]); row[4](L, h.num); L.visor(row[1], row[2], row[3]); L.trim();
        if (LID_NAMES[h.key]) LID_NAMES[h.key](L);
        return L.pixels();
    }

    // 타이어 옆면의 색 띠(소프트 빨강 · 미디엄 노랑 · 하드 흰색 · 인터 초록 · 웨트 파랑)
    const TYRE = { S: [0.9, 0.1, 0.1], M: [1, 0.82, 0.05], H: [0.95, 0.95, 0.95], I: [0.2, 0.75, 0.3], W: [0.15, 0.4, 0.95] };
    const NO_TYRE = [0.3, 0.3, 0.32];           // 녹화에 타이어 기록이 없을 때
    function tyreAt(R, num, sec) {
        let now = null;
        for (const [t, c] of R.tyres[num] || []) { if (t > sec) break; now = c; }
        return now;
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
        // 차마다 도색·헬멧·T-카메라 색을 정해 둔다. T-카메라는 팀에서 번호가 앞선 차가 검정, 다른 차가 노랑
        const teams = {};
        for (const o of list) {
            const d = data.drivers[o.num] || {};
            o.paint = liveryOf(d); o.helmet = helmetOf(d, o.num);
            (teams[d.team || o.num] = teams[d.team || o.num] || []).push(o);
        }
        for (const t in teams) teams[t].sort((a, b) => a.num - b.num).forEach((o, k) => { o.tcam = k ? [0.95, 0.88, 0.08] : [0.05, 0.05, 0.06]; });
        const tyres = {};                       // 번호 → [[초, 컴파운드 글자], ...] (녹화에 없으면 빈 객체)
        for (const num in data.tyres || {}) tyres[num] = data.tyres[num].filter(e => e && TYRE[e[1]]).sort((a, b) => a[0] - b[0]);
        return { T, cars, list, F, step, frames, drivers: data.drivers, session: data.session || '', theme: themeOf(data.session || '', T.L), tyres };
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
        // lit: 지금부터 넣는 꼭짓점이 밤에 조명탑 빛을 얼마나 받는지(노면 가까이는 1, 멀리 있는 나무·건물은 0 쪽)
        // fix: 값이 있으면 지금부터 넣는 꼭짓점의 무늬 자리를 그 한 곳으로 고정한다(한 가지 색으로 칠하는 부품)
        constructor() { this.p = []; this.c = []; this.m = []; this.u = []; this.a = []; this.i = []; this.lit = 1; this.fix = null; }
        v(p, c, m, u = 0, w = 0) { if (this.fix) [u, w] = this.fix; this.p.push(p[0], p[1], p[2]); this.c.push(c[0], c[1], c[2]); this.m.push(m); this.u.push(u, w); this.a.push(this.lit); return this.m.length - 1; }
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
        // 길을 따라가는 대롱. uv 를 주면 길 위의 자리(0~1)마다 무늬 자리를 정한다
        tube(path, r, col, m, seg = 8, uv = null) {
            const rows = path.map((p, i) => {
                const f = norm(add3(path[Math.min(i + 1, path.length - 1)], path[Math.max(i - 1, 0)], -1));
                const a = norm(cross(f, Math.abs(f[1]) > 0.9 ? [1, 0, 0] : [0, 1, 0])), b = cross(a, f), q = uv ? uv(i / (path.length - 1)) : [0, 0];
                return Array.from({ length: seg }, (_, k) => {
                    const t = k / seg * Math.PI * 2;
                    return this.v(add3(add3(p, a, Math.cos(t) * r), b, Math.sin(t) * r), col, m, q[0], q[1]);
                });
            });
            for (let i = 0; i + 1 < rows.length; i++) for (let k = 0; k < seg; k++) {
                const n = (k + 1) % seg;
                this.i.push(rows[i][k], rows[i][n], rows[i + 1][n], rows[i][k], rows[i + 1][n], rows[i + 1][k]);
            }
        }
        // 타원체: 가운데 c, 세 반지름 벡터. span 이 1 보다 작으면 위쪽만 덮는 지붕이 된다
        shell(c, U, V, W, col, m, R = 10, S = 16, span = 1) {
            const id = [];
            for (let i = 0; i <= R; i++) for (let j = 0; j <= S; j++) {
                const a = i / R * Math.PI * span, b = j / S * Math.PI * 2, x = Math.sin(a) * Math.cos(b), y = Math.cos(a), z = Math.sin(a) * Math.sin(b);
                id.push(this.v([0, 1, 2].map(k => c[k] + U[k] * x + V[k] * y + W[k] * z), col, m, j / S, i / R * span));
            }
            for (let i = 0; i < R; i++) for (let j = 0; j < S; j++) {
                const a = i * (S + 1) + j, b = a + S + 1;
                this.i.push(id[a], id[a + 1], id[b + 1], id[a], id[b + 1], id[b]);
            }
        }
        ball(c, r, col, m, sx = 1, sy = 1, sz = 1, R = 10, S = 16) { this.shell(c, [r * sx, 0, 0], [0, r * sy, 0], [0, 0, r * sz], col, m, R, S); }
        // 고리(점 수가 같은 줄)를 차례로 이어 붙인 껍데기. 점은 [x, y, z, u, v]
        sweep(rows, col, m) {
            const id = rows.map(r => r.map(p => this.v(p, col, m, p[3], p[4])));
            for (let r = 0; r + 1 < id.length; r++) for (let k = 0; k + 1 < id[r].length; k++)
                this.i.push(id[r][k], id[r][k + 1], id[r + 1][k + 1], id[r][k], id[r + 1][k + 1], id[r + 1][k]);
        }
        // 고리의 끝을 한 점으로 모아 막는다. 무늬 자리는 uv 한 곳만 쓴다(막은 면은 한 가지 색)
        fan(ring, uv, col, m) {
            const n = ring.length, c = [0, 1, 2].map(k => ring.reduce((s, p) => s + p[k], 0) / n), o = this.v(c, col, m, uv[0], uv[1]), id = ring.map(p => this.v(p, col, m, uv[0], uv[1]));
            for (let k = 0; k + 1 < n; k++) this.i.push(o, id[k], id[k + 1]);
        }
        // 얇은 날개판. rows[i][j] 는 폭 방향 i · 시위 방향 j 의 윗면 점 [x, y, z, u, v, 아랫면 u, 아랫면 v], t 는 두께
        plate(rows, t, col, m) {
            const low = p => [p[0], p[1] - t, p[2], p[5] ?? p[3], p[6] ?? p[4]], n = rows.length, k = rows[0].length;
            this.sweep(rows, col, m); this.sweep(rows.map(r => r.map(low)), col, m);
            const edge = (a, b) => { const c = low(b), d = low(a); this.quad(a, b, c, d, col, m, [a, b, c, d].map(p => [p[3], p[4]])); };
            for (let i = 0; i + 1 < n; i++) { edge(rows[i][0], rows[i + 1][0]); edge(rows[i][k - 1], rows[i + 1][k - 1]); }
            for (let j = 0; j + 1 < k; j++) { edge(rows[0][j], rows[0][j + 1]); edge(rows[n - 1][j], rows[n - 1][j + 1]); }
        }
        // 평면 다각형을 두께만큼 밀어낸 판. at(a, b, d) 는 다각형 좌표 (a, b) 와 면(d = 0 또는 1)을 공간의 점 [x, y, z, u, v] 로 바꾼다
        // (오목한 다각형은 모든 꼭짓점이 보이는 자리 c 를 준다)
        prism(poly, at, col, m, c = [0, 1].map(k => poly.reduce((s, p) => s + p[k], 0) / poly.length)) {
            const n = poly.length;
            for (const d of [0, 1]) {
                const o = at(c[0], c[1], d), id = poly.map(p => { const q = at(p[0], p[1], d); return this.v(q, col, m, q[3], q[4]); }), mid = this.v(o, col, m, o[3], o[4]);
                for (let k = 0; k < n; k++) this.i.push(mid, id[k], id[(k + 1) % n]);
            }
            for (let k = 0; k < n; k++) {
                const a = poly[k], b = poly[(k + 1) % n], q = [at(a[0], a[1], 0), at(b[0], b[1], 0), at(b[0], b[1], 1), at(a[0], a[1], 1)];
                this.quad(q[0], q[1], q[2], q[3], col, m, q.map(p => [p[3], p[4]]));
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
                i8[i * 28 + 15] = this.m[i]; u8[i * 28 + 19] = clamp(this.a[i], 0, 1) * 255;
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

    // ---------------------------------------------------------------- F1 차의 메시
    // 모양은 위의 HULL·POD 표에서, 도색이 칠해지는 면의 무늬 좌표는 UV 에서 온다. 검은 탄소 부품은 무늬 없이 꼭짓점 색으로 칠한다.
    const FULL = [1, 1, 1];                     // 색을 꼭짓점이 아니라 그림·셰이더가 정하는 면
    // lite 면 멀리 있는 차에 쓰는 성긴 메시: 단면을 절반만 쓰고 몸통을 덜 나누며 대롱의 모를 줄인다
    function carMesh(lite = false) {
        const g = new Mesh(), P = M.PAINT, G = M.GLOSS, W = FULL, C = [0.07, 0.07, 0.08], K = [0.12, 0.12, 0.13], DARK = [0.012, 0.012, 0.015], LAMP = [1, 0.05, 0.03];
        const thin = row => lite ? row.filter((_, i) => i % 2 === 1 || i === 0 || i === row.length - 1) : row;
        const shell = (rows, uv) => { const a = uv(rows[0]), b = uv(rows[rows.length - 1]); rows = rows.map(thin); g.sweep(rows, W, P); g.fan(rows[0], a, W, P); g.fan(rows[rows.length - 1], b, W, P); };
        if (lite) { const tube = g.tube.bind(g); g.tube = (path, r, col, m, seg = 8, uv = null) => tube(path, r, col, m, Math.min(seg, 4), uv); }
        const spot = (name, fn) => { g.fix = UV.spot(name); fn(); g.fix = null; };            // 한 가지 색으로 칠하는 작은 부품
        // 몸통: 노즈 끝에서 엔진 커버 꼬리까지 한 덩어리
        shell(steps(HULL.rows, lite ? 0.34 : 0.11).map(z => hullRing(z).map(p => [p[0], p[1], z, ...UV.hull(z, p[2])])), r => r[HULL_N].slice(3));
        // 운전석 구멍: 몸통 윗면에 바짝 붙인 검은 판, 그 둘레의 머리 받침
        const hole = [];
        for (let i = 0; i <= 10; i++) {
            const z = 0.58 - i * 0.082, w = 0.19 * Math.sqrt(Math.max(0, 1 - ((z - 0.17) / 0.42) ** 2)) + 0.02;
            hole.push([-3, -2, -1, 0, 1, 2, 3].map(k => [k / 3 * w, hullTopY(z, k / 3 * w) + 0.006, z, 0, 0]));
        }
        g.sweep(hole, DARK, M.MATTE);
        g.tube(Array.from({ length: 13 }, (_, k) => { const a = (k / 12 - 0.5) * 3.9; return [Math.sin(a) * 0.2, HEAD_Y - 0.075 + 0.02 * Math.cos(a), -0.02 - Math.cos(a) * 0.2]; }), 0.034, K, M.MATTE, 8);
        g.loft([[-0.372, 0, 0.815, 0.2, 0.14], [-0.4, 0, 0.815, 0.2, 0.14]], DARK, M.MATTE);                           // 흡기구
        g.tube([[0, 0.5, 0.95], [0, 0.66, 0.95]], 0.006, K, G, 5);                                                  // 노즈 위 속도 센서
        g.box(0, 0.955, -0.52, 0.03, 0.07, 0.08, C, G);
        g.box(0, 1.01, -0.52, 0.2, 0.05, 0.11, W, M.MARK);                                                         // T-카메라(팀의 첫째 차는 검정, 둘째 차는 노랑)
        for (const s of [-1, 1]) {
            // 사이드포드와 흡입구
            shell(steps(POD.rows, lite ? 0.36 : 0.12).map(z => podRing(z).map(p => [s * p[0], p[1], z, ...UV.pod(s, z, p[2])])), r => r[POD_N / 2].slice(3));
            g.loft([[0.349, s * 0.455, 0.5, 0.27, 0.125], [0.33, s * 0.455, 0.5, 0.27, 0.125]], DARK, M.MATTE, 0.5);
            // 거울
            spot('mirror', () => g.box(s * 0.6, 0.63, 0.45, 0.17, 0.08, 0.05, W, P));
            g.box(s * 0.6, 0.63, 0.423, 0.145, 0.058, 0.008, [0.55, 0.62, 0.7], G);
            g.tube([[s * 0.23, 0.555, 0.47], [s * 0.53, 0.62, 0.455]], 0.009, C, G, 5);
            g.tube([[s * 0.5, 0.59, 0.33], [s * 0.57, 0.605, 0.45]], 0.007, C, G, 5);
            g.box(s * 0.15, 0.36, 1.62, 0.07, 0.03, 0.13, C, G);                                                    // 노즈 옆 카메라
            // 서스펜션: 위·아래 삼각 팔, 밀대, 조향 막대(앞) · 구동축(뒤)
            for (const [a, b, r] of [
                [[0.11, 0.4, 1.56], [0.66, 0.5, 1.42], 0.014], [[0.13, 0.43, 1.12], [0.66, 0.5, 1.38], 0.014],
                [[0.11, 0.2, 1.6], [0.67, 0.2, 1.42], 0.014], [[0.12, 0.19, 1.1], [0.67, 0.2, 1.38], 0.014],
                [[0.12, 0.39, 1.43], [0.64, 0.22, 1.4], 0.011], [[0.12, 0.36, 1.63], [0.66, 0.42, 1.53], 0.009],
                [[0.08, 0.43, -1.75], [0.6, 0.47, -1.98], 0.014], [[0.045, 0.42, -2.12], [0.6, 0.47, -2.02], 0.014],
                [[0.1, 0.19, -1.7], [0.6, 0.2, -1.98], 0.014], [[0.05, 0.215, -2.13], [0.6, 0.2, -2.02], 0.014],
                [[0.09, 0.4, -1.9], [0.58, 0.22, -1.99], 0.011], [[0.06, 0.34, -2.0], [0.6, 0.36, -2.0], 0.022]])
                g.tube([[s * a[0], a[1], a[2]], [s * b[0], b[1], b[2]]], r, C, G, 6);
            // 바닥 앞 귀퉁이의 세로 판, 디퓨저 옆벽
            g.box3([s * 0.768, 0.175, 0.47], [0.007, 0, 0], [0, 0.11, 0], [s * 0.02, 0, 0.17], C, G);
            g.box3([s * 0.7, 0.15, 0.56], [0.006, 0, 0], [0, 0.08, 0], [s * 0.03, 0, 0.1], C, G);
            g.box(s * 0.5, 0.165, -2.16, 0.014, 0.2, 0.42, C, G);
            g.box(s * 0.2, 0.15, -2.2, 0.01, 0.16, 0.32, C, G);
            g.tube([[s * 0.07, 0.43, -2.1], [s * 0.07, 0.6, -2.2], [s * 0.07, 0.7, -2.21]], 0.014, C, G, 6);         // 뒷날개 기둥
            g.box(s * 0.607, 0.66, -2.612, 0.02, 0.14, 0.016, LAMP, M.GLOW);                                          // 뒷날개 끝판의 등
        }
        // 바닥판과 디퓨저
        const floor = [[0.26, 0.72], [0.72, 0.62], [0.79, 0.3], [0.79, -1.15], [0.74, -1.5], [0.56, -1.66], [0.5, -1.95]];
        g.prism(floor.concat(floor.map(p => [-p[0], p[1]]).reverse()), (x, z, d) => [x, 0.048 + d * 0.03, z, 0, 0], C, G);
        g.box3([0, 0.175, -2.155], [0.5, 0, 0], [0, 0.012, 0.005], [0, 0.095, -0.205], C, G);
        // 뒤 충돌 구조물, 후미등, 배기구
        g.box(0, 0.3, -2.3, 0.1, 0.11, 0.34, C, G);
        g.box(0, 0.3, -2.478, 0.07, 0.09, 0.016, LAMP, M.GLOW);
        g.tube([[0, 0.43, -2.1], [0, 0.44, -2.27]], 0.05, DARK, M.MATTE, 10);
        // 앞날개: 뒤로 젖혀진 날개판 세 장. 가운데는 노즈 아래로 지나가고, 나머지 두 장은 노즈 옆에서 끝판까지
        const wing = (e, x) => {
            const q = Math.abs(x) / 0.9, [a, b] = FW[e];
            return [0, 0.5, 1].map(c => { const z = fwZ(e, x, c); return [x, lerp(a[2] + a[3] * q, b[2] + b[3] * q, c) - 0.012 * Math.sin(Math.PI * c), z, ...UV.fw(x, z)]; });
        };
        const out = [0.105, 0.2, 0.34, 0.5, 0.66, 0.8, 0.9];
        g.plate([...out.map(x => -x).reverse(), 0, ...out].map(x => wing(0, x)), 0.014, W, P);
        for (const s of [-1, 1]) {
            for (const e of [1, 2]) g.plate(out.map(x => wing(e, s * x)), 0.012, W, P);
            // 끝판(안쪽 면에는 반대쪽 끝판의 그림을 써서 글자가 뒤집히지 않게)과 발판
            g.prism([[2.33, 0.05], [2.345, 0.13], [2.26, 0.21], [2.05, 0.26], [1.8, 0.275], [1.79, 0.05]], (z, y, d) => [s * (0.9 + d * 0.012), y, z, ...UV.fwe(d ? s : -s, z, y)], W, P);
            g.prism([[0.9, 2.3], [0.98, 2.2], [0.98, 1.85], [0.9, 1.8]], (x, z, d) => [s * x, 0.05 + d * 0.012, z, ...UV.fw(s * x, z)], W, P);
            // 뒷날개 끝판: 뒷바퀴 위로는 얕게 지나가고, 바퀴 뒤에서 아래로 깊어진다
            g.prism([[-2.06, 0.755], [-2.06, 0.87], [-2.3, 0.895], [-2.585, 0.915], [-2.605, 0.5], [-2.56, 0.36], [-2.43, 0.33], [-2.39, 0.5], [-2.32, 0.62], [-2.2, 0.71]],
                    (z, y, d) => [s * (0.6 + d * 0.014), y, z, ...UV.rwe(d ? s : -s, z, y)], W, P, [-2.47, 0.78]);
        }
        // 뒷날개: 아래 날개판과 가파른 윗 날개판. 윗면(앞·위에서 보이는 면)과 뒷면(뒤에서 보이는 면)의 그림이 따로다
        let c0 = 0;
        for (const sec of RW) {
            const cs = sec.map((p, i) => i ? Math.hypot(p[0] - sec[i - 1][0], p[1] - sec[i - 1][1]) : 0).map((d, i, a) => c0 + a.slice(0, i + 1).reduce((x, y) => x + y, 0));
            g.plate([-0.6, -0.3, 0, 0.3, 0.6].map(x => sec.map((p, i) => [x, p[1], p[0], ...UV.rwTop(x, cs[i]), ...UV.rwBack(x, cs[i])])), 0.016, W, P);
            c0 = RW_GAP;
        }
        // 헤일로
        const hoop = Array.from({ length: 21 }, (_, i) => { const a = i / 20 * Math.PI, s = Math.sin(a); return [0.25 * Math.cos(a) + 0.09 * Math.sin(2 * a), 0.6 + 0.205 * Math.sqrt(s), -0.3 + 0.74 * s]; });
        g.tube(hoop, 0.026, W, P, 10, t => UV.halo(t));
        g.tube([[0, 0.805, 0.44], [0, 0.75, 0.5], [0, 0.52, 0.6]], 0.02, W, P, 8, () => UV.halo(0.5));
        // 스티어링 휠과 화면
        const dy = HEAD_Y - 0.845;
        g.box3([0, 0.75 + dy, 0.43], [0.13, 0, 0], [0, 0.055, -0.025], [0, 0.005, 0.012], K, M.MATTE);
        g.box3([0, 0.76 + dy, 0.407], [0.05, 0, 0], [0, 0.022, -0.01], [0, 0.001, 0.0024], [0.1, 0.5, 0.3], M.GLOW);
        for (let k = -4; k <= 4; k++)
            g.box3([k * 0.014, 0.789 + dy, 0.394], [0.005, 0, 0], [0, 0.0045, -0.002], [0, 0.001, 0.0024], k < -1 ? [0.1, 0.9, 0.3] : k < 2 ? [1, 0.15, 0.1] : [0.3, 0.45, 1], M.GLOW);
        return g;
    }
    // 헬멧: 위쪽 절반은 달걀꼴, 아래쪽은 옆이 거의 곧게 내려오다 테두리에서 오므라든다(옆이 앞뒤보다 더 많이). 턱은 앞으로 내밀고 뒤 아래는 목 쪽으로 당긴다.
    // 무늬 좌표(uv)는 Lid 그림과 같은 펼친 모양이다(가운데가 정수리, 위쪽이 앞). 마지막 고리는 바닥을 막는다.
    function helmetMesh() {
        const g = new Mesh(), R = 22, S = 36, id = [];
        for (let i = 0; i <= R + 1; i++) for (let j = 0; j <= S; j++) {
            const a = Math.min(i / R, 1) * LID_RIM, b = j / S * Math.PI * 2, sb = Math.sin(b), cb = Math.cos(b), s = Math.max(0, (a - 90) / (LID_RIM - 90));
            const y = a < 90 ? Math.cos(a * RAD) : -0.97 * s, chin = 1 + 0.12 * smooth(0, 0.6, s) * smooth(0.3, 0.95, cb), neck = 1 - 0.1 * smooth(0.3, 1, s) * smooth(0.2, -0.7, cb);
            const wall = lerp(1 - 0.18 * Math.pow(s, 2.4), 1 - 0.3 * Math.pow(s, 1.8), sb * sb);
            const h = i > R ? 0 : (a < 90 ? Math.sin(a * RAD) : wall) * chin * neck, q = (i > R ? LID_MAX : a) / LID_MAX * LID_R;
            id.push(g.v([0.127 * h * sb, HEAD_Y + 0.14 * y, 0.158 * h * cb], [1, 1, 1], M.HELMET, 0.5 + q * sb, 0.5 - q * cb));
        }
        for (let i = 0; i <= R; i++) for (let j = 0; j < S; j++) {
            const p = i * (S + 1) + j, q = p + S + 1;
            g.i.push(id[p], id[p + 1], id[q + 1], id[p], id[q + 1], id[q]);
        }
        return g;
    }
    function glovesMesh() {                     // 핸들을 잡은 장갑(운전석 시점에서는 헬멧 없이 이것만 그린다)
        const g = new Mesh();
        for (const s of [-1, 1]) g.ball([s * 0.128, HEAD_Y - 0.093, 0.405], 0.044, FULL, M.MARK, 1, 1.15, 1);
        return g;
    }
    function wheelMesh(S = 32) {                // 축이 x, 가운데가 원점, 폭 1. S 는 둘레를 나누는 수
        const g = new Mesh(), T = [0.045, 0.045, 0.05];
        const ring = (x, r, c, m) => Array.from({ length: S }, (_, k) => { const a = k / S * Math.PI * 2; return g.v([x, Math.sin(a) * r * WHEEL_R, Math.cos(a) * r * WHEEL_R], c, m); });
        const skin = (pts, c, m) => pts.map(([x, r]) => ring(x, r, c, m)).forEach((b, i, all) => {
            if (!i) return;
            const a = all[i - 1];
            for (let k = 0; k < S; k++) { const n = (k + 1) % S; g.i.push(a[k], a[n], b[n], a[k], b[n], b[k]); }
        });
        // 접지면과 둥근 어깨
        skin([[-0.5, 0.9], [-0.488, 0.95], [-0.445, 0.985], [-0.37, 1], [0.37, 1], [0.445, 0.985], [0.488, 0.95], [0.5, 0.9]], T, M.MATTE);
        for (const s of [-1, 1]) {
            skin([[s * 0.5, 0.9], [s * 0.5, 0.865]], T, M.MATTE);
            skin([[s * 0.5, 0.865], [s * 0.498, 0.8]], FULL, M.MARK);                                          // 컴파운드 색 띠
            skin([[s * 0.498, 0.8], [s * 0.48, 0.7], [s * 0.455, 0.645]], T, M.MATTE);
            skin([[s * 0.455, 0.645], [s * 0.462, 0.61]], [0.3, 0.3, 0.32], M.GLOSS);                               // 휠 테두리
            // 휠 덮개: 도는 것이 보이게 살을 번갈아 조금 밝게, 가운데는 너트
            const rim = Array.from({ length: S }, (_, k) => { const a = k / S * Math.PI * 2, d = k % (S / 4) < S / 8 ? 0.075 : 0.14; return g.v([s * 0.462, Math.sin(a) * WHEEL_R * 0.61, Math.cos(a) * WHEEL_R * 0.61], [d, d, d * 1.04], M.GLOSS); });
            const hub = Array.from({ length: S }, (_, k) => { const a = k / S * Math.PI * 2, d = k % (S / 4) < S / 8 ? 0.075 : 0.14; return g.v([s * 0.475, Math.sin(a) * WHEEL_R * 0.16, Math.cos(a) * WHEEL_R * 0.16], [d, d, d * 1.04], M.GLOSS); });
            for (let k = 0; k < S; k++) { const n = (k + 1) % S; g.i.push(rim[k], rim[n], hub[n], rim[k], hub[n], hub[k]); }
            skin([[s * 0.475, 0.16], [s * 0.49, 0.1], [s * 0.492, 0]], [0.42, 0.42, 0.45], M.GLOSS);
        }
        return g;
    }
    function shadowMesh() {
        const g = new Mesh();
        g.quad([-1.35, 0.02, 2.85], [1.35, 0.02, 2.85], [1.35, 0.02, -3.0], [-1.35, 0.02, -3.0], [0, 0, 0], M.SHADOW, [[-1, 1], [1, 1], [1, -1], [-1, -1]]);
        return g;
    }


    // ---------------------------------------------------------------- 서킷과 주변 풍경
    const hashI = (a, b) => { let h = Math.imul(a + 374761393, 668265263) ^ Math.imul(b + 1, 1274126177); h = Math.imul(h ^ (h >>> 13), 1103515245); return (h ^ (h >>> 16)) >>> 0; };
    // 풀밭처럼 초록이 뚜렷한 바닥만 잔디로 그린다. 나머지(아스팔트·모래·칠한 런오프)는 포장면
    const floorOf = c => c[1] > c[0] * 1.15 && c[1] > c[2] * 1.15 ? M.GROUND : M.RUNOFF;
    const NEON = [[1, 0.1, 0.6], [0.1, 0.85, 1], [1, 0.75, 0.15], [0.6, 0.25, 1], [1, 0.25, 0.2], [0.95, 0.95, 1]];

    // 반환: { solid: 풍경, flares: 밤에 번지는 조명 빛(따로 덧그린다) }
    function worldMesh(R) {
        const T = R.T, N = T.N, th = R.theme, g = new Mesh(), fx = new Mesh(), rand = rng(Math.round(T.L * 10));
        const street = th.wall < WALL;
        const pit = T.pit, inPit = i => {      // 이 표본이 피트 구간이면 스타트 라인 기준 거리, 아니면 null
            if (!pit) return null;
            const s = i * T.ds, r = s > T.L / 2 ? s - T.L : s;
            return r >= pit.from && r <= pit.to ? r : null;
        };
        const at = (i, d, h) => [T.x[i] - T.fz[i] * d, T.y[i] + h, T.z[i] + T.fx[i] * d];
        const scale = (v, k) => [v[0] * k, v[1] * k, v[2] * k];

        // 코너 근처일수록 1 (연석·포장된 런오프). 코너마다 번호를 매겨 런오프 색을 번갈아 쓴다
        const corner = blurRing(Float64Array.from(T.curv, c => smooth(1 / 300, 1 / 120, Math.abs(c))), 40);
        const cornerNo = new Int16Array(N);
        {
            let first = 0, n = 0, on = false;
            while (first < N - 1 && corner[first] > 0.15) first++;
            for (let k = 0; k < N; k++) {
                const i = (first + k) % N;
                if (corner[i] > 0.15) { if (!on) n++; on = true; } else on = false;
                cornerNo[i] = n;
            }
        }
        const kerbOn = i => Math.abs(T.curv[i]) > 1 / 260;

        // 벽까지의 거리: 옆에 다른 구간이 지나가거나 코너 안쪽이 좁으면 당긴다
        const wall = { '-1': new Float64Array(N), '1': new Float64Array(N) };
        const skip = Math.ceil(60 / T.ds);
        for (const sg of [-1, 1]) {
            const w = wall[sg];
            for (let i = 0; i < N; i++) {
                const c = T.curv[i] * sg;       // 양수면 이쪽이 코너 안쪽
                let lim = street ? lerp(th.wall, WALL + 1, c < 0 ? corner[i] : 0) : th.wall;    // 시가지: 직선은 벽이 바짝 붙고 코너 바깥만 물러난다
                search: for (let d = 9; d <= 27; d += 3) {
                    const p = at(i, sg * d, 0);
                    for (let j = 0; j < N; j += 2) {
                        const gap = Math.abs(i - j);
                        if (Math.min(gap, N - gap) < skip) continue;
                        const dx = p[0] - T.x[j], dz = p[2] - T.z[j];
                        if (dx * dx + dz * dz < 64) { lim = Math.min(lim, (d + 6) / 2); break search; }
                    }
                }
                if (c > 0) lim = Math.min(lim, 0.8 / c);
                w[i] = Math.max(HALF + KERB + 0.3, lim);
            }
            const src = Float64Array.from(w);
            for (let i = 0; i < N; i++) for (let k = -5; k <= 5; k++) w[i] = Math.min(w[i], src[mod(i + k, N)]);
            blurRing(w, 8);
            if (pit && pit.sign === sg) for (let i = 0; i < N; i++) { const r = inPit(i); if (r != null) w[i] = Math.max(w[i], pit.at(r) + 4.5); }
        }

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
            const w = wall[sg], pitSide = i => pit && pit.sign === sg && inPit(i) != null;
            const floor = i => {                // 연석 바깥 바닥: 직선은 verge, 코너는 그 코너의 런오프 색
                if (pitSide(i)) return TARMAC;
                const k = smooth(0.15, 0.4, corner[i]);
                return k ? mix3(th.verge, th.paint[cornerNo[i] % th.paint.length], k) : th.verge;
            };
            const near = i => th.band && !pitSide(i) ? th.band : floor(i);              // 노면에 붙은 색 띠
            const edge = i => Math.min(w[i], HALF + KERB + (th.band ? 2.4 : 0));
            strip(K(sg * HALF), K(sg * (HALF + KERB)), 0, 0.05, i => kerbOn(i) ? FULL : near(i), i => kerbOn(i) ? M.KERB : floorOf(near(i)));
            if (th.band) strip(K(sg * (HALF + KERB)), i => sg * edge(i), -0.02, -0.03, near, i => floorOf(near(i)));
            strip(i => sg * edge(i), i => sg * w[i], th.band ? -0.03 : -0.02, -0.08, floor, i => floorOf(floor(i)));
            strip(i => sg * w[i], i => sg * (w[i] + 7), -0.08, -0.7, K(th.ground), K(floorOf(th.ground)));
        }

        // 가장 가까운 노면 거리(풍경을 놓을 때 쓴다)
        const nearest = (x, z) => { let b = Infinity, k = 0; for (let j = 0; j < N; j += 3) { const dx = x - T.x[j], dz = z - T.z[j], q = dx * dx + dz * dz; if (q < b) { b = q; k = j; } } return [Math.sqrt(b), k]; };
        const clear = (p, r) => nearest(p[0], p[2])[0] > r;

        // 눈에 띄는 건물. 차지한 자리는 keep 에 적어 관중석·조명탑·나무·건물이 겹치지 않게 한다
        const keep = [], free = p => !keep.some(c => Math.hypot(p[0] - c[0], p[2] - c[1]) < c[2]);
        const marks = {
            sphere() {                          // 라스베이거스: 노면이 둘러 도는 커다란 공 모양 전광판
                let cx = 0, cz = 0, n = 0;
                for (let i = Math.floor(N * 0.21); i < N * 0.37; i++) { cx += T.x[i]; cz += T.z[i]; n++; }
                cx /= n; cz /= n;
                const [d, k] = nearest(cx, cz), r = Math.min(76, d - 18), y = T.y[k];
                if (r < 30) return;
                g.lit = 0.25;
                g.ball([cx, y + r * 0.42, cz], r, [0.08, 0.7, 0.85], M.SCREEN, 1, 1, 1, 24, 48);
                g.tube([[cx, y - 1, cz], [cx, y + 3, cz]], r * 0.86, [0.1, 0.1, 0.12], M.MATTE, 32);
                keep.push([cx, cz, r + 12]);
            },
            hotel() {                           // 야스 마리나: 노면 위를 건너는 호텔과 빛나는 지붕
                const q = lineAt(T, T.L * 0.78), r = [-q.fz, 0, q.fx], f = [q.fx, 0, q.fz], o = [q.x, q.y, q.z];
                const L0 = wall[-1][q.i], R0 = wall[1][q.i];
                g.lit = 0.6;
                for (const [sg, w] of [[-1, L0], [1, R0]]) {
                    const c = add3(o, r, sg * (w + 17));
                    if (nearest(c[0], c[2])[0] < w + 12) continue;
                    g.box3([c[0], c[1] + 15, c[2]], scale(r, 12), [0, 16, 0], scale(f, 30), [0.86, 0.87, 0.9], M.WINDOWS);
                    keep.push([c[0], c[2], 36]);
                }
                g.box3(add3([o[0], o[1] + 11.5, o[2]], r, (R0 - L0) / 2), scale(r, (L0 + R0) / 2 + 6), [0, 1.5, 0], scale(f, 8), [0.8, 0.81, 0.84], M.WINDOWS);
                g.shell([o[0], o[1] + 20, o[2]], scale(r, 52), [0, 22, 0], scale(f, 46), [0.5, 0.35, 0.95], M.SCREEN, 10, 28, 0.5);
                keep.push([o[0], o[2], 50]);
            },
        };
        if (marks[th.mark]) marks[th.mark]();
        g.lit = 1;

        // 벽(광고판)과 철망. 세로 면이라 양쪽에서 보인다. 다른 구간의 노면 위에 서는 벽은 뺀다.
        // 광고판 한 장은 표본 두 칸(6m), 같은 색이 열 장씩 이어진다
        for (const sg of [-1, 1]) for (let i = 0; i < N; i++) {
            const j = (i + 1) % N, w = wall[sg], a = at(i, sg * w[i], 0), s = i * 3, e = s + 3;
            if (!clear(a, HALF + 0.6)) continue;
            const base = th.boards[hashI(Math.floor(i / 20), sg + 2) % th.boards.length], tone = Math.floor(i / 2) % 2 ? 0.84 : 1;
            const put = (d0, d1, lo, hi, m, c) => g.quad(at(i, sg * d0, lo), at(j, sg * d1, lo), at(j, sg * d1, hi), at(i, sg * d0, hi), c, m, [[s, 0], [e, 0], [e, hi - lo], [s, hi - lo]]);
            const r = pit && pit.sign === sg ? inPit(i) : null;
            put(w[i], w[j], -0.7, 1.05, M.WALL, scale(base, tone));
            if (r == null) put(w[i], w[j], 1.05, street ? 4.4 : 3.4, M.FENCE, FULL);
            else if (pit.at(r) > HALF + 6 && r > pit.from + 60 && r < pit.to - 60) {   // 노면과 피트레인 사이의 낮은 벽
                const m = (HALF + pit.at(r) - 3) / 2;
                put(m, m, -0.1, 1.05, M.WALL, [0.8, 0.8, 0.82]);
            }
        }
        if (pit) {                              // 피트레인 노면과 피트 건물(차고 위에 팀 색 띠)
            const mid = i => { const r = inPit(i); return pit.sign * (r == null ? WALL : pit.at(r)); };
            strip(i => mid(i) - 3.2, i => mid(i) + 3.2, 0.0, 0.0, K([0.5, 0.5, 0.5]), K(M.PIT), i => inPit(i) != null && inPit((i + 1) % N) != null);
            const teams = [...new Set(R.list.map(o => (R.drivers[o.num] || {}).color).filter(Boolean))];
            let bay = 0;
            for (let s = Math.max(pit.from + 90, -200); s < Math.min(pit.to - 90, 160); s += 12) {
                const q = lineAt(T, s), d = pit.sign * (pit.at(s) + 4.6 + 6), y = T.y[q.i];
                const c = [q.x - q.fz * d, y + 4, q.z + q.fx * d];
                if (Math.abs(q.curv) > 1 / 400 || !clear(c, HALF + 9)) continue;
                g.box3(c, [-q.fz * 6, 0, q.fx * 6], [0, 4.4, 0], [q.fx * 6, 0, q.fz * 6], [0.82, 0.83, 0.86], M.WINDOWS);
                const door = pit.sign * (pit.at(s) + 4.55), front = [q.x - q.fz * door, y, q.z + q.fx * door];
                g.box3([front[0], y + 1.5, front[2]], [-q.fz * 0.04, 0, q.fx * 0.04], [0, 1.6, 0], [q.fx * 4.6, 0, q.fz * 4.6], [0.09, 0.09, 0.1], M.GLOSS);
                if (teams.length) g.box3([front[0], y + 3.5, front[2]], [-q.fz * 0.07, 0, q.fx * 0.07], [0, 0.34, 0], [q.fx * 5.6, 0, q.fz * 5.6], hex(teams[Math.floor(bay / 2) % teams.length]), M.MATTE);
                bay++;
            }
        }

        // 노면을 가로지르는 구조물: 스타트 라인의 신호등과 직선 구간의 광고 다리
        const gantry = (s, top, col, mat) => {
            const q = lineAt(T, s), r = [-q.fz, 0, q.fx], f = [q.fx, 0, q.fz], base = [q.x, q.y, q.z];
            const L0 = -Math.min(wall[-1][q.i], 11.5), R0 = Math.min(wall[1][q.i], 11.5);
            for (const d of [L0, R0]) g.box3(add3([base[0], base[1] + 3.4, base[2]], r, d), scale(r, 0.2), [0, 4, 0], scale(f, 0.2), [0.2, 0.2, 0.23], M.GLOSS);
            g.box3(add3([base[0], base[1] + 7.1 + top, base[2]], r, (L0 + R0) / 2), scale(r, (R0 - L0) / 2 + 0.4), [0, 0.6 + top, 0], scale(f, 0.35), col, mat);
            return { base, r, f };
        };
        {
            const { base, r, f } = gantry(14, 0, [0.1, 0.1, 0.12], M.GLOSS);
            for (let k = -2; k <= 2; k++) g.box3(add3(add3([base[0], base[1] + 7.1, base[2]], r, k * 1.3), f, -0.38), scale(r, 0.26), [0, 0.26, 0], scale(f, 0.03), [0.35, 0.02, 0.02], M.GLOSS);
        }
        for (const [k, frac] of [0.27, 0.52, 0.77].entries()) {
            let s = T.L * frac;
            for (let n = 0; n < 40 && (corner[lineAt(T, s).i] > 0.02 || inPit(lineAt(T, s).i) != null); n++) s += 15;      // 가까운 직선을 찾는다
            const q = lineAt(T, s);
            if (corner[q.i] <= 0.02 && free([q.x, 0, q.z])) gantry(s, 0.5, th.boards[k % th.boards.length], M.WALL);
        }

        // 관중석: 스타트 직선의 피트 반대편 + 급한 코너 바깥쪽
        const stand = (s, sg, len) => {
            const q = lineAt(T, s), w = wall[sg][q.i] + 4, r = [-q.fz * sg, 0, q.fx * sg], f = [q.fx, 0, q.fz], o = [q.x, q.y, q.z];
            for (const e of [-len / 2, 0, len / 2]) for (const d of [w, w + 8, w + 16]) { const c = add3(add3(o, r, d), f, e); if (!clear(c, HALF + 5) || !free(c)) return; }
            const P = (d, h, e) => { const p = add3(add3(o, r, w + d), f, e); p[1] += h; return p; };
            const a = -len / 2, b = len / 2;
            g.quad(P(0, 1.6, a), P(0, 1.6, b), P(13, 9, b), P(13, 9, a), FULL, M.CROWD, [[0, 0], [len, 0], [len, 15], [0, 15]]);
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
                g.box3(c, scale(r, 0.5), [0, 0.7, 0], scale(f, 0.03), [0.94, 0.94, 0.94], M.MATTE);
                for (let n = 0; n < k; n++) g.box3(add3([c[0], c[1] - 0.42 + n * 0.42, c[2]], f, -0.05), scale(r, 0.4), [0, 0.1, 0], scale(f, 0.02), [0.85, 0.08, 0.06], M.MATTE);
            }
        }

        // 조명탑: 노면 양쪽에 번갈아 선다. 등에서 번지는 빛은 따로 모아 밤에만 덧그린다
        const flare = (p, col, size) => {
            fx.lit = size / 12;
            const q = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([u, w]) => fx.v(p, col, M.FLARE, u, w));
            fx.i.push(q[0], q[1], q[2], q[0], q[2], q[3]);
        };
        if (th.lamps) {
            const tall = street ? 15 : 27, gap = street ? 48 : 64;
            for (let s = 20, k = 0; s < T.L - gap / 2; s += gap, k++) {
                const q = lineAt(T, s), sg = k % 2 ? 1 : -1, d = sg * (wall[sg][q.i] + 3.5), p = [q.x - q.fz * d, q.y, q.z + q.fx * d];
                if (nearest(p[0], p[2])[0] < Math.abs(d) - 1.5 || !free(p) || (pit && pit.sign === sg && inPit(q.i) != null)) continue;
                g.tube([[p[0], p[1] - 1, p[2]], [p[0], p[1] + tall, p[2]]], 0.3, [0.3, 0.31, 0.33], M.MATTE, 6);
                const h = [p[0] + q.fz * sg * 1.3, p[1] + tall, p[2] - q.fx * sg * 1.3];
                const hw = street ? 0.9 : 1.7;
                g.box3(h, [q.fx * hw, 0, q.fz * hw], [0, hw * 0.32, 0], [-q.fz * 0.3, 0, q.fx * 0.3], [1, 0.98, 0.92], M.GLOW);
                flare(h, [1, 0.95, 0.84], street ? 5 : 7);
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
            const d = Math.sqrt(near), avg = H / W, hill = (Math.sin(x * 0.006 + 1.3) * Math.cos(z * 0.0051) + 0.8) * th.hills * smooth(90, 420, d);
            return [lerp((low === Infinity ? avg : low) - 0.9, avg - 0.9 + hill, smooth(30, 110, d)), d];
        };
        const glowOf = d => 1 - smooth(25, 110, d);             // 조명탑 빛은 노면에서 멀어지면 닿지 않는다
        const nx = Math.ceil((x1 - x0 + PAD * 2) / cell), nz = Math.ceil((z1 - z0 + PAD * 2) / cell), first = g.m.length, soil = floorOf(th.ground);
        for (let a = 0; a <= nz; a++) for (let b = 0; b <= nx; b++) {
            const x = x0 - PAD + b * cell, z = z0 - PAD + a * cell, [h, d] = groundAt(x, z);
            g.lit = glowOf(d);
            g.v([x, h, z], th.ground, soil, d, -1);             // 텍스처 좌표의 둘째 칸이 -1 이면 잔디 깎은 결을 그리지 않는다
        }
        for (let a = 0; a < nz; a++) for (let b = 0; b < nx; b++) {
            const i = first + a * (nx + 1) + b;
            g.i.push(i, i + 1, i + nx + 2, i, i + nx + 2, i + nx + 1);
        }

        // 나무와 건물
        const dark = c => scale(c, 0.62);
        const tree = (p, y, k) => {
            const t = 0.8 + rand() * 0.45;
            if (th.trees === 'palm') {
                const h = 7 + rand() * 6, top = [p[0] + (rand() - 0.5) * 1.4, y + h, p[2] + (rand() - 0.5) * 1.4], col = [0.17 * t, 0.31 * t, 0.12 * t];
                g.tube([[p[0], y - 0.5, p[2]], [(p[0] * 2 + top[0]) / 3, y + h * 0.5, (p[2] * 2 + top[2]) / 3], top], 0.19, [0.36, 0.3, 0.22], M.MATTE, 5);
                for (let n = 0; n < 7; n++) {
                    const a = n / 7 * Math.PI * 2 + k, cx = Math.cos(a), cz = Math.sin(a), len = 2.6 + rand();
                    const mid = [top[0] + cx * len * 0.55, top[1] + 0.5, top[2] + cz * len * 0.55], w = [-cz * 0.5, 0, cx * 0.5];
                    const v0 = g.v(top, col, M.MATTE), v1 = g.v(add3(mid, w, 1), col, M.MATTE), v2 = g.v(add3(mid, w, -1), col, M.MATTE);
                    const v3 = g.v([top[0] + cx * len, top[1] - 1.1, top[2] + cz * len], dark(col), M.MATTE);
                    g.i.push(v0, v1, v2, v1, v3, v2);
                }
                return;
            }
            const h = 6 + rand() * 7, col = th.trees === 'leaf' ? [0.19 * t, 0.33 * t, 0.11 * t] : [0.13 * t, 0.27 * t, 0.1 * t];
            g.box(p[0], y + h * 0.14, p[2], 0.45, h * 0.34, 0.45, [0.24, 0.17, 0.11], M.MATTE);
            if (th.trees === 'leaf') {          // 활엽수: 둥근 수관
                const r = h * (0.3 + rand() * 0.08);
                return g.ball([p[0], y + h * 0.3 + r * 0.9, p[2]], r, col, M.MATTE, 1, 0.92, 1, 4, 7);
            }
            const cone = (b, top, r) => {
                const tip = g.v([p[0], y + h * top, p[2]], col, M.MATTE), ring = [];
                for (let n = 0; n < 7; n++) { const a = n / 7 * Math.PI * 2 + k; ring.push(g.v([p[0] + Math.cos(a) * h * r, y + h * b, p[2] + Math.sin(a) * h * r], dark(col), M.MATTE)); }
                for (let n = 0; n < 7; n++) g.tri(tip, ring[n], ring[(n + 1) % 7]);
            };
            cone(0.22, 0.75, 0.27); cone(0.5, 1, 0.19);                                 // 침엽수: 포갠 두 뿔
        };
        const building = (p, y, i) => {
            const tower = th.neon && rand() < 0.12, h = tower ? 70 + rand() * 60 : 8 + rand() ** 2 * 50, w = (tower ? 14 : 6) + rand() * 9;
            const t = rand() * 0.18 + 0.55, a = rand() * 0.6 + Math.atan2(T.fz[i], T.fx[i]);
            const r = [Math.cos(a) * w, 0, Math.sin(a) * w], f = [-Math.sin(a) * w * 0.7, 0, Math.cos(a) * w * 0.7];
            g.box3([p[0], y + h / 2 - 1, p[2]], r, [0, h / 2, 0], f, [t, t * 0.98, t * 0.94], M.WINDOWS);
            if (th.neon && rand() < 0.75) {     // 건물을 두른 네온 띠
                const col = NEON[Math.floor(rand() * NEON.length)], up = y + h * (0.55 + rand() * 0.4);
                g.box3([p[0], up, p[2]], scale(r, 1.02), [0, tower ? 1.6 : 0.7, 0], scale(f, 1.02), col, M.GLOW);
                if (tower) g.box3([p[0], y + h - 1.4, p[2]], scale(r, 1.02), [0, 0.5, 0], scale(f, 1.02), col, M.GLOW);
            }
        };
        const total = th.forest + th.city;
        for (let k = 0, put = 0; k < total * 8 && put < total; k++) {
            const i = Math.floor(rand() * N), sg = rand() < 0.5 ? -1 : 1, city = rand() * total < th.city;
            const off = (city ? 32 : 22) + rand() ** 1.6 * (city ? 230 : 170);
            const p = at(i, sg * off, 0), [d] = nearest(p[0], p[2]);
            if (d < (city ? 30 : 20) || (inPit(i) != null && off < 50) || !free(p)) continue;
            const y = groundAt(p[0], p[2])[0];
            put++;
            g.lit = glowOf(d);
            if (city) building(p, y, i); else tree(p, y, k);
        }
        g.lit = 1;
        return { solid: g, flares: fx };
    }

    // ---------------------------------------------------------------- 셰이더
    const VS = `#version 300 es
    layout(location=0) in vec3 aP; layout(location=1) in vec4 aN; layout(location=2) in vec4 aC; layout(location=3) in vec2 aU;
    uniform mat4 uVP, uM; uniform vec3 uEye, uCamR, uCamU;
    out vec3 vW, vN, vC, vO; out vec2 vU; out float vL; flat out int vM;
    void main() {
        vec4 w = uM * vec4(aP, 1.0);
        vM = int(aN.w * 127.0 + 0.5);
        // 조명 빛은 늘 화면을 보는 네모로 편다. 멀리 있어도 점으로 사라지지 않게 최소 크기를 둔다
        if (vM == ${M.FLARE}) w.xyz += (uCamR * aU.x + uCamU * aU.y) * max(aC.a * 12.0, distance(w.xyz, uEye) * 0.011);
        vW = w.xyz; vO = aP; vN = mat3(uM) * aN.xyz; vC = aC.rgb; vL = aC.a; vU = aU;
        gl_Position = uVP * w;
    }`;
    const FS = `#version 300 es
    precision highp float;
    in vec3 vW, vN, vC, vO; in vec2 vU; in float vL; flat in int vM;
    uniform vec3 uEye, uMark, uSun, uSunCol, uAmbUp, uAmbDn, uHaze, uSkyTop, uKerbA, uKerbB;
    uniform float uLap, uNight, uTime, uLanes, uFog, uLidL, uSkinL;
    uniform mediump sampler2DArray uLids;       // 모든 차의 헬멧 그림(작게), 층 번호는 uLidL
    uniform mediump sampler2D uLid;             // 내가 탄 차의 헬멧 그림(크게) — uLidL 이 음수일 때 쓴다
    uniform mediump sampler2DArray uSkins;      // 모든 차의 도색 그림(작게), 층 번호는 uSkinL
    uniform mediump sampler2D uSkin;            // 내가 탄 차의 도색 그림(크게) — uSkinL 이 음수일 때 쓴다
    out vec4 o;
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
        vec3 c = vC, glow = vec3(0.0); float gloss = 0.0, alpha = 1.0, near = exp(-dist / 45.0), fog = 1.0 - exp(-pow(dist / uFog, 1.4));
        if (vM == ${M.ROAD}) {
            float u = vU.x, s = vU.y, w = max(fwidth(u), 0.01), line = (vC.r - 0.5) * 16.0;
            c = vec3(0.235, 0.238, 0.25) * (0.93 + 0.14 * noise(vW.xz * 0.3));
            c *= 1.0 + (noise(vW.xz * 9.0) - 0.5) * 0.34 * near + (noise(vec2(u * 5.0, s * 0.35)) - 0.5) * 0.2 * exp(-dist / 120.0);
            c *= 1.0 - 0.3 * exp(-pow((u - line) / 1.7, 2.0));
            if (uLanes > 0.5) {                                               // 평소에는 일반 도로인 시가지 서킷: 닳은 차선이 남아 있다
                float part = hash(vec2(floor(s / 240.0), 7.0));
                c = mix(c, vec3(0.6), band(abs(abs(u) - 3.3), -1.0, 0.07, w) * step(fract(s / 12.0), 0.3) * step(0.25, part) * 0.4);
                c = mix(c, vec3(0.7, 0.56, 0.1), band(abs(abs(u + 0.4) - 0.17), -1.0, 0.06, w) * step(part, 0.45) * 0.5);
            }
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
            gloss = 0.05 + 0.08 * uNight;
        } else if (vM == ${M.PIT}) {
            c = vec3(0.3, 0.305, 0.32) * (0.9 + 0.2 * noise(vW.xz * 6.0) * near);
        } else if (vM == ${M.KERB}) {
            float w = fwidth(vU.y), t = vU.y / 3.0, k = clamp((0.25 - abs(fract(t) - 0.5)) / max(w / 3.0, 0.02) + 0.5, 0.0, 1.0);
            c = mix(uKerbB, uKerbA, mix(k, 0.5, smoothstep(1.2, 3.0, w)));
        } else if (vM == ${M.RUNOFF}) {                                       // 포장된 바닥: 아스팔트, 모래, 색을 칠한 런오프
            c *= (0.9 + 0.2 * noise(vW.xz * 0.35)) * (1.0 + (noise(vW.xz * 8.0) - 0.5) * 0.26 * near);
            gloss = 0.03;
        } else if (vM == ${M.GROUND}) {
            float g = noise(vW.xz * 0.05) * 0.5 + noise(vW.xz * 0.4) * 0.5;
            c *= 0.82 + 0.32 * g + (noise(vW.xz * 7.0) - 0.5) * 0.4 * near;
            if (vU.y > -0.5) c *= 1.0 + 0.07 * sign(sin(vU.y * 0.52));       // 노면 옆 잔디의 깎은 결
        } else if (vM == ${M.WALL}) {                                         // 광고판: 색은 꼭짓점이 정하고, 글자처럼 보이는 밝은 칸을 얹는다
            float q = mod(vU.x, 6.0), id = floor(vU.x / 6.0), y = vU.y, w = max(fwidth(vU.x), 0.02);
            vec3 ink = dot(vC, vec3(0.3, 0.6, 0.1)) > 0.6 ? vec3(0.1, 0.1, 0.14) : vec3(0.95);
            float txt = band(y, 1.0, 1.42, 0.02) * band(q, 0.9, 5.1, w) * band(fract(q * 2.4), 0.12, 0.88, w * 2.4) * step(0.22, hash(vec2(floor(q * 2.4), floor(id / 10.0))));
            c = mix(c, ink, txt * (1.0 - smoothstep(0.15, 0.6, w)));
            c = mix(c, c * 0.55, band(q, -1.0, 0.1, w));
        } else if (vM == ${M.FENCE}) {
            vec2 w = max(fwidth(vU), vec2(0.004));
            float post = 1.0 - smoothstep(0.06, 0.06 + w.x, abs(mod(vU.x, 6.0) - 3.0));
            float wire = max(1.0 - smoothstep(0.012, 0.012 + w.x, abs(fract(vU.x * 2.5) - 0.5) / 2.5), 1.0 - smoothstep(0.012, 0.012 + w.y, abs(fract(vU.y * 2.5) - 0.5) / 2.5));
            c = vec3(0.4, 0.42, 0.45);
            alpha = (max(post * 0.9, wire * 0.45 * exp(-dist / 40.0)) + 0.05) * exp(-dist / 260.0);
        } else if (vM == ${M.CROWD}) {
            vec2 p = vec2(vU.x * 1.7, vU.y * 1.1), id = floor(p); float h = hash(id), r = length(fract(p) - vec2(0.5, 0.45));
            vec3 shirt = h < 0.2 ? vec3(0.8, 0.12, 0.1) : h < 0.35 ? vec3(0.95, 0.5, 0.08) : h < 0.5 ? vec3(0.12, 0.22, 0.5) : h < 0.6 ? vec3(0.1, 0.55, 0.45) : h < 0.85 ? vec3(0.85) : vec3(0.18);
            c = mix(mix(vec3(0.32, 0.34, 0.38), shirt, smoothstep(0.42, 0.34, r) * step(0.12, h)), vec3(0.5, 0.42, 0.41), smoothstep(0.3, 1.2, fwidth(p.x)));
        } else if (vM == ${M.WINDOWS}) {
            vec2 p = vU / vec2(2.6, 3.1), q = fract(p), w = fwidth(p);
            float wallK = step(abs(n.y), 0.5), blur = smoothstep(0.4, 1.0, max(w.x, w.y)), h = hash(floor(p));
            float win = band(q.x, 0.16, 0.84, w.x) * band(q.y, 0.3, 0.82, w.y) * (1.0 - blur) * wallK;
            c = mix(c, vec3(0.16, 0.22, 0.3) * (0.7 + 0.7 * h), win); gloss = win * 0.3;
            // 밤에는 불 켜진 창이 보인다. 멀리서는 창 하나하나 대신 평균 밝기로
            glow = (step(0.45, h) * mix(vec3(1.0, 0.8, 0.5), vec3(0.65, 0.85, 1.0), step(0.85, h)) * win * 0.9 + vec3(0.5, 0.42, 0.3) * 0.22 * blur * wallK) * uNight;
        } else if (vM == ${M.PAINT}) { c = (uSkinL < 0.0 ? texture(uSkin, vU) : texture(uSkins, vec3(vU, uSkinL))).rgb; gloss = 0.55; }      // 팀 도색은 그림에서
        else if (vM == ${M.GLOSS}) gloss = 0.4;
        else if (vM == ${M.MARK}) { c = uMark; gloss = 0.2; }
        else if (vM == ${M.HELMET}) { vec4 t = uLidL < 0.0 ? texture(uLid, vU) : texture(uLids, vec3(vU, uLidL)); c = t.rgb; gloss = t.a; }   // 색은 그림에서, 반들거림은 알파에서
        else if (vM == ${M.GLOW}) { o = vec4(mix(c * 1.15, uHaze, fog), 1.0); return; }
        else if (vM == ${M.SCREEN}) {                                         // 전광판 건물: 낮에는 흰 껍데기, 밤에는 천천히 흐르는 빛
            float t = uTime * 0.05;
            float wave = sin(vU.y * 10.0 + sin(vU.x * 12.566 + t * 2.0) * 1.4 - t * 4.0);
            float q = noise(vec2(vU.x * 16.0 + t, vU.y * 8.0 - t * 0.6));
            vec3 lit = mix(mix(vC, vC.brg, smoothstep(-0.5, 0.5, wave)), vec3(1.0, 0.55, 0.1), smoothstep(0.55, 0.8, q)) * (0.3 + 0.6 * q);
            vec2 cell = vU * vec2(420.0, 170.0), fw = fwidth(cell);                 // 가까이서는 전구 알갱이가 보인다
            lit *= mix(0.45 + 0.9 * smoothstep(0.5, 0.25, length(fract(cell) - 0.5)), 1.0, smoothstep(0.25, 0.8, max(fw.x, fw.y)));
            vec3 shellC = (vC * 0.2 + 0.62) * (mix(uAmbDn, uAmbUp, n.y * 0.5 + 0.5) + uSunCol * max(dot(n, uSun), 0.0));
            o = vec4(mix(mix(shellC, lit, uNight), uHaze, fog), 1.0); return;
        } else if (vM == ${M.FLARE}) {                                        // 조명탑 불빛(덧셈으로 그린다)
            float r = length(vU), core = max(1.0 - r, 0.0);
            float a = pow(core, 3.0) * 0.55 + exp(-r * 13.0) * 1.3 + (exp(-abs(vU.y) * 34.0) + 0.6 * exp(-abs(vU.x) * 34.0)) * pow(core, 1.5) * 0.45;
            o = vec4(vC * a * uNight * (1.0 - fog), 1.0); return;
        } else if (vM == ${M.SHADOW}) {
            float a = smoothstep(1.0, 0.35, abs(vU.x)) * smoothstep(1.0, 0.72, abs(vU.y));
            o = vec4(0.0, 0.0, 0.0, a * mix(0.55, 0.42, uNight)); return;
        }
        float flood = uNight * vL;                                            // 조명탑 빛: 위에서, 사방에서 고르게
        vec3 light = mix(uAmbDn, uAmbUp, n.y * 0.5 + 0.5) + uSunCol * max(dot(n, uSun), 0.0) + vec3(0.97, 0.95, 0.9) * flood * (0.5 + 0.38 * max(n.y, 0.0));
        vec3 rgb = c * light + glow;
        if (gloss > 0.0) {
            vec3 r = reflect(-V, n); float f = pow(1.0 - max(dot(n, V), 0.0), 4.0);
            vec3 env = mix(uAmbDn, mix(uHaze, uSkyTop, clamp(r.y, 0.0, 1.0)), smoothstep(-0.08, 0.1, r.y));
            env += vec3(1.0, 0.97, 0.9) * pow(max(cos(atan(r.z, r.x) * 7.0), 0.0), 24.0) * band(r.y, 0.1, 0.55, 0.08) * 2.4 * flood;   // 차체에 비친 조명탑
            rgb = mix(rgb, env, gloss * (0.1 + 0.6 * f)) + uSunCol * pow(max(dot(r, uSun), 0.0), 60.0) * gloss * 1.5;
        }
        o = vec4(mix(rgb, uHaze, fog), alpha);
    }`;
    const SKY_VS = `#version 300 es
    uniform vec3 uR, uU, uF; out vec3 vD;
    void main() { vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0); vD = uF + uR * p.x + uU * p.y; gl_Position = vec4(p, 1.0, 1.0); }`;
    const SKY_FS = `#version 300 es
    precision highp float; in vec3 vD; out vec4 o;
    uniform vec3 uTop, uLow, uSun, uSunCol, uCloud;
    float hash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
    float noise(vec2 p) { vec2 i = floor(p), f = fract(p); f = f * f * (3.0 - 2.0 * f); return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y); }
    void main() {
        vec3 d = normalize(vD); float y = max(d.y, 0.0), s = max(dot(d, uSun), 0.0);
        vec3 c = mix(uLow, uTop, pow(y, 0.55));
        c = mix(c, uLow * 1.1, pow(s, 3.0) * (1.0 - y) * 0.5);                // 해가 있는 쪽 지평선이 더 환하다
        if (d.y > 0.02) { vec2 p = d.xz / (d.y + 0.12) * 1.6; float n = noise(p) * 0.55 + noise(p * 2.3) * 0.3 + noise(p * 5.1) * 0.15; c = mix(c, uCloud, smoothstep(0.52, 0.8, n) * smoothstep(0.02, 0.2, d.y) * 0.75); }
        c += uSunCol * (pow(s, 900.0) * 2.0 + pow(s, 12.0) * 0.22);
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
    // eye: 차 기준 위치(오른쪽, 위, 앞), down: 바라보는 방향의 아래 기울기, fov: 세로 화각(도)
    // onboard 는 중계 화면의 온보드처럼 흡기구 위 카메라에서 헬멧 너머로 내려다본다
    // look 이 있으면 그 자리(차 기준)를 바라본다 — front 는 차 앞에서 돌아보며 도색을, face 는 운전석 바로 앞에서 헤일로 사이로 헬멧을 보여 준다
    const CAMERAS = {
        onboard: { eye: [0, 1.07, -0.45], down: 0.27, fov: 50 },
        cockpit: { eye: [0, HEAD_Y + 0.015, 0.03], down: 0.06, fov: 64, hideHelmet: true },
        face: { eye: [0.24, HEAD_Y + 0.025, 1.05], look: [0, HEAD_Y + 0.03, 0], fov: 32 },
        chase: { eye: [0, 1.95, -6.5], down: 0.14, fov: 56, loose: true },
        front: { eye: [1.9, 1.05, 4.7], look: [0, 0.5, 0.2], fov: 40 },
        heli: { eye: [0, 24, -24], down: 0.72, fov: 48, loose: true },
    };

    // ---------------------------------------------------------------- 화면 하나
    const IDENT = basis([1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, 0]);
    const css = c => `rgb(${c.map(v => Math.round(clamp(v, 0, 1) * 255)).join(',')})`;

    function create(canvas, hud, opt) {
        const gl = canvas.getContext('webgl2', { antialias: true, alpha: false, powerPreference: 'high-performance' });
        if (!gl) return null;
        const main = program(gl, VS, FS), sky = program(gl, SKY_VS, SKY_FS), empty = gl.createVertexArray();
        const car = carMesh().upload(gl), helmet = helmetMesh().upload(gl), gloves = glovesMesh().upload(gl), wheel = wheelMesh().upload(gl), shadow = shadowMesh().upload(gl);
        const carFar = carMesh(true).upload(gl), wheelFar = wheelMesh(12).upload(gl);          // 60m 밖의 차는 성긴 메시로
        const ctx = hud.getContext('2d');
        const calm = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
        const st = { R: null, world: null, fx: null, num: null, cam: 'onboard', raf: 0, t: 0, last: 0, spin: {}, eye: null, map: null, lost: false };

        // 헬멧과 도색 그림: 모든 차의 것은 작게 그려 한 묶음(층마다 한 대)으로, 내가 탄 차의 것은 크게 따로 올린다
        const lids = { far: new Lid(LID_FAR), near: new Lid(LID_NEAR), all: null, mine: gl.createTexture(), who: null };
        const skins = { far: new Skin(SKIN_FAR), near: new Skin(SKIN_NEAR), all: null, mine: gl.createTexture() };
        const aniso = gl.getExtension('EXT_texture_filter_anisotropic');
        const soften = target => {
            gl.generateMipmap(target);
            gl.texParameteri(target, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR); gl.texParameteri(target, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
            gl.texParameteri(target, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(target, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
            if (aniso) gl.texParameterf(target, aniso.TEXTURE_MAX_ANISOTROPY_EXT, 4);
        };
        // 묶음 텍스처는 크기를 바꿀 수 없어 녹화가 바뀔 때마다 새로 만든다. draw(o, i) 는 i 번째 층에 올릴 그림을 돌려준다
        function stack(unit, old, size, list, draw) {
            if (old) gl.deleteTexture(old);
            const tex = gl.createTexture();
            gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D_ARRAY, tex);
            gl.texStorage3D(gl.TEXTURE_2D_ARRAY, Math.log2(size) + 1, gl.RGBA8, size, size, Math.max(1, list.length));
            list.forEach((o, i) => gl.texSubImage3D(gl.TEXTURE_2D_ARRAY, 0, 0, 0, i, size, size, 1, gl.RGBA, gl.UNSIGNED_BYTE, draw(o, i)));
            soften(gl.TEXTURE_2D_ARRAY);
            return tex;
        }
        function paintAll(list) {
            lids.who = null;
            lids.all = stack(0, lids.all, LID_FAR, list, (o, i) => { o.layer = i; return paintLid(lids.far, o.helmet); });
            skins.all = stack(2, skins.all, SKIN_FAR, list, o => paintSkin(skins.far, o.paint, o.num));
        }
        function paintMine(o) {
            lids.who = o ? o.num : null;
            gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, lids.mine);
            if (o) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, LID_NEAR, LID_NEAR, 0, gl.RGBA, gl.UNSIGNED_BYTE, paintLid(lids.near, o.helmet));
            else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([128, 128, 128, 178]));
            soften(gl.TEXTURE_2D);
            gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_2D, skins.mine);
            if (o) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, paintSkin(skins.near, o.paint, o.num));
            else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([128, 128, 128, 255]));
            soften(gl.TEXTURE_2D);
        }
        paintAll([]); paintMine(null);
        gl.useProgram(main.p); gl.uniform1i(main.u.uLids, 0); gl.uniform1i(main.u.uLid, 1); gl.uniform1i(main.u.uSkins, 2); gl.uniform1i(main.u.uSkin, 3);

        function setReplay(data) {
            for (const k of ['world', 'fx']) if (st[k]) { gl.deleteVertexArray(st[k].vao); gl.deleteBuffer(st[k].vb); gl.deleteBuffer(st[k].ib); st[k] = null; }
            st.R = readReplay(data); st.eye = null; st.spin = {}; st.map = null;
            if (!st.R) return false;
            const w = worldMesh(st.R);
            st.world = w.solid.upload(gl);
            if (w.flares.i.length) st.fx = w.flares.upload(gl);
            paintAll(st.R.list);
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
            const C = CAMERAS[st.cam], shake = calm || !playing || C.loose || C.look ? 0 : Math.min(1, me.v / 85) * 0.006;
            const j = k => (Math.sin(now * 0.041 * k) + Math.sin(now * 0.067 * k + k)) * shake;
            let eye, fwd;
            if (C.loose) {                      // 뒤따르는 카메라: 차의 방향을 조금 늦게 따라간다
                if (!st.eye || !playing) st.eye = me.f.slice();
                st.eye = norm(add3(st.eye, add3(me.f, st.eye, -1), 1 - Math.exp(-dt * 5)));
                const flat = norm([st.eye[0], st.eye[1] * 0.5, st.eye[2]]);
                eye = add3([me.p[0], me.p[1] + C.eye[1], me.p[2]], flat, C.eye[2]);
                fwd = norm([flat[0], flat[1] - C.down, flat[2]]);
            } else if (C.look) {                // 차에 매달려 차를 돌아보는 카메라
                st.eye = null;
                const P = e => add3(add3(add3(me.p, me.r, e[0]), me.u, e[1]), me.f, e[2]);
                eye = P(C.eye); fwd = norm(add3(P(C.look), eye, -1));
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

            const sec = st.t * R.step, sun = lightAt(R.theme, sec);
            const cam = cameraOf(me, now, dt, playing), view = viewOf(cam.eye, cam.fwd, cam.up);
            const fov = size.w < size.h ? cam.fov * 1.25 : cam.fov, th = Math.tan(fov / 2), asp = canvas.width / canvas.height;
            const VP = mul(perspective(fov, asp, 0.08, 4000), view.m);
            gl.viewport(0, 0, canvas.width, canvas.height);
            gl.clear(gl.DEPTH_BUFFER_BIT);
            gl.disable(gl.DEPTH_TEST); gl.disable(gl.BLEND);
            gl.useProgram(sky.p);
            gl.uniform3fv(sky.u.uF, cam.fwd); gl.uniform3fv(sky.u.uR, view.r.map(v => v * th * asp)); gl.uniform3fv(sky.u.uU, view.u.map(v => v * th));
            gl.uniform3fv(sky.u.uTop, sun.top); gl.uniform3fv(sky.u.uLow, sun.low); gl.uniform3fv(sky.u.uCloud, sun.cloud);
            gl.uniform3fv(sky.u.uSun, sun.dir); gl.uniform3fv(sky.u.uSunCol, sun.sun);
            gl.bindVertexArray(empty); gl.drawArrays(gl.TRIANGLES, 0, 3);

            gl.enable(gl.DEPTH_TEST);
            gl.useProgram(main.p);
            const U = main.u;
            gl.uniformMatrix4fv(U.uVP, false, VP); gl.uniform3fv(U.uEye, cam.eye); gl.uniform1f(U.uLap, R.T.L);
            gl.uniform3fv(U.uCamR, view.r); gl.uniform3fv(U.uCamU, view.u);
            gl.uniform3fv(U.uSun, sun.dir); gl.uniform3fv(U.uSunCol, sun.sun); gl.uniform3fv(U.uAmbUp, sun.up); gl.uniform3fv(U.uAmbDn, sun.down);
            gl.uniform3fv(U.uHaze, sun.haze); gl.uniform3fv(U.uSkyTop, sun.top); gl.uniform1f(U.uNight, sun.night); gl.uniform1f(U.uFog, sun.fog);
            gl.uniform1f(U.uTime, calm ? 0 : (now / 1000) % 3600); gl.uniform1f(U.uLanes, R.theme.lanes ? 1 : 0);
            gl.uniform3fv(U.uKerbA, R.theme.kerb[0]); gl.uniform3fv(U.uKerbB, R.theme.kerb[1]);
            const put = (m, M4) => { gl.uniformMatrix4fv(U.uM, false, M4); gl.bindVertexArray(m.vao); gl.drawElements(gl.TRIANGLES, m.count, gl.UNSIGNED_INT, 0); };
            gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D_ARRAY, lids.all); gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, lids.mine);
            gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_2D_ARRAY, skins.all); gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_2D, skins.mine);

            const seen = poses.filter(p => p === me || Math.hypot(p.p[0] - cam.eye[0], p.p[2] - cam.eye[2]) < 700);
            for (const p of seen) {
                const o = p.o, far = Math.hypot(p.p[0] - cam.eye[0], p.p[2] - cam.eye[2]), near = far < 220, fine = p === me || far < 60, n = Number(o.num), body = basis(p.r, p.u, p.f, p.p);
                if (p === me && lids.who !== o.num) paintMine(o);             // 탄 차가 바뀌면 그 차의 도색과 헬멧을 크게 다시 그린다
                gl.uniform1f(U.uSkinL, p === me ? -1 : o.layer); gl.uniform3fv(U.uMark, o.tcam);
                put(fine ? car : carFar, body);
                if (near) {
                    gl.uniform3fv(U.uMark, o.paint.a);                          // 장갑은 팀 색
                    put(gloves, body);
                    if (!(p === me && cam.C.hideHelmet)) {
                        gl.uniform1f(U.uLidL, p === me ? -1 : o.layer);
                        put(helmet, body);
                    }
                }
                gl.uniform3fv(U.uMark, TYRE[tyreAt(R, o.num, sec)] || NO_TYRE);
                st.spin[n] = ((st.spin[n] || 0) + p.v * dt / WHEEL_R * (playing ? 1 : 0)) % (Math.PI * 2);
                const c = Math.cos(st.spin[n]), s = Math.sin(st.spin[n]);
                const steer = clamp(Math.atan(p.curv * (FRONT - REAR)) * 1.6, -0.35, 0.35);
                for (const [x, z, w] of WHEELS) {
                    let r = p.r, f = p.f;
                    if (z > 0) { r = norm(add3(p.r, p.f, -steer)); f = norm(add3(p.f, p.r, steer)); }
                    const up = [0, 1, 2].map(k => p.u[k] * c + f[k] * s), fw = [0, 1, 2].map(k => f[k] * c - p.u[k] * s);
                    put(fine ? wheel : wheelFar, basis(r.map(v => v * w), up, fw, add3(add3(add3(p.p, p.r, x), p.u, WHEEL_R), p.f, z)));
                }
            }
            // 풍경은 차 다음에(차에 가려진 부분을 다시 칠하지 않게), 비치는 것(철망·그림자)은 섞어서
            gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
            put(st.world, IDENT);
            gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(-2, -2); gl.depthMask(false);
            for (const p of seen) put(shadow, basis(p.r, p.u, p.f, p.p));
            gl.disable(gl.POLYGON_OFFSET_FILL);
            if (st.fx && sun.night > 0.02) { gl.blendFunc(gl.ONE, gl.ONE); put(st.fx, IDENT); }      // 조명탑 불빛은 밝기를 더한다
            gl.depthMask(true); gl.disable(gl.BLEND);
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
                if (st.cam === 'face' && Math.hypot((sx - w / 2) / (h * 0.21 + 26), (sy - 13 - h / 2) / (h * 0.18 + 12)) < 1) continue;    // 헬멧 시점: 헬멧을 가리는 이름표는 뺀다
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
            // 왼쪽 아래: 순위·이름·간격·타이어
            const tyre = tyreAt(R, o.num, st.t * R.step);
            const pw = small ? Math.min(158, w - 132 - 32) : (tyre ? 246 : 214), ph = small ? 50 : 58, px = 12, py = h - ph - 12;
            ctx.fillStyle = 'rgba(12,12,15,.78)'; box(px, py, pw, ph, 6); ctx.fill();
            ctx.fillStyle = '#' + (d.color || '888888'); ctx.fillRect(px, py + 6, 4, ph - 12);
            text(String(row.pos || '-'), px + (small ? 24 : 30), py + ph / 2 + 9, small ? 22 : 27, '#fff', 'center', 800);
            const nx = px + (small ? 42 : 54);
            text(small ? (d.acronym || o.num) : opt.name(d), nx, py + ph / 2 - 4, small ? 14 : 15, '#fff');
            text(row.pos === 1 ? '선두' : `앞차 ${row.int || '-'}`, nx, py + ph / 2 + 14, 12, '#b5b5c0', 'left', 500);
            if (tyre) {                         // 지금 끼운 타이어: 색 고리 안에 컴파운드 글자
                const r = small ? 8.5 : 12, cx = px + pw - r - (small ? 7 : 12), cy = py + ph / 2;
                ctx.lineWidth = small ? 2.5 : 3.5; ctx.strokeStyle = css(TYRE[tyre]); ctx.beginPath(); ctx.arc(cx, cy, r, 0, 7); ctx.stroke();
                text(tyre, cx, cy + (small ? 3.5 : 4.5), small ? 10 : 13, '#fff', 'center', 800);
            }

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

    window.Onboard3D = { create, CAMERAS, _: { readReplay, carAt, lineAt, themeOf, lightAt, liveryOf, helmetOf, tyreAt, Lid, paintLid, helmetMesh, Skin, paintSkin, carMesh, wheelMesh, WHEELS, WHEEL_R } };
})();
