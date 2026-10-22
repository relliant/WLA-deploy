# md_wla：Thor + G1 部署仓库

> **当前发布：`md_wla-g1-controller-native-v4`。** 身体链路已现场验收（2026-10-21）：
> 操作者确认按 `[` 后 Thor protocol-v4 token 正常消费、机器人被成功驱动。
> 二进制 `a47055f5…`、5,772,176 字节，清单见 `deploy/g1/assets/native-controller/manifest.json`。
>
> 控制器用 SONIC 原生 `--input-type zmq` 消费 protocol v4 token；无 token 时回到本地静止参考
> 闭环持续运行，**无总时长限制、无 60 秒窗口、过期 token 只丢弃**。
>
> **验收范围：身体 token 交权与断流回退。** 双手实际动作、`o`/`O` 停止、长时间运行、
> 跨机迁移均未验证，不得据本次结论视为通过。
>
> 权威操作说明：[docs/md_wla_native_v4_controller.md](docs/md_wla_native_v4_controller.md)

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
| `assets/`                   | 被代码引用的不可变载荷（当前只有 `agx-sonic-source-20261012-r1/`，带 `promotion.json` 记录来源、时间与逐文件 SHA-256）                                              |
| `deploy/`                   | 环境冻结清单（`thor-runtime.txt`、`bridge-runtime.txt`、`local-*-runtime.txt`）与部署资产（手部映射 JSON）                                                        |
| `runtime-deps/`、`releases/` | 轮子集与已构建产物                                                                                                                                    |
| `config/`、`native/`         | site / source-lock 配置与原生头文件                                                                                                                  |
| `docs/`                     | 操作说明与命名约定（不放实验数据）                                                                                                                            |
| `deploy/g1/`                | 工作站迁移归档：正式控制器与模型、`tools/` 副本、验收证据、回退快照、安装与恢复脚本（大载荷不入库）                                                          |
| `deploy/g1/snapshots/`      | 改造前的只读回退快照（`pre-native-v4-20261021/`），含 r17d/r18 的冻结证据                                                                                   |


**本仓库不保留** `experiments/`, 一次性产物写到 `/tmp` ；

主机侧布局（Thor `/home/nvidia/lsy/md_wla_depoly/g1_brainco`，机器人 `/home/unitree/lsy/md_wla_deploy`）：


| 路径             | 作用                                                          |
| -------------- | ----------------------------------------------------------- |
| `tools/`       | 唯一代码副本，由同步工具按 SHA-256 写入，并留 `source-receipt.json`           |
| `assets/`      | 不可变载荷（`native-controller/`、`sonic/`、`runs/` 等） |
| `service/`     | 可变运行状态：启动锁、`current-run.json`                               |
| `experiments/` | 纯运行证据，可随时整目录删除                                              |




## 快速开始

机器人身体控制器。前台交互式终端，先确认可靠支撑与硬件急停在位：

```bash
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/md_wla_robot_session.py --enable-hands --thor-address 192.168.123.222
```

入口先查相机帧、启动手部代理、再进入前台控制器。现场动作顺序：

1. 机器人终端按 `]`：ramp 到默认站姿并进入 CONTROL，确认机器人站稳。
2. Thor 终端出现 `BODY_STREAM_PUBLISHING` 后，机器人终端按一次 `[` 交权。
3. 状态行出现 `source=thor_token` 且 `token_age_ms` 为个位数，说明 token 正在被消费。
4. Thor 终端输入 `arm`，确认接受后再输入 `enable`。**如果启动时加了
   `--auto-hand-sequence`，第 3、4 步由发送器自动完成**，不需要输入。

`]` 之前身体由本地静止参考闭环控制，可以一直站着；按 `[` 之后才消费 Thor token。
没有新 token 时身体自动回到本地参考闭环，**不会停机**。

地址来源：`--thor-address` 优先取 `deploy/site.json`（当前 `192.168.123.222`），
代码里的兜底常量是 `192.168.103.188`。**Thor 侧必须使用同一地址**，否则 5556/5560 连不上。

`--body-control-run-id` 默认 `20261015000000000000000000000000`，与手部代理共用，日常不用传。

从其他终端停止（`o`/`O` 是软件停止，硬件急停另算）：

```bash
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/stop_native.py stop \
  --binary assets/native-controller/g1_deploy_onnx_ref
```

**Thor 终端的 `STOP` 不停止机器人**，它只停止发布。停机器人只有机器人本地 `o`/`O` 与硬件急停。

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

### Thor：前台入口

模型、两个 permit 与手部 controller id 都固定在脚本里，脚本自己激活环境，从任何目录都能调用：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
bash tools/md_wla_thor_live.sh 'Pick up the white block and place it on the blue plate.' 0 \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164
```

- 时长 `0` 表示持续运行（脚本默认值），给正数则在到点后正常结束。
- `--thor-address` 决定 Thor 在哪个地址绑身体 token（5556）与手部命令（5560），
  必须等于机器人侧的 `--thor-address`。
- `--robot-address` 决定 Thor 从哪读相机（5555）、身体观测（5557）、手部反馈（5561）。
- 观测租约 `--observation-lease-ms` 默认 500 ms，用于容忍链路突发到达；传 200 恢复原契约。
  理由与代价见 [双机启动说明](docs/md_wla_thor_robot_startup.md) 的“观测租约”小节。

### 免手动 arm/enable

加 `--auto-hand-sequence`，身体心跳变成 `enabled` 之后发送器自己按代理反馈的已确认模式推进
`arm` → `enable`，操作者不需要在 Thor 终端输入任何东西：

```bash
bash tools/md_wla_thor_live.sh '<本次任务指令>' 0 \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164 \
  --auto-hand-sequence
```

日志会打印 `hand arm: automatic (agent accepted_mode=disarm)` 随后
`hand enable: automatic (agent accepted_mode=arm, target_source=plan_row)`。

- `target_source=plan_row` 表示手部目标来自模型计划行（抓取任务正常路径）。
- 若某次 `enable` 时正好没有可用计划行（token 间隙），发送器**跳过并重试**，不会中断；
  它每 200 ms 重试一次，等下一行到达。
- 如果操作者在 Thor 终端手动输入 `disarm`/`hold`，自动推进立即让位，不会覆盖操作者意图。

需要在没有 Thor 动作时也能使能（例如单独试手），再加上 `--enable-at-measured-hold`：
`enable` 的目标改取手部反馈里的当前实测位置，不产生动作。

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

同步工具按 SHA-256 逐文件核对**代码副本**（这是工作站的搬运手段，不是运行期校验）：
目标内容不同时拒绝覆盖（除非显式 `--replace`），只写目标 `tools/`，并留下 `source-receipt.json`。
`--check` 只读核对，退出码 1 表示存在差异。

同步只覆盖代码，不传模型、二进制、运行时或 `deploy/g1` 归档；那些走归档与
`install-native-v4.sh`。

## 如何验证

本地回归（不需要机器人；`MD_WLA_JSON_INCLUDE` 指向含 `nlohmann/json.hpp` 的目录）：

```bash
MD_WLA_JSON_INCLUDE=/path/to/include python3 -B -m pytest tests -q -p no:cacheprovider
```

当前基线 295 passed / 1 skipped。跳过项是需要从机器人取回完整手部源码的校验。

机器人上的无设备检查（都不构造控制器、不初始化 DDS、不打开串口）：

```bash
# 二进制身份；aarch64，只能在 G1 上跑
assets/native-controller/g1_deploy_onnx_ref --md-wla-build-info
# 只加载 encoder/decoder 与 CUDA graph
assets/native-controller/g1_deploy_onnx_ref --local-policy-engine-check \
  assets/sonic/model_decoder.onnx assets/sonic/model_encoder.onnx
# 相机帧 + 手部代理 argv + 完整 native argv，不启动任何进程
python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run
```

`--dry-run` 出现 `Verified dry-run argv:` 才代表 `--local-policy-validate-argv` 通过；
该行会打印完整 argv，可逐项核对 `--input-type zmq`、`--token-max-age-ms`、`--enable-hands`。

## 归档、发布与回退

工作站归档在 `deploy/g1/`：正式控制器与模型、`tools/`/`thor-tools/` 副本、验收证据、
回退快照，以及 `install-native-v4.sh`（安装）与 `restore.py`（迁移恢复）。

- 发布清单：`deploy/g1/assets/native-controller/manifest.json`
- 验收记录：`deploy/g1/evidence/native-v4/ACCEPTANCE.md`
- **归档的 `assets/`、`tools/`、`evidence/`、`snapshots/` 被 gitignore**，克隆仓库得不到可运行的
  归档；迁移必须复制整个 `deploy/g1/` 目录（或另打 tarball）。

回退时控制器与入口必须**成对**替换，否则参数名对不上：机器人侧
`assets/native-controller-rollback-20261021/`（改造前 r18，`bf6dc4ee…`）配归档里
`deploy/g1/snapshots/pre-native-v4-20261021/tools/`。完整步骤见该快照的 `README.md`。

## 能力边界

这条 wire 上有四条能力是**刻意没有**的，使用时必须知道：

| 缺失 | 后果 |
| --- | --- |
| 远端 STOP | Thor 终端的 `STOP` 只停止发布，不动机器人；停止只能靠机器人本地 `o`/`O` 与硬件急停 |
| 会话身份 | 没有 session key，任何能连 5556 并按 protocol v4 发包的进程都能驱动身体 |
| 反重放 | 不做序号/时间防重放，重复包会被当作新动作 |
| 跨机时钟 | 身体只用本地接收时间判断 token 新鲜度（默认 500 ms） |

另外这条链路**不做运行期 SHA-256 或 Git 校验**：入口只检查结构（存在、非符号链接、在部署根内、
二进制可执行）与编译期能力（build-info、无参数校验）。这能挡住装错版本，但不提供字节级防篡改证明。

"保持不动"是闭环跟踪静止参考姿态，不是冻结关节；参考是默认站姿，从大幅伸手姿态回退会主动动作。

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

当前运行：

- [正式控制器：SONIC 原生 protocol v4](docs/md_wla_native_v4_controller.md) — 权威操作说明
- [双机检查与分阶段启动](docs/md_wla_thor_robot_startup.md)
- [Revo2 手部命令链](docs/md_wla_revo2_hand_control.md)
- [模型切换说明](docs/model_switching.md)
- [软件停止（G1 Job61877 控制器）](docs/md_wla_software_stop.md)
- [只读 Web 监控页](docs/md_wla_web_viewer.md) — 身体/双手/相机/token 观测，无任何控制入口

部署与迁移：

- [迁移归档说明](deploy/g1/README.md)
- [现场操作步骤](deploy/g1/OPERATION.md)
- [回退快照索引](deploy/g1/SNAPSHOTS.md)

历史与交接（记录当时状态，不是当前启动指令）：

- [租约 guard 版本实现记录](docs/md_wla_controller.md)
- [手部状态交接](docs/hand_status_handoff.md)
- [部署交接](docs/md_wla_brainco_deployment_handoff.md)
- [训练配置检查交接](docs/md_wla_training_config_check_handoff.md)
- [命名与目录约定](docs/md_wla_naming_map.md)
- [清理记录](docs/cleanup_log.md)
