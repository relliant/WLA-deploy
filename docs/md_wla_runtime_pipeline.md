# 运行时数据流：从模型推理到电机动作

这份文档只讲一件事：**一次运行中，数据从相机/传感器出发，经过模型和两条网络线路，
最后变成电机力矩，中间每一步的输入输出是什么形状、什么单位、由谁转换。**

不讲仓库目录结构（那是 [部署链路分析](md_wla_deployment_chain.md)），也不讲怎么启动
（那是 [README 快速开始](../README.md#quickstart)）。

> **版本边界（2026-11-12）：** 下文身体接收端的 hold-last 语义已随 2026-11-12 的构建
> 安装到 G1（构建信息 `token_timeout_supported=false`）。取消的只是身体 token 年龄自动回退，
> Thor 计划/时钟校验及手部 200 ms 租约不变。上一版（2026-11-05）仍执行原 token 超时回退，
> 保留在 `assets/native-controller-rollback-20261112/`。

---

## 1. 全景

```
        ┌──────────── G1 机器人 ────────────┐          ┌──── Thor ────┐
        │                                   │          │              │
  相机 5555 ─ RGB 帧 ────────────────────────────────►  │  观测装配     │
  身体 5557 ─ 29 关节 q/dq + 心跳 ───────────────────►  │  ↓           │
  手   5561 ─ 12 路归一化手部 ────────────────────────►  │  /infer      │
        │                                   │          │  127.0.0.1   │
        │                                   │          │  :18077      │
        │                                   │          │  ↓           │
        │                                   │  ◄────────── 64 维 token ×30 行
        │  ZMQ 5556  topic wla_pose         │          │  6+6 手部 ×30 行
        │  ◄──────────────────────────────────────────  │              │
        │                                   │          └──────────────┘
        │  ZMQ 5560  revo2.command.v3       │
        │  ◄──────────────────────────────────────────
        │                                   │
        │  ① token ──► decoder（本地 50 Hz）
        │              ↑ 994 维观测（token + 10 帧历史）
        │            ② 29 维 action
        │              ↓
        │            ③ q_target = default + action × scale
        │              ↓
        │            ④ DDS rt/lowcmd（kp/kd/dq=0/tau_ff=0）
        │              ↓
        │            电机
        │                                   │
        │  ⑤ 手部六通道 ──► 手部代理 ──serial──► 手电机
        └───────────────────────────────────┘
```

**最关键的一件事**：**当前这个 bundle** 的模型输出的是 **64 维 latent token**，不是关节角。
把 token 变成 29 个关节目标的是**机器人上的 decoder**。Thor 的身体控制输出仍然只有
token；部署新版目标遥测后可以另外读到机器人产生的关节目标副本（§13），不参与控制。

> 注意这里的限定词。canonical 128 布局本身**是**预留了 29 个全身关节槽位的（`body` 78–106），
> 只是本 bundle 的 embodiment 映射没有激活它们。两者不是一回事，见 §5。

---

## 2. 分工：谁负责什么

| 环节 | 在哪 | 频率 | 输入 | 输出 |
| --- | --- | --- | --- | --- |
| 观测装配 | Thor | 按请求 | 4 帧 RGB + 4 帧 41 维状态 + 指令 | JSON 请求 |
| 模型推理 | Thor 本机 18077 | ~2–3 次/秒 | 上述请求 | 30 行 × 128 维 action |
| 身体线发送 | Thor | **50 Hz** | 当前计划行的 64 维 token | 1552 字节 ZMQ 包（TCP） |
| decoder | 机器人 | **50 Hz** | token + 10 帧历史（994 维） | 29 维关节残差 |
| 电机命令 | 机器人 | 50 Hz | 关节残差 | `rt/lowcmd` PD 目标 |
| 手部线 | Thor → G1 source → 本机执行器 | **每个新目标行单发** | 6+6 通道 | msgpack 命令包 |

---

## 3. 阶段 1：Thor 采集什么

一次 `/infer` 请求的字段（`md_wla_stream_runtime.ShadowSource.frozen_prepare`）：

| 字段 | 形状 | 内容 |
| --- | --- | --- |
| `frames_rgb` | 4 帧 × 480×640×3 | 相机最近 4 帧，由 bundle 的 wire helper 编码 |
| `raw_state41` | 4 帧 × 41 | 见下表 |
| `description` | 字符串 | 操作者输入的任务指令，逐字传递 |
| `history_times_ns` | 4 个 int | 4 帧各自的采集时刻，必须单调 |
| `anchor_ns` | 1 个 int | 最后一帧的时刻，也是计划窗口的起点 |
| `history_valid` | 4 × true | 4 帧全部有效才发请求 |
| `noise_seed` | int | 固定 0 |

`raw_state41` 的 41 列构成：

| 列 | 数量 | 来源 |
| --- | --- | --- |
| 0–28 | 29 | 身体实测关节角 `q` |
| 29–34 | 6 | 左手六通道实测 `position_norm` |
| 35–40 | 6 | 右手六通道实测 |

内部复用的 BrainCo 组装器先生成 43 维暂存状态（第 29、36 列为零填充），
`states_from_staged_layout` 去掉这两列后才形成 Revo2 的 `raw_state41`。
原生 Revo2 使用 SDK `[0,1]` 六通道恒等观测契约，默认不再需要历史人工确认映射 JSON。
入口自动将契约描述写入本次运行目录，并沿用 site 的 `calibration` 路径及 binding 的
`calibration_sha256` 做内容绑定；时钟续期复用同一份描述。这是自动记录，不是额外的启动前置文件。
显式 `--hand-mapping` 优先于 `MD_WLA_HAND_MAPPING`，两者仍按旧确认格式严格验证。
手部反馈的身份、时效、故障和数值校验不变；命令发送器不使用这份观测描述转换目标。

反馈 envelope 可带 `capabilities` 能力元数据。仓库内 `feedback_contract_compat` 统一用于
启动发现、绑定连续观测、无绑定 LiveSensors 和被动诊断：先按安装的协议原样解析，
仅在旧解析器明确报 `unknown=['capabilities']` 时，对副本去掉该字段再完整校验。
能力元数据只要求字符串名称和 boolean 值，不作为读取测量的额外许可；其余解析错误不被吞掉。
这不改命令协议，也不修改环境里的 `revo2_control`；直接调用第三方 `FeedbackCache.accept_wire()`
不在此兼容范围内，当前仓库连续路径使用已解析 packet 的 `accept()`。

> 注意：**手部实测值进入模型输入**。模型看到当前手张开多少，才决定下一步给多少。
> 手部反馈断了，模型输入就不完整，请求会被拒（`history_valid` 不全）。

41 维写进 bundle 声明的 64 维 state 槽，其余由该 bundle 的归一化描述符决定如何填充
（`max_state_dim: 64`，实际宽度 41）。

---

## 4. 阶段 2：一次推理

`POST http://127.0.0.1:18077/infer`，超时 5 s，禁止重定向、禁止代理。

请求节奏：**上次推理完成且有新观测后立即请求下一轮**，同一时刻最多一个请求。
原先的 400 ms 最小请求间隔已移除；实际频率由观测更新、编码和推理耗时决定。
计划的 1 s 有效期从观测 `anchor_ns` 起算，包含推理耗时，不能只凭推理频率断言覆盖连续。
例如连续两轮各耗时 600 ms：首份在 600 ms 返回、1000 ms 到期，下一份到 1200 ms 才返回，
中间出现 200 ms 无有效行。`capture/status.json` / `report.json` 的 `plan_coverage`
记录响应年龄、两份计划之间的空档和最大发包间隔；过期行不重播、截止时间不后移。
Torch CPU 线程默认 4，可用 `MD_WLA_TORCH_NUM_THREADS` 调整。监控取样限制为 20 Hz，
与身体的 50 Hz 发包调度独立。

推理超时、服务预热或观测没有更新时，仍按原截止时间发送上一份计划的有效行。
`plan_coverage.ongoing_plan_gap_ms` 在下一份计划尚未返回时也会增长；
`boundary_token_l2` 比较切换计划前后实际发出的 token，`overlap_token_l2`
比较新旧计划在同一绝对时刻的 token。这些是 latent 差异，不是手臂角度，
用于区分计划切换跳变与发送空档，不能直接作为关节抖动的结论。

响应字段（真实返回，非推断）：

| 字段 | 形状 | 含义 |
| --- | --- | --- |
| `motion` | `valid_steps` × 64 | 身体 latent token |
| `left_radians` | `valid_steps` × 6 | 左手六通道，`[0,1]` |
| `right_radians` | `valid_steps` × 6 | 右手六通道，`[0,1]` |
| `anchor_ns` | int | 计划起点 |
| `valid_until_ns` | int | 固定等于 `anchor + 1 s` |
| `plan_id` / `history_id` / `bundle_id` | str | 身份校验 |
| `receipt` | dict | 模型与 bundle 的收据 |
| `status` | str | 必须为 `ok` |

`valid_steps` 由所选契约声明：native 是 30 行（30 Hz），tail-hands 是 50 行（50 Hz），
两者都是 **1 秒**的计划窗口。`valid_until_ns` 不是建议值：接收端会话要求它
精确等于 `anchor + 1 s`，不等就拒绝整份计划。

---

## 5. 阶段 3：128 维的真相——canonical 布局 vs 本 bundle 的映射

这里有两层，很容易混淆，必须先分清。

### 5.1 第一层：canonical128 是跨 embodiment 的**超集** schema

训练仓库 `src/md_wla/contracts/actions.py` 定义：

```python
CANONICAL_ACTION_REGISTRY = CanonicalActionRegistry(
    version="canonical128-v1", width=128, horizon=50,
    groups=(
        CanonicalSlotGroup("motion",      0,  64),   # 64
        CanonicalSlotGroup("left_hand",  64,  71),   #  7
        CanonicalSlotGroup("right_hand", 71,  78),   #  7
        CanonicalSlotGroup("body",       78, 107),   # 29  ← 全身关节角
        CanonicalSlotGroup("left_eef",  107, 113),   #  6
        CanonicalSlotGroup("right_eef", 113, 119),   #  6
        CanonicalSlotGroup("reserved",  119, 128),   #  9
    ),
    sonic_to_canonical=(*range(65), 71),
)
```

所以 **canonical 布局里确实有 29 个 body 槽位（78–106）**，还有双 EEF 与 9 个保留槽。
这是所有 embodiment 共用的一张「地址表」，不代表每个模型都填满。

两个组内细节值得注意：

- `left_hand` 是 **7 槽**，因为 `CANONICAL128_LAYOUT.left_gripper = 64`：
  一个组 = **1 个夹爪槽 + 6 个灵巧手通道**。`right_gripper = 71` 同理。
- `body` 槽位是真的被训练代码使用过：`text_action_dataset._JOINT_POSE_SLICE = slice(78, 107)`，
  名为 `full_paired_joint_slots`，用于监督全身关节姿态。

### 5.2 第二层：本 bundle 的 embodiment 映射只激活 76 个

Revo2 原生映射（`md_wla/data/revo2_native.py`，`mapping_id="g1-revo2-native-action128-v1"`）
声明 `source_action_width=76`，且**只有 3 个 action group**：

```python
action_groups=(
    SliceMapping(slice(0, 64),  slice(0, 64),  "unitless",
                 motion_token=True, safety_bounds=(-1.0, 15 / 16)),
    SliceMapping(slice(64, 70), slice(65, 71), "normalized", safety_bounds=(0.0, 1.0)),
    SliceMapping(slice(70, 76), slice(72, 78), "normalized", safety_bounds=(0.0, 1.0)),
)
```

即：源 0–63 → canonical 0–63；源 64–69 → canonical 65–70；源 70–75 → canonical 72–77。

**canonical 64、71（两个夹爪槽）、78–106（body）、107–118（EEF）、119–127（reserved）
全部未被映射。** 我在 Thor 上用真实 codec 验证：

```
active_mask.sum()      = 76 / 128
body 78..107 active?   = False
eef 107..119 active?   = False
inactive slots         = 64, 71, 78..127   （共 52 个）
```

`_active_mask` 是从 `action_groups` 推出来的，而训练侧用的是**带掩码的 action loss**
（`action_valid_target_count` / `action_loss_slot_statistics`），所以那 52 个未激活槽
**没有梯度、没有监督**。它们的输出值不承载任何可解释语义。

顺带解释了 BrainCo 契约为什么显式写
`ignored_action=(slice(64,65), slice(71,72), ...)`——那两个夹爪槽它也不用。

### 5.3 所以本 bundle 的输出到底是什么

解码（`md_wla/deploy/revo2/contract.py::decode_action`）只取那 76 个源槽：

```python
source = codec.decode_normalized(values)          # (50,128) → (50,76)
motion = source[:30, :64]                          # FSQ 网格上，解码是恒等
hands  = clip((source[:30, 64:] + 1) / 2, 0, 1)    # [-1,1] → [0,1]
```

| 项 | 是否可用 | 说明 |
| --- | --- | --- |
| 身体 token（64） | ✅ | 已落在 FSQ 网格上，`safety_bounds=(-1, 15/16)` 即 16 级 4-bit |
| 双手六通道（6+6） | ✅ | 线性映射 `[-1,1] → [0,1]` |
| 身体关节角（29） | ❌ | canonical 有槽，本映射未激活 |
| 双 EEF 增量（6+6） | ❌ | 同上 |
| 夹爪（2） | ❌ | 同上；灵巧手用 6 通道替代 |

**结论**：对**当前这个 bundle**，模型输出确实没有关节角；但这不是 canonical 布局的限制，
而是这个 embodiment 映射的选择。将来激活 body 槽还须明确输出的单位、顺序与反归一化
契约；不能仅凭槽位存在就将其直接下发或替代现有 decoder，见第 13 节。

> 验证方式：向 128 列每列填 `i+1`，解码只保留 canonical 0–63、65–70、72–77，其余消失。

---

## 6. 阶段 4：身体线（Thor → 机器人）

### 6.1 字节布局

`md_wla_live_control.encode_leased_packet` 拼出的包，总长 **1552 字节**：

```
[ 8 字节 ]  topic = "wla_pose"
[1280字节]  JSON 头，右侧补 \0
[256字节]  64 × float32（little-endian）= token
[  8字节]   1 × int64  = frame_index
```

头部内容：

```json
{"v":4,"endian":"le","count":1,
 "fields":[{"name":"token_state","dtype":"f32","shape":[1,64]},
           {"name":"frame_index","dtype":"i64","shape":[1]}],
 "wla":{ ... }}
```

### 6.2 `wla` 块是惰性的

发送端还会写一个 `wla` 块，含 `session`、`plan`、`plan_seq`、`anchor_ns`、`expires_ns`、
`sent_ns`、`uncertainty_ns`、`index`、`stop`。

**原生 protocol-v4 解码器只读 `v` / `endian` / `count` / `fields`，`wla` 是未知顶层键，
被忽略。** 这一点决定了整条链路的安全性质：

| 发送端写了 | 接收端是否执行 |
| --- | --- |
| `expires_ns` | ❌ 不看 |
| `session` / `plan` 身份 | ❌ 不校验 |
| `index` 序号 | ❌ 不做防重放 |
| `stop=true` | ❌ 不读 |

新版身体接收端也不再按本地接收年龄自动回退：接管后保持最后一个 token，直到新包覆盖、
显式暂停或其他既有停止条件。`token_age_ms` 仍用于诊断，`--token-max-age-ms` 只兼容解析并提示忽略。
旧二进制仍按原参数判断年龄；启动器继续传递旧站点值，避免其意外退回默认 500 ms。
Thor 的 `STOP` 不停止机器人——停止信息没有被读取，停发也不会让新版 G1 因年龄而回退。

### 6.3 节拍：每个计划一秒的行数由契约声明

| 量 | native | tail-hands |
| --- | --- | --- |
| 计划行密度 | 30 行/秒（`valid_until = anchor + 1 s`） | 50 行/秒（同一秒窗口） |
| 发送节拍 | 50 Hz（20 ms，`CONTROL_PERIOD_NS`） | 50 Hz（20 ms） |
| 行选择 | `index = (now - anchor) × 30 // 1 s` | `index = (now - anchor) × 50 // 1 s` |
| 结果 | **每行被发送约 1.67 次** | 每行约发送 1 次 |

行数和频率来自所选契约的 `valid_steps` / `control_hz`，不是写死的 30；两个值都写进
`launch.json` 的 selection 记录。行网格是绝对的：换计划不会重置发送节拍。
`index ≥ valid_steps` 时不出包（`expired_rows += 1`），而不是重播最后一行。

---

## 7. 阶段 5：机器人接收与暂停/交权门控

`ZMQEndpointInterface` 收到包后：

1. 按 `fields` 名字找 `token_state`，解出 64 个 float32。
2. 记下接收时刻 `token_accepted_ns_`。
3. 把 token 存进 `external_token_state_`。

但**取用**仍受暂停和交权门控（`prepare_native_v4` 注入），以下为省略原子读取细节的伪代码：

```cpp
bool TokenIntakeAllowed() const {
  if (TokenOperatorPaused()) return false;
  if (!token_handover_latched_) return false;
  const auto accepted = token_accepted_ns_;
  if (accepted <= 0) return false;
  return TokenSteadyNs() >= accepted;  // 保留时间顺序检查，不再限制年龄上限
}
```

| 门 | 条件 | 不满足时 |
| --- | --- | --- |
| 暂停 | 未处于 `p/P` 暂停 | 禁止 Thor token，手臂保持暂停时实测姿态、腿腰本地平衡 |
| 交权 | 操作者在机器人终端按过 `[` | 使用本地 encoder |
| 新包 | `[` 之后至少收到一个 token | 等待新包，不复活按键前缓存 |
| 时间顺序 | 接收时刻不晚于当前单调时钟 | 拒绝取用 |

`[` 会清空上次接收时间并解除暂停；按键之后收到新 token 才能接管。此后无需持续收到包，
也不会因 token 变旧自动切源。`p/P` 是暂停而非切换键，再次按 `p/P` 不会恢复。
本机状态异常、DDS 写入失败及其他既有故障停止门仍然有效。

---

## 8. 阶段 6：decoder 的 994 维观测

token 进入 decoder 的输入缓冲后，decoder 每次推理组一份**994 维**观测
（`observation_config.yaml` 里启用的 6 项，10 帧历史）：

| 项 | 维度 | 含义 |
| --- | --- | --- |
| `token_state` | 64 | 最后收到且门控允许的 token（或本地 encoder 输出） |
| `his_body_joint_positions_10frame_step1` | 290 | 10 帧 × 29 实测关节角 |
| `his_body_joint_velocities_10frame_step1` | 290 | 10 帧 × 29 实测关节速度 |
| `his_last_actions_10frame_step1` | 290 | 10 帧 × 29 上一轮 action |
| `his_base_angular_velocity_10frame_step1` | 30 | 10 帧 × 3 IMU 角速度 |
| `his_gravity_dir_10frame_step1` | 30 | 10 帧 × 3 重力方向 |
| **合计** | **994** | |

> **已知不一致**：同一份 `observation_config.yaml` 的头部注释写
> `Total dimension: 436 (64+12+116+116+116+12)`，那是 4 帧历史的算法。
> 实际启用的 6 项是 10 帧版本，合计 **994**；原生侧的自检也断言
> `GetInputDimension() == 994`。**以 994 为准**，注释是旧的。

这套观测说明 decoder 是**闭环反馈控制器**，不是纯解析变换：它同时看 token、看过去
10 帧自己的身体状态与速度、看上一轮自己下发的 action。所以 token 相同而身体状态不同，
解出来的关节目标也会不同。

---

## 9. 阶段 7：29 维 action → 电机命令

decoder 输出 29 维 `float32`，是**围绕默认站姿的归一化残差**，不是绝对角度。
转换在 `CreatePolicyCommand` 里，逐关节：

```cpp
action_value = action[isaaclab_to_mujoco[i]] * g1_action_scale[i];
q_target[i] = default_angles[i] + action_value;
dq_target[i] = 0;
tau_ff[i]    = 0;
kp[i]        = kps[i];
kd[i]        = kds[i];
```

三个要点：

**① 顺序重映射。** 模型输出是 IsaacLab 顺序，电机是 MuJoCo/URDF 顺序，用
`isaaclab_to_mujoco[29]` 置换。漏了这一步会让左右腿交叉。

**② 幅值缩放。** `action_scale = 0.25 × effort_limit / stiffness`，
而 `stiffness = armature × (10 Hz × 2π)²`，`damping = 2 × 2.0 × armature × ω`。
即刚度/阻尼由电机 armature 按二阶临界阻尼模型反推，不是手调。

**③ 位置控制，零速度前馈。** `dq_target = 0`、`tau_ff = 0`，所以实际是纯 PD
位置跟踪：电机按 `kp·(q_target − q) + kd·(0 − dq)` 出力。**没有力矩前馈**，
柔顺性完全由 `kp/kd` 决定。

控制周期 `control_dt_ = 0.02 s`（50 Hz），命令经 DDS `rt/lowcmd` 下发到电机。

---

## 10. 阶段 8：断流、交权与回退

| 事件 | 身体 | 手部 |
| --- | --- | --- |
| 未按 `[` | 本地 encoder + decoder 闭环站立 | hand permit 独立；不要求身体交权或 arm |
| 已交权且收到按键后的 token | 用 token 驱动 decoder | 新计划行由 policy source 单发 |
| 无新 token，年龄持续增长 | 继续使用最后 token，不因年龄切源 | 不由身体状态隐式续发或保持 |
| Thor 停止发布 | 继续使用最后 token；不是保持关节姿态 | 200 ms 后 cancel + SDK stop |
| 机器人 `p/P` | 禁止 Thor token，手臂保持实测姿态，腿腰本地平衡 | 身体暂停不改变独立手部租约 |
| 机器人 `o`/`O` | 粘滞软件停止 | 不替代手部/硬件停止流程 |

「混合」是 `RepeatableSourceBlend`：起点取**最后一次成功写入的 `q_target`**（150 ms 内），
否则取最新实测 `q`，对手臂做 3 s 来源切换混合，腿腰使用当前周期实时策略输出。
暂停时手臂最终目标另由实测 hold 覆盖。token 年龄增长不再触发来源切换。

「本地静止参考」不是常量：`default_angles` + 零速度 + 直立朝向 + encoder mode 0，
encoder 仍在接收真实反馈，所以是**闭环站立**，能抗小幅扰动。

---

## 11. 阶段 9：手部支路（另一条线）

手部和身体走**两条独立的线**。模型计划可以同时包含两者，但手部授权和执行不再以身体
permit、身体心跳、DDS write 或交权状态为前置。G1 上的独立 source selector 每次只接 policy
或 glove 一个上游，再转发到 physical executor 固定的本机端点。

| 项 | 身体 | 手部 |
| --- | --- | --- |
| 端口 | 5556 | 上游 Thor/AGX `:5560` → G1 `tcp://127.0.0.1:5560` |
| 协议 | ZMQ + protocol v4 裸字节 | msgpack `revo2.command.v3` |
| 频率 | 50 Hz | 每个新目标行单发，无 heartbeat 重发 |
| 超时 | 新 native 无身体 token 年龄上限 | **200 ms** 后 cancel + SDK stop |
| 目标形状 | 64 维 token | 6+6 归一化通道 |
| 断流行为 | 保留最后 token；显式暂停与其他故障停止仍有效 | 不保证保持、不发零目标、不关闭串口 |

手部命令包的关键字段：

```python
{'schema': 'revo2.command.v3', 'session_id': ...,
 'seq': ..., 'control_frame_index': ..., 'sender_monotonic_ns': ...,
 'lease_ms': 200, 'mode': 'enable',
 'hands': {'left':  {'target': [6 floats], 'valid': True,  'source_frame_index': ...},
           'right': {'target': [6 floats], 'valid': True,  'source_frame_index': ...}}}
```

命令协议不再携带 controller ID；会话切换与防重放只使用 `session_id` 和单调 `seq`。

当前只有两道独立门：

1. **来源与许可门**：G1 只运行一个 `md_wla_hand_source.py`；policy 发送端必须显式给出
   `--permit-hand-actuation`。不要求 `--permit-body-actuation`，也没有 `arm` 或身体心跳前置。
2. **时效门**：每个新计划行只发一次。200 ms 内没有下一条有效命令时执行器取消并调用 SDK stop。

source session 变化或停止会清除缓存；不会用 `hold_last_target`、`measured_hold` 或 heartbeat 给旧目标续期。
这里的 200 ms 是 physical executor 从本机收到并出队有效命令后起算的 cancel 租约，不是跨主机
端到端消息年龄，也不是“200 ms 内硬件已停止”的保证。到期后执行器启动 cancel，并等待有界的
SDK move/stop 调用。队列和网络没有同步时钟保证，不能从 sender 的 `sender_monotonic_ns` 证明其年龄。
SDK stop 是软件取消请求，不证明手已物理停止或保持，也不会发送零目标或关闭 USB 串口。

六通道到 11 个手部关节的映射在**代理侧**，用各关节自身的限位等比缩放；
Thor 只负责把 `[0,1]` 六通道送到。所以手部动作的精确性取决于代理的标定，
不是模型输出。

---

## 12. 时间预算

| 环节 | 典型值 | 超了会怎样 |
| --- | --- | --- |
| 相机帧间隔 | 33 ms（30 Hz） | `history_valid` 不全，请求被拒 |
| 观测租约 | 500 ms（可调） | 快照过期，`frozen_prepare` 抛 `HistoryNotReady` |
| 推理往返 | 442 ms（我实测） | 超过 1 s 则计划过期，`late_responses += 1` |
| 身体发送间隙 | 20 ms | 新 native 保留最后 token；间隙仍应记录和排查 |
| token 年龄 | 无自动回退上限 | `token_age_ms` 只作诊断，p/P 暂停仍禁止 token |
| 手部新目标 | 新计划行到达时单发 | 200 ms 本地租约到期则启动 cancel + 有界 SDK stop¹ |
| 手部旧目标 | 不续租、不缓存重放 | 无保持、零目标或串口关闭保证 |

¹ 从 physical 本机收到/出队有效命令起算；不是端到端年龄或 200 ms 内硬件已停止保证。

**推理往返小于 1 s 不保证计划覆盖连续**：观测已有年龄、准备和相邻请求延迟都会消耗窗口。
响应到达时超过 `anchor + 1 s` 会被丢弃，`plans late` 增长，可能造成发送空档。
新版 G1 不再因此按年龄反复回退，而是使用最后 token；空档和旧动作持续时间仍需监控，
不能把「没有切源」等同于「模型持续提供了新动作」。

---

## 13. 身体目标遥测与 canonical body 诊断

### 13.1 实时身体三路不需要重训，但需要部署新遥测

旧部署只转发身体实测值，缺少解码目标和最终命令。仓库现已实现 `native_v4`
的可选 `body_targets` 观测扩展：

- 实测：DDS LowState 的 29 关节位置；
- 解码目标：`default_angles + action[isaaclab_to_mujoco] * g1_action_scale`，
  在站姿/源切换混合之前取样；
- 最终命令：实际 DDS payload 的 29 个 `q`，只在 `Write` 成功后记录。

三者都采用硬件顺序、绝对弧度。目标还带原始推理/写入时间、计数和
`thor_token` / `local_reference` 来源。DDS 写入成功不是执行器确认。
Thor 映射时间后独立检查每路的 500 ms 时效，不用新观测的时间给旧目标续期。

这是代码能力，不代表现场二进制已经更新；必须生成、构建并安装新版 native
控制器后才能收到后两路。旧二进制仍然只能显示实测，不能靠刷新网页补出目标。
原始 `action.csv` 只是策略顺序的 decoder action，不能直接当绝对弧度做 FK；
旧回放现在会隐藏未经明确转换的目标姿态，详见 [Web 监控页](md_wla_web_viewer.md)。

### 13.2 canonical body 29 槽显示原始值，而不是控制目标

模型服务可通过 `MD_WLA_CANONICAL_BODY_DIAGNOSTICS=1` 显式开启诊断，在同一次
推理的 `[50,128]` 原始输出进入 `decode_action` 之前复制 `[78:107]`，随 HTTP
响应返回这 29 槽和训练契约的 dimension/time mask。不会增加一次模型推理，
也不会把这些槽放进身体 token 或电机命令。

viewer 单独显示 raw 数值、plan row、年龄及 active/inactive。当前 bundle
的 29 个 body 槽全 inactive；即便有数值，也不构成受监督的身体目标。
其物理单位、反归一化方法和关节顺序目前明确为 unknown，不用于 3D 姿态。

以后训练有效 body 槽时，仍须补齐输出语义、关节顺序、单位和反归一化契约，
才能将其作为第四种参考姿态；不能只看到 active 就认作弧度，更不能自动绕过
现有 decoder 和控制器安全逻辑。

---

## 14. 用 viewer 观察每一段

| 想看的 | 页面位置 | 前提 |
| --- | --- | --- |
| 模型实际多快 | INFERENCE 面板 `infer ms` / `plan rate` / `plans late` | `--viewer` |
| token 是否在流 | TOKEN 面板 `frame index` / `L2 norm` / 年龄 | 同上 |
| 发送是否连续 | INFERENCE 面板 `publish rate`（应接近 50 Hz） | 同上 |
| 手部三路对比 | HANDS 面板与 3D 蓝/绿/琥珀 | 同上 |
| 身体三路 | 3D 绿/蓝/琥珀与关节曲线 | 新 native `body_targets` 遥测 |
| canonical body 29 槽 | 独立 raw/mask 面板，不是姿态 | 模型服务显式开启诊断 |
| 每路数据年龄 | 顶部 `body / hands / camera / token` 徽标 | `--viewer` |

`publish rate` 掉到 0 而 `infer ms` 正常 → 发送环节卡，不是推理慢。
`plans late` 增长 → 推理超窗。`hand rate` 为 0 而 `plan rate` 正常 → 手部链路问题。

---

## 15. 一句话记忆

> **模型根据新观测连续推理，每份输出是从观测时间起 1 s、30 Hz 的 latent 计划（64 维 token + 6+6 手部），
> Thor 按 50 Hz 把它铺到身体线；手部 policy source 对每个新目标行单发到本机通用执行器，不做 heartbeat 重发；
> 机器人用自己的 decoder 把 token 和 10 帧历史解成 29 个关节残差，
> 乘上按电机 armature 反推的 action_scale、加回默认站姿，最后以纯 PD 位置控制下发电机。**

---

## 16. 相关文档

- [部署链路分析](md_wla_deployment_chain.md) — 五层投递与验证
- [README 快速开始](../README.md#quickstart) — 现场逐步操作
- [正式控制器：SONIC 原生 protocol v4](md_wla_native_v4_controller.md) — 控制语义
- [Revo2 手部命令链](md_wla_revo2_hand_control.md) — 手部契约与租约
- [只读 Web 监控页](md_wla_web_viewer.md) — 观测与 CSV 回放
