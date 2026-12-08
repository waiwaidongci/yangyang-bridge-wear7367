# 钢桥伸缩缝磨耗估计

岭川市政桥务巡检组的纯后端工作流。根据过车计数、伸缩量、积水小时和上次换缝日龄估计巡检间隔内的磨耗量。交接样点预测、树林离散度和需人工量尺的优先列表。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            钢桥伸缩缝磨耗估计的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数，含按 id 规范化逻辑
│   │   │   ├── algorithm.py   实现随机森林回归（拟合前规范化，保证乱序重录结果一致）
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务、交接和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询、结果审核和交接接口
│   │   ├── schemas/           校验数据集、计算任务和交接的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── tests/                 内嵌 PostgreSQL 与 fakeredis 的端到端测试（不打进运行镜像）
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18240/healthz
curl --fail http://127.0.0.1:18240/api/workflow
```

直接访问 API 使用端口 19240，通过网关使用 18240，PostgreSQL 映射至 17740。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `bridge-joint-w18.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-bridge-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/joint-surveys` 定位 `bridge-joint-w18.csv`。自有批次通过 `POST /api/joint-surveys` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/joint-surveys/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 随机森林回归 指标 `holdout_mae`。门槛为 ≤ 2.5，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。**批准即发布交接**：系统为该批次生成唯一的当前交接（handoff）。对同一批次再次批准另一运行时，旧交接在同一事务内被撤回（withdrawn），系统始终只保留一份当前交接；被撤回的交接仍留在审计中，但不能再被发布引用（`release` 返回 `409 handoff_withdrawn`）。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。只有当前交接对应的运行可以发布。

### 重录、重试与交接不变性

- **乱序重录即同一批次**：校验和按观测 `id` 规范化后计算，随机森林在拟合前同样按 `id` 排序。同一批 180 条观测无论以何种顺序重新录入，都得到相同的批次 ID、相同的 SHA-256、相同的 `holdout_mae` 和相同的人工量尺候单（不会再从 19 条变成 18 条）。重录不会覆盖或丢失原录单，仅追加一条 `dataset.rerecorded` 审计。
- **重试结论稳定**：算法的随机种子固定且输入已规范化，重复计算产生逐字节一致的结果。
- **按批号查整批**：`GET /api/joint-surveys/{id}/records` 一次主键查询返回该批全部原始记录（含重录后的 180 条），实测毫秒级返回，满足整批 5 秒以内的要求。`GET /api/joint-surveys?name=<名称>` 支持按名称精确查批号。
- **唯一当前交接**：每批至多一条 `current` 交接，由部分唯一索引 `handoffs_one_current` 兜底。`GET /api/joint-surveys/{id}/handoff` 取当前交接，`GET /api/joint-surveys/{id}/handoff/history`（审核员）查看当前与撤回历史，`GET /api/handoffs/{id}` 按交接号查阅。

登录请求样例

```bash
curl --fail http://127.0.0.1:18240/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-bridge-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容（含乱序重录）返回同一批次 ID。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `axles` | 100–50000 |
| `travel_mm` | 0–60 |
| `wet_hours` | 0–300 |
| `age_days` | 1–2500 |
| `wear_mm` | 0–35 |

调优字段为 `trees`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
