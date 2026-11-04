# Revo2 灵巧手 + Virdyn 数据手套 — 开发者深度解读指南

> 面向**后续开发**的单一权威文档。整合了三套代码库的深度解读：
> ① 本项目 `revo2`（我们的控制/遥操作/可视化代码）；
> ② Virdyn **mHand Pro / mHand Studio** 手套 SDK（`third_party/mhandpro_linux_sdk`，厂商闭源 `.so` + 头/示例/驱动）；
> ③ **BrainCo Stark** 灵巧手 SDK（submodule `third_party/brainco-hand-sdk` + 完整副本 `~/brainco-hand-sdk`）。
>
> 本文档由对全部源码的逐文件解读 + 对抗式校验 + 端到端数据流综合而成。所有"约定/常量/通道序"均以源码为准，**请先读第 5 节"跨切面约定"再动代码**。
>
> 环境：所有代码在 **Jetson AGX Orin**（`orin-agx`，aarch64，JetPack R36.5 / Ubuntu 22.04，内核 `5.15.185-tegra`）本地运行，主机经 `ssh orin-vpn` 远程操作，**主机不放代码副本**。仓库在 Orin 的 `~/workspace/revo2`。

---

## 0. 一页速览（TL;DR）

| 维度 | 事实 |
|---|---|
| **两条线** | 线 A = Revo2 灵巧手控制（RS-485/Modbus）；线 B = Virdyn mHand Pro 手套遥操作 + 只读可视化 |
| **Revo2 通道序（唯一权威）** | `[Thumb, ThumbAux, Index, Middle, Ring, Pinky]`（两个拇指通道相邻在 slot 0/1）。Index 在 **slot 2** |
| **位置量纲** | 归一化整数；**0 = 张开/伸直**，六个 SDK 命令槽位均以 `POS_MAX=1000` 为满量程。七姿势 fit2 的拇指目标覆盖 0..500，但这不是硬件上限 |
| **手套节点** | 每只手 **20 节点**：0 腕；1-3 拇指（仅 3 节）；4-7 食；8-11 中；12-15 环；16-19 小 |
| **四元数序** | **wxyz**（w 在前）贯穿全代码；原生 SDK 直接给 wxyz |
| **唯一接触 SDK 的模块** | `hand.py`（懒加载 `bc_stark_sdk`）；其它业务/遥操作/可视化只依赖我们的薄接口 |
| **安全边界** | 所有运动命令必过 `safety.clamp_positions`/`clamp_durations`；当前 GUI 遥操作用 `glove_viz.py --drive --yes`，legacy 入口需额外 `--legacy-drive` |
| **可视化不变量** | `glove_viz.py` / `hand_linkage_viz.py` **绝不 import Revo2Hand、绝不开串口** → 真手永不动 |
| **测试** | 122 个纯逻辑单测，**无需硬件/SDK/.so**（懒加载结构使然），`python -m pytest` |
| **当前状态** | 线 A 实机验证完成；线 B 软件全栈完成 + 测试通过，待手套 dongle 实跑 |

**最大的坑（#1）**：通道序。**DEPRECATED 旧路径** `glove_frame_to_positions()` 的输入标定仍使用 `[Thumb,Index,Middle,Ring,Pinky,ThumbAux]`，但输出已强制重排为正式 `[Thumb,ThumbAux,Index,Middle,Ring,Pinky]`；新代码仍应使用信号更正确的 `glove_frame_to_revo2_positions()`。详见 §5.1 与 §11。

---

## 1. 总览与范围

本系统做两件事，并刻意把它们解耦：

1. **线 A — Revo2 灵巧手控制**：通过 RS-485/Modbus 连上一只 BrainCo Revo2Touch 手（本文早期记录的是一只右手；现场当前为左手），读电机状态、发 6 通道关节位置命令。✅ 已实机验证（连接/读状态/安全单指运动）。
2. **线 B — Virdyn 手套遥操作 + 可视化**：Virdyn mHand Pro 惯性手套（IMU/四元数，**非** flex 弯曲传感）经 2.4G dongle 串流 20 节点四元数；我们把它换算成 Revo2 的 6 个关节位置。两种产物：
   - **遥操作**（`glove_viz.py --drive --yes`）：手套 → 真手运动，走当前 canonical thumb/Revo2 映射。
   - **只读可视化**（`glove_viz.py` / `hand_linkage_viz.py`）：3D 骨架 + 机械手联动示意，**永不动真手**。

> 关键区分：**遥操作会动真手，可视化绝不动**。两者共用同一手套数据源与同一映射函数，但可视化在产出 6 通道位置后**停在屏幕渲染**，不接 `Revo2Hand`。

### "mHand Studio" 是什么
用户提供的 `mHandStudio.rar` 是 **Windows 版** Unity + .NET 应用，通过 UDP 广播手套数据（`docs/virdyn_reference/MHAND_STUDIO_FINDINGS.md`）。我们在 Linux 上**不**用它，而是直接 dlopen 厂商的 Linux `.so`（`third_party/mhandpro_linux_sdk`）。Studio 的逆向只贡献了两个有用事实：① 每手 20 关节（标定 XML `CQ_HR_0.xml` 双重确认）；② 四元数/UDP 广播架构。Studio 的 `.dll`（`VDMocapSDK_mHandPro.dll` 等）与我们 Linux 的 `.so` 是同源 SDK 的不同平台构建。

---

## 2. 分层架构与依赖图

自上而下，上层依赖下层。**铁律**：业务/遥操作/可视化只依赖 `Revo2Hand` 薄接口与 `virdyn` 映射，**绝不直接 import `bc_stark_sdk`**；所有运动命令必过 `safety`。

```
LAYER 5  入口/可运行 + 系统脚本
  examples/*.py（read_state / safe_finger_demo / move_one_demo / teleop_run /
                glove_sim / glove_sniff / glove_teleop / glove_viz / hand_linkage_viz）
  scripts/*.sh（setup_env / build_ch341 / install_ch341_persist /
                build_xr_usb_serial / install_xr_usb_persist）+ udev 规则 + ch341/ch341.c
        │  import revo2_control / 给 OS 装驱动建 venv
        ▼
LAYER 4  采集/编排（我们的 src）
  glove_stream.py（后台线程，GloveFrame 快照）
  teleop.py（FlexCalibration / map_flex_to_positions / quats_to_positions / GloveCalibrator）
  glove_udp.py（FrameSpec UDP 编解码，FOHEART/模拟器用）
        │
        ▼
LAYER 3  设备 + 映射（我们的 src）
  hand.py（Revo2Hand）★唯一接触 bc_stark_sdk★
  virdyn.py 映射（glove_frame_to_revo2_positions/_raw、FLEXION_CHAINS、_thumb_opposition）
  glove_fk.py（forward_kinematics、rotate_vec）  glove_skeleton.py（SKELETON_EDGES）
        │
        ▼
LAYER 2  纯边界/数学（无硬件、无 SDK、被单测全覆盖）
  safety.py（clamp_positions/clamp_durations/build_single_finger_target + 所有数值/通道常量）
  quat.py（wxyz 四元数：normalize/conjugate/multiply/relative_rotation/rotation_angle/bend_angle）
        │
        ▼
LAYER 1  厂商 SDK / OS（外部）
  bc_stark_sdk.main_mod（BrainCo 原生 aarch64 wheel；★懒加载★，仅在 hand.py:_sdk() 内 import）
  third_party/mhandpro_linux_sdk（Virdyn libVDMocapSDK_mHandProArm64.so + 头文件=ABI 真相源；
                                   ★急加载★，VirdynGlove.__init__ 即 dlopen）
  内核模块 ch341.ko（CH340→/dev/ttyUSB0→/dev/revo2hand）
            xr_usb_serial_common.ko（Exar XR21V→/dev/ttyXRUSB0→/dev/virdynglove）
            + udev + brltty 屏蔽
```

**两个加载时机要分清**（来自校验修正）：
- `bc_stark_sdk` —— **懒加载**：只在 `hand.py:_sdk()` 内 `from bc_stark_sdk import main_mod as m`，所以无 SDK 的机器能 import + 单测全部 src。
- `libVDMocapSDK_*.so` —— **急加载**：`VirdynGlove.__init__` 里 `ctypes.CDLL(so_path)` 立即执行（`virdyn.py`）。所以**模块级 import virdyn 是安全的（不碰 .so），但构造 `VirdynGlove(...)` 就会 dlopen**。`virdyn.py` 模块 docstring 说"lazily loaded"指的是"只在连硬件时才构造"，措辞略含糊。

---

## 3. 硬件与系统启动（Jetson Orin 现实）

Orin 的 stock 内核**既没有 CH341（CH340）也没有 Exar XR21V 驱动**，且 Ubuntu 的 brltty 会抢 CH340。串口节点**只有跑过下列脚本后才存在**。

| 设备 | 适配器 / VID:PID | 节点（+symlink） | 驱动 | 装法 |
|---|---|---|---|---|
| Revo2 手 | CH340 `1a86:7523` | `/dev/ttyUSB0` → `/dev/revo2hand` | `ch341.ko`（out-of-tree） | `sudo bash scripts/install_ch341_persist.sh` |
| Virdyn 手套 dongle | Exar/MaxLinear XR21V，VID `0x04e2` | `/dev/ttyXRUSB0` → `/dev/virdynglove` | `xr_usb_serial_common.ko` | `sudo bash scripts/install_xr_usb_persist.sh` |

### 三个必知坑
1. **brltty 抢 CH340**（关键）：盲文守护把任何 `1a86:7523` 当盲文显示器，attach 后约 2 秒抢走串口（dmesg：`interface 0 claimed by ... brltty`→`disconnected`）。`install_ch341_persist.sh` 会自动 `systemctl mask brltty-udev.service`。恢复：`sudo systemctl unmask brltty-udev.service`（uninstall 不会自动恢复）。
2. **`.ko` 绑定内核**：out-of-tree 模块只对 `5.15.185-tegra` 有效；内核升级须重编。`ch341.c` 来源 = 内核 stable tag `v5.15.185`（`scripts/ch341/SOURCE.md` 记 sha256；`build_ch341.sh` 校验 sha 但**只警告不中止**）。XR 驱动源码在 `third_party/mhandpro_linux_sdk/driver/Linux_3.6/`。
3. **udev 规则按 VID-only 匹配手套**：`99-virdyn-xrusb.rules` 只匹配 `ATTRS{idVendor}==04e2`（无 idProduct）→ 会认领**任何** Exar/MaxLinear tty。XR21V 也可能被通用 `cdc-acm` 抢；若 `/dev/ttyXRUSB0` 不出，拔插一次让专用驱动赢得 probe。

### 脚本子命令
- `build_ch341.sh` / `build_xr_usb_serial.sh`：`build`（仅编译）｜`load`（编译+insmod）｜`unload`（rmmod）。CH341 load 前需先 `modprobe usbserial`。
- `install_*_persist.sh`：`install`（复制 `.ko`→`/lib/modules/$(uname -r)/extra`、`depmod`、写 `/etc/modules-load.d/*.conf`、装 udev 规则、reload）｜`uninstall`。脚本均 `set -euo pipefail`、幂等、路径相对自身。

---

## 4. 环境与安装

```shell
# 1) 克隆含 submodule
git clone --recurse-submodules <repo>      # 已克隆则 git submodule update --init

# 2) Python 环境（建 .venv + 装依赖）
bash scripts/setup_env.sh && source .venv/bin/activate

# 3) 线 A 驱动（含屏蔽 brltty）
sudo bash scripts/install_ch341_persist.sh

# 4) 线 B 驱动（dongle 插上即出 /dev/ttyXRUSB0）
sudo bash scripts/install_xr_usb_persist.sh
```

- **Python**：3.10.12（`pyproject.toml` 要求 `>=3.10`，src 布局，pytest `pythonpath=src testpaths=tests addopts=-q`）。
- **Revo2 SDK**：`bc-stark-sdk==2.0.2`（原生 wheel `manylinux_2_31_aarch64`，glibc≥2.31；R36.5=2.35 OK）。从 **PyPI** 装（BrainCo OSS 对 2.0.2 返回 404）。submodule 锁 `771f211`。
- **Orin 开发/手套环境锁**（`requirements-lock.txt`）：`bc_stark_sdk==2.0.2 / numpy==1.26.4 / colorlog==6.10.1`。**测试只需 `pytest`**（`requirements-dev.txt`），不需要 numpy/SDK。G1 双手 physical agent 不使用这个通用锁；它必须使用 `requirements-g1-physical-cp310-aarch64.lock` 与 `scripts/g1_physical_wheelhouse.py` 提供的 cp310/aarch64、逐 wheel SHA256、离线安装流程，详见 `docs/RELEASE_WHEEL.md`。
- **setup_env.sh 行为**：若存在 `requirements-lock.txt` 则优先用它（会忽略 SDK requirements + 显式 `bc-stark-sdk==2.0.2` pin）。
- **手套 `.so`**：放 `third_party/mhandpro_linux_sdk/lib/arm64/libVDMocapSDK_mHandProArm64.so`（gitignore，不入库；sha256 在 `SOURCE.md`）。
- **可视化窗口**（从 SSH 在 Orin 物理屏开 GL 窗口）：`DISPLAY=:1 QT_QPA_PLATFORM=xcb`。
- **串口组**：`nvidia` 已在 `dialout`/`tty`（需重登或 `newgrp dialout`）。

> **`.so` 路径是相对的** → 可视化/示例必须从仓库根目录运行，否则 `ctypes.CDLL` 失败。

---

## 5. 跨切面约定（动代码前必读）

### 5.1 Revo2 通道序 —— **唯一权威**
```
slot:  0       1         2       3        4       5
       Thumb   ThumbAux  Index   Middle   Ring    Pinky
       (弯曲)  (对掌)
```
- 来源三处互证：BrainCo `python/demo/sdk_enum_test.py`（`FingerId` 枚举）、`python/gui/constants.py`（`FINGER_IDS` / `MOTOR_NAMES_EN`）、`python/demo/hand_demo.py:66`。本项目 `safety.py` docstring、`virdyn.REVO2_CHANNEL_NAMES`、`FLEXION_CHAINS` 键集 `{0,2,3,4,5}` 完全一致。
- 两个拇指通道**相邻**在 slot 0/1。Revo2 **没有手指外展/张开（abduction）DOF**，手套的张开量被丢弃，唯一例外是单独的 ThumbAux 对掌通道。

> ⚠️ **陷阱**：BrainCo 自己的 `revo2_ctrl.py:189` / `revo2_ctrl_multi.py` 注释把它写成 `[Thumb, Index, Middle, Ring, Pinky, Wrist]` —— **这是过时的错误注释**，没有 Wrist DOF，slot 1 是 ThumbAux。别信注释，信枚举。
>
> ⚠️ **本项目历史 bug**：曾有代码把 ThumbAux 放错 slot。**DEPRECATED** 的 `FINGER_BONE_PAIRS` / `frame_to_bend_pairs` 仍按旧标定输入序 `[Thumb,Index,Middle,Ring,Pinky,ThumbAux]` 取信号；`glove_frame_to_positions()` 现在会在输出边界强制重排为正式六槽顺序，不再静默驱动错电机。**新代码仍必须用 `glove_frame_to_revo2_positions()`**，因为它使用 chain-sum 和真正的对掌信号。
>
> `examples/move_one_demo.py` 的 `FINGER_NAMES` 已按本节权威序维护：`[Thumb, ThumbAux, Index, Middle, Ring, Pinky]`，默认 `--finger 2` 才是 Index。

### 5.2 手套 20 节点骨架
```
0  Hand(腕,根)
1-3   Thumb  (Thumb, Thumb1, Thumb2)        ← 拇指只有 3 节
4-7   Index  (Index, Index1, Index2, Index3)
8-11  Middle
12-15 Ring
16-19 Pinky
```
- 来源 `VDMocapSDK_mHandPro_DataType.h` 的 `_HandNodes_` 枚举；镜像在 `virdyn.HN`、`glove_skeleton.NODE_NAMES`。
- 每个 per-node SDK 数组长度恒 20。`SKELETON_EDGES` 是 19 条边（N-1）的树，根在腕。
- 拇指弯曲链只有 2 个相邻对（1→2, 2→3），其余 4 指各 3 对（MCP+PIP+DIP）。所以各指 chain-sum 量纲不可比 → **必须**靠 per-finger 标定归一。

### 5.3 四元数 = wxyz（w 在前），全代码统一
`quat.py`、`virdyn.GloveMocapData.quaternion`、`glove_stream.GloveFrame.quaternions`、`glove_fk.rotate_vec`、`glove_udp` 默认 `FrameSpec.quat_order='wxyz'` —— 全是 wxyz。原生 SDK 直接给 wxyz。只有 `glove_udp` 能用 `_to_wxyz`/`_from_wxyz` 处理 xyzw。**喂 xyzw 会静默算错角度**，并使 Face Forward（依赖 `conjugate(normalize(q))` 是合法逆）失效。

### 5.4 归一化位置量纲（注意极性反直觉）
- `POS_MIN=0`（张开/伸直），六个 SDK 命令槽位的 `POS_MAX=1000` 表示满量程。`open_hand()` 发全 0。
- slot 0（拇指弯曲）与 slot 1（ThumbAux 对掌）都使用 0..1000。七姿势
  `natural-task-v1` fit2 映射将拇指弯曲目标限制在 0..500，这是该映射的目标覆盖，
  不能据此把 SDK/硬件上限改成 500。
- 设备侧 `set_finger_unit_mode(Normalized)` 用 0..1000；Physical 模式则同一个 "500" 是 500 度 —— 连上后务必先设 Normalized。

### 5.5 量纲与其它常量
- 位置：无量纲整数；正式命令六槽范围均为 0..1000；时长：毫秒，限幅 `[200, 2000]`（下限防过快，BrainCo SDK 2.0.2 硬上限 2000）；弯曲角：弧度 `[0, π]`（`rotation_angle = 2·acos(min(1,|w|))`，用 `|w|` 让 q 与 -q 同角）；手套节点坐标/`REST_OFFSETS`/`INITIAL_NODES`：米（手约 0.15m，可视化放大 ×3）；Modbus 波特 460800，slave 127。
- **世界坐标系**：SDK `position[]` 使用 `Initial()` 指定的坐标系（米）。当前默认是 `WS_Unity=1`，并配套传入由 Geo rig 转换得到的 `INITIAL_NODES_R/L_UNITY`；原始 `INITIAL_NODES_R/L` 只可与显式 `WS_Geo=0` 配套使用。拇指对掌在**腕坐标系**计算。
- **标定索引约定有两套，别混**：
  - 原生路径 `glove_frame_to_revo2_positions`：**slot-indexed**，`calibrations[i]` 直接对应 slot i，**无 channel_order**。
  - IMU/UDP 路径 `map_flex_to_positions`/`quats_to_positions`：**glove-channel-indexed**，flex 与 calibrations 都按手套通道索引，再经 `channel_order` 路由到 slot。
- **连接状态码**（`VirdynGlove.connect()`/`reader.start()` 返回）：`1=Right, 2=Left, 3=both`。

---

## 6. 控制核心：`Revo2Hand` 与安全边界

### `src/revo2_control/hand.py` — `Revo2Hand`
唯一接触 `bc_stark_sdk` 的模块。SDK 经 `_sdk()` 懒加载。

| 方法 | 签名 | 说明 |
|---|---|---|
| `connect` | `@classmethod async connect(port=None, baudrate=None, slave_id=None) -> Revo2Hand` | 主入口。`init_logging()`；`port=None` 时经 `_discover_port()` 按 VID/PID 发现（CH340 优先，找不到抛 `RuntimeError` 提示 ch341）；`baudrate=None`→`Baud460800`；`slave_id=None`→`127`。`client = await m.modbus_open(port, br)`，读 `get_device_info`，再 `set_hardware_type(sid, info.hardware_type)`（**包在 `try/except: pass` 里**，见坑）。|
| `read_state` | `async read_state() -> HandState` | `get_motor_status` → 拷进 `HandState(positions/speeds/currents/states)`，与 SDK 对象解耦。通道序同 §5.1。|
| `move` | `async move(positions, durations_ms, min_ms=200, max_ms=2000) -> List[int]` | 全 6 指。`clamp_positions` + `clamp_durations` → `set_finger_positions_and_durations`。**返回被限幅后的实际整数位置**（用于日志/校验）。|
| `move_one` | `async move_one(finger, value, duration_ms=800, min_ms=200, max_ms=2000) -> List[int]` | 动一指、其余**保持当前实测位置**。先 `read_state()`，再 `build_single_finger_target(...)`。修复了"发绝对向量误动静止指"的回归。|
| `open_hand` | `async open_hand(duration_ms=800)` | 全 0（张开）。|
| `set_unit_mode_normalized` | `async set_unit_mode_normalized()` | 设 `FingerUnitMode.Normalized`。连上后先调。|
| `close` | `async close()` | `modbus_close` —— **只关串口，不握拳**。刻意无"握拳"helper。|

- `_discover_port` 探测序：CH340 `1A86:7523` → FTDI `0403:6001`/`0403:6015` → CP210x `10C4:EA60`，取 `ports[0].get('port_name')`（用 `.get`，缺键返回 None 不抛）。
- 本机改进于 BrainCo 的 `open_modbus_revo2`：后者硬编 `Revo2Basic`，我们用**真实** `info.hardware_type`（本手是 Revo2Touch）。

### `src/revo2_control/safety.py` — 安全边界（纯逻辑，无依赖）
```python
NUM_FINGERS=6  POS_MIN=0  POS_MAX=1000  THUMB_INDEX=0  THUMB_MAX=1000
clamp_positions(positions) -> List[int]      # 校验长度/数值/有限；六槽逐元素 clamp 到[0,1000]；返回 int
clamp_durations(durations, min_ms=200, max_ms=2000) -> List[int]
build_single_finger_target(current, finger, value) -> List[int]  # 改一指、保其余、整体再 clamp
SafetyError(ValueError)                       # 结构非法（长度错/非数值/bool/NaN/inf）
```
**每条运动命令都必过这里。** 它无 SDK/numpy 依赖，可在任何机器单测。

### `src/revo2_control/quat.py` — 纯四元数数学（wxyz tuple，无 numpy）
`normalize / conjugate / multiply(Hamilton 积) / relative_rotation(parent⁻¹·child) / rotation_angle([0,π],用|w|) / bend_angle / quats_to_bend_angles`。刻意只算**单一标量弯曲角**（与具体关节分解无关、鲁棒），下游标定再把它变成 0..1 命令。

---

## 7. 手套接入：`virdyn.py` + `glove_stream.py`

### `GloveMocapData`（ctypes，镜像厂商头，**字段序即 ABI，勿改**）
```python
_fields_ = [("glove",c_int),("isUpdate",c_bool),("frameIndex",c_int),
            ("devicePower",c_float),("frequency",c_int),
            ("sensorState",c_int*20),
            ("gyr",(c_float*3)*20),("acc",(c_float*3)*20),
            ("velocity",(c_float*3)*20),("position",(c_float*3)*20),
            ("quaternion",(c_float*4)*20)]   # [20][4] wxyz
MOCAP_CALLBACK = ctypes.CFUNCTYPE(None, GloveMocapData, GloveMocapData)  # void cb(R, L) 按值传
```

### `VirdynGlove(so_path)` — 薄 ctypes 绑定
- `__init__` 即 `ctypes.CDLL(so_path)`（**急加载**）并绑定 `Initial / SetGloveDataCallBackFunc / Connect / DisConnect / SetHandDimension`(AttributeError-guarded)。
- `initial(world_space=WS_UNITY, init_pos_r=None, init_pos_l=None)`：默认传与 `WS_Unity` 匹配的 `INITIAL_NODES_R/L_UNITY` rest rig；原始 Geo rig 来自厂商示例 `libCodeTest.h` USE_EXIST 分支，仅供显式 `WS_GEO` 使用。**传零会使 SDK `position[]` 退化** → 手形错乱（曾踩的根因）。
- `set_callback(fn)`：保存 `self._cb_ref` —— **必须保活，否则 Python 回调被 GC，SDK 调用已释放内存**。
- `connect() -> int`；`set_hand_dimension(True)`（厂商在 Connect **之后**调）；`disconnect()`。

### 映射函数（CORRECT 路径）
- `glove_frame_to_revo2_raw(frame) -> List[float]`：6 个原始标量（弧度），序 = §5.1。
  - slot 0 Thumb = `bend(1→2)+bend(2→3)`（chain-sum）
  - slot 1 ThumbAux = `_thumb_opposition`（腕系下 Hand→Index 与 Hand→Thumb 相对旋转之间的夹角；与弯曲**不同**的 DOF）
  - slot 2/3/4/5 = 各指 chain-sum 弯曲（MCP+PIP+DIP）
- `glove_frame_to_revo2_positions(frame, calibrations) -> List[int]`：raw → `calibrations[i].normalize()`（slot-indexed，**无 channel_order**）→ `×COMMAND_MAX[i]` → `clamp_positions`。`calibrations` 必须 6 项。`frame` 可是原始 `GloveMocapData` 或 `GloveFrame` 快照（`_node_quat` 鸭子类型适配）。
- `_thumb_opposition` 要靠**张开/内收拇指**标定（slot 1），不是靠卷拇指。

### `glove_stream.py` — `GloveStreamReader`（GUI 无关，后台线程）
- `start()`：`Initial`+`set_callback(_on_data)`+`Connect`+`set_hand_dimension(True)`，返回连接状态。
- `_on_data(right, left)`：**立刻** `_snapshot` 把基本类型拷进不可变 `GloveFrame`（在锁内）—— 因为**SDK 按值传且复用缓冲**，回调返回后读原始结构体是危险的。消费者经 `latest()`/`latest_left()` 读稳定副本。
- `GloveFrame`：`frame_index/power/frequency/positions[20]/quaternions[20](wxyz)/sensor_states[20]`，纯 Python，无 ctypes 引用。
- 可单测：直接用假 frame 调 `_on_data`，永不 `start()`/dlopen。

---

## 8. 遥操作映射：`teleop.py`

```python
@dataclass FlexCalibration(open_value: float, closed_value: float)   # 字段名是 open_value/closed_value（原始读数，不一定是弧度）
  .from_samples(open_samples, closed_samples)   # 取均值；空批抛 ValueError
  .normalize(raw) -> [0,1]                       # (raw-open)/(closed-open) 限幅；span==0 返回 0.0（不动）；极性无关

map_flex_to_positions(flex, calibrations, channel_order=DEFAULT)  # 6 通道→6 位置；flex/calib 按 glove 通道索引，经 channel_order 路由
quats_to_positions(pairs, calibrations, channel_order=DEFAULT)    # 6 (parent,child) 对→bend 角→map_flex_to_positions（calib 单位=弧度）

class GloveCalibrator:                            # 采集工作流
  add_open(bend6) / add_closed(bend6)             # 喂 glove_frame_to_revo2_raw(frame)，保持与运行时同一 6-标量空间
  is_ready() / build() -> 6×FlexCalibration       # 各指开/闭样本均值
  calibrations_to_list / from_list                # JSON 序列化（{"open","closed"}）
```

> **再次强调索引约定**（§5.5）：原生路径 slot-indexed 无 channel_order；IMU/UDP 路径 glove-channel-indexed 有 channel_order。把 channel_order 风格的标定喂给 `glove_frame_to_revo2_positions` 是静默错误。

---

## 8.5 录制 / 回放：`recording.py`

遥操作会话可录下、再回放（回放到可视化=安全，或回放驱动真手=需确认）。核心层
`src/revo2_control/recording.py` 是**纯数据+时序，不 import 任何硬件/SDK/串口**，
可离线开发与单测。

```python
@dataclass RecordedFrame(t, frame_index, quaternions[20×wxyz], sensor_states[20], positions[6])
  .to_dict()/.from_dict()                      # JSON 往返
  .from_glove(t, GloveFrame, positions)        # 从一帧 GloveFrame + 已映射的 6 通道位置构造
                                               # positions = 已过 safety.clamp_positions 的逐槽量程整数

class SessionRecorder(path, meta=None)          # 流式 JSONL 写：首行 {"_meta":...}，其后每帧一行
  .record(frame)                               # 逐帧 flush（崩溃也留下可回放的前缀；不缓存整段，适合长会话）
  .close() / 支持 with

load_recording(path, with_meta=False)           # → list[RecordedFrame]（或 (meta, frames)）
iter_playback(frames, speed=1.0, sleep=time.sleep)  # 按记录时间戳间隔 yield 每帧；speed>1 更快；sleep 可注入便于测试；speed<=0 抛 ValueError
```

> **文件格式**：line-per-frame JSONL，首行是 `{"_meta": {...}}` 头（hand/fps/是否 drive/标定文件名等），其后每行一帧。
> **录制存什么**：t（相对会话开始秒）、手套 20 四元数、sensor_states、frame_index、**实际发给手的 6 个 clamp 后位置** —— 足够既重建手套姿态、又重放驱动真手。
> **接线状态**：核心层 + 单测（`tests/test_recording.py`）已完成。把 `--record` 接进 `glove_teleop.py`、以及回放脚本 `examples/teleop_playback.py`（`--drive` 重放真手 / 默认安全回放）属于待接线项（动真手须先与用户确认）。

---

## 9. 端到端数据流（逐跳）

### (a) Revo2 连接 + 读 + 动（直到 bc_stark_sdk）
```
Revo2Hand.connect(None,None,None)                        hand.py
  → _sdk()  → bc_stark_sdk.main_mod  → init_logging()
  → _discover_port(): m.available_usb_ports(0x1A86,0x7523) → ports[0].get('port_name') = /dev/ttyUSB0
  → br=Baudrate.Baud460800; sid=127
  → client = await m.modbus_open(port, br)
  → info = await client.get_device_info(127)
  → try: client.set_hardware_type(127, info.hardware_type)  # 失败被静默吞
读：read_state() → client.get_motor_status(127) → HandState([Thumb,ThumbAux,Index,Middle,Ring,Pinky])
动：move(pos6, dur6) → clamp_positions(六槽≤1000) + clamp_durations([200,2000])
                     → client.set_finger_positions_and_durations(127, pos, dur)  → 返回被 clamp 的 pos
单指：move_one(f,v) → read_state() → build_single_finger_target(cur, f, v) → move(...)
收尾：close() → m.modbus_close(client)   # 只关串口
```

### (b) 手套遥操作（native .so → 真手）
```
libVDMocapSDK_*.so 回调 void cb(R,L) 按值 (自身线程)                  MOCAP_CALLBACK
  → GloveStreamReader._on_data → _snapshot 锁内拷成 GloveFrame        glove_stream.py
消费循环 reader.latest() → GloveFrame(right)                          examples/glove_teleop.py
  → glove_frame_to_revo2_positions(frame, calib)                      virdyn.py
      → glove_frame_to_revo2_raw: slot0/2/3/4/5=chain-sum bend; slot1=thumb opposition(腕系)
      → calib[i].normalize(raw[i]) → ×1000 → clamp_positions(六槽≤1000)
  → 仅 --drive 时 Revo2Hand.move(pos,[move_ms]*6,min=max=move_ms)     hand.py（再 clamp 一次，防御纵深）
标定子流：--calibrate 引导 OPEN/CLOSED → GloveCalibrator.add_* → build → JSON
```

### (c) 手套可视化（只读，**不动真手**）
```
同 (b) 数据源 → GloveStreamReader → GloveFrame
QTimer ~30fps(33ms) → reader.latest()/latest_left()
HandSkeleton.update(frame, face_forward):
  默认 source=auto canonical landmarks：有效 SDK position[20][3] 优先
      → 无有效 position 时 fallback 到 studio-pointline quaternion FK
      → wrist-local / view transform → 19 条 SKELETON_EDGES
  J 可强制 SDK position[20][3]、studio-pointline quaternion FK 或 articulated FK 对照
Tab2 每侧 Revo2RetargetController.update(frame):
  默认 source=SDK position mapping，输出唯一 positions6_raw
  K 可显式切 quaternion mapping；SDK 解算失败不会静默 fallback
  普通预览与 teleop 均只用 update_from_positions(positions6_raw)
  nearest-tip overlay 默认关闭，等待双手四指诊断数据后再决策
不变量：默认/观察模式不开串口 → 真手永不动；只有显式 --drive 才发命令
```
> **2026-07 更新**：`glove_viz.py` 已重写为**双 Tab QTabWidget**（键 `1`/`2`/`Tab` 切换）：
> - **Tab1 手套 Glove**：默认使用 **auto canonical landmarks** 画点线骨架；有效 SDK `position[20][3]` 优先，无效时 fallback 到 studio-pointline quaternion FK。`J` 可强制 SDK `position[20][3]` 直连、studio-pointline quaternion FK 或 articulated FK 诊断源。Tab1 是人手骨架显示，不使用 Revo2 C/V/B/G 校准。
> - **Tab2 机械手 Revo2**：**真实 URDF mesh**（自写 binary-STL 解析 + `GLMeshItem`，`revo2_control.revo2_urdf`），**左右两只手**。默认来源是 SDK position 映射，`K` 可显式切四元数映射。左右各自持有 controller，但普通预览与 teleop 都消费同一份安全限幅后的 `positions6_raw`，因此画面就是将要发送的六通道姿势。保存的 C/V/B/G 校准仍默认加载；`--ignore-revo2-calibration` 可在不删除文件的前提下做左右对称的未校准诊断。仍**只读不驱动真手**，除非显式 `--drive` 并确认。
> - nearest-tip overlay 当前默认关闭；HUD 的四指距离仅用于诊断，不代表已经做接触补偿。机械手映射的最终门槛仍是真手佩戴测试。

### (d) UDP / 模拟器路径（FOHEART 风格 + 仿真，**非真 Virdyn 路径**）
```
模拟器 glove_sim.py: make_frame_quats(t) 造 12 骨(6 identity 父 + 6 绕X弯子)
  → encode_quaternion_frame(quats, FrameSpec(num_bones=12,quat_offset=0,bone_stride=16,'<f','wxyz'))
  → UDP 发到 host:port (默认 127.0.0.1:5001)
接收 teleop_run.py: receive_frames(port) → parse_quaternion_frame(payload, spec) → [(w,x,y,z)]
  → pairs=[(bones[p],bones[c]) for (p,c) in pairs_idx] → quats_to_positions(pairs, calib, channel_order)
  → 默认 dry-run 打印；--drive 才 Revo2Hand.move
嗅探 glove_sniff.py: 只听 + hexdump + LE float32 猜测 → 反推真实 FrameSpec
```
> 真 Virdyn 手套**不走** UDP 自解析路径（Virdyn ≠ FOHEART，闭源二进制）。`glove_udp.py` 的 `FrameSpec` offset/stride 是**占位符**，`teleop_config.example.json`（16 骨）是占位模板；真实包布局需用 `glove_sniff.py` 先抓。`teleop_config.sim.json`（12 骨，对 (i,i+6)，closed=π/2）匹配模拟器。

---

## 10. 可视化子系统、示例阶梯、运行流程

### 可视化（`examples/glove_viz.py` / `hand_linkage_viz.py`）
- 技术栈 PySide6 + pyqtgraph `GLViewWidget`。两文件 `__init__` 都先 `validate_skeleton(SKELETON_EDGES)`（19 边树，覆盖全 20 节点）快速失败。
- `glove_viz.py`：双手骨架，右手 cyan / 左手 orange；`HAND_GAP=0.5` 左右分开；"正视/Face Forward"切换（默认 = 实际朝向）。
- `hand_linkage_viz.py`：左 = 活体手套骨架（`GLOVE_X=-0.55`），右 = Revo2 卡通示意（`REVO2_X=+0.45`）由 `glove_frame_to_revo2_positions` 驱动；`default_calibrations()=6×FlexCalibration(0.0, CLOSED_RAD=1.7)` 让无标定文件也能跑。`revo2_value_to_curl_rad(val, full_scale)=clamp(val/full_scale)×CLOSED_RAD`；六个命令槽位 `full_scale=1000`；拇指对掌 `opp_rad=(thumbAux/1000)×OPP_MAX_RAD(55°)` 横向施加。
- **不变量**：只读；`import hand_linkage_viz` 必须无副作用（`main()` 受 `__name__` 守卫），以便 headless pytest `importorskip('pyqtgraph.opengl')`。
- 单进程独占手套：viz/teleop/sniff 都排他开 dongle，开第二个会连不上 → 先 `pkill -f glove_viz.py`。运行：`DISPLAY=:1 QT_QPA_PLATFORM=xcb .venv/bin/python examples/glove_viz.py`（从仓库根）。

### 示例安全阶梯（按风险递增）
| 示例 | 动手？ | 用途 / 关键 CLI |
|---|---|---|
| `read_state.py [port] [slave]` | 否 | 连→`device_info`→`read_state`→`close`，验证整条 comms |
| `move_one_demo.py --finger --value --duration-ms` | **是（1 指）** | `move_one`：动一指、保其余。**当前正确范式** |
| `safe_finger_demo.py` | **是** | ⚠️ **DEPRECATED 范式**：发绝对 6-向量会误动静止指（如拇指）。仅历史保留 |
| `glove_sim.py` + `teleop_run.py --config ...sim.json` | 否（dry-run） | 无硬件跑通整条 UDP 回路 |
| `teleop_run.py --config ... --drive --legacy-drive` | **是** | legacy UDP 路径驱动真手 |
| `glove_teleop.py --calibrate` → dry-run → `--drive --legacy-drive` | 标定否 / dry否 / drive是 | legacy native 路径遥操作；`--move-ms 100 --rate 30` |
| `glove_viz.py --drive --yes` | **是** | 当前 thumb/canonical Revo2 映射路径；明早实测优先用这个 |

**新机冷启动顺序**：`setup_env.sh` → `install_ch341_persist.sh` → `read_state.py`（无动）→ `move_one_demo.py`（首次安全动）→ 手套：`install_xr_usb_persist.sh` → `glove_viz.py`（只读确认）→ **确认现场安全后** `glove_viz.py --drive --yes`。

---

## 11. 测试

- **122 个测试**，13 个 `test_*.py`，纯逻辑、**无硬件/SDK/.so**（靠懒加载结构 + 直接喂 `_on_data` 假帧）。`python -m pytest`（pyproject 已配 `pythonpath=src`）。唯一依赖 `pytest==9.1.1`。
- **覆盖良好（可放心重构）**：`safety`（test_safety 14 + test_move_one 8）、`teleop`（16）、正确 virdyn Revo2 映射（test_virdyn_revo2 15）、`quat`（14）、`glove_skeleton`（10）、virdyn ctypes 结构（9）、calibrator（7）、glove_udp（编/解 10）。
- **覆盖较薄**：`glove_stream`（5，仅快照逻辑，`start()`/Connect/左右手未测）、`glove_fk`（7，仅几何性质且**只测 legacy 均匀 bone_len 路径，未测 REST_OFFSETS 真实路径**）、`hand_linkage_viz`（7，无 Qt 时跳过）。**`hand.py` 无专门测试**（连接/读/动只经常量间接验证）。
- **故意保留的两套映射测试**：`test_virdyn.py` 锁 DEPRECATED 旧序（Index→slot1），`test_virdyn_revo2.py` 锁正确序（Index→slot2）。**别"修"旧测试** —— 它们守护老调用/老标定。
- 关键守护用例：`test_all_channels_share_sdk_full_scale`（六槽统一 SDK 量程）、`test_current_thumb_at_399_unchanged_when_moving_index`（move_one 回归金丝雀）、`test_rotation_angle_in_zero_pi_even_for_negative_w`（q/-q 同角）。

---

## 12. BrainCo Stark SDK 参考（上游契约 + 我们没用的能力）

我们经 `from bc_stark_sdk import main_mod as sdk`（别名 `libstark`）调用；真正协议逻辑在原生 Rust 核里，示例只是薄封装。

### 我们用的（Modbus/RS-485 控制契约）
| 符号 | 签名 | 备注 |
|---|---|---|
| `sdk.modbus_open` | `async (port, Baudrate) -> DeviceContext` | baudrate **必须是 Baudrate 枚举**（非 int）|
| `sdk.modbus_close` | 三种形态都在树内：`sdk.modbus_close(client)`(同步) / `await client.modbus_close()` / `await sdk.modbus_close(ctx)` | 用你 wheel 实际暴露的那种 |
| `sdk.available_usb_ports(vid,pid)` | `-> bytes`(JSON `[{port_name}]`) | **注意**：此 API 其实在 `bc_edu_sdk`（手套/臂环）；Stark 手用 `list_available_ports()`/`auto_detect`。本项目 hand.py 经验是 Orin 上 `auto_detect` 不出口，用 `available_usb_ports(0x1A86,0x7523)` 能发现 |
| `client.get_device_info(sid)` | `-> DeviceInfo` | `.hardware_type/.serial_number/.firmware_version/.sku_type/.description`，谓词 `.uses_revo2_motor_api()/.uses_revo2_touch_api()` |
| `client.set_hardware_type(sid, StarkHardwareType)` | | 选寄存器映射；本手真实类型 Revo2Touch=11 |
| `client.get_motor_status(sid)` | `-> MotorStatusData(.positions/.speeds/.currents/.states/.is_idle())` | 6 列表，序 §5.1 |
| `client.touch_sensor_setup(sid, 0x1F)` | | 开 5 指电容触觉；只影响触觉上报，不发运动命令 |
| `client.get_touch_sensor_status(sid)` | `-> list[TouchFingerItem]` | Revo2Touch 5 指 `[Thumb,Index,Middle,Ring,Pinky]`；`Revo2Hand.read_touch()` 归一成 `TouchState` |
| `client.get_modulus_touch_summary/data(sid)` | `-> list[int]` | Revo2TouchPressure：summary 为 5 指 + palm，detail 为采样点 raw 列表；`read_pressure_touch()` 归一成 `PressureTouchState` |
| `client.get_array_pressure_touch_data(sid)` | `-> {"status":..., "data":[25]}` | Revo2 ArrayPressure：5 指 × `[Fx,Fy,Fz,Mx,My]`，uint16 负数需转 int16 后 `/100`；`read_array_pressure()` 归一成 `ArrayPressureState` |
| `client.set_finger_positions_and_durations(sid, pos[6], dur_ms[6])` | | 主位置命令；`0xFFFF` 位置=保持当前角 |
| `client.set_finger_unit_mode(sid, FingerUnitMode.Normalized)` | | 连上先调；0..1000 仅在 Normalized 成立 |
| 其它 | `set_finger_positions / _and_speeds / set_finger_position(_with_millis/_with_speed) / set_finger_speed(s)/current(s)/pwm(s)` | speed/current/pwm 范围 ±1000（符号=方向：正=闭合）|

**关键常量**：`FingerId{Thumb=0,ThumbAux=1,Index=2,Middle=3,Ring=4,Pinky=5}`；默认 slave 左 `0x7e`(126)/右 `0x7f`(127)，范围 1-247；`StarkHardwareType{Revo2Basic=10, Revo2Touch=11, Revo2TouchPressure=12, ...}`；`int(Baudrate)` 是**枚举索引**（v2.0.0 重排过，BAUD5MBPS 6→7）→ **绝不持久化/比较 int**，用枚举成员或 `baudrate_to_int()`；PyO3 枚举**不可哈希**（用 `int(enum)` 作 dict 键）。

**坑**：`open_modbus_revo2` 失败时 `sys.exit(1)`（非抛异常）——长循环遥操作里别直接用；`set_slave_id`/`set_serialport_baudrate` 会**重启设备**(~3s) 需重连；`logger.py` import 时建 `./logs/` 并挂 root logger（有副作用）。

### 我们没用、但可取用的能力（`~/brainco-hand-sdk`）
- **其它传输**：CAN 2.0 / CANFD（ZLG、SocketCAN）、EtherCAT（PDO 1kHz 循环 + SDO + FoE DFU）。**控制 API 与传输无关**——切传输只换 init 调用，`set_finger_*`/`get_motor_status` 不变。CANFD CAN-ID = `(slave<<16)|(master<<8)|len`（按 slave+master 过滤，非精确 id）。
- **高频触觉采集**：SDK 的 `DataCollector` 可把 motor / capacitive / pressure summary / detailed / ArrayPressure 轮询进 typed ring buffer。当前 GUI 用 direct-read API 统一进 `HandObservation`，已覆盖电容、压力 summary/detail、ArrayPressure；若需要更高频率或少阻塞，再切 DataCollector。
- **自适应抓取** `revo2_tactile_grasp/`：DataReader→AlgorithmModule(接触/滑移/刚度 LSTM)→TactileGraspController。**注意**：`on_stiffness_update` 有未 await 的 async 调用（示例非生产级）。
- **DataCollector**：后台线程高频轮询进 typed ring buffer（高于我们 per-call Modbus 读），见 `demo/hand_monitor.py`。
- **DFU/auto_detect/comm_frequency_test**：固件升级、协议自检、各传输实测速率（可用来评估 CANFD/EtherCAT 是否比当前 Modbus 460800 更快）。
- C/C++ 层（`~/brainco-hand-sdk/c/`）与 Python 功能对等。

---

## 13. Virdyn mHand Pro / mHand Studio SDK 参考（`third_party/mhandpro_linux_sdk`）

厂商闭源 Linux SDK。本目录入库**源码/头/示例/驱动**，`.so`/`.ko`/`bin/` gitignore。

### `include/VDMocapSDK_mHandPro_DataType.h`（ABI 真相源）
- `_GloveMocapData_`：`glove(GloveMode) / isUpdate / frameIndex / devicePower[0,1] / frequency(Hz) / sensorState[20] / gyr[20][3] / acc[20][3] / velocity[20][3] / position[20][3](米) / quaternion[20][4](wxyz)`。另有带指尖虚拟点的 `_GloveMocapDataWithVirtual_`（`positionVirtual[5][3]`）。
- 枚举：`_HandNodes_`(20，见 §5.2)、`_SensorState_{SS_None,SS_Well=1,SS_NoData,SS_UnReady,SS_BadMag=4}`、`_GloveMode_{None,Right=1,Left=2,Both=3}`、`_WorldSpace_{WS_Geo=0,WS_Unity,WS_UE4}`、`_CalibrationMode_{CM_Apose=0,CM_Ppose}`、`_CalibrationState_{CS_UnStart,CS_InPose,CS_Successed,CS_Failed}`、`_Frequency_{60,72,80,96,120}`、`_ConnectState_`、`_Gesture_`(22 种)、`_Tremor_`(震动反馈)、磁校准结构。
- 回调类型：`GLOVEMOCAPDATA_CALLBACK = void(*)(_GloveMocapData_ R, _GloveMocapData_ L)`（按值）。

### `libCodeTest.h` / `libCodeTest.cpp` / `main.cpp`（官方调用示例）
dlopen `.so` 后用 `GetProcAddress` 取函数指针的完整 API 面：
- 生命周期：`Initial(WS, initPosR[20][3], initPosL[20][3])`（**必须先调**）→ `SetGloveDataCallBackFunc(cb)` → `Connect() -> ConnectState` → ... → `DisConnect()`。多手套有 `_multi` 变体。
- 其它：`SetHandDimension(bool)`、`GetGesture`、`GetTremor/SetTremor`、`SetFrequency`、`SetModelNodesPositionInInitialPose`、`RecvMocapData`、虚拟点回调 `SetGloveDataWithVirtualCallBackFunc`。
- 标定：`StartCalibration(CM_Apose, rootQuat[4])` / `FastCalibration(whichGlove)` / `CancelCalibration` / `GetCalibrationProgress`；**磁校准**系列 `StartMagCorrect / CancelMagCorrect / EndMagCorrect / GetMagCorrectResult`（普通校准约 30s，重校约 75s）。
- `InitialNodesPosition_r/l[20][3]`（USE_EXIST 分支的真实 rest-pose 坐标，米，`WS_Geo`）—— 即我们 `virdyn.INITIAL_NODES_R/L` 的来源；传它 SDK 才能跑内部 FK 输出有效 `position[]`。
- `main.cpp` 是交互式键盘 demo（`c`连接/`d`断开/`m`磁校准/`p`姿态校准/`a`自动上传/`1`fps/`2`四元数/`3`位置），展示调用时序。
- `main.cpp` 的 `LIB_PATH` 默认指向 `kylin_v10_arm64`，本项目 Orin 用的是 `lib/arm64/libVDMocapSDK_mHandProArm64.so`。

### 驱动 `driver/Linux_3.6/`
Exar/MaxLinear XR21V USB-UART 驱动源（`xr_usb_serial_common.c` 等），编出 `xr_usb_serial_common.ko` → dongle 枚举为 `/dev/ttyXRUSB0`。

### 我们怎么用（`virdyn.py` 对照）
`VirdynGlove` 用 ctypes 而非 GetProcAddress，绑定 `Initial/SetGloveDataCallBackFunc/Connect/DisConnect/SetHandDimension`；`Initial` 默认传真实 rest rig；回调里立刻快照（按值 + 复用缓冲）。**标定 API（StartCalibration/磁校准）目前未在我们 wrapper 暴露**——是后续可接的扩展点（见 §15）。

### mHand Studio 逆向遗留（`docs/virdyn_reference/`）
- `MHAND_STUDIO_FINDINGS.md`：Studio 经 UDP 广播（可配 IP+端口）；`mHandAPI.dll` 暴露 `OnRecvMocapData`/`GetConnectState` 等；每手 20 关节。
- `CQ_HR_0.xml`(右手)/`CQ_HL_0.xml`(左手)：`NODE0..NODE19` 各 4-float 四元数（open/reference pose）+ `NODE0Y` 根 yaw。**右手 XML 与本项目右手 Revo2Touch 对应，可直接复用作 open-pose 参考**。
- 仍 OPEN 的逆向项：Studio UDP 包精确字节布局、`[DllImport]` 全表、Studio 侧四元数分量序、默认端口。（**与 Linux native 路径无关**——native 路径已用 `.so` + 头确认 wxyz。）

---

## 14. 坑与排错（高价值清单）

1. **通道序（#1 footgun）**：权威 = `[Thumb,ThumbAux,Index,Middle,Ring,Pinky]`。DEPRECATED pair/标定输入仍是旧序，但 `glove_frame_to_positions` 输出已强制重排；新代码继续用 `glove_frame_to_revo2_positions`，勿把旧标定直接交给正式路径。
2. **位置极性反直觉**：0=张开，1000=弯曲；`open_hand()` 发全 0；`close()` 关串口不握拳。
3. **拇指两种量程别混**：SDK 命令 slot 0/1 都是 0..1000；七姿势 fit2 的 slot 0 目标覆盖仅 0..500。slot 1 是不同 DOF，靠张开/内收标定。拇指仅 3 节（chain-sum 2 项）。
4. **四元数 wxyz**：喂 xyzw 静默算错，破坏 Face Forward。仅 `glove_udp` 能 remap。
5. **回调按值 + 缓冲复用**：必经 `GloveStreamReader.latest()`（锁内快照）读，勿在回调后读原始结构体；`VirdynGlove._cb_ref` 必须保活防 GC。
6. **`Initial()` 传零 → `position[]` 退化**（手形错乱根因）；用默认 `INITIAL_NODES_R/L` rest rig。
7. **标定索引两套别混**：native = slot-indexed 无 channel_order；IMU/UDP = glove-channel-indexed + channel_order。
8. **viz 只读不变量**：默认/观察模式不 import `Revo2Hand`、不开串口；Tab1 默认用 auto canonical landmarks（有效 SDK `position[]` 优先，否则 quaternion FK fallback）；保持 `import` 无副作用。
9. **Orin 串口**：`/dev/ttyUSB0` 须先编/装 `ch341.ko` + 屏蔽 brltty；手套须 `xr_usb_serial_common.ko`。**端口不出 ≈ 内核模块/brltty 问题，不是接线问题**（`connect()` 的 RuntimeError 即指向此）。`.so` 路径相对 → 从仓库根运行。
10. **`set_hardware_type` 静默失败**：`connect()` 用 `try/except: pass` 包它；若读正常但动作异常，怀疑寄存器映射错（Revo2Basic vs Revo2Touch）。`move()`/`move_one()` 返回**被 clamp 后**的位置，所以被静默限幅的命令在日志里仍"看似成功"。
11. **单指运动用 `move_one`**（读活体、保其余）；`safe_finger_demo.py` 的绝对向量范式会误动静止指（已弃用）。**业务代码绝不直接调 `bc_stark_sdk.set_finger_*`** —— 必经 `hand.move()` 继承安全 clamp。
12. **UDP 路径非生产就绪**：`FrameSpec` offset/stride 是占位符，example config 未填——先用 `glove_sniff.py` 抓真包。`clamp_durations` 下限 200ms 是安全特性；时长单位是 ms 非秒。
13. **手套四元数 FROZEN（frameIndex 仍自增）= SDK 缺可写的 `CalibrationFiles/`**：Virdyn `.so` 的姿态解算器（内嵌 ncnn）在启动时会 `mkdir` 并打开一个**位于`dirname(realpath('/proc/self/exe'))/CalibrationFiles/`** 的工作目录里的 `CQ_HR_0.xml` / `CQ_HL_0.xml`（每手 20 四元数标定）。**注意该路径既不是 CWD、也不是`.so` 所在目录，而是严格跟随运行解释器**——venv 下 `/proc/self/exe` 解析为真身 `/usr/bin/python3.10`，于是 SDK 目标变成 `/usr/bin/CalibrationFiles`（用户不可写）。**症状**：该目录缺失/不可写时，`mkdir` 失败、两个 XML 永远打不开，发布的 `quaternion[20][4]` 保持 FROZEN（各节点角度变化 <0.5°），而 `frameIndex` 仍正常自增——极易误判为"连上了但手套坏了"。曾用 `mermaid.parse` 式静态判断/凭印象误判已修复，实则 strace 才是判据。**修复**：连接前（`GloveStreamReader.start()` 已内置）调用 `revo2_control.sdk_workdir.ensure_calibration_dir()`——它按 `/proc/self/exe` 自算目标目录、目录可写时**自动创建并从 `docs/virdyn_reference/` 拷入两个 XML**；不可写（`/usr/bin` 这种）时**不吞错、不 raise**，而是打印可直接粘贴的 `sudo` 一行命令并指向 `scripts/install_glove_calibfiles.sh`（幂等，sudo 路径）。**铁律：永远不要把 SDK 的 `Failed to create directory` 这行 grep/吞掉**——这个 bug 当初就是被吞错而长期隐藏的；判定 live/frozen 一律用 `strace -e openat` 看 `CQ_H?_0.xml` 是否 `fd>=0`（无 `EACCES`/`ENOENT`）+ 看节点四元数角度是否有变化，别靠肉眼读源码。

---

## 15. 扩展点

- **新 USB 适配器**：在 `hand._KNOWN_USB_SERIAL` 加 VID/PID（FTDI/CP210x 在内核内，免驱）。
- **新手命令**：加到 `Revo2Hand`，输出必过 `safety.clamp_*`；用显式 `FingerId` 名→索引映射构 6-向量，别用位置字面量（避开 ThumbAux/Wrist 混淆）。
- **换/接新手套**：保持分层 —— 厂商 SDK → `src/revo2_control/` 薄 wrapper（发 per-finger 四元数/角度）→ `quat.py` → `teleop.py` 标定归一 → `safety` → `Revo2Hand.move`。`GloveMocapData._fields_` 与 `NODES_HAND` 必须与厂商头同步（ABI）。
- **填真实 UDP FrameSpec**：`glove_sniff.py` 抓 → 填 `FrameSpec`（num_bones/quat_offset/bone_stride/float_fmt/quat_order）→ `parse/encode` 无需改码 → 用 encode→parse 往返测试验证。
- **接 Virdyn 标定/磁校准**：当前 `VirdynGlove` 未暴露 `StartCalibration`/磁校准；可仿现有 ctypes 绑定补 `Initial/Connect` 之外的函数指针，对应 `libCodeTest.h` 签名。
- **联动 viz 接真手**：`glove_frame_to_revo2_positions` 已返回安全 clamp 的 6-向量，可直接喂 `Revo2Hand.move`；当前 viz 刻意停在示意。务必保持只读路径与驱动路径分离。
- **可视化用真实 FK**：把 `update` 从 `frame.positions` 改为 `forward_kinematics(frame.quaternions, rest_offsets=REST_OFFSETS)`；`REST_OFFSETS` 由 `capture_rest.py`（docstring 引用，快照中缺）从平摊右手采集。
- **换传输（CAN/CANFD/EtherCAT）**：只换 init 调用，控制 API 不变（§12）；先 `comm_frequency_test` 实测是否真比 Modbus 460800 快。

---

## 16. 已知矛盾与待办（文档间）

- **`GLOVE_RESEARCH.md` 已过时**：整篇描述的是 BrainCo bc-edu-sdk **flex 手套**（VID 21059/PID 6，115200，6 通道）—— **不是**用户实际的 Virdyn mHand Pro（IMU/四元数）。当作历史死胡同，以 README/TELEOP/本指南为准。
- **`HANDOFF.md` 部分过时**：仍把 CH340 当"最大阻塞"（已解决）、把手套型号当"未知"（已确定 Virdyn）。读它取**代码管理规则**与 SSH 信息即可。
- **测试数恒增**：TELEOP 早期 50 → README 70 → RESUME 78 → 现 122（最新以 `pytest` 实跑为准）。
- **四元数序在旧文档间有矛盾**：README 说 wxyz，TELEOP 修正段一度写 (x,y,z,w)，Studio 逆向标"未决"。**Linux native 路径已由 `.so` + 头确认 = wxyz**，以代码为准。
- **`forward_kinematics` 真实 REST_OFFSETS 路径未被测试覆盖**（`test_fk.py` 只测 legacy 均匀路径）；`capture_rest.py` 不在仓库快照中。
- **`tactile_grasp` 示例有未 await 的 async bug**，且模型版本钉死（torch<2.0/numpy<2.0）—— 当参考非生产。
- 各 READ 报告的 LOC 普遍 +1（计了 1-indexed 末行号），勿据行数到行。

---

## 附录 A — 一句话文件索引

**我们的 src（`src/revo2_control/`）**
- `hand.py` — `Revo2Hand`：连接/读/动（懒加载 SDK，唯一接触 bc_stark_sdk）
- `safety.py` — 命令 clamp + 全部数值/通道常量（纯，全测）
- `quat.py` — wxyz 四元数数学（纯，无 numpy）
- `teleop.py` — `FlexCalibration` / 映射 / `GloveCalibrator`
- `virdyn.py` — `GloveMocapData` ctypes / `VirdynGlove` / 正确映射 + DEPRECATED 旧映射
- `glove_stream.py` — `GloveStreamReader` 后台快照
- `glove_udp.py` — `FrameSpec` UDP 编解码（FOHEART/模拟器，**非真 Virdyn**）
- `glove_fk.py` — FK + `rotate_vec`（live viz 只用 rotate_vec）
- `glove_skeleton.py` — `SKELETON_EDGES`(19 边树) + `validate_skeleton`

**示例（`examples/`）**：`read_state`(只读) / `move_one_demo`(正确单指) / `safe_finger_demo`(弃用范式) / `teleop_run`(UDP) / `glove_sim`(模拟器) / `glove_sniff`(抓包) / `glove_teleop`(native 遥操作) / `glove_viz`(双手骨架) / `hand_linkage_viz`(联动示意)

**脚本（`scripts/`）**：`setup_env` / `build_ch341`+`install_ch341_persist`+`99-revo2-ch340.rules`(线A) / `build_xr_usb_serial`+`install_xr_usb_persist`+`99-virdyn-xrusb.rules`(线B) / `ch341/`(内核模块源)

**第三方**：`brainco-hand-sdk`(submodule，锁 771f211，勿改) / `mhandpro_linux_sdk`(Virdyn vendor，.so gitignore)

---

## 附录 B — 关键常量速查表

| 常量 | 值 | 出处 |
|---|---|---|
| `NUM_FINGERS` | 6 | safety.py |
| `POS_MIN / POS_MAX` | 0 / 1000 | safety.py |
| `THUMB_INDEX / THUMB_MAX` | 0 / 1000 | safety.py（与 SDK 六槽统一量程）|
| `NODES_HAND` | 20 | virdyn.py / 厂商头 |
| Revo2 通道序 | `[Thumb,ThumbAux,Index,Middle,Ring,Pinky]` | `REVO2_CHANNEL_NAMES` / FingerId |
| `FLEXION_CHAINS` 键 | `{0:Thumb[1,2,3], 2:Index[4-7], 3:Middle[8-11], 4:Ring[12-15], 5:Pinky[16-19]}` | virdyn.py |
| 四元数序 | wxyz | 全代码 |
| 波特 / slave | 460800 / 127 | hand.py / 实机 |
| CH340 VID:PID | `1a86:7523` → /dev/revo2hand | scripts |
| XR21V VID | `0x04e2` → /dev/virdynglove | scripts |
| 默认 SO | `third_party/mhandpro_linux_sdk/lib/arm64/libVDMocapSDK_mHandProArm64.so` | virdyn/teleop |
| UDP 默认端口 | 5001 | glove_udp |
| 连接状态码 | 1=Right, 2=Left, 3=both | VirdynGlove.connect() |
| 可视化刷新 | 33ms (~30fps) | viz |
| 显示环境 | `DISPLAY=:1 QT_QPA_PLATFORM=xcb` | VIZ_RUNBOOK |
| 硬件 | **过时**：这是早期一只右手的记录。现场左手是 Revo2Touch **Left**, SN `BCXTL1357J2500013`, slave `126`, fw `1.0.16.U`（见 README 当前硬件状态）。**不要把这里的右手 SN 复制进任何配置**——右手数值必须由只读身份探针取得 | 实机 |

---

*本指南由对 `revo2` + `mhandpro_linux_sdk` + `brainco-hand-sdk` 三套代码库的逐文件深度解读、对抗式校验与端到端综合生成。后续如改动通道序/四元数序/安全限幅，请同步更新 §5 与对应单测。*
