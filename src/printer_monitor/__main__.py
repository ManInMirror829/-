from __future__ import annotations

import argparse
import json
from pathlib import Path

from .collector import PrinterCollector
from .config import load_config, project_path
from .daily_log import DailyConsumableLogger
from .storage import Storage
from .web import MonitorApp, MonitorServer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="公司局域网打印机耗材监控")
    parser.add_argument("--config", type=Path, help="配置文件路径，默认 configs/config.json")
    parser.add_argument("--host", help="覆盖配置中的监听地址")
    parser.add_argument("--port", type=int, help="覆盖配置中的监听端口")
    parser.add_argument("--collect-once", action="store_true", help="只采集一次，不启动 Web 服务")
    parser.add_argument("--write-log-once", action="store_true", help="立即写入一次耗材日志，不启动 Web 服务")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    config = load_config(args.config)

    db_path = project_path(config.get("database", {}).get("path", "data/printer_monitor.sqlite3"))
    storage = Storage(db_path)
    storage.init()

    if args.collect_once:
        result = PrinterCollector(config, storage).collect_all()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("failed", 0) == 0 else 1

    if args.write_log_once:
        path = DailyConsumableLogger(config, storage).write_snapshot()
        print(f"耗材日志已写入：{path}")
        return 0

    server_config = config.get("server", {})
    host = args.host or str(server_config.get("host", "127.0.0.1"))
    port = args.port or int(server_config.get("port", 8765))

    app = MonitorApp(config, storage)
    app.start_scheduler()
    DailyConsumableLogger(config, storage).start()
    server = MonitorServer((host, port), app)

    print(f"打印机耗材监控已启动：http://{host}:{port}")
    print(f"配置文件：{config['_config_path']}")
    print(f"数据库：{db_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在退出...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
