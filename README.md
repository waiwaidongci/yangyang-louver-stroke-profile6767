# 百叶扇行程曲线局部回放

白檐采光展厅四人道具维护组，维护展陈模型上手摇百叶扇的纯后端工作流。每次开合均录固定节拍的叶片角度。只比总时长容易漏掉中间停顿和角度回摆，整段并排回放难定位起始帧，多条重叠记录又耗尽台位。向台架组交接可疑窗口、正常参考窗口和需要回放的采样位置，按容量挑选跨行程的互不重叠片段。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18331/healthz
curl --fail http://127.0.0.1:18331/api/workflow
```

直接访问 API 使用端口 19331，通过网关使用 18331，PostgreSQL 映射至 17831。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `baiyan-louver-crank-P15.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-louver-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/louver-motion-samples` 定位 `baiyan-louver-crank-P15.csv`。自有批次通过 `POST /api/louver-motion-samples` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 跨行程矩阵剖面异常检测 指标 `holdout_p90_profile_distance`。门槛为 ≤ 0.40，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18331/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-louver-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/louver-stroke-replays?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

道具组定时拍摄手摇百叶扇的叶片角度。样本 `baiyan-louver-crank-P15.csv` 含 15 次完整行程，每次 12 帧，分属三个台架。审核获批后，领班按帧号回放异常块和最相似的其他完整行程片段。

按行程提取长度相同且帧号连续的滑动窗口，每窗去均值并除以标准差。矩阵剖面计算每窗到各参考窗的最短标准化欧氏距离，排除来自同一行程的参考以免相邻窗相似掩盖问题。离线留出以整次行程抽样。留出最近距离的 P90 是批次覆盖门槛，个别异常窗仍可随已审批批次交接。参考窗口先互相比较排除极端窗口，剩余参考再用于完整比对。超过参考窗口距离分位数与固定下限定义的门槛时进入复看。输出全批原 ID，第一个到最后一个完整窗口起点有分数，剩余尾帧为空。跨度尺度和平均位置被窗口标准化移除，回放仍可看到位置偏差的原始读数。常量窗以零向量参与比较。缺帧、重复帧、同一次行程有多台架标识、少于四条行程和整批近常量均失败。

`capacity` 计回放片段数。先按强度压掉同一行程交叉的窗口，再给不同台架分配异常片段。空余额用无异常行程的完整参考片段补足。参考窗口来自不同的行程，可在原始样本编号中按其行程和帧号查到。

对照容量 0 和 5，测试删除中间帧时的失败路径，并核对异常清单没有同次行程的交叉回放区间。

## 换窗长成组盲测

换窗长（`window_samples`）前先做**成组盲测**：同组各窗长用同一批盲测行程（holdout），封存期盲测行程的原始角度不对外提供，也不参与拟合参考窗。组绑定一个观测批次，初始为 `sealed`，首份成绩公开后转 `unsealed`。

1. 分析员 `POST /api/blind-groups` 提交 `dataset_id` 与组名，系统按固定种子确定性切出第 0 批盲测行程（与算法历史 holdout 抽样 `permuted[::5]` 完全一致），后续批沿同一置换跨步滚动、彼此行程互不相交。
2. `POST /api/blind-groups/windows` 登记窗长（5–8）。封存期所有登记挂在第 0 批，即“同组各窗长同一批行程”；重复登记相同窗长幂等复用，不新增。
3. 后台 worker 按登记时冻结的窗长与行程批计算；租约过期后续跑沿用原行程和原窗长，三次租约失败才置 `failed`。
4. 封存期 `GET /api/blind-groups/{id}` 与 `GET /api/louver-motion-samples/{id}` 只暴露状态，不暴露成绩报告，盲测行程的 `angle_deg` 脱敏为 `null`（见 `concealed_cycles`）。
5. 至少一份成绩成功后，分析员 `POST /api/blind-groups/{id}/unseal` 公开首份结果：组解封，该批行程转为已公开；已登记窗长仍用原批行程由 worker 补齐成绩。
6. 解封后加报的窗长另用**未公开过的行程**：系统自动选与所有既有批次行程互斥的新批。行程批身份由行程集合决定，换批号但行程相同仍算原批（数据库按集合指纹去重）。
7. 公开（unseal）与加报（register）并发时，服务在同一事务内 `SELECT ... FOR UPDATE` 锁住组行，按入账先后串行处理，相同窗长先入账者胜出。
8. 审核员 `GET /api/blind-groups/{id}/release` 组级签发：仅当同组成绩**齐全**（无 queued/running/failed）且每个窗长的 `holdout_p90_profile_distance` 均 ≤ 0.40（原门槛）才放行，否则分别返回 `blind_group_incomplete` 或 `gate_not_met`。

盲测相关审计动作：`blind_group.created`、`blind_registration.queued|reused|succeeded|failed`、`stroke_batch.added`、`blind_group.unsealed`、`blind_group.released`。普通 `/api/runs` 工作流保持不变，算法在未显式指定 holdout 时沿用原抽样。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `cycle_code` | 类别字符串 |
| `rig` | 类别字符串 |
| `sample_index` | 0–500 |
| `angle_deg` | 0–90 |

调优字段为 `window_samples`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发使用 Python 3.11.2，容器构建时验证补丁版本。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
