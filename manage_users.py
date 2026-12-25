"""회원 관리 — 서버 안에서만 쓰는 명령.

    python manage_users.py list             # 회원 목록 (번호·이름·가입일·글 수·관리자 여부)
    python manage_users.py admin 3          # 3번 회원을 관리자로 (다른 사람의 글을 지울 수 있다)
    python manage_users.py unadmin 3        # 관리자 해제
    python manage_users.py delete 3 --yes   # 3번 회원과 그 사람의 글·예측을 모두 삭제 (되돌릴 수 없다)

Docker 로 띄운 서버에서는 앞에 `docker compose exec app` 을 붙인다.

관리자 지정을 화면이나 API 로 두지 않는 이유: 그런 기능이 없으면 뚫릴 곳도 없다. 서버에
접속할 수 있는 사람만 정할 수 있다. 권한은 요청마다 DB에서 읽으므로 바로 적용된다.
"""
import argparse
import sys

from db import get_conn


def list_users():
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("""
            SELECT u.id, u.name, u.created_at, u.is_admin,
                   (SELECT COUNT(*) FROM posts p WHERE p.user_id = u.id) AS posts
            FROM users u ORDER BY u.id""")]


def set_admin(user_id, on):
    """관리자 여부를 바꾼다. 그런 회원이 없으면 False."""
    with get_conn() as conn:
        return conn.execute("UPDATE users SET is_admin = ? WHERE id = ?",
                            (1 if on else 0, user_id)).rowcount > 0


def delete_user(user_id):
    """회원과 그 사람이 남긴 것을 모두 지운다. 그런 회원이 없으면 None, 있으면 지운 글 수."""
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
            return None
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM predictions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM post_comments WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM post_likes WHERE user_id = ?", (user_id,))
        posts = conn.execute("DELETE FROM posts WHERE user_id = ?", (user_id,)).rowcount
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return posts


def main(argv=None):
    ap = argparse.ArgumentParser(description="회원 관리")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="회원 목록")
    for name, text in (("admin", "관리자로 지정"), ("unadmin", "관리자 해제"), ("delete", "회원과 글·예측 삭제")):
        p = sub.add_parser(name, help=text)
        p.add_argument("user_id", type=int, help="회원 번호(list 로 확인)")
        if name == "delete":
            p.add_argument("--yes", action="store_true", help="정말 지운다")
    args = ap.parse_args(argv)

    if args.cmd == "list":
        users = list_users()
        for u in users:
            print(f"{u['id']:>4}  {u['created_at'][:10]}  글 {u['posts']}개  {'[관리자] ' if u['is_admin'] else ''}{u['name']}")
        print(f"모두 {len(users)}명")
        return 0

    if args.cmd == "delete":
        if not args.yes:
            print("되돌릴 수 없습니다. 정말 지우려면 --yes 를 붙이세요.")
            return 1
        posts = delete_user(args.user_id)
        found, done = posts is not None, f"{args.user_id}번 회원과 글 {posts}개를 지웠습니다."
    else:
        on = args.cmd == "admin"
        found = set_admin(args.user_id, on)
        done = f"{args.user_id}번 회원을 관리자{'로 지정했습니다' if on else '에서 해제했습니다'}."
    print(done if found else f"{args.user_id}번 회원이 없습니다.")
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
