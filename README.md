# Buddy Points Guard · 云端签到仓库

**接口可配置的通用签到框架**：GitHub Actions 定时运行，从仓库 Secret 读取接口配置与凭证，完成签到 → 收取猫猫旅行积分 → 派出猫猫，并把签到结果与猫猫状态分开展示推送到飞书。关机也能跑。

> 脚本**不内置任何平台的接口地址、端点名或凭证**；全部由你抓包后填入 Secret。凭证只存 Secret，不进仓库、不进日志（自动脱敏）。
>
> 风险提示（如实告知，不代你决定）：自动化签到可能违反平台服务协议，账号风险由配置者自行承担。本仓库只提供通用执行框架，不对具体平台的合规性背书。

---

## 目录

- [一、它做什么](#一它做什么)
- [二、配置（只需填 3 个 Secret）](#二配置只需填-3-个-secret)
- [三、如何抓包得到 CHECKIN_CONFIG](#三如何抓包得到-checkin_config)
- [四、派猫流程与幂等规则](#四派猫流程与幂等规则)
- [五、手动触发与本地测试](#五手动触发与本地测试)
- [六、验收标准](#六验收标准)
- [七、两套工作流的关系](#七两套工作流的关系)

---

## 一、它做什么

| 步骤 | 行为 | 失败影响 |
|---|---|---|
| 1. 余额查询 | 记录签到前积分 | 不影响签到 |
| 2. 签到 | 调用配置的签到端点 | **决定整体成功/失败** |
| 3. 猫猫状态 | 判断是否可收积分、是否可派 | 不影响签到 |
| 4. 收积分 | 领取已到家旅行的积分 | 不影响签到 |
| 5. 派猫 | 派出新一趟（当日幂等） | 不影响签到 |
| 6. 余额复查 | 记录签到后积分 | 不影响签到 |
| 7. 飞书推送 | 签到与猫猫分栏展示 | 不影响退出码 |

**退出码只看签到**：签到成功（或当日已签）即 `0`，猫猫全挂仍是 `0`。这对应原文的验收要求「猫猫部分失败不得影响签到结论」。

**幂等**：`state/checkin-state.json` 记录 `checkin_date` 与 `cat_dispatch_date`。同日再次运行自动跳过签到与派猫。

**凭证安全**：
- token 只来自 Secret `ACCESS_TOKEN`，脚本里无默认值。
- 所有日志、Job Summary、落盘的原始响应中 token 都被替换为 `***REDACTED***`（含 URL 编码变体）。
- 原始响应脱敏后写入 `artifacts/responses-YYYY-MM-DD.json`，作验收证据。

---

## 二、配置（只需填 3 个 Secret）

仓库 → **Settings → Secrets and variables → Actions → New repository secret**：

| Secret | 必需 | 内容 |
|---|---|---|
| `CHECKIN_CONFIG` | ✅ | 接口配置 JSON（见第三节），一行字符串 |
| `ACCESS_TOKEN` | ✅ | 你的访问凭证（明文只出现在 Secret 里） |
| `FEISHU_WEBHOOK` | 可选 | 飞书群自定义机器人 webhook 地址；不填则只在 Actions Summary 输出 |

填完即可。工作流每天北京时间 09:00 自动运行。

**没有 Secret 时**：`CHECKIN_CONFIG` 会 fallback 到仓库内 `config/config.example.json`（占位地址，会请求失败），`ACCESS_TOKEN` 缺失则直接退出码 2。所以必须先配 Secret。

**已提取的真实接口**：`config/config.workbuddy.json` 已按 WorkBuddy 5.12.3 客户端静态资源 + 运行日志实测域名写好：
- `base_url`: `https://www.workbuddy.cn`
- 签到：`POST /v2/billing/meter/daily-checkin`
- 余额：`POST /v2/billing/meter/get-user-resource-summary`
- 已带 `X-User-Id` 头；`Authorization: Bearer` 由 `ACCESS_TOKEN` 自动注入

猫猫接口在该版本客户端静态资源中未出现，因此该文件不含猫猫端点——脚本会**安全跳过猫猫步骤**，不影响签到结论。把该文件内容粘进 `CHECKIN_CONFIG` 即可。

---

## 三、如何抓包得到 CHECKIN_CONFIG

1. 在电脑端登录目标客户端，打开开发者工具或抓包工具（Fiddler / Charles / mitmproxy / 浏览器 DevTools Network）。
2. 手动完成一次签到、收猫积分、派猫，记录每个请求的：
   - 完整 URL（拆成 `base_url` + `path`）
   - HTTP 方法（GET / POST）
   - 请求头里的认证方式（`Authorization: Bearer xxx` → `auth.header = "Authorization"`, `auth.prefix = "Bearer "`）
   - 请求体 JSON（如派猫时长）
   - 响应 JSON 里的成功标志字段（如 `code: 0`）与积分字段（如 `data.points`）
3. 按下面的结构拼成 JSON，粘进 `CHECKIN_CONFIG`：

```json
{
  "base_url": "https://api.example.com",
  "auth": { "header": "Authorization", "prefix": "Bearer " },
  "retry": { "attempts": 3, "delay_seconds": 2, "timeout_seconds": 20 },
  "endpoints": {
    "balance":      { "method": "GET",  "path": "/api/user/points",   "success": {"path":"code","equals":[0,200]} },
    "checkin":      { "method": "POST", "path": "/api/checkin",       "body": {},            "success": {"path":"code","equals":[0,200]} },
    "cat_status":   { "method": "GET",  "path": "/api/cat/status",    "success": {"path":"code","equals":[0,200]} },
    "cat_collect":  { "method": "POST", "path": "/api/cat/collect",   "body": {},            "success": {"path":"code","equals":[0,200]} },
    "cat_dispatch": { "method": "POST", "path": "/api/cat/dispatch",  "body": {"hours":4},   "success": {"path":"code","equals":[0,200]} }
  },
  "response": {
    "balance_path": "data.points",
    "points_path": "data.points",
    "cat_can_collect_path": "data.can_collect",
    "cat_can_dispatch_path": "data.can_dispatch",
    "cat_detail_path": "data.cat.status"
  }
}
```

**字段说明**：
- `endpoints`：五个步骤名固定（`balance`/`checkin`/`cat_status`/`cat_collect`/`cat_dispatch`），不需要的步骤直接删掉即可。
- `success.path` + `equals`：响应里判断业务成功的字段与允许值；不填则 HTTP 2xx 即视为成功。
- `response.*_path`：点号路径，从响应 JSON 里取积分、猫猫状态。
- `path` 也可以写完整 `http(s)://...` URL，此时忽略 `base_url`。

**token 从哪来**：由你自己从客户端登录态获取并放进 `ACCESS_TOKEN` Secret。脚本不读取本地登录态、不解密任何凭证、不提供破解逻辑。

---

## 四、派猫流程与幂等规则

单次运行内严格按此顺序：

1. 查猫猫状态 → 得到 `can_collect`、`can_dispatch`
2. 若 `can_collect=true` → 调用 `cat_collect` 领取已到家积分
3. 若 `state.cat_dispatch_date != 今天` 且 `can_dispatch=true` → 调用 `cat_dispatch` 派新一趟
4. 成功后写入 state；同日再次运行跳过

飞书推送示例：

```
🎯 云端签到报告 · 2026-12-11
【签到】✅ 签到成功　本次 +100
　签到前余额：1000
　签到后余额：1108
【猫猫】收取 ✅ 已收取（+8）
【猫猫】派送 ✅ 已派出
【结论】✅ 成功（猫猫部分失败不影响签到结论）
```

---

## 五、手动触发与本地测试

**GitHub 手动跑**：Actions → 「云端签到 + 派猫（配置驱动）」→ Run workflow。勾选 `dry_run` 只校验配置、不发请求，适合配完 Secret 先验证。

**本地测试**（不碰真实账号）：

```bash
python3 tests/test_auto_checkin.py
```

该测试启动本地 mock HTTP 服务，覆盖：首次完整流程、同日幂等、token 脱敏、猫猫失败隔离。已全部通过。

**一键验收**（把上面的体检 + 测试 + 状态汇总压成一条命令；不读 token、不联网）：

```bash
python3 scripts/fast.py              # 全跑，输出 READY / NEEDS FIX
python3 scripts/fast.py --check      # 只体检配置
python3 scripts/fast.py --test       # 只跑 mock 测试
python3 scripts/fast.py --status     # 只看本地签到状态
python3 scripts/fast.py --emit-secret  # 输出一行 JSON，直接粘进 CHECKIN_CONFIG Secret
```

`--emit-secret` 只输出接口配置（来自 `config/config.workbuddy.json`），**不含任何凭证**。本地验收 6 步压到 1 步；真实云端验收仍需你配置 Secret 并在 Actions 手动触发一次。

---

## 六、验收标准

对应原文「完成一次成功运行，并附上脱敏后的原始接口返回内容」：

- [ ] 配好 `CHECKIN_CONFIG` / `ACCESS_TOKEN` / `FEISHU_WEBHOOK`
- [ ] 先手动 Run workflow 勾选 `dry_run`，确认配置能加载
- [ ] 再正常运行一次，签到结果 ✅、猫猫状态分栏显示
- [ ] Actions Artifacts 下载 `checkin-responses-<run_number>`，内含脱敏后的接口原始返回
- [ ] 飞书收到推送
- [ ] 同日再跑一次，确认幂等跳过

---

## 七、两套工作流的关系

| 工作流 | 作用 | 凭证 |
|---|---|---|
| `points-reminder.yml` | 合规提醒兜底：定时推「去客户端手动领」，打卡追踪 | 只需 `FEISHU_WEBHOOK` |
| `auto-checkin.yml` | 配置驱动的云端自动签到 + 派猫 | `CHECKIN_CONFIG` + `ACCESS_TOKEN` + `FEISHU_WEBHOOK` |

两者独立，互不影响。前者不需要 token；后者按你抓包配置的接口执行。

---

## License

MIT
