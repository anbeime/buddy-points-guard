#!/usr/bin/env python3
"""端到端测试：mock 服务 + auto_checkin.py，验证签到/收积分/派猫/幂等/失败隔离/脱敏。"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
MOCK = ROOT / "tests" / "mock_server.py"
SCRIPT = ROOT / "scripts" / "auto_checkin.py"
PORT = 18765


def start_mock(extra=None):
    from http.server import HTTPServer
    sys.path.insert(0, str(ROOT / "tests"))
    import mock_server

    mock_server.STATE.update({"points": 1000, "checked": False, "cat_home": True,
                              "cat_dispatched": False, "fail_collect": False, "fail_dispatch": False})
    if extra:
        mock_server.STATE.update(extra)
    server = HTTPServer(("127.0.0.1", PORT), mock_server.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def make_config():
    return {
        "base_url": f"http://127.0.0.1:{PORT}",
        "auth": {"header": "Authorization", "prefix": "Bearer "},
        "retry": {"attempts": 2, "delay_seconds": 0, "timeout_seconds": 5},
        "endpoints": {
            "balance": {"method": "GET", "path": "/api/user/points", "success": {"path": "code", "equals": [0]}},
            "checkin": {"method": "POST", "path": "/api/checkin", "body": {}, "success": {"path": "code", "equals": [0]}},
            "cat_status": {"method": "GET", "path": "/api/cat/status", "success": {"path": "code", "equals": [0]}},
            "cat_collect": {"method": "POST", "path": "/api/cat/collect", "body": {}, "success": {"path": "code", "equals": [0]}},
            "cat_dispatch": {"method": "POST", "path": "/api/cat/dispatch", "body": {"hours": 4}, "success": {"path": "code", "equals": [0]}}
        },
        "response": {"balance_path": "data.points", "points_path": "data.points",
                     "cat_can_collect_path": "data.can_collect", "cat_can_dispatch_path": "data.can_dispatch",
                     "cat_detail_path": "data.cat.status"},
    }


def run(config, state_path, token="SECRET_TOKEN_123456"):
    env = os.environ.copy()
    env["CHECKIN_CONFIG"] = json.dumps(config, ensure_ascii=False)
    env["ACCESS_TOKEN"] = token
    env["TZ"] = "Asia/Shanghai"
    return subprocess.run([PY, str(SCRIPT), "--state", str(state_path)],
                          capture_output=True, text=True, env=env, timeout=60)


def main():
    server = start_mock()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            cfg = make_config()

            print("=== 1. 首次完整流程 ===")
            r = run(cfg, state)
            print(r.stdout)
            assert r.returncode == 0, r.stderr
            s = json.loads(state.read_text(encoding="utf-8"))
            assert s["checkin_date"] and s["cat_dispatch_date"], s
            assert "签到成功" in r.stdout and "已收取" in r.stdout and "已派出" in r.stdout
            print("[PASS] 首次流程：签到+收积分+派猫全部成功")

            print("=== 2. 幂等（同日第二次）===")
            r2 = run(cfg, state)
            assert r2.returncode == 0
            assert "已签到（跳过）" in r2.stdout and "已派（跳过）" in r2.stdout
            print("[PASS] 幂等：同日重复运行跳过签到与派猫")

            print("=== 3. 脱敏 ===")
            merged = r.stdout + r.stderr
            assert "SECRET_TOKEN_123456" not in merged, "token 泄露到日志"
            art = ROOT / "artifacts" / f"responses-{time.strftime('%Y-%m-%d')}.json"
            # 日期由脚本时区决定，直接扫描目录
            files = list((ROOT / "artifacts").glob("responses-*.json"))
            assert files, "未生成脱敏响应文件"
            for f in files:
                assert "SECRET_TOKEN_123456" not in f.read_text(encoding="utf-8")
            print("[PASS] 脱敏：日志与原始响应均无 token 明文")

        print("=== 4. 失败隔离 ===")
        server.shutdown()
        server = start_mock({"fail_collect": True, "fail_dispatch": True})
        with tempfile.TemporaryDirectory() as tmp:
            state2 = Path(tmp) / "state.json"
            r3 = run(make_config(), state2)
            print(r3.stdout)
            assert r3.returncode == 0, "猫猫失败不应影响签到退出码"
            assert "签到成功" in r3.stdout
            assert "收取失败" in r3.stdout and "派出失败" in r3.stdout
            print("[PASS] 失败隔离：猫猫失败时签到仍判定成功、退出码 0")

        print("\nALL TESTS PASSED")
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
