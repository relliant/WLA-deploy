# md_wla：Thor + G1 部署仓库

> **2026-10-21 身体链路已现场验收并发布：SONIC 原生 ZMQ + protocol v4。**
> 发布名 `md_wla-g1-controller-native-v4`，二进制 `a47055f5…`（5,772,176 字节）。
> 操作者确认按 `[` 后 Thor token 正常消费、机器人被成功驱动。
> 日常启动：机器人 `python3 -B tools/md_wla_robot_session.py --enable-hands`；
> Thor `bash tools/md_wla_thor_live.sh '<任务指令>' 0 --thor-address <ip> --robot-address <ip>`。
> **当前操作以 [正式控制器说明](docs/md_wla_native_v4_controller.md) 为准。**
> 迁移存档位于 `deploy/g1/`，已包含该二进制（`a47055f5…`）；发布清单
> `assets/native-controller/manifest.json`，验收记录 `evidence/native-v4/ACCEPTANCE.md`。
>
> **本次验收只覆盖身体 token 交权。** 双手实际动作、断流回退、`o`/`O` 停止与长时间运行
> 尚未验证，不得据此次结论视为通过。
> 这条 wire 上没有远端 STOP、会话身份、反重放与跨机时钟；停止只有机器人本地 `o`/`O` 与硬件急停。
>
> 下列 r13–r18 状态段和旧入口示例是开发历史，不是当前正式启动指令。

> **2026-10-19 部署状态：** r13 的站立保持、实测关节到位门和平滑交权，以及手部执行确认竞争修复已部署。
> 代码/构建回归通过，重启后的双手与 r13 联合未使能验证通过；物理站立保持与交权仍待现场验收。
> 修复后的关节收敛提示仍不是物理平衡证明。当前状态与现场验收步骤见
> [r13 修复说明](docs/md_wla_r13_standing_and_hand_fix.md)。
>
> **2026-10-20 后续修复：** r13 现场启动仍出现授权阶段提前退出；r14 分阶段启动修复已完成
> 本地回归（238 passed、1 skipped）、机器人编译和无设备构建信息检查。默认入口仍为 r13，
> r14 临时候选的现场启动授权通过，但站立收敛超时退出，未交权；右手另有串口通信故障。
> r15 写入返回值修正与站立进度诊断已通过本地回归（239 passed、1 skipped）、机器人完整编译、
> build-info 与启动 dry-run；现场仍阻尼不动，SDK 接受写入但存在最长 498 ms 空档，最终传输超时。
> 未交权，默认入口未切换，暂停同条件动作复测，先排查时间窗/传输连续性和右手测量故障。
> 进度与验证边界见 [r14/r15 启动诊断](docs/md_wla_r14_startup_sequence.md)。
>
> **当前修复候选 r16c：** 本地站姿授权已与模型租约分离；运动故障后保留身体观测与状态心跳，
> 不自动重使能、不执行过期模型动作；实际写入前再次校验新鲜度，失败交权按键不积压。
> 243 项本地回归通过、1 项跳过，机器人编译与无设备检查通过；旧 r16b 启动命令已撤回。
> 掉电重启后已恢复同字节 r16c 并提升至 `assets/native-controller-20261020-r16c/`，运行不再依赖 `/tmp`。
> **最新现场验收失败：** 连续 7500 次 SDK 写入、最大间隔 2 ms，但固定 PD 姿态未收敛，15 秒后阻尼停止。
> 当前 decoder-only 入口没有运行原 SONIC 的本地 IDLE 策略闭环；暂停复用 r16c 运动测试命令。
> 默认入口仍为 r13，原版路径对照与模型资产缺口见
> [r16 本地授权说明](docs/md_wla_r16_local_authority.md)。
>
> **2026-10-21 已冻结站立基线 r17d：** 操作者确认本地 encoder+decoder 正常站立，精确源码、
> 二进制和运行证据保存在 `releases/native-standing-r17d/`，机器人持久资产与本地入口保持不变。
> 已清理 11 个未引用机器人旧控制器资产和 19 个本地旧候选，并删除冻结后冗余的 r17d 临时构建树；
> r13 因旧通用入口仍引用而保留，模型/环境/运行证据不动，NAS 未操作。
> **独立 Thor 身体接入候选 r18：** 先本地站立，再由 `[` 显式交权；不自动接管，不使能双手。
> 257 项回归通过、1 项跳过，持久构建、两引擎及完整 argv dry-run 通过；Thor 录制推理首次过期、
> 有界复测通过，均零动作。实时交权尚待现场验收。
> [本地站立基线](docs/md_wla_r17_local_policy.md) · [Thor 接入、边界与回退](docs/md_wla_r18_thor_handover.md)。

> **2026-10-21 正式链路切换：SONIC 原生 ZMQ + protocol v4。** 身体控制器改用 SONIC 自己的
> `--input-type zmq` 与 protocol v4 token 输入，不再有自造的 `sonic_thor` 输入类型。缺 token 时
> 控制器回到本地静止参考闭环并持续运行：**没有总时长限制，没有 60 秒验证窗口，过期 token 只丢弃**。
> 手部 enabled 心跳改为"有一次新鲜的成功 DDS 写入"，因此站立完成后即可测双手，无需先跑 Thor 动作。
> 代价是这条 wire 上没有远端 STOP、会话身份、反重放与跨机时钟，停止只剩机器人本地 `o/O` 与
> 硬件急停；新链路也不做运行期 SHA-256 或 Git 校验。详见
> [正式控制器说明](docs/md_wla_native_v4_controller.md)。
> 改造前的可回退快照保存在 `deploy/g1/snapshots/pre-native-v4-20261021/`（索引
> [deploy/g1/SNAPSHOTS.md](deploy/g1/SNAPSHOTS.md)）。**二进制必须在机器人上重新编译后才能部署。**

本仓库是 WLA 模型在 Thor + G1 上的**部署侧**代码：模型服务的启动与只读检查、身体控制器的
前台入口、现场操作与校验工具，以及从训练 checkpoint 导出可部署 bundle 的流程。

模型结构、训练契约与 checkpoint 代码在训练仓库（`mondo_wla`）；本仓库只通过已安装 `md_wla` 包的
`md_wla.deploy.*` 接口使用它们，不在本仓库内复制训练代码。

## 目录职责


| 路径                          | 作用                                                                                                                                           |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `scripts/`                  | 人执行的入口 + 必须随主机扁平发布的运行时模块（`run_entry.py`、身体/Thor 入口、模型服务 launcher/runner、`md_wla_thor_ops.py`、`stop_native.py`、选包模块 `wla_model_selection.py`） |
| `tests/`                    | 本地回归测试（`tests/thor_ops/` 覆盖 `scripts/` 入口与契约表，`tests/deploy_kit/` 覆盖 `src/md_wla_deploy_kit/` 工具）；不随部署发布                                     |
| `src/md_wla_deploy_kit/`    | 工作站工具：代码同步、原生候选生成/构建/部署/观察、证据比对、可移植打包、依赖轮子恢复，以及它们的测试与 systemd 模板                                                                             |
| `assets/`                   | 被代码引用的不可变载荷，每个目录带 `promotion.json`（来源、时间、逐文件 SHA-256）                                                                                        |
| `deploy/`                   | 环境冻结清单（`thor-runtime.txt`、`bridge-runtime.txt`、`local-*-runtime.txt`）与部署资产（手部映射 JSON）                                                        |
| `runtime-deps/`、`releases/` | 轮子集与已构建产物                                                                                                                                    |
| `config/`、`native/`         | site / source-lock 配置与原生头文件                                                                                                                  |
| `docs/`                     | 操作说明与命名约定（不放实验数据）                                                                                                                            |


**本仓库不保留** `experiments/`, 一次性产物写到 `/tmp` ；

主机侧布局（Thor `/home/nvidia/lsy/md_wla_depoly/g1_brainco`，机器人 `/home/unitree/lsy/md_wla_deploy`）：


| 路径             | 作用                                                          |
| -------------- | ----------------------------------------------------------- |
| `tools/`       | 唯一代码副本，由同步工具按 SHA-256 写入，并留 `source-receipt.json`           |
| `assets/`      | 不可变载荷（`native-controller-…/`、`decoder-engine-…/`、`inputs/`） |
| `service/`     | 可变运行状态：启动锁、`current-run.json`                               |
| `experiments/` | 纯运行证据，可随时整目录删除                                              |




## 快速开始

机器人身体控制器（现场、必须交互式前台终端）：

```bash
cd /home/unitree/lsy/md_wla_deploy
source .venv-native/bin/activate
python tools/md_wla_robot_start.py --permit-controller-start
python tools/md_wla_robot_start.py --permit-controller-start --thor-address 192.168.123.222

# 日常只跑这一条：相机检查 → 手部代理 → 前台控制器（无需 --permit-controller-start）
python tools/md_wla_robot_session.py --thor-address 192.168.103.188
```

`--body-control-run-id` 的默认值是 `20261015000000000000000000000000`（控制器与手部代理必须一致的那个
钉住值），所以日常不用再传；换一个 run id 时用同一个参数覆盖。`--thor-address` 默认是无线地址
`192.168.103.188`，只有换有线数据面时才需要显式指定。

从其他终端停止该控制器（显式给出二进制路径）：

```bash
cd /home/unitree/lsy/md_wla_deploy
source .venv-native/bin/activate
python tools/stop_native.py stop \
  --binary assets/native-controller-20261019-r13/g1_deploy_onnx_ref
```

机器人侧入口只用标准库（Python ≥ 3.8），激活哪个环境只影响解释器来源。

### Thor：模型服务（常驻用 systemd，前台调试用下面的命令）

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-thor/bin/activate
python tools/launch_thor_model_service.py --root "$PWD" \
  --bundle releases/md_wla-revo2-job65887-step2200/bundle \
  --model-path releases/md_wla-revo2-job65887-step2200/backbone
```



### Thor：只读检查与录制输入推理

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-thor/bin/activate
python tools/md_wla_thor_ops.py status --root "$PWD" \
  --bundle releases/md_wla-revo2-job65887-step2200/bundle --output "$PWD/experiments/operations"
python tools/md_wla_thor_ops.py recorded-smoke --root "$PWD" \
  --bundle releases/md_wla-revo2-job65887-step2200/bundle \
  --request assets/inputs/recorded-request.json --output "$PWD/experiments/operations"
```



### Thor：真实观测、不发动作的预热入口

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-bridge/bin/activate
python tools/run_entry.py md_wla_thor_start.py \
  --instruction 'Collect the plates into the dishwasher.' --duration-s 8 --accept-host-observed-diagnostic
```

`run_entry.py` 只是把 `tools/` 加入导入路径后转交同名脚本，方便从部署根目录直接运行。

### Thor: 前台入口

```bash
日常只用这条短入口：模型、两个 permit 与手部 controller id 都固定在脚本里，它会自己激活环境，
从任何目录都能调用；指令之后可以跟时长和需要覆盖的参数：

```bash
bash /home/nvidia/lsy/md_wla_depoly/g1_brainco/tools/md_wla_thor_live.sh \
  'Pick up the white block and place it on the blue plate.'            # 默认 110 秒
bash tools/md_wla_thor_live.sh '<指令>' 60 --observation-lease-ms 200   # 临时改时长/租约
```

观测租约（`--observation-lease-ms`）**部署默认 500 ms**，用来容忍机器人-Thor 链路上的突发到达；
传 `200` 恢复接收端原契约。放宽的理由、测量数据与代价见
[双机启动说明](docs/md_wla_thor_robot_startup.md) 的“观测租约”小节。

等价的完整写法（排查或要显式给每个参数时）：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-bridge/bin/activate
python tools/run_entry.py md_wla_thor_start.py \
  --bundle releases/md_wla-revo2-job65887-step2200/bundle \
  --instruction "Pick up the white block and place it on the blue plate." \
  --duration-s 115 --accept-host-observed-diagnostic \
  --permit-body-actuation --permit-hand-actuation \
  --hand-controller-id pico-revo2-policy-r1
```

在一个能交互的终端里，之后就在这个终端敲 `arm`/`enable`）

 完整门槛、硬件前置与现场步骤见 [双机启动说明](docs/md_wla_thor_robot_startup.md)，
换模型流程见 [模型切换说明](docs/model_switching.md)。

## 环境

Thor 的两个环境由 uv 从冻结清单重建：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
uv venv --python /usr/bin/python3 .venv-md_wla-thor
source .venv-md_wla-thor/bin/activate
uv pip install --no-deps -r deploy/thor-runtime.txt \
  --find-links wheels-cu13 --find-links wheels-r1 \
  --extra-index-url https://download.pytorch.org/whl/cu130 --index-strategy unsafe-best-match
```

`wheels-cu13/` 放 CUDA 相关的 `nvidia-*`/`torch`/`torchvision` 轮子（慢链路下用可续传的
`curl -C -` 取一次即可），`wheels-r1/` 放自建与本地轮子（含 `md_wla` 本身）。工作站两个环境
`.venv-md_wla-reference`、`.venv-md_wla-deploy` 同理，清单见 `deploy/local-reference-runtime.txt`
与 `deploy/local-deploy-runtime.txt`。

## 代码同步与校验

```bash
cd /home/sia_luo/Project/md_wla_brainco
python3 src/md_wla_deploy_kit/sync_deployment.py --host thor  --target-root /home/nvidia/lsy/md_wla_depoly/g1_brainco
python3 src/md_wla_deploy_kit/sync_deployment.py --host robot --target-root /home/unitree/lsy/md_wla_deploy --jump mondo-thor
```

按 SHA-256 逐文件校验，目标内容不同时拒绝覆盖（除非显式 `--replace`），只写目标 `tools/`，
并在那里留一个 `source-receipt.json`（仓库 commit + 每个文件哈希）。`--check` 只读核对，
退出码 1 表示存在差异。

## 契约边界

- 本仓库支持两个训练契约：BrainCo psi/sonic10（`brainco.g1.bundle.v1`）与 Revo2 native
（`g1.revo2.bundle.v1`）。两者共享 canonical Action128/State64、50/30 步、4 帧历史与同两条机器人线路
（身体 = SONIC `pose` token64；手 = `revo2.command.v3` 归一化六通道，200 ms 租约），差别在手部语义
（关节弧度 + 标定矩阵 vs SDK 归一化 `[0,1]`）、归一化描述符、观测宽度（43 vs 41）与请求/响应 schema。
选择由 bundle 清单决定，调用方不应假设某一契约。
- 实时路径按契约分派：BrainCo 用 `md_wla.deploy.brainco` 的标定映射；Revo2 只接受用户确认过的
恒等手部映射（SDK 归一化六通道，无标定矩阵），观测由 `scripts/md_wla_revo2_live.py` 装配成
`raw_state41`，动作侧由同一入口把计划行作为 `revo2.command.v3` 目标发布给手部代理。
两个契约都不允许把一种手部语义套用到另一种上。
- Revo2 的手部动作只在**显式** `--permit-hand-actuation`、并且操作者先输入 `arm` 再输入 `enable`
之后才发送；发送端持有 200 ms 租约心跳，停止或失联时手部代理会自行回到 disarm。
`--hand-controller-id` 必须等于手部代理启动日志里的 `controller_id`，两侧不一致时命令会被拒绝。
- 模型服务没有热切换接口：换 bundle 必须先 `stop` 再启动；
- `status` 只证明"加载与接口就绪"。物理控制、双手动作、时钟与任务效果都需要现场验收，
不能由一次加载或一次录制推理代替。



## 文档索引

- [双机检查与分阶段启动](docs/md_wla_thor_robot_startup.md)
- [模型切换说明](docs/model_switching.md)
- [正式控制器：SONIC 原生 protocol v4](docs/md_wla_native_v4_controller.md)
- [Revo2 手部命令链](docs/md_wla_revo2_hand_control.md)
- [命名与目录约定](docs/md_wla_naming_map.md)
- [手部状态交接](docs/hand_status_handoff.md)
- [软件停止（G1 Job61877 控制器）](docs/md_wla_software_stop.md)
- [清理记录](docs/cleanup_log.md)
