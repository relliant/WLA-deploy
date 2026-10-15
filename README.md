# md_wla：Thor + G1 部署仓库

本仓库是 WLA 模型在 Thor + G1 上的**部署侧**代码：模型服务的启动与只读检查、身体控制器的
前台入口、现场操作与校验工具，以及从训练 checkpoint 导出可部署 bundle 的流程。

模型结构、训练契约与 checkpoint 代码在训练仓库（`mondo_wla`）；本仓库只通过已安装 `md_wla` 包的
`md_wla.deploy.*` 接口使用它们，不在本仓库内复制训练代码。

## 目录职责

| 路径 | 作用 |
| --- | --- |
| `scripts/` | 人执行的入口 + 必须随主机扁平发布的运行时模块（`run_entry.py`、身体/Thor 入口、模型服务 launcher/runner、`md_wla_thor_ops.py`、`stop_native.py`、选包模块 `wla_model_selection.py`） |
| `src/md_wla_deploy_kit/` | 工作站工具：代码同步、原生候选生成/构建/部署/观察、证据比对、可移植打包、依赖轮子恢复，以及它们的测试与 systemd 模板 |
| `assets/` | 被代码引用的不可变载荷，每个目录带 `promotion.json`（来源、时间、逐文件 SHA-256） |
| `deploy/` | 环境冻结清单（`thor-runtime.txt`、`bridge-runtime.txt`、`local-*-runtime.txt`）与部署资产（手部映射 JSON） |
| `runtime-deps/`、`releases/` | 轮子集与已构建产物 |
| `config/`、`native/` | site / source-lock 配置与原生头文件 |
| `docs/` | 操作说明与命名约定（不放实验数据） |

**本仓库不保留 `experiments/`**：一次性产物写到 `/tmp` 或工作区之外；运行与构建证据留在两台主机上。

主机侧布局（Thor `/home/nvidia/lsy/md_wla_depoly/g1_brainco`，机器人 `/home/unitree/lsy/md_wla_deploy`）：

| 路径 | 作用 |
| --- | --- |
| `tools/` | 唯一代码副本，由同步工具按 SHA-256 写入，并留 `source-receipt.json` |
| `assets/` | 不可变载荷（`native-controller-…/`、`decoder-engine-…/`、`inputs/`） |
| `service/` | 可变运行状态：启动锁、`current-run.json` |
| `experiments/` | 纯运行证据，可随时整目录删除 |

## 快速开始

机器人身体控制器（现场、必须交互式前台终端）：

```bash
/usr/bin/python3 -I -B "$ROOT/tools/md_wla_robot_start.py" --permit-controller-start
```

从其他终端停止该控制器（显式给出二进制路径）：

```bash
/usr/bin/python3 -I -B "$ROOT/tools/stop_native.py" stop \
  --binary "$ROOT/assets/native-controller-20261014-r1/g1_deploy_onnx_ref"
```

Thor 真实观测、不发动作的预热入口：

```bash
"$ROOT/.venv-md_wla-bridge/bin/python" -I -B "$ROOT/tools/run_entry.py" md_wla_thor_start.py \
  --instruction 'Collect the plates into the dishwasher.' --duration-s 8 --accept-host-observed-diagnostic
```

模型服务与检查（`--output` 必须是一个已存在的目录）：

```bash
"$ROOT/.venv-md_wla-thor/bin/python" -I -B "$ROOT/tools/launch_thor_model_service.py" \
  --root "$ROOT" --bundle "$BUNDLE" --model-path "$BACKBONE"
/usr/bin/python3 -I -B "$ROOT/tools/md_wla_thor_ops.py" status \
  --root "$ROOT" --bundle "$BUNDLE" --output "$ROOT/experiments/operations"
```

完整门槛、硬件前置与现场步骤见 [双机启动说明](docs/md_wla_thor_robot_startup.md)，换模型流程见
[模型切换说明](docs/model_switching.md)。

## 环境

Thor 的两个环境由 uv 从冻结清单重建：

```bash
uv venv --python /usr/bin/python3 .venv-md_wla-thor
uv pip install --python .venv-md_wla-thor/bin/python --no-deps -r deploy/thor-runtime.txt \
  --find-links wheels-cu13 --find-links wheels-r1 \
  --extra-index-url https://download.pytorch.org/whl/cu130 --index-strategy unsafe-best-match
```

`wheels-cu13/` 放 CUDA 相关的 `nvidia-*`/`torch`/`torchvision` 轮子（慢链路下用可续传的
`curl -C -` 取一次即可），`wheels-r1/` 放自建与本地轮子（含 `md_wla` 本身）。工作站两个环境
`.venv-md_wla-reference`、`.venv-md_wla-deploy` 同理，清单见 `deploy/local-reference-runtime.txt`
与 `deploy/local-deploy-runtime.txt`。

## 代码同步与校验

```bash
python3 src/md_wla_deploy_kit/sync_deployment.py --host thor  --target-root /home/nvidia/lsy/md_wla_depoly/g1_brainco
python3 src/md_wla_deploy_kit/sync_deployment.py --host robot --target-root /home/unitree/lsy/md_wla_deploy --jump mondo-thor
```

按 SHA-256 逐文件校验，目标内容不同时拒绝覆盖（除非显式 `--replace`），只写目标 `tools/`，
并在那里留一个 `source-receipt.json`（仓库 commit + 每个文件哈希）。`--check` 只读核对，
退出码 1 表示存在差异。

## 契约边界（先读这一段）

- 本仓库支持两个训练契约：BrainCo psi/sonic10（`brainco.g1.bundle.v1`）与 Revo2 native
  （`g1.revo2.bundle.v1`）。两者共享 canonical Action128/State64、50/30 步、4 帧历史与同两条机器人线路
  （身体 = SONIC `pose` token64；手 = `revo2.command.v3` 归一化六通道，200 ms 租约），差别在手部语义
  （关节弧度 + 标定矩阵 vs SDK 归一化 `[0,1]`）、归一化描述符、观测宽度（43 vs 41）与请求/响应 schema。
  选择由 bundle 清单决定，调用方不应假设某一契约。
- **live 路径目前只实现 brainco 契约**：Revo2 的 `raw_state41` 现场装配与 site 语义尚未实现，
  `md_wla_stream_runtime.ShadowSource` 会明确拒绝，而不是用 BrainCo 语义顶替。
- 模型服务没有热切换接口：换 bundle 必须先 `stop` 再启动；`recorded-smoke` 需要一份录制请求
  放在 `assets/inputs/`。
- `status` 只证明"加载与接口就绪"。物理控制、双手动作、时钟与任务效果都需要现场验收，
  不能由一次加载或一次录制推理代替。

## 文档索引

- [双机检查与分阶段启动](docs/md_wla_thor_robot_startup.md)
- [模型切换说明](docs/model_switching.md)
- [命名与目录约定](docs/md_wla_naming_map.md)
- [手部状态交接](docs/hand_status_handoff.md)
- [软件停止（G1 Job61877 控制器）](docs/md_wla_software_stop.md)
- [本地清理记录](docs/cleanup_log.md)
