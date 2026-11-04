# 续作 / Resume Runbook

> 当前两个目标的唯一阻塞都是**物理 USB 动作**(只有线下的人能做)。软件侧全部就绪。

## 现状
- 仓库:Orin `~/workspace/revo2`,单一干净 `main`,78/78 测试,BrainCo SDK submodule 锁 `771f211`。
- 线 A(Revo2 控制):代码完成 + 曾实机验证(连接/读状态/安全运动/move_one)。
- 线 B(Virdyn 手套遥操作):软件全栈完成 —— vendor SDK(`third_party/mhandpro_linux_sdk`,`.so` 已 dlopen 验证)、
  `src/revo2_control/virdyn.py`(ctypes,结构与头逐字节对齐)、`examples/glove_teleop.py`、XR 驱动已预装。
- **真实手套遥操作尚未跑**。

## 阻塞(物理,需线下操作)
1. **手的 CH340 适配器掉了**(`lsusb` 无 `1a86:7523`,dmesg `USB disconnect`)→ 重新插回 Orin USB 口。
2. **手套 2.4G dongle 从未插入 Orin** → 插入并给手套上电。

## 一旦插上(自动恢复已就绪)
- 手 CH340 插回:ch341 已加载 + udev 规则在 + brltty 已屏蔽 → `/dev/ttyUSB0`(`/dev/revo2hand`)自动出现。
- 手套 dongle 插入:XR 驱动已装入 modules + 开机自载 + udev 规则 → `/dev/ttyXRUSB0`(`/dev/virdynglove`)自动出现。

## 续作命令序列
\`\`\`shell
source .venv/bin/activate
# 线 A 验证(只读,不动手)
python examples/read_state.py
# 线 B 实跑(当前 thumb/canonical 路径)
sudo bash scripts/install_xr_usb_persist.sh        # 若节点没自动出现
python examples/glove_viz.py                       # GUI 可视化,默认不动手
python examples/glove_viz.py --drive --yes         # 会动真手,走当前 Revo2 映射
# legacy: examples/glove_teleop.py --drive 现在会拒绝;
#         必须显式加 --legacy-drive 才会走旧 native 映射
\`\`\`

## 规矩
任何让手运动的命令先与用户确认;teleop/demo 默认 dry-run,每帧过 safety clamp(六通道均为 0..1000)。
详见 docs/TELEOP.md、docs/GLOVE_RESEARCH.md。
