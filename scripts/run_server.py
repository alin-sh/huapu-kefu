"""开发用启动脚本：加载 .env 后拉起 uvicorn。

为什么需要它：
- 本机 `uv` 不在 Git Bash 的 PATH 里，`uv run uvicorn ...` 会 exit 127；
- 只能用项目内的 `.venv/Scripts/python.exe`；
- 服务依赖 `.env` 里的数据库 / 模型配置，而 uvicorn 直接起不会自动读 .env，
  必须手动 load 到 os.environ（`load_dotenv` 依赖相对路径，换目录就失效）。

用法：
    .venv/Scripts/python.exe scripts/run_server.py 8765
    .venv/Scripts/python.exe scripts/run_server.py 8766   # 双实例验证跨会话数据一致性

参数：
    port    监听端口，默认 8765
    host    监听地址，默认 0.0.0.0
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_env() -> None:
    """把 .env 里的键值写进 os.environ（已存在的环境变量优先，不覆盖）。"""
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def main() -> None:
    load_env()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    host = sys.argv[2] if len(sys.argv) > 2 else "0.0.0.0"

    import uvicorn  # noqa: PLC0415 - 必须在 load_env 之后导入，配置模块会读环境变量
    import server  # noqa: PLC0415

    print(f"[run_server] 启动 http://{host}:{port}", flush=True)
    uvicorn.run(server.app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
