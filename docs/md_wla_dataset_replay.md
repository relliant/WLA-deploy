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

## 1. 支持的两条动作来源

| `--source` | 输入 | 发出什么 | 用途 |
| --- | --- | --- | --- |
| `ground-truth` | 数据集记录的 64 维 SONIC token 与双手 6 通道 | 按原始采集节奏（通常 50 Hz）逐帧发送 | 验证动作表示、协议、传输；不经过模型 |
| `prediction` | 数据集连续推进的观测 | 真实模型服务返回的 30 行计划，走与生产相同的发送器 | 验证"数据集观测 → 真实推理 → 动作输出" |

两者都**不伪造**对方：真值不会被包装成模型响应，预测也不会被当成真值。

## 2. 在数据主机上准备回放包

`prepare_revo2_replay.py` 需要同时具备原始数据、30 Hz 训练视图和已安装的
训练包（`md_wla.data.*`）。它在数据集主机上运行，例如 H100：

下面的 `REPO` 是这台主机上本仓库的位置，按实际路径替换；数据集路径同理。

```bash
REPO=/home/sia_luo/Project/md_wla_brainco   # 数据集主机上的仓库路径
cd "$REPO"
DATA=/data/nas_ray/dataset/robot_data/g1-revo2/2026-10-28/white-block-blue-plate-2

# 只读清点：schema、fps、episode 数、任务文本、采集侧 sonic_commit、decoder 身份
python3 -B scripts/prepare_revo2_replay.py inspect --raw "$DATA"

# 生成 30 Hz 视图（训练包自己的 prepare_revo2_view，本仓库不复制该算法）
python3 -B scripts/prepare_revo2_replay.py view \
  --raw "$DATA" --output /data/nas_ray/dataset/robot_data/g1-revo2/2026-10-28/white-block-blue-plate-2-view-r1

# 抽取一个 episode 的短片段为回放包
python3 -B scripts/prepare_revo2_replay.py plan \
  --raw "$DATA" \
  --view /data/nas_ray/dataset/robot_data/g1-revo2/2026-10-28/white-block-blue-plate-2-view-r1 \
  --episode 0 --start-s 0 --duration-s 8 \
  --output /tmp/replay-white-block-ep0-r1 \
  --verify-training-loader
```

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

回放包只有 `plan.json`、`episode.mp4` 和 `prepare-report.json`，可整体拷到 Thor：

```bash
scp -r /tmp/replay-white-block-ep0-r1 mondo-thor:/home/nvidia/lsy/md_wla_depoly/g1_brainco/assets/replay-white-block-ep0-r1
```

## 3. 无动作验证（默认，不建任何命令 socket）

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md-wla-thor/bin/activate
BUNDLE=releases/md_wla-revo2-job76385-step1000/bundle
PKG=assets/replay-white-block-ep0-r1

# 真值回放：抓取按原始节奏编码的 protocol-v4 报文
python3 -B tools/md_wla_dataset_replay.py capture \
  --package "$PKG" --bundle "$BUNDLE" --source ground-truth \
  --output "$PWD/experiments/dataset-replay-gt-$(date -u +%Y%m%dT%H%M%SZ)"

# 预测回放：真实模型服务 + 真实发送器核心，仍然只写内存
python3 -B tools/md_wla_dataset_replay.py capture \
  --package "$PKG" --bundle "$BUNDLE" --source prediction \
  --output "$PWD/experiments/dataset-replay-pred-$(date -u +%Y%m%dT%H%M%SZ)"
```

这两个命令会连接本机模型服务（`prediction` 需要），但**不会**创建身体或手部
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

1. `--permit-body-actuation`；双手另需 `--permit-hand-actuation` 与
   `--hand-controller-id`。
2. 站点 `--site` / `--site-sha256`、观测绑定
   `--observation-binding` / `--observation-binding-sha256`、测量时钟
   `--clock-map` / `--clock-evidence`：哈希不符或时钟不覆盖本次窗口都拒绝。
3. **decoder 身份已验证**：采集侧、bundle、机器人实际 SONIC 载荷必须指向同一个
   decoder。`assets/sonic-v1_1/model_decoder.onnx` 通过 `--sonic-payload` 参与比对。
4. 身体心跳 `enabled`（操作者已在机器人终端按 `]`），且**当前实测姿态**与所选
   片段起始姿态之差在 `--start-pose-tolerance-rad`（默认 0.30 rad）内。
5. 实时观测持续新鲜：`require_fresh` 失败即停止发布并尽力 disarm 双手。

命令形态：

```bash
python3 -B tools/md_wla_dataset_replay.py live \
  --package "$PKG" --bundle "$BUNDLE" --source prediction \
  --output "$PWD/experiments/dataset-replay-live-$(date -u +%Y%m%dT%H%M%SZ)" \
  --permit-body-actuation \
  --site "$PWD/deploy/site.json" --site-sha256 <sha256> \
  --observation-binding "$PWD/service/observation-binding.json" \
  --observation-binding-sha256 <sha256> \
  --clock-map "$PWD/service/clock-mapping.json" \
  --clock-evidence "$PWD/experiments/clock/<probe>.json" \
  --sonic-payload "$PWD/assets/sonic-v1_1" \
  --decoder-evidence "$PWD/assets/inputs/decoder-evidence.json" \
  --body-bind tcp://192.168.103.188:5556
```

手臂/使能仍由操作者在 Thor 终端输入 `arm` / `enable`（或 `hold` / `disarm`），
身体交权仍是机器人本地 `[`。`offer_row()` 在 enable 模式会立即发包，所以它和
`tick()` **同时**受心跳门控制；心跳丢失即 disarm，不保留旧目标。

### decoder 证据格式

当前数据集（2026-10-28 采集）的 sidecar 只记录 `sonic_commit`，**没有 decoder
SHA-256**，因此默认是 `unresolved`：可以离线验证，真机回放会被拒绝。补证据需要
从采集侧 SONIC 发布物得到 decoder 哈希，写成：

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

工具会交叉核对：证据的 commit 必须等于数据记录、decoder 必须等于 bundle 的
`fingerprints.decoder`、且等于传给 `--sonic-payload` 的载荷哈希。任何不一致都
报告 `mismatch` 并拒绝真机。

## 6. 第一次验收建议

- 用 `episode 0` 的前 8 秒做无动作 `capture`：该 episode 共 637 行，动作与 token
  有效性掩码全为 1，适合先验证形状、时序与协议。
- 先跑 `ground-truth`，确认报文长度 1552 字节、`wla_pose` 主题、行号单调；
  再跑 `prediction`，看 `anchors_used`、`responses_discarded_late` 与 `metrics`。
- 数据集观测驱动预测是**开环**输入回放：现场物体位置变化不会重新感知，
  不能当作自主任务执行验收。
- 真机前必须确认：可靠支撑、硬件急停在位、操作者已按 `]` 站立、起始姿态接近录制
  起点、decoder 证据已补齐。

## 7. 已知边界

- 只支持 Revo2 `raw_state41` 契约，单 episode、单次播放、1:1 速度。
- 真值回放不保证复现原轨迹：SONIC decoder 是闭环的，token 只在相同状态附近才有
  相近含义。这也是必须核对 decoder 身份的原因。
- 报告中的 `physical_execution` 永远是 `unverified`，除非接入 native 目标遥测与
  实测关节；DDS 写入成功不是执行器确认。
- 工具不启动模型服务、控制器或串口代理，也不切换 SONIC 版本。
