"""모든 HTTP 응답에 붙는 머리말: 브라우저 캐시 지시와 보안 머리말.

server.py 가 앱에 끼운다. 이 모듈은 다른 모듈을 모른다.
"""
from starlette.datastructures import MutableHeaders

REVALIDATE = (".html", ".js", ".css")     # 쓸 때마다 바뀌었는지 묻게 할 것
IMAGES = "/static/images/"                # 하루 동안 그대로 쓰게 할 것


class ResponseHeaders:
    """캐시·보안 머리말을 붙이는 ASGI 미들웨어.

    캐시 — 화면(index.html)과 스크립트는 `no-cache`: 브라우저가 보관은 하되 쓸 때마다 바뀌었는지
    묻는다(안 바뀌었으면 본문 없는 304 를 받는다). 지시가 없으면 브라우저가 '마지막으로 고친 뒤 지난
    시간의 10%' 동안 묻지도 않고 옛 것을 써서, 배포 직후 옛 화면과 새 스크립트가 섞인다.
    사진·로고는 하루 동안 그대로 쓴다.

    보안 — 내용 형식을 추측하지 않게, 다른 사이트가 이 사이트를 틀(iframe) 안에 넣지 못하게,
    밖으로 나가는 링크에는 주소 전체가 아니라 출처만 알리게 한다. HTTPS 로 온 요청에는
    '다음부터도 HTTPS 로만'(HSTS)을 붙인다 — 도메인 없이 IP 로 열 때(HTTP)는 붙지 않는다.

    응답 본문에는 손대지 않는다. 20MB 다시보기 파일도 그대로 흘러간다
    (@app.middleware("http") 로 만들면 본문이 한 번 거쳐 간다). 웹소켓은 그대로 지나간다.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path, https = scope["path"], scope.get("scheme") == "https"

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if path == "/" or path.endswith(REVALIDATE):
                    headers["Cache-Control"] = "no-cache"
                elif path.startswith(IMAGES) and message["status"] in (200, 304):
                    headers["Cache-Control"] = "public, max-age=86400"     # 없는 사진(404)은 기억시키지 않는다
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                if https:
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        await self.app(scope, receive, send_with_headers)
