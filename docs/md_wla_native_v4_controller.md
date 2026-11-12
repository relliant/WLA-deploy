# 正式控制器：SONIC 原生 ZMQ + protocol v4

这是当前唯一运行链路。身体控制器用 SONIC 自己的 `--input-type zmq` 与
protocol v4 token 输入；Thor 只负责推理并发布 token，不再有任何租约、会话身份、
反重放或动作授权用的跨机时钟。观测与只读目标遥测仍使用时钟映射，不能混淆。

> **手部迁移（2026-11-03）：** 本文中的旧 arm/enable、身体 heartbeat、固定 run-id 与手部 heartbeat
> 说明不再是当前手部协议。physical executor 固定本机 5560，由独立 source 选择 Thor policy 或 AGX glove；
> hand permit 后新行单发，无 arm/body interlock，200 ms 超时 cancel + SDK stop。当前手部说明见
> [Revo2 手部命令链](md_wla_revo2_hand_control.md)；下方旧段落只保留作控制器历史背景。

> **身体 token 策略更新（2026-11-05 源码，2026-11-12 已随切源插值一起部署）：** 新 native_v4
> 不再因 token 年龄自动回退。交权并收到新 token 后，断流仍使用最后 token；`p/P` 仍禁止
> Thor token，手臂保持实测姿态、腿腰本地平衡，`[` 恢复必须收到按键后的新 token。
> 保持 token 不是保持关节位置。当前安装的构建信息报告 `token_timeout_supported=false`。
> 手部 200 ms 租约、Thor 的 1 秒计划窗及观测/时钟检查均不变。

## 0.1 SONIC 版本：v1.1

2026-10-29 起控制器载荷切到 **SONIC v1.1**（`assets/sonic-v1_1/`），v1.0 载荷
留在 `assets/sonic/` 不动，回退只是改 `tools/md_wla_controller.py` 里的一个路径。

为什么不是改个目录名：

| 项 | v1.0 | v1.1 |
| --- | --- | --- |
| encoder 输入 | 1762 | **1751** |
| decoder 输入 | 994 | 994 |
| token | 64 | 64 |
| anchor orientation | `motion_anchor_orientation_10frame_step5` | `motion_anchor_orientation_heading_10frame_step5`（按机器人朝向归一化） |
| 训练特性 | — | robot-heading-normalized target + wrist-pose augmentation |

encoder 与 decoder 宽度不同，旧配置喂给新 encoder 会静默错位，所以三件载荷必须成套替换：
`model_encoder.onnx`、`model_decoder.onnx`、`observation_config.yaml`。

三处校验同时存在，任何一处不匹配都拒绝启动：

1. 入口 `tools/md_wla_controller.py` 读 `observation_config.yaml`，核对 64 维
   fp32、12 个 encoder 观测名称与 g1 mode-0 站立契约（`verify_sonic_v1_1_contract`）；
2. 控制器构造时 `md_wla::ValidateSonicV11ObservationConfig` 再核对一次观测名称，
   `PrepareLocalStationaryReference` 核对 1751/994/64 三个宽度；
3. `--local-policy-contract-check <config>` 与 `--local-policy-engine-check`
   在无设备状态下就能分别验证配置契约和引擎宽度，安装脚本两者都跑。

### 硬件增益缩放

官方 v1.1 的部署命令带 `--motor-kp-scale 4,10=1.5 --motor-kd-scale 4,10=1.5`：
4 和 10 是左右踝 pitch，官方文档说明这组刚度改善整体稳定性和**手腕跟踪**。
本仓库已移植同样的语义（`native/md_wla/motor_gain_scaling.hpp`）：

| 项 | 行为 |
| --- | --- |
| 语法 | `<motor-list>=<factor>`，例如 `4,10=1.5`；列表可用逗号分隔单个下标或闭区间 `4-10` |
| 取值范围 | factor 属于 (0, 4]，`15` 这类笔误在启动时被拒绝，不会到达电机 |
| 生效位置 | DDS 写入前对 `kp`/`kd` 逐关节相乘——本地站立、Thor token、阻尼停止三条路径一致 |
| 配置位置 | 机器人 `deploy/site.json` 的 `motor_kp_scale` / `motor_kd_scale`；缺省则保持内置增益 |
| 可见性 | 启动打印 `[v4 profile] motor gain scale kp=... kd=...`；`--md-wla-build-info` 报告 `motor_gain_scaling=per_joint_factor` |

配置示例（机器人 `deploy/site.json`）：

```json
{ "motor_kp_scale": "4,10=1.5", "motor_kd_scale": "4,10=1.5", "token_max_age_ms": 1000 }
```

增益属于**这具机器人**的硬件属性，不随模型变化，所以放在站点配置而不是命令行历史里。
改完必须重启机器人会话才生效。

`token_max_age_ms` 是**旧二进制兼容项**（控制器参数 `--token-max-age-ms`，旧内置缺省 500，
现有站点值 **1000**）。启动器仍传递该值，避免旧二进制意外退回 500 ms；新版只解析并提示
deprecated/ignored，不以它触发本地回退。`token_age_ms` 仍报告真实接收年龄。
2026-10-30 的现场记录显示，旧发送端在时钟续期时关闭旧观测源、
重建推理流，出现过 **2.70 s** 的发送空档，超过这个阈值，会触发本地参考回退和恢复时的
3 秒混合。这是“软一下再继续”的可能原因，不代表已经证明电机失去力矩。
现发送端让旧源继续服务，后台预热新源，待历史完整后再切换；保留正在执行的计划、
未完成推理和发送节拍。已经发送过的计划保留原时钟映射，既不重播也不延长计划。
上述历史修复没有继续增大 token 超时。当前 Thor 仍在旧映射真正到期且新源未就绪时停止发送；
新版 G1 会继续使用最后 token，不因这一断流自动切源，显式暂停和其他故障停止门不变。

**v1.1 模型尚未物理验收。** 交权、断流回退、双手、`o`/`O` 与长时间运行仍需单独验收。

## 0.2 验收状态

**当前安装（2026-11-12）：发布名仍为 `md_wla-g1-controller-native-v4`，profile `native_v4`。**
二进制为 `73fa071c4ad5a5583f68868fe09548b9c0fd2f6ab6287986c59614a080496e41`、
5,782,256 字节，正式路径仍是 `assets/native-controller/g1_deploy_onnx_ref`。
已完成机器人本机构建、库路径检查、契约与引擎无设备自检、入口 dry-run 与原子替换；
部署过程没有启动控制器、没有发送动作。操作者随后实机交权确认切入 Thor 时的动作跳变消失。
本次部署记录见
[deploy/logs/diagnose/native-v4-source-handover-20261112.json](../deploy/logs/diagnose/native-v4-source-handover-20261112.json)。
上一版（2026-11-05 构建，`f589c9de…`，5,807,592 字节）保留在机器人
`assets/native-controller-rollback-20261112`。

上一版（2026-11-01）的部署记录见
[deploy/logs/diagnose/native-v4-arm-feedback-20261101.json](../deploy/logs/diagnose/native-v4-arm-feedback-20261101.json)，
对应二进制 `eb6ca0ae…`（5,790,784 字节），回退目录 `assets/native-controller-rollback-20261101-arm-feedback-r1`。

2026-11-01 操作者报告 `p` 后身体失去支撑。旧实现将腿/腰的实时策略输出与一个冻结目标
做 3 秒混合，起始权重为 0，削弱了闭环平衡修正。当前实现稳态只混合手臂 15–28 号电机，
腿/腰 0–14 号电机直接使用当次策略输出（只在 local→Thor 边沿的 0.5 秒内加偏移消退，
见下）；暂停时手臂仍保持按键时测量姿态。
上一版构建信息为 `source_blend_scope=arms_only`、`base_target_filter=unfiltered_live_policy`。
当前安装的构建在 **local→Thor** 的来源边沿另对腿腰 0–14 加 0.5 秒 smoothstep
初始偏移消退：`delta0=live_first-origin`，输出 `live_now-(1-alpha)*delta0`。首帧严格等于
切换前起点，末帧严格等于当时 live 目标；Thor 计划中途换 chunk 不触发，回本地或暂停立即取消。
该方案不是持续 slew/rate limit；live 目标变化在代数上不缩放，但这不证明时序导数相等，
更不证明物理支撑或平衡安全。
构建信息因此改报 `base_target_filter=bounded_source_handover_offset`，不得再解释为腿腰全程未过滤。
手臂 15–28 的既有 3 秒 `PolicyHandover` 与暂停姿态覆盖保持不变。

**2026-11-12 现场观察：** 操作者按下 `[` 交权时不再看到原先的大幅跳变。这是对
“切入瞬间跳变”这一具体现象的观察，不等于全身平衡安全验收；0.5 秒仍是候选参数，
构建信息保留 `base_source_handover_physical_balance_verified=false`。
尚未记录切源前后的 decoded/commanded 遥测，因此没有量化残余跳变幅度。

**历史身体 token 交权验收（2026-10-21）** 对应旧二进制 `a47055f5…`、5,772,176 字节，
不是本次新构建的物理验收。历史记录已移至 `docs/archive_index.md` 所列仓库外本地归档。

历史构建现场验证的两项：身体 token 交权，以及**断流回退**——Thor 发送器退出后，控制器在 token
过期后自动回到本地静止参考闭环，身体保持授权，无故障无停机。

**本构建尚未验收的项目**：断流回退、三路实时遥测、双手实际动作、
`o`/`O` 停止、长时间运行、跨机器人迁移。
这些项目需要单独验收，本页其余内容描述设计意图，不是验收结论。

调试时看每 5 秒一行状态即可判断链路所处阶段。`[` 按下与来源切换会立即打印，不受这个节流影响：

```text
[v4 profile] latched=1 token_intake=1 token_age_ms=12 motor_started=1 encoder=0 source=thor_token
```

### 终端日志音量

默认只保留两行以内的稳态输出：

| 输出 | 频率 | 说明 |
| --- | --- | --- |
| `[v4 profile] ...` | 5 s，或状态变化时立即 | `latched`/`token_intake`/`source` 判断链路阶段 |
| `Loop timing - ...` | **默认关闭** | vendor 原始计时行；设 `MD_WLA_LOOP_TIMING=1` 才打印 |
| `[Token Flow] ...` | **默认关闭** | 同样由 `MD_WLA_LOOP_TIMING=1` 开启，每约 1 秒输出 |
| ZMQ 逐包调试 | **默认关闭** | 原生控制器显式指定 `--zmq-verbose` 才输出 |

`Loop timing` 原本每秒一条、每条约 200 字符，在终端里会把按键回显和状态变化顶出屏幕。
它只在分析控制周期耗时时需要，所以改成按需开启：

```bash
MD_WLA_LOOP_TIMING=1 python3 -B tools/md_wla_robot_session.py --enable-hands \
  --thor-address 192.168.123.222
```

启动期的观测配置解析仍会打印几十行（一次性），机器人墙体状态与手部就绪行不受影响。

2026-10-30 源码修复了 token 接收与单帧站立参考播放的冲突：收到 v4 token 不再设置
`operator_state.play`；安装的静止参考不再参与播放帧推进。否则每个 token 都可能触发
`local_stationary_default_angles completed` → `Reset heading state`，在控制路径中反复重置、刷屏。
静止参考按对象身份识别，其他动作仍保留原来的播放完成行为；首次朝向初始化和显式重置不受影响。
此修复已包含在 2026-10-30 的新二进制中；单独同步 Python 工具不会生效。
本地生成代码回归通过不代表实机摆动已消除；安装后还需核对重置日志、控制周期及关节目标/实测轨迹。

- `latched=0` → `[` 没生效（终端焦点或按键未被读到）
- `token_intake=1` 且 `token_age_ms` 很大 → 正在使用较旧 token；新版不会仅因此切源
- `token_age_ms=-1` → 尚未收到当前交权所需的新 token，正常情况下 `token_intake=0`
- `motor_started=0` → 身体还没授权，`]` 未生效或启动序列未完成
- `source=local_reference` → 正在用本地静止参考闭环，没有消费 Thor token

## 1. 这条链路的组成

| 环节 | 位置 | 契约 |
| --- | --- | --- |
| 身体控制器 | 机器人 `assets/native-controller/g1_deploy_onnx_ref` | 原生 `ZMQEndpointInterface`，topic `wla_pose`，端口 5556 |
| 身体 token 报文 | Thor → 机器人 | 1280 字节 protocol-v4 JSON 头 + 264 字节载荷（`token_state` f32[1,64]、`frame_index` i64[1]） |
| 手部命令 | Thor → 机器人 | `revo2.command.v3`，5560，200 ms 租约 |
| 身体心跳 | 机器人 → Thor | `sonic.body_control_status.v1`，5557，topic `sonic_body_control`，200 ms 租约 |

报文头里仍带一个 `wla` 对象，但原生 v4 解码器只读 `v/endian/count/fields`，多余键被忽略。
它不再是授权依据，只用于人工排查。

## 2. 控制语义

```mermaid
flowchart TD
  Key1["操作者按 ]"] --> Ramp["默认站姿 ramp，进入 CONTROL"]
  Ramp --> Local["本地静止参考闭环 (encoder + decoder)"]
  Key2["操作者按 ["] --> Token["消费 protocol v4 token"]
  Token -->|"无新 token，继续使用最后 token"| Token
  Local -->|"已按 [ 且收到按键后的 token"| Token
  Token -->|"p/P"| Pause["保持实测手臂姿态；腿部本地站立"]
  Local -->|"p/P"| Pause
  Pause -->|"[ 且收到新的有效 token"| Token
  Token -->|"写失败 / 传感器故障 / o/O"| Fault["粘滞停止"]
```

- **没有总时长限制。** 控制器不会因为运行时间、缺 token 或缺流而退出。
- **没有 60 秒验证窗口。** 该窗口只存在于冻结的 r17d/r18 候选。
- **发送端不重播过期行，接收端保留最后 token。** Thor 不钉住第 29 行、不延长计划；
  新版 G1 在接管后不因 token 年龄切回本地，直到新包覆盖、显式暂停或其他既有停止条件。
  这不是固定关节姿态：decoder 仍结合实时反馈输出目标。
- **来源切换保留 3 秒手臂混合。** 起点优先取新鲜的切换前命令（这不冒称 DDS 已接受），
  否则取新鲜实测关节位置；两者都不可用或非有限时本次命令 fail closed，不静默放行 Thor 目标。
  同一来源边沿还给腿腰 0–14 加 0.5 秒初始偏移消退；稳态与计划
  chunk 替换不触发。仅 token 变旧不会触发来源切换。
- **身体侧不看跨机时间戳。** Thor 仍用时钟映射配对观测；续期处理阻塞会间接造成断流。

### 暂停和恢复

机器人终端按 **`p` / `P`** 暂停：捕获一次新鲜实测手臂位置，持续保持电机 15–28
（含手腕）的关节位置，腿和腰继续本地站立闭环。重复按键不会重新采样姿态。
控制器持续运行，暂停不会释放身体控制权或关闭手部代理。

机器人终端按 **`[`** 后，必须收到按键之后的新 token 才解除手臂保持，再按原有 3 秒
来源切换混合恢复。该暂停/恢复流程只控制身体；通用手部执行器不读取 `operator_paused`
或身体心跳。手部 `hold` / `stop` 仍按发送端的显式命令语义处理，200 ms 没有新鲜有效目标时
执行器启动 cancel 并等待有界 SDK stop；这不是硬件急停或物理保持证明。
状态行的 `paused=1` 只表示身体保持仍生效。

`o` / `O` 仍是身体停止动作，`Ctrl+C` 仍是退出进程；两者不是暂停，也不能替代硬件急停。

## 3. 手部执行器与身体状态

`--enable-hands` 让机器人会话管理选定的手部模式，但不再让身体控制器授权手部动作。
默认 `reuse` 复用常驻执行器并启动本次 policy source；`agent` 创建临时执行器，`none` 是
`reuse` 的 deprecated 兼容别名，`disabled` 才是不运行手部链路。

身体控制器仍发布自身状态，供身体诊断使用；DDS 写入和 `armed` / `enabled` 状态不构成
手部 permit、arm 或 interlock。手部发布只要求操作者显式给出 `--permit-hand-actuation`，
每个新计划行单发一次。执行器反馈只用于 health 与诊断，不是自动推进序列。

### 退出后手部启动失败

2026-10-30 的失败日志为初始 `read_holding_registers(address: 901, count: 1)` 超时，
最终 `connect_or_identity_failed`；同样端口配置随后又能成功。现入口仅对此特定启动错误
最多尝试 3 次，每次完整停止旧代理、间隔 3 秒后再启动，成功 ready 才允许身体控制器启动。
身份不匹配、串口被占用及其他故障不会套用此重试。串口超时的底层原因仍待实机复测。

手部代理使用独立进程组，退出先关闭 owner 通道并等待 SDK 收尾；超时才清理本次启动的
进程组，避免只杀 launcher 遗留串口子进程。正常退出后的 `owner_channel_lost` 是清理事件。

2026-11-02 的重启日志进一步确认两项部署缺陷，现已修复并同步 G1：

- `5557` 无监听进程时，原始 TCP bind 探测仍被旧连接的 `TIME_WAIT` 拦住。
  探测改用 `SO_REUSEADDR`，保留监听检查、进程检查和控制器锁；没有启用
  `SO_REUSEPORT`。本机真实 TCP 连接回归覆盖退出后立即重绑和仍有监听者两种情况。
- policy 手部启动器显式设置 `--shutdown-timeout-ms 5000`。代理原默认值仅 1000 ms，
  SDK close 的固定 settle 就要 1000 ms，另有 read/stop/close 与进程收尾开销。
  `physical-service-20261102T142716Z/sdk-operations.jsonl` 中左手 close 未完成、
  `workers_ended=1/2`；下一次失败启动也有相同的不完整收尾。5 秒预算仅影响退出等待，
  不修改 200 ms 动作租约、停止命令或设备身份检查。

这些证据确认退出等待不足，但不能证明它是后续 `901` 超时的唯一原因：同次右手已记录
close 完成，下一次仍连接失败。现场无人占用串口时，只读设备身份查询仍对双手超时；
USB 适配器和上游 hub 均为 active。软件修复尚未经实机启动—退出—重启验收。
应先恢复手部供电/RS-485 通信，再复测；不要通过跳过身份检查或反复强杀来启动。

本地相关测试 79 项通过；G1 使用真实代理收尾函数的无硬件测试中，1.15 秒收尾子进程
在旧 1 秒预算下被 SIGTERM，在新 5 秒预算下正常结束。两份脚本备份及哈希见 G1
`experiments/hand-restart-fix-20261102T063806Z/deployment.json`。本次未启动机器人控制器
或手部代理，只进行了设备身份读取。

完整重启机器人会话会改变手部反馈身份。原 Thor 发送端仍绑定旧身份时会报
`dual-hand measured feedback identity changed`，需要在新机器人会话就绪后重新启动 Thor
发送端。日常临时停动作使用 `p`，可保留同一会话。

## 4. 启动

当前部署后的现场前置：恢复 Thor `192.168.123.222` 的有线配置及到机器人
`192.168.123.164` 的直连路由。本次安装走机器人管理 Wi-Fi `192.168.103.74`；
管理 SSH 可达不是动作数据面验证，不要直接按下列有线命令启动。
机器人 `eth1` 已有 `.123.164`，需检查 Thor 一侧，不自动改绑为 Wi-Fi。

机器人（前台交互式终端；先确认相机与双手串口独占）：

```bash
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/md_wla_robot_session.py --enable-hands --thor-address 192.168.123.222
```

Thor（默认持续运行，`--duration-s 0`）：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
bash tools/md_wla_thor_live.sh '<本次任务指令>' 0 \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164 \
  --viewer
```

现场顺序：确认常驻执行器 health 与唯一 policy source → `]` 站立 → 确认站稳 →
启动 Thor 发送端；按需用 `[` 交付**身体** token。手部每个新计划行在显式 hand permit 下
直接单发，不等待 `[`、身体 heartbeat 或自动 arm 序列。反馈 `sdk_accepted` 等字段只作诊断。
显式 `hold` / `stop` 保留当前发送端语义；整机停止仍使用机器人本地 `o/O` 或硬件急停。

## 5. 能力损失（与租约版本相比）

- **没有远端 STOP。** protocol v4 头里没有停止字段；发送一个"停止包"会被解码成动作。
  Thor 终端的 `STOP` 只停止发布，不会停机器人。停止只有机器人本地 `o/O` 与硬件急停。
- **没有会话身份与反重放。** 任何能连上 5556 并按 v4 发包的进程都能驱动身体。
- **没有跨机时钟映射，也没有身体 token 年龄自动回退。** 本地接收时间只用于诊断及
  `[ 后必须收到新 token` 的门控；Thor 观测侧时钟检查仍保留。
- **没有运行期摘要或 Git 校验。** 入口只做结构检查（存在、非符号链接、在部署根内、
  可执行位）与 build-info/argv 能力检查。这不提供字节级防篡改证明。
- **"保持"是闭环跟踪静止参考姿态**，不是冻结关节。参考是默认站姿，从大幅伸手姿态回退会主动动作。

## 6. 无动作检查

```bash
# 机器人：相机、手部代理 argv、完整 native argv；不启动任何进程
python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run

# 机器人：只加载 encoder/decoder 与 CUDA graph，不构造控制器
assets/native-controller/g1_deploy_onnx_ref --local-policy-engine-check \
  assets/sonic-v1_1/model_decoder.onnx assets/sonic-v1_1/model_encoder.onnx

# 机器人：只解析 observation_config.yaml，验证 v1.1 契约，不加载模型
assets/native-controller/g1_deploy_onnx_ref --local-policy-contract-check \
  assets/sonic-v1_1/observation_config.yaml

# 机器人：二进制身份自检（aarch64，只能在 G1 上跑）
assets/native-controller/g1_deploy_onnx_ref --md-wla-build-info
```

新版 `--md-wla-build-info` 应返回 `controller_profile=native_v4`、`remote_stop_supported=false`、
`token_timeout_supported=false`、`token_retention=hold_last_until_operator_pause`、
`resume_requires_token_after_operator_key=true`、`total_duration_limit_seconds=0`。
仍报告 `token_max_age_ms=500` 的旧二进制没有本次能力，不能仅同步 Python 工具来取消其超时。
新版兼容解析 `--token-max-age-ms`，但会明确提示该参数被忽略。
本次遥测构建还返回 `body_targets_telemetry=true`、
`body_targets_schema=md_wla.body_targets.v1`。蓝色目标在转换到硬件顺序绝对弧度之后、
混合之前取样；琥珀色目标在最终 DDS payload 写入成功后取样，不是执行器确认。
完整字段、过期处理及 canonical raw 数据边界见 [Web viewer](md_wla_web_viewer.md)。

## 7. 生成新候选

```bash
python3 src/md_wla_deploy_kit/prepare_md_wla_native.py --native-v4 \
  --output /tmp/md_wla-native-<新时间戳>
```

生成器只在独立目录里组装源码，不编译、不部署。构建仍在机器人上完成（GCC9/CUDA11.4/
TensorRT8.5），产物先落到独立目录，验证通过后再 rename 到 `assets/native-controller/`。
构建目录是临时产物，不成为新的正式发布名称。远端地址显式选择：

```bash
python3 src/md_wla_deploy_kit/build_md_wla_native_remote.py \
  --candidate /tmp/md_wla-native-<新时间戳> \
  --ssh-alias unitree@192.168.103.74 --jump mondo-thor
```

## 8. 部署到 assets/native-controller

生成器只组装源码，构建在机器人上完成。构建产物**不能直接拷进** `assets/native-controller/`：
CMake 会把构建树的依赖目录写进 RUNPATH，`/tmp` 清理后二进制就起不来。必须先改成随包库路径。

优先使用本仓库 [`deploy/environments/install-native-v4.sh`](../deploy/environments/install-native-v4.sh)，
它拒绝覆盖既有 staging/rollback，修正 RUNPATH，校验 v1.1 载荷身份，并在切换前运行契约与
引擎无设备检查：

```bash
bash deploy/environments/install-native-v4.sh /tmp/md_wla-native-<新时间戳>
```

它同时把三件 v1.1 载荷装到 `assets/sonic-v1_1/`，`assets/sonic/`（v1.0）保持不动。
旧控制器保留在 `assets/native-controller-rollback-<UTC 日期>`；该目录不是日常启动入口。

以下是等价步骤的说明，不要对已经完成的安装重复执行。在机器人上
（把 `<新目录>` 换成 `/tmp/md_wla-native-*` 的实际名字）：

```bash
A=/home/unitree/lsy/md_wla_deploy/assets
S=$A/sonic-v1_1
STAGE=$A/native-controller-v4-staging

test ! -e "$STAGE" || { echo 'inspect existing staging first'; exit 1; }
mkdir -p "$STAGE/lib"
cp <新目录>/sonic-controller/target/release/g1_deploy_onnx_ref "$STAGE/g1_deploy_onnx_ref"
cp -p "$A/native-controller/lib/"* "$STAGE/lib/"
chmod 755 "$STAGE/g1_deploy_onnx_ref"

# $ORIGIN 必须原样传给 patchelf：用单引号，不要反斜杠转义，
# 否则得到字面的 \$ORIGIN/lib，库会静默回退到系统路径。
patchelf --set-rpath '$ORIGIN/lib' "$STAGE/g1_deploy_onnx_ref"

readelf -d "$STAGE/g1_deploy_onnx_ref" | grep -E "RPATH|RUNPATH"   # 期望 [\$ORIGIN/lib]
ldd "$STAGE/g1_deploy_onnx_ref" | grep -E "ddsc|onnxruntime"        # 期望指向 $STAGE/lib
ldd "$STAGE/g1_deploy_onnx_ref" | grep -E "/tmp|sonic-build-deps" || echo clean

# patchelf 之后必须重跑这两项，确认没有破坏入口与引擎加载
"$STAGE/g1_deploy_onnx_ref" --md-wla-build-info
"$STAGE/g1_deploy_onnx_ref" --local-policy-engine-check \
  "$S/model_decoder.onnx" "$S/model_encoder.onnx"
```

全部通过后才做原子替换（不同文件系统上 rename 会失败，所以暂存目录放在 `assets/` 内）：

```bash
BACKUP="$A/native-controller-rollback-$(date -u +%Y%m%d)"
test ! -e "$BACKUP" || { echo 'preserve existing rollback first'; exit 1; }
mv "$A/native-controller" "$BACKUP"
mv "$STAGE" "$A/native-controller"
```

随后下发新 `tools/`（与仓库 `scripts/` 同源），再跑
`python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run`。

迭代与网络受阻记录已移至 `docs/archive_index.md` 所列仓库外本地归档。

**2026-11-12 安装没有更新本地归档**：`deploy/g1/assets/native-controller/` 仍是
2026-10-26 的 `b5ce53a4…`，不是当前在机器人上运行的二进制。以
[deploy/logs/diagnose/native-v4-source-handover-20261112.json](../deploy/logs/diagnose/native-v4-source-handover-20261112.json)
和机器人自身 `--md-wla-build-info` 为准。机器人部署根下没有
`assets/native-controller/manifest.json`，本次也未创建。

## 9. 回退

当前安装的上一版是机器人 `assets/native-controller-rollback-20261112/`（2026-11-05 构建，
`f589c9de…`，5,807,592 字节），它仍是 `source_blend_scope=arms_only`、
`base_target_filter=unfiltered_live_policy`，回退后切入 Thor 的跳变会重新出现。
更早的 `assets/native-controller-rollback-20261026/` 同为 `native_v4`，
缺少可选目标遥测时当前 Thor 接收器仍兼容。回退前必须停止所有
身体控制器，保留当前载荷，不覆盖既有回退目录。新构建的物理验收不沿用旧结论。

更早改造前的链路保存在 `deploy/g1/snapshots/pre-native-v4-20261021/`，回退必须同时替换
`assets/native-controller/` 与 `tools/`（二进制与入口是成对的）。步骤见该目录 `README.md`。
