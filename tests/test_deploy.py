"""배포에 쓰는 것들: 상태 확인 API, DB 백업, 설정 파일 사이의 약속."""
import gzip
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

import pytest

import backup_db
import db
from conftest import REPO_ROOT


# --- /api/health -------------------------------------------------------------
def test_상태_확인은_DB를_보고_ok를_준다(app_client):
    import migrations
    client, _ = app_client
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["schema"] == migrations.latest_version()
    assert set(body) == {"ok", "commit", "schema", "standings", "runtime"}
    rt = body["runtime"]
    assert set(rt) == {
        "uptime_sec", "live_mode", "ws_clients", "engine_restarts",
        "standings_synced_at", "schedule_refreshed_at", "schedule_sessions",
    }
    assert isinstance(rt["uptime_sec"], int) and rt["uptime_sec"] >= 0
    assert rt["live_mode"] in ("live", "replay")
    assert isinstance(rt["ws_clients"], int) and isinstance(rt["engine_restarts"], int)


def test_DB를_못_열면_503(app_client, monkeypatch):
    client, server = app_client

    def boom():
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(server, "get_conn", boom)
    r = client.get("/api/health")
    assert (r.status_code, r.json()) == (503, {"ok": False, "error": "db"})


# --- 응답 머리말: 캐시 · 보안 · HEAD -------------------------------------------
@pytest.fixture
def site_files():
    """작업 폴더에 화면·스크립트·사진을 하나씩 둔다 (테스트는 저장소가 아니라 빈 임시 폴더에서 돈다)."""
    files = {"index.html": "<!DOCTYPE html><title>t</title>",
             os.path.join("static", "app.js"): "var a = 1;",
             os.path.join("static", "images", "x.webp"): "RIFF"}
    os.makedirs(os.path.join("static", "images"), exist_ok=True)
    for name, body in files.items():
        with open(name, "w", encoding="utf-8") as f:
            f.write(body)
    yield
    for name in files:
        os.remove(name)
    os.rmdir(os.path.join("static", "images"))


def test_화면과_스크립트는_쓸_때마다_바뀌었는지_묻게_한다(app_client, site_files):
    """캐시 지시가 없으면 브라우저가 옛 것을 한동안 묻지도 않고 쓴다 → 배포 직후 옛 화면과 새 스크립트가 섞인다."""
    client, _ = app_client
    for path in ("/", "/static/app.js"):
        first = client.get(path)
        assert first.status_code == 200 and first.headers["cache-control"] == "no-cache", path
        again = client.get(path, headers={"If-None-Match": first.headers["etag"]})
        assert (again.status_code, again.content) == (304, b""), path      # 안 바뀌었으면 본문을 다시 보내지 않는다
        assert again.headers["cache-control"] == "no-cache", path


def test_도메인이_있으면_공유_미리보기에_전체_주소를_적는다(app_client, monkeypatch):
    """링크를 받은 메신저는 밖에서 읽는다 — '/static/…' 만으로는 그림을 찾지 못하는 곳이 있다."""
    client, _ = app_client
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.delenv("SITE_DOMAIN", raising=False)
    plain = client.get("/")
    assert 'og:image" content="/static/images/og-preview.jpg"' in plain.text and "og:url" not in plain.text

    monkeypatch.setenv("SITE_DOMAIN", "f1.example.com")
    page = client.get("/")
    image = "https://f1.example.com/static/images/og-preview.jpg"
    assert f'<meta property="og:image" content="{image}">' in page.text
    assert f'<meta name="twitter:image" content="{image}">' in page.text
    assert '<meta property="og:url" content="https://f1.example.com/">' in page.text
    assert page.headers["content-type"] == "text/html; charset=utf-8"

    # 나머지는 파일 그대로이고, 바뀌지 않았으면 본문을 다시 보내지 않는 것도 같다
    assert page.text.count("\n") == plain.text.count("\n") + 1
    assert page.headers["cache-control"] == "no-cache" and page.headers["etag"] != plain.headers["etag"]
    again = client.get("/", headers={"If-None-Match": page.headers["etag"]})
    assert (again.status_code, again.content) == (304, b"")
    assert client.head("/").status_code == 200


def test_사진은_하루_동안_기억하게_한다(app_client, site_files):
    client, _ = app_client
    assert client.get("/static/images/x.webp").headers["cache-control"] == "public, max-age=86400"
    missing = client.get("/static/images/none.webp")                       # 아직 없는 사진을 '없다'고 기억시키지 않는다
    assert missing.status_code == 404 and "cache-control" not in missing.headers
    assert "cache-control" not in client.get("/api/health").headers        # API 응답은 건드리지 않는다


def test_모든_응답에_보안_머리말이_붙는다(app_client, site_files):
    client, _ = app_client
    for path in ("/", "/static/app.js", "/api/health", "/api/posts", "/no-such-page"):
        h = client.get(path).headers
        assert h["x-content-type-options"] == "nosniff", path
        assert h["x-frame-options"] == "DENY", path                        # 다른 사이트의 틀 안에 못 넣게
        assert h["referrer-policy"] == "strict-origin-when-cross-origin", path
        assert "default-src 'self'" in h["content-security-policy"], path
        assert "script-src 'self';" in h["content-security-policy"], path
        assert "style-src-elem 'self'" in h["content-security-policy"], path
        assert "frame-ancestors 'none'" in h["content-security-policy"], path
        assert "camera=()" in h["permissions-policy"], path
        assert "strict-transport-security" not in h, path                  # http 로 온 요청에는 붙이지 않는다


def test_교차_출처_쓰기_요청은_CSRF로_차단한다(app_client):
    from conftest import make_user
    client, server = app_client
    _, sid = make_user(server, "유저")
    client.cookies.set("session_id", sid)

    # 다른 출처 Origin / null Origin / 다른 출처 Referer / cross-site Sec-Fetch-Site 차단
    for hdrs in (
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Referer": "https://evil.example/form"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        r = client.post("/api/posts", json={"content": "공격"}, headers=hdrs)
        assert (r.status_code, r.json()) == (403, {"error": "csrf"}), hdrs
        assert r.headers["x-content-type-options"] == "nosniff"            # 차단 응답에도 보안 머리말 유지

    # 같은 출처는 통과
    ok = client.post("/api/posts", json={"content": "정상"},
                     headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"})
    assert ok.status_code == 200

    # 읽기(GET)는 교차 출처 Referer 가 있어도 막지 않는다(외부 링크 유입)
    assert client.get("/api/posts", headers={"Referer": "https://google.com/"}).status_code == 200


def test_HTTPS로_온_요청에는_HSTS를_붙인다(app_client):
    """도메인을 연결해 Caddy 가 HTTPS 로 받으면 앱에는 scheme=https 로 넘어온다(--proxy-headers)."""
    from fastapi.testclient import TestClient
    _, server = app_client
    secure = TestClient(server.app, base_url="https://testserver")
    assert secure.get("/api/health").headers["strict-transport-security"] == "max-age=31536000"


def test_HEAD_요청에도_답한다(app_client, site_files):
    """가동 감시 서비스와 링크 미리보기는 HEAD 로 묻는 일이 많다 — 405 면 죽은 사이트로 본다."""
    client, _ = app_client
    for path in ("/", "/api/health", "/robots.txt"):
        r = client.head(path)
        assert r.status_code == 200, path
        assert r.headers["x-content-type-options"] == "nosniff", path


def test_robots와_favicon_응답(app_client):
    client, _ = app_client
    r = client.get("/robots.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert "Disallow: /api/" in r.text and "Disallow: /auth/" in r.text
    fav = client.get("/favicon.ico", follow_redirects=False)
    assert fav.status_code == 301 and fav.headers["location"] == "/static/images/icon.svg"


def test_실행_중인_커밋은_git_파일에서_읽는다(tmp_path, monkeypatch):
    import server
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    monkeypatch.setattr(server.os.path, "abspath", lambda p: str(tmp_path / "server.py"))

    assert server._git_commit() is None                                  # .git 이 비어 있다
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text("0123456789abcdef\n")
    assert server._git_commit() == "0123456"

    (git / "refs" / "heads" / "main").unlink()                           # 묶인 참조에만 있는 경우
    (git / "packed-refs").write_text("# pack-refs\nfedcba9876543210 refs/heads/main\n")
    assert server._git_commit() == "fedcba9"

    (git / "HEAD").write_text("abcdef0123456789\n")                      # detached HEAD
    assert server._git_commit() == "abcdef0"


# --- DB 백업 -----------------------------------------------------------------
def _make_db(path, rows=3):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")            # 실제 DB와 같은 모드
    conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, content TEXT)")
    conn.executemany("INSERT INTO posts (content) VALUES (?)", [(f"글 {i}",) for i in range(rows)])
    conn.commit()
    return conn


def _read_backup(path, tmp_path):
    out = tmp_path / "restored.db"
    out.write_bytes(gzip.open(path, "rb").read())
    conn = sqlite3.connect(out)
    try:
        return [r[0] for r in conn.execute("SELECT content FROM posts ORDER BY id")]
    finally:
        conn.close()


def _at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def test_백업은_열려_있는_DB의_일관된_사본을_만든다(tmp_path):
    src = tmp_path / "f1.db"
    live = _make_db(src)                                  # 서버가 쥐고 있는 것처럼 열어 둔 채로
    live.execute("INSERT INTO posts (content) VALUES ('아직 WAL 에만 있는 글')")
    live.commit()

    path = backup_db.backup(str(src), str(tmp_path / "backups"), now=_at("2026-12-19T04:00:00"))
    live.close()
    assert path.endswith("f1_20261219_040000_daily.db.gz")
    assert _read_backup(path, tmp_path) == ["글 0", "글 1", "글 2", "아직 WAL 에만 있는 글"]
    assert not list((tmp_path / "backups").glob("*.tmp"))  # 임시 파일을 남기지 않는다


def test_백업할_DB가_없으면_아무것도_하지_않는다(tmp_path):
    assert backup_db.backup(str(tmp_path / "없음.db"), str(tmp_path / "backups")) is None
    assert not (tmp_path / "backups").exists()


def test_옛_백업은_태그별로_정리한다(tmp_path):
    src = tmp_path / "f1.db"
    _make_db(src).close()
    out = tmp_path / "backups"
    for day in range(1, 6):
        backup_db.backup(str(src), str(out), tag="daily", keep=3, now=_at(f"2026-12-{day:02d}T04:00:00"))
    backup_db.backup(str(src), str(out), tag="predeploy", keep=3, now=_at("2026-12-01T09:00:00"))

    names = sorted(p.name for p in out.iterdir())
    assert names == ["f1_20261201_090000_predeploy.db.gz",          # 다른 태그는 건드리지 않는다
                     "f1_20261203_040000_daily.db.gz", "f1_20261204_040000_daily.db.gz",
                     "f1_20261205_040000_daily.db.gz"]


def test_깨진_사본은_남기지_않고_옛_백업도_지우지_않는다(tmp_path, monkeypatch):
    src = tmp_path / "f1.db"
    _make_db(src).close()
    out = tmp_path / "backups"
    backup_db.backup(str(src), str(out), keep=1, now=_at("2026-12-01T04:00:00"))

    monkeypatch.setattr(backup_db, "_integrity", lambda conn: "row 3 missing from index")
    with pytest.raises(RuntimeError, match="무결성"):
        backup_db.backup(str(src), str(out), keep=1, now=_at("2026-12-02T04:00:00"))
    # 못 쓰는 사본이 멀쩡한 옛 백업을 밀어내지 않는다
    assert [p.name for p in out.iterdir()] == ["f1_20261201_040000_daily.db.gz"]


def test_백업_스크립트_실행(monkeypatch, tmp_path, capsys):
    src = tmp_path / "f1.db"
    _make_db(src).close()
    monkeypatch.setattr(backup_db, "DB_PATH", str(src))
    assert backup_db.main(["--dir", str(tmp_path / "b"), "--tag", "predeploy"]) == 0
    assert "백업 완료" in capsys.readouterr().out
    assert len(list((tmp_path / "b").glob("f1_*_predeploy.db.gz"))) == 1

    monkeypatch.setattr(backup_db, "DB_PATH", str(tmp_path / "없음.db"))   # DB가 없어도 실패로 치지 않는다
    assert backup_db.main(["--dir", str(tmp_path / "b")]) == 0
    assert "백업할 DB가 없습니다" in capsys.readouterr().out


def test_백업_스크립트는_서버와_같은_DB_경로_규칙을_쓴다():
    """환경변수 F1_DB_PATH, 없으면 저장소의 f1_database.db — db.py 와 어긋나면 엉뚱한 파일을 백업한다."""
    assert backup_db.DB_PATH == db.DB_PATH


# --- 로그인 복귀 주소 ---------------------------------------------------------
@pytest.mark.parametrize("domain, expected", [
    ("f1.example.com", "https://f1.example.com"),      # 도메인 → Caddy 가 HTTPS 를 붙인다
    ("https://f1.example.com/", "https://f1.example.com"),
    (":80", "http://localhost:8000"),                  # 포트만 = 도메인 없음(IP 접속) → 기본값
    ("", "http://localhost:8000"),
])
def test_SITE_DOMAIN이_로그인_복귀_주소가_된다(monkeypatch, domain, expected):
    import community
    monkeypatch.setenv("SITE_DOMAIN", domain)
    assert community._load_oauth()["base_url"] == expected


def test_SITE_DOMAIN은_설정_파일의_주소보다_우선한다(monkeypatch, tmp_path):
    import community
    monkeypatch.chdir(tmp_path)
    (tmp_path / "oauth_config.json").write_text(
        '{"base_url": "http://localhost:8000", "google": {"client_id": "id", "client_secret": "s"}}')
    monkeypatch.setenv("SITE_DOMAIN", "f1.example.com")
    cfg = community._load_oauth()
    assert cfg["base_url"] == "https://f1.example.com" and cfg["google"]["client_id"] == "id"


# --- 설정 파일 사이의 약속 -----------------------------------------------------
def _text(*parts):
    with open(os.path.join(REPO_ROOT, *parts), encoding="utf-8", newline="") as f:
        return f.read()


def test_배포_스크립트는_LF_줄바꿈이다():
    """리눅스에서 실행된다 — CRLF 가 섞이면 'bash\\r: No such file' 로 깨진다."""
    assert "\r" not in _text("scripts", "deploy.sh")
    assert "*.sh text eol=lf" in _text(".gitattributes")


def test_워크플로는_CI_통과_후에만_배포_스크립트를_부른다():
    wf = _text(".github", "workflows", "deploy.yml")
    assert "workflow_run:" in wf and "workflows: [CI]" in wf
    assert "conclusion == 'success'" in wf
    assert not re.search(r"^\s+push:", wf, re.M)                # push 에 바로 배포하지 않는다
    assert "bash scripts/deploy.sh" in wf
    assert re.search(r"^name: CI\s*$", _text(".github", "workflows", "ci.yml"), re.M)


def test_env_예시와_compose가_같은_변수를_쓴다():
    compose = _text("docker-compose.yml")
    example = set(re.findall(r"^([A-Z_]+)=", _text(".env.example"), re.M))
    assert example == set(re.findall(r"\$\{([A-Z_]+)", compose))
    assert "/api/health" in compose and "/api/health" in _text("scripts", "deploy.sh")


def test_서버와_CI는_시험한_버전_그대로_설치한다():
    """requirements.txt 는 '이상'만 적는다 → 고정 목록이 없으면 서버에는 빌드하는 날의 최신판이 깔린다."""
    def norm(name):
        return re.sub(r"[-_.]+", "-", name).lower()

    lines = [ln for ln in _text("constraints.txt").splitlines() if ln.strip()]
    pins = [re.fullmatch(r"([A-Za-z0-9_.-]+)==[A-Za-z0-9_.+!-]+", ln) for ln in lines]
    assert lines and all(pins), "constraints.txt 의 모든 줄은 '이름==버전' 이어야 한다"
    pinned = {norm(m.group(1)) for m in pins}
    wanted = re.findall(r"^([A-Za-z0-9_.-]+)", _text("requirements.txt"), re.M)
    assert wanted and not [n for n in wanted if norm(n) not in pinned]     # 직접 고른 패키지는 빠짐없이 고정
    assert "-r requirements.txt -c constraints.txt" in _text("Dockerfile")
    assert "COPY requirements.txt constraints.txt" in _text("Dockerfile")  # 고정 목록이 설치보다 먼저 들어간다
    assert "-c constraints.txt" in _text(".github", "workflows", "ci.yml")
    assert "constraints.txt" not in _text(".dockerignore").split()


def test_어떤_서버인지_응답에_싣지_않는다():
    assert "--no-server-header" in _text("Dockerfile")
    caddy = _text("Caddyfile")
    assert re.search(r"^\s*-Server\b", caddy, re.M) and re.search(r"^\s*-Via\b", caddy, re.M)


def test_도커_컨테이너는_비루트와_권한_최소화로_실행한다():
    df = _text("Dockerfile")
    compose = _text("docker-compose.yml")
    assert re.search(r"^\s*USER\s+app\s*$", df, re.M)
    assert "COPY --chown=app:app" in df
    assert "no-new-privileges:true" in compose
    assert re.search(r"cap_drop:\s*\n\s*-\s*ALL", compose)
    assert 'user: "${APP_UID:-1000}:${APP_GID:-1000}"' in compose        # 마운트한 폴더의 주인과 맞출 수 있다


def test_표준_로깅_텍스트와_JSON_형식_및_중복_방지():
    import io
    import json
    import log_config

    buf = io.StringIO()
    log_config.configure_logging(level="INFO", fmt="text", stream=buf)
    log_config.configure_logging(level="INFO", fmt="text", stream=buf)   # 두 번 불러도 핸들러 중복 없음
    logger = log_config.get_logger("test_text")
    logger.debug("숨겨야 할 디버그")
    logger.info("정상 메시지 %d", 1)
    lines = buf.getvalue().strip().splitlines()
    assert len(lines) == 1
    assert "[INFO] f1.test_text: 정상 메시지 1" in lines[0]

    buf_json = io.StringIO()
    log_config.configure_logging(level="WARNING", fmt="json", stream=buf_json)
    logger.info("필터링됨")
    logger.warning("경고 발생")
    parsed = json.loads(buf_json.getvalue().strip())
    assert parsed["level"] == "WARNING" and parsed["logger"] == "f1.test_text" and parsed["msg"] == "경고 발생"
    assert parsed["ts"].endswith("Z")
    # 테스트 후 기본 로거 복원
    log_config.configure_logging()


def test_서버_런타임_모듈은_print_대신_로거를_쓴다():
    runtime_modules = (
        "server.py", "middleware.py", "standings.py", "schedule.py", "live.py",
        "replay.py", "results.py", "drivers.py", "teams.py", "progress.py",
        "community.py", "news.py", "migrations.py", "f1feed.py",
    )
    for name in runtime_modules:
        src = _text(name)
        assert not re.search(r"(?<!\w)print\s*\(", src), f"{name} 에 print() 호출이 남아 있다"


@pytest.mark.parametrize("ignore_file", [".gitignore", ".dockerignore"])
def test_비밀과_데이터는_저장소와_이미지에_들어가지_않는다(ignore_file):
    lines = _text(ignore_file).split()
    for name in ("oauth_config.json", ".env", "f1_database.db", "backups/"):
        assert name in lines, f"{ignore_file} 에 {name} 가 없다"


# --- 배포 스크립트의 흐름(가짜 docker 로) --------------------------------------
# 진짜 docker 대신 명령을 기록만 하는 스크립트를 PATH 앞에 둔다. 저장소에 있는 표시 파일로
# 그 버전이 어떻게 동작할지 정한다: CRASHES(떠도 상태 확인에 답하지 않는다),
# BUILD_FAILS(빌드 실패), BACKUP_FAILS(백업 실패). Caddyfile 에 BROKEN 이 있으면 설정 검사가 실패한다.
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
case "$*" in
  "compose build app") [ ! -f BUILD_FAILS ] ;;
  "compose run --rm --no-deps -T app python backup_db.py --tag predeploy") [ ! -f BACKUP_FAILS ] ;;
  "compose run --rm --no-deps -T caddy caddy validate --config /etc/caddy/Caddyfile")
    if grep -qs BROKEN Caddyfile; then echo "Error: adapting config using caddyfile: unrecognized directive" >&2; exit 1; fi ;;
  "compose up -d --force-recreate app")
    if [ -f CRASHES ]; then : > "$FAKE_STATE"; else git rev-parse HEAD | cut -c1-7 > "$FAKE_STATE"; fi ;;
  compose\ exec*) cat "$FAKE_STATE" ;;
esac
"""


# 폴더 주인의 번호를 정해 준다. 테스트를 돌리는 계정의 번호에 결과가 휘둘리지 않게(CI 는 1001 이다).
FAKE_STAT = r"""#!/usr/bin/env bash
if [ "$2" = %u ]; then echo "${FAKE_UID:-1000}"; else echo "${FAKE_GID:-1000}"; fi
"""


def _bash():
    """배포 스크립트를 돌릴 bash. 윈도우의 bash 는 WSL 일 수 있어 Git Bash 만 쓴다."""
    if sys.platform != "win32":
        return shutil.which("bash")
    folder = os.path.dirname(shutil.which("git") or "")
    for _ in range(3):                      # git.exe 는 Git\cmd 또는 Git\mingw64\bin 에 있다
        path = os.path.join(folder, "bin", "bash.exe")
        if os.path.isfile(path) and os.path.isdir(os.path.join(folder, "usr", "bin")):
            return path
        folder = os.path.dirname(folder)
    return None


@pytest.fixture
def vm(tmp_path):
    """VM의 ~/f1 흉내: git 저장소 + 가짜 docker. deploy(이전_커밋) → (종료 코드, 출력, docker 호출 목록)."""
    bash = _bash()
    if not bash or not shutil.which("git"):
        pytest.skip("bash / git 이 없다")
    repo, shim = tmp_path / "f1", tmp_path / "bin"
    (repo / "scripts").mkdir(parents=True)
    shim.mkdir()
    shutil.copy(os.path.join(REPO_ROOT, "scripts", "deploy.sh"), repo / "scripts" / "deploy.sh")
    (shim / "docker").write_text(FAKE_DOCKER, newline="\n")
    os.chmod(shim / "docker", 0o755)
    (shim / "stat").write_text(FAKE_STAT, newline="\n")
    os.chmod(shim / "stat", 0o755)
    state, log = tmp_path / "running", tmp_path / "docker.log"
    env = {**os.environ, "PATH": str(shim) + os.pathsep + os.environ["PATH"],
           "FAKE_STATE": str(state), "FAKE_LOG": str(log),
           "DEPLOY_WAIT_TRIES": "2", "DEPLOY_WAIT_SLEEP": "0",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(message, **files):
        for name, content in files.items():
            (repo / name).write_text(content)
        git("add", "-A")
        git("commit", "-q", "-m", message)
        return git("rev-parse", "HEAD")

    def deploy(prev=""):
        log.write_text("")
        r = subprocess.run([bash, "scripts/deploy.sh", *([prev] if prev else [])], cwd=repo, env=env,
                           capture_output=True, text=True, encoding="utf-8")
        return r.returncode, r.stdout + r.stderr, log.read_text().splitlines()

    git("init", "-q", "-b", "main")
    git("config", "core.autocrlf", "false")
    first = commit("v1", **{"app.txt": "1"})
    state.write_text(first[:7])                 # v1 이 돌고 있다

    class VM:
        pass
    VM.repo, VM.first, VM.commit, VM.deploy, VM.git = repo, first, staticmethod(commit), staticmethod(deploy), staticmethod(git)
    VM.env = env
    VM.running = staticmethod(lambda: state.read_text().strip())
    return VM


def test_배포_성공(vm):
    (vm.repo / "f1_database.db").write_text("db")          # DB가 있으면 먼저 백업한다
    second = vm.commit("v2", **{"app.txt": "2"})
    code, out, calls = vm.deploy(vm.first)
    assert code == 0 and "배포 완료" in out
    assert vm.running() == second[:7]
    backup, recreate = (calls.index("compose run --rm --no-deps -T app python backup_db.py --tag predeploy"),
                        calls.index("compose up -d --force-recreate app"))
    assert backup < recreate                               # 백업이 재시작보다 먼저다


def test_DB가_없는_첫_배포는_백업을_건너뛴다(vm):
    code, _, calls = vm.deploy()
    assert code == 0 and not any("backup_db" in c for c in calls)


def test_새_버전이_뜨지_않으면_이전_커밋으로_되돌린다(vm):
    vm.commit("v2 — 뜨지 않는 버전", **{"app.txt": "2", "CRASHES": ""})
    code, out, calls = vm.deploy(vm.first)
    assert code == 1 and "되돌리기 완료" in out
    assert vm.git("rev-parse", "HEAD") == vm.first          # 폴더의 코드도 이전 것
    assert vm.running() == vm.first[:7]                     # 이전 버전이 다시 떠 있다
    assert calls.count("compose up -d --force-recreate app") == 2


def test_빌드가_실패해도_되돌린다(vm):
    vm.commit("v2 — 빌드 실패", **{"BUILD_FAILS": ""})
    code, out, _ = vm.deploy(vm.first)
    assert code == 1 and "되돌리기 완료" in out
    assert vm.git("rev-parse", "HEAD") == vm.first and vm.running() == vm.first[:7]


def test_백업이_실패하면_서버를_건드리지_않는다(vm):
    (vm.repo / "f1_database.db").write_text("db")
    vm.commit("v2", **{"app.txt": "2", "BACKUP_FAILS": ""})
    code, out, calls = vm.deploy(vm.first)
    assert code == 1 and "백업에 실패" in out
    assert not any(c.startswith("compose up") for c in calls)   # 재시작하지 않았다
    assert vm.git("rev-parse", "HEAD") == vm.first and vm.running() == vm.first[:7]


CADDY_VALIDATE = "compose run --rm --no-deps -T caddy caddy validate --config /etc/caddy/Caddyfile"
CADDY_RECREATE = "compose up -d --no-deps --force-recreate caddy"


def test_Caddyfile이_바뀐_배포는_검사한_뒤_Caddy도_새로_만든다(vm):
    """Caddy 는 뜰 때만 설정을 읽는다 — 앱만 새로 만들면 바뀐 Caddyfile 은 끝내 적용되지 않는다."""
    second = vm.commit("v2 — Caddyfile 변경", **{"Caddyfile": ":80 {\n\trespond ok\n}\n"})
    code, _, calls = vm.deploy(vm.first)
    assert code == 0
    assert (calls.index(CADDY_VALIDATE) < calls.index("compose up -d --force-recreate app")
            < calls.index(CADDY_RECREATE))                      # 검사 → 앱 → Caddy 순서

    vm.commit("v3 — 코드만 변경", **{"app.txt": "3"})
    code, _, calls = vm.deploy(second)
    assert code == 0 and CADDY_VALIDATE not in calls and CADDY_RECREATE not in calls   # 안 바뀌었으면 그대로 둔다


def test_읽지_못하는_Caddyfile로는_아무것도_다시_띄우지_않는다(vm):
    vm.commit("v2 — 깨진 Caddyfile", **{"Caddyfile": "BROKEN {\n"})
    code, out, calls = vm.deploy(vm.first)
    assert code == 1 and "Caddyfile 을 읽지 못합니다" in out and "되돌리기 완료" in out
    assert vm.git("rev-parse", "HEAD") == vm.first and vm.running() == vm.first[:7]
    _, after_rollback = [i for i, c in enumerate(calls) if c == CADDY_VALIDATE]     # 새 설정 검사(실패), 되돌린 뒤의 검사
    assert not any(c.startswith("compose up") for c in calls[:after_rollback])   # 재시작은 되돌린 뒤에만 있었다


def test_이전_커밋을_모르면_되돌리지_않고_실패만_알린다(vm):
    second = vm.commit("v2", **{"CRASHES": ""})
    code, out, _ = vm.deploy()
    assert code == 1 and "되돌" not in out
    assert vm.git("rev-parse", "HEAD") == second


def test_폴더_주인이_1000이면_env를_건드리지_않는다(vm):
    assert vm.deploy()[0] == 0
    assert not (vm.repo / ".env").exists()


def test_폴더_주인이_다르면_컨테이너_번호를_env에_적는다(vm):
    """번호가 다르면 컨테이너가 DB 를 열지 못해 서버가 뜨지 않는다(오라클 Ubuntu 의 ubuntu 는 1001)."""
    env_file = vm.repo / ".env"
    vm.env.update(FAKE_UID="1001", FAKE_GID="1002")
    env_file.write_text("APP_UID=\nAPP_GID=\nSITE_DOMAIN=f1.example.com")       # 마지막 줄에 줄바꿈이 없다
    code, out, _ = vm.deploy()
    assert code == 0 and "APP_UID=1001" in out
    want = "SITE_DOMAIN=f1.example.com\nAPP_UID=1001\nAPP_GID=1002\n"
    assert env_file.read_text() == want

    assert vm.deploy()[0] == 0 and env_file.read_text() == want                 # 다시 배포해도 또 적지 않는다
    env_file.write_text("APP_UID=1500\nAPP_GID=1500\n")                         # 직접 적은 번호는 그대로 둔다
    assert vm.deploy()[0] == 0 and env_file.read_text() == "APP_UID=1500\nAPP_GID=1500\n"


def test_env가_없어도_번호를_적고_root_폴더는_알리기만_한다(vm):
    env_file = vm.repo / ".env"
    vm.env.update(FAKE_UID="0", FAKE_GID="0")
    code, out, _ = vm.deploy()
    assert "주인이 root" in out and not env_file.exists()                        # root 로 돌게 하지는 않는다
    vm.env.update(FAKE_UID="1001", FAKE_GID="1001")
    assert vm.deploy()[0] == 0 and env_file.read_text() == "APP_UID=1001\nAPP_GID=1001\n"
