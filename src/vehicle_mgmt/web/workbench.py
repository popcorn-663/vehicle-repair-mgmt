"""一键同启双工作台：维修管理查询工作台 (:8591) + 模拟 OA 审批系统 (:8592)."""

from __future__ import annotations

import argparse
import threading
import time
import webbrowser
from pathlib import Path

from vehicle_mgmt.config import get_settings
from vehicle_mgmt.web.mock_oa.server import create_mock_oa_server
from vehicle_mgmt.web.repair_app.server import create_server


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="一键同时启动维修管理工作台与模拟 OA 审批系统")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--repair-port", type=int, default=settings.repair_port)
    ap.add_argument("--oa-port", type=int, default=8592)
    ap.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = ap.parse_args(argv)

    repair_srv = create_server(
        settings.repair_db,
        host=args.host,
        port=args.repair_port,
        oa_url=f"http://{args.host}:{args.oa_port}",
    )
    oa_srv = create_mock_oa_server(
        settings.repo_root / "data" / "mock_oa" / "mock_oa.db",
        settings.repo_root / "data" / "mock_oa" / "attachments",
        host=args.host,
        port=args.oa_port,
        workbench_url=f"http://{args.host}:{args.repair_port}",
    )

    t1 = threading.Thread(target=repair_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=oa_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()

    print(f"维修管理工作台:   http://{args.host}:{args.repair_port}")
    print(f"模拟 OA 审批系统: http://{args.host}:{args.oa_port}")
    print("按 Ctrl+C 停止全部服务。")
    if args.open:
        time.sleep(0.5)
        webbrowser.open(f"http://{args.host}:{args.oa_port}")
        webbrowser.open(f"http://{args.host}:{args.repair_port}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n正在关闭服务...")
    finally:
        repair_srv.shutdown()
        oa_srv.shutdown()
        repair_srv.server_close()
        oa_srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
