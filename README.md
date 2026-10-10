# BrainCo G1 双 Revo2：Thor 部署入口

配置来源：`5703da970d59dc1221b066237e9ee6439ed042c1`。当前 `venv/` 指向 `venv-32d4d52871/`，旧环境保留。

## BrainCo G1 双 Revo2：代码与部署入口（2026-10-04）

BrainCo 的数据适配、训练、评估和部署都在本仓库的 **`codex/brainco-temporal-reevaluation`** 分支。
统一启动入口为 [run_brainco_operator](src/md_wla/cli/run_brainco_operator.py)；
共享组件/模型版本为 [source-lock](manifests/brainco_g1_b1_shadow.source-lock.json)。

| 组件 | 权威代码位置 | 安装/运行位置 | 当前边界 |
| --- | --- | --- | --- |
| BrainCo B1 模型、实时客户端、operator、打包工具 | 本仓库 `md_wla` | Thor `/home/nvidia/md_wla_brainco` | 已验证真实权重回放；实时客户端有实际 HTTP/ZMQ 软件测试 |
| 双 Revo2 agent 与 BrainCo SDK | 原 `revo2-orin-sync` 的 **main** | G1 实际连接双手串口的主机 | policy 补丁已合入并推送；尚未安装/验证实机 |
| SONIC 身体 controller、decoder、相机协议 | 原 `sonic-g1revo2` 的 **main** | 现场原身体控制主机 | 本次仅合入测试，保持原控制程序；当前现场版本待核对 |

两个组件补丁已合回各自 main。原 Revo2 的 13 项、SONIC 的 8 项其他未提交工作保留，
本任务的两个临时工作树和本地补丁分支已经收回，远端补丁分支也删除。SONIC 作为原组件依赖使用，不复制其源码到 BrainCo。
source-lock 的 SHA 表示软件产物来源，不能证明机器人已安装；`formal=false`。

本次发布的执行源为 **`32d4d528717502293c86e5afd02f7c53b128bac7`**，
138 项 BrainCo 软件测试、156 项 Revo2 原生测试和 Thor 的 3 项 SONIC CTest 通过。
Thor 已安装到 `venv-32d4d52871/`，345 个 MD-WLA Python 文件与发布 wheel 逐文件一致。
该环境再次通过实际 B1 GPU 回放：8/8 anchors 的同设备对照一致，20/20 请求成功，完整请求 p95 为0.40246秒；
preflight 为 disarmed、0 个机器人命令通道。环境 receipt 在 `runtime-deps/20261004-thor-live-32d4d52871/receipt.json`。
配置说明的后续提交继续锁定这个执行源，避免把文档提交当成另一个模型版本。

### 已有 Thor 录制回放

登录 Thor 后，工作目录为 `/home/nvidia/md_wla_brainco`。每次用新的绝对输出路径：

```bash
venv/bin/python -m md_wla.cli.run_brainco_operator \
  --profile config/thor_brainco_shadow.yaml \
  --source-lock config/brainco_g1_b1_shadow.source-lock.json \
  --preflight-only \
  --output /home/nvidia/md_wla_brainco/experiments/brainco-g1/my-preflight-r1
```

`--preflight-only` 不加载模型、不打开串口或机器人命令通道。
改为 `--no-robot` 运行已有真实 RGB/state 录制 GPU 回放。

### 实时观测与模型服务

现场配置从 [site.example.yaml](configs/clusters/thor_g1_brainco_site.example.yaml) 填写到 Thor 的
`config/brainco_site.yaml`。空字段表示尚未核实；只读预检列出具体缺项并返回 2。
`body_joint_names` 必须使用实际 `g1_debug.body_q` 的顺序，不能猜成训练顺序。
状态只读取 SDK `position_norm` 测量值；原相机解码器输出 RGB，四帧保持 oldest-first。

模型服务使用同一模型包的原生入口（只产生预测）：

```bash
venv/bin/python -m md_wla.deploy.brainco.policy_server \
  --bundle /home/nvidia/md_wla_brainco/bundles/b1-step5000-b21d320938 \
  --model-path /home/nvidia/md_wla/qwen35_4b --device cuda \
  --host 127.0.0.1 --port 8766 --no-robot
```

填好现场观测端点和真实标定后，以 `mode: live_shadow` 启动：

```bash
venv/bin/python -m md_wla.cli.run_brainco_operator \
  --profile config/brainco_site.yaml \
  --source-lock config/brainco_g1_b1_shadow.source-lock.json \
  --no-robot --duration-s 20 \
  --output /home/nvidia/md_wla_brainco/experiments/brainco-g1/live-shadow-r1
```

live shadow 不创建命令 PUB 或串口。`receiver_local` 时间只能用于诊断；
跨主机原始时间映射、相机/body 实际 capture timestamp 仍需现场测量。
原 body `ros_timestamp=0` 时，`mapped_source` 明确失败，不能伪造同步。

### G1 安装包与原生 agent

[prepare_brainco_deployment](src/md_wla/cli/prepare_brainco_deployment.py) 从 source-lock 指定的 Git 对象
构建 MD-WLA、SONIC Python 依赖、Revo2 wheel，并加入 G1 的 **CPython3.10/aarch64** 离线依赖。
它读取提交内容，忽略原目录的并发 dirty 工作；不会提交模型、原始数据或 SDK 二进制到 Git。
使用原 Revo2 Git bundle 供原生预检核对 clean HEAD，仍以原仓库 main 为正源。

已生成的当前包为 Thor 的 **`/home/nvidia/md_wla_brainco/releases/brainco-kit-32d4d52871/`**，
本地交付副本在 `/home/allen_he/Documents/ChatGPT/wla-hand/experiments/brainco-g1/20261004-b1-deploy-r1/deployment-kit-32d4d52871/`。
`kit.json` 校验 10 个文件，包括 SDK **2.0.2**、原 agent、CPython3.10/aarch64 离线依赖、安装脚本与 source-lock。
22.06 GB 模型已在 Thor，G1 安装流程只安装 agent/SDK，不复制模型。

将生成的整个 kit 目录传到实际 G1 主机后，使用现有 Python3.10 安装到**新的**路径：

```bash
python3.10 /absolute/kit/brainco_g1_runtime.py verify --kit /absolute/kit
python3.10 /absolute/kit/brainco_g1_runtime.py install \
  --kit /absolute/kit --destination /absolute/new-g1-runtime
```

安装只创建隔离 venv 和原仓库 checkout、核对 wheel/source/contract，不打开串口。
Thor 不安装 BrainCo 硬件 SDK；G1 不安装 MD-WLA 大模型包。
从同一 site profile 的 `agent` 字段填写稳定串口、adapter/hand serial、左右硬件类型和 body-status 端点，
用统一入口的 `--export-agent-config` 生成 `agent.json`，传到 G1。默认原生只读预检：

```bash
/absolute/new-g1-runtime/venv/bin/python -I -B /absolute/kit/brainco_g1_runtime.py agent \
  --config /absolute/agent.json --run-id brainco-field-r1
```

### 控制启动与剩余现场工作

`mode: live_control` 必须填写原生 body/hand owner argv、两种命令端点和实测时钟映射。
`hand_argv` 只填写调用前缀，例如 SSH、G1 的 venv Python、`-I -B` 和 kit 内的 `brainco_g1_runtime.py` 路径。
operator 自动附加由同一 profile 编译的 config、run_id 和本次显式 actuation permission，
不能再独立选择另一套手部参数；两侧 calibration `device_id` 必须等于真实 hand serial，且 calibration hash 必须匹配 agent。
原生 launcher 核对安装 source/wheel/SDK，返回绑定配置哈希、串口手身份和标定的 receipt，operator 核对后才允许 arm。
SSH stdin 保持 owner，EOF 走原 agent shutdown。不得替换现有 owner 或远程 kill 其他任务。
这些命令需要现场核对，模板没有假 IP、假串口或自动身体 enabled。

统一入口传 `--permit-actuation` 后仍默认 **disarmed**，控制台分别输入 `arm`、`enable`。
只有真实 body enabled/200ms lease、同 session 的双手反馈、原生 arm 接受反馈和新 plan 到齐后才发目标。
推理在独立线程进行，50Hz 时钟按观测 anchor 选择 30Hz 原生窗口，不重计时旧 plan、不重放错过的 tick。
`stop`、stdin EOF、信号、角色死亡、反馈丢失和过期 plan 会撤销发送并关闭自身角色；
子进程退出不等于物理 disable，报告明确保留 `physical_stop_verified=false`。
原生 disarmed/armed 的 command-valid=false 保持原样，观测读取其健康、fresh 的实际测量；双手 source age 分别检查。
输入、预测、发送索引和 stop 原因经有界异步 recorder 存入本次运行目录；磁盘阻塞不重计时动作。

当前缺的是实际 G1 地址/设备身份、六坐标双向标定、现场 body-status/decoder 版本、捕获时钟和现场验收。
尚无 G1 任务成功率证据；B1 step5000 继续作为工程候选。

