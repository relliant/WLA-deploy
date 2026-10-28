# 正式控制器：SONIC 原生 ZMQ + protocol v4

这是当前唯一运行链路。身体控制器用 SONIC 自己的 `--input-type zmq` 与
protocol v4 token 输入；Thor 只负责推理并发布 token，不再有任何租约、会话身份、
反重放或动作授权用的跨机时钟。观测与只读目标遥测仍使用时钟映射，不能混淆。

## 0. 验收状态

**当前安装（2026-10-26）：发布名仍为 `md_wla-g1-controller-native-v4`，profile `native_v4`。**
二进制为 `b5ce53a4655783365d1fb4352e1f54b8581dc1f4f14349e70e6c630e6f8917e9`、
5,777,120 字节，正式路径仍是 `assets/native-controller/g1_deploy_onnx_ref`。
已完成机器人本机构建、库路径检查、encoder/decoder CUDA graph 自检与入口 dry-run，
没有启动控制器或发送动作。目标遥测能力 `body_targets_telemetry=true`。
本次部署记录见 [deploy/native-v4-deployment.json](../deploy/native-v4-deployment.json)。

**历史身体 token 交权验收（2026-10-21）** 对应旧二进制 `a47055f5…`、5,772,176 字节，
不是本次新构建的物理验收。历史记录见 `deploy/g1/evidence/native-v4/ACCEPTANCE.md`。

历史构建现场验证的两项：身体 token 交权，以及**断流回退**——Thor 发送器退出后，控制器在 token
过期后自动回到本地静止参考闭环，身体保持授权，无故障无停机。

**新构建尚未验证，不得视为通过**：实机交权/回退、三路实时遥测、双手实际动作、
`o`/`O` 停止、长时间运行、跨机器人迁移。
这些项目需要单独验收，本页其余内容描述设计意图，不是验收结论。

调试时看每秒一行状态即可判断链路所处阶段：

```text
[v4 profile] latched=1 token_intake=1 token_age_ms=12 motor_started=1 encoder=0 source=thor_token
```

- `latched=0` → `[` 没生效（终端焦点或按键未被读到）
- `token_intake=1` 但 `token_age_ms` 很大或为 `-1` → 没有新 token 到达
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
  Token -->|"token 超过 --token-max-age-ms"| Local
  Local -->|"新的有效 token"| Token
  Token -->|"写失败 / 传感器故障 / o/O"| Fault["粘滞停止"]
```

- **没有总时长限制。** 控制器不会因为运行时间、缺 token 或缺流而退出。
- **没有 60 秒验证窗口。** 该窗口只存在于冻结的 r17d/r18 候选。
- **过期 token 只丢弃。** 发送端不再钉住第 29 行、不再延长计划；控制器在
  `--token-max-age-ms`（默认 500 ms）内没收到新 token 就回到本地静止参考闭环。
- **源切换有 3 秒混合。** 起点优先取最近实际写入的目标，其次取新鲜实测关节位置；
  绝不续用旧 token 的目标。
- **60 秒与 120 秒的时钟映射与这条链路无关。** 身体侧不看任何跨机时间戳。

## 3. 手部使能

`--enable-hands` 让控制器发布 `kEnabled`。条件是：

- 当前有一次**成功的 DDS 写入**，且写入时间在 150 ms 内；
- 这次写入来自 Thor token，或来自本地站立闭环（`is_using_encoder_`）。

因此站立完成后就可以测双手，不需要先有 Thor 动作。断开 Thor 后，只要身体仍在本地闭环
写入，`kEnabled` 继续成立，双手按 200 ms 租约续发保持目标。

**这句必须准确理解**：心跳证明的是"有一次新鲜的成功写入"，不是"关节真的到位"，也不是
"这次写入被执行器确认"。Thor 进程死亡或链路中断超过租约时，手部代理仍会自行 disarm。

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
  --auto-hand-sequence --viewer
```

需要手部在无 Thor 动作时也能使能时，Thor 侧追加：

```bash
bash tools/md_wla_thor_live.sh '<本次任务指令>' 0 \
  --enable-at-measured-hold --auto-hand-sequence
```

`--enable-at-measured-hold` 让 enable 的目标取代理反馈里的当前实测归一化位置（不是模型预测），
`--auto-hand-sequence` 让身体心跳 enabled 之后自动按 agent 已确认的模式推进 arm → enable。

现场顺序：`]` 站立 → 确认站稳 → `[` 交权 → 确认 `sdk_accepted` 增长 → 双手 `arm`/`enable`
（或由 `--auto-hand-sequence` 自动完成）→ `o/O` 停止。

### 自动 arm → enable

`--auto-hand-sequence` 让发送器在身体心跳 `enabled` 之后自动推进两步使能，无需在 Thor 终端
输入。判据与手动路径完全相同，只是由发送器读代理反馈的 `accepted_mode` 来驱动：

| 代理反馈 | 发送器动作 |
| --- | --- |
| `disarm`（含首次 arm 被拒后仍是 `disarm`） | 重发 `arm`，200 ms 一次 |
| `arm` | 先确认有可用目标，再发 `enable` |
| `enable` | 只续发心跳，不再推进 |

三点实现约束，都是踩过的坑：

1. `enable` 必须有目标。没有当前计划行时 `request_mode('enable')` 会抛异常，所以自动路径先调
   `can_enable()` 判断，没有目标就跳过重试——否则一次普通 token 间隙会中断整个发送器。
2. 首次 `arm` 可能因身体心跳尚未稳定而被拒。拒绝后发送器本地 `mode` 已是 `arm` 而代理仍报
   `disarm`，因此判定条件写成 `mode in (None, 'arm') and reported == 'disarm'` 才能重试。
3. 手动输入的 `disarm`/`hold` 优先；自动推进只在 `command is None` 时生效。

## 5. 能力损失（与租约版本相比）

- **没有远端 STOP。** protocol v4 头里没有停止字段；发送一个"停止包"会被解码成动作。
  Thor 终端的 `STOP` 只停止发布，不会停机器人。停止只有机器人本地 `o/O` 与硬件急停。
- **没有会话身份与反重放。** 任何能连上 5556 并按 v4 发包的进程都能驱动身体。
- **没有跨机时钟映射。** 身体只用本地接收时间判断 token 是否过期。
- **没有运行期摘要或 Git 校验。** 入口只做结构检查（存在、非符号链接、在部署根内、
  可执行位）与 build-info/argv 能力检查。这不提供字节级防篡改证明。
- **"保持"是闭环跟踪静止参考姿态**，不是冻结关节。参考是默认站姿，从大幅伸手姿态回退会主动动作。

## 6. 无动作检查

```bash
# 机器人：相机、手部代理 argv、完整 native argv；不启动任何进程
python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run

# 机器人：只加载 encoder/decoder 与 CUDA graph，不构造控制器
assets/native-controller/g1_deploy_onnx_ref --local-policy-engine-check \
  assets/sonic/model_decoder.onnx assets/sonic/model_encoder.onnx

# 机器人：二进制身份自检（aarch64，只能在 G1 上跑）
assets/native-controller/g1_deploy_onnx_ref --md-wla-build-info
```

`--md-wla-build-info` 应返回 `controller_profile=native_v4`、`remote_stop_supported=false`、
`token_max_age_ms=500`、`total_duration_limit_seconds=0`。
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

优先使用本仓库 `deploy/g1/install-native-v4.sh`，它拒绝覆盖既有 staging/rollback，
修正 RUNPATH 并在切换前运行无设备检查。本次旧版本保留在
`assets/native-controller-rollback-20261026`；不是新的日常启动入口。

以下是等价步骤的说明，不要对已经完成的安装重复执行。在机器人上
（把 `<新目录>` 换成 `/tmp/md_wla-native-*` 的实际名字）：

```bash
A=/home/unitree/lsy/md_wla_deploy/assets
S=$A/sonic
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

迭代与网络受阻记录见 `deploy/g1/evidence/native-v4/iterations/`。

归档 `deploy/g1/assets/native-controller/` 已包含这个二进制，与发布清单的 sha256 和字节数
一致；`restore.py` 的结构检查通过。归档里的是打过 `$ORIGIN/lib` 补丁的版本。

## 9. 回退

本次遥测更新的上一版是机器人 `assets/native-controller-rollback-20261026/`，
同为 `native_v4`，缺少可选目标遥测时当前 Thor 接收器仍兼容。回退前必须停止所有
身体控制器，保留当前载荷，不覆盖既有回退目录。新构建的物理验收不沿用旧结论。

更早改造前的链路保存在 `deploy/g1/snapshots/pre-native-v4-20261021/`，回退必须同时替换
`assets/native-controller/` 与 `tools/`（二进制与入口是成对的）。步骤见该目录 `README.md`。
