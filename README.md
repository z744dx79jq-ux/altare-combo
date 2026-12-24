# altare-combo: Sub-Store + 情报站 + 签到 单镜像

Altare Always Free 只有一个应用槽位,把三个服务塞进一个 Docker 镜像:

```
Altare HTTPS ──▶ :3001 (python main.py, PID1)
                   ├─ /intel*   ──▶ 情报站(本进程内)
                   ├─ /checkin* ──▶ 签到(本进程内)
                   └─ /*        ──▶ 127.0.0.1:13001 Sub-Store(node bundle,被监督/自动重启)
数据:/data/sub-store + /data/intel/intel.db + /data/checkin/history.jsonl
```

- 基础镜像 `xream/sub-store:latest`(Alpine + Node22 + `/opt/app/sub-store.bundle.js` + `/opt/app/frontend`),只加 `python3 tzdata`,零 pip 依赖。
- Sub-Store 以合并模式运行(`SUB_STORE_BACKEND_MERGE=true`),前端+后端同端口,和现在一样用 `?api=https://域名/秘密路径` 访问;秘密路径沿用现有 `SUB_STORE_FRONTEND_BACKEND_PATH`,订阅链接不变。
- 情报站:每天 `INTEL_HOUR`(默认 8 点,Asia/Shanghai)收集,启动时数据超过 20 小时也会补跑。
  - 来源:Hacker News(近48h,AI/LLM/free API)、GitHub Search(近7天新建、stars>100)、RSS(HN frontpage、MIT Tech Review、HN free 关键词),可用 `INTEL_FEEDS` JSON 覆盖 RSS 列表。
  - 按 URL 去重(去 utm 参数),关键词分类 🤖AI / ⭐GitHub / 🎁免费福利,保留 14 天。
  - 页面 `/intel/`,API `/intel/api/today.json`、`/intel/api/items?cat=ai|github|free&day=YYYY-MM-DD`,健康检查 `/intel/health`,手动刷新 `POST /intel/api/refresh`(设了 `INTEL_REFRESH_TOKEN` 时需带 `X-Token` 头)。
  - 可选 Telegram 推送:填 `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`,收集后发早报摘要。
- 签到:通用每日签到框架,部署后零 token 自运行。配置全走环境变量(**凭据只填 Altare Variables,不要写进代码/git**):
  - `CHECKIN_TASKS` JSON 数组:`[{"name":"example","url":"https://example.com/api/checkin","method":"POST","cookie":"session=...","headers":{"Authorization":"Bearer ..."},"body":{},"success_contains":"ok","already_contains":"already"}]`;字段:name/url 必填,method 默认 POST,cookie 转 Cookie 头,body 为 dict/list 时 JSON 编码,success_status/success_contains/fail_contains/already_contains 判成功,hour/minute 可覆盖全局时间。单任务也可用 `CHECKIN_URL`+`CHECKIN_COOKIE` 等快捷变量。
  - 每天 `CHECKIN_HOUR:CHECKIN_MINUTE`(默认 9:05,Asia/Shanghai)执行,启动时已过点且今日未签会补跑;失败同日最多重试 `CHECKIN_MAX_DAILY_ATTEMPTS`(默认 3)次、间隔 `CHECKIN_RETRY_INTERVAL_MIN`(默认 60)分钟,单次运行内重试 `CHECKIN_RETRIES`(默认 3)次。
  - 状态页 `/checkin/`(只显示任务名/域名/结果,不泄露 cookie/header/完整 URL),API `/checkin/api/status.json`,健康检查 `/checkin/health`,手动触发 `POST /checkin/api/run`(必须设 `CHECKIN_TOKEN` 并带 `X-Token` 头,不设则禁用);可选 `CHECKIN_PAGE_TOKEN` 给状态页加门。历史存 `/data/checkin/history.jsonl`。
- 异常重启:Sub-Store 子进程退出自动拉起(2s→60s 指数退避);情报收集单源失败不影响其他源;日志全部打到 stdout(Altare 日志页可见)。

## 本地测试

```bash
docker compose up --build
# http://127.0.0.1:3001/?api=http://127.0.0.1:3001/change-me-random-20chars
# http://127.0.0.1:3001/intel/
```
无 Docker 时可用桩测代理+情报站:`SUB_STORE_CMD="python3 tests/stub_substore.py" PORT=13099 python3 app/main.py`(已验证:健康检查、代理转发、真实收集 109 条、早报 JSON/页面均通)。

## 部署到 Altare(等确认后再做,不要直接动现有应用)

Altare Docker Apps 是拉取镜像部署(不现场 build Dockerfile),所以先把镜像推到 GHCR:

```bash
docker build -t ghcr.io/<你的GitHub用户名>/altare-combo:latest .
docker push ghcr.io/<你的GitHub用户名>/altare-combo:latest   # 包设为 public,或在 Altare 填 registry 登录
```

然后在 Altare 控制台改现有应用 `aarouz-sotre-ksnhxudgehd`(Settings → Image):

1. **先备份**:在现有 Sub-Store 里确认 Gist 备份已同步(数据迁移靠它兜底)。
2. Image 改为 `ghcr.io/<用户名>/altare-combo:latest`,Port 保持 `3001`。
3. Data folder 设为 `/data`(重新部署时保留;Sub-Store 数据落 `/data/sub-store`,情报站落 `/data/intel`)。
4. Variables:保留现有 `SUB_STORE_FRONTEND_BACKEND_PATH`(秘密路径,别改,否则订阅链接全变);按需加 `INTEL_HOUR`、`TELEGRAM_*`、`INTEL_REFRESH_TOKEN`。
5. 部署后验证:`https://aarouz-sotre-ksnhxudgehd.go.altare.global/intel/health` 返回 ok;Sub-Store 前端能开、订阅能拉;若 Sub-Store 数据为空,从 Gist 恢复。
6. 回滚:Image 改回 `xream/sub-store:latest` 重新部署即可(Altare 镜像安装失败也会自动用旧镜像启动)。

注意:Altare 镜像以非 root 用户、linux/amd64 运行,本项目不依赖 root;`/data` 不可写时自动回退 `/tmp/data`(重启丢数据,仅兜底)。免费档 4GiB/1.25核足够:Node + Python 合计常驻约 150MB。
