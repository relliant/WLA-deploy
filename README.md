# md_wla：Thor + G1 部署仓库

本仓库负责 WLA 模型在 Thor + G1 上的部署：模型投递与推理服务、机器人前台控制入口、
动作发送、只读监控与验证。训练代码在 `mondo_wla`，部署侧通过已安装的 `md_wla` 包调用。

正式控制器为 `md_wla-g1-controller-native-v4`，profile 为 `native_v4`。
2026-10-30 的安装使用 **SONIC v1.1**：encoder 输入 1751、decoder 输入 994、token 64。
已加入 `p/P` 保持手臂姿态、`[` 恢复，以及时钟续期和手部启动修复。
二进制身份、备份与验证结果见 [部署回执](deploy/logs/diagnose/native-v4-pause-renewal-20261030.json)。
**本次构建尚未物理验收**；2026-10-21 的身体交权与断流回退结论只属于当时的二进制。

控制器按本地接收时间判断 token 新鲜度，无 token 时使用本地站立参考闭环，无总运行时限。
控制语义见 [正式控制器说明](docs/md_wla_native_v4_controller.md)。

## GR00T 客户端（独立于下方旧 WLA 模型流程）

GR00T 使用独立 `.venv-gr00t` 中安装的官方客户端和 SONIC 共享循环，直接复用已有
相机 `ego_view` RGB、身体 `g1_debug` 和 Revo2 反馈接口。身体29维沿用硬件顺序，
不读取旧 WLA 权重、tokenizer 或归一化，也不需要单独的观测布局文件。
现场 `tools/md_wla_brainco_hand_mapping.json` 仍由启动脚本自动传入。

安装新版客户端 wheel 与脚本、启动 GPU 上的 GR00T 模型服务并建立端口隧道后，在 Thor 执行：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
bash tools/gr00t_thor_live.sh \
  'Pick up the white block and place it on the blue plate.' 60 \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164
```

默认模型地址为 `127.0.0.1:5550`。无需设置 `MD_WLA_BUNDLE`、
`GR00T_OBSERVATION_CONFIG` 或外部仓库 `PYTHONPATH`。该命令允许身体和手部动作，
默认暂停；输入 `p` 后发布，手部不等待 `arm` / `enable`。
完整步骤见 [Isaac 快速启动](../Isaac-GR00T/QUICKSTART.md) 和
[GR00T 链路说明](docs/gr00t_recorded_replay.md)。

下文模型 bundle、WLA 服务与 `MD_WLA_BUNDLE` 的要求仍适用于**旧 WLA 入口**，其行为不变。

## 命令约定

每个操作给出 **通用模板** 和 **具体示例**，二选一执行；模板里的 `<...>` 必须先替换。
每个命令块独立指定工作目录和模型，不依赖其他终端中的 `$BUNDLE` 或虚拟环境激活状态。

本页示例采用以下配置；其他机器请替换路径、SSH 别名与数据面地址：

| 项目 | 示例值 |
| --- | --- |
| 工作站部署仓库 | `/home/sia_luo/Project/md_wla_brainco` |
| Thor 部署根 | `/home/nvidia/lsy/md_wla_depoly/g1_brainco`（`depoly` 为实际拼写） |
| G1 部署根 | `/home/unitree/lsy/md_wla_deploy` |
| H100 / Thor / G1 SSH 别名 | `mondo-aliyun-h100` / `mondo-thor` / `mondo-g1-6514` |
| Thor / G1 数据面 IPv4 | `192.168.123.222` / `192.168.123.164` |
| 示例模型 release | `rv2-p42715-all-20e-16g-20261104-r2-standalone` |
| 示例任务 | `Pick up the white block and place it on the blue plate.` |

示例 release 对应 checkpoint：
`/data/nas_ray/home/allen.he/md_wla_revo2_runs/rv2-p42715-all-20e-16g-20261104-r2/checkpoints/step-1392`。
它已从原发布包迁移为独立 `g1.revo2.bundle.v2`，并通过完整文件校验；Thor 模型运行时与配套工具已升级。
**尚未完成该独立包的真实模型加载、录制输入推理或实机任务验收**，不能将文件校验当作推理通过。
**服务端 `--bundle` 与发送端 `MD_WLA_BUNDLE` 必须选择同一个 release。**

## 切换模型（工作站）

新模型流程：H100 导出或缓存迁移为独立 v2 包 → OSS 中转 → Thor 拉取校验 → 打印启动命令。
已有 v2 缓存直接复用；已有 v1 缓存自动复制迁移，不改写原包、不重新导出权重。
`--backbone-config` 默认使用 H100 上 `/data/nas_ray/home/sia.luo/mondo_wla/configs/deploy/export_model/config.json`，无需手动传入。
该配置对应 Qwen3.5-4B revision `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a`；其他配置可显式传参覆盖。
配置及 revision 回执在本地训练仓库的对应目录保留，随 `configs/` 一起同步到 H100；
它只在生成包时使用，服务启动不再依赖这个外部路径。
工具不启动、重启或停止模型进程，不配置 systemd。回执位于 Thor
`experiments/relay-<stamp>/deployment.json`，包含 `service.start` / `service.stop`。

通用模板（首次投递）：

```bash
cd '<工作站部署仓库>' &&
python3 src/md_wla_deploy_kit/relay_model_to_thor.py \
  --checkpoint '<H100上的checkpoint绝对路径>' \
  --release-name '<release名称>' \
  --h100-host '<H100的SSH别名>' --thor-host '<Thor的SSH别名>' \
  --thor-root '<Thor部署根>'
```

具体示例（step-1392 独立包已部署，使用 `--verify-only` 复核并打印启动命令）：

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
python3 src/md_wla_deploy_kit/relay_model_to_thor.py \
  --checkpoint /data/nas_ray/home/allen.he/md_wla_revo2_runs/rv2-p42715-all-20e-16g-20261104-r2/checkpoints/step-1392 \
  --release-name rv2-p42715-all-20e-16g-20261104-r2-standalone \
  --h100-host mondo-aliyun-h100 --thor-host mondo-thor \
  --thor-root /home/nvidia/lsy/md_wla_depoly/g1_brainco --verify-only
```

首次投递前核对工具的训练源码路径：默认会把工作站训练仓库的 `src/`、`configs/` 同步到 H100。
可用 `--local-training-repo`、`--training-source` 指定两端路径，或在确认远端源码正确后使用
`--no-sync-source`。Thor 还需足够磁盘空间，H100 需具备 OSS 上传权限。

| 场景 | 参数或操作 |
| --- | --- |
| 只查看计划 | `--dry-run` |
| 模型已部署 | `--verify-only`；同一 release 名始终对应同一模型 |
| 已运行的模型做录制推理检查 | `--verify-only --smoke` |
| 新发布复用旧缓存 | `--cached-bundle <H100上的bundle绝对路径>`；v1 迁移默认使用上述配置，其他 revision 用 `--backbone-config` 覆盖，已发布的旧包须使用新 release 名 |
| release 缺失或损坏文件 | `--repair-release`，保持原发布身份；迁移发布可用 `--repair-source <H100上的实际v2上传源>` 指定修复源 |
| 传输中断 | 保留原发布身份续跑；Thor release 已存在时使用 `--verify-only` 或 `--repair-release`，不覆盖已有发布 |
| 切回旧模型 | 停止当前发送器和模型进程，按旧 release 的启动命令重新启动 |

完整参数、兼容许可及故障排查见 [模型投递说明](docs/model_relay_to_thor.md)。
需要 `MD_WLA_ALLOW_*` 的模型应使用对应回执里的完整 `service.start`，不要复制其他模型的许可。
不要沿用旧 step-500 发布的验收结论；以当前独立包的回执和实际验证结果为准。

## 快速开始

顺序：模型服务就绪 → G1 手部健康检查与预检 → 前台会话 → `]` 站稳 → 确认双手可安全动作 → Thor 发送 → `[` 身体交权。
模型服务本身不发送机器人动作；发送器命令会建立动作发布链路。
**发送脚本默认同时许可身体和手部动作。新鲜模型目标到达后，手部可能在按 `[` 之前动作；
`]` / `[` 不是手部动作开关，`p` 也不暂停手部。启动发送器前必须确认双手及周围环境安全。**

现场当前启用的是系统级 `revo2-physical-agent.service`（已 `enable`，开机自启）；日常复用，不再启动用户级第二份服务。
本页命令以配套统一 runtime 和 tools 为前提；仓库修改不等于板端已同步，升级后应核对部署回执与代码身份，
不能把本地文档更新当作板端功能或动作验收。

动作前核对两端数据面地址、网卡和路由，管理 SSH 可达不等于控制网络可用。
现场网络状态以接口与路由检查结果为准。

### 0. Thor：核对网络

通用模板：

```bash
ip -br address
ip route get '<G1数据面IPv4>'
```

具体示例：

```bash
ip -br address
ip route get 192.168.123.164
```

确认 Thor 的数据面地址在预期接口上，到 G1 的路由经过正确控制网卡，且双向可达。
命令不会自动更改地址或回退到 Wi-Fi。

### 1. Thor：启动模型服务

在专用终端前台运行，日志直接可见。新 `g1.revo2.bundle.v2` release 自带
`backbone/config.json`，启动时不使用外部 `--model-path`；该参数只用于显式启动 legacy v1。
启动前必须配套安装支持 v2 的 `md_wla` wheel 和 tools；只同步脚本不足以升级运行时。
launcher 使用 Python `-I` 启动 owner，不能靠 `PYTHONPATH` 指向另一个安装目录来替代正式安装。
换模型先结束发送器，再停止旧模型进程；不要同时启动两份。
模型服务使用 `127.0.0.1:18077`，已有进程占用端口或启动锁时会拒绝启动。
现场已采用前台模型进程，不需要启用历史 `md_wla-thor.service`。

推理服务默认使用 4 个 Torch CPU 线程；可用 `MD_WLA_TORCH_NUM_THREADS` 显式调整，
实际值记录在模型服务的 `state.json`。动作发送器在上次推理完成且有新观测后立即请求下一轮，
不再固定等待 400 ms。监控页面按 20 Hz 更新，身体发包仍独立按 50 Hz 调度。
每份计划仍从观测时间起有效 1 秒；`capture/status.json` 与 `capture/report.json` 的
`plan_coverage` 记录响应年龄、计划覆盖空档和最大发包间隔，过期动作不会重播。

通用模板：

```bash
cd '<Thor部署根>' &&
.venv-md_wla-thor/bin/python -I -B tools/launch_thor_model_service.py \
  --root "$PWD" --bundle "$PWD/releases/<release名称>/bundle" \
  --python "$PWD/.venv-md_wla-thor/bin/python"
```

具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco &&
.venv-md_wla-thor/bin/python -I -B tools/launch_thor_model_service.py \
  --root "$PWD" --bundle "$PWD/releases/rv2-p42715-all-20e-16g-20261104-r2-standalone/bundle" \
  --python "$PWD/.venv-md_wla-thor/bin/python"
```

需要 canonical 原始诊断时，在启动命令的 Python 前加 `MD_WLA_CANONICAL_BODY_DIAGNOSTICS=1`。
默认关闭；给另一个终端设置环境变量不会改变已运行的模型。诊断字段不替代关节目标或实测值。

### 1.1 Thor：查看就绪状态（另一个终端）

操作报告目录必须已存在；下列命令先创建目录，再做只读状态检查。
`model_loaded=true`、`interface_ready=true` 表示所选模型接口就绪。

通用模板：

```bash
cd '<Thor部署根>' && mkdir -p experiments/operations &&
.venv-md_wla-thor/bin/python -I -B tools/md_wla_thor_ops.py status \
  --root "$PWD" --bundle "$PWD/releases/<release名称>/bundle" \
  --output "$PWD/experiments/operations"
```

具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco && mkdir -p experiments/operations &&
.venv-md_wla-thor/bin/python -I -B tools/md_wla_thor_ops.py status \
  --root "$PWD" --bundle "$PWD/releases/rv2-p42715-all-20e-16g-20261104-r2-standalone/bundle" \
  --output "$PWD/experiments/operations"
```

### 1.2 Thor：录制输入推理检查

只使用录制输入，不读取当前机器人观测、不打开串口、不发送动作。输入 JSON 必须位于
部署根的 `assets/` 下。首次冷推理若报计划过期，可在预热后重跑；不要放宽有效期来通过检查。

通用模板：

```bash
cd '<Thor部署根>' && mkdir -p experiments/operations &&
.venv-md_wla-thor/bin/python -I -B tools/md_wla_thor_ops.py recorded-smoke \
  --root "$PWD" --bundle "$PWD/releases/<release名称>/bundle" \
  --request "$PWD/assets/inputs/<录制输入文件>.json" --output "$PWD/experiments/operations"
```

具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco && mkdir -p experiments/operations &&
.venv-md_wla-thor/bin/python -I -B tools/md_wla_thor_ops.py recorded-smoke \
  --root "$PWD" --bundle "$PWD/releases/rv2-p42715-all-20e-16g-20261104-r2-standalone/bundle" \
  --request "$PWD/assets/inputs/recorded-request.json" --output "$PWD/experiments/operations"
```

通过后该服务实例的 `recorded_inference_checked=true`，不表示数值对齐或物理控制已经验收。

### 2. G1：手部健康检查与预检

Thor 直接订阅 G1 常驻手部执行器的 `5561` 实测反馈，不启动第二份手部服务、不直接访问串口。
命令租约过期后，执行器可处于 `stop/stopped`、`valid=false`，但仍持续发布真实位置和测量时间；
这些命令状态不等于测量缺失。反馈中的 `session_id` 属于命令来源，不要求与 Thor 命令会话一致。
此语义需要配套的 `md_wla` 运行时修复，单独同步 tools 不会更新安装包内的测量判断；
测量缺失、过期或真实故障仍不能用命令目标或零值替代。

先检查已运行的常驻手部执行器。以下命令只订阅反馈，不打开串口、不发送目标，也不启停服务。
必须得到 `"healthy": true`；失败则先检查本节后的服务日志，不继续启动动作链路，不反复重启服务。

通用模板：

```bash
cd '<G1部署根>' &&
runtime/hand/venv/bin/python -I -B tools/md_wla_hand_health.py --timeout-s 30
```

具体示例：

```bash
cd /home/unitree/lsy/md_wla_deploy &&
runtime/hand/venv/bin/python -I -B tools/md_wla_hand_health.py --timeout-s 30
```

然后检查相机与控制器参数。通用模板：

```bash
cd '<G1部署根>' &&
python3 -B tools/md_wla_robot_session.py --enable-hands \
  --thor-address '<Thor数据面IPv4>' --dry-run
```

具体示例：

```bash
cd /home/unitree/lsy/md_wla_deploy &&
python3 -B tools/md_wla_robot_session.py --enable-hands \
  --thor-address 192.168.123.222 --dry-run
```

`--dry-run` 读取相机帧及身份信息、打印拟用的手部复用/选源命令，并验证 native 控制器参数；
不启动控制器、手部执行器或 policy source，也不打开串口。它**不会验证常驻手部反馈健康**，
不能代替前面的健康检查。出现 `Verified dry-run argv:` 只表示 native 参数校验通过。

### 2.1 G1：启动前台会话

网络与预检通过、可靠支撑和急停准备好后，在保持打开的交互式机器人终端执行。

通用模板：

```bash
cd '<G1部署根>' &&
python3 -B tools/md_wla_robot_session.py --enable-hands --hand-mode reuse \
  --thor-address '<Thor数据面IPv4>'
```

具体示例：

```bash
cd /home/unitree/lsy/md_wla_deploy &&
python3 -B tools/md_wla_robot_session.py --enable-hands --hand-mode reuse \
  --thor-address 192.168.123.222
```

入口先检查相机帧和常驻手部执行器的反馈健康，再启动本次 policy source relay，最后进入身体控制器。
`reuse` 不创建或重启手部执行器；健康检查不通过就拒绝继续。
**按 `]` 才开始进入默认站姿；按键前的等待不是站立保持。** 确认站稳且双手可安全动作后，才启动第 3 步发送器。
会话退出时清理本次身体控制器与 policy source；常驻手部执行器继续运行，保持串口打开。
下一节是服务维护与独立选源说明，不是另一份需要重复启动的身体会话。

### 2.2 G1：通用手部执行器与独立来源

手部执行器固定只连接本机 `tcp://127.0.0.1:5560`，不再选择 `policy` / `glove`，也不读取身体心跳。来源由独立的 `tools/md_wla_hand_source.py` 选择；同一时刻只能运行一个 source。策略来源连接 Thor 数据面地址，手套来源连接 AGX 地址。切换来源时停止旧 source、启动新 source；**不要停止执行器或关闭 USB 来切源**。source 停止和新 source session 都会先清除旧命令状态，不续发 heartbeat，也不重放旧目标。

反复退出、重启身体控制器时，默认 `--hand-mode reuse` 复用常驻执行器，避免每次重新打开双手串口。
2026-11-03 的无动作对照中，保持底层串口打开时连续三次读取均成功，完全关闭后再打开
则再次无应答。因此当前 G1 建议使用本节方式；这是避免触发重连故障的运行方式，
并不表示 USB/驱动问题已修复。临时厂商驱动没有通过重连验证，已随重启恢复为 `cdc_acm`。
**当前现场使用系统级服务，不使用 `systemctl --user`。** 仓库保留系统级和用户级两个模板，
但它们只是不同安装方式，不是两份应同时启动的服务；均使用无模式入口和 `Restart=no`。
系统级单元已启用开机自启（`WantedBy=multi-user.target`），`ExecStartPre` 最多等 30 s 等两个
by-path 适配器就绪，超时则直接失败而不是循环重试；失败后不会自动重启。
日常运行执行第 2 节健康检查和第 2.1 节会话即可，无需执行服务 start/restart。
执行器 launcher 已移除 `--command-source`、`--body-control-run-id` 与 `--thor-address`。
`serial-keeper` 仅占用串口，不能代替执行器，也不能与执行器同时启动。

仅在维护时确认执行器已停止、没有用户级或临时执行器占用设备、机器人和双手处于安全状态后，
才在 G1 单次启动系统级服务：

```bash
sudo systemctl start revo2-physical-agent.service
```

随后重新执行第 2 节健康检查；不要把 `start` 成功当成设备就绪，也不要启动第二份用户级服务。
若误启另一份，launcher 会因 `service/.revo2-physical-agent.lock` 立即拒绝并留下
`launcher refused: another hand executor owns …`；这是单实例保护，不是串口故障。
从临时 `--hand-mode agent` 切回常驻方式时，必须先结束临时会话并确认其执行器已退出。

`reuse` 是默认模式：会话先用 `tools/md_wla_hand_health.py` 检查运行中的执行器具备新
feedback `capabilities`，并收到连续、递增且每手小于 100 ms 的新鲜实测，再启动本次 policy source。
`none` 仅为 deprecated 的 `reuse` 别名；`agent` 为维护场景创建临时执行器子进程；`disabled`
才是完全不运行手部来源的纯身体模式。首次启动后仍应查看日志，确认本次启动出现
`revo2.physical_agent_ready.v3`、双手 `hands_ready=true`，且无后续电机/串口故障。
第 2.1 节会话已自动管理 policy source，**正常流程不要再手动运行下面的命令**。
仅在没有会话或其他 source 运行的独立维护场景中，手动启动 policy source 的形式为：

```bash
cd '<G1部署根>' &&
runtime/hand/venv/bin/python -I -B tools/md_wla_hand_source.py \
  --source policy --input-endpoint 'tcp://<Thor数据面IPv4>:5560'
```

手套来源只把 `--source` 改为 `glove`、输入端点改为 `tcp://<AGX数据面IPv4>:5560`；不要同时运行两者。
当前系统级服务的状态与日志使用：

```bash
systemctl status revo2-physical-agent.service --no-pager
sudo journalctl -u revo2-physical-agent.service -b -n 30 -f
```

按 `Ctrl+C` 仅退出日志查看，不会停止执行器。不要用用户级 manager 的状态或日志判断这份系统服务。
只看到 `active` 或历史 ready 日志仍不能代替第 2 节的新鲜双手反馈健康检查。
退出身体会话时，其 policy source 子进程停止并清除命令缓存；常驻执行器继续发布反馈且保持 USB
打开。执行器不再通过身体心跳联锁，恢复动作只取决于新的 source session、显式
`--permit-hand-actuation` 与该 session 的有效命令。若重启身体控制器，仍应重新启动 Thor 动作发送器以重新绑定观测身份。
系统级执行器仅在维护确需关闭时由 `sudo systemctl stop revo2-physical-agent.service` 单独停止；
不要用停服务代替日常暂停或切源。`enable` 只控制开机是否自动启动，不代表当前运行状态，实际状态以 `is-active` 和健康检查为准。
`Restart=no` 表示故障后不会自动反复关闭、重开串口；开机自启只在 boot 时启动一次，失败不会循环重试。
若已出现身份读取无应答，应停止动作来源、使机器人安全并确认执行器停止，再由现场操作人员
在原插口重新插拔两只适配器恢复通信，之后单次启动并检查健康；不要反复 start/restart。
`p` 只用于身体侧暂停，不会暂停手部目标发布。

### 3. Thor：启动动作发送器与只读 viewer

另开 Thor 终端。入口自行激活 bridge 环境；下面显式选择模型，避免使用脚本中的旧默认 release。
**以下脚本会自动添加 `--permit-body-actuation` 和 `--permit-hand-actuation`。
启动前确认身体已站稳、双手可安全动作；手部收到新鲜计划即可动作，不等待 G1 的 `[`。**
2026-11-01 更新后请刷新已打开的 viewer 页面：曲线改为增量读取，每次最多 128 行，
避免全量历史序列化占用动作发送线程的运行时间。`p` 的来源切换现在只混合手臂目标，
腿和腰保留每个周期的策略输出；修复后实机暂停效果仍待验证。

通用模板：

```bash
cd '<Thor部署根>' &&
MD_WLA_BUNDLE='releases/<release名称>/bundle' \
bash tools/md_wla_thor_live.sh '<任务指令>' 0 \
  --thor-address '<Thor数据面IPv4>' --robot-address '<G1数据面IPv4>' \
  --viewer
```

具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco &&
MD_WLA_BUNDLE=releases/rv2-p42715-all-20e-16g-20261104-r2-standalone/bundle \
bash tools/md_wla_thor_live.sh 'Pick up the white block and place it on the blue plate.' 0 \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164 \
  --viewer
```

- `0` 表示持续发送，不是零动作；正数为发送器运行秒数。
- 出现 `BODY_STREAM_PUBLISHING` 后，在 **G1 终端按 `[`** 交权，并核对 `source=thor_token`。
  发布提示本身不证明机器人已经执行。
- 手部发送只要求显式 `--permit-hand-actuation`；不再要求身体 permit、身体 `]` / `[`、身体心跳或先 `arm`。
  新计划行到达时单发一次 `enable` 目标，不以 heartbeat 重发。`hold` / `arm` / `disarm` / `stop`
  都作为取消命令处理，不代表续租保持。200 ms 是 physical executor 在本机收到并出队一条有效命令后
  启动 cancel 的本地租约；不是跨主机端到端年龄，也不保证 200 ms 内硬件已经停止。超时后执行器发起
  cancel，并等待有界的 SDK move/stop 调用；不保证物理位置保持，不发送零目标，也不关闭串口。
  队列与网络年龄没有同步时钟保证，不能用 sender 的 `sender_monotonic_ns` 证明端到端时效。
- 两端 `--thor-address` 必须一致。Thor 绑定身体 token 5556、手部命令 5560；
  G1 提供相机 5555、身体观测 5557、手部反馈 5561。
- 观测租约 `--observation-lease-ms` 默认 500 ms，细节见 [双机说明](docs/md_wla_thor_robot_startup.md)。

viewer 地址为 `http://<浏览器可达的Thor地址>:19077/`，现场管理网示例是
[http://192.168.103.188:19077/](http://192.168.103.188:19077/)。只看实测数据不需要按 `[`。
身体 native 解码目标、最终 DDS 目标、实测关节分开显示，见 [监控页说明](docs/md_wla_web_viewer.md)。

### 3.1 RTC 前缀条件（`--rtc`，默认关闭）

发送端 `--rtc` 会把上一份计划中**尚未执行**的行作为条件前缀发回模型，只对剩余行去噪
（`rtc-training-v3`）。训练时一半样本带前缀、一半不带，所以**关闭不是降级**，
只是进入该 checkpoint 同样训练过的无前缀模式。

- **只在 RTC bundle 上可开。** bundle 的 `resolved_config.json` 必须带 `rtc` 块；
  对没有该块的 bundle 显式加 `--rtc`，发送端在建立会话前报
  `RTC was explicitly enabled but this bundle declares no rtc-training-v3 policy`，
  不会静默退回无前缀。
- **服务端没有开关。** 服务语义由加载的 bundle 决定；开关只存在于发送端，
  避免两端对"这次是否带前缀"产生分歧。
- **前缀长度**目标值 10 行（与参考闭环评估一致的 3 Hz 重规划），并夹在该 checkpoint 的训练
  范围内（`min_prefix_seconds` / `max_prefix_seconds` 换算成行数；`pick_block_rtc_1105` 为 6–18 行）。
  旧计划剩余不足 10 行时按实际剩余行数发送（仍不少于 6）；连 6 行都不到时，该次请求改发
  无前缀块，不发送训练没见过的长度。
- `--rtc` 不改变动作许可：身体/手部仍需显式 permit，`p` / `[` / 停止语义不变。

通用模板（任意 `rtc-training-v3` release；`--rtc` 追加在末尾，其余参数原样转发）：

```bash
cd '<Thor部署根>' &&
MD_WLA_BUNDLE='releases/<RTC release名称>/bundle' \
bash tools/md_wla_thor_live.sh '<任务指令>' 0 \
  --thor-address '<Thor数据面IPv4>' --robot-address '<G1数据面IPv4>' \
  --viewer --rtc
```

具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco &&
MD_WLA_BUNDLE=releases/pick_block_rtc_1105/bundle \
bash tools/md_wla_thor_live.sh 'Pick up the white block and place it on the blue plate.' 0 \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164 \
  --viewer --rtc
```

核对服务端是否真的带 RTC 策略（另一个终端）：

```bash
curl -s http://127.0.0.1:18077/receipt | python3 -c \
  'import json,sys; d=json.load(sys.stdin); print(d["rtc_version"], d["rtc_prefix_steps"])'
# 期望：rtc-training-v3 [6, 18]
```

发送端 `capture/report.json` 同时记录 `rtc_requested`（是否显式要求）与
`rtc_prefix_conditioning`（会话是否真的带前缀）；后者为 `true` 才说明前缀已生效。

注意：

- 服务端 `--bundle` 与发送端 `MD_WLA_BUNDLE` 必须指向同一个 release。
- RTC 推理比无前缀慢约 5%（2026-11-06 在 Thor 上以同一录制输入测得 445 ms → 467 ms）。
  5 秒的 `recorded-smoke` 窗口在 RTC 下可能因计划过期失败
  （`sender closed: no unexpired plan`），这类检查请把 `--duration-s` 放宽到 12 秒以上；
  不要通过延长计划有效期来通过检查。
- 第 1.2 节的 `md_wla_thor_ops.py recorded-smoke` 是服务端就绪检查，不传 `--rtc`。
  要验证带前缀的推理，直接运行发送器同一入口：

  ```bash
  cd '<Thor部署根>' && mkdir -p experiments/operations &&
  .venv-md_wla-bridge/bin/python -I -B tools/md_wla_stream_runtime.py recorded-smoke \
    --request "$PWD/assets/inputs/<录制输入文件>.json" \
    --bundle "$PWD/releases/<RTC release名称>/bundle" \
    --output "$PWD/experiments/operations/$(date -u +%Y%m%dT%H%M%SZ)-rtc-smoke.json" \
    --duration-s 12 --rtc
  ```
- RTC 改变的是每块动作的连续性，不改变"过期动作不重播"：计划仍从观测时间起有效 1 秒。

### 4. 暂停、恢复与停止

| 终端 / 按键 | 行为 |
| --- | --- |
| G1：`p` / `P` | 身体侧保持手臂姿态；**不暂停手部**，手部仍可能执行新的模型目标 |
| G1：`[` | 等收到按键后的新 token，再平滑恢复身体模型动作；不是手部开关 |
| G1：`o` / `O` | 身体软件停止，不是暂停；不通过身体心跳联锁停止手部 |
| G1：`Ctrl+C` | 退出身体会话并清理本次 policy source；常驻手部执行器不退出 |
| Thor 发送器：`STOP` | 停止身体发布，并尽力发送手部 `stop`；不发送身体停止指令，身体仍需 G1 本地停止或硬件急停 |

**不要把身体按键、停止模型服务或停止发包当作双手已经停止的证明。** 手部停止命令仍依赖通信与 SDK，
超时只保证发起取消，不保证物理停止或位置保持；遇到危险使用现场安全流程和硬件急停。
上述行为要求配套部署版本；本地仓库更新不会自动同步两端 tools。
完整重启 G1 会话后需重新启动 Thor 发送端以重新绑定观测身份，否则可能报
`dual-hand measured feedback identity changed`。仅暂停身体可用 `p` 保留会话，但双手不随之暂停。
默认 `reuse` 只检查常驻执行器健康，失败不重启服务。最多 3 次的指定串口身份读取超时重试
仅属于维护用 `--hand-mode agent` 临时执行器路径，不是日常启动流程。

从 G1 另一个终端请求软件停止时，`--binary` **必须是绝对路径**。

通用模板：

```bash
cd '<G1部署根>' &&
python3 -B tools/stop_native.py stop --binary "$PWD/assets/native-controller/g1_deploy_onnx_ref"
```

具体示例：

```bash
cd /home/unitree/lsy/md_wla_deploy &&
python3 -B tools/stop_native.py stop --binary "$PWD/assets/native-controller/g1_deploy_onnx_ref"
```

### 4.1 Thor：停止模型进程

先结束动作发送。模型前台终端可按 `Ctrl+C`；也可在另一终端对同一 bundle 执行以下命令。
停止模型进程不等于停止机器人。

通用模板：

```bash
cd '<Thor部署根>' && mkdir -p experiments/operations &&
.venv-md_wla-thor/bin/python -I -B tools/md_wla_thor_ops.py stop \
  --root "$PWD" --bundle "$PWD/releases/<release名称>/bundle" --output "$PWD/experiments/operations"
```

具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco && mkdir -p experiments/operations &&
.venv-md_wla-thor/bin/python -I -B tools/md_wla_thor_ops.py stop \
  --root "$PWD" --bundle "$PWD/releases/rv2-p42715-all-20e-16g-20261104-r2-standalone/bundle" --output "$PWD/experiments/operations"
```

### 可选：Thor 使用真实观测预热，不发动作

模型服务与机器人观测已就绪时使用。不经过会自动添加动作许可的 `md_wla_thor_live.sh`，
直接运行以下无动作入口。

通用模板：

```bash
cd '<Thor部署根>' &&
.venv-md_wla-bridge/bin/python -B tools/run_entry.py md_wla_thor_start.py \
  --bundle "$PWD/releases/<release名称>/bundle" --instruction '<任务指令>' \
  --duration-s 8 --accept-host-observed-diagnostic \
  --thor-address '<Thor数据面IPv4>' --robot-address '<G1数据面IPv4>'
```

具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco &&
.venv-md_wla-bridge/bin/python -B tools/run_entry.py md_wla_thor_start.py \
  --bundle "$PWD/releases/rv2-p42715-all-20e-16g-20261104-r2-standalone/bundle" \
  --instruction 'Pick up the white block and place it on the blue plate.' \
  --duration-s 8 --accept-host-observed-diagnostic \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164
```

## 环境恢复（Thor）

仅在首次部署或恢复环境时执行；日常启动不需要重建。两个环境的名称分别为
`.venv-md_wla-thor` 和 `.venv-md_wla-bridge`，不要混用连字符命名的其他目录。
冻结清单和匹配平台的 wheel 必须已就位，`--no-deps` 保留清单指定版本。

模型环境通用模板：

```bash
cd '<Thor部署根>' &&
uv venv --python '<系统Python绝对路径>' .venv-md_wla-thor &&
uv pip install --python .venv-md_wla-thor/bin/python --no-deps -r deploy/thor-runtime.txt \
  --find-links '<CUDA轮子目录>' --find-links '<本地轮子目录>' \
  --extra-index-url https://download.pytorch.org/whl/cu130 --index-strategy unsafe-best-match
```

模型环境具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco &&
uv venv --python /usr/bin/python3 .venv-md_wla-thor &&
uv pip install --python .venv-md_wla-thor/bin/python --no-deps -r deploy/thor-runtime.txt \
  --find-links wheels-cu13 --find-links wheels-r1 \
  --extra-index-url https://download.pytorch.org/whl/cu130 --index-strategy unsafe-best-match
```

Bridge 环境通用模板：

```bash
cd '<Thor部署根>' &&
uv venv --python '<系统Python绝对路径>' .venv-md_wla-bridge &&
uv pip install --python .venv-md_wla-bridge/bin/python --no-deps -r deploy/bridge-runtime.txt \
  --find-links '<本地轮子目录>' \
  --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
```

Bridge 环境具体示例：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco &&
uv venv --python /usr/bin/python3 .venv-md_wla-bridge &&
uv pip install --python .venv-md_wla-bridge/bin/python --no-deps -r deploy/bridge-runtime.txt \
  --find-links wheels-r1 \
  --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
```

工作站参考与部署环境的清单见 `deploy/environments/local-reference-runtime.txt`、`deploy/environments/local-deploy-runtime.txt`；清单所述部分本地来源物料已清理，限制见文件头与[本地归档索引](docs/archive_index.md)。

## 代码同步与校验（工作站）

先用 `--check` 只读核对；确认差异后去掉 `--check` 才同步。已有不同内容默认拒绝覆盖，
应先审阅差异，再按文件加 `--replace-file <文件名>`。工具只写目标 `tools/`，不替换模型或控制器。

Thor 通用模板：

```bash
cd '<工作站部署仓库>' &&
python3 src/md_wla_deploy_kit/sync_deployment.py --host thor \
  --ssh-alias '<Thor的SSH别名>' --target-root '<Thor部署根>' --check
```

Thor 具体示例：

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
python3 src/md_wla_deploy_kit/sync_deployment.py --host thor \
  --ssh-alias mondo-thor --target-root /home/nvidia/lsy/md_wla_depoly/g1_brainco --check
```

G1 通用模板：

```bash
cd '<工作站部署仓库>' &&
python3 src/md_wla_deploy_kit/sync_deployment.py --host robot \
  --ssh-alias '<G1的SSH别名>' --target-root '<G1部署根>' --check
```

G1 具体示例：

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
python3 src/md_wla_deploy_kit/sync_deployment.py --host robot \
  --ssh-alias mondo-g1-6514 --target-root /home/unitree/lsy/md_wla_deploy --check
```

若必须经过跳板机，加 `--jump <跳板SSH别名>`。`--check` 退出码 1 表示有差异；
实际同步后以 `tools/source-receipt.json` 核对代码身份。robot tools 同步包含 selector、health probe
以及两份**惰性** system/user unit 模板，但模板只落到 `tools/`，不会安装、daemon-reload、enable
或 start。viewer 静态文件、运行时和大载荷另行部署。新 feedback `capabilities` 是严格 v3 协议扩展，
与旧 strict validator **双向不兼容**，必须同时更新 G1 runtime 和 Thor 环境使用的
`sonic_contract.py`；只同步 tools 不足以启用通用执行器。`scripts/publish_hand_feedback_5561.py`
只是旧观测 producer，不能替代统一执行器或 health probe，也不得伪造 `direct_enable=true`。

## 验证

### 工作站本地回归

在已安装测试依赖的 Python 环境执行。`MD_WLA_JSON_INCLUDE` 指向包含 `nlohmann/json.hpp` 的目录；
本地测试与机器人实机验收是不同结果。

通用模板：

```bash
cd '<工作站部署仓库>' &&
MD_WLA_JSON_INCLUDE='<JSON头文件include目录>' python3 -B -m pytest tests -q -p no:cacheprovider
```

具体示例：

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
MD_WLA_JSON_INCLUDE=/home/sia_luo/miniconda3/include python3 -B -m pytest tests -q -p no:cacheprovider
```

### G1 无设备检查

仅在 G1 ARM64 环境执行，读取构建能力、验证 SONIC v1.1 配置、加载 encoder/decoder；
不构造控制器、不初始化 DDS、不打开串口。命令可能生成或读取 TensorRT 缓存。

通用模板：

```bash
cd '<G1部署根>' &&
assets/native-controller/g1_deploy_onnx_ref --md-wla-build-info &&
assets/native-controller/g1_deploy_onnx_ref --local-policy-contract-check \
  assets/sonic-v1_1/observation_config.yaml &&
assets/native-controller/g1_deploy_onnx_ref --local-policy-engine-check \
  assets/sonic-v1_1/model_decoder.onnx assets/sonic-v1_1/model_encoder.onnx
```

具体示例：

```bash
cd /home/unitree/lsy/md_wla_deploy &&
assets/native-controller/g1_deploy_onnx_ref --md-wla-build-info &&
assets/native-controller/g1_deploy_onnx_ref --local-policy-contract-check \
  assets/sonic-v1_1/observation_config.yaml &&
assets/native-controller/g1_deploy_onnx_ref --local-policy-engine-check \
  assets/sonic-v1_1/model_decoder.onnx assets/sonic-v1_1/model_encoder.onnx
```

相机与启动参数检查使用前面的 G1 `--dry-run`。通用手部候选的离线生成与核对（不连接实机、
不安装、不启动）使用：

```bash
cd '<工作站部署仓库>' &&
python3 -B src/md_wla_deploy_kit/revo2_unified_executor.py \
  --source-root '<干净的895d45a Revo2源码根>' --output-root '/tmp/revo2-unified-candidate'
python3 -B scripts/revo2_physical_agent_launcher.py --print-argv
python3 -B scripts/md_wla_hand_source.py --help
python3 -B scripts/md_wla_hand_health.py --help
```

生成器核对 G1 基线哈希，并按 lifecycle、controller-ID removal、unified patch 顺序生成未提交候选；
输出回执明确标注 candidate only。数据集真值回放和数据集观测推理见
[数据集动作回放](docs/md_wla_dataset_replay.md)，默认不发动作。

## 目录、归档与回退

| 路径 | 职责 |
| --- | --- |
| `scripts/` | 部署到两端 `tools/` 的入口与运行时模块 |
| `src/md_wla_deploy_kit/` | 工作站投递、同步、构建与迁移工具 |
| `tests/` | 本地回归，不随部署发布 |
| `assets/`、`native/`、`config/` | 来源固定的 SONIC 源码、原生扩展头文件、站点与来源配置 |
| `deploy/` | 冻结依赖、映射资产、部署回执与历史服务模板 |
| `runtime-deps/` | 本地依赖物料；部分历史回执已移至仓库外本地归档 |
| `releases/` | 本地已构建产物目录（本次清理后工作树中不存在；部署主机上的 `releases/` 不受影响） |
| `docs/` | 操作说明；已删除历史交接记录见 [本地归档索引](docs/archive_index.md) |
| `deploy/g1/` | 工作站迁移归档、恢复工具与历史回退快照；版本以归档自身 manifest 为准 |

主机侧 `tools/` 是代码副本，`assets/` / `releases/` 存载荷，`service/` 存锁和当前实例指针。
`experiments/` 存运行证据，**也包含当前模型服务的状态文件，运行期间不能整目录删除**。
清理历史记录前保留需要的部署、验收与回退证据。仓库本身不存 `experiments/`，一次性本地产物放 `/tmp`。

`deploy/g1/` 的大载荷、工具副本、证据和快照被 gitignore；仅克隆仓库得不到完整可运行归档。
迁移需核对并复制实际归档，不能假定它已包含最新现场安装。恢复说明见
[迁移归档](deploy/g1/README.md)。

2026-10-30 安装的上一版控制器保存在 G1
`assets/native-controller-rollback-20261030-pause-r1/`。回退前停止控制器并保留现有载荷，
按 [部署回执](deploy/logs/diagnose/native-v4-pause-renewal-20261030.json) 核对目标版本。
更早租约版本的控制器与 Python 入口必须配套恢复，见 [快照索引](deploy/g1/SNAPSHOTS.md)。

## 能力边界

| 边界 | 当前语义 |
| --- | --- |
| 远端 STOP | Thor 只停止发布，机器人停止由本地入口或硬件急停处理 |
| 身体发送端身份 | 原生 v4 token 没有 session key；交权后不校验发送端身份 |
| 身体反重放 | 不按报文序号或跨机时间戳防重放 |
| 身体 token 年龄 | 新 native 构建不按年龄自动回退；接管后使用最后 token，直到新 token 覆盖、显式暂停或其他停止条件 |
| 跨机时钟 | 身体接收端不使用；Thor 仍需要映射来配对观测，续期故障可间接导致断流 |

上述 hold-last 行为需要重新构建、安装新版 native 二进制；本次源码更新不代表现场已部署。
旧版仍按本地接收年龄回退（内置默认 500 ms，现有站点配置 1000 ms）。启动器保留该参数以兼容
旧版；新版对 `--token-max-age-ms` 仅解析并提示忽略，build-info 报告 `token_timeout_supported=false`。
新版本中 Thor 断流或退出不会仅因 token 变旧而切回本地；沿用 token 不等于固定关节姿态。
`p/P` 仍禁止 Thor token、保持实测手臂位置并让腿腰走本地策略；`[` 后必须收到新 token 才恢复。
`token_age_ms` 继续显示真实接收年龄，只作诊断；手部租约与独立故障停止处理不变。
身体侧入口检查结构与编译能力，不做运行期全量文件哈希验证；模型加载仍执行 bundle 完整性校验。

## 契约边界

- 本仓库支持两个训练契约：BrainCo psi/sonic10（`brainco.g1.bundle.v1`）与 Revo2 native
（独立包 `g1.revo2.bundle.v2`，兼容 legacy `g1.revo2.bundle.v1`；v2 不改变请求/响应 wire schema）。两者共享 canonical Action128/State64、50/30 步、4 帧历史与同两条机器人线路
（身体 = SONIC `pose` token64；手 = `revo2.command.v3` 归一化六通道，200 ms 租约），差别在手部语义
（关节弧度 + 标定矩阵 vs SDK 归一化 `[0,1]`）、归一化描述符、观测宽度（43 vs 41）与请求/响应 schema。
选择由 bundle 清单决定，调用方不应假设某一契约。
- 实时路径按契约分派：BrainCo 用 `md_wla.deploy.brainco` 的标定映射；Revo2 只接受用户确认过的
恒等手部映射（SDK 归一化六通道，无标定矩阵），观测由 `scripts/md_wla_revo2_live.py` 装配成
`raw_state41`，动作侧由同一入口把计划行作为 `revo2.command.v3` 目标发布给手部代理。
两个契约都不允许把一种手部语义套用到另一种上。
- Revo2 手部发送只要求**显式** `--permit-hand-actuation` 和当前有效计划行；不再要求身体许可、
身体控制租约或 `arm → enable` 前置。每个新目标行单发一次，不做 heartbeat 续发。
200 ms 是执行器从本机收到/出队有效命令起算的 cancel 租约，不是端到端包年龄或硬件停止期限；
到期后发起 cancel 并等待有界 SDK move/stop 调用。这不是物理保持或已停止保证，不发送零目标且不关闭串口。
`revo2.command.v3` 不携带 `controller_id`；命令身份使用 `session_id` 与单调 `seq`。
- 模型服务没有热切换接口：换 bundle 必须先 `stop` 再启动；
- `status` 只证明"加载与接口就绪"。物理控制、双手动作、时钟与任务效果都需要现场验收，
不能由一次加载或一次录制推理代替。

## 文档索引

当前运行：

- [切换 Thor 上的模型（使用方法）](docs/model_relay_to_thor.md) — 从训练 checkpoint 投递到 Thor 并打印启动命令，含续跑、回滚与故障排查
- [运行时数据流：从推理到电机](docs/md_wla_runtime_pipeline.md) — 每步的输入输出形状、单位与转换
- [正式控制器：SONIC 原生 protocol v4](docs/md_wla_native_v4_controller.md) — 权威操作说明
- [双机检查与分阶段启动](docs/md_wla_thor_robot_startup.md)
- [Revo2 手部命令链](docs/md_wla_revo2_hand_control.md)
- [模型切换说明](docs/model_switching.md)
- [软件停止（G1 Job61877 控制器）](docs/md_wla_software_stop.md)
- [只读 Web 监控页](docs/md_wla_web_viewer.md) — 身体/双手/相机/token 观测，无任何控制入口

部署与迁移：

- [跨仓库手部服务迁移交接](docs/revo2_unified_service_migration_handoff.md) — 供其他 agent 使用的新旧接口对照、替换步骤、验证清单与授权边界
- [部署链路分析](docs/md_wla_deployment_chain.md) — 代码/资产/环境/模型/执行五层，投递手段、验证与回退
- [迁移归档说明](deploy/g1/README.md)
- [现场操作步骤](deploy/g1/OPERATION.md)
- [回退快照索引](deploy/g1/SNAPSHOTS.md)

历史与交接（记录当时状态，不是当前启动指令）：

- [训练配置检查交接](docs/md_wla_training_config_check_handoff.md)
- [本地归档索引](docs/archive_index.md) — 已删除历史文档、回执与本地物料的仓库外位置及恢复边界
## Canonical source and deployment layout

Runtime implementation is authoritative under `src/md_wla_robot`, `src/md_wla_thor/{wla,gr00t}`, and `src/md_wla_common`. Stable board-side command names are thin wrappers from `entrypoints/g1` and `entrypoints/thor`; viewer frontend files are in `web/viewer`. Host delivery is selected only by `deploy/manifests/g1.json` and `deploy/manifests/thor.json`; sync materializes wrappers plus `tools/lib/` packages without recursively copying all source. Service templates and environment specifications/install helpers are in `deploy/services` and `deploy/environments`; the removed historical receipts are listed in `docs/archive_index.md`. Deployed `tools/*.py` command names remain the compatibility ABI. Offline verification does not imply hardware acceptance.

Offline manifest operations do not contact a host:

```bash
python src/md_wla_deploy_kit/sync_deployment.py --host robot --list
python src/md_wla_deploy_kit/sync_deployment.py --host thor --list
python src/md_wla_deploy_kit/sync_deployment.py --host robot --export /new/g1-code-package
python src/md_wla_deploy_kit/sync_deployment.py --host thor --export /new/thor-code-package
```

`--export` refuses an existing output and delegates build plus strict verification to `portable_deployment`; it contains only the manifest-selected code delivery candidate, not credentials, site configuration, models, runtime environments, or a complete recovery package. `--check` remains the read-only target comparison and requires an explicit absolute `--target-root` plus host transport options. Sync preflights the whole selected generation and writes nothing if any divergence, symlink ancestor, or stale temporary is refused.
