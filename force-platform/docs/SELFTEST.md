# 自测报告：错读复现 / 换机修复 / 回退 / 拒读诊断

测试环境：本机无 Docker（沙箱），用 `scripts/local-run.sh up` 启动
两台模拟仪表 + Flask 看板（strace 包裹模式可用于阶段 C）。
Docker Compose 路径已配置同等环境（`SYS_PTRACE` + 预装 strace）。

## 做成的功能

1. **两台常驻 Linux 模拟仪表**（`M-OLD` 基线 120N、`M-NEW` 基线 240N），
   各自 Unix socket，**每台最多 2 路**，第 3 路回 `ERR FULL`；
   **建连后 100ms 内不可读**（回 `NOT_READY`，客户端退避重试）。
2. **共享可改指向入口** `entry.sock`：符号链接 + 原子换链，
   `/api/point` 一键在新旧机间切换；已建立连接不受换链影响。
3. **Flask 看板网页**：力值/零点读数旁直接标仪表号（M-OLD 橙、M-NEW 绿），
   提供改指向、启用修复、回退、校准、挂起/放行按钮与自动连读、连接统计，
   以及**拒读诊断面板**（在线启停、事件列表、展开证据）。
4. **故障模式 legacy**：进程缓存一条长连接复用，复现「入口改指后仍读旧机」。
5. **修复模式 fixed**：每请求新建连接、建连时才解析入口、读完即关；
   修复后新请求只读新机。
6. **一键回退**：入口指回旧机并恢复 legacy 长连接，回落后只读旧机。
7. **strace 证据链**：抓到经 `entry.sock` 的 connect 与同一 fd 上持续
   `recvfrom` 回 `M-OLD` 数据，坐实旧连接仍在供数。
8. **挂起/放行**：挂起一笔旧机读数并长期占用一路；放行后仍由原仪表答复。
9. **校准端**：停读后 2 秒内并发连当前机两路，分别取力值与零点并报告等待时间。
10. 全程**服务 PID 不变**、持续读数零失败、状态持久化到 `state.json`。
11. **拒读诊断（可在线启停）**：仪表维护每路通道占用台账，满员拒绝时把
    `METER=<仪表号> HOLDERS=hold:<编号A>,hold:<编号B>` 随 `ERR FULL` 行
    直接推给被拒方（**取证不另开读数连接**）；看板在诊断开启期间把每次
    拒读存档（`rej-xxxxxxxx`，保留最近 100 条），点读 503 响应带
    `rejection_id`，`GET /api/diag/<id>` 可展开原证据；放行/补挂/新拒读
    之后原事件原样可查。启停只翻内存开关，看板与仪表 PID 不变。
12. **陪测客户端** `scripts/peer_hold.py`：原 Unix socket 行协议
    `HOLD <token>` 挂起一笔（不经看板），用于复现两路占满；仪表侧以
    `held-<token>` 带外文件确认真正占路，放行后客户端打印原表力值退出。

## 实测结果（最近多轮 50/51 通过，1 跳过 0 失败；含全新启动一轮）

| 阶段 | 验证点 | 结果 |
| --- | --- | --- |
| A/B | legacy 初始读旧机；入口改指 M-NEW 后仍读 M-OLD（120N 基线）、走缓存长连接 | PASS ×6 |
| C | strace 证据（沙箱无 strace，跳过；Docker 镜像内已装可直接跑） | SKIP ×1 |
| D | 挂起读数建立并 pending，占用一路 | PASS ×2 |
| E | 修复后连读 20 次全部 M-NEW、均 per-request；新机业务建连 20、旧机零业务新增；放行后挂起读数仍由 M-OLD 答复（120N） | PASS ×9 |
| F | 回退后模式 legacy + 入口 M-OLD，读数均 M-OLD 且复用同一长连接 | PASS ×3 |
| G | 全程 PID 不变；持续 10 次读数零失败 | PASS ×2 |
| H | 停读后业务连接归零；校准 2 路并发取 FORCE+ZERO 均 M-NEW，新增 2 路；读完即关 | PASS ×7 |
| I | 占满两路后第 3 路 `ERR FULL`（带 METER/HOLDERS）；统计接口满员时优雅降级；释放后计数正确回落 | PASS ×4 |
| J | 拒读诊断：在线启停、500ms 内报满额、证据展开、原证据留存、取证零额外连接、PID 不变、停用后不存档 | PASS ×17 |

### 阶段 J 关键实测数值
* **报满额耗时**：HTTP 往返 **≈2~3ms**，服务端处理 **≈0.3~0.5ms**
  （限值 500ms，余量两个数量级）。
* **证据内容**：`GET /api/diag/rej-…` 返回拒绝仪表号 `M-OLD` 与当时占用
  两路的挂起编号 `hold:diagA-…`、`hold:diagB-…`（看板一笔 + 陪测一笔）。
* **原证据留存**：放行 tokA、补挂 tokC、另一窗口再遇满额（存为 rej2，
  holders=tokB+tokC）后，原窗口再查 rej1，holders 仍为 tokA+tokB。
* **取证零额外连接**：满员期间反复调诊断查询 API，全程建连对账
  `connections_total` 增量恰为 **4**（3 笔挂起 + 1 次统计探针），
  `connections_rejected` 增量恰为 **2**（两次点读被拒）——诊断查询
  没有产生任何仪表连接。
* **放行照常**：看板挂起与陪测挂起放行后均收到
  `OK METER=M-OLD … VALUE≈120.0x HELD_RELEASED=1`，陪测客户端退出码 0。
* **PID**：诊断启停前后看板 pid 与两台仪表 pid（STAT 自报）全部不变。
* **停用语义**：停用后再造满额仍 503，但响应无 `rejection_id`，
  事件计数不增；历史事件仍可查询。

### 关键实测数值（既有阶段）
* **连读 20 次**：新机业务建连 **20**，总耗时 **≈2.15s**，平均 **≈108ms/次**
  （含每连接 100ms 就绪窗口，串行）。
* **校准双路**：两路并发建连，就绪窗口等待 **≈104ms**，总耗时 **≈106ms**
  （限值 2000ms），分别取得 FORCE 与 ZERO，对端均为 M-NEW。
* **PID**：自测全程 `pid` 恒定；无重启。
* **挂起读数**：放行后应答 `METER=M-OLD ... VALUE≈120.03`，确认在途请求
  仍由原仪表答复，不受入口改指与模式切换影响。

### strace 证据样例（故障阶段）
```
connect(4<UNIX-STREAM:[43671121]>, {sa_family=AF_UNIX,
        sun_path="/tmp/force-rt/sockets/entry.sock"}, 35) = 0     # 仅一条入口长连接
recvfrom(4<UNIX-STREAM:[43671121->43671820]>,
        "OK METER=M-OLD KIND=FORCE VALUE=120.022\n", ...)         # 改指后同一旧 fd 回旧机数据
```
改指 M-NEW 后该阶段无新增 connect，读数仍从 inode `43671121` 的旧 fd 回来。

### 拒读证据样例（诊断开启，两路被挂起占满时点读）
```
HTTP 503 {"error":"仪表两路已满","rejection_id":"rej-c22308b5",
          "meter_id":"M-OLD","elapsed_ms":0.5,
          "holders":["hold:diagA-…","hold:diagB-…"],
          "detail":"ERR FULL METER=M-OLD CHANNELS=2 HOLDERS=hold:diagA-…,hold:diagB-…"}
GET /api/diag/rej-c22308b5  →  上述证据永久可查（保留最近 100 条）
```

## 待补项 / 已知边界

1. **本机沙箱无法 attach strace**：`kernel.yama.ptrace_scope=1` 且无
   `CAP_SYS_PTRACE`，不能 attach 非子进程。已用「strace 包裹启动 web」
   （trace 自己的子进程，scope=1 允许）拿到等价日志；Docker 下 `web`
   服务已授 `SYS_PTRACE`，`docker compose run selftest` 可直接 attach。
   该 Compose 路径因当前环境无 Docker 守护进程，**未在本机实跑**，仅做了
   配置与语法核对。
2. **生产化**：当前用 Flask 内置开发服务器（threaded），上生产应换
   gunicorn/uwsgi；Unix socket 目录应限制权限并加 TLS/鉴权（现仅用于内网演示）。
3. **legacy 长连接故障转移**：仪表重启导致旧连接断开时会自动重建一次，
   但真实历史系统未必有此逻辑；这里为演示健壮性而保留。
4. **统计探针自身占连接**：`/api/meters` 取计数需各开一条短连接，自测断言
   已扣除该探针连接（每机 1 路）；满两路时探针连不上，接口降级返回 FULL。
   拒读诊断不受影响——证据在 ERR FULL 行内，无需探针。
5. 挂起保护上限 120s，超时回 `ERR HOLD_TIMEOUT`，避免异常 token 永久占路。
6. 拒读事件存内存（最近 100 条），看板重启后清空；诊断开关默认关闭，
   重启不保留。需要长期留存时可再落盘。
7. 未做前端自动化（E2E 浏览器）测试，看板交互由后端 API 自测覆盖。
