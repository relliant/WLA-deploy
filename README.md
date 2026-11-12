# MD-WLA · G1 / Thor / Revo2

在 G1 上运行身体与手部执行链，在 Thor 上运行 WLA 或 GR00T 推理及动作发送。
**两端克隆同一份仓库、检出同一版本，按角色安装环境；设备上直接阅读相同源码。**
Python 依赖用 uv 管理；当前 G1 复用已部署的系统级手部服务，系统 SDK、native 控制器和模型资产不随 clone 提供。

## 从 NAS 拉取 WLA 模型

在**开发机**执行，使用已配置的 `.venv-md-wla-dev`；将 `<run>`、`<step>` 换成目标 checkpoint。路径必须在 H100 上可访问。
以下使用本站 Thor 项目根及其固定模型环境 `.venv-md_wla-thor`，不是在 Thor 上运行下载命令。

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
CHECKPOINT='/data/nas_ray/home/allen.he/md_wla_revo2_runs/<run>/checkpoints/step-<step>' &&
.venv-md-wla-dev/bin/python -I -B src/md_wla_deploy_kit/relay_model_to_thor.py \
  --checkpoint "$CHECKPOINT" \
  --thor-root /home/nvidia/lsy/mondo-wla-deploy
```

末尾加 `--dry-run` 可只预览、不连接主机。默认不覆盖 H100 训练源码、不覆盖已有 release、不启停模型服务；成功后打印人工启动命令。
链路为 **H100 读取 NAS → 导出 bundle → OSS → Thor**，详见 [模型中转说明](docs/model_relay_to_thor.md)。

## QUICKSTART

**先完成 INSTALL。** 以下是现场运行步骤，不是安装验证：会连接设备，显式 permit 可授权动作。
首次使用必须完成目标平台检查、支撑与急停准备；不要将工作站测试当作实机验收。
日常操作统一为：**进入仓库 → `source` 激活对应环境 → `python` 执行入口脚本**。
下面每个终端独立操作，使用本站当前目录：Thor 为 `/home/nvidia/lsy/mondo-wla-deploy`，G1 为 `/home/unitree/lsy/mondo-wla-deploy`。
脚本默认使用当前仓库的源码、资产与 site 配置。G1 的控制器、SONIC v1.1 模型及参考动作已复制到仓库 `assets/`，现场 `deploy/site.json` 也已迁移（DDS 网卡为 `eth0`，保留设备标识和关节增益）。日常会话无需设置 `MD_WLA_ROOT`，也无需访问旧手部 runtime。
迁移其他设备时必须同时迁移其现场 site 配置，不能只复制资产；不要将本站网卡或串口标识直接用于其他机器人。
命令中的地址是 **Thor/G1 数据面 IPv4**，不要直接替换成 SSH 管理地址。其他部署若将资产/site 放在仓库外，才用 `MD_WLA_ROOT` 显式覆盖。

### 1. Thor：选择模型（WLA / GR00T 二选一）

**WLA · Thor 终端 1**：激活本站现有 GPU 模型环境 `.venv-md_wla-thor`，启动前台模型服务；无需重新安装环境。
将 `releases/my-model/bundle` 替换为实际已交付的模型 bundle，终端 1 和终端 2 必须使用同一个 bundle。
新机若按 INSTALL 创建了其他名称的环境，只替换激活路径；模型 bundle 不包含在模型软件归档中。

```bash
cd /home/nvidia/lsy/mondo-wla-deploy
source .venv-md_wla-thor/bin/activate
python entrypoints/thor/launch_thor_model_service.py \
  --root "$PWD" --bundle "$PWD/releases/my-model/bundle" \
  --python "$(command -v python)"
```

这里的 `--python` 自动取当前激活环境，不需要记住解释器绝对路径。

另开终端完成 [模型状态与录制输入检查](docs/operations.md#只读检查与录制输入检查)。
模型服务本身不授权机器人动作；服务与发送器必须选择同一个 bundle。
若发布回执要求 `MD_WLA_ALLOW_*`，使用该 bundle 回执的完整启动环境；许可绑定资产身份，不能省略或借用其他 bundle 的值。

**GR00T**：先按 [安装说明](docs/install.md) 准备匹配 checkpoint 的独立官方 policy server，
确认服务监听 `127.0.0.1:5550`。GR00T 客户端环境不等于 GPU policy server，不能省略后者。

### 2. G1：启动前台会话

相机 publisher 须已配置、启动且就绪。本站 [手部部署说明](docs/md_wla_revo2_hand_control.md)记录
`revo2-physical-agent.service` 已配置为系统级开机自启服务。正常流程直接复用，不重新构建、创建或重启执行器；实际观测不可用会由运行时等待或拒绝。
纯身体运行时，G1 加 `--hand-mode disabled`，Thor 发送器加 `--no-permit-hand-actuation`。

**G1 终端**：在系统环境中直接启动会话。policy source 使用同一个 Python，通过接口转发命令给常驻手部服务，不加载手部 SDK，也不需要独立手部环境。
先清除旧终端可能遗留的路径覆盖，避免继续读取旧部署目录；不会改变常驻服务的环境或配置。

```bash
cd /home/unitree/lsy/mondo-wla-deploy
unset MD_WLA_ROOT MD_WLA_G1_HAND_PYTHON
source .venv-md-wla-g1-system/bin/activate
python entrypoints/g1/md_wla_robot_session.py \
  --thor-address '<Thor数据面IPv4>'
```

保持交互终端打开，**按 `]` 才开始进入默认站姿**；按键前不是站立保持。可选的只读手部健康诊断见 [操作说明](docs/operations.md#只读检查与录制输入检查)，不是会话启动许可证。
确认站稳、双手周围安全后再启动发送器。

### 3. Thor：启动发送器

**Thor 终端 2**：以下两个命令**只执行所选模型对应的一个**，不要在模型服务终端切换环境。
`--permit-body-actuation` 开启实时动作模式，**默认也允许双手动作，不等待 G1 的 `[`**；以下命令默认持续运行。
只发身体动作时加 `--no-permit-hand-actuation`；不传 `--permit-body-actuation` 仍是无动作观测模式。

WLA（bundle 与终端 1 相同）：

```bash
cd /home/nvidia/lsy/mondo-wla-deploy
source .venv-md-wla-thor-bridge/bin/activate
python entrypoints/thor/md_wla_thor_start.py \
  --bundle releases/my-model/bundle --instruction '<任务指令>' \
  --thor-address '<Thor数据面IPv4>' --robot-address '<G1数据面IPv4>' \
  --accept-host-observed-diagnostic \
  --permit-body-actuation --viewer
```

GR00T：

```bash
cd /home/nvidia/lsy/mondo-wla-deploy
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

下面使用本站当前仓库路径和环境；示例数据面地址为 Thor `192.168.123.222`、G1 `192.168.123.164`，执行前按实际网络替换。
Thor 模型环境为 `.venv-md_wla-thor`，将 `releases/my-model/bundle` 替换为实际已验证的模型；
G1 使用仓库内已同步的控制资产，policy source 使用 `.venv-md-wla-g1-system`，手部执行器继续作为独立服务运行。
**clone 不自带环境、模型或控制资产。** 以下命令用于已完成安装与资产同步的设备；相机、常驻手部服务和安装验收须已完成。

<details>
<summary>展开：三个终端的完整命令</summary>

**① Thor 模型终端**（启动后保持打开，并完成前述模型就绪检查）：

```bash
cd /home/nvidia/lsy/mondo-wla-deploy
source .venv-md_wla-thor/bin/activate
python entrypoints/thor/launch_thor_model_service.py \
  --root "$PWD" --bundle "$PWD/releases/my-model/bundle" --python "$(command -v python)"
```

**② G1 交互终端**（进入会话后按 `]`，确认站稳）：

```bash
cd /home/unitree/lsy/mondo-wla-deploy
unset MD_WLA_ROOT MD_WLA_G1_HAND_PYTHON
source .venv-md-wla-g1-system/bin/activate
python entrypoints/g1/md_wla_robot_session.py \
  --thor-address 192.168.123.222
```

**③ Thor 发送终端**（确认站稳且双手可安全动作后执行）：

```bash
cd /home/nvidia/lsy/mondo-wla-deploy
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

以下按**当前 G1 已有系统 SDK、相机 publisher 和系统级手部服务**说明；不是全新机器人刷机流程。
已有环境不重复创建，不重装或启停手部服务。新机初始化与维护者构建见 [详细安装说明](docs/install.md)。

**仓库不包含 wheel 交付包，clone 不会生成它们。** 各部分的获取方式如下：

| 内容 | 获取方式 / 当前状态 |
| --- | --- |
| 本仓库与普通 Python 依赖 | Git clone；依赖由 uv 从配置的软件源安装 |
| 当前 G1 手部服务、SDK 和运行环境 | 复用设备上的既有部署，无需下载或构建 |
| WLA 桥接端 wheel | **已发布私有预发布包**，按下文下载，无需训练源码或自行构建 |
| WLA 模型端 wheel | **已发布私有预发布包**；用于 Linux aarch64 / CPython 3.12 / NVIDIA Thor / CUDA 13，模型 bundle 另行提供 |
| GR00T 精简客户端 | 已发布私有 Release，按下文下载；发布后已重新下载并逐字节核对归档 |
| GR00T GPU 服务端 | 获取固定版本的官方源码，按 x86 / Thor 分别安装 |
| 模型 checkpoint、native/ONNX、site 配置 | 复用已有资产或由项目维护者提供，不随 Python 安装获得 |

### 1. 获取源码与 uv

两端使用同一个本站选定版本；已有 checkout 不需要再次 clone，切换版本前先保存本地修改。
下面统一使用 `~/md_wla_brainco`，其他位置只需调整 `cd`。

```bash
git clone https://github.com/relliant/mondo-wla-deploy.git ~/md_wla_brainco
cd ~/md_wla_brainco
```

按 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv。
WLA 桥接端和 GR00T 客户端在下文检出各自配套 tag；另一端同步同一版本，不把默认分支自动视为已验证部署版本。
每个角色使用独立环境，不向系统 Python 安装包。以下环境创建命令仅用于新环境，已有同名环境不要重复执行。

### 2. 开发机最小安装（可选）

```bash
cd ~/md_wla_brainco
uv venv --python 3.12 .venv-md-wla-dev
uv pip install --python .venv-md-wla-dev/bin/python -r deploy/environments/dev-test.txt -e .
```

### 3. G1：安装本项目，复用现有手部服务

使用 G1 镜像已有的 Python 3.8、Unitree 和 RealSense 绑定，只创建本项目的系统环境：

```bash
cd ~/md_wla_brainco
uv venv --python /usr/bin/python3 --system-site-packages .venv-md-wla-g1-system
uv pip install --python .venv-md-wla-g1-system/bin/python -r deploy/environments/g1-system.txt -e .
```

**不需要重新构建 Revo2 wheel，也不需要另建手部环境。** 会话默认通过 policy source 连接已有执行器；source 使用启动会话的系统环境，只依赖 `pyzmq` 和 `msgpack`，不借用执行器的 Python/SDK。
常驻执行器保留自己的环境；维护用 `--hand-mode agent` 才需要另外配置手部运行环境。控制器、模型和参考动作需放在仓库对应资产目录，见 QUICKSTART 和下文资产说明。

全新 G1 若没有系统 SDK、相机 publisher 或手部服务，应先完成 [平台准备](docs/install.md#4-g1-roles)。
[Revo2 新机构建](docs/install.md#new-device-revo2-build-maintainers-only)只供维护者使用，不能代替当前服务或当作日常安装步骤。

### 4. GPU 机器：WLA / GR00T 二选一

发送端 CPU 环境与模型 GPU 环境分开；x86 NVIDIA GPU 与 ARM Thor 使用各自平台的 GPU 依赖。

#### A. WLA：桥接端与 Thor GPU 模型端

**① CPU 桥接端：下载私有预发布包**
[`wla-bridge-v1.0.0-1afcd1e4d858`](https://github.com/relliant/mondo-wla-deploy/releases/tag/wla-bridge-v1.0.0-1afcd1e4d858)。
配套源码 commit 为 `7c24c715f7552193a7b25cf39191da0c44273f63`；包内已有两个 wheel、依赖清单、receipt 和许可说明，**不需要训练源码或自行构建**。

先安装 [GitHub CLI](https://cli.github.com/) 并使用有私有仓库权限的账号认证；也可在授权工作站下载后传入归档及配套源码。
以下用于新下载目录和新环境；已有同名归档、解包目录或 venv 时改用新路径，不覆盖旧环境。

```bash
cd ~/md_wla_brainco
git fetch origin tag wla-bridge-v1.0.0-1afcd1e4d858
git checkout --detach wla-bridge-v1.0.0-1afcd1e4d858
mkdir -p runtime-deps/wheels
gh release download wla-bridge-v1.0.0-1afcd1e4d858 \
  --repo relliant/mondo-wla-deploy \
  --pattern 'wla-bridge-1.0.0-1afcd1e4d858.tar.gz' \
  --dir runtime-deps/wheels
tar -xzf runtime-deps/wheels/wla-bridge-1.0.0-1afcd1e4d858.tar.gz -C runtime-deps/wheels
uv python install 3.12
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/wla_environment.py \
  --role bridge --output runtime-deps/wheels/wla-bridge --install-only \
  --venv .venv-md-wla-thor-bridge --python "$(uv python find 3.12)"
```

安装器自动校验交付并检查依赖，无需额外手动检查。普通依赖仍从配置的软件源获取，这不是完全离线包；**不要再安装 `-e .`**。
这是授权当前源码快照的私有预发布，已通过 x86_64 软件安装与导入检查，**不代表 Thor/ARM 或实机验收**。
发布身份、验收范围和维护者构建见 [详细说明](docs/install.md#5-thor-wla-environments)；配套 tag 中的旧文档尚未记录此发布时，以该 Release 的完整安装步骤为准。

**② Thor GPU 模型端：下载私有预发布包**
[`wla-model-v1.0.0-b0efc55e720b`](https://github.com/relliant/mondo-wla-deploy/releases/tag/wla-model-v1.0.0-b0efc55e720b)。
配套源码 commit 为 `c1bf65d9f370df6c48566f4ef207de020c523b1e`；目标平台为 Linux aarch64 / CPython 3.12 / NVIDIA Thor / CUDA 13，不适用于 x86_64。

先安装 [GitHub CLI](https://cli.github.com/) 并用有私有仓库权限的账号登录：

```bash
gh auth login --hostname github.com --git-protocol https --web
```

若终端没有打开浏览器，访问 <https://github.com/login/device> 并输入 CLI 显示的一次性代码；不要复制凭据文件到 Thor。也可在授权工作站下载归档、校验文件及配套源码后传入 Thor。
切换版本前保存本地修改；目标 venv 必须不存在，已有同名环境时换用新路径并同步修改激活命令。以下命令失败即停，不覆盖旧交付：

```bash
cd ~/md_wla_brainco || exit 1
(
set -euo pipefail
git fetch origin tag wla-model-v1.0.0-b0efc55e720b
git checkout --detach wla-model-v1.0.0-b0efc55e720b
mkdir -p runtime-deps/wheels
DELIVERY=$(mktemp -d "$PWD/runtime-deps/wheels/wla-model-b0efc55e720b.XXXXXX")
gh release download wla-model-v1.0.0-b0efc55e720b \
  --repo relliant/mondo-wla-deploy \
  --pattern 'wla-model-1.0.0-b0efc55e720b.tar.gz*' --dir "$DELIVERY"
(cd "$DELIVERY" && sha256sum -c wla-model-1.0.0-b0efc55e720b.tar.gz.sha256)
tar -xzf "$DELIVERY/wla-model-1.0.0-b0efc55e720b.tar.gz" -C "$DELIVERY"
uv python install 3.12
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/wla_environment.py \
  --role model --output "$DELIVERY/wla-model" --install-only \
  --venv .venv-md-wla-thor-model-b0efc55e720b --python "$(uv python find 3.12)"
)
```

仅在安装成功后激活：

```bash
source .venv-md-wla-thor-model-b0efc55e720b/bin/activate
```

安装器验证九个 wheel 的 receipt、SHA-256、实际本地安装来源和依赖结果。Torch 2.11.0 要求 Triton 3.6.0 / cuSPARSELt 0.8.0，而批准版本为 Triton 3.7.1 / 官方 cuSPARSELt 0.8.1.post1；因此 `uv pip check` 返回 1、报告为 `clean=false`，安装器只接受这两项精确例外，任何额外问题都会失败。没有改写第三方 metadata、wheel tag 或使用 `--no-deps`。

归档是选定的 Python 软件，包含训练相关 Python 模块，但不包含完整训练工作区、训练权重/数据或模型 bundle。普通依赖仍从批准的软件源获取，**这不是完整离线镜像**。不要向此环境再安装 `-e .`。安装不会启动模型服务、连接机器人或改动 G1 系统 SDK、相机 publisher、控制器及现有 Revo2 手部服务。发布身份与验收边界见 [详细说明](docs/install.md#5-thor-wla-environments)。

#### B. GR00T：精简客户端 + 官方 GPU policy server

<details>
<summary>展开 GR00T 获取与安装命令（选择 GR00T 时执行）</summary>

**① 客户端：下载已记录的私有 Release。**

当前发布为 [`gr00t-client-v1.0.0-0bacead0d0c3`](https://github.com/relliant/mondo-wla-deploy/releases/tag/gr00t-client-v1.0.0-0bacead0d0c3)，
配套源码 commit 为 `9ecc8823eb99df89abec19934d959fd248821c09`。
它取代 `gr00t-client-v1.0.0-834472eaa071`：旧 runtime wheel 会把自身包目录插到 `sys.path` 最前，
该目录里的 `gr00t` 包会遮蔽已安装的 NVIDIA `gr00t`，导致 `gr00t.policy` 导入失败；新版本只改这一处，
其余四个 wheel 与旧版逐字节相同。归档含 `gr00t-client/` 目录，内有五个 wheel、依赖清单和 receipt，不需要自行构建。
归档 SHA-256 为 `072050e2b3fe9da621b13e1c7204881a71201299e91529c3656f06106d8bc9e9`，
下载后请用随附的 `.sha256` 做外部校验。

先安装 [GitHub CLI](https://cli.github.com/) 并使用有私有仓库权限的账号认证。
若该账号看不到发布或附件，先联系维护者，不用其他版本替代。
也可在授权工作站下载后传入归档及配套源码，不需要把凭据复制到 Thor。

```bash
cd ~/md_wla_brainco
git fetch origin tag gr00t-client-v1.0.0-0bacead0d0c3
git checkout --detach gr00t-client-v1.0.0-0bacead0d0c3
mkdir -p runtime-deps/wheels
gh release download gr00t-client-v1.0.0-0bacead0d0c3 \
  --repo relliant/mondo-wla-deploy \
  --pattern 'gr00t-client-1.0.0+0bacead0d0c3.tar.gz*' \
  --dir runtime-deps/wheels
(cd runtime-deps/wheels && sha256sum -c 'gr00t-client-1.0.0+0bacead0d0c3.tar.gz.sha256')
tar -xzf 'runtime-deps/wheels/gr00t-client-1.0.0+0bacead0d0c3.tar.gz' -C runtime-deps/wheels
uv python install 3.12
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/gr00t_client_environment.py \
  --output runtime-deps/wheels/gr00t-client --install-only \
  --venv .venv-md-wla-gr00t-client --python "$(uv python find 3.12)"
```

已传入归档时跳过 `gh release download`。安装器会校验交付内容、创建新环境并检查依赖，无需再单独执行检查命令；
已有同名环境时使用新的 `--venv` 路径并相应调整激活命令。普通依赖仍从配置的软件源获取，这不是完全离线包。
**不要再向客户端环境安装 `-e .`**，避免与其 wheel 的运行时代码重叠。
发布及维护细节见 [GR00T 客户端发布说明](docs/gr00t_client_release.md)。

**② GPU policy server：另外获取官方源码和安装模型依赖。**

以下源码版本与客户端构建记录配套；模型 checkpoint 另行提供。已有该源码目录时不要重复 clone。

```bash
cd ~/md_wla_brainco
mkdir -p runtime-deps/sources
git clone https://github.com/NVIDIA/Isaac-GR00T.git runtime-deps/sources/Isaac-GR00T
cd runtime-deps/sources/Isaac-GR00T
git checkout --detach 865292ad82b985c02c06f5c4c65a4deaa21e88f2
git submodule update --init --recursive
```

然后只执行对应 GPU 平台的一段：

**x86 NVIDIA GPU**：

```bash
cd ~/md_wla_brainco/runtime-deps/sources/Isaac-GR00T
uv sync --python 3.12
```

**Jetson Thor / ARM64**（系统需满足该版本的 JetPack 要求；上游脚本会安装系统依赖）：

```bash
cd ~/md_wla_brainco/runtime-deps/sources/Isaac-GR00T
bash scripts/deployment/thor/install_deps.sh
source .venv/bin/activate
source scripts/activate_thor.sh
```

Thor 后续使用已激活环境中的 `python`，不要用 `uv run` 重同步 x86 lock。
平台要求、checkpoint、processor、normalization 的准备与启动见 [GR00T 模型服务说明](docs/install.md#7-gr00t-model-server)。
上述安装不下载项目模型，也不代表推理验收。

</details>

### 5. 复用资产和本站配置

新 checkout 不包含模型、native/ONNX、相机服务或设备 site 配置。
本站 G1 已将兼容的现有资产复制到仓库：`assets/native-controller/`（含动态库）、`assets/sonic-v1_1/`（encoder、decoder 与匹配配置）和 `assets/sonic/reference/`。不要将旧 `deploy/g1/assets/sonic` 的 v1.0 模型改名冒充 v1.1。
常驻手部服务保留原部署，不需要迁移其 runtime。自定义 site 配置可放在仓库 `deploy/site.json`；数据面地址也可由启动参数指定。
新设备所缺资产须由维护者提供，见 [资产与配置说明](docs/install.md#8-assets-and-site-configuration)。仅在有意使用仓库外资产/site 时设置 `MD_WLA_ROOT`；缺少运行资产不能靠再装一次 Python 依赖解决。

安装流程不连接机器人、不启动控制器或手部服务。运行准备、健康检查和现场验收见 QUICKSTART 与 [操作说明](docs/operations.md)。

## 源码与文档

- [src](src)：robot / thor / common / deploy kit 的唯一实现。
- [entrypoints](entrypoints)：两端薄入口；[web/viewer](web/viewer)：只读前端。
- [deploy](deploy)：角色环境、服务模板、可选兼容交付 manifest；不是另一套源码。
- [tests](tests)：离线回归；[部署链路](docs/md_wla_deployment_chain.md)：版本与分层验收。
- [native v4](docs/md_wla_native_v4_controller.md) · [手部控制](docs/md_wla_revo2_hand_control.md) · [模型切换](docs/model_relay_to_thor.md)。
