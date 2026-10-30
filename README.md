# md_wla：Thor + G1 部署仓库

> **正式发布名：`md_wla-g1-controller-native-v4`，控制器 profile：`native_v4`。**
> 历史身体链路验收（2026-10-21）：操作者确认按 `[` 后 Thor protocol-v4 token 正常消费、
> 机器人被成功驱动；当时二进制为 `a47055f5…`、5,772,176 字节。
> 新遥测构建已部署到最终路径 `assets/native-controller/g1_deploy_onnx_ref`，5,777,120 字节，不另起发布名；
> SHA-256：`b5ce53a4655783365d1fb4352e1f54b8581dc1f4f14349e70e6c630e6f8917e9`。
> **新二进制尚未物理验收**，不能沿用历史哈希或物理验收结论；字节身份应与本次构建、部署回执核对。
>
> 控制器用 SONIC 原生 `--input-type zmq` 消费 protocol v4 token；无 token 时回到本地静止参考
> 闭环持续运行，**无总时长限制、无 60 秒窗口、过期 token 只丢弃**。
>
> **历史验收范围：身体 token 交权与断流回退。** 双手实际动作、`o`/`O` 停止、长时间运行、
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
| `src/md_wla_deploy_kit/`    | 工作站工具：代码同步、模型 OSS 中转投递、原生候选生成/构建/部署/观察、证据比对、可移植打包、依赖轮子恢复，以及它们的测试与 systemd 模板                                                                 |
| `assets/`                   | 被代码引用的不可变载荷（当前只有 `agx-sonic-source-20261012-r1/`，带 `promotion.json` 记录来源、时间与逐文件 SHA-256）                                                     |
| `deploy/`                   | 环境冻结清单（`thor-runtime.txt`、`bridge-runtime.txt`、`local-*-runtime.txt`）与部署资产（手部映射 JSON）                                                        |
| `runtime-deps/`、`releases/` | 轮子集与已构建产物                                                                                                                                    |
| `config/`、`native/`         | site / source-lock 配置与原生头文件                                                                                                                  |
| `docs/`                     | 操作说明与命名约定（不放实验数据）                                                                                                                            |
| `deploy/g1/`                | 工作站迁移归档：正式控制器与模型、`tools/` 副本、验收证据、回退快照、安装与恢复脚本（大载荷不入库）                                                                                       |
| `deploy/g1/snapshots/`      | 改造前的只读回退快照（`pre-native-v4-20261021/`），含 r17d/r18 的冻结证据                                                                                       |


**本仓库不保留** `experiments/`, 一次性产物写到 `/tmp` ；

主机侧布局（Thor `/home/nvidia/lsy/md_wla_depoly/g1_brainco`，机器人 `/home/unitree/lsy/md_wla_deploy`）：


| 路径             | 作用                                                |
| -------------- | ------------------------------------------------- |
| `tools/`       | 唯一代码副本，由同步工具按 SHA-256 写入，并留 `source-receipt.json` |
| `assets/`      | 不可变载荷（`native-controller/`、`sonic/`、`runs/` 等）    |
| `service/`     | 可变运行状态：启动锁、`current-run.json`                     |
| `experiments/` | 纯运行证据，可随时整目录删除                                    |




## 切换模型（最常用）

日常换模型只需要**一个 checkpoint 路径**。一条命令走完 h100 导出 → OSS 中转 → Thor 拉取校验 →
打印启用命令，回执留在 Thor `experiments/relay-<stamp>/deployment.json`。

模型推理服务是**前台进程**：工具不启动、不重启、不停止它，也不写 systemd 单元。跑完照回执里的
`service.start` 在 Thor 上人工起进程，Ctrl+C 停；`md_wla-thor.service` 已 `stop` + `disable`（文件保留）。

```bash
cd /home/sia_luo/Project/md_wla_brainco
python3 src/md_wla_deploy_kit/relay_model_to_thor.py \
  --checkpoint /data/nas_ray/home/allen.he/md_wla_revo2_runs/<run>/checkpoints/step-540 \
  --release-name md_wla-revo2-job76639-step540 \
  --thor-root /home/nvidia/lsy/md_wla_depoly/g1_brainco
```


| 场景                                     | 加什么参数                                                            |
| -------------------------------------- | ---------------------------------------------------------------- |
| 模型进程已在跑、想复核这个 release                  | 原命令加 `--verify-only --smoke`（只校验 + 录制输入推理，不重跑 22G；`--checkpoint` 仍必填） |
| 拉取成功但报 `Missing/escaping bundle asset` | `--repair-release`（只补缺失文件）                                       |
| 上次中途断了                                 | 原命令重跑（源码同步幂等，导出/上传/下载都会续）                                        |
| checkpoint 声明脏训练源码                     | `--allow-dirty-training-source <64位资产身份>`（不传时工具会把它打印出来）          |
| 切回旧模型                                  | Ctrl+C 停当前进程，用旧 release 的 `service.start` 再起一次                   |
| 先看它会做什么                                | `--dry-run`                                                      |


两条硬前提：Thor 剩余空间 ≥ bundle×1.02+0.5G；h100 上的 OSS 凭证文件可读写。
完整使用方法、参数速查、故障排查见
[切换 Thor 上的模型（使用方法）](docs/model_relay_to_thor.md)。

## 快速开始

> **本轮部署成功：Thor 与机器人最终二进制均已核验，但有线控制网络尚未恢复，不能启动硬件。**
> Thor 代码 26/26 与 viewer 静态文件核对通过；模型推理服务改为**前台命令行进程**（不再开机自启），
> 真实 recorded-smoke 已通过。旧 `md-wla-brainco-approved-r2.service` 与 `md_wla-thor.service`
> 均已停止并禁用（单元文件保留），发送器已按批准手动停止。
> 通过机器人 Wi-Fi 管理地址 `192.168.103.74` 完成重建与最终路径安装，机器人工具 10/10 一致；
> build-info 确认 `body_targets_telemetry=true`，`$ORIGIN/lib` 及无设备引擎检查通过
> （decoder 994 / encoder 1762 / token 64，零电机命令）。
> 机器人会话 `--enable-hands --thor-address 192.168.123.222 --dry-run` 已通过相机身份检查，
> 并输出 `Verified dry-run argv:`；仅预检，没有启动控制。
> **本轮未启动机器人动作，新二进制未物理验收。** 代码与引擎通过不等于控制网络或现场安全已就绪。

以下按 **（可选）换模型 → 模型服务就绪 → 机器人预检与前台会话 →** `]` **站立 → Thor 发送 →** `[` **交权**
执行。部署与只读检查本身不自动启动机器人动作；实际动作必须由现场操作者确认安全后触发。
有线数据面：Thor `192.168.123.222`，机器人 `192.168.123.164`。两端的 `--thor-address` 必须一致。
部署根的 `depoly` 是 Thor 上的实际拼写，不要改名。

**启动硬件前的硬门：先恢复有线控制网络。** 本次发现 Thor 到 `192.168.123.164` 的路由
错误地经 `192.168.103.1`，缺少预期有线直连路由；机器人 `eth1` 已 UP，地址为
`192.168.123.164`，并非该接口未启用。须确认 Thor 的 `192.168.123.222`
已绑定在正确接口、到机器人的路由走正确有线接口且双向可达，才可继续机器人启动与动作步骤。
可先在 Thor 用 `ip -br address`、`ip route get 192.168.123.164` 只读核对；路由仍经
`192.168.103.1` 时停止。Wi-Fi 管理 SSH 可达仅证明可部署，**不会自动修复、绑定或回退控制网络**；
以下命令也不会自动切换地址。若要改用其他数据面，必须显式配置并重新核对两端全部观测与命令地址。

### 0. 换模型（可选；不换模型直接跳到第 1 步）

在工作站跑一条命令，把 checkpoint 投到 Thor 并打印启动命令。它**不启动、不重启、不停止模型进程**，
也不写 systemd 单元：

```bash
cd /home/sia_luo/Project/md_wla_brainco
python3 src/md_wla_deploy_kit/relay_model_to_thor.py \
  --checkpoint /data/nas_ray/home/allen.he/md_wla_revo2_runs/<run>/checkpoints/step-540 \
  --release-name md_wla-revo2-job76639-step540 \
  --thor-root /home/nvidia/lsy/md_wla_depoly/g1_brainco
```

成功时终端打印 `**************done*****************`，随后给出两条命令
（`[relay] start the model process ...` 与 `stop it with ...`），与 Thor 回执
`experiments/relay-<stamp>/deployment.json` 里的 `service.start` / `service.stop` 完全一致。

**下次换模型时，把第 1 步的启动命令整体换成打印出来的 `service.start`**——它已经带上该 bundle
需要的 `MD_WLA_ALLOW_MISSING_REVO2_EPISODES` / `MD_WLA_ALLOW_DIRTY_REVO2_SOURCE`，不要手工拼。
发送端也要换：见第 3 步的 `MD_WLA_BUNDLE`。

高级用法（`--verify-only --smoke` 复核、`--repair-release` 补文件、断点续跑、故障排查）见
[切换 Thor 上的模型（使用方法）](docs/model_relay_to_thor.md)。

### 1. Thor：先确认模型服务就绪

模型服务是**前台命令行进程**，由操作者在一个专用终端里启动，日志直接可见，Ctrl+C 停止。
`md_wla-thor.service` 已 `stop` + `disable`（文件保留，便于回退查阅），不要重新 `enable`，
也不要同时跑两份模型服务。

起进程前先确认 18077 没人占，再用指定 bundle 的 `status` 判断接口就绪：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
# 当前要服务的 release / backbone：换模型时只改这两行
BUNDLE=$PWD/releases/md_wla-revo2-job76639-step540/bundle
BACKBONE=$PWD/releases/md_wla-revo2-job65887-step2200/backbone
echo "serving: $BUNDLE"
ss -ltnp | grep 18077 || echo "port 18077 is free"
python tools/md_wla_thor_ops.py status --root "$PWD" \
  --bundle "$BUNDLE" --output "$PWD/experiments/operations"
```

启动（前台，日志在本终端；`MD_WLA_ALLOW_*` 两条许可按 checkpoint 身份需要时再加前缀）：

```bash
MD_WLA_CANONICAL_BODY_DIAGNOSTICS=1 \
  .venv-md_wla-thor/bin/python -B tools/launch_thor_model_service.py \
  --root "$PWD" --bundle "$BUNDLE" --model-path "$BACKBONE" \
  --python "$PWD/.venv-md_wla-thor/bin/python"
```

换模型的完整命令（含 `MD_WLA_ALLOW_MISSING_REVO2_EPISODES` / `MD_WLA_ALLOW_DIRTY_REVO2_SOURCE`
是否需要）由 relay 工具打印，见 [切换 Thor 上的模型](docs/model_relay_to_thor.md)。
模型服务本身不发机器人动作。

停止这个进程：在该终端按 `Ctrl+C`，或另开终端用 relay 打印的 `stop it with ...` 那条
（即 `tools/md_wla_thor_ops.py stop`）。**换模型必须先停旧的再起新的**：旧进程持
`service/launcher.lock`，新进程在锁未释放时会拒绝启动。

`MD_WLA_CANONICAL_BODY_DIAGNOSTICS=1` 是可选的原始 canonical 诊断开关，默认关闭。
以后调整时，要在进程自己的启动命令里设置并重起该进程，
只在发送器终端 `export` 不会改变已运行的模型。
重起后先做只读推理，确认响应含 `canonical_body` 且 `status=ok`；缺失表示该次服务没有提供此能力，
不能用解码关节或实测值冒充。此诊断不改变模型输出或执行路径。

本轮真实录制输入推理已通过（首次冷启动请求过期后重试）：`canonical_body.status=ok`，
原始切片形状 `[50][29]`，`active_mask` 合计为 0；`model_and_device_copy_ns=345323036`。
这证明服务实际返回了诊断，不证明 inactive 槽位具有关节语义，也不证明机器人执行或任务效果。

动作前可选录制输入 smoke（只推理，不使用当前机器人观测、不打开串口、不发动作）：

```bash
python tools/md_wla_thor_ops.py recorded-smoke --root "$PWD" \
  --bundle "$BUNDLE" --request assets/inputs/recorded-request.json \
  --output "$PWD/experiments/operations"
```



### 2. 机器人：预检后启动前台会话

先确认可靠支撑与硬件急停在位。只读预检不会启动控制器或手部代理：

```bash
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/md_wla_robot_session.py --enable-hands \
  --thor-address 192.168.123.222 --dry-run
```

有线网络门与预检均通过后，在**保持打开的交互式机器人终端**执行：

```bash
python3 -B tools/md_wla_robot_session.py --enable-hands --thor-address 192.168.123.222
```

入口先查相机帧，启动并等待手部代理就绪，再进入前台身体控制器。
`]` **才开始 ramp 到默认站姿并进入 CONTROL；不要把按键前的等待状态当成站立保持。**
现场确认安全后按 `]`，确认站稳，再启动下一步的 Thor 发送器。

机器人前台会话管理自己的控制器与手部代理子进程，**关闭该终端会结束其子进程**；
不要把它当作后台常驻服务。机器人入口只用标准库（Python ≥ 3.8）。
`--body-control-run-id` 默认 `20261015000000000000000000000000`，与手部代理共用，日常不用传。

### 3. Thor：启动发送器与只读 viewer

稳定入口固定 bundle、两个动作许可与手部 controller id，并自行激活 bridge 环境。
以下命令会建立动作发布链路，只能在现场准备完成后执行：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
bash tools/md_wla_thor_live.sh '<本次任务指令>' 0 \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164 \
  --auto-hand-sequence --viewer
```

- `0` 表示持续运行，不是零动作；正数表示发送器运行时限。
- 发送端 bundle 默认 `releases/md_wla-revo2-job76639-step540/bundle`；换模型时用
`MD_WLA_BUNDLE=releases/<release>/bundle bash tools/md_wla_thor_live.sh ...` 覆盖，不必改脚本。
回执里的 `sender_bundle_environment` 正是这一条，保证发送端与服务端用同一个 release。
- Thor 出现 `BODY_STREAM_PUBLISHING` 后，操作者在**机器人终端手动按一次** `[`，才交权给 Thor token。
该发布提示不证明接收端已执行；确认机器人状态为 `source=thor_token`，并核对 token 新鲜度。
- `--auto-hand-sequence` **仅自动推进手部** `arm` **→** `enable`**，绝不替代身体的** `]` **或** `[`**。**
不加该参数时，在 Thor 终端依次手动输入 `arm`、确认接受后输入 `enable`。
`disarm`/`hold` 会让自动推进让位；无计划行时自动 enable 等待下一行，不会拿空目标使能。
- `--thor-address` 决定身体 token（5556）与手部命令（5560）的绑定地址；
`--robot-address` 决定相机（5555）、身体观测（5557）、手部反馈（5561）的来源。
- 观测租约 `--observation-lease-ms` 默认 500 ms；传 200 恢复原契约，理由与代价见
[双机启动说明](docs/md_wla_thor_robot_startup.md) 的“观测租约”小节。

打开只读监控页 [http://192.168.103.188:19077](http://192.168.103.188:19077)。**只看实测数据不需要按** `[`，
不要为了让 viewer 出图而交权。身体三路分别是 **native 解码目标、最终 DDS 写入目标、实测关节**，
不能互相代替；canonical 原始诊断另列，其 inactive 槽位不是关节弧度或控制目标。
查看 [只读 Web 监控页](docs/md_wla_web_viewer.md) 了解可用性与字段解释。

已按 `]` 进入 CONTROL 后，无 token 时由本地静止参考闭环保持；交权后 token 过期或断流也回到
本地参考，**不会因此停机**。这不是冻结关节，从其他姿态回退会主动动作。

### 4. 停止：机器人必须单独处理

**Thor 终端的** `STOP` **只停止发布，不停止机器人。** 机器人终端 `o`/`O` 是软件停止，
硬件急停另算；结束机器人前台会话会清理它的子进程。需要从机器人另一终端请求软件停止时：

```bash
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/stop_native.py stop \
  --binary assets/native-controller/g1_deploy_onnx_ref
```



### 可选：真实观测、不发动作的预热

模型服务与机器人观测已就绪时，可在启动动作发送器前运行以下命令；不传两个动作许可，
所以不发身体或手部动作。它不是实机动作验收：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
source .venv-md_wla-bridge/bin/activate
python tools/run_entry.py md_wla_thor_start.py \
  --bundle "$BUNDLE" \
  --instruction '<本次任务指令>' --duration-s 8 --accept-host-observed-diagnostic \
  --thor-address 192.168.123.222 --robot-address 192.168.123.164
```

`run_entry.py` 只是把 `tools/` 加入导入路径后转交同名脚本，方便从部署根目录直接运行。

完整门槛、硬件前置与现场步骤见 [正式控制器说明](docs/md_wla_native_v4_controller.md)，
换模型的一条命令见 [切换 Thor 上的模型（使用方法）](docs/model_relay_to_thor.md)，
手工步骤与契约细节见 [模型切换说明](docs/model_switching.md)。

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
python3 src/md_wla_deploy_kit/sync_deployment.py --host robot --target-root /home/unitree/lsy/md_wla_deploy \
  --jump mondo-thor --ssh-alias unitree@192.168.103.74
```

同步工具按 SHA-256 逐文件核对**代码副本**（这是工作站的搬运手段，不是运行期校验）：
目标内容不同时拒绝覆盖（除非显式 `--replace`），只写目标 `tools/`，并留下 `source-receipt.json`。
`--check` 只读核对，退出码 1 表示存在差异。

同步只覆盖代码，不传模型、二进制、运行时或 `deploy/g1` 归档；那些走归档与
`install-native-v4.sh`。
模型推理服务不再由 systemd 管理：`deploy/md_wla-thor.service` 仅作历史参考（现场已
`stop` + `disable`，文件保留）。日常用 `tools/launch_thor_model_service.py` 前台启动。
部署回执在 [deploy/native-v4-deployment.json](deploy/native-v4-deployment.json)。

## 如何验证

本地回归（不需要机器人；`MD_WLA_JSON_INCLUDE` 指向含 `nlohmann/json.hpp` 的目录）：

```bash
MD_WLA_JSON_INCLUDE=/path/to/include python3 -B -m pytest tests -q -p no:cacheprovider
```

本轮新增的数据集回放测试为 28 项，全部通过。全量回归随工作区其他未提交改动变化，
以实际运行为准；这是本地测试结果，不是新遥测构建的远端部署回执或物理动作验收。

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

用数据集动作验证这条链路（真值回放、数据集观测驱动真实模型、默认不发动作）见
[数据集动作回放](docs/md_wla_dataset_replay.md)。

## 归档、发布与回退

工作站归档在 `deploy/g1/`：正式控制器与模型、`tools/`/`thor-tools/` 副本、验收证据、
回退快照，以及 `install-native-v4.sh`（安装）与 `restore.py`（迁移恢复）。

- 发布清单：`deploy/g1/assets/native-controller/manifest.json`
- 验收记录：`deploy/g1/evidence/native-v4/ACCEPTANCE.md`
- **归档的** `assets/`**、**`tools/`**、**`evidence/`**、**`snapshots/` **被 gitignore**，克隆仓库得不到可运行的
归档；迁移必须复制整个 `deploy/g1/` 目录（或另打 tarball）。

本次上一版 native_v4 二进制保留在机器人
`assets/native-controller-rollback-20261026/`，新旧均使用正式入口；旧版缺失的可选
目标遥测会显示 unavailable。回退前须停止控制器，保留现有载荷，不覆盖备份。

更早租约版本回退时控制器与入口必须**成对**替换，否则参数名对不上：机器人侧
`assets/native-controller-rollback-20261021/`（改造前 r18，`bf6dc4ee…`）配归档里
`deploy/g1/snapshots/pre-native-v4-20261021/tools/`。完整步骤见该快照的 `README.md`。

## 能力边界

这条 wire 上有四条能力是**刻意没有**的，使用时必须知道：


| 缺失      | 后果                                                  |
| ------- | --------------------------------------------------- |
| 远端 STOP | Thor 终端的 `STOP` 只停止发布，不动机器人；机器人软件停止须走本地入口，硬件急停另算    |
| 会话身份    | 没有 session key，任何能连 5556 并按 protocol v4 发包的进程都能驱动身体 |
| 反重放     | 不做序号/时间防重放，重复包会被当作新动作                               |
| 跨机时钟    | 身体只用本地接收时间判断 token 新鲜度（默认 500 ms）                   |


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
- Revo2 的手部动作只在**显式** `--permit-hand-actuation`、并且按序完成 `arm` → `enable`
之后才发送；该顺序可由操作者输入，或显式选择 `--auto-hand-sequence` 自动推进。
发送端持有 200 ms 租约心跳，停止或失联时手部代理会自行回到 disarm。
`--hand-controller-id` 必须等于手部代理启动日志里的 `controller_id`，两侧不一致时命令会被拒绝。
- 模型服务没有热切换接口：换 bundle 必须先 `stop` 再启动；
- `status` 只证明"加载与接口就绪"。物理控制、双手动作、时钟与任务效果都需要现场验收，
不能由一次加载或一次录制推理代替。



## 文档索引

当前运行：

- [切换 Thor 上的模型（使用方法）](docs/model_relay_to_thor.md) — 一条命令从训练 checkpoint 到服务就绪，含续跑、回滚与故障排查
- [运行时数据流：从推理到电机](docs/md_wla_runtime_pipeline.md) — 每步的输入输出形状、单位与转换
- [正式控制器：SONIC 原生 protocol v4](docs/md_wla_native_v4_controller.md) — 权威操作说明
- [双机检查与分阶段启动](docs/md_wla_thor_robot_startup.md)
- [Revo2 手部命令链](docs/md_wla_revo2_hand_control.md)
- [模型切换说明](docs/model_switching.md)
- [软件停止（G1 Job61877 控制器）](docs/md_wla_software_stop.md)
- [只读 Web 监控页](docs/md_wla_web_viewer.md) — 身体/双手/相机/token 观测，无任何控制入口

部署与迁移：

- [部署链路分析](docs/md_wla_deployment_chain.md) — 代码/资产/环境/模型/执行五层，投递手段、验证与回退
- [迁移归档说明](deploy/g1/README.md)
- [现场操作步骤](deploy/g1/OPERATION.md)
- [回退快照索引](deploy/g1/SNAPSHOTS.md)

历史与交接（记录当时状态，不是当前启动指令）：

- [租约 guard 版本实现记录](docs/md_wla_controller.md)
- [手部状态交接](docs/hand_status_handoff.md)
- [部署交接](docs/md_wla_brainco_deployment_handoff.md)
- [训练配置检查交接](docs/md_wla_training_config_check_handoff.md)
- [清理记录](docs/cleanup_log.md)
