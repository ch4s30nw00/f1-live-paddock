# 배포 가이드 — Oracle Cloud 무료 VM + Docker + GitHub Actions

전체 흐름: **VM 만들기 → 방화벽 열기 → Docker 설치 → 앱 띄우기 → 도메인·HTTPS → 자동 배포 연결**

한 번 세팅하면 이후에는 `git push`만으로 자동 배포된다.

---

## 1. Oracle Cloud VM 만들기 (브라우저)

1. [oracle.com/cloud/free](https://www.oracle.com/cloud/free/) 가입 (본인 확인용 카드 필요, Always Free 범위는 과금 없음)
2. 콘솔 → Compute → Instances → **Create instance**
   - Image: **Ubuntu 24.04**
   - Shape: **Ampere (VM.Standard.A1.Flex)** — OCPU 1 / RAM 6GB면 충분 (Always Free 한도는 합계 2 OCPU / 12GB — [공식 문서](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)에서 최신 값을 확인)
   - SSH keys: **Generate a key pair for me** → 개인키 다운로드해서 보관 (예: `~/.ssh/oracle.key`)
3. 생성 후 인스턴스 상세 화면의 **Public IP** 를 메모
4. ⚠️ 서울 리전에서 A1이 "Out of capacity" 로 실패하면 → 몇 시간 뒤 재시도하거나 춘천 리전 사용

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
docker compose exec app python build_live_replay.py   # 폴백 리플레이 생성(1회)
```

`== 배포 완료: <커밋>` 이 나오고 브라우저에서 `http://<공인IP>` 로 사이트가 보이면 성공.
(이 시점엔 HTTP 전용이라 구글 로그인은 아직 안 됨 — 5번에서 해결)

```bash
docker compose ps                # app 이 (healthy) 로 보이면 정상
docker compose logs -f app       # 서버 로그 실시간 보기 (Ctrl+C로 종료)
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

회원이 정보 삭제를 요청하면 `manage_users.py delete <번호> --yes` 로 글·예측까지 함께 지운다(되돌릴 수 없다).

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
3. 새 버전이 2분 안에 정상으로 뜨지 않으면 **이전 커밋으로 자동으로 되돌리고** 실행을 실패(빨간 X)로 표시한다.

레포의 Actions 탭에서 진행 상황을 볼 수 있고, 같은 화면의 **Run workflow** 로 수동 재배포도 된다.
시크릿을 등록하기 전에는 실행이 초록색으로 끝나되 "배포 건너뜀" 알림이 붙는다.

---

## 운영 메모

- **데이터 위치**: DB(`f1_database.db`)·녹화(`recordings/`)·결과 캐시(`results_cache/`)·백업(`backups/`)·설정(`.env`)은 전부 `~/f1` 안에 있고 컨테이너에 볼륨으로 마운트되므로, 재배포·재부팅해도 유지된다.
- **상태 확인**: `docker compose ps` 의 `(healthy)`, 또는 `curl -s http://localhost/api/health` → `{"ok":true,"commit":"...","schema":6,...}` (`commit` 이 지금 떠 있는 버전)
- **수동 재배포**: VM에서 `cd ~/f1 && PREV=$(git rev-parse HEAD) && git pull --ff-only && bash scripts/deploy.sh $PREV`
- **전체 재시작**: `docker compose restart`
- **VM 재부팅 시**: `restart: unless-stopped` 덕에 컨테이너가 자동으로 다시 뜬다.
- **로그**: 컨테이너당 10MB × 3개까지만 남는다(디스크가 차지 않게).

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
