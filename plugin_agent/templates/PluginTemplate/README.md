# __PLUGIN_NAME__

__PLUGIN_DESCRIPTION__

## 配置

复制 `config.example.json` 为 `config.json` 后按现场修改（冒烟与交付默认读取 `config.example.json`）。

| 字段 | 说明 |
|---|---|
| `usp_base_url` | USP 网关地址，如 `http://<usp-host>` |
| `usp_token` | 可选，Bearer Token |
| `http_timeout_seconds` | HTTP 超时（秒） |
| `poll_interval_seconds` | 轮询间隔（秒） |

## 运行

```bash
python plugin.py --config config.json --once      # 跑一轮
python plugin.py --config config.json --cycles 3  # 跑三轮
python plugin.py --config config.json             # 常驻循环
```

## 规则说明

（待补充：业务规则、触发条件、幂等策略、假设）

## 使用的接口

（待补充：接口目录 id 与用途）
