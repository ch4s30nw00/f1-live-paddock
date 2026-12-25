FROM python:3.13-slim

WORKDIR /app

# 의존성 레이어를 분리해 코드만 바뀌면 pip install을 다시 하지 않는다
# constraints.txt 는 시험을 마친 정확한 버전 목록이다. 없으면 빌드하는 날의 최신판이 깔린다.
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

COPY . .

EXPOSE 8000
# --proxy-headers: 앞단 Caddy 가 넘겨주는 실제 접속자 IP·프로토콜을 쓴다(로그에 Caddy 주소만 찍히지 않게).
# 앱 포트는 밖으로 열려 있지 않고 Caddy 만 닿을 수 있어서 넘겨받은 헤더를 믿어도 된다.
# --no-server-header: 응답에 'Server: uvicorn' 을 싣지 않는다(어떤 서버인지 알릴 이유가 없다).
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
