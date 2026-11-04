# 线 B 调研：BrainCo 数据手套 → Revo2 遥操作

> 调研来源：SDK 仓库 `third_party/brainco-hand-sdk/python/edu/`（手套支持**就在同一个 SDK 仓库里**，
> 不是另一套 repo）+ BrainCo PyPI/OSS。完成于 2026-06-24。

## 1. 设备与连接（已查清）
- **设备**：BrainCo 动捕**数据手套**（Glove），属于 `bc-edu-sdk` 的"教育设备"家族
  （同族还有 EMG **臂环 Armband**）。
- **连接方式**：手套**无线** → **USB 接收 dongle** → 主机串口。
  - USB 识别：**VID `21059` (0x5243)，手套 PID `6`**（臂环 PID 1 或 5）。
  - 发现接口：`libedu.available_usb_ports(21059, 6)`（与我们 Revo2 端口发现同一套机制）。
  - **波特率 115200**。
- **当前状态**：⚠️ **dongle 现在没插在 Orin 上**（`lsusb` 只有 CH340 手 + 键盘/hub）。
  跑手套前需要先把**手套 + dongle** 接上。

## 2. SDK（已查清，有 aarch64 坑）
- 包名 **`bc-edu-sdk`**，`from bc_edu_sdk import main_mod as libedu`。
- **⚠️ 版本坑**：示例 `edu/requirements.txt` 锁的是 `bc-edu-sdk==0.3.2`，但 **0.3.2 没有 Linux wheel**
  （只有 mac/win）。**用 0.4.0**：PyPI 有 `manylinux_2_34_aarch64`，OSS 另有 `manylinux_2_31_aarch64`。
  Orin glibc 2.35 两者都满足。
- 启动序列（见 `edu/glove_example.py`）：
  ```python
  device = libedu.PyEduDevice(port_name, 115200)
  await device.start_data_stream(libedu.MessageParser("Glove-device", libedu.MsgType.Edu))
  await device.get_dongle_pair_stat()              # 查 dongle 配对
  await device.set_flex_config(libedu.SamplingRate.SAMPLING_RATE_50)  # 50Hz
  await device.start_sensor_data_stream()
  # 轮询：
  flex = libedu.get_flex_buffer(count, clean=True) # 弯曲
  imu  = libedu.get_imu_buffer(count, clean=True)  # 加速度/陀螺
  mag  = libedu.get_mag_buffer(count, clean=True)  # 磁力计
  ```

## 3. 手套数据模型（遥操作关键）
- **Flex（弯曲）：6 通道**（`FlexData`：seq_num + 6 路通道值）——**这是遥操作主信号**。
- 另有 IMU（acc/gyro）、磁力计（手腕/姿态用，遥操作可选）。
- 6 路 flex 天然对应手的 6 个自由度。

## 4. 遥操作映射设计（待实现）
```
手套 6×flex (≈50Hz)
   │  ① 每通道标定 min/max（握拳/张开各采一次）
   │  ② 归一化到 0..1（线性 + clamp）
   │  ③ 映射到 Revo2 六槽统一 SDK 命令量程 [0,1000]
   │     正式顺序 [拇指弯曲,拇指对掌,食,中,环,小]（没有腕关节槽）
   ▼
Revo2Hand.move(positions, durations)   # 复用现有薄封装 + safety clamp（六槽≤1000）
```
- 关键工程点：**通道↔手指映射顺序**需现场标定确认（手套通道编号未必等于手的手指序）。
- 安全：沿用 `safety.clamp_*`；遥操作循环建议限频 + 限速（duration floor）+ 死区滤抖。
- 可加一层 `Glove` 薄封装（连接/读 flex/标定），与 `Revo2Hand` 对称，业务层做映射、可单测。

## 5. 下一步（线 B）
1. 让用户接上手套 + dongle，确认 `lsusb` 出现 VID 0x5243。
2. 装 `bc-edu-sdk==0.4.0`（aarch64），跑只读 `glove_example` 看 6×flex 数据流。
3. 写 `Glove` 薄封装 + 标定流程。
4. 写 `teleop` 映射（glove flex → Revo2），先**干跑打印**目标位置，确认无误后再驱动手。
