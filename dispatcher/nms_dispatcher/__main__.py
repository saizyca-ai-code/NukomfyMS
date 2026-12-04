"""指令列：

    nms-dispatcher serve [-c dispatcher.toml]
    nms-dispatcher new-worker-token      產生 worker token（設定檔填 hash，token 填進各台 worker.yaml）
    nms-dispatcher hash-password         產生管理密碼的 hash
"""

from __future__ import annotations

import argparse
import getpass
import logging
import sys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="nms-dispatcher")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="啟動 Dispatcher")
    serve.add_argument("-c", "--config", help="設定檔（預設 dispatcher.toml）")
    sub.add_parser("new-worker-token", help="產生 worker token")
    sub.add_parser("hash-password", help="產生管理密碼的 hash")
    args = parser.parse_args(argv)

    if args.cmd == "new-worker-token":
        from .security import new_worker_token

        token, digest = new_worker_token()
        print(f"worker token（填進各台 worker.yaml，只顯示這一次）：\n  {token}")
        print(f"設定檔 dispatcher.toml：\n  worker_token_hash = \"{digest}\"")
        return

    if args.cmd == "hash-password":
        from .security import MIN_PASSWORD_LENGTH, hash_password

        pw = getpass.getpass("管理密碼：")
        if len(pw) < MIN_PASSWORD_LENGTH or pw != getpass.getpass("再輸入一次："):
            print(f"兩次不同或少於 {MIN_PASSWORD_LENGTH} 個字", file=sys.stderr)
            sys.exit(1)
        print(f"設定檔 dispatcher.toml：\n  admin_password_hash = \"{hash_password(pw)}\"")
        return

    import uvicorn

    from .app import create_app
    from .config import Settings

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings.load(args.config)
    # keep-alive 比 Worker 的心跳間隔長，連線可以重用
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info",
                timeout_keep_alive=30)


if __name__ == "__main__":
    main()
