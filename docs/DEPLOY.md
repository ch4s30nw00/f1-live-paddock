# 배포 가이드 — Oracle Cloud 무료 VM + Docker + GitHub Actions

전체 흐름: **VM 만들기 → 방화벽 열기 → Docker 설치 → 앱 띄우기 → 도메인·HTTPS → 자동 배포 연결**

한 번 세팅하면 이후에는 `git push`만으로 자동 배포된다.

---

## 1. Oracle Cloud VM 만들기 (브라우저)

1. [oracle.com/cloud/free](https://www.oracle.com/cloud/free/) 가입 (본인 확인용 카드 필요, Always Free 범위는 과금 없음)
   - ⚠️ 가입할 때 고르는 **홈 리전은 서울(South Korea Central)** 로 한다. 무료 VM은 홈 리전에서만 만들 수 있고, 홈 리전은 가입한 뒤에 바꿀 수 없다.
     [공식 문서](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)는 춘천(South Korea North)에서는 A1 인스턴스를 만들 수 없다고 적고 있다.
2. 콘솔 → Compute → Instances → **Create instance**
   - Image: **Ubuntu 24.04**
   - Shape: **Ampere (VM.Standard.A1.Flex)** — **OCPU 1 / RAM 2GB**. 넉넉하게 잡지 않는 이유는 아래 [쓰지 않는 무료 VM 회수](#쓰지-않는-무료-vm-회수).
     (Always Free 한도는 합계 2 OCPU / 12GB — [공식 문서](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)에서 최신 값을 확인)
   - SSH keys: **Generate a key pair for me** → 개인키 다운로드해서 보관 (예: `~/.ssh/oracle.key`)
3. 생성 후 인스턴스 상세 화면의 **Public IP** 를 메모
4. ⚠️ A1이 "Out of capacity" 로 실패하면 홈 리전에 무료 자리가 잠시 없는 것이다 → 몇 시간 뒤에 다시 시도한다 (다른 리전에서는 무료로 만들 수 없다)

접속 확인 (내 PC 터미널 — 리눅스·macOS 터미널, 윈도우 PowerShell 모두 같은 명령):

```bash
chmod 600 ~/.ssh/oracle.key          # 리눅스·macOS: 남이 읽을 수 있는 키는 ssh 가 거부한다
ssh -i ~/.ssh/oracle.key ubuntu@<공인IP>
```

## 2. 방화벽 열기 (두 겹 다 열어야 함)

**① 오라클 콘솔**: 인스턴스 상세 → Virtual cloud network 클릭 → Security Lists → Default Security List → **Add Ingress Rules**:

| Source CIDR | Protocol | Dest. Port |
|---|---|---|
| 0.0.0.0/0 | TCP | 80 |
| 0.0.0.0/0 | TCP | 443 |

**② VM 내부** (SSH 접속 후):

```bash
sudo iptables -I INPUT 5 -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 5 -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```

## 3. Docker 설치 (VM에서)

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu
exit   # 그룹 적용을 위해 재접속
```

재접속 후 `docker ps` 가 에러 없이 나오면 성공.

## 4. 앱 받아서 띄우기 (VM에서)

레포가 비공개라면 VM이 코드를 받을 수 있게 **읽기 전용 배포 키**를 먼저 등록한다
(공개 레포면 이 단계를 건너뛰고 `https://github.com/...` 주소로 clone 하면 된다).

```bash
ssh-keygen -t ed25519 -f ~/.ssh/github_deploy -N "" -C "f1-vm"
cat ~/.ssh/github_deploy.pub        # 이 한 줄을 복사
printf 'Host github.com\n  IdentityFile ~/.ssh/github_deploy\n  IdentitiesOnly yes\n' >> ~/.ssh/config
```

GitHub 레포 → Settings → **Deploy keys** → Add deploy key → 복사한 줄 붙여넣기 (**Allow write access 는 끄기**).

```bash
git clone git@github.com:<깃허브아이디>/<레포이름>.git ~/f1
cd ~/f1
cp .env.example .env             # 설정 파일. 지금은 비워 둔 채로 둔다 (5번에서 채움)
bash scripts/deploy.sh           # 빌드 → 시작 → 정상 확인까지 (첫 빌드는 몇 분 걸림)
```

VM 사용자의 번호(`id -u`)가 1000 이 아니면 스크립트가 `.env` 에 `APP_UID`·`APP_GID` 를 적어 맞춘다. 컨테이너가 이 폴더의 주인과
같은 번호로 돌아야 DB 를 쓸 수 있기 때문이다.

`== 배포 완료: <커밋>` 이 나오고 브라우저에서 `http://<공인IP>` 로 사이트가 보이면 성공.
(이 시점엔 HTTP 전용이라 구글 로그인은 아직 안 됨 — 5번에서 해결)

```bash
docker compose ps                # app 이 (healthy) 로 보이면 정상
docker compose logs -f app       # 서버 로그 실시간 보기 (Ctrl+C로 종료)
```

**다시보기 데이터 넣기.** 타이밍 보드의 다시보기와 3D 온보드는 `recordings/` 의 녹화 파일로 돈다. 이 폴더는 git 에 없어서
새 서버에서는 비어 있고, 경기 선택 상자에 "다시보기 준비 중 (녹화 없음)" 만 뜬다. 시즌 중에는 레이스가 끝날 때마다 서버가
스스로 만들지만, 처음 한 번은 직접 채운다:

```bash
docker compose exec app python build_recordings.py   # 최근 3개 레이스를 OpenF1 에서 받는다 (10분쯤, 메모리 약 0.3GB)
```

끝난 뒤 브라우저를 새로고침하면 경기 선택 상자에 세 경기가 뜬다 (서버를 다시 띄우지 않아도 된다).

내 PC에서 만들어 둔 녹화(약 56MB)를 그대로 올려도 된다:

```bash
# 내 PC의 저장소 폴더에서 — -p 는 파일 시각을 지킨다 (목록은 파일 시각이 최신인 순서로 나온다)
# ("Permission denied" 가 나면 폴더 주인이 다른 것이다 → VM 에서 한 번 `sudo chown -R ubuntu: ~/f1/recordings`)
scp -p -i ~/.ssh/oracle.key recordings/* "ubuntu@<공인IP>:~/f1/recordings/"
```

## 5. 도메인 + HTTPS

1. 도메인 확보: 유료 도메인(추천) 또는 무료 [DuckDNS](https://www.duckdns.org)
2. DNS **A 레코드**를 VM 공인 IP로 연결
3. VM에서 `~/f1/.env` 에 도메인을 적고 다시 띄운다:

```bash
cd ~/f1
nano .env                        # SITE_DOMAIN=예시.duckdns.org
docker compose up -d
```

DNS가 퍼진 상태면 Caddy가 HTTPS 인증서를 자동 발급한다. `https://도메인` 접속 확인.

카카오톡 같은 곳에 링크를 보낼 때 뜨는 미리보기 그림도 이 도메인으로 주소가 잡힌다. 도메인을 연결하기 전에 링크를 보낸 적이 있으면
메신저가 옛 미리보기를 한동안 기억할 수 있다.

HTTPS 로 한 번 접속한 브라우저는 그 뒤 1년 동안 이 도메인을 HTTPS 로만 연다(서버가 HSTS 를 붙인다).
그러니 도메인에 HTTPS 를 붙인 뒤에는 같은 도메인을 HTTP 전용으로 되돌리지 않는다.

**구글 로그인 연결** (커뮤니티 탭 쓰려면):

1. [구글 클라우드 콘솔](https://console.cloud.google.com/apis/credentials) → OAuth 클라이언트 → 승인된 리디렉션 URI에 `https://<도메인>/auth/google/callback` 추가
2. VM의 `~/f1/.env` 에 클라이언트 ID·비밀키를 적고 앱을 다시 띄운다:

```bash
cd ~/f1
nano .env                        # GOOGLE_CLIENT_ID=...  GOOGLE_CLIENT_SECRET=...
docker compose up -d
```

로그인 후 돌아올 주소는 `SITE_DOMAIN` 에서 자동으로 `https://<도메인>` 으로 잡힌다
(`oauth_config.json` 의 `base_url` 을 따로 고칠 필요가 없다). `.env` 는 git 에 올라가지 않는다.

**공개 전에 할 일** (게시판을 열려면):

1. `~/f1/.env` 의 `CONTACT_EMAIL` 에 문의 주소를 적고 `docker compose up -d`. 개인정보 안내 화면(`#privacy`)에 공개된다.
2. 사이트에서 구글로 한 번 로그인한 뒤, VM에서 자기 계정을 관리자로 지정한다. 관리자는 다른 사람의 글을 지울 수 있다:

```bash
cd ~/f1
docker compose exec app python manage_users.py list       # 회원 번호 확인
docker compose exec app python manage_users.py admin 1    # 1번 회원을 관리자로
```

회원은 커뮤니티 화면의 **회원 탈퇴**로 자기 정보를 직접 지운다. 로그인할 수 없는 사람이 삭제를 요청하면
`manage_users.py delete <번호> --yes` 로 지운다. 둘 다 글·댓글·예측까지 함께 지우고 되돌릴 수 없다.

## 6. GitHub Actions 자동 배포 연결

GitHub 레포 → Settings → Secrets and variables → Actions → **New repository secret** 3개:

| 이름 | 값 |
|---|---|
| `VM_HOST` | VM 공인 IP |
| `VM_USER` | `ubuntu` |
| `VM_SSH_KEY` | SSH **개인키 파일 내용 전체** (`-----BEGIN`부터 `-----END`까지) |

이후 `main`에 push하면:

1. **CI**(테스트)가 먼저 돈다. 실패하면 배포하지 않는다.
2. 통과하면 [deploy.yml](../.github/workflows/deploy.yml)이 VM에 접속해 그 커밋까지 코드를 받고 [scripts/deploy.sh](../scripts/deploy.sh)를 실행한다:
   **DB 백업 → 이미지 빌드·재시작 → `/api/health` 가 새 커밋을 답하는지 확인**.
   `Caddyfile` 이 바뀐 커밋이면 새 설정이 읽히는지 먼저 검사하고 Caddy 도 새로 띄운다(1~2초 끊긴다). 읽히지 않으면 아무것도 건드리지 않고 실패로 끝낸다.
3. 새 버전이 2분 안에 정상으로 뜨지 않으면 **이전 커밋으로 자동으로 되돌리고** 실행을 실패(빨간 X)로 표시한다.

레포의 Actions 탭에서 진행 상황을 볼 수 있고, 같은 화면의 **Run workflow** 로 수동 재배포도 된다.
시크릿을 등록하기 전에는 실행이 초록색으로 끝나되 "배포 건너뜀" 알림이 붙는다.

---

## 운영 메모

- **데이터 위치**: DB(`f1_database.db`)·녹화(`recordings/`)·결과 캐시(`results_cache/`)·백업(`backups/`)·설정(`.env`)은 전부 `~/f1` 안에 있고 컨테이너에 볼륨으로 마운트되므로, 재배포·재부팅해도 유지된다.
- **상태 확인**: `docker compose ps` 의 `(healthy)`, 또는 `curl -s http://localhost/api/health` → `{"ok":true,"commit":"...","schema":8,"standings":{...},"runtime":{"uptime_sec":...,"live_mode":"replay","ws_clients":0,...}}` (`commit` 이 지금 떠 있는 버전, `runtime` 에서 가동 시간·동기화 시각·웹소켓 접속자 수 확인)
- **처음 띄운 직후**: 시즌 결산·시나리오처럼 무거운 화면의 자료를 서버가 뒤에서 미리 받는다(빈 서버에서 올해 것은 1~2분, 지난 시즌까지 모두 6분쯤). 다 받으면 로그에 `미리 받음: ...` 이 남고, 그 전에 연 화면만 몇 초 기다린다.
- **로그 형식**: `.env` 에 `LOG_FORMAT=json` 을 넣으면 Docker 로그가 1줄 JSON 으로 출력된다(`LOG_LEVEL=DEBUG` 로 상세화 가능).
- **가동 감시**: 바깥의 가동 감시 서비스를 붙일 때는 `https://<도메인>/api/health` 를 보게 한다. 첫 화면(`/`)과 이 주소는 HEAD 요청에도 200 으로 답한다.
- **수동 재배포**: VM에서 `cd ~/f1 && PREV=$(git rev-parse HEAD) && git pull --ff-only && bash scripts/deploy.sh $PREV`
- **전체 재시작**: `docker compose restart`
- **VM 재부팅 시**: `restart: unless-stopped` 덕에 컨테이너가 자동으로 다시 뜬다.
- **로그**: 컨테이너당 10MB × 3개까지만 남는다(디스크가 차지 않게).
- **브라우저 캐시**: 화면(`index.html`)과 스크립트는 브라우저가 쓸 때마다 바뀌었는지 묻는다 → 배포한 뒤 방문자가 강제 새로고침을 하지 않아도 새 버전이 뜬다.
  사진·로고(`static/images/`)는 하루 동안 그대로 쓰므로, 같은 파일 이름으로 바꿔 넣으면 길게는 하루 뒤에 보인다.
- **패키지 버전**: 파이썬 패키지는 `constraints.txt` 에 적힌 버전 그대로 설치된다(시험한 버전 = 서버에 깔리는 버전). 올리는 방법은 `requirements.txt` 머리말에 있다.

### 쓰지 않는 무료 VM 회수

[공식 문서](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)에 따르면 쓰지 않는 무료 VM은 오라클이 회수할 수 있다. 7일 동안 아래 **세 가지가 모두** 해당하면 '쓰지 않는 것'으로 본다:

- CPU 사용률(95번째 백분위)이 20% 미만
- 네트워크 사용률이 20% 미만
- 메모리 사용률이 20% 미만 (A1 만 해당)

이 사이트는 방문자가 적으면 CPU 와 네트워크를 거의 쓰지 않으므로, 남는 기준은 메모리다. 평소에 쓰는 메모리는
앱 약 0.2GB(녹화 하나를 올려 둔 상태) + Caddy 약 0.02GB 에 운영체제와 Docker 몫이 더해진다. RAM 을 6GB 로 잡으면 20%(1.2GB)에
한참 못 미치고, **2GB 로 잡으면 20%(0.4GB)를 넘는다** — 1번에서 2GB 를 고르는 이유다. 가장 무거운 작업인 다시보기 생성도
0.3GB 쯤이라 2GB 로 모자라지 않는다.

- 메모리 사용률은 콘솔의 인스턴스 상세 화면 → Resources 아래 **Metrics** 의 *Memory Utilization* 그래프에서 본다. 띄우고 하루쯤 뒤에 20% 를 넘는지 확인한다. VM 안에서는 `free -m`.
- A1 은 만든 뒤에도 OCPU·메모리를 바꿀 수 있다 (인스턴스 상세 → More actions → Edit → Edit shape. 켜져 있는 VM은 이때 한 번 다시 시작되고 주소는 그대로다).
  모자라면 늘리고, 20% 에 못 미치면 줄인다.
- 문서는 회수된 VM이 어떻게 되는지까지는 적지 않는다. 회원·게시글이 든 DB 사본을 VM 밖에 두는 일(아래 [DB 백업](#db-백업))을 거르지 않는다.

### DB 백업

회원·게시글·예측은 `f1_database.db` 한 파일에만 있다. 배포할 때마다 `backups/` 에 사본이 하나 생기지만(최근 5개),
배포가 없는 날을 위해 **매일 백업**을 걸어 둔다 (VM에서 한 번):

```bash
( crontab -l 2>/dev/null; echo '0 19 * * * cd ~/f1 && docker compose exec -T app python backup_db.py >> backups/backup.log 2>&1' ) | crontab -
```

매일 UTC 19시(한국 새벽 4시)에 `backups/f1_<날짜>_daily.db.gz` 가 생기고 최근 14개만 남는다.
서버를 멈추지 않고 뜨며, 사본의 무결성을 검사한 뒤에 옛 파일을 지운다.

> 백업이 같은 VM 디스크에 있으면 VM을 잃을 때 함께 사라진다. 가끔 내 PC로 내려받아 둔다:
> `scp -i ~/.ssh/oracle.key "ubuntu@<공인IP>:~/f1/backups/*_daily.db.gz" .`

**복원** (VM에서):

```bash
cd ~/f1
docker compose stop app
cp f1_database.db f1_database.db.broken                       # 혹시 모르니 지금 것도 남겨 둔다
rm -f f1_database.db-wal f1_database.db-shm
gunzip -c backups/f1_<날짜>_daily.db.gz > f1_database.db
docker compose start app
```

백업을 뜬 뒤에 탈퇴한 회원은 복원하면 되살아난다. `start` 하기 전에 로그에서 번호를 찾아 다시 지운다
(컨테이너를 새로 만들면 그 전 로그는 없어진다):

```bash
docker compose logs app | grep 탈퇴                                        # 예: 회원 3번 탈퇴
docker compose run --rm app python manage_users.py delete 3 --yes
```
