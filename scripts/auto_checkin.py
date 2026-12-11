#!/usr/bin/env python3
"""通用云端签到执行器（GitHub Actions 版）。

设计原则：
  1. 接口全部由配置驱动（Secret: CHECKIN_CONFIG），脚本不内置任何平台地址/端点名。
  2. 凭证只从环境变量读取（Secret: ACCESS_TOKEN），不落盘、不进日志。
  3. 幂等：以 state/checkin-state.json 记录当天是否已签到/已派猫。
  4. 失败隔离：猫猫流程失败不影响签到结论；退出码只反映签到结果。
  5. 脱敏：所有日志/摘要/落盘的原始响应中的 token 均替换为 ***REDACTED***。

用法：
  python3 scripts/auto_checkin.py [--config PATH] [--state PATH] [--dry-run]

环境变量：
  CHECKIN_CONFIG   JSON 字符串（优先），或 --config 指向的 JSON 文件
  ACCESS_TOKEN     访问凭证（必需）
  FEISHU_WEBHOOK   飞书群机器人 webhook（可选）
  TZ               时区，默认 Asia/Shanghai
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo(os.environ.get("TZ", "Asia/Shanghai"))
except Exception:  # pragma: no cover
    LOCAL_TZ = timezone(timedelta(hours=8))

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "config.example.json"
DEFAULT_STATE = ROOT / "state" / "checkin-state.json"
ARTIFACT_DIR = ROOT / "artifacts"
REDACTED = "***REDACTED***"
WEBHOOK_PREFIX = "https://open.feishu.cn/open-apis/bot/v2/hook/"


# ---------- 工具 ----------

def now_local() -> datetime:
    return datetime.now(LOCAL_TZ)


def today_str() -> str:
    return now_local().date().isoformat()


def get_path(obj: Any, path: str, default: Any = None) -> Any:
    """按 'a.b.0.c' 点号路径取值，无外部依赖。"""
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part, default)
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return default
        else:
            return default
        if cur is default:
            return default
    return cur


def redact(text: str, token: str) -> str:
    if token:
        text = text.replace(token, REDACTED)
        for variant in (urllib.parse.quote(token, safe=""), urllib.parse.quote_plus(token)):
            if variant and variant != token:
                text = text.replace(variant, REDACTED)
    text = re.sub(
        r'(?i)(authorization|token|cookie|access[_-]?key|secret)[":=\s]+[A-Za-z0-9._\-+/=]{8,}',
        r"\1=" + REDACTED,
        text,
    )
    return text


def is_success(response: Any, rule: dict) -> bool:
    """按配置规则判定业务成功；无规则时只要 HTTP 2xx 即为成功。"""
    if not rule:
        return True
    path = rule.get("path")
    value = get_path(response, path) if path else None
    allowed = rule.get("equals")
    if allowed is not None:
        values = allowed if isinstance(allowed, list) else [allowed]
        return value in values
    contains = rule.get("contains")
    if contains is not None:
        return str(contains) in str(value)
    return True


# ---------- 配置与状态 ----------

def load_config(path: Path) -> dict:
    raw = os.environ.get("CHECKIN_CONFIG", "").strip()
    if raw:
        config = json.loads(raw)
    else:
        config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("CHECKIN_CONFIG 必须是 JSON 对象")
    if "endpoints" not in config or not isinstance(config["endpoints"], dict):
        raise ValueError("配置缺少 endpoints 对象")
    return config


def load_state(path: Path) -> dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (ValueError, OSError):
            pass
    return {"checkin_date": "", "cat_dispatch_date": "", "history": []}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state.setdefault("history", [])
    state["history"] = state["history"][-60:]
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def save_artifacts(responses: list[dict], token: str) -> str:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    safe = [{k: redact(str(v), token) if isinstance(v, (str, dict, list)) else v
             for k, v in item.items()} for item in responses]
    path = ARTIFACT_DIR / f"responses-{today_str()}.json"
    path.write_text(json.dumps(safe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(path.relative_to(ROOT))


# ---------- HTTP ----------

def call_endpoint(config: dict, name: str, token: str, overrides: dict | None = None) -> dict:
    """调用单个端点；带重试。返回 {ok, status, data, raw, error}。"""
    endpoints = config["endpoints"]
    if name not in endpoints:
        return {"ok": False, "status": None, "data": None, "raw": "", "error": f"未配置端点 {name}"}

    ep = dict(endpoints[name])
    if overrides:
        ep.update(overrides)

    base = config.get("base_url", "").rstrip("/")
    path = ep.get("path", "")
    url = path if path.startswith(("http://", "https://")) else base + "/" + path.lstrip("/")

    method = str(ep.get("method", "GET")).upper()
    headers: dict[str, str] = {str(k): str(v) for k, v in (ep.get("headers") or {}).items()}

    auth = config.get("auth") or {}
    header_name = auth.get("header")
    if header_name and token:
        headers[header_name] = f"{auth.get('prefix', '')}{token}"

    body = None
    if "body" in ep and ep["body"] is not None:
        body = json.dumps(ep["body"], ensure_ascii=False).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")

    retry = config.get("retry") or {}
    attempts = int(retry.get("attempts", 3))
    delay = float(retry.get("delay_seconds", 2))
    timeout = float(retry.get("timeout_seconds", 20))

    last: dict = {"ok": False, "status": None, "data": None, "raw": "", "error": ""}
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(url, data=body, headers=headers, method=method)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = response.status
                raw = response.read().decode("utf-8", "replace")
            try:
                data = json.loads(raw)
            except ValueError:
                data = {"raw": raw}
            ok = 200 <= status < 300 and is_success(data, ep.get("success"))
            return {"ok": ok, "status": status, "data": data, "raw": raw, "error": ""}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            last = {"ok": False, "status": exc.code, "data": None, "raw": raw,
                    "error": f"HTTP {exc.code}"}
        except Exception as exc:  # noqa: BLE001 - 云端运行需捕获所有网络/解析异常
            last = {"ok": False, "status": None, "data": None, "raw": "",
                    "error": f"{type(exc).__name__}: {exc}"}
        if attempt < attempts:
            time.sleep(delay)

    last["error"] = f"{last['error']}（重试 {attempts} 次后失败）"
    return last


# ---------- 业务流程 ----------

def run_flow(config: dict, token: str, state: dict) -> tuple[dict, list[dict]]:
    responses: list[dict] = []
    result: dict[str, Any] = {
        "date": today_str(),
        "checkin": "skipped",
        "checkin_points": None,
        "balance_before": None,
        "balance_after": None,
        "cat_collect": "skipped",
        "cat_collect_points": None,
        "cat_dispatch": "skipped",
        "cat_detail": "",
        "notes": [],
    }

    resp_map = config.get("response") or {}
    balance_path = resp_map.get("balance_path", "data.points")
    points_path = resp_map.get("points_path", "data.points")

    balance_ep = config["endpoints"].get("balance")
    if balance_ep:
        r = call_endpoint(config, "balance", token)
        responses.append({"step": "balance", **{k: r[k] for k in ("status", "raw", "error")}})
        if r["ok"]:
            result["balance_before"] = get_path(r["data"], balance_path)
        else:
            result["notes"].append(f"余额查询失败（不影响签到）：{r['error']}")

    # --- 签到（决定整体结论） ---
    if state.get("checkin_date") == result["date"]:
        result["checkin"] = "already_done"
        result["notes"].append("今日已签到，按幂等规则跳过")
    else:
        r = call_endpoint(config, "checkin", token)
        responses.append({"step": "checkin", **{k: r[k] for k in ("status", "raw", "error")}})
        result["checkin"] = "success" if r["ok"] else "failed"
        if r["ok"]:
            state["checkin_date"] = result["date"]
            result["checkin_points"] = get_path(r["data"], points_path,
                                                get_path(r["data"], "data.points"))
        else:
            result["notes"].append(f"签到失败：{r['error']}")

    # --- 猫猫（失败隔离，不影响签到结论） ---
    try:
        run_cat_flow(config, token, state, result, responses, points_path)
    except Exception as exc:  # noqa: BLE001
        result["notes"].append(f"猫猫流程异常（不影响签到结论）：{type(exc).__name__}: {exc}")
        result["cat_collect"] = "error"
        result["cat_dispatch"] = "error"

    if balance_ep and result["checkin"] in ("success", "already_done"):
        r = call_endpoint(config, "balance", token)
        responses.append({"step": "balance_after", **{k: r[k] for k in ("status", "raw", "error")}})
        if r["ok"]:
            result["balance_after"] = get_path(r["data"], balance_path)

    return result, responses


def run_cat_flow(config: dict, token: str, state: dict, result: dict,
                 responses: list[dict], points_path: str) -> None:
    cats = config["endpoints"].get("cat_status")
    can_collect, can_dispatch = True, True

    if cats:
        r = call_endpoint(config, "cat_status", token)
        responses.append({"step": "cat_status", **{k: r[k] for k in ("status", "raw", "error")}})
        if r["ok"]:
            cmap = config.get("response") or {}
            collect_path = cmap.get("cat_can_collect_path", "data.can_collect")
            dispatch_path = cmap.get("cat_can_dispatch_path", "data.can_dispatch")
            can_collect = bool(get_path(r["data"], collect_path, True))
            can_dispatch = bool(get_path(r["data"], dispatch_path, True))
            result["cat_detail"] = str(get_path(r["data"], cmap.get("cat_detail_path", "data.cat"), ""))
        else:
            result["notes"].append(f"猫猫状态查询失败（继续尝试）：{r['error']}")

    # 先收已到家的旅行积分
    if config["endpoints"].get("cat_collect") and can_collect:
        r = call_endpoint(config, "cat_collect", token)
        responses.append({"step": "cat_collect", **{k: r[k] for k in ("status", "raw", "error")}})
        result["cat_collect"] = "success" if r["ok"] else "failed"
        if r["ok"]:
            result["cat_collect_points"] = get_path(r["data"], points_path,
                                                    get_path(r["data"], "data.points"))
        else:
            result["notes"].append(f"收取猫猫积分失败（不影响签到结论）：{r['error']}")

    # 再判断是否派新一趟（当日幂等）
    if not config["endpoints"].get("cat_dispatch"):
        return
    if state.get("cat_dispatch_date") == result["date"]:
        result["cat_dispatch"] = "already_done"
        result["notes"].append("今日已派猫，按幂等规则跳过")
        return
    if not can_dispatch:
        result["cat_dispatch"] = "not_ready"
        result["notes"].append("猫猫尚未到家或不可派，跳过")
        return

    r = call_endpoint(config, "cat_dispatch", token)
    responses.append({"step": "cat_dispatch", **{k: r[k] for k in ("status", "raw", "error")}})
    result["cat_dispatch"] = "success" if r["ok"] else "failed"
    if r["ok"]:
        state["cat_dispatch_date"] = result["date"]
    else:
        result["notes"].append(f"派猫失败（不影响签到结论）：{r['error']}")


# ---------- 通知 ----------

def build_message(result: dict, state: dict) -> str:
    checkin_cn = {
        "success": "✅ 签到成功", "already_done": "✅ 今日已签到（跳过）",
        "failed": "❌ 签到失败", "skipped": "⏭ 未配置签到端点",
    }.get(result["checkin"], result["checkin"])
    cat_collect_cn = {
        "success": "✅ 已收取", "failed": "❌ 收取失败",
        "skipped": "⏭ 无需收取", "error": "⚠️ 异常",
    }.get(result["cat_collect"], result["cat_collect"])
    cat_dispatch_cn = {
        "success": "✅ 已派出", "already_done": "✅ 今日已派（跳过）",
        "failed": "❌ 派出失败", "not_ready": "⏭ 未到家/不可派",
        "skipped": "⏭ 未配置", "error": "⚠️ 异常",
    }.get(result["cat_dispatch"], result["cat_dispatch"])

    overall = "✅ 成功" if result["checkin"] in ("success", "already_done") else "❌ 失败"
    lines = [
        f"🎯 云端签到报告 · {result['date']}",
        f"【签到】{checkin_cn}" + (f"　本次 +{result['checkin_points']}" if result["checkin_points"] is not None else ""),
    ]
    if result["balance_before"] is not None:
        lines.append(f"　签到前余额：{result['balance_before']}")
    if result["balance_after"] is not None:
        lines.append(f"　签到后余额：{result['balance_after']}")
    lines.append(f"【猫猫】收取 {cat_collect_cn}" +
                 (f"（+{result['cat_collect_points']}）" if result["cat_collect_points"] is not None else ""))
    lines.append(f"【猫猫】派送 {cat_dispatch_cn}")
    if result["cat_detail"]:
        lines.append(f"　状态：{result['cat_detail']}")
    lines.append(f"【结论】{overall}（猫猫部分失败不影响签到结论）")
    for note in result["notes"]:
        lines.append(f"　· {note}")
    lines.append("领取动作由配置驱动，凭证仅存于仓库 Secret；原始响应已脱敏落盘。")
    return "\n".join(lines)


def push_feishu(text: str) -> str:
    hook = os.environ.get("FEISHU_WEBHOOK", "").strip()
    if not hook:
        return "未配置 FEISHU_WEBHOOK，仅本地输出"
    if not hook.startswith(WEBHOOK_PREFIX):
        return "FEISHU_WEBHOOK 非飞书机器人地址，拒绝发送"
    payload = json.dumps({"msg_type": "text", "content": {"text": text}}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(hook, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = json.loads(response.read().decode("utf-8", "replace"))
        if body.get("code", -1) == 0 or body.get("StatusCode", -1) == 0:
            return "飞书推送成功"
        return f"飞书返回异常：{str(body)[:120]}"
    except Exception as exc:  # noqa: BLE001
        return f"飞书推送失败：{type(exc).__name__}"


# ---------- 主流程 ----------

def main() -> int:
    parser = argparse.ArgumentParser(description="通用云端签到执行器")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--dry-run", action="store_true", help="仅加载配置与状态，不发起请求")
    args = parser.parse_args()

    token = os.environ.get("ACCESS_TOKEN", "").strip()
    if not token and not args.dry_run:
        print("缺少 ACCESS_TOKEN（请在仓库 Secret 中配置）", file=sys.stderr)
        return 2

    try:
        config = load_config(args.config)
    except (ValueError, OSError) as exc:
        print(f"配置加载失败：{exc}", file=sys.stderr)
        return 2

    state = load_state(args.state)
    if args.dry_run:
        print(json.dumps({"config_ok": True, "endpoints": list(config["endpoints"]),
                          "state": state}, ensure_ascii=False, indent=2))
        return 0

    result, responses = run_flow(config, token, state)
    save_state(args.state, state)
    artifact = save_artifacts(responses, token)
    message = build_message(result, state)
    print(message)
    print(f"\n原始响应（脱敏）：{artifact}")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("```text\n" + message + "\n```\n")
            handle.write(f"\n原始响应（脱敏）：`{artifact}`\n")

    print(push_feishu(message))
    return 0 if result["checkin"] in ("success", "already_done") else 1


if __name__ == "__main__":
    raise SystemExit(main())
