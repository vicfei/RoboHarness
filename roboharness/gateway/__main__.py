r"""python -m roboharness.gateway —— Web 试点网关入口。

形态 A（WSL 假执行器）：uv run --no-project python -m roboharness.gateway --executor fake
形态 B（Windows 真机）：$env:PYTHONPATH='\\wsl.localhost\Ubuntu\home\chenfei';
    python -m roboharness.gateway --executor ssh --bind 0.0.0.0 \
        --ssh-host <Nano 地址> --ssh-key <密钥路径>
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time


def build_parser():
    p = argparse.ArgumentParser(prog="roboharness.gateway",
                                description="RoboHarness Web 试点网关（roboharness.web/1）")
    p.add_argument("--executor", choices=("fake", "ssh"), default="fake")
    p.add_argument("--bind", default="127.0.0.1",
                   help="默认只监听本机；手机访问须显式 --bind 0.0.0.0")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--ssh-host", default=None)
    p.add_argument("--ssh-key", default=None)
    p.add_argument("--ssh-user", default="jetson")
    p.add_argument("--journal-dir", default=os.path.expanduser("~/roboharness-runs"))
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)

    from .journal import Journal
    from .lease import LeaseAuthority
    from .fake import FakeArm
    from .server import GatewayApp, make_server
    from .session import SessionManager
    from .supervisor import Supervisor

    if args.executor == "ssh":
        if not args.ssh_host or not args.ssh_key:
            print("--executor ssh 需要 --ssh-host 与 --ssh-key", file=sys.stderr)
            return 2
        from ..executor.createblock import CreateBlockExecutor, SSHCodeRunner
        executor = CreateBlockExecutor(
            SSHCodeRunner(args.ssh_host, os.path.expanduser(args.ssh_key),
                          user=args.ssh_user))
    else:
        executor = FakeArm()

    journal = Journal(args.journal_dir)
    sessions = SessionManager()
    supervisor = Supervisor(executor, journal, LeaseAuthority(),
                            executor_kind=args.executor)
    app = GatewayApp(sessions, supervisor, journal)
    httpd = make_server(app, args.bind, args.port)

    hint = journal.write_pairing_hint(sessions.pairing_code, args.bind, args.port)
    supervisor.start()
    print("RoboHarness 网关 roboharness.web/1")
    print("  executor : %s" % args.executor)
    print("  listen   : http://%s:%d/" % (args.bind, args.port))
    print("  pairing  : %s  （也写在 %s）" % (sessions.pairing_code, hint))
    print("  journal  : %s" % journal.path)
    print("Ctrl-C 退出；上电后停在 UNPREPARED，须显式自检。")

    stop = {"done": False}

    def _stop(*_a):
        if stop["done"]:
            return
        stop["done"] = True
        print("\n正在退出……")
        httpd.shutdown()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        supervisor.stop()
        journal.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
