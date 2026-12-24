# RouteShift Regression

RouteShift 的独立配送调度回归测试工具。使用固定场景验证骑手事故上报、关键信息补齐、交接指令和回执处理。Web 端提供运行配置、进度、结果与失败事件时间轴，桌面端提供地图回放。

## 快速开始

准备 Python 3.10+ 和 Docker Compose。在仓库根目录启动 MySQL 和 HTTP 服务。

```powershell
python -m pip install -r requirements.txt
docker compose -f code_local/compose.regression.yml up -d --wait
python -m uvicorn code_local.regression_api:app --host 127.0.0.1 --port 8000
```

### Web 回归台

服务启动后打开 [Web 回归台](http://127.0.0.1:8000/web/)。

1. 保持「全部用例」和「离线规则」，点击「执行回归」。离线规则模式无需模型 API 密钥。
2. 选「明确上报」，勾选「模拟丢失交接回执」后再次执行。点击失败行的「查看详情」，时间轴会高亮断言对应的事件。选择其他事件可查看上下文，并展开「原始事件 JSON」检查字段。
3. 从「运行历史」选择批次，查看该批次已保存的结果。

页面由 FastAPI 在 `/web/` 提供，使用 HTML、CSS 和 Fetch。提交运行后按运行 ID 轮询结果，批次结束后停止轮询。

### PyQt6 桌面端

在另一终端打开测试窗口。

```powershell
python -m code_local.regression_ui
```

1. 选择「全部用例」和「离线规则」，点击「执行回归」。离线规则模式无需模型 API 密钥。
2. 选择「明确上报」并勾选「模拟丢失交接回执」。再次运行后，结果表会显示交接没有完成的断言失败。
3. 双击失败行查看地图和事件回放。通过「刷新历史」和「打开历史」查看已保存的执行记录。

MySQL 开发容器默认监听 `127.0.0.1:13307`。使用已有 MySQL 时，创建数据库，然后通过 `ROUTESHIFT_MYSQL_HOST`、`ROUTESHIFT_MYSQL_PORT`、`ROUTESHIFT_MYSQL_USER`、`ROUTESHIFT_MYSQL_PASSWORD` 和 `ROUTESHIFT_MYSQL_DATABASE` 配置服务。

## HTTP 接口

服务启动后可在 [本机 Swagger UI](http://127.0.0.1:8000/docs) 试调接口。

| 接口 | 用途 |
| --- | --- |
| `GET /cases` | 列出固定测试用例 |
| `POST /runs` | 提交批次并返回 HTTP 202 和运行 ID |
| `GET /runs` | 查看历史运行 |
| `GET /runs/{run_id}` | 查看批次状态、用例断言和失败原因 |
| `GET /runs/{run_id}/cases/{case_id}?rag=true` | 获取指定 RAG 配置的用例回放 |

## 模型对照

同一场景支持离线规则和豆包模式。RAG 可开启、关闭或配对运行，配对模式会分别记录有检索和无检索的结果。使用豆包模式时，安装 `openai`，并通过环境变量或仓库根目录中的本地 `.env` 设置 `LLM_API_KEY`、`LLM_BASE_URL` 和 `LLM_MODEL_ID`。基础地址使用方舟 API 的 `/api/v3` 路径。

## 运行测试

```powershell
python -m unittest code_local.test_incident_agent code_local.test_regression_api
```

HTTP 契约测试使用内存存储，可在未启动 MySQL 和模型服务时运行。

仿真场景和回放组件源自 [RouteShift](https://github.com/DengchengHu/route-shift)。
