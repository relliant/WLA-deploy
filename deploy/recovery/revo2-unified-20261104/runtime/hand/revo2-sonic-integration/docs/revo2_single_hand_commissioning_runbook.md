# 单左 Revo2 首次微动 Commissioning 手册

## 范围

本手册验证一只 Revo2 的身份、单通道受限位移、真实 Applied ACK、回读和 stop。

- 不启动 G1 身体控制、Pico、Virdyn、SONIC deploy 或数据 exporter。
- 两个身份探针不调用运动 API。
- 首次 approval commissioning 默认使用 `index`、`delta_raw=+1`、`2000 ms`
  往返；可见验收最多允许目标通道 raw 量程的 10%。
- `hold_position=true` 是开发诊断：到位、stop、保持，不回程；它的 summary 固定
  `passed=false`、`hold_completed=true`，不能生成 approval。
- 本手册不是运动授权。现场条件、限值和 profile 必须由操作者审查后明确批准。

## 2026-07-22 现场进度

| run | code | 结果 |
|---|---|---|
| `commission-left-20260722T132720Z` | `b3b596b` | `index 9 -> 109 -> 10`，往返 ACK/readback/stop 通过，`passed=true` |
| `hold-left-20260722T133746Z` | `814c2a8` | `index 11 -> 109`，stop 后保持，最终速度 `[0,0,0,0,0,0]`，用户确认可见 |

两次运行均为 `body_control_started=false`。正式 approval 只能绑定第一条往返
commissioning，不能绑定 hold。

当前已知左手事实：

| 项目 | 值 |
|---|---|
| side | `left` |
| slave | `126` |
| serial | `BCXTL1357J2500013` |
| firmware | `1.0.16.U` |
| baudrate | `460800` |
| adapter | CH341 `1a86:7523` |
| ID_PATH | `platform-3610000.xhci-usb-0:2.3.4:1.0` |
| stable path | `/dev/serial/by-path/platform-3610000.xhci-usb-0:2.3.4:1.0-port0` |

旧 485 线已坏，不再使用。`hardware_type` 必须重新从 SDK 只读身份结果取得，不能猜测。

## 终端拓扑

```text
Terminal 1 (G1, interactive owner)
├─ protocol-level read-only identity probe
├─ SDK get_device_info-only probe
└─ one-channel commissioning

G1 body/Pico/glove/SONIC processes: all stopped
```

不要并行打开第二个串口终端，不要运行 GUI、agent 或其他探针。

## Go / No-Go

以下全部满足才进入微动：

- 手为空载，周围无人手接触，机器人有可靠支撑；
- 急停可立即触达，现场有监护人，只有一个操作者拥有终端；
- 没有身体控制、Pico、glove source、physical agent 或其他串口 owner；
- Revo2 checkout 是已提交、已推送、clean 的完整 SHA；
- G1 使用批准的 CPython 3.10/aarch64 环境和对应 Revo2 wheel；
- stable path、VID/PID、ID_PATH、slave、SN、side 均通过只读复核；
- SDK `hardware_type` 已由第二阶段只读探针取得；
- profile 的 raw 范围、速度、电流、跟踪误差和 motor state 已逐项审查；
- commissioning config、profile 和输出目录均为新路径，不能覆盖旧证据。

任一项不满足就是 No-Go。失败后先保留 evidence 并查明原因。

## 1. 固定环境

在 G1 设置本次使用的绝对路径：

```bash
REVO=/ABS/CLEAN/REVO2_CHECKOUT
PY=/ABS/APPROVED/CPYTHON310_VENV/bin/python
PRIVATE=/ABS/OWNER_ONLY/commission-left
REVO_COMMIT="$(git -C "$REVO" rev-parse HEAD)"
```

确认 checkout clean，且 SHA 是事先批准值：

```bash
git -C "$REVO" status --short
git -C "$REVO" rev-parse HEAD
```

`status --short` 必须无输出。创建仓库外私有目录：

```bash
install -d -m 700 "$PRIVATE"
```

## 2. 两阶段只读身份核验

不要为了探针重新给手上电；手固件可能在上电后自行校准。

先运行协议级探针。它只构造 FC03/FC04 请求，不包含写功能码：

```bash
env -u PYTHONPATH -u PYTHONHOME -u PYTHONINSPECT -u PYTHONSTARTUP \
  -u LD_PRELOAD -u LD_AUDIT \
  "$PY" -I -B "$REVO/scripts/probe_revo2_identity_readonly.py" \
  --port /dev/serial/by-path/platform-3610000.xhci-usb-0:2.3.4:1.0-port0 \
  --slave-id 126 \
  --expected-side left \
  --expected-vid 1a86 \
  --expected-pid 7523 \
  --expected-id-path platform-3610000.xhci-usb-0:2.3.4:1.0 \
  --timeout-seconds 2
```

结果必须重新确认 `left`、SN `BCXTL1357J2500013` 和 FW。该报告中的
`hardware_type` 按设计为 `null`。

再运行 SDK 只读身份探针。它只执行
`modbus_open -> 150 ms transport settle -> get_device_info -> modbus_close -> 150 ms callback drain`。
两个等待只处理 vendor SDK 的异步串口时序，不调用 setter 或运动 API：

```bash
env -u PYTHONPATH -u PYTHONHOME -u PYTHONINSPECT -u PYTHONSTARTUP \
  -u LD_PRELOAD -u LD_AUDIT \
  "$PY" -I -B "$REVO/scripts/probe_revo2_sdk_identity_readonly.py" \
  --side left \
  --port /dev/serial/by-path/platform-3610000.xhci-usb-0:2.3.4:1.0-port0 \
  --adapter-id-path platform-3610000.xhci-usb-0:2.3.4:1.0 \
  --adapter-vid 1a86 \
  --adapter-pid 7523 \
  --hand-serial BCXTL1357J2500013 \
  --baudrate 460800 \
  --slave-id 126 \
  --timeout-seconds 3
```

必须看到：

```text
hardware_type_setter_called=false
unit_mode_setter_called=false
motor_command_called=false
body_control_started=false
open_settle_ms=150
close_settle_ms=150
device_identity.hardware_type=<真实 SDK 值>
```

SN 不同、`uses_revo2_motor_api` 不为 true、串口已有 owner 或任何超时都停止。

## 3. 生成 motion profile

复制模板到私有目录：

```bash
cp "$REVO/examples/physical_motion_profile.left.example.json" \
  "$PRIVATE/profile.draft.json"
chmod 600 "$PRIVATE/profile.draft.json"
```

逐项填写实测/批准值，并将 `approved` 改为 `true`。不得把模板占位符或未经审查的宽范围直接用于真机。

输出必须是新文件：

```bash
env -u PYTHONPATH -u PYTHONHOME -u PYTHONINSPECT -u PYTHONSTARTUP \
  -u LD_PRELOAD -u LD_AUDIT \
  "$PY" -I -B "$REVO/scripts/create_physical_motion_profile.py" \
  --draft "$PRIVATE/profile.draft.json" \
  --output "$PRIVATE/profile.json"
```

记录输出 SHA256。后续 config、summary、approval 和 SONIC v4 config 必须使用同一 SHA。

## 4. 准备 commissioning config

```bash
cp "$REVO/examples/single_revo2_commissioning.left.example.json" \
  "$PRIVATE/commissioning.json"
chmod 600 "$PRIVATE/commissioning.json"
```

至少替换：

- 唯一 `run_id` 和全新的 `evidence_dir`；
- `expected_revo2_commit=$REVO_COMMIT`；
- SDK 探针返回的精确 `hardware_type`；
- profile 的绝对 G1 路径和 SHA256；
- 已批准的速度、电流、跟踪误差和 stop 阈值。

保留首次模板的 `channel=index`、`delta_raw=1`、`move_duration_ms=2000`，除非
操作者明确批准可见验收。BrainCo SDK 2.0.2 对该接口声明的有效范围是
`1..2000 ms`，不得超过此上限。

可见往返的 `abs(delta_raw)` 不能超过目标通道 raw 量程的 10%，且仍必须满足
profile 的范围、速度、电流、motor state 和跟踪误差。只想观察最终姿态时，可以额外
设置：

```json
"hold_position": true
```

hold 使用独立 run ID、config 和 evidence directory，不复用 commissioning 授权。

## 5. 执行一次微动

命令开始时会再次验证 clean checkout、USB identity、串口 owner、手 SN/type 和 profile。
它会在交互确认前打开 SDK 并设置 normalized unit mode，但不会下发位置目标；如果现场连
这个配置写也不允许，本阶段就是 No-Go。通过这些检查后才显示运动确认：

```bash
env -u PYTHONPATH -u PYTHONHOME -u PYTHONINSPECT -u PYTHONSTARTUP \
  -u LD_PRELOAD -u LD_AUDIT \
  "$PY" -I -B "$REVO/scripts/commission_single_revo2.py" \
  --config "$PRIVATE/commissioning.json"
```

只有现场再次确认后，输入终端给出的完整文本，例如：

```text
COMMISSION LEFT commission-left-YYYYMMDD-HHMMSS index +1
```

hold 模式会要求不同的确认文本：

```text
HOLD LEFT hold-left-YYYYMMDD-HHMMSS index +100
```

不存在 `--yes` 绕过。拒绝或输错不会发运动/stop 写。

成功标准：

- 进程返回 `0`；
- `summary.json` 为 `passed=true` 且 `error=""`；
- 只有目标通道发生变化；
- outbound 和 return 都有真实 `applied_ack` 与 `readback_accepted`；
- 最后有 `stop_verified`，位置回到允许误差内；
- `body_control_started=false`；
- events、config、profile、commit 和 adapter/device identity 的 SHA/身份一致。

hold 成功标准不同：`hold_completed=true`、`returned_to_start=false`、
`hold_position_verified`，最终位置在目标误差内且六路速度为零。它不是 approval
commissioning。

一旦运动可能已经开始，核心函数会在任何异常后请求有界 stop。出现
`defensive_stop_requested` 的失败记录时，不得生成 approval；确认前失败不会发送
运动或 stop 写命令。

## 6. 生成 evidence-bound approval

复制 approval 模板，填入最终 SONIC/Revo2 SHA、七姿态 capture/bundle/strict
identity、同一手身份和同一 profile：

```bash
cp "$REVO/examples/physical_approval.left.example.json" \
  "$PRIVATE/approval.draft.json"
chmod 600 "$PRIVATE/approval.draft.json"
```

`approval.draft.json` 不得自行添加 `commissioning`；工具从真实 summary、events
和 commissioning config 重新读取并绑定：

```bash
env -u PYTHONPATH -u PYTHONHOME -u PYTHONINSPECT -u PYTHONSTARTUP \
  -u LD_PRELOAD -u LD_AUDIT \
  "$PY" -I -B "$REVO/scripts/create_physical_approval.py" \
  --draft "$PRIVATE/approval.draft.json" \
  --commissioning-summary "left=/ABS/EVIDENCE_DIR/summary.json" \
  --output "$PRIVATE/physical-approval-left.json"
```

工具会拒绝未通过的 summary、身份/commit/profile 不一致、证据 SHA 漂移、非
`0600` 文件、非 `0700` 父目录和重复输出。把 approval、profile、config、
summary、events 作为一个只读证据包归档，不修改原件。

只有这一步成功后，才进入 SONIC v4 手册。Commissioning 成功不等于允许全身启动。

## 故障处理

| 现象 | 处理 |
|---|---|
| G1/串口不可达 | 停止，不进入 SDK probe 或 commissioning |
| adapter owner 非空 | 正常退出占用进程，禁止 `killall` 清场 |
| SN/side/type 不一致 | 视为接错设备，停止 |
| ACK 超时或不一致 | 核对 stop evidence，不重试运动 |
| current/speed/state 越界 | 急停并保存 evidence，profile 作废待复审 |
| return/stop 回读失败 | 急停，不能生成 approval |
| hold 已完成但 `passed=false` | 预期语义；检查 `hold_completed=true`，不要用于 approval |
| evidence 目录已存在 | 使用新的 run_id 和新目录，禁止覆盖 |
