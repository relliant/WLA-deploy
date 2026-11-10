# MD-WLA · G1 / Thor / Revo2

在 G1 上运行身体与手部执行链，在 Thor 上运行 WLA 或 GR00T 推理及动作发送。
**两端克隆同一份仓库、检出同一版本，按角色安装环境；设备上直接阅读相同源码。**
Python 依赖用 uv 管理，系统 SDK、native 控制器和模型资产另外准备。

## QUICKSTART

**先完成 INSTALL。** 以下是现场运行步骤，不是安装验证：会连接设备，显式 permit 可授权动作。
首次使用必须完成目标平台检查、支撑与急停准备；不要将工作站测试当作实机验收。
日常操作统一为：**进入仓库 → `source` 激活对应环境 → `python` 执行入口脚本**。
下面每个终端独立操作，路径和 IP 换成本站实际值。脚本会定位当前仓库源码，默认也从仓库读取资产与 site 配置；
只有资产另放时才需设置 `export MD_WLA_ROOT='/绝对路径/运行目录'`。不需要每天填写一组 Python 路径变量。

### 1. Thor：选择模型（WLA / GR00T 二选一）

**WLA · Thor 终端 1**：激活已安装 GPU 模型依赖的环境，启动前台模型服务。
模型环境路径按本站安装结果填写；bundle 必须已经获取并验证。

```bash
cd ~/md_wla_brainco
source .venv-md_wla-thor/bin/activate
python entrypoints/thor/launch_thor_model_service.py \
  --root "${MD_WLA_ROOT:-$PWD}" --bundle releases/my-model/bundle \
  --python "$(command -v python)"
```

这里的 `--python` 自动取当前激活环境，不需要记住解释器绝对路径。

另开终端完成 [模型状态与录制输入检查](docs/operations.md#只读检查与录制输入检查)。
模型服务本身不授权机器人动作；服务与发送器必须选择同一个 bundle。
若发布回执要求 `MD_WLA_ALLOW_*`，使用该 bundle 回执的完整启动环境；许可绑定资产身份，不能省略或借用其他 bundle 的值。

**GR00T**：先按 [安装说明](docs/install.md) 准备匹配 checkpoint 的独立官方 policy server，
确认服务监听 `127.0.0.1:5550`。GR00T 客户端环境不等于 GPU policy server，不能省略后者。

### 2. G1：检查并启动前台会话

相机和常驻手部执行器须已按安装说明配置、人工启动且就绪。默认启用手部链路并复用执行器，不创建/重启执行器；
纯身体运行时，G1 加 `--hand-mode disabled`，Thor 发送器加 `--no-permit-hand-actuation`。

**G1 终端**：先在手部环境检查健康，再切换到系统环境启动会话。

```bash
cd ~/md_wla_brainco
source .venv-md-wla-g1-hand/bin/activate
python entrypoints/g1/md_wla_hand_health.py --timeout-s 30

# 确认 healthy: true 后再继续；两个环境的 SDK / Python 版本不同
deactivate
source .venv-md-wla-g1-system/bin/activate
python entrypoints/g1/md_wla_robot_session.py \
  --thor-address '<Thor数据面IPv4>'
```

健康检查失败不要继续。保持交互终端打开，**按 `]` 才开始进入默认站姿**；按键前不是站立保持。
确认站稳、双手周围安全后再启动发送器。

### 3. Thor：启动发送器

**Thor 终端 2**：以下两个命令**只执行所选模型对应的一个**，不要在模型服务终端切换环境。
`--permit-body-actuation` 开启实时动作模式，**默认也允许双手动作，不等待 G1 的 `[`**；以下命令默认持续运行。
只发身体动作时加 `--no-permit-hand-actuation`；不传 `--permit-body-actuation` 仍是无动作观测模式。

WLA（bundle 与终端 1 相同）：

```bash
cd ~/md_wla_brainco
source .venv-md-wla-thor-bridge/bin/activate
python entrypoints/thor/md_wla_thor_start.py \
  --bundle releases/my-model/bundle --instruction '<任务指令>' \
  --thor-address '<Thor数据面IPv4>' --robot-address '<G1数据面IPv4>' \
  --accept-host-observed-diagnostic \
  --permit-body-actuation --viewer
```

GR00T：

```bash
cd ~/md_wla_brainco
source .venv-md-wla-gr00t-client/bin/activate
python entrypoints/thor/md_wla_thor_start.py \
  --instruction '<任务指令>' \
  --gr00t-policy-host 127.0.0.1 \
  --thor-address '<Thor数据面IPv4>' --robot-address '<G1数据面IPv4>' \
  --accept-host-observed-diagnostic \
  --permit-body-actuation --viewer
```

WLA 出现 `BODY_STREAM_PUBLISHING` 后在 **G1 按 `[`** 交权，并确认 `source=thor_token`。
GR00T 官方循环默认暂停发布；确认现场安全后，在 **Thor 输入 `p` 回车**恢复发布，再在 G1 按 `[` 交权。不要等待 WLA 专属的 `BODY_STREAM_PUBLISHING` 提示。
发布日志不是执行证明。viewer 默认使用 Thor 的 19077 端口，启动后打印 `VIEWER_READ_ONLY`，见 [监控说明](docs/md_wla_web_viewer.md)。

更新后的 GR00T 客户端复用同一 viewer：相机、身体实测/decoded target/DDS commanded，以及双手实测/模型选中行/sender 下发值。
身体后两路需要 G1 提供有效的 `body_targets` 遥测；没有数据时显示不可用，不以 motion token 冒充关节角。
WLA canonical body 和 WLA 推理计时面板在 GR00T 下不可用。
**旧版已发布客户端不会因 checkout 更新自动获得此功能**；需要安装包含此改动的客户端，并同步 viewer 页面和生成资产（它们不包含在客户端 wheel 中）。
viewer 只读，不改变动作使能、暂停或交权流程，也不是执行器到位确认。

### 示例：一次 WLA 双端启动

假设两端仓库均位于 `~/md_wla_brainco`，资产/site 也在仓库内；Thor 地址为 `192.168.123.222`，
G1 为 `192.168.123.164`，模型环境已安装到 `.venv-md_wla-thor`，已验证的模型放在 `releases/my-model/bundle`。
**这些是示例配置，不代表仓库自带该环境或模型。** 相机、常驻手部服务和安装验收须已完成。

<details>
<summary>展开：三个终端的完整命令</summary>

**① Thor 模型终端**（启动后保持打开，并完成前述模型就绪检查）：

```bash
cd ~/md_wla_brainco
source .venv-md_wla-thor/bin/activate
python entrypoints/thor/launch_thor_model_service.py \
  --root "$PWD" --bundle "$PWD/releases/my-model/bundle" --python "$(command -v python)"
```

**② G1 交互终端**（健康检查失败即停；进入会话后按 `]`，确认站稳）：

```bash
cd ~/md_wla_brainco
source .venv-md-wla-g1-hand/bin/activate
python entrypoints/g1/md_wla_hand_health.py --timeout-s 30
# 仅在 healthy: true 后执行以下命令
deactivate
source .venv-md-wla-g1-system/bin/activate
python entrypoints/g1/md_wla_robot_session.py \
  --thor-address 192.168.123.222
```

**③ Thor 发送终端**（确认站稳且双手可安全动作后执行）：

```bash
cd ~/md_wla_brainco
source .venv-md-wla-thor-bridge/bin/activate
python entrypoints/thor/md_wla_thor_start.py \
  --bundle "$PWD/releases/my-model/bundle" \
  --instruction 'Pick up the white block and place it on the blue plate.' \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164 \
  --accept-host-observed-diagnostic \
  --permit-body-actuation --viewer
```

看到 `BODY_STREAM_PUBLISHING` 后回到 **G1 终端按 `[`**。双手可能在按键前动作；暂停/停止见下文。

</details>

### 暂停和停止

- G1 `p/P`：暂停身体 token、捕获实测手臂姿态；腿/腰继续本地策略；**不暂停双手**。
- G1 `[`：等待按键后的新 token 才恢复。交权后保持消费最后 token，不因年龄超时自动切源；不是固定关节保持。
- Thor `STOP`：停发身体、尽力发送手部 stop；**不会发身体停止指令**。身体仍需 G1 `o/O` 或现场急停。
- G1 `Ctrl+C`：结束本次会话与 policy source；常驻手部执行器继续运行。重启会话后应重新启动 Thor 发送器。
- 手部租约过期仅保证发起取消，不保证物理停止或位置保持。身体按键、断流、模型退出都不是双手已停止的证明。

便利 shell 同样会自动加入两个动作 permit。完整安全边界、服务维护、无动作检查和可选 RTC 见 [操作说明](docs/operations.md)。

## INSTALL

### 1. 获取同一版本源码与 uv

在工作站和两端设备分别克隆仓库，并检出同一个固定 tag/commit。
下面统一把仓库放在 `~/md_wla_brainco`；如已克隆到其他位置，只调整各段开头的 `cd`。
不复制工作站 venv、缓存或整台机器目录，也不要求手工阅读 manifest。

```bash
git clone https://github.com/relliant/mondo-wla-deploy.git ~/md_wla_brainco || exit 1
cd ~/md_wla_brainco || exit 1
git rev-parse HEAD
git status --short
```

上述命令只获取源码、显示版本，不会自动固定两端版本。GR00T 客户端段落提供确切 tag/commit 校验；
其他角色必须先按本站批准的版本统一两端 checkout，不能把默认分支最新提交视为已验证部署版本。

按 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv。
每个角色使用独立 venv；不要向系统 Python 运行 pip，不把不同 CUDA/SDK 栈强塞进一个环境。

### 2. 开发机最小安装（可选，不是 G1 / GPU 运行环境）

以下命令均在**新环境**执行，不覆盖已有 venv。每块先进入仓库再激活环境，`uv pip` 安装到当前激活的 venv。
进入仓库后，下面的安装输入都使用**相对仓库根目录的路径**。`deploy/environments/` 中的清单随仓库提供；
外部 wheel 和 bundle 则需另行获取并放入下表位置，**不能仅创建目录代替获取文件**。
`runtime-deps/` 和 `releases/` 均不纳入 Git。

| 安装部分 | 干净 checkout 的实际交付状态 |
| --- | --- |
| 开发机最小环境 | 清单与本仓库包齐全，可按下方安装 |
| G1 系统/相机 | 公共依赖清单齐全；匹配镜像的 SDK 绑定和相机 publisher 另需准备 |
| G1 Revo2 手部 | 已交付 [源码 bundle](deploy/components/revo2-source.bundle)；下方给出检出步骤，需按源码内流程构建 wheel 和获取锁定依赖 |
| WLA bridge / GPU 模型 | 公共 bridge 清单、历史模型快照齐全；专用 client/model wheel 的可复现交付仍缺失 |
| GR00T 客户端 | 已有固定私有 Release；有仓库权限的用户可按下方下载、验证、安装 |
| GR00T GPU 服务端 | 上游可获取；本项目尚未提供服务端批准版本及完整模型资产的获取步骤 |

因此，这份仓库**尚不能仅靠 clone 完成所有角色的全新部署**。下文分别标明可安装部分、前置条件和阻塞项。
QUICKSTART 中的 `releases/my-model/bundle/` 是已部署模型的示例路径，不是 Git 自带或会自动下载的模型。
源码检出、导入和 `--help` 检查也不等于模型推理或硬件验收。

```bash
cd ~/md_wla_brainco || exit 1
test ! -e .venv-md-wla-dev && test ! -L .venv-md-wla-dev || exit 1
uv venv --python 3.12 .venv-md-wla-dev || exit 1
source .venv-md-wla-dev/bin/activate || exit 1
uv pip install -r deploy/environments/dev-test.txt -e . || exit 1
uv pip check || exit 1
deactivate
```

### 3. 在 G1 上安装（系统环境 + 手部环境，两者都要）

**① 系统/相机环境：以下仅安装公共 Python 依赖和本仓库代码，不是空白 G1 镜像的完整安装。**

前提是设备镜像已有 Python 3.8 及匹配的 Unitree / RealSense 绑定；仓库清单不提供这些绑定。
先检查它们，再创建环境，缺少时停止：

```bash
cd ~/md_wla_brainco || exit 1
/usr/bin/python3 -c 'import sys; assert sys.version_info[:2] == (3, 8); import unitree_sdk2py, pyrealsense2' || exit 1
test ! -e .venv-md-wla-g1-system && test ! -L .venv-md-wla-g1-system || exit 1
uv venv --python /usr/bin/python3 --system-site-packages .venv-md-wla-g1-system || exit 1
source .venv-md-wla-g1-system/bin/activate || exit 1
uv pip install -r deploy/environments/g1-system.txt -e . || exit 1
uv pip check || exit 1
python -c 'import unitree_sdk2py, pyrealsense2, md_wla_robot' || exit 1
deactivate
```

缺少系统绑定时先按 [G1 平台前提](docs/install.md#system-unitree-and-camera-cpython-38) 安装对应 SDK，不能换用任意 PyPI wheel。
**相机 publisher 也是独立组件**：仅能 import RealSense 不代表 5555 相机服务已安装。

**② 手部环境：先从仓库自带的 Revo2 bundle 获取固定源码，再按其发布流程构建和安装。**

不需要寻找不存在的 `runtime-deps/wheels/revo2/*.whl`。先在构建机执行以下源码准备命令
（不会安装 SDK、启动服务或连接串口）：

```bash
cd ~/md_wla_brainco || exit 1
printf '%s\n' '69ec34286f496c29d3e8ec04063ae31c44b55447b722a2fc057ca944a331e95e  deploy/components/revo2-source.bundle' | sha256sum -c - || exit 1
git bundle verify deploy/components/revo2-source.bundle || exit 1
test ! -e runtime-deps/sources/revo2_control && test ! -L runtime-deps/sources/revo2_control || { echo '源码目标已存在，停止'; exit 1; }
mkdir -p runtime-deps/sources || exit 1
git clone deploy/components/revo2-source.bundle runtime-deps/sources/revo2_control || exit 1
cd runtime-deps/sources/revo2_control || exit 1
test "$(git rev-parse HEAD)" = 895d45a7f8945dc398b280cdee9ce4040f3bd8ff || exit 1
```

接着阅读检出源码中的 `docs/RELEASE_WHEEL.md`，依次完成：
1. 准备其要求的 `build`、`setuptools`、`wheel`、venv 和 pip；用 `scripts/release_wheel.py` 从干净源码构建并验证不可变 wheel。
2. 用 `scripts/g1_physical_wheelhouse.py` 获取并校验带 SHA-256 的 CPython 3.10/aarch64 依赖集，包含 BrainCo SDK；获取和使用须满足授权条件。
3. 在 G1 的新 Python 3.10 环境中按该文档离线安装，并执行 physical-agent `--version-json` 来源/平台检查。

**以上检出命令只是安装材料的准备，不是手部安装完成。** 通用 `g1-hand.txt` 不能代替源码内的
`requirements-g1-physical-cp310-aarch64.lock`；普通 editable 安装也不能代替正式 physical-agent wheel。
该流程要求 aarch64、CPython 3.10、glibc ≥ 2.31，不能用 x86 构建机上的导入成功代替 G1 验收。
完成后仍需安装本仓库的 robot 代码、准备 native/ONNX、相机 publisher 和手部服务配置，见 [G1 安装说明](docs/install.md#4-g1-roles)。

### 4. 在 GPU 机器上安装（WLA / GR00T 二选一）

GPU 机器可以是 Jetson Thor，也可以是兼容的 x86 NVIDIA GPU 主机。**发送端 CPU 环境与模型 GPU 环境分开安装**；
不能将 x86 CUDA wheel 装到 ARM Thor 上。以下选定一种模型后，完成其客户端和模型端两部分。

#### A. WLA：桥接发送端 + GPU 模型

**① 桥接发送端：全新安装仍受 client wheel 交付阻塞。**

[`deploy/environments/thor-bridge.txt`](deploy/environments/thor-bridge.txt) 只包含公共依赖，
不包含运行时需要的精简 `md_wla` client。仓库尚未提供这个 wheel 的固定下载地址、哈希或已批准的构建流程，
所以不能直接执行 `uv pip install runtime-deps/wheels/wla-client/*.whl`。
仅安装公共清单和 `-e .` 也不构成可运行的 WLA bridge；完整训练仓库的 wheel 不能直接当精简 client 使用。
先补齐授权 client 的可验证交付，具体缺项见 [WLA 安装说明](docs/install.md#5-thor-wla-environments)。

**② GPU 模型环境：依赖清单已在仓库内，但全新环境安装所需的模型 wheel 尚未完整交付。**

| 仓库已有清单 | 用途 |
| --- | --- |
| [`thor-bridge.txt`](deploy/environments/thor-bridge.txt) | 上述 CPU 桥接发送端的公共依赖，不包含 GPU 模型运行时 |
| [`thor-runtime.txt`](deploy/environments/thor-runtime.txt) | 历史 WLA 模型环境的 74 包版本快照，包括 Torch 2.11、CUDA 13、`md-wla==0.1.1` |

模型环境应以 `deploy/environments/thor-runtime.txt` 为版本核对依据，不需要自行寻找或创建另一份
`runtime-deps/gpu/requirements.txt`。但**不能把这个历史快照直接当作已验证的联网安装锁文件**：

- 文件头记录了额外的 `wheels-r1` / `wheels-cu13` 载荷，其中包含 `md_wla`、`md_wla_deploy`、
  `causal_conv1d`、FLA 和 Triton 等 wheel；这些载荷并未随 Git 仓库交付，版本号不能代替下载来源与校验值。
- 文件头明确记录：`md-wla` 元数据要求 Torch 2.8，但历史环境使用 Torch 2.11，并曾通过 `--no-deps`
  绕过声明冲突。这不是普通依赖解析可直接复现的安装流程；不能将这种绕过作为新环境的默认安装命令。
- 使用前还必须核实 wheel 的 Python / aarch64 或 x86_64 / CUDA 兼容性。仅凭文件名中的 `thor` 不能判断平台适配。

**新部署目前的阻塞项**是匹配目标平台的授权模型 wheel、依赖冲突处理及可验证的获取方式，而不是缺少一个 txt。
在这些安装输入补齐前，不要只创建空 `.venv-md_wla-thor` 就执行 QUICKSTART，也不要将 GR00T 客户端环境当作 WLA 模型环境。
本仓库的 `-e .` 不安装 Torch 或 `md_wla` 模型依赖。

对于**已经安装好模型依赖**的 `.venv-md_wla-thor`，先执行以下无模型启动的检查；这不是新环境安装命令：

```bash
cd ~/md_wla_brainco
test -x .venv-md_wla-thor/bin/python || { echo 'WLA 模型环境未安装'; exit 1; }
source .venv-md_wla-thor/bin/activate
python -c 'import torch, numpy, transformers, md_wla; print("torch:", torch.__version__, "CUDA build:", torch.version.cuda); print("md_wla:", md_wla.__file__)' || exit 1
uv pip check || exit 1
python entrypoints/thor/launch_thor_model_service.py --help
deactivate
```

导入失败或依赖检查失败时，先修复环境；不要跳过失败继续启动。`uv pip check` 在空环境也可能通过，
`--help` 不会验证模型加载，因此两者不能单独作为模型环境安装成功的证据。以上检查也不代表 CUDA 推理或权重加载已通过。
详见 [WLA 环境与阻塞项](docs/install.md#5-thor-wla-environments)。

#### B. GR00T：精简客户端 + 官方 GPU policy server

<details>
<summary>展开 GR00T 安装命令（选择 GR00T 时执行）</summary>

**① 客户端**：使用正式私有 Release
[`gr00t-client-v1.0.0-834472eaa071`](https://github.com/relliant/mondo-wla-deploy/releases/tag/gr00t-client-v1.0.0-834472eaa071)，
其源码为 `ca958ceef0a0e222252a649b7c9eaa609f08d645`。先安装
[GitHub CLI](https://cli.github.com/) 并以有权访问私有仓库的账号认证；也可在已授权工作站下载并校验归档与校验文件，同时传入包含该 tag 的已验证源码 bundle；不要把凭据复制到 Thor。
归档内含五个 wheel、`requirements.txt` 和 v2 `wheel-receipt.json`。

```bash
cd ~/md_wla_brainco
test -z "$(git status --porcelain)" || { echo '仓库有未提交更改，停止'; exit 1; }
git rev-parse --verify refs/tags/gr00t-client-v1.0.0-834472eaa071 >/dev/null 2>&1 || \
  git fetch origin tag gr00t-client-v1.0.0-834472eaa071
git checkout --detach gr00t-client-v1.0.0-834472eaa071
test "$(git rev-parse HEAD)" = ca958ceef0a0e222252a649b7c9eaa609f08d645 || { echo '源码 commit 不匹配，停止'; exit 1; }

test ! -e runtime-deps/wheels/gr00t-client && test ! -L runtime-deps/wheels/gr00t-client || { echo '交付目录已存在，停止以避免覆盖'; exit 1; }
mkdir -p runtime-deps/wheels
ARCHIVE=runtime-deps/wheels/gr00t-client-1.0.0-834472eaa071.tar.gz
CHECKSUM="$ARCHIVE.sha256"
test ! -L "$ARCHIVE" && test ! -L "$CHECKSUM" || { echo '归档路径不能是符号链接'; exit 1; }
if test -e "$ARCHIVE" && test -e "$CHECKSUM"; then
  echo '使用已从授权工作站传入的归档和校验文件'
elif test -e "$ARCHIVE" || test -e "$CHECKSUM"; then
  echo '归档或校验文件不完整，停止以避免覆盖'; exit 1
else
  gh auth status --hostname github.com
  gh release download gr00t-client-v1.0.0-834472eaa071 \
    --repo relliant/mondo-wla-deploy \
    --pattern 'gr00t-client-1.0.0-834472eaa071.tar.gz' \
    --pattern 'gr00t-client-1.0.0-834472eaa071.tar.gz.sha256' \
    --dir runtime-deps/wheels
fi
(cd runtime-deps/wheels && sha256sum -c gr00t-client-1.0.0-834472eaa071.tar.gz.sha256) || exit 1
tar -xzf runtime-deps/wheels/gr00t-client-1.0.0-834472eaa071.tar.gz -C runtime-deps/wheels || exit 1

uv python install 3.12 || exit 1
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/gr00t_client_environment.py \
  --output runtime-deps/wheels/gr00t-client --verify-only || exit 1

test ! -e .venv-md-wla-gr00t-client || { echo '环境已存在，停止以避免覆盖'; exit 1; }
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/gr00t_client_environment.py \
  --output runtime-deps/wheels/gr00t-client --install-only \
  --venv .venv-md-wla-gr00t-client --python "$(uv python find 3.12)" || exit 1
source .venv-md-wla-gr00t-client/bin/activate || exit 1
uv pip check || exit 1
python -I -c 'from gr00t.policy.server_client import PolicyClient; from gear_sonic.scripts.run_vla_inference import run_inference_loop; import md_wla_thor, revo2_control' || exit 1
deactivate
```

安装器先校验绑定的依赖清单、五个 wheel 和匹配 tag 的运行代码身份，再创建新环境；普通用户不需要四份外部源码。
**不要再向这个环境安装本仓库包**，以免重叠命名空间。`uv run --no-project` 只用于运行仓库安装器。
旧 v1 receipt 只有显式提供经审核的 `--requirements` 才允许兼容安装；应优先使用上述 v2 正式发布包。
维护者构建和发布检查见 [GR00T 客户端发布说明](docs/gr00t_client_release.md)。

**② policy server：与上述客户端分开部署，本项目的全新服务端安装输入尚未齐备。**

完整服务端源码来自 [NVIDIA Isaac-GR00T](https://github.com/NVIDIA/Isaac-GR00T)，
不是客户端 Release 的内容；`runtime-deps/sources/Isaac-GR00T` 也不会由 clone 本仓库自动生成。
目前尚未给出与项目模型匹配、已批准的服务端 commit 及模型资产获取步骤，因此这里不再提供直接 `cd` 到不存在目录的安装命令。

部署前需固定上游源码版本，并按该版本官方说明选择 **x86 NVIDIA GPU** 或 **Jetson Thor / ARM64** 安装流程；
Thor 还需匹配 JetPack，不能复用 x86 lock。平台脚本可能修改系统依赖，不能在未审核版本时直接执行。
项目 G1/Revo2 checkpoint、processor、normalization 和 embodiment 身份仍需授权获取、核对版本与哈希；公开基础权重不能替代。
客户端安装通过不代表服务端或模型已部署。平台前提和启动形态见 [GR00T 安装说明](docs/install.md#7-gr00t-model-server)。

</details>

### 5. 配置本站、准备资产、分层验证

按安装说明准备 native/ONNX、模型和设备 site 配置，填入本机网卡、地址、相机及串口身份。
`MD_WLA_ROOT` 可与代码 checkout 分离；缺少运行资产不是再装一次 Python 依赖就能解决。
先检查模块来源和入口帮助，再做目标设备 ABI、录制输入检查，最后才进行现场验收。
G1 session 的 `--dry-run` 会读相机，不可当成纯离线安装检查。

本轮安装不会自动连接其他主机、启动控制器、enable 服务或下载大模型。
历史 freeze 仅是参考，不是新机器可复现的安装规格；x86 安装成功不代表 ARM/GPU 环境通过。

## 源码与文档

- [src](src)：robot / thor / common / deploy kit 的唯一实现。
- [entrypoints](entrypoints)：两端薄入口；[web/viewer](web/viewer)：只读前端。
- [deploy](deploy)：角色环境、服务模板、可选兼容交付 manifest；不是另一套源码。
- [tests](tests)：离线回归；[部署链路](docs/md_wla_deployment_chain.md)：版本与分层验收。
- [native v4](docs/md_wla_native_v4_controller.md) · [手部控制](docs/md_wla_revo2_hand_control.md) · [模型切换](docs/model_relay_to_thor.md)。
