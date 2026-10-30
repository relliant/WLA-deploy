# 数据集动作回放：验证部署链路能推理并发出正确动作

这条工具链回答三个**不同**的问题，报告里也始终分列，不能互相替代：

1. **链路是否正确** —— protocol v4 报文、请求/响应绑定、动作单位与形状、延迟、
   过期丢弃、实际发布数量。
2. **模型预测离示范有多远** —— 以数据集真值为参照的 token / 双手误差。
   它不证明任务成功，也不证明部署前向与训练侧数值一致。
3. **机器人是否真的执行** —— 需要 native 目标遥测与实测关节。token、DDS 写入
   成功、执行器到位是三件事，只有实测才是执行证据。

"部署数值一致性"需要单独的训练侧参考前向，本工具默认报告 `unverified`，
不会用"预测误差小"冒充一致。

## Quick start

三步：数据主机打包 → Thor 无动作验证 → Thor 真机回放（可选）。

### 0. 准备回放包（数据主机，一次性）

```bash
REPO=/home/sia_luo/Project/md_wla_brainco
DATA=/data/nas_ray/dataset/robot_data/g1-revo2/2026-10-28/white-block-blue-plate-2
VIEW=$DATA-view-r1

python3 -B "$REPO/scripts/prepare_revo2_replay.py" inspect --raw "$DATA"
python3 -B "$REPO/scripts/prepare_revo2_replay.py" view  --raw "$DATA" --output "$VIEW"
python3 -B "$REPO/scripts/prepare_revo2_replay.py" plan \
  --raw "$DATA" --view "$VIEW" --episode 0 --duration-s 8 \
  --output /tmp/replay-white-block-ep0 --verify-training-loader

scp -r /tmp/replay-white-block-ep0 \
  mondo-thor:/home/nvidia/lsy/md_wla_depoly/g1_brainco/assets/
```

### 1. 无动作验证（Thor，安全，随时可跑）

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md-wla-thor/bin/activate
PKG=assets/replay-white-block-ep0
# 用当前部署的模型包；与 md_wla_thor_live.sh 的默认 bundle 保持一致
BUNDLE=${MD_WLA_BUNDLE:-releases/md_wla-revo2-job76639-step540/bundle}

# 真值动作回放：验证动作表示 + protocol v4 + 传输
python3 -B tools/md_wla_dataset_replay.py capture \
  --package "$PKG" --bundle "$BUNDLE" --source ground-truth \
  --output "$PWD/experiments/replay-gt-$(date -u +%Y%m%dT%H%M%SZ)"

# 数据集观测 → 真实模型 → 预测动作，并给出与真值的误差
python3 -B tools/md_wla_dataset_replay.py capture \
  --package "$PKG" --bundle "$BUNDLE" --source prediction \
  --output "$PWD/experiments/replay-pred-$(date -u +%Y%m%dT%H%M%SZ)"
```

两个命令都不建身体/手部命令 socket，`report.json` 里 `robot_command_sockets=0`。

### 2. 真机回放（Thor，现场确认安全后）

```bash
python3 -B tools/md_wla_dataset_replay.py live \
  --root "$PWD" --package "$PKG" --bundle "$BUNDLE" --source prediction \
  --output "$PWD/experiments/replay-live-$(date -u +%Y%m%dT%H%M%SZ)" \
  --clock-map service/clock-mapping.json \
  --clock-evidence experiments/clock/<probe>.json
```

默认值与现在的常跑链路一致，不用再加长参数：

- 两个动作许可（身体、双手）**默认开启**，和 `md_wla_thor_live.sh` 把 permit 写死的行为一致；
  要临时收掉用 `--no-permit-body-actuation` / `--no-permit-hand-actuation`。
- 双手**自动** `arm → enable`（同 `--auto-hand-sequence`）；手动输入 `arm`/`enable`/`hold`/`disarm`
  仍然优先；要完全手动加 `--no-auto-hand-sequence`。
- `--site` 默认 `<root>/deploy/site.json`，`--observation-binding` 默认
  `<root>/service/observation-binding.json`；`--site-sha256` / `--observation-binding-sha256`
  是可选的固定值，给了才比对，没给就把实际哈希写进报告。
- 身体端口默认 Thor `192.168.103.188:5556`，手部 controller id 默认
  `pico-revo2-policy-r1`；需要时用 `--body-bind` / `--hand-controller-id` 覆盖。

操作顺序：机器人终端 `]` 站立 → Thor 启动本命令 → 机器人 `[` 交权 → 手部自动使能。
停止：Thor 输入 `STOP` **只停发布**；机器人本地 `o`/`O` 或硬件急停才是停止。

## 1. 支持的两条动作来源

| `--source` | 输入 | 发出什么 | 用途 |
| --- | --- | --- | --- |
| `ground-truth` | 数据集记录的 64 维 SONIC token 与双手 6 通道 | 按原始采集节奏（通常 50 Hz）逐帧发送 | 验证动作表示、协议、传输；不经过模型 |
| `prediction` | 数据集连续推进的观测 | 真实模型服务返回的 30 行计划，走与生产相同的发送器 | 验证"数据集观测 → 真实推理 → 动作输出" |

两者都**不伪造**对方：真值不会被包装成模型响应，预测也不会被当成真值。

## 2. 在数据主机上准备回放包

`prepare_revo2_replay.py` 需要同时具备原始数据、30 Hz 训练视图和已安装的
训练包（`md_wla.data.*`）。命令见 Quick start 第 0 步；下面只说明它为什么这样做：

要点：

- `view` 会重新拟合训练统计量，这是训练视图的契约；**部署推理仍用所选 bundle 的
  归一化参数**，视图统计量不参与推理。
- `--verify-training-loader` 会把锚点与四帧历史选择与已安装的
  `Revo2NativeDataset` 自己的答案逐项比对，不一致就失败。这是防止"看起来能跑、
  实际喂给模型的输入与训练不同"的关键检查。
- 历史选择必须通过记录的 `source.video_frame_index` 取图；用数据行号代替视频帧号
  是错的（该数据集 637 行对应 395 个视频帧）。
- 无效动作/无效 token 不会填零或插值；回放遇到无效区间直接中止。
- 输出目录必须不存在，工具不会覆盖既有证据。
- `inspect` 只读：它给出 schema/fps/episode 数、任务文本、采集侧 `sonic_commit`，
  以及录制是否记录了 decoder 身份。

回放包只有 `plan.json`、`episode.mp4` 和 `prepare-report.json`，可整体拷到 Thor。

## 3. 无动作验证（默认，不建任何命令 socket）

Quick start 第 1 步的两个命令会连接本机模型服务（`prediction` 需要），但**不会**创建身体或手部
命令 socket，报告里 `robot_command_sockets=0`、`robot_commands_sent=0`、
`published_packets=0`。

可选只读监控页（没有控制接口）：

```bash
... capture --source prediction --viewer --viewer-port 19079
```

页面标注为 replay：记录姿态是数据集上下文、手部是本地编解码预览（未发送）、
相机来自数据集视频。资产目录缺失时 viewer 会直接报错，不会降级成假数据。

### 输出

| 文件 | 内容 |
| --- | --- |
| `report.json` | 链路结果、时间映射、decoder 状态、发布计数、`metrics` |
| `score.json` | 与真值的 MAE/RMSE（按 token / left / right 分组及有效元素数） |
| `request-NNN.json` | 提交的请求（帧数据替换为哈希，不复制大量图像） |
| `response-NNN.json` | 模型返回的完整计划 |
| `trace.json` | 事件与已发送的 tick |

`metrics.groups.*.elements` 是实际参与比较的元素数。被掩码的槽位被排除，
既不当误差也不当零目标；元素数为 0 时 `mae/rmse` 为 `null`。

## 4. 时序语义

- **数据集时间与播放时间 1:1。** 报告保存显式的
  `dataset_start_ns → playback_start_ns` 映射，可回答"这个 token 来自录制的哪一刻"。
- **预测**：锚点在提交推理前确定；推理耗时计入原有一秒计划窗口；迟到响应丢弃，
  绝不重新锚定或延长有效期。推理慢只会减少可用锚点数（`anchors_skipped`），
  不会把录制加速。
- **真值**：按原始采集时间选最新一行；调度卡顿不补发历史行，跳过的行计入
  `recorded_rows_skipped`。
- 单次运行上限 100 s，因为测量时钟与计划都不在本工具内续期；需要更长片段请
  拆成多次有界运行。

## 5. 真机回放（默认关闭）

**停止发布不等于停止机器人。** protocol v4 没有 stop 字段，停止发送后控制器会
在 token 超时后回到本地静止参考；真正停止仍需机器人终端 `o`/`O` 或硬件急停。

真机回放要求**全部**满足，缺一项即拒绝：

1. 两个动作许可默认开启；只在下述安全条件满足后才会真正发包，要收掉许可用
   `--no-permit-body-actuation` / `--no-permit-hand-actuation`。
2. 站点、观测绑定与测量时钟：站点/绑定默认从 `--root` 推出，给 `--site-sha256` /
   `--observation-binding-sha256` 时才比对哈希（不符即拒绝）；时钟不覆盖本次窗口即拒绝。
3. 身体心跳 `enabled`（操作者已在机器人终端按 `]`），且**当前实测姿态**与所选
   片段起始姿态之差在 `--start-pose-tolerance-rad`（默认 0.30 rad）内。
4. 实时观测持续新鲜：`require_fresh` 失败即停止发布并尽力 disarm 双手。

**decoder 身份不是门控。** 传入 `--decoder-evidence` / `--sonic-payload` 时工具会核对
采集侧、bundle 与机器人载荷是否同一个 decoder，结果写进 `report.json` 的 `decoder`
并在不一致时向 stderr 打印一条 `WARNING`；它不会阻止发布。`report.decoder_gate`
固定为 `report_only`，便于事后区分"评估过"和"没评估"。

命令形态：

```bash
python3 -B tools/md_wla_dataset_replay.py live \
  --root "$PWD" --package "$PKG" --bundle "$BUNDLE" --source prediction \
  --output "$PWD/experiments/replay-live-$(date -u +%Y%m%dT%H%M%SZ)" \
  --clock-map service/clock-mapping.json \
  --clock-evidence experiments/clock/<probe>.json
```

需要覆盖时才用的参数：

| 参数 | 默认 |
| --- | --- |
| `--permit-body-actuation` / `--no-permit-body-actuation` | 开启 |
| `--permit-hand-actuation` / `--no-permit-hand-actuation` | 开启 |
| `--auto-hand-sequence` / `--no-auto-hand-sequence` | 自动 arm→enable 开启 |
| `--site` | `<root>/deploy/site.json` |
| `--observation-binding` | `<root>/service/observation-binding.json` |
| `--body-bind` | `tcp://192.168.103.188:5556`（Thor 自己的身体 token 端口） |
| `--hand-controller-id` | `pico-revo2-policy-r1` |
| `--start-pose-tolerance-rad` | `0.30` |

自动序列与连续控制链路一致：身体心跳 `enabled` 之后自动 `arm`，代理确认 `arm` 后再
`enable`；`enable` 必须有当前计划行，没有就等下一拍并只打印一次原因。两点踩过的坑也照搬：
首次 `arm` 可能因心跳未稳被拒，因此"本地 mode 已是 arm 而代理仍报 disarm"会重发 `arm`；
代理报 fault 时保持 disarm。操作者手动输入的 `arm`/`enable`/`hold`/`disarm` **优先**，
自动推进只在没有输入时生效，`--no-auto-hand-sequence` 则完全不自动。

身体交权仍是机器人本地 `[`。`offer_row()` 在 enable 模式会立即发包，所以它和
`tick()` **同时**受心跳门控制；心跳丢失即 disarm，不保留旧目标。

### decoder 证据格式

当前数据集（2026-10-28 采集）的 sidecar 只记录 `sonic_commit`，**没有 decoder
SHA-256**，因此默认报告 `unresolved`。补证据需要从采集侧 SONIC 发布物得到 decoder
哈希，写成（可选，只影响报告内容，不阻止回放）：

```json
{
  "schema": "md_wla.replay.decoder_evidence.v1",
  "capture_sonic_commit": "<sidecar 中的 sonic_commit>",
  "decoder_sha256": "<采集侧 model_decoder.onnx 的 SHA-256>",
  "encoder_sha256": "<可选>",
  "source": "<这份哈希从哪里取到>",
  "recorded_at_utc": "2026-10-30T00:00:00Z"
}
```

工具会交叉核对：证据的 commit 是否等于数据记录、decoder 是否等于 bundle 的
`fingerprints.decoder`、是否等于传给 `--sonic-payload` 的载荷哈希。结论是
`verified` / `unresolved` / `mismatch`，仅用于报告与告警。

## 6. 第一次验收建议

- 用 `episode 0` 的前 8 秒做无动作 `capture`：该 episode 共 637 行，动作与 token
  有效性掩码全为 1，适合先验证形状、时序与协议。
- 先跑 `ground-truth`，确认报文长度 1552 字节、`wla_pose` 主题、行号单调；
  再跑 `prediction`，看 `anchors_used`、`responses_discarded_late` 与 `metrics`。
- 数据集观测驱动预测是**开环**输入回放：现场物体位置变化不会重新感知，
  不能当作自主任务执行验收。
- 真机前必须确认：可靠支撑、硬件急停在位、操作者已按 `]` 站立、起始姿态接近录制
  起点；decoder 身份结论（若已评估）记在报告里。

## 7. 保留的哈希及其用途

不是所有东西都值得做哈希；这里只保留四类，其余（例如仅供人看的格式校验）已删除。

| 哈希 | 防止什么 | 不通过时 |
| --- | --- | --- |
| `plan.json` 的 SHA-256 | 请求身份绑定：`request_id` 前缀用它，报告用它对上"跑的是哪一份包" | 仅作为身份记录 |
| `episode.mp4` 的 SHA-256 | 包里的锚点写死了视频帧号，视频被替换或重编码会让模型看到别的像素 | 加载即拒绝 |
| site / observation binding 的 `--*-sha256` | 复核过的站点与绑定文件在运行前被改 | 拒绝启动（与连续控制入口同一约定） |
| capture / bundle / payload 的 decoder 身份 | 录制的 token 由哪个 SONIC decoder 产生，与机器人实际解码的是否同一个 | 仅报告 `unresolved`/`mismatch` 并告警，不拦发布 |

64 维 token 本身不自描述，数据 sidecar 只记录 `sonic_commit`，而部署侧改过 SONIC
版本（v1.0 → v1.1）。因此"这批 token 能不能喂给这台 decoder"只能靠显式的
decoder SHA-256 判断；是否据此放行由操作者决定，工具只负责把结论摆出来。

## 8. 已知边界

- 只支持 Revo2 `raw_state41` 契约，单 episode、单次播放、1:1 速度。
- 真值回放不保证复现原轨迹：SONIC decoder 是闭环的，token 只在相同状态附近才有
  相近含义。这也是报告里保留 decoder 身份字段的原因。
- 报告中的 `physical_execution` 永远是 `unverified`，除非接入 native 目标遥测与
  实测关节；DDS 写入成功不是执行器确认。
- 工具不启动模型服务、控制器或串口代理，也不切换 SONIC 版本。
