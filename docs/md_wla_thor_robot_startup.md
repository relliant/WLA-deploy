# md_wla：Thor + G1 双机检查与分阶段启动

> 当前正式发布为 `md_wla-g1-controller-native-v4`，profile 为 `native_v4`，机器人二进制固定在
> `assets/native-controller/g1_deploy_onnx_ref`。当前启动顺序见 [README 快速开始](../README.md#快速开始)，
> 完整启动、停止与双手使能规则见 [正式控制器说明](md_wla_native_v4_controller.md)。
> 以下 r4/r13、旧地址与旧停止行为均是历史记录，不是当前操作命令。
>
> **2026-11-03 通用手部迁移：** physical executor 固定 `tcp://127.0.0.1:5560`，launcher
> 不再接受 `--command-source`、`--body-control-run-id` 或 `--thor-address`。独立
> `md_wla_hand_source.py` 每次只连接一个上游（policy = Thor:5560，glove = AGX:5560），切源不关闭 USB。
> session 默认 `--hand-mode reuse`；`none` 是 deprecated 别名，`agent` 是临时 child，`disabled`
> 是纯身体。手部显式 permit 后新计划行单发，不依赖身体心跳或 `arm`；200 ms 超时执行 cancel + SDK stop，
> 不保证保持、不发零目标、不关闭串口。当前操作见 [README 快速开始](../README.md#快速开始) 与
> [Revo2 手部命令链](md_wla_revo2_hand_control.md)。本文下方旧 run-id、heartbeat、hold 与 unit 参数原文仅供历史追溯。

> **历史部署状态（2026-10-19）：** r13 的站立保持、实测关节门、平滑交权与手部执行确认修复已激活。
> 重启后的双手与 r13 联合零按键运行通过；尚未做物理站立/交权验收。
> 按 [正式控制器说明](md_wla_native_v4_controller.md) 分阶段验收，不能把状态提示当作平衡证明。

本文提供可重复的操作步骤。双机部署记录见 2026-10-12 实验交接（`../experiments/job61877-resume-20261012-r1/handoff_status.md`）；后续验证分别见 TensorRT decoder 与零控制 tick 交付（`../experiments/job61877-decoder-engine-20261012-r1/report.md`） 和 请求绑定的 Thor 无动作计划捕获（`../experiments/job61877-plan-bridge-20261012-r1/README.md`）。这些证据的范围不同，应分别核对。本文不授权实机动作，也不代表全部启动门槛已经通过。

> **说明（2026-10-14）：** 本文引用的 `experiments/…` 证据快照已随本地工作区的一次性目录一并删除，相关链接已改为纯文本路径。需要复核时按正文记录的身份重新取得，不要把它们当作仍然存在的文件。

## 0. 历史固定端口入口：原生 r4 + Thor r4c

本节命令使用已部署的固定端口版本，不要求填写或共享 `SESSION`。模型 HTTP 会话由 Thor 内部生成；原生接收端不比较它。身体动作地址为 `192.168.103.188:5556`，topic 为 `wla_pose`；机器人身体反馈为 `192.168.103.74:5557`。原生二进制仍保留动作有效期、100ms 失联、防重复、显式现场启动和停止路径。

此入口先使用真实双手反馈作为模型输入，**只发布 WLA 身体动作，不接管双手命令**。`--accept-host-observed-diagnostic` 明确接受主机观测时间及短时 100ppm 相对漂移假设；它不是硬件采样时刻标定或正式任务验收。当前现场状态单独保存在 实验记录（`../experiments/job61877-field-readiness-20261013-1946/status.json`），以下命令不是“已经执行动作”的证明。

### 0.1 机器人：恢复既有双手反馈

仅在该服务已停止、现场同意恢复且没有其他手部串口所有者时，在机器人终端执行。服务运行中保持原样，不重启；保留现有相机发布者。

```bash
sudo systemctl start revo2-physical-agent.service
systemctl status revo2-physical-agent.service --no-pager -l
```

### 0.2 机器人终端 A：启动身体控制器，暂不按启动键

确保旧身体控制器已由现场完成退出/交接，再执行。脚本验证 r4 二进制与 decoder 文件存在，拒绝重复进程或 5557 端口冲突，不会自行杀掉其他进程。必须在交互式前台终端中运行。

```bash
cd /home/unitree/lsy/md_wla_deploy
source .venv-native/bin/activate
python tools/md_wla_robot_start.py --permit-controller-start
```

启动后先发布实测身体反馈，等待有效动作流和现场按键，不自动使能。

### 0.3 Thor 终端 B：先跑真实观测推理，不发动作

以下使用用户已选定的原始任务指令；更换任务时必须显式更换指令及对应现场布置。模型服务 18077 应已运行，本入口不启动第二份模型。每次运行自动发现当前观测实例、重新测钟、保存配置并完成两次不发动作的真实观测预热。

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-bridge/bin/activate
python tools/run_entry.py md_wla_thor_start.py \
  --instruction 'Collect the plates into the dishwasher.' \
  --duration-s 8 --accept-host-observed-diagnostic
```

只有该次 live-shadow 连续计划检查通过，才进入下一步。缺反馈、身份变化、过期或延迟无法衔接时停止排查，不填零、不延长旧计划，也不以回归测试通过代替真实链路结果。

### 0.4 同一 Thor 终端：短时身体动作流

确认现场准备完成、相同观测服务持续运行后执行。此过程创建身体命令发布端；不发送手部命令。

```bash
python tools/run_entry.py md_wla_thor_start.py \
  --instruction 'Collect the plates into the dishwasher.' \
  --duration-s 12 --accept-host-observed-diagnostic --permit-body-actuation
```

Revo2 契约要同时发布双手目标时，再显式加上手部许可；新鲜目标直接单发，显式 `hold` / `disarm` / `stop` 保留当前发送端语义：

```bash
python tools/run_entry.py md_wla_thor_start.py \
  --instruction 'Collect the plates into the dishwasher.' \
  --duration-s 30 --accept-host-observed-diagnostic --permit-body-actuation \
  --permit-hand-actuation
```

手部命令链的启动顺序、会话/租约约束和停止语义见 [Revo2 手部命令链](md_wla_revo2_hand_control.md)。

Thor 出现 `BODY_STREAM_PUBLISHING` 后，在机器人终端 A 按 `]` 请求启动。该提示证明发送端已发布首包，不证明原生接收或物理执行已成功。原生接收端仍独立校验当前有效动作与实测身体状态。12 秒是发送器运行上限，包含预热及启动等待，不是保证有 12 秒物理运动。

机器人终端 `o/O` 请求软件停止，`Ctrl+C` 请求退出；它们不是硬件急停。发送器终止会发送 STOP，并由原生失联保护兜底。故障后原进程不能重新使能；新尝试重新启动控制器和 Thor 入口即可，仍无需共享 Session。需要从其他终端停止本 r4 候选时，只使用机器人 `tools/` 里那一份停止入口，并显式给出二进制路径：

```bash
cd /home/unitree/lsy/md_wla_deploy
source .venv-native/bin/activate
python tools/stop_native.py stop \
  --binary assets/native-controller-20261019-r13/g1_deploy_onnx_ref
```

`check` 只给出进程身份快照，不构成停止证据；成功停止的退出码 3 表示身体与双手的物理停止仍未验收。这不是硬件急停。

## 1. 范围与主机

目标运行拓扑仅有 Thor 和机器人。AGX 可作为只读资产来源或临时 SSH 管理跳板，不应成为最终相机、观测、模型或命令链路的一部分。

- Thor：`nvidia@192.168.103.188`，已有 SSH 别名 `mondo-thor`。部署根为 `/home/nvidia/lsy/md_wla_depoly/g1_brainco`，其中 `depoly` 是实际目录拼写。
- 机器人：Wi-Fi 地址 `192.168.103.74`；有线管理地址 `unitree@192.168.123.164`。机器人侧部署写入范围为 `/home/unitree/lsy/md_wla_deploy`。机器人内部 DDS（Data Distribution Service）接口为 `eth1`。
- 当前远程工作站到办公室的管理路径仍依赖 Tailscale 子网路由，不能宣称 SSH 已独立于该网络。临时管理跳板与最终运行数据链路是两件事。
- 此前检查中的手控服务接受 AGX 的遥操作命令；该历史拓扑不能当作当前仍在运行或已经完成控制权交接的证据。当前进程可见性与权限边界见 动作前只读快照（`../experiments/job61877-preaction-stop-20261012-r2/ownership/robot-inventory/summary.json`）。即使 Thor 直接收到手部反馈，也不能仅据此称为完整双机独立控制。

保持原系统、其他项目、旧 B1 模型和现场服务不变。检查期间仅使用状态查询、录制输入模型推理和有界的被动订阅；不启动原生控制器，不打开手部串口，不发布身体/手部命令，不抢占相机。

### 1.1 代码与环境的唯一副本

两台主机各只保留**一份**受管代码副本：Thor 为 `$ROOT/tools/`，机器人为 `/home/unitree/lsy/md_wla_deploy/tools/`。`experiments/` 只存放运行与构建证据，不再保存每次部署的入口代码快照；`tools/source-receipt.json` 记录该副本来自哪个仓库 commit 以及每个文件的 SHA-256。

从工作站同步（只写目标 `tools/`，不创建任何目录，不触碰单元或服务）：

```bash
python3 src/md_wla_deploy_kit/sync_deployment.py --host thor  --target-root /home/nvidia/lsy/md_wla_depoly/g1_brainco
python3 src/md_wla_deploy_kit/sync_deployment.py --host robot --target-root /home/unitree/lsy/md_wla_deploy --jump mondo-thor
```

`--check` 只做只读核对：逐文件报告 `match`/`differs`/`missing` 并以退出码 1 表示存在差异；目标内容不同时默认拒绝覆盖，需显式 `--replace`。这是“远端代码是否与仓库一致”的唯一判据，不要靠人工比对目录。

Thor 的两个环境由 uv 从本仓库的冻结清单重建（清单即解析结果，包含本地无法从索引获取的自建轮子，因此用 `--no-deps` 安装）：

```bash
uv venv --python /usr/bin/python3 .venv-md_wla-thor
uv pip install --python .venv-md_wla-thor/bin/python --no-deps -r deploy/thor-runtime.txt \
  --find-links wheels-cu13 --find-links wheels-r1 \
  --extra-index-url https://download.pytorch.org/whl/cu130 --index-strategy unsafe-best-match
```

`deploy/bridge-runtime.txt` 同理重建 `.venv-md_wla-bridge`（`--extra-index-url https://download.pytorch.org/whl/cpu`）。自建与本地轮子都在 `wheels-r1/`，CUDA 相关的十几个 `nvidia-*` 与 `torch`/`torchvision` 轮子在 `wheels-cu13/`（慢链路下 uv 反复被对端断开，这些大轮子用可续传的 `curl -C -` 取一次即可）；`deploy/logs/diagnose/md_wla_brainco_hand_mapping.json` 是用户确认过的恒等手部映射（`md_wla_brainco.user_confirmed_hand_mapping.v1`），与代码同步方式相同。

另外两类内容也各有固定位置，`experiments/` 因此可以在两次运行之间直接整目录删除：

- `assets/`：被代码引用的不可变载荷，每个目录带一个 `promotion.json`（来源路径、提升时间、逐文件 SHA-256、`content_unchanged`）。机器人上是 `assets/native-controller-20261014-r1/g1_deploy_onnx_ref`（r4 身体控制器二进制）与 `assets/decoder-engine-20261012-r1/{model_decoder.onnx,policy_model_decoder.trt,observation_config.yaml}`；工作站上是 `assets/agx-sonic-source-20261012-r1/`（`src/md_wla_deploy_kit/prepare_md_wla_native.py` 的源码基线）。
- `service/`：可变运行状态。机器人侧只放启动锁 `service/.md_wla-native-5557.lock`；Thor 侧是 `service/current-run.json` 与 `service/launcher.lock`。

各入口写自己的输出目录时按需创建父目录，不会因为 `experiments/` 不存在而失败。

部署支持两个训练契约：`brainco.g1.bundle.v1`（BrainCo psi/sonic10）与 `g1.revo2.bundle.v1`
（Revo2 native）。服务实现、请求/响应 schema 与观测宽度（43 / 41）都由所选 bundle 的清单决定
（契约表见 `scripts/wla_model_selection.py`）。实时观测路径同样按契约分派：BrainCo 用标定映射，
Revo2 只接受用户确认的恒等手部映射并把现场测量装配成 `raw_state41`（`scripts/md_wla_revo2_live.py`）；
两个契约都不允许互相套用手部语义，缺身份或越界数值时明确拒绝而不是填零。Revo2 的手部动作另见
[Revo2 手部命令链](md_wla_revo2_hand_control.md)。

**本机工作区不再保留 `experiments/`。** 一次性产物（本地候选目录、采集、诊断输出）直接写到 `/tmp` 或任何工作区之外的新目录；被代码引用的东西放在 `tools/`、`assets/`、`deploy/`、`runtime-deps/`、`releases/`。相关脚本不再要求输出位于 `experiments/` 下，只要求目录是新的、命名符合约定。两台部署主机仍各自保留自己的 `experiments/` 作为运行证据，同样可以随时整目录删除。

## 2. 数据面地址（无线或直连网线）

Thor 与机器人之间那条数据面（相机 5555、身体 token 5556、身体观测 5557、手部命令 5560、手部反馈 5561）
过去把两个 WiFi 地址写死在六个入口里，换有线就等于改代码。现在端口仍然钉死，**只有地址是配置项**，
默认值就是今天用的 `192.168.103.188`（Thor）/ `192.168.103.74`（机器人）。两端都只接受**显式 IPv4**：
主机名、`0.0.0.0`、前导零一律拒绝，这条拒绝才是要保住的性质。

| 由谁配置 | 参数 | 默认 | 作用 |
| --- | --- | --- | --- |
| 机器人 `tools/md_wla_robot_start.py` | `--thor-address` | `192.168.103.188` | 身体 token 的订阅对端（`--zmq-host`） |
| 机器人手部代理 unit / 启动器 | `--thor-address` | `192.168.103.188` | 手部命令订阅对端（`tcp://<addr>:5560`） |
| Thor `tools/md_wla_thor_start.py` | `--robot-address` | `192.168.103.74` | 三路机器人观测的订阅对端 |
| Thor `tools/md_wla_thor_start.py` | `--thor-address` | `192.168.103.188` | 本机身体 token / 手部命令的**绑定**地址 |
| Thor `tools/md_wla_thor_start.py` | `--robot-ssh` | `unitree@<robot-address>` | 时钟探测的 SSH 目标（默认与数据面同路） |
| Thor `tools/md_wla_passive_sensors_r1.py` | `--robot-address` | `192.168.103.74` | 被动观测诊断 |

**切到直连网线**（两端各一个空闲网口，例如机器人 `eth0`、Thor 的网口；管理 SSH 仍走 WiFi 不动）：

```bash
# 两端各自确认空闲网口与链路（插好线后 carrier 应为 1）
ip -br link show

# 机器人：数据面新子网，例如 10.42.0.0/24
sudo ip addr add 10.42.0.2/24 dev eth0 && sudo ip link set eth0 up
# Thor：同一子网的对端
sudo ip addr add 10.42.0.1/24 dev <thor-wired-nic> && sudo ip link set <thor-wired-nic> up
ping -c 3 10.42.0.1        # 机器人侧
ping -c 3 10.42.0.2        # Thor 侧
```

然后按新地址启动（**端口、topic、契约都不变**）：

```bash
# 机器人
python tools/md_wla_robot_start.py --permit-controller-start \
  --body-control-run-id 20261015000000000000000000000000 --thor-address 10.42.0.1
# Thor
python tools/run_entry.py md_wla_thor_start.py \
  --bundle releases/md_wla-revo2-policy-bundle/bundle \
  --instruction 'Pick up the white block and place it on the blue plate.' \
  --duration-s 115 --accept-host-observed-diagnostic \
  --permit-body-actuation --permit-hand-actuation \
  --robot-address 10.42.0.2 --thor-address 10.42.0.1
# 手部代理 unit（/etc/systemd/system/revo2-physical-agent.service）追加：
#   --thor-address 10.42.0.1    然后 sudo systemctl daemon-reload
```

三个注意事项：

1. **时钟探测默认跟着数据面走**（`--robot-ssh unitree@<robot-address>`）。走网线时它会在 Thor 上第一次
   连 `unitree@10.42.0.2`，`StrictHostKeyChecking=yes` 要求主机键已在 `known_hosts` 里，先在 Thor 上手动
   `ssh unitree@10.42.0.2 true` 一次。若刻意的让探测留在 WiFi 上（不确定度会变大），用
   `--robot-ssh unitree@192.168.103.74` 显式指定。
2. **管理面不要动**：`sync_deployment.py`、`build_md_wla_native_remote.py`、`stage_md_wla_native_remote.py`
   走的仍是 `mondo-thor` / `unitree@192.168.103.74` 别名，数据面换地址不影响它们。
3. **控制器二进制要支持可配置地址与两键接管**：`assets/native-controller-20261016-r10` 起 `--zmq-host` 接受任意显式 IPv4，
   并实现下面的两键接管；机器人入口默认已指向 r10。

### 机器人侧：一条命令起会话

新增 `tools/md_wla_robot_session.py`（仅标准库，无需 sudo）：**查相机 → 起手部代理 → 前台跑控制器 → 退出时一并收手**。

```bash
cd /home/unitree/lsy/md_wla_deploy
python tools/md_wla_robot_session.py --thor-address 192.168.123.222
#  --dry-run 只打印将要启动的两条 argv 与检查结果，不启动任何进程
#  这条入口本身就是启动动作，不再要求 --permit-controller-start（仍接受该参数，
#  并始终把许可转发给控制器入口，后者自己的门保持不变）
```

`--thor-address` 在 session 层只用于定位 policy source 的上游 `tcp://<Thor>:5560` 和身体链路；
它不再传给 physical executor launcher。body run id 只属于身体控制器，不参与手部执行器身份。

- **相机检查（只检查，不代劳）**：先要求 5555 上有 LISTEN，再用 `runtime/hand/venv` 的解释器读一小段流，确认**真的有帧且带 `frame_metadata.ego_view`**（`host_boot_id`/`stream_id`）。不满足就打印 `systemctl` 命令并退出，不启动任何进程。
- **默认 reuse**：system 或 user `revo2-physical-agent.service` 二选一运行。两份 unit 同一无参数 ExecStart、`Restart=no`；launcher 固定订阅 `tcp://127.0.0.1:5560`。
- **健康门**：`tools/md_wla_hand_health.py` 要求新 feedback 精确 capabilities 与连续新鲜左右手测量；`active` 或旧 ready 日志不够。
- **来源 child**：session 只创建 `tools/md_wla_hand_source.py --source policy --input-endpoint tcp://<Thor>:5560`。退出时停止 source、清旧 session 缓存，不关闭执行器串口。
- **模式**：`reuse` 为默认；`none` 是 deprecated reuse 别名；`agent` 创建临时 executor child；`disabled` 才是纯身体。
- **单属主**：system/user/临时 executor 共享 lifetime lock，不可双启；policy 与 glove source 也只能选一个。切 source 不停止 executor、不关闭 USB。

### 两键接管：`]` 站直、`[` 交权（r10）

1. `]`：请求接管（**必须当时有一条当前有效行**）→ 基线 INIT 用 3 秒把 `q_target` 从实测姿态 ramp 到 `default_angles`（默认站立姿态）→ 停在 `WAIT_FOR_CONTROL` **保持**。控制台打印
   `[WLA stand] default standing pose reached; press [ to hand over to Thor tokens`。此时 body-control 心跳是 `armed`；该状态只描述身体，不门控手部。
2. `[`：把身体交给 Thor 的流式 token（同样需要当前有效行）。ramp 完成之前按下的那一次**不计入**，所以要在上面那行提示出现之后再按；控制台打印
   `[WLA stand] handover: applying Thor tokens after N ms of standing`。此后身体心跳变成 `enabled`，但通用手部执行器不读取该心跳，也不等待 `arm`/`enable`。
3. **停留没有定时器**，站多久由你决定；但 Thor 发送端窗口结束（`--duration-s ≤ 115`，受测量时钟映射 120 秒有效期约束）会让传输租约到期并按契约停机，所以 `[` 要在发送端窗口内按。
4. 只读核对：`python tools/md_wla_robot_mode.py` 同时打印运动模式**和** body-control 心跳，便于诊断身体的 `disarmed → armed → enabled` 转变（`--no-body-heartbeat` 可跳过心跳查询）；它不报告手部授权状态。
5. 当前手部链路见 [Revo2 手部命令链](md_wla_revo2_hand_control.md)：常驻执行器 + 唯一 source + health probe，新鲜目标在显式 hand permit 下直接单发。

### 观测租约：`--observation-lease-ms`（2026-10-19 起）

Thor 入口原本要求三路测量都在 **200 ms** 内才构造计划（接收端的每路契约）。这条限制在本链路上偏紧：
2026-10-19 的对照测量（机器人本机与 Thor 同时订阅 `5557` 的 `g1_debug`，各 30 秒）显示两侧**收包总数一致**
（1501 vs 1499，没有丢包），但 Thor 侧的到达间隔 `p95 24.6 ms`、`max 387 ms`，30 秒里 20 次超过 200 ms，
且每秒条数成对出现（`38/64`、`39/61`、`41/59`…）——约 1 秒的停顿后一次补发。按 200 ms 判定时，
这种突发会让发送端停止构造新请求，3 秒后以 `active plan expired before replacement; session cannot resume` 结束，
而机器人侧随后因为行停而落到 `md_wla_startup_permission_or_release_failed`（后果，不是原因）。

因此该值成为可配置项，**部署默认 500 ms**（允许 1–1000）；传 `--observation-lease-ms 200` 即恢复原契约。
日常不需要写这个参数，用固定好模型与许可的短入口即可：

```bash
bash tools/md_wla_thor_live.sh '<本次任务指令>'          # 默认 110 秒
bash tools/md_wla_thor_live.sh '<本次任务指令>' 110 --observation-lease-ms 800   # 临时加大
```

`tools/md_wla_thor_live.sh` 里固定了 bundle、`--accept-host-observed-diagnostic`、
`--permit-body-actuation` / `--permit-hand-actuation`，自己激活 `.venv-md_wla-bridge`，
从任何目录都能调用；指令之后的内容原样转给 `md_wla_thor_start.py`。
两个 permit 仍写在脚本里（不是隐式开关），因为它们是操作者对动作的同意。

等价的完整命令仍然是：

```bash
python tools/run_entry.py md_wla_thor_start.py \
  --bundle releases/md_wla-revo2-job65887-step2200/bundle \
  --instruction '<本次任务指令>' --duration-s 110 --accept-host-observed-diagnostic \
  --permit-body-actuation --permit-hand-actuation
```

- 放宽只影响“多旧的测量仍可用于构造计划”，四条检查（camera / body / hands / hand feedback）一条都不跳过。
  接收端完全没有改动：计划的 1 秒窗口、行有效期、`kRowHoldSlack`（末行保持 1 秒）与 3 秒计划过期
  仍由原生控制器决定，所以放宽也不会让机器人执行过期的行。
- 代价是策略可能基于更旧的测量动作；值越大，请求锚点越靠后，计划里剩余可用行越少（超过约 500 ms 之后，
  多出来的时间主要是在保持最后一行）。生效值会出现在 `report.json` 和
  `observations stale …` 行的 `observation_lease_ms=` 字段里，`blocking=` 仍会点名缺哪一路。
- 这是对链路的临时让步，不是链路修复：Thor 侧一旦出现**数秒**级中断，即使放宽到 1 秒也救不回来，
  那类中断仍应按链路方案处理（有线数据面 / 专用 AP / 降低相机带宽）。

### 历史手部状态保持（已废弃）：`--hand-state-hold-ms`

> 此参数属于旧链路，当前通用执行器/source 不用旧反馈或目标续租。当前 200 ms 无新有效命令即
> cancel + SDK stop；不保证物理保持，不发送零目标，也不关闭串口。以下内容只解释历史故障。

手部代理一旦有一只手上报 fault，反馈包就会带 `fault` 字段，Thor 的 `feedback_measurements_ready()`
会**整包拒收**（它要求左右两只手都可用），于是没有新的手部样本被接受；而一帧相机要能被接受，
必须能配到一帧不早于它、且在租约内（现在 500 ms）的手部样本——两者叠加，一次瞬时的串口故障就会在
一个租约之后冻结整条观测管线，入口随后以 `active plan expired` 退出，机器人则以
`guard_fault=md_wla_transport_timeout` 收场。

`--hand-state-hold-ms <毫秒>`（0–5000，默认 0）允许在故障期间**复用最后一个被接受的手部样本**：

- 只放宽 hand 样本与其反馈存活判定（`hand_limit = 租约 + hold`），**相机和身体仍然只按租约判定**，
  所以不会用陈旧的身体/图像去构造计划；超时的手部样本也不会被“更新”，只是在 hold 窗口内继续使用。
- `0` 是原行为（fail closed），需要时再用，例如链路不稳的现场：
  `--hand-state-hold-ms 1500` 能扛住 1.5 秒以内的串口故障。
- 代价：这段窗口内策略看到的是冻结的手部状态，手臂动作可能基于旧的手型；超过 hold 仍会停机。

## 3. 模型选择及推理约定

本地代码已支持通过 `--bundle` 和 `--model-path` 选择兼容模型，不再把 md_wla 的 step55000 写成唯一可用模型。完整启动、查看、录制输入检查和切换方法见 [模型切换说明](model_switching.md)。入口脚本已发布到 Thor 与机器人的 `tools/` 单一副本（见 §1.1）。2026-10-15 已由新入口前台跑通 Revo2 job65887：`status` 报告 `model_loaded`/`interface_ready` 为真，`recorded-smoke`（Revo2 录制输入 `assets/inputs/recorded-request.json`）`passed: true`；旧 r2 单元为 inactive。冷启动后的第一次推理会超出计划有效期而失败，先做一次预热再跑 `recorded-smoke`。

使用所选 checkpoint 的配置、处理器和归一化资产，保持 BF16 模型 / FP32 state 与 noise、无外层 autocast、baseline、Euler4，以及 RGB/state/validity 同步 oldest-first。输出仍是原生 30 Hz、30 步 body token64 和左右各六维归一化手动作。相同输入输出约定的模型可复用身体和双手服务；不同具身、编码或推理结构需要单独适配。

模型包身份和训练来源从所选包读取。普通启动不要求提供 61877 的历史数值报告或误差接受文件，客户端检查实际选择是否一致，而不是固定模型白名单。旧 step55000 的跨设备数值一致性失败记录保留，新模型的加载或一次推理成功不继承旧模型的实验结论。

历史评估纪律来自训练仓库已认证源码中的 evaluation runbook 与 G1 setup；本地那份快照随 `experiments/job61877-d2-local-20261009-r1/` 于 2026-10-14 删除，需要时按训练源 commit `95cfdf86194a148684fb8971d4c12a112b26c655` 重新取得。其中 Aloha/SONIC66 示例的手语义不适用于本 BrainCo 模型。

## 4. Thor：日常只读检查和录制输入推理

以下命令在 Thor `nvidia` 用户 shell 中执行。显式指定当前模型包、录制输入和已有输出目录；不会启动或停止模型、机器人服务。

`--output` 必须是一个**已存在**的目录（工具既不创建目录、也不要求 `experiments/` 具备特定权限），每次调用在那里写入一个 `<UTC时间戳>-<命令>.json`，失败记录同样保留，已存在的同名报告不会被覆盖。操作者决定证据落在哪里，工具不会在部署根下自行新建运行目录。

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-thor/bin/activate
BUNDLE=/absolute/path/to/selected/bundle
OUTPUT="$PWD/experiments/operations"   # 已存在；也可用任何属于本用户的目录
python tools/md_wla_thor_ops.py status \
  --root "$PWD" --bundle "$BUNDLE" --output "$OUTPUT"
python tools/md_wla_thor_ops.py recorded-smoke \
  --root "$PWD" --bundle "$BUNDLE" --request assets/inputs/recorded-request.json --output "$OUTPUT"
```

状态检查核对当前启动记录、实际模型身份、进程及监听端口归属。`model_loaded` 与 `interface_ready` 表示加载和接口正常；`recorded_inference_checked` 单独表示本次服务实例通过录制输入检查。录制检查只捕获未过期的模型动作，不发送机器人命令。

**前置条件**：`status`/`stop`/`recorded-smoke` 只适用于参数化服务入口写入的 `service/current-run.json`（schema `wla.deploy.thor_model_service_launch.v1`）。现场旧 r2 服务的指针是另一个 schema，会得到 `ValueError: current-run differs from selected model or no-robot scope` 这类明确的边界拒绝，而不是猜测结果。`--output` 指向的目录必须已存在；`experiments/` 被整目录删除后，第一次启动会按需重建运行目录，`status`/`stop` 只对当前运行实例有效。

成功报告应同时有 `passed: true`、`robot_commands_sent: 0`。`physical_control_ready: false` 和 `strict_numerical_parity_passed: false` 是本阶段的正确边界。模型环境与 CPU bridge 环境继续分别复用，无需随 checkpoint 复制环境。

服务仍只绑定 `127.0.0.1:18077`，接口是 `GET /receipt` 和 `POST /infer`，没有热切换接口。`service/current-run.json` 是当前启动记录的指针；实时状态以检查入口返回的本次运行状态为准。

### 3.1 按时间选帧的无动作入口

`md_wla_plan_bridge.py` 的 `offline` 和 `recorded-smoke` 模式保持无动作发布，只检查请求响应并保存剩余动作数据。新版本显式接收 `--bundle`，不固定绑定旧模型或旧输入：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-bridge/bin/activate
OUT="$PWD/experiments/plan-capture-$(date -u +%Y%m%dT%H%M%S.%NZ)"
python tools/md_wla_plan_bridge.py recorded-smoke \
  --bundle "$BUNDLE" --request assets/inputs/recorded-request.json --output "$OUT"
```

保留原始一秒动作窗口，丢弃已经过期的前缀。诊断 `captured_ticks` 是文件中捕获的样本数，实际 `control_ticks` 与 `robot_commands_sent` 为零，手动作不会转换成 SDK 命令。失败记录保留，重试使用新输出目录。旧固定版本的结果见 历史计划捕获记录（`../experiments/job61877-plan-bridge-20261012-r1/README.md`），不作为新模型的检查结果。

## 5. Thor：仅在获准管理该模型服务时启动或停止

**模型服务是前台命令行进程，不再由 systemd 管理。** 2026-10-30 起现场三份单元都已
`stop` + `disable`（单元文件保留，只作回退查阅）：

| 单元 | 状态 | 说明 |
| --- | --- | --- |
| `md-wla-job61877-brainco-approved-r2.service` | 已停止并禁用 | 旧 r2 入口；其 launcher 校验的 runner 已归档到 `experiments/_archive-20261014/tools/`，**该单元已无法重启服务** |
| `md-wla-brainco-approved-r2.service` | 已停止并禁用 | 参数化入口 `tools/launch_thor_model_service.py` + `.venv-md_wla-thor` |
| `md_wla-thor.service` | 已停止并禁用 | 上一代参数化入口 |

不要把这些单元 `enable` 回去，也不要同时跑两份模型服务。启动方式：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
# --bundle / --model-path 与两条 MD_WLA_ALLOW_* 许可照抄 relay 回执里的 service.start
.venv-md_wla-thor/bin/python -B tools/launch_thor_model_service.py \
  --root "$PWD" --bundle <release>/bundle --model-path <backbone> \
  --python "$PWD/.venv-md_wla-thor/bin/python"
```

日志直接打在终端；`Ctrl+C` 请求正常退出。切换 bundle 是一次现场动作：模型服务没有热切换接口，
旧进程持 `service/launcher.lock`，新进程在锁未释放时会拒绝启动，所以顺序必须是**先停旧再起新**。

```bash
# 仅在该次发布未获准停止此模型服务、且没有控制链依赖它时执行
python tools/md_wla_thor_ops.py stop \
  --root "$PWD" --bundle releases/md_wla-revo2-job65887-step2200/bundle \
  --output "$PWD/experiments/operations"
# 随后按 [模型切换说明](model_switching.md) 启动并核对 status / 录制推理
```

以上都不是机器人急停。禁止宽泛 `pkill`、停止相机/遥操作服务，或通过停止模型推理冒充硬件 disable。新入口的 `status` 与录制输入检查分别确认加载和推理；启动返回不等于推理检查完成。通用模板同样使用 `Restart=no`，失败后先查看本次运行日志。

## 6. Thor：被动检查现有机器人数据流

在机器人已有相机及手部反馈发布服务运行、且允许被动观察时执行：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-bridge/bin/activate
python tools/md_wla_passive_sensors_r1.py
```

该工具最多订阅 15 秒，目标各接收 20 条消息；只有两个 ZMQ SUB（订阅）连接：

- 相机：`tcp://192.168.103.74:5555`，检查 `ego_view` RGB 为 640×480。
- 手反馈：`tcp://192.168.103.74:5561`，检查现有反馈协议及消息序号，保存双手原生值和故障字段。

结果和第一帧图像保存在 Thor 的 `experiments/passive-sensors/<唯一运行ID>/`。`passed` 只表示这两路传输/消息格式检查成功；必须另外查看手部 `valid`、`fault`、`accepted_mode` 和采样年龄。它不会打开相机设备、打开串口、映射手坐标、构造完整 WLA 实时观测或请求模型推理。

直接 Wi-Fi 数据链路不经过 AGX 转发，但反馈发布者自身仍可能依赖 AGX。正式双机独立性需要另行验收，不通过本检查推断。

若订阅超时，先记录故障并核对地址和既有服务，保持现场服务不变；不得隐式启动第二个相机/手控进程。

## 7. 机器人：构建产物检查，不运行控制器

机器人侧 SONIC（把 64 维身体 token 转换为身体控制输出的控制器）源码根为：

`/home/unitree/lsy/md_wla_deploy/sonic-controller`

在机器人 shell 中仅检查产物和已保存的构建回执：

```bash
ROOT=/home/unitree/lsy/md_wla_deploy
ldd "$ROOT/sonic-controller/target/release/g1_deploy_onnx_ref"
python3 -m json.tool "$ROOT/sonic-controller/native-build-receipt.json"
fuser /dev/ttyUSB0 /dev/ttyUSB1
```

`fuser` 不加 `-k`，只查看所有者；无访问权限或无输出不能自动证明端口空闲。`ldd` 不应存在 `not found` 或 AGX 的 `/mnt/data` 依赖。

受控源码移植保留 `--hand-backend none`，用于关闭 Dex3 手部 DDS 输出；**现场默认仍是 dex3**，未来 BrainCo 启动必须显式指定 `none`。BrainCo 手部由独立且经标定的通道负责，不能把六维动作直接当作 Dex3 或 Revo2 SDK 六通道。

构建成功仅证明本机工具链和库可链接。ONNX Runtime CPU 推理、TensorRT 解析、TensorRT 引擎构建、引擎数值验证和控制器实机运行是不同验收层次。TensorRT 对 INT64 权重的转换/截断警告必须保留并核实；解析成功不等于引擎语义一致。

复用独立验收的 decoder 时，按 engine 交付报告（`../experiments/job61877-decoder-engine-20261012-r1/report.md`） 核验机器人文件 `experiments/job61877-decoder-engine-20261012-r1/policy_model_decoder.trt` 对应的 ONNX、原生缓存头、GPU 和 TensorRT 环境。该文件在实验目录中，不是现有策略资产已切换的证明。已有零控制测试使用合成反馈，只执行解码推理；不能把它当作真实身体状态 shadow 或实时控制循环验收。

需要重新编译时，先确认本机负载允许，再使用部署源码根下的 `rebuild-native.py`；该脚本仅 configure/build，不运行控制器。保留 Ubuntu20.04 / glibc2.31 / GCC9 / CUDA11.4 / TensorRT8.5 系统环境，不复制 AGX 的 CUDA12/TRT10 引擎，不升级系统以规避移植问题。

**原生控制器主入口尚不是无副作用检查命令。** 本文不提供自动启动行；即使 `--help` 也先静态确认不会初始化真实控制通信。离线引擎构建应使用独立、无 DDS/串口的工具，不能通过启动控制器顺带完成。

## 7.1 完整 WLA 控制器候选的独立构建与部署

完整候选采用一个新的 `md_wla-native-*` 目录（本机放 `/tmp` 下即可）；2026-10-19 r13 修复起，
机器人侧同名临时构建目录也位于 `/tmp`，不再新增 `experiments`。保留现役源码、旧二进制、decoder 和旧 `estop.sh`。当前启动候选为 2026-10-13 r3：未使能身体反馈与 DDS 退出修复（`../experiments/job61877-native-fullbuild-20261013-r3/report.md`）。r2 部署记录（`../experiments/job61877-native-fullbuild-20261013-r2/report.md`） 和 r1 构建记录（`../experiments/job61877-native-fullbuild-20261013-r1/report.md`） 保留为历史证据。r2 的实际启动暴露了首包超时与身体反馈的循环依赖，不能再作为当前启动候选。后续修复必须创建新目录，不能把旧产物的回执用于新二进制。

以下工具从本工作站使用，依次完成源码生成、机器人本机完整构建和无设备信息检查：

- `src/md_wla_deploy_kit/prepare_md_wla_native.py --output <新的本地候选目录>`：基于仓库 `assets/agx-sonic-source-20261012-r1/` 里的固定源码快照生成候选，不连接机器人；目录名必须是 `md_wla-native-*`，建议放在 `/tmp` 下。
- `src/md_wla_deploy_kit/build_md_wla_native_remote.py --candidate <该本地候选目录>`：经 Thor 的 SSH 管理跳转，在机器人 `/tmp` 下完整编译；不运行控制器，不下载 planner，不重建 decoder。
- `src/md_wla_deploy_kit/stage_md_wla_native_remote.py --candidate <该本地候选目录>`：校验完整构建回执，仅执行新二进制的 `--md_wla-build-info` 提前返回分支；并用机器人 `tools/stop_native.py check --binary <该二进制>` 做无信号的进程身份检查（不再往候选目录里安装代码副本）。

这些步骤完成的是候选文件部署。`--md_wla-build-info` 不构造控制器，与普通启动分开；不得把旧二进制当作支持该参数。

停止入口是仓库代码 `scripts/stop_native.py`，由同步工具落到机器人 `tools/stop_native.py`；它只接受显式 `check` 或 `stop`，必须给出 `--binary` 路径，只按路径/进程匹配，不绑定 SHA。`check` 返回 4 且匹配进程为空，表示尚未运行，不表示停止验收通过。旧根目录 `estop.sh` 仍只匹配旧控制器，不能用于停止新候选。专用停止入口仍只覆盖身体进程，不是双手或整机硬件急停。

启动修复的无硬件测试、完整构建、无设备信息入口以及现场动作/停止验收分别记录；前三者不能代替现场授权和物理验收。

### r3 未使能身体反馈

r3 在未使能阶段即可从真实 LowState 发布 29 关节位置和速度，不需要 Thor 先发送动作。**电机启动门**只有两个条件：**操作者在机器人终端请求启动**（`]`）与**当前有一条有效动作行**；这一处没有定时器，`StartupAuthorization` 只是一个原子标志位，等待不会自行到期。首条有效动作被接收后仍执行原有 100ms 失联保护、计划/行有效期与显式操作员启动要求。等待期间不会自动接管身体控制，故障后不能在同一会话重新使能。

**接收第一行原本有 300 秒硬上限（r5 及更早）。** `native/md_wla/lease_guard.hpp` 的 `kInitialObservationWait = 300 * kSecond`：守卫在接收端启动时武装（`Start()`，在模型加载之后），此后若一条有效行都没被接受，就在启动后 300 秒 fault 为 `md_wla_initial_observation_wait_timeout`，控制器随即按正常停止路径退出（`returncode 0`）。**没有任何行到达**与**所有行都被拒绝**（会话/计划回放、`plan_precedes_receiver_start`、时刻窗口不适用等）在日志上无法区分，两者都只是"没有 `latest_`"，都会以同一条 fault 结束。

**2026-10-16 r6 起，这个上限变成显式部署选项，默认不限。** 新二进制接受
`--wla-initial-observation-wait-s <秒>`（机器人入口同名参数 `tools/md_wla_robot_start.py --initial-observation-wait-s`）：

- **0（默认，也是不传时的行为）= 一直等**：接收端会保持武装，直到发送端就绪。等待不改变任何权限——没有行就没有 ticket、没有电机写入、没有 MotionSwitcher 接管，操作者启动门仍然要求"按键 + 当时有一条有效行"。
- 正数 = 到点仍没有第一条有效行时按老路径故障退出（给"必须 fail closed"的运行留口子）。

配套的可诊断性：等待期间 WLA 启动线程每 5 秒打印一行
`[WLA wait] no applicable row: guard_status=… last_rejection=… operator_start=… lowstate_fresh=… initial_observation_wait_s=…`，
`last_rejection` 直接给出守卫拒绝上一条行的原因（`session_or_replay`、`plan_precedes_receiver_start`、`no_applicable_row`、`plan_replay` 等）。启动横幅也打印实际生效值：
`[WLA] action_session_matching=0 initial_observation_wait_s=0 (wait indefinitely)`。

> **2026-10-16 更正（推翻本文 10-15 的推测）**：10-15 写的「源码里没有启动定时器、300 秒退出更像 SIGHUP」是错的。10-15 的三次约 300 秒退出与 10-16 的两次是同一件事：接收端在 300 秒内没有收到任何有效 `wla_pose` 行（10-16 那次 Thor 侧入口根本没跑到发布阶段；原清理日志已移至 `docs/archive_index.md` 所列仓库外本地归档）。旧二进制不打印 `guard_fault`，所以看不出原因；`20261015-r1` 补丁的关闭行会打印 `guard_status`/`guard_fault`，一次就指出了原因。`prepare_md_wla_native.py` manifest 里删掉的 `initial_observation_wait_seconds` 与守卫上限是两回事：manifest 那句只是描述错误的文档字段，守卫常量一直在源码里，r6 起才由构建期固定值改为运行期选项。现场起控制器仍建议放进 `tmux`。

`g1_debug` 的 WLA 专用消息使用 `md_wla.body_observation.v1`，包含关节名、单位、序号、会话及 `source_monotonic_ns`。该时间是机器人侧 DDS 接收时间，不是已标定的传感器采样时刻；`ros_timestamp` 保持 0。原安装 `LiveSensors` 未被原位修改；新的独立 `scripts/md_wla_observations.py` 显式读取身体 DDS 接收时间及相机 `frame_metadata.ego_view.host_monotonic_ns`，使用当前时钟证据转换到 Thor，并保留 `host_observed_diagnostic` 限制。实际部署、时钟假设和当前接入状态见 真实观测接入记录（`../experiments/job61877-live-integration-20261013-r1/REPORT.md`）。WLA 手状态仍来自独立真实反馈和已验收的坐标转换文件，不从身体消息填零。

r3 的 `live-shadow` 入口使用 `--observation-binding`、`--clock-map`、`--clock-evidence`；身体发送入口检查 binding/session 和时钟证据一致。现场配置仍需引用实际物理标定文件、当前相机/手部/身体进程身份及明确任务描述。相机流、手部实例或机器人 boot 改变时重新生成绑定和新会话，不能自动接受新身份续跑。已失效的时钟文件不能复用或延长。

获准进行有界未使能检查时，可从工作站运行 `src/md_wla_deploy_kit/observe_md_wla_native_remote.py --candidate <已构建并 staged 的本地候选目录>`。工具只启动一份精确匹配的控制器，使用不写入按键的私有终端，20 秒后向其自有进程发送 SIGTERM；不会启动 Thor 动作发送端、自动重试或强杀。成功退出后身体反馈停止，这是一次检查，不是常驻控制服务。

## 8. 从被动检查到 live_shadow 的前置条件

`live_shadow` 指读取真实相机、身体和手状态并运行模型，但不发送动作。进入此阶段前仍须完成：

1. 身体反馈的实际 joint order、单位、采样时间与源状态到训练 state64 的转换核验；不是仅确认 DDS 收到数字。BrainCo 契约用 `raw_state43`，Revo2 契约用 `raw_state41`（29 关节 + 左右各 6 个 SDK 归一化通道），由 `scripts/md_wla_revo2_live.py` 从同一批现场测量转换，禁止把一种布局当成另一种使用。
2. 相机、身体和双手的来源时钟映射、年龄/时延限制、缺失历史处理；不能用接收时刻代替已证明的采集时刻。
3. 手部反馈到训练手坐标的映射：两个契约都只接受用户确认过的恒等映射。训练手通道与 SDK 反馈/命令共用同一套 6 个通道名（`thumb_flex, thumb_opposition, index, middle, ring, pinky`），单位同为归一化 `0..1`，`feedback_matrix = I`、`feedback_bias = 0`。部署时按归一化 `[0,1]` 透传，不做弧度换算或顺序置换；Revo2 契约不接受 BrainCo 的标定矩阵路径（`HandMapping` manifest），因为那会改变手部语义。
4. 可追溯的手部身份、实际设备/SDK 身份、site profile 和 source-lock。BrainCo 用 `brainco.revo2.calibration.v1`；Revo2 用用户确认的恒等映射文件（`md_wla_brainco.user_confirmed_hand_mapping.v1`）。启动参数中声明的序列号不能当作本次直接查询到的设备身份证据。
5. 保留三路历史、有效性和精确 prompt/precision/normalization 约定，初始化推理状态并丢弃旧动作。当前固定端口入口不要求共享机器人控制 session，换模型也不新增 session 配对。

上述条件未满足时，停留在“传输检查 + 录制输入推理”，不填零手状态或伪造标定来声称完整实时链路已经打通。

## 9. live_control 需另行授权和现场验收

入口身份必须分开核对：本地 `experiments/job61877-token-bridge-20261012-r1/thor_live_bridge.py` 是独立的实验桥接脚本，不能把已安装 `md_wla.deploy.brainco.action_clock.PlanClock` 的按计划时间选帧逻辑当作它的验收依据。该实验脚本的字节对齐检查不构成实时控制验收；使用前须解决并复核 本地桥接离线验收（`../experiments/job61877-preaction-stop-20261012-r1/bridge-offline/README.md`） 记录的问题。该离线结果也不能冒充原生接收端测试或证明它已部署到 Thor。当前不应使用该实验目录中的 live 发包示例执行真机动作。

`live_control` 会下发真实旧遥操作到本系统的受控交接、已验证的原生 decoder 引擎、过期计划/断连/停止行为，以及本次明确的动作授权。

先在同一标定场景和初始化下完成录制 grasp/lift/place 控制，再解释 WLA 实机任务表现。单次工程检查不是 held-out benchmark；校准和数据划分限制应持续写入实验报告。

所有输入、运行快照、日志、图像、轨迹、视频和报告写到 `experiments`。`docs` 只存操作说明；失败记录保留，重试使用新目录，不覆盖旧证据。
