#!/usr/bin/env python3
"""一条命令完成本地验收：配置体检 + 全量测试 + 状态汇总。

用法：
    python scripts/fast.py                 # 默认全跑（无网络、无凭证）
    python scripts/fast.py --check         # 只做配置体检
    python scripts/fast.py --test          # 只跑端到端 mock 测试
    python scripts/fast.py --status        # 只看本地签到状态
    python scripts/fast.py --emit-secret   # 输出可粘贴到 CHECKIN_CONFIG 的一行 JSON

安全边界：
  - 不读取 ACCESS_TOKEN，不发起任何外部请求。
  - --emit-secret 只输出接口配置，不含凭证。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from auto_checkin import DEFAULT_CONFIG, load_config  # noqa: E402

CONFIG_FILE = ROOT / "config" / "config.workbuddy.json"
STATE_FILE = ROOT / "state" / "checkin-state.json"
CHECKINS_FILE = ROOT / "state" / "checkins.json"
TEST_FILE = ROOT / "tests" / "test_auto_checkin.py"


def active_config_path() -> Path:
    return CONFIG_FILE if CONFIG_FILE.exists() else DEFAULT_CONFIG


def check_config() -> tuple[bool, list[str]]:
    path = active_config_path()
    problems: list[str] = []
    try:
        cfg = load_config(path)
    except Exception as exc:  # noqa: BLE001 - 体检需要吞掉异常后汇总
        return False, [f"配置解析失败：{exc}"]

    endpoints = cfg.get("endpoints", {})
    if "checkin" not in endpoints:
        problems.append("缺少 checkin 端点")
    base = str(cfg.get("base_url", ""))
    if not base.startswith("https://"):
        problems.append("base_url 不是 https")
    auth = cfg.get("auth", {})
    if not auth.get("header") or not auth.get("prefix"):
        problems.append("auth.header / auth.prefix 未配置")
    retry = cfg.get("retry", {})
    if not isinstance(retry.get("attempts"), int) or retry["attempts"] < 1:
        problems.append("retry.attempts 无效")
    if os.environ.get("CHECKIN_CONFIG", "").strip():
        source = "环境变量 CHECKIN_CONFIG"
    else:
        source = str(path.relative_to(ROOT))
    return not problems, problems + [f"配置来源：{source}", f"端点：{','.join(sorted(endpoints))}"]


def run_tests() -> bool:
    if not TEST_FILE.exists():
        print("测试文件缺失：" + str(TEST_FILE))
        return False
    result = subprocess.run(
        [sys.executable, str(TEST_FILE)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    lines = (result.stdout + result.stderr).strip().splitlines()
    keep = [line for line in lines if line.startswith("[PASS]") or "ALL TESTS PASSED" in line or "Traceback" in line]
    for line in keep[-12:]:
        print("  " + line)
    if result.returncode != 0 and not keep:
        for line in lines[-20:]:
            print("  " + line)
    return result.returncode == 0


def show_status() -> None:
    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        print(f"  签到日期：{state.get('checkin_date') or '未签到'}")
        print(f"  派猫日期：{state.get('cat_dispatch_date') or '未派猫'}")
        print(f"  历史记录：{len(state.get('history', []))} 条")
    else:
        print("  签到状态文件不存在（首次运行）")
    if CHECKINS_FILE.exists():
        data = json.loads(CHECKINS_FILE.read_text(encoding="utf-8"))
        print(f"  提醒打卡记录：{len(data.get('checkins', []))} 条")
    else:
        print("  提醒打卡记录：无")


def emit_secret() -> None:
    cfg = load_config(active_config_path())
    cfg.pop("_comment", None)
    print(json.dumps(cfg, ensure_ascii=False, separators=(",", ":")))


def main() -> int:
    parser = argparse.ArgumentParser(description="Buddy Points Guard 一键验收")
    parser.add_argument("--check", action="store_true", help="只做配置体检")
    parser.add_argument("--test", action="store_true", help="只跑端到端 mock 测试")
    parser.add_argument("--status", action="store_true", help="只看本地状态")
    parser.add_argument("--emit-secret", action="store_true", help="输出 CHECKIN_CONFIG 一行 JSON")
    args = parser.parse_args()

    if args.emit_secret:
        emit_secret()
        return 0

    only = args.check or args.test or args.status
    ok = True

    if not only or args.check:
        print("[1/3] 配置体检")
        healthy, messages = check_config()
        for msg in messages:
            print("  " + ("OK " if healthy and msg.startswith(("配置来源", "端点")) else "") + msg)
        if not healthy:
            print("  [FAIL] 配置体检未通过")
            ok = False

    if not only or args.test:
        print("[2/3] 端到端测试（本地 mock，无网络）")
        if not run_tests():
            print("  [FAIL] 测试未通过")
            ok = False

    if not only or args.status:
        print("[3/3] 本地状态")
        show_status()

    print("\n结果：" + ("READY" if ok else "NEEDS FIX"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
