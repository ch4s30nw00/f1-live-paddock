"""모든 HTTP 응답에 붙는 머리말(캐시·보안)과 교차 출처 쓰기(CSRF) 차단.

server.py 가 앱에 끼운다. 이 모듈은 다른 모듈을 모른다.
"""
import time
from urllib.parse import urlparse

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse

from log_config import get_logger

log = get_logger(__name__)
REVALIDATE = (".html", ".js", ".css")     # 쓸 때마다 바뀌었는지 묻게 할 것
IMAGES = "/static/images/"                # 하루 동안 그대로 쓰게 할 것
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SLOW_REQUEST_SEC = 2.0                    # 이보다 오래 걸린 요청은 경고 로그로 남긴다

# 외부에서 불러오는 자원: 뉴스·유튜브 썸네일과 구글 프로필 사진(https:),
# 팀 라디오 오디오(https:), 라이브 타이밍 웹소켓(ws:/wss:), SVG 데이터 URI 아이콘(data:).
# 스크립트와 스타일시트를 정적 파일로 분리해 인라인 스크립트(script-src 'unsafe-inline')와
# 인라인 <style>(style-src-elem)을 모두 차단한다. 동적 팀 컬러/막대 너비 등 style="" 속성만 허용한다.
CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "style-src-elem 'self'; "
    "img-src 'self' data: https:; "
    "media-src 'self' https:; "
    "connect-src 'self' ws: wss:; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'; "
    "object-src 'none'"
)
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=()"


def _same_host(url, host):
    """Origin/Referer 의 호스트가 현재 요청의 Host 와 같은지 확인한다."""
    if not url or not host or url.strip().lower() == "null":
        return False
    p = urlparse(url)
    return p.scheme in ("http", "https") and p.netloc.lower() == host.lower()


def _is_csrf_violation(scope):
    """상태를 바꾸는 요청(POST/PUT/PATCH/DELETE)의 출처를 검사한다.

    세션 쿠키에 SameSite=Lax 가 이미 걸려 있지만, 브라우저가 보내는 Origin·Referer·
    Sec-Fetch-Site 를 한 번 더 확인해 교차 출처 쓰기를 차단한다.
    """
    if scope.get("method") not in UNSAFE_METHODS:
        return False
    hdrs = {k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", ())}
    fetch_site = hdrs.get("sec-fetch-site", "").strip().lower()
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return True
    host = hdrs.get("host", "").strip()
    origin = hdrs.get("origin", "").strip()
    if origin:
        return not _same_host(origin, host)
    referer = hdrs.get("referer", "").strip()
    if referer:
        return not _same_host(referer, host)
    return False


class ResponseHeaders:
    """캐시·보안 머리말과 교차 출처 쓰기(CSRF) 차단을 맡는 ASGI 미들웨어.

    캐시 — 화면(index.html)과 스크립트는 `no-cache`: 브라우저가 보관은 하되 쓸 때마다 바뀌었는지
    묻는다(안 바뀌었으면 본문 없는 304 를 받는다). 지시가 없으면 브라우저가 '마지막으로 고친 뒤 지난
    시간의 10%' 동안 묻지도 않고 옛 것을 써서, 배포 직후 옛 화면과 새 스크립트가 섞인다.
    사진·로고는 하루 동안 그대로 쓴다.

    보안 — 내용 형식을 추측하지 않게, 다른 사이트가 이 사이트를 틀(iframe) 안에 넣지 못하게,
    밖으로 나가는 링크에는 주소 전체가 아니라 출처만 알리게 하며, 허용된 출처만 자원을 불러오게
    한다(CSP·Permissions-Policy). HTTPS 로 온 요청에는 '다음부터도 HTTPS 로만'(HSTS)을 붙인다 —
    도메인 없이 IP 로 열 때(HTTP)는 붙지 않는다.

    응답 본문에는 손대지 않는다. 20MB 다시보기 파일도 그대로 흘러간다
    (@app.middleware("http") 로 만들면 본문이 한 번 거쳐 간다). 웹소켓은 그대로 지나간다.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET")
        path, https = scope["path"], scope.get("scheme") == "https"
        started = time.monotonic()
        status = 0

        async def send_with_headers(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                if path == "/" or path.endswith(REVALIDATE):
                    headers["Cache-Control"] = "no-cache"
                elif path.startswith(IMAGES) and status in (200, 304):
                    headers["Cache-Control"] = "public, max-age=86400"     # 없는 사진(404)은 기억시키지 않는다
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                headers["Content-Security-Policy"] = CSP
                headers["Permissions-Policy"] = PERMISSIONS_POLICY
                if https:
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        if _is_csrf_violation(scope):
            log.warning("CSRF 차단: %s %s", method, path)
            resp = JSONResponse({"error": "csrf"}, status_code=403)
            await resp(scope, receive, send_with_headers)
            return

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            log.exception("처리되지 않은 요청 오류: %s %s (%.2fs)", method, path, time.monotonic() - started)
            raise

        elapsed = time.monotonic() - started
        if status >= 500:
            log.error("서버 오류 응답: %s %s (%d, %.2fs)", method, path, status, elapsed)
        elif elapsed >= SLOW_REQUEST_SEC:
            log.warning("느린 요청: %s %s (%d, %.2fs)", method, path, status, elapsed)
