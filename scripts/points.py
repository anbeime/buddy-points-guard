#!/usr/bin/env python3
"""Buddy 加油站积分提醒（合规版）。

边界（硬性）：
  - 不模拟点击、不逆向接口、不读取/存储 Cookie/Token/密码。
  - 只做三件事：定时提醒、手动打卡记录、连续天数与里程碑追踪。
  - 最终领取动作必须由本人在 WorkBuddy PC 客户端「Buddy 加油站」手动点击。

用法：
  python3 scripts/points.py [remind|fallback|checkin|status]

环境变量：
  MODE             运行模式（也可由命令行参数给出）
  FEISHU_WEBHOOK   飞书自定义机器人 webhook（可选，未配置则只写 stdout/GitHub Summary）
  TZ               时区，默认 Asia/Shanghai
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo(os.environ.get("TZ", "Asia/Shanghai"))
except Exception:  # pragma: no cover - 老版本 Python 兜底
    LOCAL_TZ = timezone(timedelta(hours=8))

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "state" / "checkins.json"
WEBHOOK_PREFIX = "https://open.feishu.cn/open-apis/bot/v2/hook/"
MILESTONES = {
    7: "2 能量 + 1 补登卡 + 1 次抽奖",
    14: "50 积分 + 3 能量 + 1 补登卡 + 1 次抽奖",
    28: "150 积分 + 5 能量 + 1 补登卡 + 1 次抽奖",
}


def today() -> date:
    return datetime.now(LOCAL_TZ).date()


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (ValueError, OSError):
            pass
    return {"timezone": str(LOCAL_TZ), "checkins": [], "makeup_cards": 0}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def streak(checkins: list[str]) -> int:
    days = set()
    for value in checkins:
        try:
            days.add(date.fromisoformat(value))
        except ValueError:
            continue
    cursor = today()
    if cursor not in days:
        cursor -= timedelta(days=1)
    count = 0
    while cursor in days:
        count += 1
        cursor -= timedelta(days=1)
    return count


def milestone_hint(current: int) -> str:
    for day in sorted(MILESTONES):
        if current < day:
            return f"连续第 {current} 天，再领 {day - current} 天到 {day} 天档（{MILESTONES[day]}）"
    return f"连续第 {current} 天，全部里程碑已达成"


def masked_hook(hook: str) -> str:
    return hook[: len(WEBHOOK_PREFIX) + 6] + "***" if hook.startswith(WEBHOOK_PREFIX) else "<invalid>"


def push_feishu(text: str) -> str:
    hook = os.environ.get("FEISHU_WEBHOOK", "").strip()
    if not hook:
        return "未配置 FEISHU_WEBHOOK，仅本地输出"
    if not hook.startswith(WEBHOOK_PREFIX):
        return "FEISHU_WEBHOOK 不是飞书机器人 hook 地址，已拒绝发送"
    payload = json.dumps(
        {"msg_type": "text", "content": {"text": text}}, ensure_ascii=False
    ).encode("utf-8")
    request = urllib.request.Request(
        hook, data=payload, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read().decode("utf-8", "replace")
        result = json.loads(body)
        if result.get("code", -1) == 0 or result.get("StatusCode", -1) == 0:
            return f"飞书推送成功（{masked_hook(hook)}）"
        return f"飞书返回异常：{str(result)[:120]}"
    except (urllib.error.URLError, ValueError, OSError) as exc:
        return f"飞书推送失败：{type(exc).__name__}（{masked_hook(hook)}）"


def build_message(mode: str, state: dict) -> tuple[str, bool]:
    stamp = today().isoformat()
    checkins: list[str] = state.setdefault("checkins", [])
    cards = int(state.get("makeup_cards", 0) or 0)
    done = stamp in checkins
    current = streak(checkins)

    if mode == "checkin":
        if not done:
            checkins.append(stamp)
            current = streak(checkins)
        head = f"✅ 已记录打卡：{stamp}（{'今日首次' if not done else '今日已有记录，未重复'}）"
        send = True
    elif mode == "status":
        head = f"📊 当前状态：{'今日已领取' if done else '今日未领取'}，连续第 {current} 天，补登卡 {cards} 张"
        send = True
    elif mode == "fallback":
        if done:
            head = f"🌙 今日（{stamp}）已记录领取，晚间不打扰"
            return head + "\n" + milestone_hint(current), False
        head = f"⚠️ 距今日结束不多了，{stamp} 的积分还没领"
        send = True
    else:  # remind
        if done:
            head = f"✅ 今日（{stamp}）已记录领取"
            return head + "\n" + milestone_hint(current), False
        head = f"⛽ {stamp} 的 Buddy 加油站积分还没领"
        send = True

    body = [
        head,
        "入口：WorkBuddy PC 客户端 → 个人中心 → Buddy 加油站，手动点一下。",
        milestone_hint(current),
        f"补登卡 {cards} 张（上限 4 张，断签可补）。",
        "领取后回复「领了」或手动触发 checkin 打卡；本提醒不代替点击、不接触账号凭据。",
    ]
    return "\n".join(body), send


def main() -> int:
    mode = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MODE", "remind")).strip()
    if mode not in {"remind", "fallback", "checkin", "status"}:
        print(f"未知模式 {mode!r}，使用 remind", file=sys.stderr)
        mode = "remind"

    state = load_state()
    message, should_send = build_message(mode, state)
    save_state(state)
    print(message)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("```text\n" + message + "\n```\n")

    if should_send:
        print(push_feishu(message))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
