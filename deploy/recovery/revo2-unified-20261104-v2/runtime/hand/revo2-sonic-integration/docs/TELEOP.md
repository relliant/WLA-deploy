# Virdyn (VIRBYN) mHand → Revo2 遥操作

> 你的手套 = **Virdyn mHand Pro**(IMU 惯性手套,非 flex)。它通过 2.4G dongle →
> Windows 上的 **mHand Studio** 采集融合 → **UDP 广播骨骼流**(每关节四元数)。
> 手接在 Orin 上,所以:**Windows 出数据(UDP)→ Orin 收 UDP → 驱动手**。

## 架构
> 当前手套→Revo2 修复路径在 `examples/glove_viz.py`：
> Tab2/teleop/drive 默认走每侧独立的 `Revo2RetargetController`，以
> SDK position canonical landmarks 产生唯一 `positions6_raw`；普通预览、
> teleop 画面和右手 driver 共用这份结果，不再各自重算。`K` 可显式切到
> quaternion source，但 SDK 解算失败不会静默 fallback。下面的 `teleop_run.py` UDP
> 路线和 `glove_teleop.py` 原生路线是 legacy 调试入口；它们的
> `--drive` 现在必须额外加 `--legacy-drive` 才会动真手。

```
Virdyn 手套 ─2.4G─▶ dongle ─▶ [Windows: mHand Studio]
                                      │ UDP 广播到 Orin IP 192.168.102.206:<port>
                                      ▼
                        [Orin] examples/teleop_run.py
                          parse_quaternion_frame  (glove_udp.py)
                          → 选 parent/child 骨骼对 → quats_to_positions
                            (quat.py 算弯曲角 → 标定归一化 → safety clamp)
                          → Revo2Hand.move()  ─▶ 灵巧手
```

## Legacy 调试路径的软件状态
- `revo2_control/quat.py` — 四元数→弯曲角(纯数学)
- `revo2_control/teleop.py` — `quats_to_positions`（弯曲角→标定→按六槽统一
  SDK 命令量程 0..1000→safety）
- `revo2_control/glove_udp.py` — `FrameSpec` + `parse_quaternion_frame`(参数化字节解析)
- `examples/glove_sniff.py` — 抓包 hexdump,用来反推真实包格式
- `examples/teleop_run.py` — 端到端运行器,**默认 `--dry-run` 只打印不动手**

## Legacy UDP 路径若要启用，仍缺的两块
1. **真实 UDP 包格式** → 填 `frame_spec`(num_bones / quat_offset / bone_stride /
   float_fmt / quat_order)。用 `glove_sniff.py` 抓包反推,或找 Virdyn 要 UDP 协议文档。
2. **每关节标定** open/closed 弯曲角 → 填 `calibration`(张手采一次、握拳采一次取均值)。

## 上手步骤(等硬件)
### Windows 侧
1. 装 Virdyn mHand Studio,插 dongle,手套开机配对。
2. 打开 **Broadcast / OpenShare**,目标 IP 填 Orin `192.168.102.206`,端口记下(默认假设 5001)。

### Orin 侧
```shell
source .venv/bin/activate
# 1) 抓包反推格式
python examples/glove_sniff.py --port 5001 --count 5
# 2) 按抓到的长度/浮点布局填 teleop_config.json(参考 teleop_config.example.json)
# 3) 干跑:只打印目标位置,手不动 —— 先确认映射合理
python examples/teleop_run.py --config teleop_config.json
# 4) legacy UDP 实时驱动(会动手!仅调试旧路径)
python examples/teleop_run.py --config teleop_config.json --drive --legacy-drive
```

## 安全
- 默认 `--dry-run`,绝不动手;`--drive` 才驱动,且每帧位置都过 `safety.clamp_*`(六通道统一限幅至 0..1000)。
- 实时模式每帧 `move-ms` 限定运动时长(默认 120ms),避免过快。
- 建议先单指、小幅验证再全手。

## 备选(若 Linux 收 UDP 走不通)
- 找 Virdyn 要 **Linux SDK** / UDP 协议文档(virdyn@outlook.com)。
- 或在 Windows 上做“手套→位置”换算，再把正式六槽命令
  `[Thumb,ThumbAux,Index,Middle,Ring,Pinky]` 发给 Orin；六个 SDK 命令槽位的
  满量程均为 1000。

---

## ⚠️ 修正:Virdyn 的正确接入方式(2026-06-24 源码确认)

调研确认 **Virdyn ≠ FOHEART**,不能用本仓库的 `glove_udp.FrameSpec` 自写解析器去解 Virdyn:
- 本仓库的 `parse_quaternion_frame`/`FrameSpec` 适用于 **FOHEART 类 ASCII/CSV 手套**和**我们自己的模拟器**(`glove_sim.py`),**不适用 Virdyn**。
- **Virdyn 是闭源二进制**,官方方式:**ctypes 链接厂商 `libVDMocapSDK_DataRead.so`,读 `MocapData` 结构体**。
  - 连接:**UDP 广播,默认端口 7000**;握手 `UdpOpen → UdpSendRequestConnect → UdpRecvMocapData`。
  - 每手 **20 关节**(拇指 3 节,食/中/环/小各 4 节);每节 pos + **四元数(x,y,z,w)** + gyro/acc/velocity;float32。

### 现成参考(GitHub,源码确认)
- **`wxbao122/mhand_to_linkerhand`** —— Virdyn mHand → 灵巧手,含 `vdmocapsdk_dataread.py`(ctypes 绑定 `.so`)。**与本任务几乎一致,首选参考。**
- **`physical-superintelligence-lab/humdex`** —— 自带 `VDMocapSDK_DataRead.dll`/`.so`。
- `zhenqis123/robot-data-collector`。

### Virdyn 落地路线(等拿到 .so / 文档)
1. 找 Virdyn 要 **aarch64 版 `libVDMocapSDK_DataRead.so`** + `MocapData` 结构体头文件(virdyn@outlook.com)。
2. 写一个 `VirdynGlove` 薄封装:ctypes 绑定 `.so` → 握手 → 取 `MocapData` → 抽每手指 MCP/PIP 关节四元数。
3. 复用现有 `quat.quats_to_bend_angles` + `teleop.quats_to_positions`(把厂商给的四元数喂进去),下游 safety + `Revo2Hand` 不变。
4. 标定 → `--dry-run` → 确认 → `--drive`。

### 已完成(无需手套):模拟遥操作回路打通
`examples/glove_sim.py` 发模拟手套 UDP → `examples/teleop_run.py` 实时**驱动真手**已验证
(148 帧,全手指开合波动,六通道 clamp≤1000)。证明从 UDP→解析→四元数→弯曲→位置→安全→驱动 整条回路在真机上工作;只有传感输入是模拟的。

---

## ✅ 原生路线已就绪(用户提供 mHandPro Linux SDK 后)

无需 Windows,直接在 Orin 上原生跑。代码已全部写好并离线验证(70 测全绿)。

### 一次性准备(需 dongle 插在 Orin)
\`\`\`shell
# 1) 编 + 载 dongle 驱动(Exar XR21V → /dev/ttyXRUSB0)
sudo bash scripts/build_xr_usb_serial.sh load
ls -l /dev/ttyXRUSB0           # 应出现
# 2) 串口权限(若需要)
sudo chown nvidia /dev/ttyXRUSB0     # 或装 udev 规则
\`\`\`

### 标定(张手/握拳各采几秒)
\`\`\`shell
source .venv/bin/activate
python examples/glove_teleop.py --calibrate --calib glove_calib.json
# 按提示:张开手 → ENTER 采样;握拳 → ENTER 采样;存 glove_calib.json
\`\`\`

### 干跑(只打印目标位置,手不动)
\`\`\`shell
python examples/glove_teleop.py --calib glove_calib.json
\`\`\`

### Legacy 原生实时遥操作(会动手!仅调试旧路径)
\`\`\`shell
python examples/glove_teleop.py --calib glove_calib.json --drive --legacy-drive --move-ms 100
\`\`\`

数据流:`VirdynGlove`(.so 回调 `GloveMocapData`)→ `glove_frame_to_revo2_positions`
（右手 20 节四元数 → 每指弯曲角 → 旧标定输入序 → 正式六槽输出序与统一
SDK 命令量程 0..1000 → safety clamp）→ `Revo2Hand.move`。
`glove_calib.json` 含真实标定,已 gitignore(不入库)。


## 录制 / 回放（会话记录与重放）

核心层 `src/revo2_control/recording.py` 已就绪（纯数据+时序，不碰硬件，已 TDD：`tests/test_recording.py` 7 测全绿）：

- `RecordedFrame(t, frame_index, quaternions[20], sensor_states[20], positions[6])` — 每帧存时间戳、手套 20 四元数、传感状态、**实际发给手的 6 个 clamp 后位置**。`.from_glove(t, GloveFrame, positions)` 从一帧构造。
- `SessionRecorder(path, meta)` — 流式 JSONL（首行 `{"_meta":...}`，其后每帧一行，逐帧 flush，崩溃也留可回放前缀）。
- `load_recording(path)` / `iter_playback(frames, speed=1.0)` — 读回 + 按记录时间戳重放（`speed>1` 加速）。

**待接线**（动真手须先与用户确认）：
- `glove_teleop.py` 加 `--record <file.jsonl>`：dry-run 或 `--drive` 时都把每帧录下来。
- `examples/teleop_playback.py`：默认安全回放（打印/可视化，不碰真手）；`--drive` 才把录制的 6 位置序列经 `Revo2Hand.move` 重放到真手；`--speed` 倍速。

```shell
# 录制(随遥操作一起，待接线)
python examples/glove_teleop.py --calib glove_calib.json --record session.jsonl          # dry-run 录
python examples/glove_teleop.py --calib glove_calib.json --drive --legacy-drive --record session.jsonl  # legacy 驱动+录

# 回放(待接线)
python examples/teleop_playback.py --file session.jsonl                # 安全回放(不动手)
python examples/teleop_playback.py --file session.jsonl --drive        # 重放到真手(需确认)
python examples/teleop_playback.py --file session.jsonl --speed 2.0    # 2倍速
```
