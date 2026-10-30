# 更换 Thor 上的兼容模型

## 当前现场记录（2026-10-30）

- 模型推理服务改为**前台命令行进程**，不再由 systemd 管理。`md_wla-thor.service` 已
  `stop` + `disable`（单元文件保留），开机不会自启，18077 端口由人起的进程独占。
- 供服务的 release 由 relay 工具的回执 `experiments/relay-<stamp>/deployment.json` 的
  `service.start` 决定；换模型即换这条命令里的 `--bundle`。
- 以下是 2026-10-29 那次切换的归档记录（当时走 systemd），保留用于追溯：
  `md_wla-thor.service` 曾切换至 `releases/md_wla-revo2-job76385-step1000/bundle`。
- 原始检查点：`/home/sia_luo/Project/mondo_wla/checkpoints/job76385/step-1000`，未改写。
- Bundle ID：`db086fa2fd2cf54c62566648a8cc5f147bd40283f92a51b5f15b4a5f7c9713ec`。
- 训练来源声明：`3be53ba45d695e53b2d1c1c31e4c8cd07d47b9c4`；源码一致性由用户确认，非独立核验。
- 部署仓库基础 commit：`d75f112a2fb2e564e0d6849fcbba07557d65cbcd`；未提交修改及新增兼容模块保存在
  Thor `experiments/job76385-step1000-20261029/deployment-source.patch`，受管脚本哈希见 `tools/source-receipt.json`。
- 复用 `releases/md_wla-revo2-job65887-step2200/backbone`，旧 job65887 模型包保留用于回退。
- 用户明确批准缺少 episode 来源列表；systemd 配置将许可限定到统计哈希
  `68e76ad46b633525bca62ed56247457f5b084fd52055baf75de992e7e3a01628`。
- 全包文件 SHA-256 与严格权重加载通过；本地 Thor ops / sync 测试为 324 passed、1 skipped。
- 首个冷请求返回时计划已过期，原门禁正常拒绝；预热后录制检查通过，锚点至接收约 467 ms。
  后续 status 为 `model_loaded=true`、`interface_ready=true`、`recorded_inference_checked=true`。
- 成功报告：Thor 部署根下
  `experiments/job76385-step1000-20261029/20261029T081438.376541Z-recorded-smoke.json`；
  最终状态：同目录 `20261029T081548.051443Z-status.json`。失败的冷请求证据同目录保留。
- 本次运行：`experiments/service/20261029T080617.174012Z-692e6841aa334de4af81d4fe1cc20077/`。
- 仅推理服务与录制诊断，零机器人命令；不代表数值对齐或实机任务验收。
- 按用户授权，仅删除 Thor 上 job65921/step2200、job61877/step55000 的
  `bundle/model.safetensors`，合计约 41 GiB；保留其余资产及本地原始检查点，未清理 NAS。

以下章节中 2026-10-15 的入口交付状态为历史说明，以本节及现场状态记录为准。

## 训练源码 dirty 的检查点（按身份放行）

部署链默认拒绝 `revisions.json` 里 `source_dirty` 不为 `false` 的检查点：导出（`finalize_bundle`）、
Thor 加载（`md_wla` 的 `BundleContract.from_assets`）和客户端选择（`wla_model_selection`）三处
各自独立拒绝。这条门保护的是「部署实现与训练实现一致」，不能用改 `revisions.json` 的方式绕开——
那会把训练来源本身改成假话。

训练侧交付的某些检查点确实来自 dirty 工作树（`run_manifest.json` 只记录
`dirty_summary=["source_tree_sha256=…"]`，无法还原被改文件）。这类检查点需要操作者显式放行，
做法与既有的缺失 episode 元数据许可同构：**按身份放行，不改任何资产**。

放行的令牌是**五份部署资产**（`resolved_config`、`revisions`、`codec`、`normalization`、
`fingerprints`）的 SHA-256，也就是 `BundleContract` 用来给契约编号的那个值。它同时覆盖训练来源、
backbone、codec、数据混合与归一化，因此只对这一份检查点生效；换成另一个 step、另一个跑批或
改一个统计量都会失配。包内的 `revisions.json` 仍然写 `source_dirty: true`，部署产物不说谎。

```bash
# 在 Thor 上：服务、md_wla_thor_ops.py 和所有客户端进程都要看到同一个值
export MD_WLA_ALLOW_DIRTY_REVO2_SOURCE=<五份部署资产的 SHA-256>
```

注意三点：

- 变量缺失、格式不是 64 位十六进制、或与当前包身份不符时，仍然按原样拒绝，报错信息不变。
- 只对 Revo2 契约生效，BrainCo 包永不使用该许可。
- 它只解除「训练源 dirty」这一条拒绝。配置、codec、指纹、统计自哈希、bundle 全量 SHA-256、
  strict tensor loading 全部照旧执行；启动记录在 `compatibility_overrides.dirty_revo2_training_source_asset_identity`
  里留下这次放行，便于事后区分「正常 clean-source 启动」和「按身份放行的启动」。

导出侧用 `src/md_wla_deploy_kit/export_thor_revo2_bundle.py`：它先校验给定令牌与本检查点资产身份
一致（不一致会在读 20 GiB 权重之前失败），再调用未修改的 `md_wla` 导出器，因此
`adapter_source`/`adapter_dirty` 仍然如实描述导出实现。

`md_wla_thor_live.sh` 已把当前放行值写在文件里（与该脚本内的 actuation permits 同级），
并用 `${MD_WLA_ALLOW_DIRTY_REVO2_SOURCE:-…}` 允许逐次覆盖。

## 这次改造提供什么

模型服务和客户端通过显式模型路径选择 checkpoint。相同结构、相同输入输出约定的模型可以使用同一套代码、Python 环境和通信端口，不再要求模型来自 Job 61877。

模型服务仍提供本机 HTTP 接口 `127.0.0.1:18077`，机器人控制仍使用原来的 ZMQ 地址、主题和消息格式。换模型不用换 ZMQ 端口，不要求重新交换机器人控制 session，也不用改双手 USB 路径或坐标映射。

本次修改是本地代码交付，没有发布到 Thor，没有停止或重启现场服务。下文命令用于新代码发布到 Thor 的共享 `tools` 目录之后；脚本及其同目录依赖应作为同一代码版本发布，不按模型复制整套代码。

## 需要准备的两个路径

- `--bundle`：部署模型包目录。它包含 `bundle.json`、模型权重、模型配置、归一化参数和处理器文件。这里传部署模型包，不是训练 checkpoint 的分片目录。
- `--model-path`：加载模型需要的本地 backbone 目录。兼容模型可以共享已经准备好的同版本 backbone。

模型身份由所选 `bundle.json` 计算，训练来源从包内读取。用户无需额外维护一个 job 白名单，也无需手工传哈希。模型包内部的配置、归一化及文件完整性仍会检查，权重仍由现有加载器严格加载。

## 一步到位：从训练 checkpoint 直接换模型（OSS 中转）

不想手工下载 checkpoint、本地导出、再想办法挪到 Thor 时，用 OSS 中转把整条 L4 链路走完：

```bash
python3 src/md_wla_deploy_kit/relay_model_to_thor.py \
  --checkpoint /data/nas_ray/home/allen.he/md_wla_revo2_runs/<run>/checkpoints/step-540 \
  --release-name md_wla-revo2-job76639-step540 \
  --thor-root /home/nvidia/lsy/md_wla_depoly/g1_brainco
```

它在 h100 上用 NAS 本地内容导出 bundle、走内网端点上传 OSS，Thor 走公网端点拉取并逐文件校验，
然后写回执 `experiments/relay-<stamp>/deployment.json`，里面给出 `service.start` / `service.stop`
两条命令。**它不启动、不重启、不停止模型进程**：照 `service.start` 在 Thor 上人工前台起进程即可。
完整使用方法、参数速查、故障排查见 [切换 Thor 上的模型（使用方法）](model_relay_to_thor.md)。

下面的手工流程仍然有效，用于调试、离线或需要逐步核对模型的场合。

## 启动模型服务

以下命令在 Thor 上执行。替换 `BUNDLE` 和 `BACKBONE` 为实际路径。启动器使用现有模型环境，不安装或升级依赖。

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-thor/bin/activate
BUNDLE=/absolute/path/to/model-A/bundle
BACKBONE=/absolute/path/to/shared/backbone

python tools/launch_thor_model_service.py \
  --root "$PWD" --bundle "$BUNDLE" --model-path "$BACKBONE"
```

服务在前台运行。加载完成时会输出 `state: model_loaded`；启动器输出的 `launch_requested` 只表示启动已请求。模型和 backbone 路径会写入本次运行记录。

端口 `18077` 已被占用时，新入口明确报错，不会自动停止已有进程。当前旧模型服务仍在运行时，先由操作者结束依赖它的动作发送，再通过它原有的管理方式停止旧模型服务；本次代码不会替你执行这个切换。

服务只加载模型和提供推理接口，不连接机器人命令端口，也不启动身体或双手服务。

服务实现由所选 bundle 的清单决定：`brainco.g1.bundle.v1` 走 BrainCo psi/sonic10 契约，
`g1.revo2.bundle.v1` 走 Revo2 native 契约（SDK 归一化六通道手部）。两者共用同一套身体与手部件线路、
同一 Euler4/FP32 噪声推理与同一 30 步计划窗口，因此客户端只需按契约使用对应的请求/响应 schema 与
观测宽度（43 或 41）——这些字段由 `tools/wla_model_selection.py` 的契约表给出，不要在客户端写死。

实时路径同样按契约分派：BrainCo 使用标定映射；Revo2 只接受用户确认的恒等手部映射，
观测由 `tools/md_wla_revo2_live.py` 装配 `raw_state41`，动作侧把计划行发布为
`revo2.command.v3`（见 [Revo2 手部命令链](md_wla_revo2_hand_control.md)）。
两个契约都不允许把一种手部语义套用到另一种上；缺身份、缺反馈或越界数值仍然拒绝而不是填零。

## 查看实际加载的模型

在另一个 Thor 终端中执行，`BUNDLE` 使用正在运行的模型路径：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-thor/bin/activate
BUNDLE=/absolute/path/to/model-A/bundle

python tools/md_wla_thor_ops.py status \
  --root "$PWD" --bundle "$BUNDLE" --output "$PWD/experiments/operations"
```

`--output` 必须是一个**已存在**的目录：工具不创建目录，每次调用在那里写一个 `<UTC时间戳>-<命令>.json`，失败记录同样保留，也不覆盖同名报告。本节的命令只适用于新入口写入的 `service/current-run.json`（schema `wla.deploy.thor_model_service_launch.v1`）；现场旧 r2 服务的指针是另一个 schema，会得到明确的拒绝而不是猜测结果。

旧版 Revo2 检查点若仅缺少归一化描述中的 `train_source_episode_ids`，经操作者明确确认后，
可在导出、启动与客户端检查的环境中设置
`MD_WLA_ALLOW_MISSING_REVO2_EPISODES=<normalization.json 内的 statistics_hash>`。
许可只匹配该完整 SHA-256，不接受通用 `1`；未设置时仍严格拒绝缺字段的检查点。
原始资产和模型身份不改写，统计自哈希、其余字段、权重完整性与 strict tensor loading 仍检查。
启动记录的 `compatibility_overrides` 保存本次许可；这不表示缺失的 episode 来源已经验证。
直接调用已安装的 `md_wla` 加载器时不会自动启用此兼容层，服务应通过本仓库启动器运行。
`md_wla_thor_ops.py` 和其他客户端进程也需要显式导出同一环境变量。

这个检查工具按传入的模型工作。输出中：

- `selection` 和 `receipt` 给出本次实际模型身份和训练来源。
- `model_loaded: true`、`interface_ready: true` 表示模型加载完成且接口可用。
- `recorded_inference_checked` 表示这个服务实例是否通过下面的录制输入检查。刚加载完成时为 `false`，不表示加载失败。

普通服务启动和状态检查不再读取 61877 的历史数值报告或误差接受文件。模型加载、一次推理成功、数值一致性及实机任务结果是不同结果，旧模型的实验结论不会转移到新模型。

## 用录制输入检查推理

准备一份现有格式的录制输入 JSON，放在 Thor 部署根的持久目录 `assets/inputs/` 下（`experiments/` 是可随时整目录删除的运行证据）。明确传入输入文件，不再默认读取 61877 的录制样本：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-thor/bin/activate
BUNDLE=/absolute/path/to/model-A/bundle

python tools/md_wla_thor_ops.py recorded-smoke \
  --root "$PWD" --bundle "$BUNDLE" --request assets/inputs/recorded-request.json \
  --output "$PWD/experiments/operations"
```

检查使用原始图像、状态、任务文字和噪声设置构造所选模型的请求。模型身份按新选择填写，原始文件不改写；录制输入的时间平移仅用于本次诊断。程序保存本次请求和响应，只捕获动作数据，不发送机器人动作。

成功后，本服务实例的 `recorded_inference_checked` 为 `true`。具体输入必须与模型的任务和观测约定兼容；程序会检查输入历史和返回动作的格式、身份及有效期。

## 更换和回退

第一版是在没有动作发送时重启模型，不是运行中的热换权重。切换顺序：

1. 结束当前动作发送，丢弃待执行的旧模型动作。
2. 停止当前模型服务。
3. 用新 `--bundle` 路径启动，兼容时沿用原来的 `--model-path`。
4. 查看模型状态，执行录制输入检查。
5. 使用同一模型包路径运行客户端，按现有身体控制流程开始后续操作。

停止由新入口启动的模型服务：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-thor/bin/activate
BUNDLE=/absolute/path/to/model-A/bundle

python tools/md_wla_thor_ops.py stop \
  --root "$PWD" --bundle "$BUNDLE" --output "$PWD/experiments/operations"
```

停止指令绑定记录中的进程身份，只向该模型进程请求正常退出。它不是身体或双手的停止指令。前台启动时，也可以在该终端按 `Ctrl+C` 请求退出。

回退时恢复旧模型包路径，重新启动并检查即可，不修改 Python 文件。保留旧模型包，不覆盖其权重或历史报告。

换模型会清空模型进程的内部状态，客户端也要清掉旧响应和动作缓存。这与更换控制 session ID 无关。现有控制器的消息序号检查和失联保护保持原样，已超时的控制器仍按其原有现场启动流程处理，不自动续跑。

## 客户端与常驻配置

`md_wla_plan_bridge.py`、`md_wla_stream_runtime.py`、`md_wla_live_control.py` 的模型检查入口都需要显式 `--bundle`。使用 site 配置的入口同时检查 site 内的 bundle 与这个选择一致。Thor 实时观测入口 `md_wla_thor_start.py` 也使用 `--bundle`，不再固定读取旧模型目录；它仍默认只观察和推理，不发送动作。

各程序沿用原来的其他参数和现场运行要求，`--help` 可查看完整命令。所有使用本机模型服务的客户端应与服务选择同一个模型包，避免用模型 A 的归一化资产构造模型 B 的输入。

**模型服务不再用 systemd 常驻。** 2026-10-30 起改为前台命令行进程：在专用终端跑
`tools/launch_thor_model_service.py`，日志直接可见，`Ctrl+C` 或 `md_wla_thor_ops.py stop` 停止，
开机不会自启。现场的两个单元（`md-wla-brainco-approved-r2.service`、`md_wla-thor.service`）
均已 `stop` + `disable`，单元文件保留只作回退查阅；仓库里的
`deploy/md_wla-thor.service` 与 `src/md_wla_deploy_kit/thor-model.service.example`
同样只作历史参考，不要把 `enable` 加回去。这样换模型只需停掉当前进程、用新的 `--bundle`
重起一份，不会出现「重启后悄悄起了旧模型」的情况；身体、双手、相机和 ZMQ 接口不随之改动
（见 [双机启动说明](md_wla_thor_robot_startup.md) §4）。

本次服务记录和日志位于 `experiments/service/<运行ID>/`，操作及推理检查报告按 `--output` 写到操作者指定的目录（每次一个 `<UTC时间戳>-<命令>.json`）。`service/current-run.json` 是当前启动记录的指针，不是推理成功标志。
