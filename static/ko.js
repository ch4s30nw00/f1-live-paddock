/* ============================================================================
   한국어 표기 사전

   외부 API(Jolpica · OpenF1)는 이름을 영문으로 준다. 서버 데이터와 DB 는 영문을
   그대로 두고(예측 게임이 드라이버 영문 이름을 키로 쓴다), 화면에 찍기 직전에만
   여기서 한국어로 바꾼다. 사전에 없는 이름은 영문 그대로 나오므로, 새 드라이버나
   새 그랑프리가 생겨도 화면이 깨지지 않고 이 파일에 한 줄 추가하면 된다.

   사용:  ko.driver('Max VERSTAPPEN')  → '막스 베르스타펜'
          ko.team('Red Bull Racing')   → '레드불'
          ko.gp('British Grand Prix')  → '영국 그랑프리'
          ko.label('United Kingdom · Race')  → '영국 · 레이스'
   ============================================================================ */
(function () {
    // 비교용 정규화: 소문자 + 악센트 제거 (Hülkenberg/HULKENBERG, Pérez/PEREZ 를 같게)
    const norm = s => String(s == null ? '' : s)
        .normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();

    // ---- 드라이버: 키는 '성'(정규화) -------------------------------------------
    // 출처마다 표기가 다르다 — Jolpica "Andrea Kimi Antonelli", OpenF1 "Kimi ANTONELLI",
    // "ZHOU Guanyu" / "Guanyu Zhou". 이름 전체로 맞추면 다 따로 적어야 해서,
    // 이름을 단어로 쪼개 뒤에서부터 '성'이 사전에 있는지 본다.
    const DRIVERS = {
        verstappen: '막스 베르스타펜', perez: '세르히오 페레스',
        leclerc: '샤를 르클레르', sainz: '카를로스 사인츠',
        hamilton: '루이스 해밀턴', russell: '조지 러셀',
        norris: '랜도 노리스', piastri: '오스카 피아스트리',
        alonso: '페르난도 알론소', stroll: '랜스 스트롤',
        gasly: '피에르 가슬리', ocon: '에스테반 오콘',
        albon: '알렉산더 알본', tsunoda: '츠노다 유키',
        hulkenberg: '니코 휠켄베르크', bottas: '발테리 보타스',
        antonelli: '키미 안토넬리', hadjar: '아이작 하자르',
        lawson: '리암 로슨', lindblad: '아비드 린드블라드',
        bearman: '올리버 베어먼', colapinto: '프랑코 콜라핀토',
        bortoleto: '가브리엘 보르톨레투', doohan: '잭 두한',
        ricciardo: '다니엘 리카도', magnussen: '케빈 마그누센',
        zhou: '저우관위', sargeant: '로건 사전트',
        vries: '닉 더프리스', vettel: '제바스티안 페텔',
        schumacher: '믹 슈마허', latifi: '니콜라스 라티피',
        hirakawa: '히라카와 료', camara: '하파엘 카마라',
        iwasa: '이와사 아유무', herta: '콜튼 허타',
        browning: '루크 브라우닝', aron: '폴 아론',
        drugovich: '펠리페 드루고비치',
    };

    function driver(name) {
        const parts = norm(name).split(/\s+/).filter(Boolean);
        for (let i = parts.length - 1; i >= 0; i--) {
            if (DRIVERS[parts[i]]) return DRIVERS[parts[i]];
        }
        return name || '';
    }

    // ---- 팀: 이름에 포함된 단어로 찾는다 ---------------------------------------
    // "Haas F1 Team" / "Haas", "Red Bull" / "Red Bull Racing" 처럼 출처마다 꼬리가 달라서다.
    // 순서가 중요하다: 'red bull' 이 'rb' 보다, 'racing bulls' 가 'rb' 보다 먼저.
    const TEAMS = [
        ['red bull', '레드불'], ['racing bulls', '레이싱 불스'],
        ['alphatauri', '알파타우리'], ['alfa romeo', '알파 로메오'], ['sauber', '자우버'],
        ['mercedes', '메르세데스'], ['ferrari', '페라리'], ['mclaren', '맥라렌'],
        ['williams', '윌리엄스'], ['aston', '애스턴 마틴'], ['alpine', '알핀'],
        ['haas', '하스'], ['audi', '아우디'], ['cadillac', '캐딜락'],
        ['rb', '레이싱 불스'],
    ];

    function team(name) {
        const s = norm(name);
        for (const [key, value] of TEAMS) if (s.includes(key)) return value;
        return name || '';
    }

    // ---- 정확히 일치하는 이름들 (키는 정규화해서 비교) --------------------------
    const table = obj => {
        const out = {};
        for (const k in obj) out[norm(k)] = obj[k];
        return out;
    };
    const lookup = t => name => t[norm(name)] || name || '';

    const GPS = table({
        'Bahrain Grand Prix': '바레인 그랑프리',
        'Saudi Arabian Grand Prix': '사우디아라비아 그랑프리',
        'Australian Grand Prix': '호주 그랑프리',
        'Japanese Grand Prix': '일본 그랑프리',
        'Chinese Grand Prix': '중국 그랑프리',
        'Miami Grand Prix': '마이애미 그랑프리',
        'Emilia Romagna Grand Prix': '에밀리아 로마냐 그랑프리',
        'Monaco Grand Prix': '모나코 그랑프리',
        'Canadian Grand Prix': '캐나다 그랑프리',
        'Spanish Grand Prix': '스페인 그랑프리',
        'Pre-Season Testing': '프리시즌 테스트',
        'Barcelona Grand Prix': '바르셀로나 그랑프리',
        'Austrian Grand Prix': '오스트리아 그랑프리',
        'British Grand Prix': '영국 그랑프리',
        'Hungarian Grand Prix': '헝가리 그랑프리',
        'Belgian Grand Prix': '벨기에 그랑프리',
        'Dutch Grand Prix': '네덜란드 그랑프리',
        'Italian Grand Prix': '이탈리아 그랑프리',
        'Azerbaijan Grand Prix': '아제르바이잔 그랑프리',
        'Singapore Grand Prix': '싱가포르 그랑프리',
        'United States Grand Prix': '미국 그랑프리',
        'Mexico City Grand Prix': '멕시코시티 그랑프리',
        'Mexican Grand Prix': '멕시코 그랑프리',
        'São Paulo Grand Prix': '상파울루 그랑프리',
        'Brazilian Grand Prix': '브라질 그랑프리',
        'Las Vegas Grand Prix': '라스베이거스 그랑프리',
        'Qatar Grand Prix': '카타르 그랑프리',
        'Abu Dhabi Grand Prix': '아부다비 그랑프리',
        'French Grand Prix': '프랑스 그랑프리',
        'Portuguese Grand Prix': '포르투갈 그랑프리',
        'Turkish Grand Prix': '튀르키예 그랑프리',
    });

    // 서킷: Jolpica 는 정식 명칭, OpenF1 은 짧은 지명을 준다 — 둘 다 넣는다.
    const CIRCUITS = table({
        'Albert Park Grand Prix Circuit': '앨버트 파크 서킷',
        'Autodromo Enzo e Dino Ferrari': '이몰라 서킷',
        'Autodromo Nazionale di Monza': '몬차 서킷',
        'Autódromo Hermanos Rodríguez': '에르마노스 로드리게스 서킷',
        'Autódromo José Carlos Pace': '인터라고스 서킷',
        'Bahrain International Circuit': '바레인 인터내셔널 서킷',
        'Baku City Circuit': '바쿠 시티 서킷',
        'Circuit Gilles Villeneuve': '질 빌뇌브 서킷',
        'Circuit Park Zandvoort': '잔드보르트 서킷',
        'Circuit Paul Ricard': '폴 리카르 서킷',
        'Circuit de Barcelona-Catalunya': '바르셀로나-카탈루냐 서킷',
        'Circuit de Monaco': '모나코 서킷',
        'Circuit de Spa-Francorchamps': '스파-프랑코르샹 서킷',
        'Circuit of the Americas': '서킷 오브 디 아메리카스',
        'Hungaroring': '헝가로링',
        'Jeddah Corniche Circuit': '제다 코니시 서킷',
        'Las Vegas Strip Street Circuit': '라스베이거스 스트립 서킷',
        'Losail International Circuit': '루사일 인터내셔널 서킷',
        'Lusail International Circuit': '루사일 인터내셔널 서킷',
        'Madring': '마드링',
        'Marina Bay Street Circuit': '마리나 베이 서킷',
        'Miami International Autodrome': '마이애미 인터내셔널 오토드롬',
        'Red Bull Ring': '레드불 링',
        'Sepang International Circuit': '세팡 인터내셔널 서킷',
        'Shanghai International Circuit': '상하이 인터내셔널 서킷',
        'Silverstone Circuit': '실버스톤 서킷',
        'Suzuka Circuit': '스즈카 서킷',
        'Yas Marina Circuit': '야스 마리나 서킷',
        'Algarve International Circuit': '알가르브 서킷',
        // OpenF1 짧은 지명
        'Austin': '오스틴', 'Baku': '바쿠', 'Catalunya': '카탈루냐', 'Imola': '이몰라',
        'Interlagos': '인터라고스', 'Istanbul': '이스탄불', 'Jeddah': '제다',
        'Kuala Lumpur': '쿠알라룸푸르', 'Las Vegas': '라스베이거스', 'Lusail': '루사일',
        'Melbourne': '멜버른', 'Mexico City': '멕시코시티', 'Miami': '마이애미',
        'Monte Carlo': '몬테카를로', 'Montreal': '몬트리올', 'Monza': '몬차',
        'Sakhir': '사키르', 'Shanghai': '상하이', 'Silverstone': '실버스톤',
        'Singapore': '싱가포르', 'Spa-Francorchamps': '스파-프랑코르샹',
        'Spielberg': '슈필베르크', 'Suzuka': '스즈카', 'Zandvoort': '잔드보르트',
    });

    const COUNTRIES = table({
        'Australia': '호주', 'Austria': '오스트리아', 'Azerbaijan': '아제르바이잔',
        'Bahrain': '바레인', 'Belgium': '벨기에', 'Brazil': '브라질', 'Canada': '캐나다',
        'China': '중국', 'France': '프랑스', 'Hungary': '헝가리', 'Italy': '이탈리아',
        'Japan': '일본', 'Malaysia': '말레이시아', 'Mexico': '멕시코', 'Monaco': '모나코',
        'Netherlands': '네덜란드', 'Portugal': '포르투갈', 'Qatar': '카타르',
        'Saudi Arabia': '사우디아라비아', 'Singapore': '싱가포르', 'Spain': '스페인',
        'Turkey': '튀르키예',
        'UAE': '아랍에미리트', 'United Arab Emirates': '아랍에미리트',
        'UK': '영국', 'United Kingdom': '영국',
        'USA': '미국', 'United States': '미국',
    });

    const SESSIONS = table({
        'Practice 1': '프랙티스 1', 'Practice 2': '프랙티스 2', 'Practice 3': '프랙티스 3',
        'Qualifying': '퀄리파잉', 'Sprint Qualifying': '스프린트 퀄리파잉',
        'Sprint Shootout': '스프린트 슛아웃', 'Sprint': '스프린트', 'Race': '레이스',
        'Day 1': '테스트 1일차', 'Day 2': '테스트 2일차',
        'Day 3': '테스트 3일차', 'Day 4': '테스트 4일차',
    });

    // 드라이버 국적 — Jolpica 는 나라 이름이 아니라 형용사("Italian")로 준다
    const NATIONALITIES = table({
        'American': '미국', 'Argentine': '아르헨티나', 'Argentinian': '아르헨티나',
        'Australian': '호주', 'Austrian': '오스트리아', 'Belgian': '벨기에',
        'Brazilian': '브라질', 'British': '영국', 'Canadian': '캐나다', 'Chinese': '중국',
        'Colombian': '콜롬비아', 'Czech': '체코', 'Danish': '덴마크', 'Dutch': '네덜란드',
        'Estonian': '에스토니아', 'Finnish': '핀란드', 'French': '프랑스', 'German': '독일',
        'Hungarian': '헝가리', 'Indian': '인도', 'Indonesian': '인도네시아', 'Irish': '아일랜드',
        'Italian': '이탈리아', 'Japanese': '일본', 'Malaysian': '말레이시아', 'Mexican': '멕시코',
        'Monegasque': '모나코', 'New Zealander': '뉴질랜드', 'Polish': '폴란드',
        'Portuguese': '포르투갈', 'Russian': '러시아', 'South African': '남아프리카공화국',
        'Spanish': '스페인', 'Swedish': '스웨덴', 'Swiss': '스위스', 'Thai': '태국',
        'Venezuelan': '베네수엘라',
    });

    const gp = lookup(GPS), circuit = lookup(CIRCUITS);
    const country = lookup(COUNTRIES), session = lookup(SESSIONS);
    const nationality = lookup(NATIONALITIES);

    // "United Kingdom · Race", "British Grand Prix · Race (다시보기)" 같은 묶음 제목.
    // ' · ' 로 나눠 조각마다 국가 → 그랑프리 → 세션 순으로 찾고, 괄호 꼬리는 그대로 둔다.
    function label(text) {
        const m = String(text == null ? '' : text).match(/^(.*?)(\s*\([^()]*\))?$/);
        const body = m ? m[1] : String(text || ''), tail = (m && m[2]) || '';
        return body.split(' · ').map(part => {
            const key = norm(part);
            return COUNTRIES[key] || GPS[key] || SESSIONS[key] || part;
        }).join(' · ') + tail;
    }

    window.ko = { driver, team, gp, circuit, country, session, label, nationality };
})();
