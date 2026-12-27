"""애플리케이션 표준 로깅 설정.

서버 런타임 모듈들이 `print()` 대신 이 모듈의 `get_logger(__name__)` 을 써서
시각·레벨·모듈 이름이 일관되게 찍히도록 한다.

환경변수:
  - LOG_LEVEL: DEBUG | INFO | WARNING | ERROR (기본 INFO)
  - LOG_FORMAT: text | json (기본 text — json 은 로그 수집기용 1줄 JSON)

어느 모듈도 server.py 를 역참조하지 않도록 독립 저수준 모듈로 둔다.
"""
import json
import logging
import os
import sys
from datetime import datetime, timezone

ROOT_NAME = "f1"


class _UtcTextFormatter(logging.Formatter):
    """사람이 읽기 편한 UTC 1줄 로그 형식."""

    def format(self, record):
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        msg = record.getMessage()
        line = f"{ts} [{record.levelname}] {record.name}: {msg}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


class _JsonFormatter(logging.Formatter):
    """로그 수집기·Docker json-file 드라이버와 궁합이 좋은 구조화 JSON 1줄 형식."""

    def format(self, record):
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _resolve_level(name):
    raw = (name or "INFO").strip().upper()
    return getattr(logging, raw, logging.INFO)


def configure_logging(level=None, fmt=None, stream=None):
    """`f1` 로거 계층을 초기화한다. 여러 번 불러도 핸들러가 중복되지 않는다."""
    lvl = _resolve_level(level if level is not None else os.environ.get("LOG_LEVEL", "INFO"))
    kind = (fmt if fmt is not None else os.environ.get("LOG_FORMAT", "text")).strip().lower()
    formatter = _JsonFormatter() if kind == "json" else _UtcTextFormatter()

    root = logging.getLogger(ROOT_NAME)
    root.setLevel(lvl)
    root.propagate = False

    # 기존에 이 모듈이 붙인 핸들러만 교체해 중복 출력을 막는다
    for h in list(root.handlers):
        if getattr(h, "_f1_handler", False):
            root.removeHandler(h)

    handler = logging.StreamHandler(stream or sys.stdout)
    handler._f1_handler = True
    handler.setLevel(lvl)
    handler.setFormatter(formatter)
    root.addHandler(handler)
    return root


def get_logger(name):
    """모듈별 로거 반환 (`f1.<name>`)."""
    clean = (name or "").removeprefix(f"{ROOT_NAME}.")
    return logging.getLogger(f"{ROOT_NAME}.{clean}" if clean else ROOT_NAME)
