# 葶芽苗圃·育苗穴盘起苗损耗预估

分苗种交接预计补苗数量和备用池额度不足的穴盘，复核后签发实际补苗。

葶芽苗圃起苗组 · 11 人，每周把土球完整的幼苗移到周转盆。育苗工记录托盘穴深、基质含水、根团紧实度和脱盘保温时长。起苗组原按相同损耗预配补苗，总量看似够而高风险穴盘常短苗。

- 湿度变化对松散根团影响明显，线性外推偏差大。
- 不同播种批不能作为同一份留出。
- 仅按总数备苗无法决定哪种规格先用备用盘。

**上游** 穴盘号、作物、播种批分区、待起苗数、基质湿度、根团紧实度与历史实测损耗。

**下游** 分苗种交接预计补苗数量和备用池额度不足的穴盘，复核后签发实际补苗。

## 业务接口

| 模块 | 接口 |
|---|---|
| 穴盘起苗表 | `GET /api/datasets` 查询，`POST /api/datasets` 按内容哈希登记 CSV |
| 损耗估算任务 | `POST /api/runs` 提交异步计算，`GET /api/runs/{id}` 读取状态、结果和指标 |
| 按盘补苗预测 | `GET /api/domain/transplant-reserves/{run_id}` 提供下游结构化数据（含每盘/每半盘回读 `trays`），`GET /api/runs/{id}/csv` 导出明细 |
| 按苗种备苗单 | `POST /api/runs/{id}/review` 复核签发（支持同单分批/并发合并），`GET /api/runs/{id}/handoff.csv` 导出已签发项目 |
| 半盘签发台账 | `POST /api/runs/{id}/issues`（或 `/api/domain/transplant-reserves/{id}/issue`）签发单条半盘承诺，`GET /api/runs/{id}/issues` 回读 |
| 审计 | `GET /api/audit` 读取导入、计算、签发、退回记录 |

## 模型与输入

**直方图梯度提升计数均值与保守补苗配额**

以训练穴盘的每苗损耗率为目标，在样本权重使用穴盘苗数，采用 HistGradientBoostingRegressor。留出批比较预测损耗数 MAE 与按总体历史损耗率的基线。以正向残差 80% 经验分位增加风险缓冲；按实际预计缺苗比例排序，从备用池以整株分配，缺额列待补。

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `sample_id` | 记录编号 | text |
| `split` | 用途 | 训练 / 留出 / 待处理 |
| `batch` | 播种批号 | text |
| `crop` | 苗种 | 鼠尾草 / 矮牵牛 / 百日菊 |
| `plants` | 待起株数 | 8–128 |
| `depth` | 孔穴深度 mm | 10–100 |
| `moisture` | 基质相对湿度 | 0–100 |
| `root` | 根团紧实度 | 0–1 |
| `minutes` | 移出保温时长 min | 0–120 |
| `loss` | 实测损耗株数 | 0–128 · 可空 |

运行参数 `reserve` 默认 24，范围 1–150。按待补比例顺序分配，未覆盖部分送班长补排。

数据不足或输入口径不成立时，任务返回 `failed` 及诊断信息。演示使用固定种子；可用数据版本 SHA-256、运行参数与依赖版本复现。

## 半盘交接（下月口径）

同一整盘拆成两条半盘记录后，CSV 在原 10 列之后追加两个可选列：

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `tray_id` | 整盘编号，同一盘的两条半盘共用 | text，≤120 字符 |
| `half_no` | 半盘序号 `1`/`2`（也接受 `A`/`B`、`H1`/`H2`、`甲`/`乙`） | text，≤16 字符 |

两列留空、且记录编号没有半盘后缀（如 `TY-P05-A`、`TY-P05-2`、`TRAY-0001_H2`）时仍按整盘处理，旧版 10 列 CSV 的估算数值与历史版本逐位一致。解析器同时接受旧版 10 列表头、12 列规范表头，以及 `盘号`/`半盘序号` 等别名表头；每份数据上限 20,000 条记录（5,000 盘 × 2 半盘，另含训练/留出队列）。

校准与容差（`backend/src/business/half_tray.py`、`backend/src/business/handoff.py`）：

- 两条半盘按 `(播种批 batch, tray_id)` 归为一个整盘组；模型评分时半盘的 `plants` 特征取整盘总株数，使等价半盘与整盘落在同一评分尺度。
- 风险缓冲（正向残差 80% 分位，单位：株/整盘）与向上取整只在整盘层计一次；整盘配额再按预测损耗权重以最大余数法分摊到两条半盘，分摊合计严格等于整盘配额。
- 同一播种批、同一苗种下，测量相同整盘与等价两半的补苗总量相差不超过 2 株；典型低损耗盘由朴素逐半盘口径的 3 株虚增为 6 株，校准后回到 3 株。迟到的第二条半盘补入后重新导入并计算，差额仍在 2 株以内。
- 备用池按整盘层面的 `计划补苗/整盘株数` 比例排序分配，避免半盘株数减半后比例虚高、低损耗盘多占备用苗。

回读与并发签发：

- `GET /api/domain/transplant-reserves/{run_id}` 在原 `rows`、`crop_orders` 之外返回 `trays`：每个整盘的 `needed/allocated/committed`、`commitment_gap/within_tolerance` 与 `halves[]`（每条半盘的 `sample_id`、`half_no`、`plants`、`predicted`、`needed`、`allocated`、`committed`），以及按整盘判定的 `commitment_summary`。
- `POST /api/runs/{run_id}/issues`（等价路径 `/api/domain/transplant-reserves/{run_id}/issue`）由复核员签发单条记录承诺，请求体 `{"sample_id": "...", "plants": 可选}`，缺省取结果中的 `allocated`；同一记录重复提交幂等。同一整盘两个半盘并发签发时，服务端用 PostgreSQL 事务级咨询锁按整盘串行化，校验两半合计承诺不超过整盘补苗 +2 株；`GET /api/runs/{run_id}/issues` 回读承诺台账。
- 原 `POST /api/runs/{run_id}/review` 支持同一计算单分批/并发签审：样本合并去重，`approve` 时按结果 `allocated` 写入同一张承诺台账（`tray_issues` 表，`(run_id, sample_id)` 唯一）。

5,000 盘（10,000 条半盘记录加训练/留出）导入并估算的独立进程峰值内存约 161 MiB，低于 256 MiB 上限：

```bash
cd backend
python -m scripts.bench_half_memory --trays 5000
# 输出 BENCH_OK 与「峰值内存 ... MiB（上限 256 MiB）」
python -m pytest -q   # 16 项：归组/分摊/3→6 校准/迟到补入/HTTP 全流程/内存基准
```

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19530/healthz
```

API `http://127.0.0.1:19530`，OpenAPI 入口 `/docs`，数据库端口 `18030`（loopback）。
网关、FastAPI、计算 worker、PostgreSQL 16、Redis 均由 Compose 管理。SQLAlchemy 负责持久化，scikit-learn/NumPy 与 SciPy 用于计算。

默认演示账号的邮箱为 `analyst@demo.local`、`reviewer@demo.local` 和 `viewer@demo.local`，统一密码 `Yangfan-demo-2026`。

| 角色 | 权限 |
|---|---|
| 分析员 `analyst` | 导入 CSV、提交计算、读取结果与导出 |
| 复核员 `reviewer` | 检查业务结果、签发或退回复核 |
| 观察员 `viewer` | 读取数据、计算、交接与审计 |

```bash
curl -fsS http://127.0.0.1:19530/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}'
```

携带返回的 `token`，以 `Authorization: Bearer <token>` 访问业务接口。

## 演示班次

种子数据 `葶芽苗圃_transplant-reserves_2026-11-29.csv` 的文件可从数据版本接口导出。

1. 06:45 交出 葶芽苗圃_transplant-reserves_2026-11-29.csv 与昨日损耗。
2. 06:55 区分播种训练批、盲测批与今晨待起盘。
3. 07:05 输入 24 株备用苗。
4. 07:07 查看留出 MAE 和残差缓冲。
5. 07:15 核对高损耗盘和未覆盖苗数。
6. 07:25 按苗种签发补苗计划。

## 维护

- 在容器内重播 seed，执行 `docker compose exec -T backend python -m scripts.seed_demo`。同内容只登记一次。
- 本地开发可安装 `backend/requirements.txt`，进入 `backend/` 后为 API 与 worker 设置相同的数据库和 Redis 连接，再分别运行 `uvicorn src.main:app` 和 `python -m src.worker`。
- `backend/src/business` 存放数据生成、核心算法和业务交接，`models/routes/services` 管理存储、认证、任务和复核，`scripts/seed_demo.py` 与 `migrations` 负责初始化。
- `BACKEND_PORT`、`DB_PORT` 控制本机端口，`SEED_DEMO` 控制启动演示数据，`DB_PASSWORD` 和 `JWT_SECRET` 配置连接与签名。部署时使用独立签名密钥及数据库密码，并关闭演示数据。
- `Role`、`Stage`、`Decision` 位于 `src/constants/workflow.py`，用于 JWT、运行响应和复核接口。
- 停止本项目用 `docker compose down`，保留数据库与计算产物命名卷。

本项目采用 MIT 许可，详见 LICENSE。
