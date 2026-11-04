# Revo2 灵巧手 + BrainCo 数据手套 — 调试任务交接文档

> 本文件是任务交接物，纳入仓库管理。接手的 Claude 请先完整读一遍再动手。

## 0. 角色 & 场景
- 你接手在一台 **NVIDIA Jetson AGX Orin** 上从 0 调试 **BrainCo Revo2 灵巧手**，并复现 **BrainCo 数据手套驱动灵巧手** 的效果。
- 手物理接在 Orin 上，**所有编译/通信/动作都在 Orin 本地执行**。
- ⚠️ 用户对**代码管理要求很高**——见第 5 节，必须严格遵守。
- 动手原则：**每一步先说要做什么再做**；任何会让手**发力/运动**的命令，**先跟用户确认**。

## 1. 任务目标（两条线）
- **线 A（主）**：跑通 Revo2 控制——连上、读状态、发动作。接口走 **RS-485/串口**。
- **线 B**：用 BrainCo 数据手套复现"手套驱动灵巧手"的遥操作效果。**手套型号/SDK/连接方式目前未知，需先调研**（见第 4 节末）。

## 2. 已确认的环境（Orin，实测）
- 设备 NVIDIA Jetson AGX Orin Developer Kit；hostname `orin-agx`；用户 `nvidia`；**免密 sudo 可用**。
- aarch64，JetPack **R36.5 = Ubuntu 22.04**，内核 **5.15.185-tegra**。
- 已装：python3 **3.10.12**、git、gcc/g++ 11.4、make、docker。
- 未装：**cmake**（编 C++ SDK 要补）、conda、ros2。
- CAN：can0/can1 存在但 DOWN（走 485 暂不用）。
- 串口：板载 `/dev/ttyTHS1`、`/dev/ttyTHS2`。
- 已把 `nvidia` 加入 `dialout`/`tty` 组（读写串口用），**需重新登录或 newgrp 生效**。

## 3. ⚠️ 当前最大阻塞：CH340 驱动缺失
- 用户插了 CH340 USB-转-485 适配器（`1a86:7523`），Revo2 经它走 485。
- 但当前内核**没有 ch341 驱动**（`CONFIG_USB_SERIAL_CH341` 未编，无 `ch341.ko`），`CONFIG_USB_SERIAL_GENERIC` 也未开 → **`/dev/ttyUSB0` 出不来，手现在通信不了**。
- 内核**自带** `ftdi_sio.ko`、`cp210x.ko`（FTDI/CP210x 芯片插上即用，免驱动）。
- 编译环境齐全：kernel-headers + `/lib/modules/$(uname -r)/build` 软链 + make 都在 → **可离线编 `ch341.ko`**。
- **决策待用户拍板**（已列给用户，尚未执行）：
  1. 编 `ch341.ko`（继续用现有 CH340）—— 推荐，线已接好；注意 .ko 只对 `5.15.185-tegra` 内核有效。
  2. 换 FTDI/CP210x 适配器 —— 零编译但要换线。
- **动手前先跟用户确认走哪条**，别擅自编译/改内核相关。

## 4. SDK 现状
- 官方仓库 `github.com/BrainCoTech/brainco-hand-sdk`，已 clone 到 `~/workspace/revo2/brainco-hand-sdk`（**浅克隆 --depth 1**，转 submodule 时记得取消浅克隆/记录 commit SHA）。
- Python + C/C++，从源码编译，无预编译 release；支持 Ubuntu 22.04 aarch64。
- `python/` 下：`revo2`（**485 用这个**）、`revo2_can`、`revo2_canfd`、`revo2_ethercat`、`revo1*`、`demo`、`gui`、`edu`、`common_*.py`、`requirements.txt`、`install_whl.sh`。
- Python 装法：`cd python && pip3 install -r requirements.txt`。
- C++ 装法：`./download-lib.sh` 下依赖，再用 cmake 编。
- 下载/固件/手册页：https://www.brainco-hz.com/docs/revolimb-hand/revo2/download.html
- **数据手套（线 B）**：该仓库是否含手套 SDK 未确认。先在此 repo 与 BrainCo 文档站搜；手套很可能是另一套 SDK/连接（蓝牙/dongle/串口）。**先调研清楚型号与连接方式再动手**。

## 5. 代码管理要求（用户高标准，必须遵守）
- `~/workspace/revo2` 作为**我们自己的 git 仓库根**，先 `git init`（目前还不是 repo）。
- **BrainCo SDK 作为 git submodule** 放 `third_party/brainco-hand-sdk`，**锁定 commit**。**不直接改 SDK 源码**；若需改，用 `patches/` 或 fork，保持上游可更新。
- 我们自己的代码与 vendored SDK **物理分离**（如 `src/revo2_control/`）。
- `.gitignore`：`__pycache__/`、`*.ko`、`download-lib.sh` 拉下来的库、build 产物、日志、venv。
- 提交规范：**小步、语义化提交信息**；首个 commit 是脚手架。不要一坨大提交。
- **不直接提交到 main**：开 feature 分支，合并前自查。
- 依赖锁定：Python 依赖记版本；记录环境基线（JetPack R36.5 / 内核 5.15.185-tegra / py3.10.12 / SDK commit SHA）。
- README 写清：环境前提、安装步骤、运行方法、已知坑（CH340 驱动）。
- **不提交**密钥、大二进制、固件 bin。
- 在 SDK 之上写一层**薄封装**（把"连接/发关节角/读状态"抽象成自己的接口），业务逻辑与 SDK 解耦、可单测。

## 6. 建议的仓库结构
\`\`\`
~/workspace/revo2/                 # git repo 根
├── README.md
├── .gitignore
├── docs/HANDOFF.md                # 本文件
├── third_party/brainco-hand-sdk/  # git submodule, 锁 commit
├── src/revo2_control/             # 我们的控制代码(薄封装 + 业务)
├── scripts/                       # 安装/驱动/udev 辅助脚本
└── examples/                      # 我们写的最小可跑示例
\`\`\`

## 7. 下一步（按序）
1. 跟用户确认 CH340 驱动方案（第 3 节），解决 `/dev/ttyUSB0`。
2. 把 `~/workspace/revo2` 初始化为 git 仓库，按第 5/6 节落地结构；SDK 转 submodule 并锁 commit。
3. `sudo apt install cmake`（为 C++ 备）；`pip3 install -r .../python/requirements.txt`。
4. 重新登录 / `newgrp dialout` 让组生效；确认能读 `/dev/ttyUSB0`。
5. 跑通 Python `revo2` 最小例程：连上手 → 读状态 →（确认后）做一个安全小动作。
6.（可选）装 udev 规则把手固定成 `/dev/revo2hand`，提升稳定性。
7. 线 B：调研 BrainCo 数据手套（型号/SDK/连接）→ 设计 手套→灵巧手 映射 → 复现遥操作。

## 8. 已经做过的事（别重复）
- SDK 已 clone 到 `~/workspace/revo2/brainco-hand-sdk`（浅克隆）。
- nvidia 已加入 dialout/tty 组（待重登生效）。
- Orin 已改名 `orin-agx`（/etc/hosts 已同步）。
- 试过 `modprobe ch341`（模块不存在）/ `usbserial` generic（generic 未开），均未产出 ttyUSB —— 确认必须编译或换适配器。

## 9. 连接方式（若你不在 Orin 本地，而是从用户主机操作）
- `ssh orin-vpn`（VPN 10.8.8.181）或 `ssh orin`（局域网 192.168.102.206），均免密（nvidia / id_ed25519）。
