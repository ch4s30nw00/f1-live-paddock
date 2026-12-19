"""DB 백업 — 실행 중인 서버를 멈추지 않고 f1_database.db 의 사본을 만든다.

    python backup_db.py                     # backups/f1_20261219_040000_daily.db.gz, 최근 14개 보관
    python backup_db.py --tag predeploy     # 배포 직전(스키마가 바뀌기 전) 사본, 최근 5개 보관

파일을 그냥 복사하면 안 되는 이유: DB가 WAL 모드라 최근 변경분이 -wal 파일에 따로 있고,
복사하는 사이에 쓰기가 끼어들면 깨진 사본이 나온다. SQLite 의 온라인 백업 API는 쓰기와
겹쳐도 한 시점의 일관된 사본을 만든다.

표준 라이브러리만 쓴다(서버 코드를 import 하지 않는다 — 백업하려다 서버 초기화가 돌면 안 된다).
"""
import argparse
import glob
import gzip
import os
import shutil
import sqlite3
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("F1_DB_PATH") or os.path.join(HERE, "f1_database.db")   # db.py 와 같은 규칙
KEEP = {"daily": 14, "predeploy": 5}      # 태그별 보관 개수(그 밖의 태그는 DEFAULT_KEEP)
DEFAULT_KEEP = 14


def _integrity(conn):
    """SQLite 무결성 검사 결과. 멀쩡하면 "ok"."""
    return conn.execute("PRAGMA integrity_check").fetchone()[0]


def backup(db_path, out_dir, tag="daily", keep=None, now=None):
    """db_path 의 사본을 out_dir 에 gzip 으로 만들고 경로를 반환한다. DB가 없으면 None.

    사본이 깨졌으면(무결성 검사 실패) 파일을 남기지 않고 예외를 올린다 — 못 쓰는 백업이
    멀쩡한 옛 백업을 밀어내면 안 되므로, 검사를 통과한 뒤에야 옛 파일을 정리한다.
    """
    if not os.path.isfile(db_path):
        return None
    os.makedirs(out_dir, exist_ok=True)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d_%H%M%S")
    final = os.path.join(out_dir, f"f1_{stamp}_{tag}.db.gz")
    tmp = final[:-3] + ".tmp"

    try:
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            verdict = _integrity(dst)
        finally:
            dst.close()
            src.close()
        if verdict != "ok":
            raise RuntimeError(f"백업 사본 무결성 검사 실패: {verdict}")
        with open(tmp, "rb") as raw, gzip.open(final, "wb") as packed:
            shutil.copyfileobj(raw, packed)
    except BaseException:
        if os.path.exists(final):
            os.remove(final)
        raise
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)

    prune(out_dir, tag, KEEP.get(tag, DEFAULT_KEEP) if keep is None else keep)
    return final


def prune(out_dir, tag, keep):
    """같은 태그의 백업 중 최근 keep 개만 남긴다. 지운 파일 목록을 반환한다."""
    files = sorted(glob.glob(os.path.join(out_dir, f"f1_*_{tag}.db.gz")))   # 이름이 곧 시간순
    old = files[:-keep] if keep > 0 else files
    for path in old:
        os.remove(path)
    return old


def main(argv=None):
    ap = argparse.ArgumentParser(description="f1_database.db 온라인 백업")
    ap.add_argument("--dir", default=os.path.join(HERE, "backups"), help="백업을 둘 폴더")
    ap.add_argument("--tag", default="daily", help="파일 이름에 붙는 구분(daily / predeploy)")
    ap.add_argument("--keep", type=int, default=None, help="이 태그로 남길 개수(기본: daily 14, predeploy 5)")
    args = ap.parse_args(argv)
    if not args.tag.isalnum():
        ap.error("--tag 는 영문·숫자만 쓸 수 있습니다")

    path = backup(DB_PATH, args.dir, args.tag, args.keep)
    if path is None:
        print(f"백업할 DB가 없습니다: {DB_PATH}")
        return 0
    print(f"백업 완료: {path} ({os.path.getsize(path) / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
