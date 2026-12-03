"""MVP 启动入口：python src/mvp_app.py [--port 8000]"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uvicorn


def main():
    parser = argparse.ArgumentParser(description="AI商品企划智能体 MVP 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("MVP_DATA_DIR") or str(Path(__file__).resolve().parents[1] / "mvp_data"),
        help="数据根目录，优先使用此参数，其次 MVP_DATA_DIR；默认与 Windows 启动脚本一致使用 mvp_data",
    )
    args = parser.parse_args()
    if args.host not in {"127.0.0.1", "localhost", "::1"} and not os.environ.get("MVP_ENTERPRISE_TOKEN"):
        parser.error("非环回地址需要配置 MVP_ENTERPRISE_TOKEN")
    # Set this before uvicorn imports mvp.app/db. Otherwise direct Python
    # startup silently uses data/, unlike both bundled Windows launchers.
    os.environ["MVP_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())
    print(f"数据目录: {os.environ['MVP_DATA_DIR']}", flush=True)
    uvicorn.run("mvp.app:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
