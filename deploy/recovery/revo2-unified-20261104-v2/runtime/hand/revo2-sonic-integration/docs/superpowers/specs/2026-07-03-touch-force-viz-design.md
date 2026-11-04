# 设计：Revo2 可视化触觉/力观测

日期：2026-07-03　分支：`feature/glove-viz`

## 目标

在 `examples/glove_viz.py` 的 Revo2 可视化界面上显示真实手的触觉与力/负载观测，同时保持默认可视化只读、安全：

- 触觉：使用 BrainCo Python SDK 的 `touch_sensor_setup(sid, 0x1F)` 与 `get_touch_sensor_status(sid)` 读取 Revo2Touch 电容触觉。
- 压力触觉：使用 `get_modulus_touch_summary(sid)` 与 `get_modulus_touch_data(sid)` 覆盖 Revo2TouchPressure 的 5 指 + palm summary/detail。
- 阵列压力：使用 `get_array_pressure_touch_data(sid)` 覆盖 Revo2 ArrayPressure 的 5 指 × `[Fx,Fy,Fz,Mx,My]`，按 SDK 示例将 uint16 转 int16 后 `/100`。
- 力/负载：使用 `get_motor_status(sid).currents` 作为 6 通道电机力/负载代理。
- GUI：Revo2 tab HUD 显示 `力(电流代理)`、`触觉raw N/T/P`、`st`、`压力mN`、`阵列3D Fz/ready/ok`。

## 非目标

- 不用触觉数据闭环控制手指。
- 不在只读 observer 中调用 `move()` 或 `open_hand()`。
- 不直接解析 EtherCAT PDO；当前 RS-485/Modbus GUI 复用 Python SDK API。
- 不启用 SDK DataCollector 高频 ring buffer；当前用 direct-read API，后续若需要更高刷新率再切。
- 不用触觉/压力数据估计闭环抓取或滑移，只观测。

## 架构

1. `src/revo2_control/hand.py`
   - 增加 `TouchFingerState`、`TouchState`、`PressureTouchState`、`ArrayPressureState`、`HandObservation`。
   - `Revo2Hand.read_touch()` 把 SDK 的 `TouchFingerItem` 归一化为稳定 dataclass。
   - `Revo2Hand.read_pressure_touch()` 读 pressure summary/detail。
   - `Revo2Hand.read_array_pressure()` 读 ArrayPressure status + 25 raw values 并转换单位。
   - `Revo2Hand.read_observation()` 组合 `HandState` 与所有可用触觉模态；任一模态失败只记录该 error，其它模态照常返回。

2. `src/revo2_control/hand_observer.py`
   - `HandObserver` 是纯只读后台线程：connect -> enable touch -> poll `read_observation()` -> cache latest -> close。
   - 停止时只 `close()`，不 `open_hand()`，不发运动命令。

3. `examples/glove_viz.py`
   - Drive 模式复用 `TeleopDriver` 的同一个手连接采集观测，避免串口冲突。
   - 非 drive 模式提供 `触觉/力观测 (只读)` checkbox 和 `--observe-hand` CLI。
   - HUD 通过 `format_hand_observation()` 消费稳定模型，不直接依赖 SDK 字段名。

## 测试

- `tests/test_hand_observation.py`：SDK 字段归一化、触觉 enable、motor+touch 组合、压力 summary/detail、ArrayPressure int16 转换、无 API 的降级、HUD 格式化。
- `tests/test_hand_observer.py`：只读 observer 发布最新观测、停止时只 close 不 open、连接失败暴露 error。
- `tests/test_glove_viz_touch_static.py`：GUI 入口点存在，并守住 observer toggle 不调用 `move/open_hand`。
