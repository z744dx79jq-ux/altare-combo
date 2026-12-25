# altare-combo: Sub-Store only

Altare Always Free 单应用槽位,只跑 Sub-Store(情报站与签到已于 2026-12-25 移除)。

```
Altare HTTPS ──▶ :3001 (python main.py, PID1, 纯代理/监督)
                   └─ /* ──▶ 127.0.0.1:13001 Sub-Store(node bundle,自动重启)
数据:/data/sub-store
```

- 基础镜像 `xream/sub-store:latest`,只加 `python3 tzdata`,零 pip 依赖。
- Sub-Store 合并模式运行,秘密路径沿用现有 `SUB_STORE_FRONTEND_BACKEND_PATH`,订阅链接不变。
- 健康检查 `GET /`。

本地桩测:`SUB_STORE_CMD="python3 tests/stub_substore.py" PORT=13099 python3 app/main.py`
