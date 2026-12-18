"""本地/服务器启动入口（内置 24 小时自动刷新定时调度器）。"""
from app.server import _env_int, app, start_scheduler

if __name__ == "__main__":
    port = _env_int("PORT", 5050, 1, 65535)
    start_scheduler()
    print(f"Railway Career Agent running at http://127.0.0.1:{port}/")
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
