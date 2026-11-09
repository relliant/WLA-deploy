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
cd /path/to/md_wla_brainco
source /path/to/model-venv/bin/activate
python entrypoints/thor/launch_thor_model_service.py \
  --root "${MD_WLA_ROOT:-$PWD}" --bundle /path/to/model-release/bundle \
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
cd /path/to/md_wla_brainco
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
cd /path/to/md_wla_brainco
source .venv-md-wla-thor-bridge/bin/activate
python entrypoints/thor/md_wla_thor_start.py \
  --bundle /path/to/model-release/bundle --instruction '<任务指令>' \
  --thor-address '<Thor数据面IPv4>' --robot-address '<G1数据面IPv4>' \
  --accept-host-observed-diagnostic \
  --permit-body-actuation --viewer
```

GR00T：

```bash
cd /path/to/md_wla_brainco
source .venv-md-wla-gr00t-client/bin/activate
python entrypoints/thor/md_wla_thor_start.py \
  --instruction '<任务指令>' \
  --gr00t-policy-host 127.0.0.1 \
  --thor-address '<Thor数据面IPv4>' --robot-address '<G1数据面IPv4>' \
  --accept-host-observed-diagnostic \
  --permit-body-actuation --viewer
```

出现 `BODY_STREAM_PUBLISHING` 后在 **G1 按 `[`** 交权，并确认 `source=thor_token`。
发布日志不是执行证明。viewer 默认使用 Thor 的 19077 端口，见 [监控说明](docs/md_wla_web_viewer.md)。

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

在工作站和两端设备分别执行；占位符换成你发布的仓库 URL 与固定 tag/commit。
不复制工作站 venv、缓存或整台机器目录，也不要求手工阅读 manifest。

```bash
git clone '<本仓库Git URL>' md_wla_brainco
cd md_wla_brainco
git checkout '<固定tag或commit>'
git rev-parse HEAD
git status --short
```

按 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv。
每个角色使用独立 venv；不要向系统 Python 运行 pip，不把不同 CUDA/SDK 栈强塞进一个环境。

### 2. 按设备选择角色

| 角色 | 环境 | Python / 边界 |
| --- | --- | --- |
| 开发与纯测试 | `.venv-md-wla-dev` | 3.12；不代表设备环境 |
| G1 系统工具/相机 | `.venv-md-wla-g1-system` | 设备系统 3.8 + 匹配的系统 SDK/相机绑定 |
| G1 手部 | `.venv-md-wla-g1-hand` | 3.10 + 授权 Revo2 SDK/补丁源码 |
| Thor WLA bridge | `.venv-md-wla-thor-bridge` | 3.12；与 GPU 模型环境分离 |
| Thor GR00T client | `.venv-md-wla-gr00t-client` | 3.12；固定来源构建精简 client wheels |
| Thor GPU 推理 | 单独环境，显式传入解释器 | 依 checkpoint、JetPack/CUDA 与官方适配包确定 |

完整可执行命令、安装顺序、来源版本及平台限制见 **[安装说明](docs/install.md)**。
开发环境最小示例（只准备 Python，不启动设备）：

```bash
uv venv --python 3.12 .venv-md-wla-dev
uv pip install --python .venv-md-wla-dev/bin/python -r deploy/environments/dev-test.txt
uv pip install --python .venv-md-wla-dev/bin/python -e .
uv pip check --python .venv-md-wla-dev/bin/python
```

本仓库安装包不等于外部训练/推理包 `md_wla`；后者需匹配模型与协议。
安装说明分别列出 [mondo_wla](https://github.com/relliant/mondo_wla)、
[WholeBodyControl](https://github.com/NVlabs/GR00T-WholeBodyControl)、
[Isaac-GR00T](https://github.com/NVIDIA/Isaac-GR00T) 及系统组件官方来源。
`mondo_wla` 当前匿名访问返回 404，需授权获取；不能当成公开可安装依赖。
公开源码链接不保证包含本项目补丁；授权 SDK、项目 checkpoint 无公开地址时须自行获取，缺失不能靠旧缓存掩盖。

### 3. 配置本站、准备资产、分层验证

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
