# Revo2 手部命令链（模型 → 双手）

> **当前协议迁移（2026-11-03）：** 当前权威入口以本节为准；下方“历史链路”保留旧协议原文，不能复制为启动命令。本次只完成仓库候选与离线验证，未连接、部署或实机验收。
>
> - 通用 physical executor 固定订阅 `tcp://127.0.0.1:5560`；launcher 不接受 `--command-source`、`--body-control-run-id` 或 `--thor-address`，也不读取身体心跳。
> - 独立 `tools/md_wla_hand_source.py` 每次只选一个上游：policy 连接 `tcp://<Thor数据面IPv4>:5560`，glove 连接 `tcp://<AGX数据面IPv4>:5560`。切源只停旧 source、起新 source，不关闭 USB；source/session 停止会清缓存，不 heartbeat 重发旧目标。
> - session 默认 `--hand-mode reuse`；`none` 是 deprecated 别名，`agent` 创建临时 executor child，`disabled` 为纯身体。正常 session 不调用 `md_wla_hand_health.py` 作为启动门；它只启动并等待自己拥有的 policy source。健康工具保留为显式只读诊断，可接受额外 boolean capability，但已知 capability 的语义值仍须匹配。实际反馈和观测错误继续由运行时拒绝。
> - 显式 `--permit-hand-actuation` 后，每个新计划行单发一次；不要求 body permit、身体心跳、DDS write 或 `arm → enable`。200 ms 从 physical 在本机收到并出队有效命令后起算，到期启动 cancel 并等待有界 SDK move/stop 调用；它不是跨主机端到端年龄，也不保证 200 ms 内硬件已停止或保持。不发送零目标，不关闭串口；无同步时钟时不能用 `sender_monotonic_ns` 证明队列/网络年龄。
> - `scripts/publish_hand_feedback_5561.py` 只是旧观测 producer，不能替代统一执行器或 health probe，且不得为其伪造 `direct_enable=true`。
> - system/user unit 使用同一无参数入口、均 `Restart=no`，只能启动一个。系统级单元带 `[Install] WantedBy=multi-user.target`，可 `sudo systemctl enable` 开机自启；用户级模板仍为 `static`。tools 同步只提供 selector、health 与 unit 模板，不安装、不 enable、不启动服务。
> - checkout 的 Thor 启动发现、绑定/非绑定连续观测和被动诊断通过仓库内窄兼容入口处理可选 `capabilities`；此类旧解析器拒绝已知扩展字段的问题不需要手工修改 site-packages。其他未知字段和错误核心值仍由原协议拒绝，命令协议仍使用既有安装依赖。

当前常驻执行器 + policy 会话。系统级单元已 `enable`，开机自启，正常流程无需手工 start；
下面仅用于确认状态或维护时单次启动：

```bash
systemctl status revo2-physical-agent.service --no-pager   # 确认 active，不要 restart
sudo systemctl start revo2-physical-agent.service          # 仅当未运行且已在维护中确认安全
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/md_wla_robot_session.py --enable-hands --hand-mode reuse \
  --thor-address '<Thor数据面IPv4>'
```

独立诊断 source（正常 session 会自行管理 policy source）：

```bash
runtime/hand/venv/bin/python -I -B tools/md_wla_hand_source.py \
  --source policy --input-endpoint 'tcp://<Thor数据面IPv4>:5560'
```

离线生成候选：

```bash
python3 -B src/md_wla_deploy_kit/revo2_unified_executor.py \
  --source-root '<干净的636c2eb源码根>' --output-root /tmp/revo2-unified-candidate
```

生成器核对 `636c2eb7`（即机器人当前运行、已含 lifecycle 与 ACK 关联修复的提交）的基线 blob，
依次应用 controller-ID removal、unified patch 与双通道身份 patch；输出为未提交、未安装、未启动候选。
在 `deploy/components/revo2-source.bundle` 上重新生成时，候选源码应与 G1
`runtime/hand/revo2-sonic-integration` 的已部署工作树逐字节一致。

## 历史链路（以下原文已废弃，仅供事件追溯）

> 当时的正式控制器说明已删除；归档边界见 [本地归档索引](archive_index.md)。以下保留旧版本链路及历史记录。

> 2026-10-19：r13 与手部 `895d45a7…` 修复版本已部署，重启后的双手/身体联合未使能检查通过。
> 身体 token 交权已现场验收（2026-10-21），见 [正式控制器说明](md_wla_native_v4_controller.md)；双手实际动作仍未验证。

本文说明 Revo2 契约下 WLA 模型动作如何到达双手，以及现场启动、确认和停止的顺序。适用范围是
`g1.revo2.bundle.v1` bundle；BrainCo 契约的手部仍由独立且经标定的通道负责，不走本文的命令入口。

**本文不授权实机动作。** 只有现场准备完成、明确获得动作授权时，才输入 `arm`/`enable`。
任何一步都不是硬件急停，硬件急停仍使用现场急停流程。

## 1. 谁拥有双手

同一条时间线上有三个角色，缺一不可：

| 角色 | 位置 | 作用 |
| --- | --- | --- |
| 身体控制器（md_wla r4 候选） | 机器人 | 消费 `wla_pose` 身体 token，并按 `sonic.body_control_status.v1` 发布自己的使能心跳（source `sonic_deploy`，200 ms 租约） |
| 手部代理（`revo2-physical-agent.service`） | 机器人 | 直接持有双手串口；订阅命令、执行双手动作、发布 `revo2.feedback.v3` |
| WLA 实时入口 | Thor | 读真实观测、跑模型，把计划行同时发给身体（`wla_pose`）和双手（`revo2.command.v3`） |

手部代理在 `policy` 模式下**要求**身体控制心跳：没有控制器心跳（或控制器未使能）时，`arm` 会被
拒绝为 `body_control_not_enabled`。这保证双手不会在没有身体控制的情况下单独动作。

## 2. 线上格式

手部命令是单帧 MessagePack 的 `revo2.command.v3`，由 Thor 发布、机器人订阅：

| 字段 | 取值 |
| --- | --- |
| `schema` | `revo2.command.v3` |
| `source` | `policy`（代理侧 `--expected-command-source` 必须一致） |
| `session_id` | 本次 Thor 入口的 32 位十六进制会话；新会话会让代理先回到 disarm |
| `seq` | 单调递增；代理拒绝回退或重复 |
| `control_frame_index` | 计划内行号（0..29），`hands.*.source_frame_index` 与它一致 |
| `lease_ms` | 固定 200 |
| `mode` | `disarm` / `arm` / `enable` / `hold` / `stop` |
| `actuated_sides` | `["left","right"]` |
| `hands.left/right.target` | 六个 SDK 归一化 `[0,1]` 目标（本次计划行的手部数值，恒等透传） |
| `hands.left/right.valid` | 只有 `enable` 为 `true`；其它模式必须是 `false`，且不携带有效目标 |

`left_radians`/`right_radians` 是历史字段名：在 Revo2 契约里它们已经是 SDK 归一化 `[0,1]`，
既是模型输入的手状态，也是命令目标，不做弧度换算、不套标定矩阵。

## 3. 现场启动顺序

**推荐路径（r10 起）：机器人侧一条命令**，顺序由构造保证，无需 sudo：

```bash
cd /home/unitree/lsy/md_wla_deploy
python tools/md_wla_robot_session.py --thor-address 192.168.103.188
```

`--body-control-run-id` 默认就是 `20261015000000000000000000000000`（控制器与手部代理必须一致的那个钉住值），
日常不用传；换配对时用它覆盖。

`--thor-address` 必须是 Thor 当前数据面的地址：Wi-Fi 链路是 `192.168.103.188`（默认值），换成有线链路时才改
（机器人内部 DDS 走 `eth1` 的 `192.168.123.x`，两端地址要同时换）。

它先查相机（5555 在监听**且**有带 `frame_metadata.ego_view` 的帧），再以子进程起手部代理（带固定 run id 与 `--thor-address`，因此代理不依赖控制器心跳），然后前台运行控制器；退出时关闭代理 stdin 让它干净收手。手部代理的 stdout 会落在本次运行目录的 `hand-agent.log`。`revo2-physical-agent.service` 处于 `active` 时会直接拒绝（一对串口只能有一个属主）。

**手工三步路径**（排障或不想用会话入口时；顺序不可交换）：

1. **机器人·相机**（Thor 侧观测需要它）：

   ```bash
   sudo systemctl reset-failed composed_camera_server.service 2>/dev/null
   sudo systemctl start composed_camera_server.service
   ss -ltn | grep 5555        # 期望 0.0.0.0:5555
   ```

   起来后十几秒内若报 `RuntimeError: Frame didn't arrive within 1000` 并退出，需要排查 RealSense 帧流和 USB 链路。
   若 Thor 报相机缺少 `frame_metadata.ego_view`（旧入口报 `boot ID must be a canonical UUID from /proc`），
   先核对 `--robot-address` 实际指向的主机：在 Thor 通过该地址读取的 `/proc/sys/kernel/random/boot_id`
   应与当前 G1 终端读取的值相同。2026-11-03 曾观察到 `192.168.123.164` 先后对应两个系统实例，
   其中另一个相机流没有身份字段，而实际 G1 本机相机字段完整。此时应先排查换线或重复 IP，
   不能靠重启正确 G1 的相机修复错误目标。确认主机一致后，再检查该主机的发布入口及元数据。

2. **机器人·身体控制器**（前台 TTY；起来后不要按任何键，除了下面的 `]`/`[`/`o`——`Enter` 会 fault 本次 WLA 会话）。建议放进 `tmux`，这样承载它的会话被断开也不会把它带走：

   ```bash
   tmux new -s wla            # 需要按键时 tmux attach -t wla；不需要时 Ctrl-b d
   cd /home/unitree/lsy/md_wla_deploy
   source .venv-native/bin/activate
   python tools/md_wla_robot_start.py --permit-controller-start
   # 自检：ss -ltn | grep 5557
   ```

3. **机器人·双手代理**（必须在控制器起来之后；**控制器每次重启后都要重启一次代理**）：

   ```bash
   sudo systemctl reset-failed revo2-physical-agent.service   # 先启动过失败会把 Restart 次数用光
   sudo systemctl restart revo2-physical-agent.service
   sudo journalctl -u revo2-physical-agent.service -n 8 --no-pager
   #  期望先出现 body controller: boot_id=… run_id=…（启动器从心跳读到并采用的身份）
   #  再出现 revo2.physical_agent_ready.v3，左右 hands_ready 均为 true
   ss -ltn | grep 5561 && echo "5561 ok"
   ```

   policy 模式下 unit 必须带 `--thor-address <Thor 的数据面地址>`（与 Thor 入口的 `--thor-address` 一致），否则代理在有线上找不到命令通道。若给 launcher 传固定的 `--body-control-run-id`，它就不再读控制器心跳，顺序不再敏感（会话入口走的就是这条路）。

   这一步漏掉或失败，整条链的表现在**别处**：5561 没有发布端时，Thor 入口的三路发现（20 秒窗口）失败并打印
   `current camera/body/dual-hand observations unavailable within discovery deadline`（2026-10-16 起还会点名是哪一路），
   Thor 因此**根本不会绑定 5556**，控制器则在接收不到任何有效行时按下面两种行为之一收场：
   `20261016-r1` 之前是启动后 300 秒 fault（`md_wla_initial_observation_wait_timeout`）并干净退出；
   r6 起默认**一直等**（`initial_observation_wait_s=0 (wait indefinitely)`），每 5 秒打印一行
   `[WLA wait] … last_rejection=…`，所以"控制器还在等"和"控制器已经故障"在控制台上一眼可分。
   控制器一旦先于代理失败退出，代理的连续重启会把 systemd 的启动上限（5 次）耗尽，留下一个需要 `reset-failed` 的
   failed 单元——所以先确认控制器在跑，再起代理。

4. **Thor·模型服务**：确认所选 Revo2 bundle 已加载（`tools/md_wla_thor_ops.py status`）。冷启动后的第一次推理明显更慢，先跑一次 `recorded-smoke` 预热再跑实时入口，否则第一帧计划常常赶不上 1 秒窗口。

5. **Thor·实时入口**：先跑不发动作的 live-shadow 确认三路观测与时钟，再加动作许可：

   原生 Revo2 默认直接使用 SDK-normalized 手部观测，不再要求历史
   `md_wla_brainco_hand_mapping.json`。运行目录自动保存原生观测契约描述，
   供 site/binding 内容校验和时钟续期复用；不需要手工创建该文件。
   显式 `--hand-mapping` 优先于 `MD_WLA_HAND_MAPPING`，显式配置仍严格验证，
   缺失或格式错误不会自动回退。BrainCo/GR00T 的旧映射行为保持不变。
   手部服务仍负责硬件和串口，发送器直接发布原生目标；反馈身份、六通道范围和时效检查不变。

   手部发送默认开启，`--no-permit-hand-actuation` 可关闭；仅在允许身体执行时生效。
   启动报告分别使用 `SHADOW`、`body_only`、`body_and_hands`，表示请求的执行模式，
   不表示已经发送命令或完成物理验证。

   ```bash
   cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
   source .venv-md_wla-bridge/bin/activate
   python tools/run_entry.py md_wla_thor_start.py      --instruction '<本次任务指令>' --duration-s 10 --accept-host-observed-diagnostic      --bundle releases/md_wla-revo2-job65887-step2200/bundle
   python tools/run_entry.py md_wla_thor_start.py      --instruction '<本次任务指令>' --duration-s 110 --accept-host-observed-diagnostic      --bundle releases/md_wla-revo2-job65887-step2200/bundle      --permit-body-actuation --permit-hand-actuation
   ```

   入口的手部模式（`arm`/`enable`/`hold`/`stop`）从它的 stdin 读入。远端驱动时把 stdin 接到命名管道即可：

   ```bash
   rm -f /tmp/md_wla-hand-console && mkfifo /tmp/md_wla-hand-console
   sleep 3600 > /tmp/md_wla-hand-console &          # 保持一个写端，避免读到 EOF
   python tools/run_entry.py md_wla_thor_start.py … < /tmp/md_wla-hand-console
   # 另一个终端：echo arm > /tmp/md_wla-hand-console
   ```

6. Thor 出现 `BODY_STREAM_PUBLISHING` 后，在机器人终端按 `]` 请求身体接管（控制器打印
   `[WLA key] takeover requested`，随后把机器人 ramp 到默认站姿并保持，此时状态是 `armed`）；
   站姿到位后控制台提示 `press [ to hand over to Thor tokens`，按 `[` 才把身体交给模型 token。
   r11 之后手部不需要再手工输入 `arm`/`enable`：入口在拿到身体 `enabled` 后自动按 `arm` → `enable`
   推进，并打印 `hand arm: automatic (agent accepted_mode=…)`；`hold` 保持、`stop` 只 disarm 双手并关闭命令
   socket、`o` 是粘滞软件停止、`Ctrl+C` 结束整次运行。`Enter` 与 `p/n/r/q/e/i` 会 fault 本次 WLA 会话。

手部动作仅在给出 `--permit-body-actuation` 时生效；`--permit-hand-actuation` 默认开启，无需重复给出：双手动作依赖同一条计划行、
同一个会话，也依赖身体控制心跳。

### 3.1 run id 握手（现场最容易踩的一条）

- 代理的 `--run-id` 必须等于控制器发布在 `sonic.body_control_status.v1` 里的 `run_id`。不一致时，
  代理对每条心跳报 `body_packet_rejected: … body control run_id does not match this run`，
  `global_fault` 非空 → 手部就绪判定失败（表现为 Thor 入口报
  `native v3 readiness requires both real measured hands without faults`），`arm` 也会被拒。
- policy 模式的启动器会先读一次心跳（`tcp://127.0.0.1:5557`，topic `sonic_body_control`），把读到的
  `run_id` 当作代理的 `--run-id`；因此**控制器必须先运行**，并且**控制器每重启一次就要重启代理**。
- 控制器在 fixed-endpoint 模式下默认自己生成该 id。打上 2026-10-15 补丁的控制器允许显式钉住它：
  控制器 `--body-control-run-id <32 位小写十六进制>`（`tools/md_wla_robot_start.py --body-control-run-id`），
  代理启动器用同一个值（`revo2_physical_agent_launcher.py --body-control-run-id`）。钉住之后控制器重启
  不再让代理失效，启动顺序也不再敏感。

### 3.2 工作空间布局（迁移用）

WLA 这条链的机器人侧依赖都在同一个工作空间里，可以整目录拷贝：

| 路径 | 作用 |
| --- | --- |
| `tools/` | 仓库代码副本（含 `revo2_physical_agent_launcher.py`、`md_wla_robot_start.py`） |
| `assets/` | 不可变载荷：身体控制器二进制、decoder、相机发布脚本 |
| `service/` | 可变运行状态与预置 unit（`revo2-physical-agent.service.policy`） |
| `runtime/hand/revo2-sonic-integration/` | 手部代理源码 checkout；部署按逐文件 SHA-256 收据核对，不再要求固定 Git HEAD 或 clean 状态 |
| `runtime/hand/venv/` | 手部 venv（离线安装：`bc_stark_sdk`/`msgpack`/`pyzmq`/`revo2_control`） |
| `runtime/hand/runs/` | 每次启动的运行目录与触觉 WAL |
| `experiments/` | 可弃运行证据（可随时整目录删除） |

唯一留在工作空间外的是共享基础解释器 `/home/unitree/runtimes/cpython-3.10.20-linux-aarch64-gnu`
（9 个 venv 共用，记录在 venv 的 `pyvenv.cfg`）。相机服务另有自己的 venv
`/home/unitree/venvs/sonic-camera-native38-20261008`，也是待迁入对象。

AGX 上的手套遥操是**另一套独立副本**（`/home/unitree/revo2-sonic-integration` +
`/home/unitree/venvs/revo2-hand-bbde633377f4-20261013` + `/home/unitree/revo2-runs`，由遥操 profile 钉住）。
两套不能同时持有那两个串口：任一方在跑时另一方必须停。

## 4. 交错关系与失败语义

- **enable 的前提是身体状态为 `enabled`**：代理读控制器的 `sonic_body_control` 心跳，只有 `state == "enabled"` 且无 estop/fault 时才允许 `arm`/`enable`，其它状态一律 `force_disarm("body_control_not_enabled")`（`revo2_control/sonic_physical_agent.py`）。r10 起控制器只在操作者按 `[` 交权之后、且最近一条行**真的被写进电机**（150 ms 新鲜度）时才发布 `enabled`；`]` 之后的站立停留期间是 `armed`。所以"站直阶段手不动"是设计，"按 `[` 之后手才跟上"才是预期。
- **两步使能**：`arm` 之前不能 `enable`；`enable` 之前不能 `hold`。入口在本地就拒绝越级请求
  （`enable waits for arm`），代理也会各自拒绝并给出 `mode_reject_reason`。
- **第一次 enable 不写目标**：代理抑制进入 `enable` 的那一帧目标，之后的有效目标才开始执行。
- **200 ms 租约**：Thor 入口按 50 ms 节拍续发当前模式与最新计划行；命令租约或身体控制租约任一过期，
  代理立即回到 `disarm`（`command_lease_expired` / `body_control_lease_expired`）。
- **丢包不等于继续动作**：发送端队列饱和时丢弃该包并计数（`hand_dropped_packets`），不做阻塞重试；
  接收端按租约自行失效，安全方向是停止而不是沿用旧目标。
- **会话变化即失效**：新 `session_id` 会让代理先 disarm，再要求重新 `arm`/`enable`。
- **停止**：`stop` 输入会发送 `disarm` 并关闭命令 socket；发送端进程退出、网络中断或机器人侧失联时，
  由客户端租约和代理自身逻辑兜底。都不是硬件急停。

## 5. 现场核对要点

- 代理侧：`accepted_mode`（是否接受 `arm`/`enable`）、`mode_reject_reason`、
  `hands.*.valid/state/fault`、`last_applied_seq`、`position_norm`（测量值，用于观测）。
- Thor 侧：`report.json` 的 `hand_sent_by_mode`、`hand_commands_sent`、
  `hand_dropped_packets`；`hand_commands_sent` 只表示已发布，不表示物理执行。
- 两侧命令数值应一一对应：`control_frame_index` 对应计划行号，目标值等于该行的手部归一化数值。
  任何“命令已发但手上没动”的情况先查 `last_applied_seq` 与代理日志，不要靠增加发送速率解决。

## 6. 边界

- 本链条不改变双手 USB 路径、串口所有者、SDK 版本或通道顺序；双手串口仍只由手部代理持有。
- 手部命令的目标来自模型输出，不是人工示教；`policy` 模式下 `glove` 发送端必须结束会话，
  两路命令不能同时授予。
- 发送计数、模式被接受、手部实际执行与任务效果是不同层次的结果。本仓库的测试只覆盖报文契约、
  会话/序列、模式交错与丢包计数；真机动作、停止和任务效果必须现场验收。
