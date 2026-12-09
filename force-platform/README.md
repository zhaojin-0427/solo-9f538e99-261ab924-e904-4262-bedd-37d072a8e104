# 测力台换表修复演示（Flask + Unix socket 模拟仪表）

## 背景与故障
测力台更换仪表后，共享入口 socket 已改指新机，但旧版看板进程把**首次建立的
仪表长连接缓存复用**，于是入口虽改指，看板仍通过旧连接读旧机读数。本项目用
两台常驻 Linux 模拟仪表 + 一个 Flask 看板，完整复现该故障，并提供「修复 /
回退」开关与系统调用级（strace）证据。

## 架构
```
浏览器看板 ──HTTP──▶ Flask(web, PID 全程不变)
                      │  AF_UNIX SOCK_STREAM
                      ▼
              entry.sock（符号链接，可原子改指）
                 ┌────────────┴────────────┐
                 ▼                          ▼
          meter-old.sock             meter-new.sock
          仪表 M-OLD (基线120N)       仪表 M-NEW (基线240N)
          最多2路 / 建连后100ms可读    最多2路 / 建连后100ms可读
```

* **两台常驻仪表**：`meters/meter_sim.py`，各监听独立 Unix socket，最多接受
  2 路并发连接（第 3 路回 `ERR FULL`），建连后 100ms 内 `READ` 返回
  `NOT_READY`，满窗口后才供数。
* **共享入口**：`entry.sock` 是指向某台仪表 socket 的符号链接，
  `/api/point` 通过 `symlink + os.replace` 原子改指；已建立的旧连接不受影响。
* **两种读模式**：
  * `legacy`（故障版）：进程内缓存一条长连接永久复用 → 改指后仍读旧机；
  * `fixed`（修复版）：每次读请求新建连接，建连时才解析入口，读完即关。
* **拒读诊断（可在线启停）**：满两路被拒时，仪表把「拒绝的仪表号 + 当时
  占用两路的挂起编号」随 `ERR FULL` 行直接推给被拒方；看板在诊断开启期间
  把每次拒读存档（保留最近 100 条），事后随时展开查证。取证不另开读数
  连接，启停只翻内存开关，看板与仪表 PID 全程不变。

## 目录
```
app/server.py          Flask 服务：读/改指/修复/回退/挂起/校准/统计/拒读诊断
app/meter_client.py    仪表行协议客户端（每请求新连接、NOT_READY 重试、
                       MeterFull 携带拒绝行内证据）
app/templates/index.html  看板页面（读数旁标仪表号 + 拒读诊断面板）
meters/meter_sim.py    模拟仪表（两路限制、100ms 就绪窗口、挂起/放行、
                       通道占用台账随 ERR FULL 推送）
scripts/peer_hold.py   陪测客户端：原行协议 HOLD 挂起一笔（复现满员）
scripts/selftest.py    端到端自测（A~J 十阶段断言）
scripts/selftest.sh    Compose 自测入口
scripts/trace_connection.sh  手动 strace 追踪脚本
scripts/local-run.sh   无 Docker 本机联调（up/up-strace/down/selftest）
Dockerfile, docker-compose.yml, requirements.txt
```

## 用 Docker Compose 启动
```bash
docker compose up --build
# 浏览器打开 http://localhost:8080
# 一键自测（容器内已装 strace 并授 SYS_PTRACE）
docker compose run --rm selftest
```
Compose 服务：`meter-old`、`meter-new`、`web`（8080）、`selftest`（test profile）。
`web` 带 `SYS_PTRACE` + `seccomp:unconfined`，可在容器内 strace 看板进程。

## 无 Docker 本机联调
```bash
scripts/local-run.sh up-strace   # strace 包裹启动（受限环境也能拿到追踪日志）
scripts/local-run.sh selftest    # 跑 37 项断言
scripts/local-run.sh logs
scripts/local-run.sh down
```

## HTTP API
| 方法 路径 | 作用 |
| --- | --- |
| `GET /` | 看板页面（力值/零点旁标 M-OLD/M-NEW） |
| `GET /api/state` | 模式、入口指向、legacy 对端、PID、变更留痕 |
| `GET /api/read?kind=FORCE\|ZERO` | 读一次，返回仪表号、值、连接方式、耗时 |
| `POST /api/point` `{target}` | 改入口指向 `M-OLD`/`M-NEW` |
| `POST /api/fix` | 启用修复：丢旧长连接，切每请求新连接 |
| `POST /api/rollback` | 回退：入口指回 M-OLD，恢复 legacy 长连接 |
| `GET /api/meters` | 两机建连/在读/被拒/读数/挂起统计 |
| `POST /api/hold` `{token}` | 挂起一笔读数，连接保持打开占一路 |
| `POST /api/hold/release` `{token}` | 放行，原仪表答复 |
| `GET /api/hold/<token>` | 挂起状态 |
| `POST /api/calibrate` | 2 秒内并发连当前机两路，取力值+零点，报等待时间 |
| `POST /api/diag` `{enabled}` | 在线启停拒读诊断（进程不重启，PID 不变） |
| `GET /api/diag` | 诊断开关状态 + 已存档拒读事件列表（新的在前） |
| `GET /api/diag/<id>` | 展开一条拒读证据：拒绝的仪表号 + 当时占用两路的挂起编号 |
| `GET /healthz` | 健康检查 |

## 拒读诊断（满额取证）

值班员看到「仪表两路已满」时，最需要知道**该找谁放行**；等再去查，占用者
往往已经放行。开启诊断后（看板「拒读诊断」卡片或 `POST /api/diag`）：

* 仪表满员拒绝第 3 路时，在 `ERR FULL` 行内直接带回
  `METER=<仪表号> CHANNELS=2 HOLDERS=hold:<编号A>,hold:<编号B>`——
  拒绝瞬间的占用台账快照，**取证不另开读数连接**（满员时也根本连不上）；
* 看板把每次拒读存档为独立事件（`rej-xxxxxxxx`，保留最近 100 条），
  点读 503 响应带 `rejection_id`，看板卡片可展开：拒绝的仪表号、当时
  占用两路的挂起编号、原始拒绝行、报满额耗时（远小于 500ms 限值）；
* 放行一笔、补挂一笔后从另一窗口再遇满额，会存成新事件；**原窗口仍可
  展开原证据**，内容不被后续操作冲掉；
* 挂起请求放行照常：控制目录写 `release-<token>`，原连接返回原表力值；
* 启停诊断只翻内存开关，看板与两台仪表的 PID 全程不变。

陪测客户端（直接用原 Unix socket 行协议，不经看板）：
```bash
python3 scripts/peer_hold.py --socket /var/run/force/entry.sock --token peer-1
# 另开窗口放行：curl -X POST localhost:8080/api/hold/release -d '{"token":"peer-1"}'
```

## 行协议（Unix socket，换行分隔）
`INFO` / `READ FORCE` / `READ ZERO` / `STAT` / `HOLD <token>` / `PING`；
应答形如 `OK METER=M-NEW KIND=FORCE VALUE=240.013`，窗口内回
`NOT_READY WAIT_MS=..`，满两路回
`ERR FULL METER=M-NEW CHANNELS=2 HOLDERS=hold:<编号A>,hold:<编号B>`。

详见 [docs/SELFTEST.md](docs/SELFTEST.md) 的实测结果与待补项。
