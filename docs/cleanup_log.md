# 本地 experiments 清理记录（2026-10-14，共三轮）

> **迁移提示：** 本文是追加式历史日志，保留其中旧 `--command-source`、body run id、heartbeat、
> `--hand-mode none` 和 unit 原文。当前手部架构与操作入口见
> [Revo2 手部命令链](md_wla_revo2_hand_control.md)；不要把下方历史命令用于当前部署。

> 这份记录原在 `experiments/cleanup-20261014-r1/`。因为本地工作区决定不再保留 `experiments/`，
> 记录已移到这里并由 git 跟踪，以免随一次性目录一起丢失。原文未改写。

# experiments 目录清理记录 — 2026-10-14 r1

执行日期：2026-10-14（UTC+8）。经 SiyuLuo 逐组确认后执行。

范围：仅本机工作区 `/home/sia_luo/Project/md_wla_brainco/experiments`。未清理远端、NAS 或任何运行中任务。

结果：`experiments/` 从 **97 G / 81 个目录** 降到 **26 G / 55 个目录**，释放约 **71 G**。

`experiments/` 不受 Git 版本控制，删除不可从 Git 恢复。

## 1 已删除：可重建的大体积载荷

`job61877-d2-local-20261009-r1/` 内：

| 路径 | 体积 | 重建方式 |
| --- | --- | --- |
| `inputs/dcp/step-55000/*.distcp` | 57 G | 从 `docs/job61877_training_config_check_handoff.md` 记录的 NAS run root 重新下载 |
| `inputs/backbone/` | 8.7 G | Hugging Face Qwen3.5-4B snapshot 重新下载 |
| `recovered-dependencies/` | 3.9 G | 14 次 scipy/einops 下载重试产物；最终 wheel 已安装并记入 receipt |
| `kernel-wheels/` | 461 M | 依赖 wheel，可重取 |
| `public-dependencies/` | 72 M | 同上 |
| `uv-cache/` `triton-cache/` `pip-cache/` `runtime-build/` `torchinductor-cache/` | 约 60 M | 构建/包管理缓存 |
| `source-proof.git/` | 308 M | shallow bare clone；所证 commit `95cfdf86194a148684fb8971d4c12a112b26c655` 已记入 `inputs/source_verification.json` |
| `inputs/copied/training-source/` `inputs/copied/inputs.tar.gz` | 约 60 M | `authenticated-source/` 的子集副本 |

**保留的元数据**（是 `docs/` 直接引用的路径，所以未随分片一起删除）：
`inputs/dcp/step-55000/{_SUCCESS,checkpoint.json,.metadata,rng-rank-*.json,assets/}`、
`inputs/dcp/step-55000.transfer.json`、`inputs/copied/inputs/run_manifest.json` 及其 transfer receipt。

引用的相关文档行：
- `docs/job61877_training_config_check_handoff.md:33`（`inputs/copied/inputs/run_manifest.json`，step 60000 快照）
- `docs/job61877_training_config_check_handoff.md:197`、`:212`（`inputs/dcp/step-55000/checkpoint.json`）

## 2 已删除：可重建的代码与环境副本

- `brainco-g1/20261005-runtime-check-r1/test-venv/`（75 M）——复制出的 Python 环境。
- `brainco-g1/20261005-runtime-check-r1/g1-install/`、`g1-install-fixed/`、`g1-install-personal-kit/`（约 500 M）——三份近似重复的环境安装树。
  这些目录的 `venv/` 曾被沙箱以只读 bind mount 保护，首次删除只清掉了非挂载部分；关闭沙箱后已完整删除。
  **保留**：同目录的 `sonic/`、`sonic-build/`、`revo2/` 源码快照，它们被 `job61877-dds-tests-20261013-r1`、`job61877-native-*-tests-*` 等脚本按路径引用；以及 `20261004-b1-deploy-r1/trace/`，`config/thor_brainco_shadow.yaml:12` 与 `releases/*` 指向该 trace。
- `deploy-implementation-20261009-r1/build/`、`build-final/`——D1 编排器 wheel 构建产物，可从 `src/` 重建；它引用的 `docs_legacy/` 已不存在，`docs/` 中零引用。

## 3 已删除：无引用的被取代修订与废弃尝试（26 个目录，约 22 M）

原生控制器链：`native-candidate-20261012-r1`、`-r2`；`native-bootstrap-startup-20261013-r3`；`native-bootstrap-tests-20261013-r3`。
固定端口入口：`fixed-endpoint-20261013-r4`、`-r4b`（`-r4c` 是当前入口）。
手部排查：`agx-hand-20261013-r1`、`-r2`（`-r3` 是当前）；`hand-mapping-20261013-r1`；`hand-calibration-fit-20261013-r1`、`-fit-diagonal-20261013-r1`、`-fit-identity-20261013-r1`（三份均为 `status: synthetic` 的合成拟合，其中 r1 带伪造来源字段；实际采用的恒等映射在 `job61877-confirmed-deployment-20261013-r1/hand_mapping.json`）。
其他：`clock-probe-20261013-diagnostic-81536b38`（传输失败，被 `-963cee28` 取代）；`sonic-start-20261012-r1`（被 r2 取代）；`live-preflight-20261012-r1`；`estop-offline-20261012-r1`（`docs/job61877_software_stop.md:101` 引用的是 `preaction-stop-20261012-r1/estop-offline/`，不是这个）。

原生变体（均为在 r4 源码上调整超时常数的在途实验，从未被提升为当前固定版本，删除时也不在任何文档或保留记录中被引用）：
`native-hold-20261013-r1`、`-r2`；`native-fullbuild-hold-20261013-r1`、`-r2`；`native-relaxed-20261013-r1`；`native-fullbuild-relaxed-20261013-r1`。

无引用的失败 shadow 运行：`job61877-native-observe-20261013T092625-5cc23211`、`T093724-3a802648`、`T094446-4f7b6f91`、`T113344-e2e3087b`、`T120918-56c1098b`。

`job61877-native-repair-tests-20261013-r3/` 内的 4 个编译测试二进制（约 57 M）：`controller_methods_test`、`endpoint_test`、`lease_guard_test`、`body_observation_test`。该目录的测试日志、`.cpp`/`.inc` 源码与 `test-results.json` 保留。

## 4 与原清单的差异及原因

清理前逐项检查了保留记录之间的交叉引用，发现本项目有明确的「保留被取代修订作为历史证据」约定。以下目录虽属被取代版本，但被保留的记录逐条引用，因此**未删除**：

- `job61877-native-fullbuild-20261013-r1`、`-r2`、`-r3`
  引用位置：`docs/job61877_thor_robot_startup.md:198`（三个超链接）；`job61877-native-fullbuild-20261013-r2/report.md:67-70`；`job61877-dds-teardown-investigation-20261013-r1/{validate_proposal.py,proposal-validation.json}`；`job61877-controller-start-20261013-r1/{robot_start.py,controller-ssh.log}`；`job61877-live-integration-20261013-r1/read_followup.py`。
- `job61877-native-startup-20261013-r1`、`-r2`
  引用位置：`job61877-native-fullbuild-20261013-r2/report.md:67-69`，原文为「首次测试失败原始记录保留」「保留的 compile-only 回执；其 `passed=false` 不能改写」；以及 `job61877-native-startup-execution-20261013-r1/execution-result.json`（记录候选目录来源）。
- `job61877-live-preflight-20261012-r1`
  引用位置：`job61877-live-preflight-20261012-r2/authorization.json:13` 的 `prior_evidence` 字段，以及同目录 `verification.json:87-88` 记录的脚本哈希。

同样保留的 4 个 shadow 运行（其余失败运行已删除）：

- `job61877-native-observe-20261013T122539-e705d2f3` —— 唯一 `stream_capture` 与 `mapped_source` 均 `passed=true` 的运行。
- `job61877-native-observe-20261013T101848-ba61ab0c` —— 被 `job61877-timing-20261013-r4c/status.md:5` 引为本轮有界 shadow 运行。
- `job61877-native-observe-20261013T053057-60169d10`、`T062906-8757709d` —— 分别被 `job61877-native-fullbuild-20261013-r3/report.md` 与 `job61877-live-integration-20261013-r1/REPORT.md` 引用。

按确认结果保留 `migration-package-20261013-r1/`（4.0 G 迁移包）：迁移可能仍在进行，且该包内无转移/落地记录可判断状态。

## 5 清理后验证

- 全部 `docs/` 引用的 `experiments/` 路径经逐项检查仍然存在。
- 对本次删除的 26 个目录名在 `docs/`、`config/`、`scripts/`、`src/`、`tests/`、`releases/` 和保留的 `experiments/` 记录中做全文检索，无悬空引用。
- `docs/job61877_thor_robot_startup.md:198` 仍称 r3 为「当前启动候选」，与同文件第 5 行、`job61877-field-readiness-20261013-1946/status.json` 记录的 r4 不一致。这是本次清理前就存在的过期表述，未修改（本次清理未改动任何 `docs/` 或源码文件）。
- 未清理远端服务器与 NAS 上的任何副本。

---

## 追加（2026-10-14，本地第二轮）：删除旧证据快照与迁移包

本节只追加，不改写上面的第一轮记录；下文与上文冲突时以本节为准。

范围：仍仅本机工作区 `experiments/`。远端 Thor、机器人、NAS 未在本次改动。

删除内容（逐项列出后删除，删除前核对引用关系）：

| 路径 | 体积 | 文件数 | 删除依据 |
| --- | --- | --- | --- |
| `job61877-d2-local-20261009-r1/` | 22 G | 2442 | 本地 bundle 与 Thor 上已部署的 `releases/job61877-step55000-r1/` 是同一个 bundle（`bundle.json` SHA-256 均为 `960350b6…`）；训练源身份、五类指纹与统计哈希已记入 `docs/md_wla_training_config_check_handoff.md` |
| `migration-package-20261013-r1/` | 7.9 G | 158 | 迁移改由 uv 路线承担：Thor 运行时可由 `deploy/thor-runtime.txt` + `wheels-r1/` 重建（见 `docs/md_wla_thor_robot_startup.md` §1.1）；机器人侧捕获一并删除，需要时重新采集 |
| `job61877-hand-observe-20261013-r1/` | 4.7 M | 121 | 无任何代码、文档或保留记录引用 |
| `job61877-native-topic-integration-20261012-r1/` | 2.2 M | 61 | 同上 |
| `job61877-sonic-hand-20261013-r1/` | 1.5 M | 23 | 同上 |
| `job61877-sonic-start-20261012-r2/` | 832 K | 30 | 同上 |
| `job61877-dds-teardown-investigation-20261013-r1/` | 300 K | 5 | 仅被第一轮记录提及 |
| `job61877-thor-step3-20261012-r1/` | 224 K | 25 | 无引用 |
| `job61877-body-sender-20261013-r1/` | 52 K | 9 | 无引用 |
| `model-parameterization-20261013-r1/` | 48 K | 3 | 无引用 |
| `job61877-clock-probe-tests-20261013-41bcf627/` | 24 K | 6 | 无引用 |
| `job61877-hand-calibration-data-20261013-r1/` | 20 K | 2 | 无引用 |
| `job61877-timing-20261013-r4c/` | 20 K | 3 | 仅被第一轮记录提及 |

**保留**（第一轮未动，本轮也未动）：`brainco-g1/`（被 `config/thor_brainco_shadow.yaml` 引用）、
`job61877-decoder-engine-20261012-r1/` 与 `md_wla-native-fullbuild-20261014-r1/`（被
`scripts/md_wla_robot_start.py` 在运行时校验）、`job61877-preaction-stop-20261012-r1/`
（被 `src/md_wla_deploy_kit/prepare_md_wla_native.py` 用作源码基线）、以及被文档或其它保留记录引用的
原生构建 r1–r4、shadow 运行、preflight、接口与观测记录，和本文件所在目录。

同步的文档改动（因为原引用已失效）：
- `docs/md_wla_training_config_check_handoff.md` §0 与 §12：说明证据快照已删除，条目保留为检查清单。
- `docs/md_wla_thor_robot_startup.md` §2：历史评估纪律改为按训练源 commit 重新取得，不再链接本地快照。

结果：`experiments/` 由 **30 G / 57 个目录** 降到 **698 M / 44 个目录**，释放约 29 G。
`docs/`、`scripts/`、`config/` 对本轮删除路径的引用已逐项复核，无残余链接。
远端的对应清理另行记录在 Thor 的 `DEPLOYMENT_STATUS.md`；本机未清理 NAS。

---

## 追加（2026-10-14，本地第三轮）：`releases/` 旧交付物清理

本节范围不是 `experiments/`，而是仓库根的 `releases/`（88 MB，14 个条目）。经 SiyuLuo 逐组确认后执行，
四组全部删除，`hand_mapping.py` 的本地改动按一次性探针处理（不复刻存档）。

仅限本机工作区。`releases/` 被 `.gitignore` 整目录排除（`git ls-files releases` 为空），删除不可从 Git 恢复。
远端 Thor `/home/nvidia/md_wla_brainco/releases/` 的原件本次未核实、未改动。

结果：**86,290,416 B / 2399 个文件 → 41,597,432 B / 446 个文件**，释放约 42.6 MiB，条目 14 → 6。

### 1 已删除：与解开目录重复的归档（4.0 MB）

| 文件 | 体积 | 依据 |
| --- | --- | --- |
| `md-wla-native-30eab12b7f.tar.gz` | 1.2 M | 与 `30eab12b7f…/md_wla` 逐文件相同；tar 少 `build/`、`egg-info`、`__pycache__` |
| `md-wla-native-b56f655447.tar.gz` | 1.2 M | 与 `b56f655447…/md_wla` 相同 |
| `md-wla-native-b79066eb92.tar.gz` | 1.2 M | 目录里的 `hand_mapping.py` 是 2026-10-13 本地改过的版本，tar 反而是上游原版 |
| `sonic-contract-source-314a20ba68.tar.gz` | 0.2 M | 与 `sonic-contract-314a20ba68/gear_sonic_deploy` 逐字节相同 |
| `sonic-contract-source-de21ec5852.tar.gz` | 0.2 M | 目录比 tar 新（多 `zmq_wla_packet_test.cpp`，`zmq_pose_subscriber_test.cpp` 有改动） |

### 2 已删除：被取代的 native 构建目录（28.4 MB）

| 目录 | 体积 | 依据 |
| --- | --- | --- |
| `829871031801f7b1d9ec8fd4716d30f3d743d09f/` | 1.4 M | 只有一个 wheel，无 `source-receipt.json`；对应已退役的 `venv-8298710318` |
| `b56f65544729e41b525e8c9718776e013882dfe1/` | 13.1 M | 比最终版少 `deploy/brainco/provenance.py`，`cli/run_brainco_operator.py`、`deploy/brainco/observation.py`、`deploy/brainco/replay.py` 均为旧版 |
| `b79066eb92cc6a8fcb4b5da70ed5876e45dad936/` | 13.9 M | 源码树与 `30eab12b7f…` 只差 `hand_mapping.py`；wheel 解包后 346 个文件内容与 `30eab12b7f…` 的 wheel 完全一致，仅 zip 打包字节不同 |

被接受并安装的是 `30eab12b7f…`：`experiments/brainco-g1/20261004-b1-deploy-r1/native-installation-30eab12b7f.json`
记录的 wheel SHA-256 为 `70bbf9f0…`，与它一致；`config/source-receipt.json` 的
`pinned_runtime_source_commit` 也是该提交。

**随本节删除的唯一本地改动**：`b79066eb92…/md_wla/src/md_wla/deploy/brainco/hand_mapping.py`
及其 `md_wla/build/lib` 副本，2026-10-13 14:08 被改为恒等映射
（`TRAINING_JOINTS = SDK_CHANNELS`、`training_units` 由 `radians` 改为 `normalized_0_1`、
`map_action` 形参由 `joint_radians` 改为 `joint_norm`）。该改动是该文件在 `releases/` 内唯一一份，
不在 wheel 内（两个 wheel 里的 `hand_mapping.py` 均为上游版 `b909546cef2f`）。
恒等语义的记录仍在 `experiments/job61877-confirmed-deployment-20261013-r1/hand_mapping.json`
与 `src/md_wla_deploy_kit/fit_brainco_calibration.py:60`；被删掉的是该模块文件本身的这一份副本。

### 3 已删除：保留目录内的构建残渣（9.9 MB）

- `30eab12b7f…/md_wla/build/`（5.8 M）——`build/lib/md_wla` 与 `src/md_wla` 逐字节相同，纯重复；wheel 中也不含 `build/`。
- `sonic-contract-de21ec5852/build/`、`sonic-contract-314a20ba68/build/`（各 2.0 M）——CMake 临时目录与三个编译出的测试二进制；日志、`.cpp`、`CMakeLists.txt` 保留。
- `30eab12b7f…/md_wla/src/md_wla.egg-info/`、`md_wla/scripts/__pycache__/`。

### 4 已删除：`sonic-contract-314a20ba68/`（2.7 MB）

本地无任何引用，但它是现行 `config/brainco_g1_b1_shadow.source-lock.json` 里 sonic 组件固定的提交
`314a20ba68c994304c8d1485fc92862b0fc2fecc` 的本地源码物化，并带全绿 CTest 日志。
确认按「可重取即删」处理：源码可从 GitHub `Allenhetl/sonic-g1revo2` 重新取得；CTest 日志为本次删除中唯一不可再生的内容。

### 5 保留

| 条目 | 体积 | 依据 |
| --- | --- | --- |
| `30eab12b7f…/` | 8.0 M | Thor 上实际安装并通过测试的运行源；`config/source-receipt.json` 的固定提交 |
| `sonic-contract-de21ec5852/` | 1.2 M | `experiments/job61877-official-planner-20261012-r1/{README.md:46,verification-context.json:8,12,38}` 与 `experiments/job61877-token-bridge-20261012-r1/{README.md:52,56,59,packed_v4.py:8,15}` 按相对路径读取其 SONIC 源码 |
| `thor-entry-5703da970d/` | 64 K | `experiments/brainco-g1/20261004-b1-deploy-r1/diagnostic-run-manifest-r3.json:57,58,344` 按相对路径与哈希记录 |
| `brainco-kit-32d4d52871/` | 16 M | G1 侧分发包；`experiments/brainco-g1/20261005-runtime-check-r1/` 的安装与运行记录、`README.md:80` 引用 |
| `brainco-kit-personal-2a8575ea978e/` | 16 M | 同上；`g1-install-personal-kit-result.json`、`runtime-verification-receipt.json` 引用 |

`experiments/job61877-thor-20261010-r1/dependency-inventory-r1.json` 中被删条目的记录行未改写：
它们写的是 Thor 上的绝对路径 `/home/nvidia/md_wla_brainco/releases/...`，是历史对远端的描述，不指向本地文件。

### 6 清理后验证

- 上述两处相对路径引用逐项复查：`verification-context.json` 记录的两个头文件仍存在，
  SHA-256 与记录一致（`localmotion_kplanner_tensorrt.hpp` = `969439193b8db5c3…`，`localmotion_kplanner.hpp` = `2cd8fcd975e01017…`）。
- 对本次删除的 8 个名字（3 个 native 目录、3 个 md-wla tar、目录名 314a、b790 等）在 `docs/`、`scripts/`、
  `config/`、`README.md` 与保留的 `experiments/` 记录中全文检索，无悬空本地引用。
- 清理期间 `releases/` 出现一个新的 `md_wla_deploy-0.1.0-py3-none-any.whl`（40,183 B，mtime 15:23），
  非本次清理产生，未改动、未删除。
- 远端 Thor `/home/nvidia/md_wla_brainco/releases/` 与 NAS 未核实、未清理。

---

## 追加（2026-10-14，第三轮）：被引用的资产与代码移出 experiments

本节只追加。原则来自用户要求：`experiments/` 必须可以随时整目录删除；凡被代码引用的东西放持久目录。

- 资产提升到 `assets/`（每个目录带 `promotion.json`：来源、时间、逐文件 SHA-256）：
  - 工作站 `assets/agx-sonic-source-20261012-r1/`（取自 `experiments/job61877-preaction-stop-20261012-r1/robot-inspect_remote/sources`，
    67 个文件，tree digest `de0ab8fc741aaa92d7896035cabfcdfeea95607cc575a95e317ec38a1615dd05`）；
    `src/md_wla_deploy_kit/prepare_md_wla_native.py` 改为指向该路径。
  - 机器人 `assets/native-controller-20261014-r1/g1_deploy_onnx_ref`（SHA-256 `2598bb85…`）与
    `assets/decoder-engine-20261012-r1/{model_decoder.onnx, policy_model_decoder.trt, observation_config.yaml}`
    （`c7241a12…`、`5fc2faa0…`、`466d0594…`）；`tools/md_wla_robot_start.py` 与
    `src/md_wla_deploy_kit/observe_md_wla_native_remote.py` 改为指向 `assets/`。
- 代码移出 `experiments/`：新增仓库 `scripts/stop_native.py`（沿用同一进程匹配逻辑，改为必须显式 `--binary`），
  由 `src/md_wla_deploy_kit/sync_deployment.py` 落到机器人 `tools/stop_native.py`；stage 流程不再向候选目录写 stop 副本，
  改为校验宿主上那份持久副本。
- 可变状态与目录创建：机器人启动锁由 `experiments/.md_wla-native-5557.lock` 改为
  `service/.md_wla-native-5557.lock`；各入口创建输出目录改为 `parents=True`，`experiments/` 不存在时也不再失败。
- Thor：`assets/inputs/` 成为录制输入的持久位置，`tools/md_wla_thor_ops.py` 的请求路径校验从
  `ROOT/experiments` 改为 `ROOT/assets`，文档示例同步更新。
- 本机环境重建：`.venv-job61877-reference`(7.4 G) → `.venv-md_wla-reference`，`.venv-deploy` → `.venv-md_wla-deploy`。
  **重要教训**：两个环境的安装轮子原先都存放在本轮删除的 `job61877-d2-local-20261009-r1/` 内，且不在任何缓存里以轮子形式保留。
  参考环境改为从 uv 缓存中未打包的档案逐包匹配并重建 74 个轮子（`runtime-deps/20261014-local-reference/`，4.1 G，
  带 `receipt.json`，明文记录这是重建归档而非原始字节：RECORD 重新生成、多标签轮子只保留一个兼容标签）；
  `md_wla_deploy` 的轮子从 Thor `wheels-r1/` 取回并存入 `releases/md_wla_deploy-0.1.0-py3-none-any.whl`。
  旧环境已删除，新旧包清单逐一比对完全一致，torch 2.8.0+cu128 与 CUDA 可用性一致。
- 遗留：`config/thor_brainco_shadow.yaml` 的录制轨迹仍指向老树 `/home/nvidia/md_wla_brainco/…`（管理根之外，
  按要求未改动），已就地加注释说明复用前需提升到 `$ROOT/assets/`。
- 同步结果：Thor 与机器人 `tools/` 均已按新清单同步（含 `stop_native.py`），机器人侧 `--dry-run` 退出 0 且
  argv 指向新 `assets/`；`stop_native.py check` 返回 4（当前无控制器进程），符合预期。

---

## 追加（2026-10-15，机器人侧 `/home/unitree/lsy/md_wla_deploy`）

本节只追加。范围：机器人主机（Thor 侧另见 `DEPLOYMENT_STATUS.md`）。

- **相机发布脚本提升出 `experiments/`**：运行中的 `composed_camera_server.service` 原先执行
  `experiments/job61877-camera-service-20261013-r1/realsense_ego_server.py`。脚本已提升到
  `tools/realsense_ego_server.py`（SHA-256 `8cedbc20124ae81b9979bf9480eac4b68b3829a30bdd4f32d43d6e4b8d39ae4a`，
  与原文件一致；脚本只读 `/proc/sys/kernel/random/boot_id`，无 cwd 依赖）。提升回执写在
  `assets/camera-publisher-20261013-r1/promotion.json`（原 `staging-receipt.json` 一并归档）。
  待替换 unit 预置为 `service/composed_camera_server.service.new`；用户于 2026-10-15 用 sudo 应用并
  `daemon-reload`（**未重启服务**：进程仍是 PID 954，端口 5555 属主不变）。
- **`experiments/` 清理**：从 35 个目录 / 1.1 G 降到 2 个目录 / 140 M。删除：`_archive-20261014/`（977 M
  归档代码快照，已被 `tools/` 与 `assets/` 的提升取代）、24 个 `native-fixed-*` 运行目录、
  `job61877-camera-service-20261013-r1/`、`job61877-controller-start-*`、`job61877-live-inputs-*`、
  `job61877-resume-20261012-r1/`、`resume-20261012-r1/`、`revo2-path-update-20261013T162720126386/`、
  `job61877-sonic-disarmed-20261012-r2/`。删除前确认没有 systemd 单元或根目录脚本再引用这些路径。
  **保留**：`md_wla-native-fullbuild-20261014-r1/`（提升二进制的构建证据）与
  `job61877-decoder-engine-20261012-r1/`（decoder 构建与验证证据，payload 已提升到 `assets/`）。
- **清理后验证**：相机服务仍 active（PID 954、5555 在听）、入口 `--dry-run` 通过、三个提升资产目录齐全、
  `tools/` 为 `md_wla_robot_start.py`、`stop_native.py`、`realsense_ego_server.py`、`source-receipt.json`。
- **Revo2 前置核对**：手部代理 `revo2-physical-agent.service` 的 ExecStart 指向部署根
  `revo2_physical_agent_launcher.py`（持久目录，非 experiments），unit 处于 disabled（按文档现场手动 start）；
  机器人 decoder `assets/decoder-engine-20261012-r1/model_decoder.onnx` 的 SHA-256 `c7241a123eaa36b5d64bad19…`
  与两个新 checkpoint（job65887 / job65921）的 `decoder_sha256` 完全一致。

---

## 追加（2026-10-15，Thor `/home/nvidia/lsy/md_wla_depoly/g1_brainco`）

本节只追加。范围：Thor 主机的运行证据目录与当天的 Revo2 实时路径改动；机器人侧见上一节。

### Thor `experiments/` 清理

- **删除前状态**：`experiments/` 只有 52 K —— `operations/` 三份报告（status 两份、stop 一份）与
  `service/20261015T040706.591066Z-…/`（job65887 Revo2 服务的一次运行：`launch.json`、`selection.json`、
  `state.json`、`service.log`）。
- **删除顺序**：先停服务，再删目录。停服务用的是新入口自己的停止命令
  （`python tools/md_wla_thor_ops.py stop --root "$PWD" --bundle releases/md_wla-revo2-job65887-step2200/bundle
  --output "$PWD/experiments/operations"`，`stopped: true`，18077 随即释放），然后用
  `rm -rf experiments` 删除整棵目录，并删除 `service/current-run.json` ——
  该指针指向的正是被删除的运行目录，留着只会让下一次 `status` 报文件缺失而不是清晰的状态。
- **清理后验证（同一天，实测）**：重新按快速开始的方式启动 job65887 服务（前台、`source .venv-md_wla-thor/bin/activate`
  后 `python tools/launch_thor_model_service.py …`），入口按需重建 `experiments/service/<运行ID>/`；
  8 次轮询内 `status` 报告 `model_loaded`/`interface_ready` 为真；随后 `recorded-smoke`
  （`assets/inputs/recorded-request.json`，schema `g1.revo2.request.v1`、`raw_state41`）
  在预热后 `passed: true`。冷启动后的第一次 `recorded-smoke` 报
  `response plan is future or expired`，与文档描述一致（先预热再检查）。
- **第二个 checkpoint 部署（同一天）**：21 G 的 `md_wla-revo2-job65921-step2200/bundle` 经可续传
  rsync 传到 Thor（44 分钟、约 10 MB/s 峰值；链路是 Tailscale 隧道，实测是唯一瓶颈），
  逐文件校验 11 个文件 0 处不一致，`bundle_id` 为 `87de8eb427c3849a4521d2bd7c607ca305a7d9fe28e64f68fd1591a3e4293f36`；
  backbone 用与第一个 bundle 相同的 `backbone_revision 851bf6e8…` 硬链接复用（不额外占空间）。
  停掉 job65887 服务后启动 job65921：9 次轮询内 `status` 为 `model_loaded`/`interface_ready`，
  预热后 `recorded-smoke` `passed: true`、`recorded_inference_checked: true`。
- **最终清理状态**：验证用的运行目录与报告（27 M）再次整目录删除，悬空指针
  `service/current-run.json` 一并删除；18077 无监听、无模型进程、`experiments/` 不存在。
  磁盘此时 7.6 G 可用（100%），`releases/` 为 `job61877-step55000-r1` 30 G（旧 r2 模型）、
  `md_wla-revo2-job65887-step2200` 21 G、`md_wla-revo2-job65921-step2200` 21 G；**旧 r2 那 30 G
  是否保留需要操作者决定**，它对应的 runner 早已归档，单元无法再启动。
- **未删除**：Thor 的 `runs/`（50 M 历史证据）、`evidence/`、`quarantine/`、`staging/`、`cache/`、
  `service/launch-*.json` 历史启动记录。`--check` 回执显示远端 `tools/` 与仓库一致（4 个文件更新，
  新增 `md_wla_revo2_live.py`）。

### Revo2 实时路径（本仓库代码）

- 新增 `scripts/md_wla_revo2_live.py`：`states_from_staged_layout` 把现场测量从 43 槽暂存布局
  转成 Revo2 的 `raw_state41`（只搬同一批恒等手部数值，检查 gap 槽与形状，不接受其它布局）；
  `Revo2HandCommandSender` 发布 `revo2.command.v3`，持有模式交错（disarm/arm/enable/hold/stop）、
  单调 `seq`、50 ms 心跳与丢包计数，代码注释说明其安全方向（丢包即让接收端租约失效）。
- `scripts/md_wla_stream_runtime.py`：`ShadowSource` 由“拒绝 Revo2”改为按契约分派；
  Revo2 只接受用户确认的恒等映射，标定矩阵（`HandMapping` manifest）在 Revo2 下被拒绝。
- `scripts/md_wla_body_control.py`：新增 `--permit-hand-actuation`、`--hand-command-endpoint`、
  `--hand-controller-id` 与 `arm/enable/hold/stop` 操作台；`enable` 需要代理已确认 `arm`，
  全局故障时拒绝任何手部模式请求。`scripts/md_wla_thor_start.py` 透传这些开关。
- `scripts/revo2_physical_agent_launcher.py`：新增 `--command-source policy` 模式
  （`--expected-command-source policy`、命令入口指向 Thor、body-control 入口指向本机控制器、
  去掉 `--native-sonic-body`）与 `--print-argv` 自检；默认仍是 `glove`，现场行为不变。
  `src/md_wla_deploy_kit/revo2-physical-agent.service` 模板补上 policy 形式的注释行。
- 测试：新增 `tests/thor_ops/test_revo2_live_path.py`，用仓库内固定的
  `assets/agx-sonic-source-20261012-r1/revo2/src` 契约模块校验每个报文；本地共 116 项测试通过。
- 分发：`sync_deployment.py` 的 Thor 清单加入 `md_wla_revo2_live.py`；Thor 与机器人 `tools/` 已按
  `--replace` 同步（回执 `synced_paths_dirty: true`：这些改动当时尚未提交）。机器人根目录的
  `revo2_physical_agent_launcher.py` 不属于 `tools/` 清单，按既有约定单独 scp 覆盖
  （SHA-256 `a88eb06ac750656b217d222acb0a2af89541fea76be49f9f4acaa202a2db65f4`），
  并在机器人 `/usr/bin/python3` 3.8.10 下用 `--print-argv` 验证两种模式。
- 现场状态（未改动）：机器人 `revo2-physical-agent.service` 当前 **inactive 且 disabled**；
  切入 policy 模式需要现场编辑 unit、`daemon-reload` 后手动启动，并让 `--controller-id`
  与 Thor 的 `--hand-controller-id` 一致。

---

## 追加（2026-10-15 傍晚，Revo2 真机链路联调记录）

本节只追加。范围：机器人侧工作空间迁移、Thor 与机器人两侧代码修正、控制器 r5 重建与提升。

### 工作空间迁移（机器人）

- 目标：机器人侧依赖全部收进 `/home/unitree/lsy/md_wla_deploy`，便于整体迁移；**同事的 AGX 手套遥操环境一个字节未动**。
- 新建（不是移动）：`runtime/hand/revo2-sonic-integration/`（checkout 副本，HEAD `bbde633377f4c2e1771595d34867392e449b7470`、工作区干净，62 M）、
  `runtime/hand/venv/`（40 M，用共享基础解释器 `/home/unitree/runtimes/cpython-3.10.20-linux-aarch64-gnu` 建 venv，
  离线安装 `bc_stark_sdk==2.0.2`、`msgpack==1.2.1`、`pyzmq==27.1.0`、`revo2_control==0.0.1`，来源为
  `revo2-runtime-packages/g1-repaired-3e67435-20261008` 与 bbde633 交付目录）、`runtime/hand/runs/`。
- 启动器改为在工作空间内解析这三者；systemd 的 `ExecStart` 改为用 **手部 venv 的解释器**运行
  `tools/revo2_physical_agent_launcher.py`（policy 模式要读控制器心跳，需要 zmq+msgpack）。
- 仍留在工作空间外的：共享基础解释器（9 个 venv 共用）与相机 venv `/home/unitree/venvs/sonic-camera-native38-20261008`；
  后者可用本机 wheelhouse `g1-camera-20261008`（numpy/opencv/pyrealsense2）在工作空间内重建，待办。
- AGX 遥操 profile 钉住的三个旧路径（`/home/unitree/revo2-sonic-integration`、
  `/home/unitree/venvs/revo2-hand-bbde633377f4-20261013`、`/home/unitree/revo2-runs`）保持原样，互不影响。

### 本次联调发现并修掉的问题

1. **静默停止无法归因**：控制器三次约 300 秒后「自行」干净退出（`returncode 0`、无 fault 行、
   `[WLA shutdown] motor_startup=0`）。源码里确认**没有启动定时器**（`StartupAuthorization` 只是原子标志，
   启动门 = 操作者启动 + 当前行），但当时二进制**不打印停止触发者**，无法归因。
   对照实验：同链路空转 `sleep 400` 存活（`SURVIVED_400S`），说明「会话空闲被掐」在这条链路上不成立。
2. **run id 耦合**：代理的 `--run-id` 必须等于控制器发布在 `sonic.body_control_status.v1` 里的 `run_id`，
   否则代理对每条心跳报 `body_packet_rejected: … body control run_id does not match this run`，
   手部就绪判定失败（Thor 入口表现为 `native v3 readiness requires both real measured hands without faults`）。
   现场因此反复出现「控制器一重启就得重启代理」。启动器现在会先读一次心跳取该值，控制器侧补丁允许显式钉住。
3. **`HistoryNotReady` 类不匹配**（Thor 侧代码 bug）：`run_capture`/`body_control` 只捕获所选契约模块的
   `HistoryNotReady`，而现场传感器 `LiveSensors` 抛的是安装包 brainco 模块的那个类；Revo2 契约下两者不同类，
   导致「预热期暂时不新鲜」本该等待却直接终止整次运行。已改为捕获两者（本地 123 项测试通过）。
4. `md_wla_thor_start.py` 的 `--bundle` 曾漏传导致 usage 错误（现场一次无效尝试），命令已按 `--help` 预检修正。

### 控制器 r5 重建与提升

- 补丁新增（`src/md_wla_deploy_kit/prepare_md_wla_native.py`）：
  `--wla-fixed-endpoint` 接受显式 `--body-control-run-id`（32 位小写十六进制，缺省仍自动生成，启动打印该值）；
  操作者输入触发停止时逐位打印标志（`stop/toggle_zmq_mode/reinitialize/...`）；关闭行打印 `guard_status`/`guard_fault`
  （信号路径会显示 `md_wla_process_signal`）；manifest 删除无依据的 `initial_observation_wait_seconds: 300`，
  改为 `startup_gate`/`startup_timeout_seconds: null` 并声明 `explicit_body_control_run_id` 与 `stop_cause_logged`。
- 机器人与 Thor 入口：`tools/md_wla_robot_start.py` 新增 `--body-control-run-id`（与 `--session` 互斥），
  启动报告记录该值；配套测试 `tests/thor_ops/test_robot_start_argv.py`。
- 构建与校验：`md_wla-native-20261015-r1` 远端构建约 109 秒成功；
  `stage_md_wla_native_remote.py` 无设备校验通过（`build_info_returncode 0`、`fixed_endpoint_supported true`、
  `controller_constructed false`、`deployment_passed true`）；提升为
  `assets/native-controller-20261015-r1/g1_deploy_onnx_ref`（SHA-256 `461987543cbf0d75…`，5,857,952 字节）+ `promotion.json`；
  `tools/md_wla_robot_start.py` 指向新载荷并用 `--dry-run` 验证 argv（含 `--body-control-run-id`）。
- 现场固定 run id：`20261015000000000000000000000000`（32 位小写十六进制）。控制器与代理共用它之后，
  控制器重启不再使代理失效。

### 已通过的真机检查（截至本节）

- Thor 侧 Revo2 实时观测：`md_wla_thor_start.py` 10 秒 live-shadow **通过**（`passed: True`、
  `captured_plans: 16`、`captured_ticks: 346`、`requests_submitted: 19`/`responses_received: 18`，
  真实相机 + 身体 + 双手反馈 → `raw_state41` → 模型 30 步计划，未发送任何机器人命令）。
- 仍未完成：身体+手部动作链（`--permit-body-actuation --permit-hand-actuation`）尚未跑通一次完整的
  `]`→`arm`→`enable` 现场动作；三次约 300 秒退出的触发者要等新二进制日志给出。

---

## 追加（2026-10-16 上午，机器人控制器「启动不了」的现场归因）

本节只追加。范围：Thor `/home/nvidia/lsy/md_wla_depoly/g1_brainco` 与机器人
`/home/unitree/lsy/md_wla_deploy`；未改动任何现场状态（只读检查）。

### 现象与证据

- 机器人前台控制器两次尝试（10-16 09:45:37 与 10:09，`--permit-controller-start`[+`--body-control-run-id`]）都在启动后
  约 300 秒退出，新二进制终于给出原因：`[WLA shutdown] motor_startup=0 normal_command_written=0 guard_status=3
  guard_fault=md_wla_initial_observation_wait_timeout`（`experiments/native-fixed-754ee4b3…/controller.log`）。
  第一次尝试的 `result.json` 记录 `started_at 2026-10-16T01:45:37Z`、`controller_started true`。
- 同一时间窗内 Thor 侧两次尝试（09:46:12、10:09:11，均 `--permit-body-actuation --permit-hand-actuation`、
  `--duration-s 115`）都没跑到发布阶段：`launcher_report.json` 里 `completed false`、`hand_commands_sent 0`、
  `error: BridgeError: current camera/body/dual-hand observations unavailable within discovery deadline`，
  运行目录只有 `launcher_report.json` 与 `md_wla_brainco_hand_mapping.json`。
- 两台主机现场实测：Thor `ss -ltnp` 只有 `127.0.0.1:18077`（模型服务），**5556 没有监听**；机器人 `wlan0` 为
  `192.168.103.74`、到 Thor 的 `192.168.103.188:5556` 返回 `Connection refused`（链路可达、无发布端）。
- 机器人三路源：`0.0.0.0:5555`（`realsense_ego_server.py`）在跑；`0.0.0.0:5557` 由控制器在跑，用 `.venv-native`
  的 pyzmq 订阅 `g1_debug` 实测 6 秒 301 包、字段完整（`md_wla.body_observation.v1`）；**`5561` 无监听**。
- 手部代理 `revo2-physical-agent.service`：`Active: failed`，09:41:45–09:43:26 连续 5 次
  `launcher refused: no sonic_deploy heartbeat on tcp://127.0.0.1:5557; start the body controller before the hand agent`，
  触发 systemd 启动上限（`Start request repeated too quickly`）后停留在 failed，且单元为 disabled。
  根因是**顺序**：代理先于控制器启动（policy 模式要求控制器心跳）。单元 `ExecStart` 已是 policy 形式
  （`--command-source policy --controller-id pico-revo2-policy-r1`）。

### 归因

一条因果链，不是两个独立故障：代理不在 → Thor 三路发现 20 秒超时 → Thor 不绑定 5556、不发布任何行 →
控制器守卫 `native/md_wla/lease_guard.hpp` 的 `kInitialObservationWait = 300 s` 到期 →
`md_wla_initial_observation_wait_timeout` → 控制器按正常停止路径退出（看起来像「自己停掉」）。
10-15 那三次约 300 秒退出是同一件事；当时旧二进制不打印 `guard_fault`，无法归因。

### 本次代码/文档改动（未提交）

- `scripts/md_wla_thor_start.py`：三路发现失败的报错改为点名每路源的状态（「无可用消息」还是「曾新鲜但已过期
  + 当前年龄」），不再只给一句 deadline。
- `docs/md_wla_thor_robot_startup.md`：推翻 10-15 的 SIGHUP 推测，写明 `kInitialObservationWait = 300 s`
  与「没有行到达」和「所有行都被拒绝」在日志上不可区分；区分电机启动门（无定时器）与首行接收上限（300 秒）。
- `docs/md_wla_revo2_hand_control.md`：§3 第 3 步补上 `reset-failed`、代理必须先于失败退出的控制器启动、
  以及控制器 5 分钟首行预算的现场提示。

### 仍未验收

- 手部代理在控制器之后启动、双手串口被持有、`5561` 起发布、`hands_ready` 为 true：本节未启动任何服务，
  需要现场在控制器运行状态下执行（`sudo systemctl reset-failed revo2-physical-agent.service` 后启动）。
- 身体 + 双手动作链（`]`→`arm`→`enable`）与物理停止仍未验收。

---

## 追加（2026-10-16 上午后半，r6 控制器候选提升与手部命令 bug）

本节只追加。范围：Thor 与机器人两侧代码修复、`20261016-r1` 控制器候选构建/提升/生效；未做任何现场动作验收。

### 修掉的真 bug（`TypeError: 'int' object is not callable`）

- 现场 10:16:56 的 Thor 入口：三路发现通过、绑定 5556、发布 2 个身体包后崩溃，
  `hand_sent_by_mode: {"disarm": 1}`、`hand_mode: "arm"`、`published_body_packets: 2`。
- 根因：`scripts/md_wla_body_control.py` 的 `auto_hand_sequence` 调用 `hands.request_mode('arm', now_ns=now_ns())`，
  把**时钟函数调用结果**（int）传给了期望**时钟函数**的 `Revo2HandCommandSender.request_mode`（内部自己 `now_ns()`）。
  第一行到达、自动 arm 时抛错；`request_mode` 在抛错前已置 `self.mode = 'arm'`，所以报告看起来像"已经在 arm"。
- 修复：两处改为传函数本身（与 `request_hand_mode` 既有约定一致）；`tests/thor_ops/test_revo2_live_path.py` 的假 sender
  改为像真实实现一样调用 `now_ns`（并断言它是 callable）——把旧代码放回去，硬化后的测试立即失败
  （`callable(2931744835670530)` 为 False），确认测试真能抓住它。本地 129 项测试通过。
- 已同步：Thor `tools/md_wla_body_control.py`（`--replace`，其余仍 match），并顺带把 `md_wla_thor_start.py`
  的三路发现报错改成点名每一路源（"无可用消息"或"曾新鲜但已过期 + 年龄"）。

### r6 控制器候选：首行等待不再硬编码 300 秒

- 补丁（`native/md_wla/lease_guard.hpp` + `src/md_wla_deploy_kit/prepare_md_wla_native.py`）：
  `Guard::SetInitialObservationWait(Ns)`（必须在 `Start()` 前调用，运行后不可改）、`initial_observation_wait_` 成员、
  `PollLocked` 里 **0 = 无限等待**；新 CLI `--wla-initial-observation-wait-s <秒>`（默认 0），启动横幅打印生效值；
  新增 `ReportWlaWait()` 在 WLA 启动线程上每 5 秒打印 `guard_status`/`last_rejection`/`operator_start`/`lowstate_fresh`；
  `--md_wla-build-info` 增加 `initial_observation_wait_supported`/`_default_seconds`/`_status_logged`；manifest `wla_startup`
  增加 `initial_observation_wait` 块并更正"没有启动定时器"的错误说明（电机启动门无定时器 ≠ 首行接收无上限）。
- 机器人入口：`tools/md_wla_robot_start.py` 新增透传 `--initial-observation-wait-s`（不传则用控制器默认 0），
  指向新载荷 `assets/native-controller-20261016-r1/`；`tests/thor_ops/test_robot_start_argv.py` 新增 3 项测试。
- 构建与校验：`md_wla-native-20261016-r6` 远端构建 **passed**（configure 1.6 s / build 101.1 s，binary 5,870,520 字节，
  `controller_started false`、`decoder_rebuilt false`、`planner_downloaded false`）；
  `stage_md_wla_native_remote.py` 无设备校验 **deployment_passed true**（`build_info_returncode 0`、
  `initial_observation_wait_supported true`、`initial_observation_wait_default_seconds 0`、
  `stop_check_returncode 4`、`candidate_process_absent true`）。
- 提升：机器人 `assets/native-controller-20261016-r1/g1_deploy_onnx_ref`（SHA-256
  `a807a1a0fb730db73e0f706c2c98177af6c5d671dfd6b05a5deb1a07fbee59a2`）+ `promotion.json`（指向 r6 构建实验）。
  机器人 `tools/` 已按 `--replace` 同步（`md_wla_robot_start.py` written，回执
  `05c6ea34e5e7d20b5f2e2c124d04ade17794b445057068826881bd9f60c40bf2`）。
- 现场自检（无动作）：机器人 `tools/md_wla_robot_start.py --dry-run` 打印的 argv 指向新载荷且不带等待参数；
  加 `--initial-observation-wait-s 600` 时该参数按预期出现在 argv 里（未启动控制器，dry-run 不建目录）。
- 仍未验收：新二进制真机启动、`[WLA wait]` 行、`]`→`arm`→`enable` 动作链、物理停止。

### 待办（已与操作者确认的下一步）

- **Thor 发送端"等到人操作"**：`--duration-s` 上限不是定时器，而是测量出来的时钟映射有效期
  （`md_wla_clock_probe.py` 的 `MAX_VALIDITY_NS=120 s`、不确定度上限 20 ms 与原生线 `kMaxUncertainty` 同值；
  100 ppm 下 120 秒已用掉 12 ms）。做法是**分段重测钟**：后台并发探测、连续发布、旧映射到期前交接，
  运行由操作者在 Thor 终端 `stop`/Ctrl+C 结束（不自动限时）。要点：发布中断不得超过 500 ms
  （否则接收端 `md_wla_transport_timeout`）；新映射的 `local_start_ns` 之后才创建的会话计划才能用它，
  因此按 `plan.anchor_ns` 选映射而不是简单替换。尚未实现。

---

## 追加（2026-10-16 中午，Thor↔机器人链路是观测停滞的真正原因）

本节只追加。范围：`observations stale` 反复导致会话结束的归因、r7 控制器候选提升。现场临时启动过一次控制器做测量，测量结束已停止（见文末现场状态）。

### 先补可诊断性（本仓库代码）

- `scripts/md_wla_observations.py` 的 `R3SensorMixin` 新增 `freshness(now_ns)`：同时给出每个订阅端**最近一次出队**的年龄（`*_receipt_ms`）、每路**最近一次被接受**的样本年龄（`*_accepted_ms`）、手部命令租约是否有效，以及按运行时同一顺序判断的**第一个失败条件**（`blocking`）。旧的 `staleness` 只有接受年龄。
  动机：`camera_accepted_ms` 与 `camera_receipt_ms` 回答的是两个不同问题——"链路停了吗"与"我们自己还在接受吗"——只看后者会指错方向（11:30 那次就一度指向相机）。
- `scripts/md_wla_body_control.py` 的 `observation_ages` 优先取 `freshness`，停滞时写进报告（`observation_stale_last`）并最多每秒打印一行。测试：`tests/thor_ops/test_revo2_live_path.py` 新增 2 项（共 137 项通过）。

### 决定性测量（机器人空闲时段）

- **11:30 现场运行**（`md_wla-thor-fixed-20261016T033015`，body-only）：读数为
  `camera_receipt_ms=4.6…175.9`、`body_receipt_ms=21.9…213.3`、`feedback_receipt_ms=2.4…182.8`，
  但 `camera_accepted_ms=201…639`、`body_accepted_ms=55.9…442.8`、`hands_accepted_ms=30.6…432.3`，
  `hand_feedback_lease_ok=true`、`blocking=camera`。即：消息在出队，但**接受**落后 400-600 ms。
- **独立探针**（Thor 上直接订 5557/5561/5555，不经过接受逻辑，各 12 秒）：
  hands 47.2 条/秒、**11 次间隔 >200 ms、最差 393.7 ms**；camera 29.5 条/秒、**9 次 >200 ms、最差 392.2 ms**；
  两者的序号都不回退（hands 无丢帧，camera 只跳 1 帧）。**不同进程的两路同时出现约 390 ms 的到达间隔**。
- **链路**：机器人 `wlan0` 与 Thor `wlP1p1s0` 同在 `M-IoT`（802.11ax，574 Mb/s，两端 Power Management=off）。
  Thor→机器人 400 包 20 ms 间隔：`min/avg/max/mdev = 2.780/56.140/392.392/99.679 ms`，丢包 0.5%；
  60 秒 300 包复测：3 个样本 >200 ms（331/320/277 ms）集中在约 3 秒的一段（seq 62-78，其余时间 2-75 ms）。

### 归因

**接收端侧观测租约是 200 ms（`md_wla.deploy.brainco.transport.LEASE_NS`，同时用于相机/身体/双手与手部命令租约），
原生接收端的传输租约是 500 ms（`kTransport`）**。链路会周期性出现数百毫秒到数秒的拥塞段，期间 hands/camera
的到达间隔达到 380-393 ms，直接越过 200 ms 观测租约：发送端拿不到"新鲜"的三路观测 → 无法构造新请求 →
计划在替换到之前过期 → 发送端按契约停掉（`active plan expired before replacement; session cannot resume`），
接收端随后 500 ms 内 `md_wla_transport_timeout`。**这是 fail closed 的正确行为，不是本仓库的 bug**：
09:00-11:30 出现过的每一次 `observations stale` / `active plan expired` 都落在同一条链路上。

### 可选修复（按优先级，均需现场决定）

1. **有线**：机器人 `eth0` 目前无地址、Thor 也只有 WiFi 承载 192.168.103.x。把数据面移到直连网线（新子网）需要改约 6 处钉住的端点（机器人 `--zmq-host`、Thor `SOURCES`、`FIXED_BODY_BIND`、`COMMAND_ENDPOINT`、手部代理的 policy 端点，以及原生二进制里 `zmq_host` 的硬校验）——可以做成"配置项"而不是代码分支，但那是一次单独的、需要现场定地址的改动。
2. **换 WiFi**：专用 AP / 5 GHz / 减少同 SSID 上其它设备（`M-IoT` 是共享 IoT SSID）。两端省电已关，问题在空口拥塞。
3. **减少自身空口占用**：只有相机流占量（约 1.5 MB/s，30 fps），而历史采样只需要 2 Hz 量级；降低相机发布帧率/质量可能同时降低小报文被队头阻塞的概率。需与 AGX 遥操共用该相机流，属现场决定。

### r7 控制器候选（操作者启动的归因）

- 补丁新增：`ReleaseWlaMotionServiceForStartup` 在释放前打印 `[WLA] releasing motion mode: form=… name=…`，
  释放被拒时打印 `[WLA] motion mode release rejected: code=… form=… name=…`；`CheckMode` 失败同样打印返回码；
  manifest 增加 `motion_mode_logged`。
- 构建 `md_wla-native-20261016-r7` **passed**（controller_constructed false、decoder/planner 未重建）；
  无设备校验 `deployment_passed true`；提升为 `assets/native-controller-20261016-r7/g1_deploy_onnx_ref`
  （SHA-256 `05109e539540ae81a887eb760a84c46f58db377317f93f26906e3d0a70e6ae16`）+ `promotion.json`；
  `tools/md_wla_robot_start.py` 指向 r7 并已同步（dry-run 确认 argv 指向 r7）。
- 现场 11:21 的 `md_wla_startup_release_mode_failed` 当时无法归因；同日的只读查询 `tools/md_wla_robot_mode.py`
  在 11:26 返回 `CheckMode code=0 name=<empty>`（无活动模式），说明那次失败与"当时有模式且释放被拒"有关，
  r7 起这一类会直接打印模式名与返回码。

### 现场状态（本节结束时）

- 测量用的控制器（tmux 会话 `wla`，r6）已停止，tmux 会话已删除；机器人无 `g1_deploy` 进程、无 5557 监听。
- 相机 5555、手部代理 5561 未改动；未按任何操作者键，未发生任何电机写入（`motor_startup=0`）。

---

## 追加（2026-10-16 中午后半，数据面地址改为可配置 + r8 提升）

本节只追加。范围：Thor↔机器人数据面的地址配置化（为直连网线做准备）、新原生候选 r8 的构建与提升。
现场未启动任何控制器或动作（本轮全部离线与只读校验）。

### 动机

上一节确认链路是观测停滞的根因（`M-IoT` WiFi 周期性数百毫秒拥塞，越过 200 ms 观测租约）。
换有线原本需要改六个入口加一处原生硬校验，因此先把"地址"变成配置项，端口/topic/契约一概不动。

### 改动（本仓库代码）

- 新增 `scripts/md_wla_addresses.py`（仅标准库，两台主机各一份并列入同步清单 `SHARED_FILES`）：
  唯一的显式 IPv4 解析器（拒绝主机名、`0.0.0.0`/广播、前导零、非显式端口），以及各线上端口常量。
- 机器人：`md_wla_robot_start.py --thor-address`（身体 token 订阅对端）、
  `revo2_physical_agent_launcher.py --thor-address`（手部命令订阅对端，unit 里追加即可）。
- Thor：`md_wla_thor_start.py --robot-address/--thor-address/--robot-ssh`（三路观测对端、
  本机两个绑定地址、时钟探测 SSH 目标默认跟随数据面）、`md_wla_clock_probe.py --robot`、
  `md_wla_passive_sensors_r1.py --robot-address`；`md_wla_body_control.py` 与
  `md_wla_revo2_live.py` 的绑定校验从"必须等于 192.168.103.188"改为"必须是显式 IPv4"，
  保留端口冲突拒绝（`RESERVED_PORTS` / `WIRE_PORTS`）。
- 原生：`native/md_wla/lease_guard.hpp` 新增 `ValidIpv4Literal`，
  `prepare_md_wla_native.py` 把两处 `zmq_host != "192.168.103.188"` 换成该检查（端口/topic/模式仍钉死），
  帮助文本与 manifest 同步（`zmq_host_configurable: true`）。
- 测试：新增 `tests/thor_ops/test_addresses.py`（9 项：解析器接受/拒绝、机器人入口、
  手部代理、Thor sources/site profile、时钟探测目标、以及**用 `main()` 驱动入口**证明参数确实被注册）；
  `tests/native/lease_guard_wait_check.cpp` 增加第 6 项 IPv4 检查；
  `tests/deploy_kit/test_sync_deployment.py` 的"两台主机文件集互不相交"改为"交集正好是 `SHARED_FILES`"。
  本地 146 项测试通过。
- 文档：`docs/md_wla_thor_robot_startup.md` 新增 §2「数据面地址（无线或直连网线）」，
  含两端 `--thor-address`/`--robot-address` 对照表、换线步骤与三个注意事项（时钟探测的 known_hosts、
  管理面不动、需要 r8 及以后）；其后各节顺延重编号。

### 一次值得记录的失误

第一次给 `md_wla_thor_start.py` 加三个 CLI 参数时，`str.replace` 未命中而我没有断言计数，
参数**没有注册**，但 `run()` 已经在读 `args.robot_address`——真实调用会 AttributeError。
测试里新加的"用 `main()` 驱动入口"的正是不允许这种情况再发生的检查（文本级断言挡不住它）。

### r8 控制器候选

- 构建 `md_wla-native-20261016-r8` passed（controller_constructed false，decoder/planner 未重建，binary 5,879,040 字节）；
  无设备校验 `deployment_passed true`，`build_info.zmq_host_configurable true`。
- 提升为 `assets/native-controller-20261016-r8/g1_deploy_onnx_ref`
  （SHA-256 `f50ba12e612e19e3416055d5c15be88339d999ab8e90a710e445fbcde105d301`）+ `promotion.json`；
  `tools/md_wla_robot_start.py` 指向 r8。
- 两台主机 `tools/` 已同步：Thor 写入 `md_wla_addresses.py`/`md_wla_thor_start.py`/`md_wla_body_control.py`/
  `md_wla_revo2_live.py`/`md_wla_clock_probe.py`/`md_wla_passive_sensors_r1.py`；
  机器人写入 `md_wla_addresses.py`/`md_wla_robot_start.py`/`revo2_physical_agent_launcher.py`。
- 现场只读校验：机器人 `--dry-run` 默认 `--zmq-host 192.168.103.188`、加 `--thor-address 10.42.0.2` 时输出该地址、
  传主机名被拒；手部代理 `--print-argv` 在 `--thor-address 10.42.0.2` 下输出 `tcp://10.42.0.2:5560`，
  缺省仍为 `tcp://192.168.103.188:5560`；Thor 侧模块在 bridge 环境导入正常。
- 仍未验收：真实网线链路、`--robot-ssh` 换到线后的时钟探测、以及有线下的整链动作。

---

## 追加（2026-10-16 下午，r10 两键接管 + 会话入口）

本节只追加。范围：`]` 站直/`[` 交权与手部 enable 门（原生 r10）、机器人侧一键会话入口（Part 1）。

### 根因：WLA 模式下 `state="enabled"` 根本不可达

- 代理侧只在心跳 `state == "enabled"` 且无 estop/fault 时允许 arm，否则 `force_disarm("body_control_not_enabled")`
  （`runtime/hand/.../revo2_control/sonic_physical_agent.py`）。而 `enabled` 只有 `EvaluateCompletedControlTick()` 能产出，
  它要求输入接口报告 `source_is_zmq_manager=true`；只有 `ZMQManager` 覆盖该查询。
- 既有 WLA patch 在 CONTROL 分支里用 `if (wla_guard_) { PublishBodyControlStatus(kArmed, …) } else if …` **整个短路**了
  评估器分支，所以 WLA 的心跳永远停在 `armed`：手部因此永远无法 arm/enable。这与当天早些时候的端点不一致（WiFi/有线）
  是两个独立原因，后者已在 r8/r9 一并修掉。

### 原生 r10：两键接管

- `]` 只负责许可 `InitControl()`（3 秒 ramp 到 `default_angles`=默认站立姿态）；`WAIT_FOR_CONTROL → CONTROL`
  的转换新增交权门，且该 case 其余部分（心跳、状态）继续运行，所以站立期间心跳仍在但为 `armed`。
- 新键 `[`（baseline 键表未占用）：与 `]` 同规则，**必须当时有一条当前有效行**；用计数器而非布尔，
  控制循环只认"ramp 完成之后"发生的按键，因此 ramp 期间误按不会把停留期抹掉。
- 共享的进程内状态放在新头文件 `native/md_wla/wla_handover.hpp`（`press_seq`、`last_applied_ns`），
  由端点（收键）与控制循环（知道是否真的写了电机）共享；写入点记录在 `PublishIfApplicable` 的 lambda 里。
- 交权之后 CONTROL 尾部的发布改为：`wla_handover_done_ && 最近一次应用的行在 150 ms 内` → `kEnabled`，
  否则 `kArmed`。这是"一次 CONTROL tick 完成且应用的输入新鲜"的等价陈述，也正是代理所需的 enable 前提。
- 可观测：`[WLA stand] default standing pose reached; press [ …`、`[WLA stand] handover: applying Thor tokens after N ms of standing`、
  `[WLA stand] handover key accepted with a current row (press N)` / `ignored: no current applicable row`；
  关闭行增加 `stand_reached=` 与 `handover=`。
- 构建 `md_wla-native-20261016-r10` passed、无设备校验 `deployment_passed true`；提升为
  `assets/native-controller-20261016-r10/g1_deploy_onnx_ref`（SHA-256
  `c4fc18b6e423a97b8e9488256a1ee200cd156466b4883f4cb881260deeb64230`）+ `promotion.json`；
  入口指向 r10 并已同步机器人；`KEYS` 操作提示同步改写为两键流程。

### Part 1：机器人侧会话入口（本仓库代码）

- `scripts/md_wla_robot_start.py`：新增可选的 `SessionHooks`（默认 no-op）与 `before_controller`/`after_controller`
  两个调用点，现有 CLI 与行为不变——会话入口复用同一套资产校验、启动锁、占用检查、argv 与控制器生命周期。
- 新增 `scripts/md_wla_robot_session.py`（仅标准库）：相机两层检查（5555 LISTEN + 用 `runtime/hand/venv` 解释器
  确认帧与 `frame_metadata.ego_view`）→ 以子进程起手部代理（固定 run id + `--thor-address`，launcher 不再读心跳）
  → 调用控制器入口并传 hooks → 退出时 SIGTERM launcher（它关代理 stdin，代理干净收手，超时后 SIGKILL）。
  排他：systemd 手部 unit `active` 时拒绝；报告如实标注 `serial_ports_opened: true`、`services_changed: false`。
- `scripts/md_wla_robot_mode.py`：新增只读 body-control 心跳查询（用 hand venv 的 zmq+msgpack），
  打印 `state/run_id/estop/fault/lease_ms`，便于核对 `disarmed → armed → enabled`（`--no-body-heartbeat` 可跳过）。
- 测试：新增 `tests/thor_ops/test_robot_session.py`（12 项，全 fake：相机两层拒绝、单属主拒绝、代理 argv、
  hooks 启动与停止、未就绪即停、dry-run 不启动任何东西、转发 argv）；本地 162 项通过。
- 同步清单加入 `md_wla_robot_session.py`。

### 尚未完成

- 机器人 `tools/` 已同步：`md_wla_robot_session.py`（新增，observed `null`→written）、更新后的 `md_wla_robot_start.py`
  （r10 指针 + hooks + 两键提示）与 `md_wla_robot_mode.py`（心跳查询）；回执
  `837f044d89acac76a2c9e397843efbc008454be36c4dcd2df996a95f47807b00`。
- 机器人只读自检（`tools/md_wla_robot_session.py --dry-run`，未启动任何进程）：相机检查当场拦下
  `camera holds port 5555 but published no frame within 10.0 s`（当天第二次遇到"在监听但没帧"），
  并打印了两条将要启动的 argv（代理带固定 run id 与 `--thor-address 192.168.123.222`；控制器入口转发同样的地址）。
  本地 162 项测试通过。
- 现场两键流程验收（`disarmed → ] → armed 站立 → [ → enabled → arm/enable`）待现场执行；
  原生状态机无法本机单测，依赖生成期 exact-match 替换 + r10 构建/无设备校验 + 现场验收。

---

## 追加（2026-10-16 傍晚，两键流程在真机上走通到站立；右手串口中途掉线）

本节只追加。范围：r11 按键 latch 的现场效果、站立阶段首次真机验证、以及暴露出的手部串口稳定性问题。

### 现场结果

- r11 生效：按 `]` 后控制台出现 `[WLA key] takeover requested (row_current=1)`，随后 `Init Done`、
  `[WLA stand] default standing pose reached; press [ to hand over to Thor tokens`；
  关闭行 `motor_startup=1 normal_command_written=1 stand_reached=1 handover=no
  guard_fault=md_wla_transport_timeout`。即：**两键流程的第一半（站直并保持）在真机上成立**，
  机器人确实被 ramp 到默认站立姿态并写了电机命令；`handover=no` 说明 `[` 还没按，故障先到。
- 结束原因：**右手串口在运行中掉线**（slave 127）：
  `read_input_registers(address: 2000, count: 24) failed: Transport(Kind(BrokenPipe))` →
  `write_multiple_registers(...) failed: Transport(Os { code: 5, Input/output error })`；
  代理自报 `{"domain":"tactile","side":"right","state":"degraded","motor_control_continues":true}`。
  手部反馈随之停更 → Thor 侧观测租约越界 → 发送端按契约停 → 控制器 `md_wla_transport_timeout` 停机。
  同段还出现两次 `enable_low_latency failed: Os { code: 25, Inappropriate ioctl for device }`。
- 这是当天第三次手部 USB 事故（左手 `EIO`、右手适配器 `ttyUSB1` 整个消失、现在右手 BrokenPipe/EIO），
  两次都发生在 `1-2.3.x` 这条**两级外接 hub 串**上。手部反馈的稳定性是整段动作的前提：
  它一停，Thor 就无法装配观测，`[` 交权也无从继续。

### 本次代码改动

- `scripts/md_wla_robot_session.py`：把代理的运行期健康行**当场**回显并留证——
  `physical_agent_error` 与 `physical_agent_status.v1` 里 `state=degraded` 的行会立刻打印
  `[session] hand agent: degraded: {…}`（此前只有当代理退出时才看得出问题），并把最多 20 条写进本次运行报告
  `hand_agent_status_events`。本地 167 项测试通过（新增一项专门钉这条可观测性）。
- 说明：本次故障期间控制器与代理进程本身没有卡顿（黑盒记录器在同期 176 秒里 0 次 STALL，
  camera 0–33 ms / body 4–9 ms / hands 3–21 ms，load 0.83），所以当天早些时候那种 1–3 秒
  进程冻结本次未复现；这次的停止链是纯粹的右手串口掉线。

### 待办（现场硬件优先）

- 重插两个手部适配器，最好**直插机器人本体**（绕开两级 hub），检查 hub 供电与线材；
  若可能，把手部适配器换到另一条根总线（Bus 02）的端口，避免与 Bus 01 上的 BT/WiFi 模块共用。
- 硬件稳定后重跑：`]` 站直 → 等 `press [` 提示 → `[` 交权 → 观察 `hand agent: degraded` 是否再出现。

## 追加（2026-10-16 18:02–18:12，换 hub 后复测：两个适配器被同一次 -110 打掉）

本节只追加。范围：换 hub 并重启后的只读复核、第二次起链尝试、以及把故障判定为硬件（hub 供电面）。

### 现场结果

- 换 hub 后首次只读探测（约 18:02，相机未运行）**成功**：`2.3.1`(ttyUSB0)+126 → `BCXTL1357J2500013`
  （MediumLeft，固件 `1.0.16.U`），`2.3.3`(ttyUSB1)+127 → `BCXTR1357J2500010`（MediumRight，固件 `1.0.22.U`）。
  启动器据此把 `--left-port`/`--right-port` 与 `--*-adapter-id-path` 改回 `2.3.1`/`2.3.3`，机器人 `tools/` 已同步并核对哈希一致。
- 18:08 起链（会话入口先起相机、再以子进程起手部代理）失败：preflight 里两侧 `identity_valid=true`、
  左右端口解析正确（左 `ttyUSB0` / 右 `ttyUSB1`）、`serial_ports_opened=false`、`occupied_by=[]`，
  随后 4 次 `Failed to open Modbus: I/O error`，左 worker 报
  `left_worker_fault:connect_or_identity_failed:SDKOperationTimeout: connect timed out after 8.000s`，
  会话在起控制器之前终止（`Startup failed: hand agent did not become ready`）。
- 18:12 复测（只读探测，四个组合：两个端口 × slave 126/127）：端口节点仍在、`by-path` 仍是 `2.3.1`/`2.3.3`、
  `fuser` 无属主，但四个组合**全部** `Failed to open Modbus context: I/O error`。
  即 tty 节点存在而底层 USB 设备已失效，`open()` 返回 `EIO` 而非 `EBUSY`，需要物理重插才能恢复。
- 内核日志给出机制：开机 11–15 秒首次 attach 完全正常（`1-2.3.1` → ttyUSB0、`1-2.3.3` → ttyUSB1，无 `-110`）；
  开机约 585–591 秒（落在本次起链的时间窗内）`1-2.3.1` 与 `1-2.3.3` **同时**成串
  `failed to send/receive control message: -110` 与 `ch341-uart ttyUSB0/1: failed to read modem status: -110`。

### 判读

- 不是配置或左右映射问题：同一对端口十几分钟前刚读到两只手的完整设备信息，本次 preflight 也解析正确。
- **承载双手的 hub 是总线供电（现场确认）**；两个下游端口在同一个瞬间一起出现控制传输超时，指向 hub 上游链路/供电面，
  而不是某个适配器或某根线坏了。相机在 Bus 02 走 5 Gbps 视频、手在 Bus 01，两条根总线同时受影响，进一步支持“上游供电”而非“单端口”。
- 恢复方式：物理重插适配器（机器人侧断电最稳）。`modprobe -r ch341 && modprobe ch341` 无效，前一次还导致端口节点整体消失。

### 待办（硬件优先，接上节）

- 换成**自供电（带 DC 输入）的 hub**，或给现 hub 补外部供电。总线供电 hub 挂 5 Gbps 相机加两个适配器，出现 `-110` 是典型症状。
- 把两个手部适配器分散到与相机不同的根总线，减少同一上游端口的电流叠加。
- 隔离试验以确认触发负载：只起相机、不起手部代理，用只读探测看手部链路是否被打掉；再只起手部代理、不起相机对比。
- 链路恢复后先跑只读探测确认两端都能读设备信息，再起整条链；起链后盯 `[session] hand agent: degraded`。

## 追加（2026-10-19 上午，11:21 那次失败：r12 重建证明与 r11 同码，故障回到链路）

本节只追加。范围：Thor 模型服务恢复、11:21 起链失败、重建 r12 的等价性核对。

### 现场结果

- Thor 的 `md-wla-brainco-approved-r2.service` 在 10-16 20:19 是**正常停止**（`state: stopped`，退出码 0），周末一直没跑；
  10-19 10:33 重新启动，`model_loaded`（42 秒，页缓存热）、`/receipt` 与 `md_wla_thor_ops.py status` 均报
  `model_loaded: true` / `interface_ready: true`。
- `recorded-smoke` 预热**不可用**：`BridgeError: response plan is future or expired`。录制资产的时间锚点属于更早的
  Thor boot（`original_recorded_anchor_ns=6773375603602`），映射到当前 boot 的 1 秒窗口之外。
- 11:21 起链：手部代理这次完整就绪（`hands_ready` 左右均 true，`hand arm: automatic`，开头
  `hand_feedback_lease_ok=True`），相机检查通过；随后 Thor 侧只在 2.5 秒内完成 4 次请求
  （两次预热 325/826 ms，两次真实计划 657/577 ms，都在 1 秒窗口内），**第 5 次请求根本没有发出**，
  3 秒后 `BridgeError: active plan expired before replacement` 退出，149 个身体包、59 条手部命令（停在 `arm`）。
- Thor 侧观测：`camera_receipt_ms` 一直 20–40 ms，但 `camera_accepted_ms` 冻在 50 ms 后线性增长；
  `body_receipt_ms` 从 148.9 → 1150.0 → 2181.3 → 3018.4 ms。发布循环在 stale 时按设计不发新请求
  （`md_wla_body_control.py` 的 `if stale: … continue`），所以是"没有新计划"，不是"计划被拒"。
  机器人侧随后因行停而失去当前 row，落到 `md_wla_startup_permission_or_release_failed` 兜底退出——这是后果。

### r12 重建的等价性核对（本轮的核心结论）

- 用当前工作树生成候选 `md_wla-native-20261019-r12` 并在机器人本机构建：`passed true`、97 秒、
  `decoder_rebuilt false`、`planner_downloaded false`、`controller_constructed false`；无设备校验
  `deployment_passed true`、`build_info_passed true`、`candidate_process_absent true`。
- 与部署中的 `assets/native-controller-20261016-r11/g1_deploy_onnx_ref` 比对：**`.text` 段哈希完全相同**
  （`07d6d0f1d220ec5b…`），整文件 SHA-256 不同只来自 `.rodata` 里嵌入的构建路径；`strings` 的 9 处差异全是
  r11/r12 实验目录路径。即 **r12 与 r11 是同一份代码**，r11 已经含有"在 INIT/WAIT/CONTROL 都发布
  `md_wla.body_observation.v1`"的补丁和 `[WLA obs] body observation gap` 诊断。
- 因此没有提升 r12 为新的 `assets/native-controller-*`，`tools/md_wla_robot_start.py` 的 `BINARY` 仍指向 r11。
- 两端 `tools/` 用同步工具 `--check` 核对：thor 与 robot 均 `changed: []`、`refused: []`，即部署代码已与仓库一致，
  本次同步是空操作（不是假设，是逐文件 SHA-256 核对结果）。

### 判读（修正此前"缺补丁"的推测）

- 机器人日志里没有 `[WLA obs] body observation gap` 行；该行只在 `Control()` 内发布失败时打印，
  而 MotionSwitcher RPC 被刻意放在独立的 `wla_start` 线程上。结合这一点，11:21 的 stalled 更可能是
  **接收侧链路**：机器人继续发布、Thor 没有收到。
- 这与 10-16 上午的环回测量一致（`cleanup_log` 上一节：Thor→机器人 400 包 20 ms 间隔，`max 392 ms`、
  两独立进程同时出现约 390 ms 到达间隔；`M-IoT` 是共享 SSID，相机流约 1.5 MB/s）。200 ms 观测租约对上
  数百毫秒的到达间隔，就会走"stale → 不发新请求 → 计划过期"这条 fail-closed 路径。
- 待验证的决定性测量：在机器人本机订阅 `5557` 的 `g1_debug` 统计每秒条数，同时看 Thor 的 `body_receipt_ms`。
  若本机持续有流量而 Thor 的 receipt 变老，则确认是链路；若本机也安静，则回到"控制线程没有发布"，
  需要在 `Control()` 之外加发布或记录 `Control()` 的调用间隔。

### 待办

- 决定性测量（上一条）之后再决定动网络（有线数据面 / 专用 AP / 降低相机帧率）还是动控制器发布路径。
- `recorded-smoke` 预热需要当次 boot 录制的请求资产；跨 boot 复用会得到 `response plan is future or expired`。

## 追加（2026-10-19 中午，测量结论与放宽观测租约）

本节只追加。范围：机身发布与链路到达的对照测量，以及由此引入的 `--observation-lease-ms`。

### 测量（机器人本机 vs Thor 远端，同时订阅 5557 `g1_debug`，各 30 秒）

- 现场布置：机器人上以 tmux 起 r11 控制器，仅进入 `[WLA wait]`（无行、无电机写入），相机服务保持运行；
  两端各起一个只读 SUB，统计每秒条数与到达间隔。
- 机器人本机：1501 条，30 秒全是 `50`/秒，间隔 `p50 20.0 / p95 20.2 / max 20.4 ms`，**超过 200 ms 的 0 次**。
- Thor 远端：1499 条，`p50 19.2 / p95 24.6 / max 387.1 ms`，**超过 200 ms 的 20 次**；
  每秒分布成对出现（`38/64`、`39/61`、`41/59`、`43/57`、`46/54`），即约 1 秒停顿后一次补发。
- 判读：控制器在 WAIT 阶段就以 50 Hz 稳定发布 `md_wla.body_observation.v1`（这同时证明 r11 的两键/发布补丁是生效的），
  两侧收包总数一致说明**没有丢包**，是到达被推迟。200 ms 的观测租约对上 387 ms 的到达间隔，就会走
  “stale → 不构造新请求 → 3 秒后计划过期”的 fail-closed 路径。正式跑时同方向还叠着约 1.5 MB/s 的相机流
  与 30 Hz token、20 Hz 手部命令，所以实际中断比空载测量更大（观测到 `body_receipt_ms` 到 3018 ms）。

### 改动：`--observation-lease-ms`（默认 200，允许 1–1000）

- `scripts/md_wla_observations.py`：新增 `DEFAULT_OBSERVATION_LEASE_MS=200`、`MAX_OBSERVATION_LEASE_MS=1000`、
  `observation_lease_from_ms()`；`R3SensorMixin` 重写 `require_fresh()` 用本次运行的租约执行同样的四条检查
  （camera / body / hands / hand feedback），`_camera()` 的相机-身体配对、`freshness()` 的判定与
  `hand_feedback_lease_ok` 也改用同一上限，并在报告里打印 `observation_lease_ms`；
  `make_r3_sensors(..., observation_lease_ms=...)` 负责校验。
  安装包里的 `LiveSensors.require_fresh` 仍硬编码 200 ms，这里显式覆盖而不是改站点包。
- `scripts/md_wla_stream_runtime.py`：`ShadowSource` 与 `run_capture` 透传该值；
  `scripts/md_wla_body_control.py` 在报告里记录生效值；`scripts/md_wla_thor_start.py` 新增
  `--observation-lease-ms`（`check_options` 校验 1–1000），发现窗口的“三路同时新鲜”判定也用同一个上限，
  `entry_args` 与 `launcher_report.json` 都带上该值。
- 接收端未改：1 秒计划窗口、行有效期、`kRowHoldSlack=1 s`、`expires=anchor+3 s` 仍是原生控制器常量，
  所以放宽只影响“允许多旧的测量构造计划”，不会让过期的行被接受。
- 测试：新增 `tests/thor_ops/test_observation_lease.py`（14 项：默认值、范围拒绝、默认 200 ms 仍拒绝 300 ms、
  放宽后接受、四条检查逐条仍会拦住、`freshness` 报告生效值与阻塞线路）；`tests/thor_ops/test_revo2_live_path.py`
  的 fake `FeedbackCache` 改成带 `packet`/`received_ns` 的新契约。本地 181 项通过。
- 部署：`sync_deployment.py --host thor --replace` 写入 4 个文件（`md_wla_observations.py`、
  `md_wla_stream_runtime.py`、`md_wla_body_control.py`、`md_wla_thor_start.py`），随后 `--check` 为 `changed: []`；
  机器人的 `tools/` 未变（`--check` 同样 `changed: []`）。Thor 上 `--help` 已能看到新参数。
- 边界：放宽是临时让步，不是链路修复；数秒级中断仍会停机，仍应按链路方案处理。

### 同日决定：默认值改为 500 ms，并加短入口

- `DEFAULT_OBSERVATION_LEASE_MS` 由 200 改为 **500**：现场判断不该每次靠参数记着放宽。接收端契约（每路 200 ms）
  未变，`--observation-lease-ms 200` 可逐次恢复；允许范围仍是 1–1000。默认值与理由写进
  `md_wla_observations.py` 的常量注释、`--help` 与 `docs/md_wla_thor_robot_startup.md` 的“观测租约”小节。
- 新增 `scripts/md_wla_thor_live.sh`（随 `sync_deployment.py` 发布到 Thor 的 `tools/`）：固定
  `releases/md_wla-revo2-job65887-step2200/bundle`、`--accept-host-observed-diagnostic`、两个 permit 与
  `--hand-controller-id pico-revo2-policy-r1`，自己 `source .venv-md_wla-bridge/bin/activate`，从任意目录用
  `bash tools/md_wla_thor_live.sh '<指令>' [时长] [额外参数]` 即可。两个 permit 仍显式写在脚本里而不是做成隐式开关。
- 测试：`tests/thor_ops/test_observation_lease.py` 更新为“默认 500、显式 200 仍拒绝 300 ms、默认接受 300 ms 突发”；
  `tests/deploy_kit/test_sync_deployment.py` 新增一项，钉住短入口必须保留 bundle、两个 permit、controller id 与
  `--accept-host-observed-diagnostic`。本地 182 项通过。

### 同日：机器人侧 run id 也给了默认值

- 动机：控制器与手部代理必须用同一个 `--body-control-run-id`，现场每次都手打同一个常量；漏一处就变成
  `body control run_id does not match this run`。
- `scripts/md_wla_robot_start.py`：新增模块常量 `DEFAULT_BODY_CONTROL_RUN_ID =
  20261015000000000000000000000000`，`--body-control-run-id` 的默认值改为它（`--thor-address` 默认不变，
  仍是无线地址 `192.168.103.188`），解析器抽成 `build_parser()` 以便本地测试；库函数
  `native_argv(session, out)` 不传 run id 时仍保留“由控制器自己生成”的行为。
- `scripts/md_wla_robot_session.py`：`--body-control-run-id` 由 `required=True` 改为默认同一个常量
  （常量从 `md_wla_robot_start` 取，避免两处各写一份）。
- 测试：`tests/thor_ops/test_robot_start_argv.py` 新增“CLI 默认钉住共享 run id 且 `--thor-address` 仍为 None”、
  “显式值仍然优先”；`tests/thor_ops/test_robot_session.py` 新增 dry-run 不带参数时两条 argv 都带上默认值。
  本地 185 项通过。
- 部署：`--host robot --replace` 写入 `md_wla_robot_start.py`、`md_wla_robot_session.py`，复查 `changed: []`；
  机器人上 `--dry-run` 实测：
  `would start hand agent: … --body-control-run-id 20261015000000000000000000000000 --thor-address 192.168.103.188`、
  `would run controller entry: python tools/md_wla_robot_start.py --permit-controller-start
  --body-control-run-id 20261015000000000000000000000000 --thor-address 192.168.103.188`。
- 现场状态：这次 `--dry-run` 顺带暴露相机服务在 12:04:57 以
  `RuntimeError: Frame didn't arrive within 1000` 失败（`Result=exit-code`，5555 已关闭），
  需要 `reset-failed` 后重启，必要时重插 RealSense；与本次改动无关。

## 追加（2026-10-19 13:16，有线链路下第一次真正站立并交权：卡在手部串口故障）

本节只追加。范围：有线数据面切换后的现场验证、两键流程首次在真机上走完、以及暴露出的
“一只手上报 fault 就冻结整条观测管线”的耦合。

### 有线链路与发布负载的对照测量

- 切换方式：Thor 的 `enP2p1s0` 已有 NetworkManager 配置 `192.168.123.222/24`（autoconnect），
  接到机器人 `eth1` 所在网段后即生效；机器人侧不改地址。两端 `ip route get` 均为直连、`ip neigh` 为 REACHABLE。
- 空载（控制器在 `[WLA wait]`、相机在内网跑）：机器人本机 50 条/秒、Thor 跨线 50 条/秒，
  两者 `max gap` 20.5 / 20.6 ms，>200 ms 次数为 0。
- 带发布负载但不按 `]`（两个 permit 全开、20 秒窗口，入口报告 `published_body_packets: 831`）：
  两端仍然 50 条/秒、`max gap` 26.9 / 24.8 ms，`observation_stale_pauses: 0`、`observation_stale_max_ms: 0.0`。
- 结论：机器人→Thor 的突发排队在有线链路下消失；之前把 `body_receipt_ms` 涨到 2.9 秒归因于链路是对的，
  但那只解释了 WiFi 时代；有线之后仍出现的停滞另有原因（见下）。

### 13:16 那次：站起来了、交权了、跑了 1–2 秒后退出

- 机器人：`]` → `Init Done` → `[WLA stand] default standing pose reached`（停留 14.4 秒）→
  `[WLA key] handover requested (press 1, row_current=0)` →
  `[WLA stand] handover: applying Thor tokens after 14420 ms of standing` →
  `[Control] transitioning to CONTROL`，随后 `Loop timing - LowState age 3.428ms … Policy: 2497us,
  Obs 2 Motor Command: 2754us`（控制环本身健康），关闭行
  `motor_startup=1 normal_command_written=1 stand_reached=1 handover=yes guard_status=3
  guard_fault=md_wla_transport_timeout`。
- 机器人同段的手部日志：左手 `touch_status_error` → `ready`；右手
  `transport_recovering: … slave[127] read_input_registers(address: 2000, count: 24) failed`；
  左手 `tactile_transaction_timeout`；`slave[126] write_multiple_registers(address: 1034, …) timeout`；
  以及 18 次 `Failed to decode response frame: Invalid function code: 0x00`、一次 `Invalid CRC`、
  一次 `Successfully decoded frame after dropping 18 byte(s)`。该次手部运行目录
  `runtime/hand/runs/physical-service-20261019T131350Z/sdk-operations.jsonl` 共 116,086 条操作、4 条失败，
  全部在右手（`sdk.modbus_open`、`sdk.get_device_info`、`sdk.get_motor_status`、`read_state`）。
- Thor：三路**回执**全程新鲜（`body_receipt_ms` 10–15、`camera_receipt_ms` 13–22、`feedback_receipt_ms` 13–17），
  但 `hand_feedback_lease_ok=False`、`hands_accepted_ms` 与 `camera_accepted_ms` 冻结在约 2.6 秒，
  最终 `active plan expired`。报告里 `published_body_packets: 1138`、`hand_commands_sent: 441` 是入口在
  机器人退出后继续空发的部分，不代表控制时长。

### 判读

- 有线链路与两键流程都成立：站立、交权、token 应用、控制环时延都正常。
- 退出链是：手部代理某一只手瞬时故障 → 反馈包带 `fault` → `feedback_measurements_ready()` **整包拒收** →
  没有新的手部样本 → 相机帧配不到租约内的手部样本 → 不再产生新计划 → 3 秒后计划过期 →
  行停 500 ms 后机器人 `md_wla_transport_timeout` 退出。根因仍是手部串口/USB 的稳定性（ch341 链路）。

### 改动：`--hand-state-hold-ms`（默认 0）

- `scripts/md_wla_observations.py`：新增 `DEFAULT_HAND_STATE_HOLD_MS=0`、`MAX_HAND_STATE_HOLD_MS=5000`、
  `hand_state_hold_from_ms()`；`R3SensorMixin` 新增 `hand_state_hold_ns()`/`hand_limit_ns()`，
  `require_fresh()` 与 `_camera()` 只对手部样本与手部反馈使用 `hand_limit = 租约 + hold`，
  相机与身体仍只用租约；`freshness()` 报告 `hand_state_hold_ms` 并用 hand limit 判定 `hands`/反馈。
  `make_r3_sensors(..., hand_state_hold_ms=...)` 负责校验。
- 透传到 `ShadowSource`、`run_capture`、`md_wla_body_control`（报告字段）与 `md_wla_thor_start.py`
  （新参数、`check_options` 校验 0–5000、`entry_args` 与 `launcher_report.json` 记录生效值）。
- 测试：`tests/thor_ops/test_observation_lease.py` 增加 5 项（hold 范围校验、hold=0 仍 fail-closed、
  hold 让 600 ms 的手部样本可用而 2100 ms 不可用、hold 不放宽相机/身体、`freshness` 报告与判定）。
  本地 191 项通过。
- 部署：`sync_deployment.py --host thor --replace` 写入 4 个文件，Thor 上 `--help` 已显示新参数；
  机器人的 `tools/` 未变。

## 追加（2026-10-19，r13 站立保持与手部确认竞争修复：尚未激活）

先更正此前记录中的过度结论：`Init Done`、`stand_reached=1` 只证明 r11 状态机计时结束，
不证明实机站立成功。操作者实际观察到阻尼和 `[` 后跳变；不能用旧日志覆盖这一物理观察。
同样，`right_applied_correlation_mismatch` 不是手部位置误差，也不能仅凭同时出现串口故障就判定为 USB 损坏。

### 实现

- 新增 `native/md_wla/standing_transition.hpp`：成功写入驱动的 3 秒插值、实测位置/速度收敛、
  连续 500 ms 确认、15 秒首次收敛超时、2 秒 joint-space 交权权重及每关节 0.5 rad/s 位置目标限速。
  这些是需现场资格验证的工程阈值，不是物理平衡保证。
- `prepare_md_wla_native.py`：WAIT 每 tick 重新生成本地站立保持命令并绑定当前 ticket，
  修复保留 INIT 末尾旧 ticket 后被 writer 拒绝的问题；不为旧模型命令换 ticket。
  仅有成功 DDS 写入才更新 precontrol/model 时间戳；只有完成过渡且确实写入的模型命令允许报告 enabled。
  新 `build-info` 带 `standing_transition_revision=13`，manifest 记录阈值与未验收的物理边界。
- 手部：新增 `src/md_wla_deploy_kit/revo2_agent_correlation_patch.py`，要求干净的固定基线
  `bbde633377f4c2e1771595d34867392e449b7470` 与完整源文件 blob
  `f2f860039a71f19af79e98b2f70ec616570a01c7`。在独立本地 checkout 中生成补丁，
  同侧同 session/seq 在途时不再派发并覆盖原记录。ACK、drop、cancel、recovery 的原处理保留，
  错误确认仍拒绝、原截止时间不延长。截止时间覆盖竞争已用部署源码离线复现；
  本次现场具体触发字段仍缺 actual/expected 记录，保留这一归因边界。

### 验证与部署状态

- 全套离线回归 **224 passed**，使用部署手部全文件作 blob/方法 AST 校验，并包含真实 C++ guard；
  新测试在 `tests/native/test_standing_transition.py`、`standing_transition_check.cpp`、
  `tests/deploy_kit/test_revo2_agent_correlation_patch.py`。
- 在机器人完整编译 r13：97.42 秒通过，大小 5,868,000 字节；decoder 未重建、planner 未下载。
  `--md_wla-build-info` 提前返回检查、候选进程不存在检查通过；`controller_constructed=false`、
  `hardware_io=false`、`robot_commands_sent=0`。
- 本地/机器人候选均在 `/tmp/md_wla-native-20261019-r13`。构建工具的机器人输出改为 `/tmp`，
  不再新增 `experiments`。候选尚待部署复核，暂保留以免重复构建；不能把临时路径提升为永久运行依赖。
- 未切换机器人启动器 BINARY（仍 r11），未改手部 launcher pin，未修改远端现役 checkout，未改/重启服务。
  手部补丁需审阅并成为独立提交后才满足现役 clean-HEAD 启动条件，不能直接指向未提交候选。
- 后续步骤和现场分阶段验收条件见当时的 r13 修复说明（该文档已清理，结论保留在 `deploy/g1/snapshots/pre-native-v4-20261021/source/`）。

## 追加（2026-10-19，手部修复独立发布，与 r13 配套部署）

本节记录实际切换，不把离线回归或未使能运行当成物理验收。

### 发布与激活

- 手部补丁生成器新增 `--release`：显式固定部署 bot 身份、提交时间、消息及两文件树，
  用无 hooks、无签名的 commit-tree 生成可重现的干净子提交，不提交部署主仓库其他未提交改动。
  发布提交为 `895d45a7f8945dc398b280cdee9ce4040f3bd8ff`，唯一父提交
  `bbde633377f4c2e1771595d34867392e449b7470`，只修改代理源文件（6 行 guard）和补丁回执。
- 代理源码 SHA-256 从 `7baa8485dc1495d4cc7ae7d6e5c681a89f47ce391b700b14ae06be3a3e6619a7`
  变为 `c1b56ec2a2c49fb6894d8cd5743f47082bbbba73ebac6496027b46943728b5c5`。
  经本地文件 fetch 导入机器人唯一 `runtime/hand/revo2-sonic-integration` 并 detached checkout，工作区干净。
  `revo2_physical_agent_launcher.py` 的 EXPECTED_COMMIT 同步更新；HEAD/clean 校验未关闭。
- r13 提升到持久的 `assets/native-controller-20261019-r13/g1_deploy_onnx_ref`，启动入口 BINARY 已更新。
  为移除临时构建路径，使用 patchelf 仅替换 RUNPATH 中 DDS 库路径，确认稳定共享库与构建库相同、
  `.text` 不变、ldd 无 `/tmp` 和缺失依赖。最终二进制 SHA-256 为
  `960dc4078e9e58736c18a77c55a58dfee3da7333ea846cfe1e420b15e1926ae1`。
  promotion.json 如实记录 `content_unchanged=false` 及重定位前后信息。
- 机器人 tools 同步写入两个启动器并逐文件复查 match；Thor tools 全部 match，不需更新或重启模型。
  THOR_ADDRESS 默认无线地址、body-control-run-id 默认值、现有停止门均未改变。
  README/启动文档的软件停止示例改为匹配 r13 二进制，而不是旧 r4。
- 回滚基线与资产保留：手部父提交仍在 canonical Git 对象库，r11 资产未删除；
  回滚必须同时恢复启动器 pin 和 checkout/BINARY，不能只改其中一处。
  配对发布回执在机器人 `service/release-r13.json`。

### 验证

- 部署仓库 **236 passed**（实际基线源文件与真实 native guard 参与）；机器人上使用手部 Python 3.10
  跑 parent/state/worker 三组无硬件测试 **138 passed**，没有安装/升级机器人依赖。
- 重启前首次联合未使能检查失败：左手就绪、右手 slave 127 设备信息寄存器 901 超时，未启动身体控制器。
  随后的单独 r13 未使能检查通过（1085 条身体测量、1085 条 disarmed、零电机命令）。
- 本轮期间机器人发生重启，新 boot id 为 `d5b38f20-e2e7-466a-afb7-d37d24f433d4`；临时构建树、
  发布候选、旧验证日志被清空。重启后确认持久资产和新 hand HEAD 均保留，r13 也不再依赖临时动态库。
- 当前启动实例上最终联合未使能检查通过：25 秒窗口内 1170 条手部反馈、1088 条身体测量和
  1088 条 disarmed 心跳。双手电机状态 disarmed、fault 空、last_applied_seq=-1。
  身体关闭行 `motor_startup=0 normal_command_written=0 verified_stand=0 blended_model_written=0`、退出码 0。
- 手部最终以 owner-stdin EOF 关闭，退出码 1 对应预期 `launcher_owner_channel_lost` 清理；所有 worker 已退出。
  初次重启后诊断直接 SIGTERM agent 主进程留下了其工作进程，已按唯一进程组和日志路径核实属主后清理；
  清理验收以随后 EOF 方式重测为准，没有改动生产启动器的关闭逻辑。
- 最终串口无属主、5557/5561/5562 关闭。未发 Thor 身体/手部目标，未注入 `]` 或 `[`。
  持久摘要在 `service/release-r13-validation-latest.json`，并并入 release-r13.json；
  当前临时原始日志为 `/tmp/md-wla-r13-validation-d5700d64d8`。

### 仍需现场验收的范围

- 右手触觉仍降级：`IncompleteTouchSensorMask`（expected 0x1f / got 0x0f）、
  `tactile_acquisition_disabled_after_transport_recovery`，motor_control_continues=true。
  电机反馈检查通过不代表触觉恢复或 USB/串口硬件问题消失。
- `]` 后实测关节收敛/持续保持、`[` 后物理跳变及动作中的 ACK 相关性仍需现场、有可靠支撑的分阶段验收。
  本轮未使能测试没有进入动作确认路径，不能把“没有出现 correlation fault”当作实机动作路径已验收。

## 追加（2026-10-19 晚间，r14 启动状态机源码修复：执行验证被工作区断连阻断）

### 现场新失败

- 操作者 19:22 贴回的 r13 日志包含 `verified_stand=0 blended_model_written=0`，证明是新版本的启动路径，
  但 `motor_startup=0 normal_command_written=0` 且故障仍为 `md_wla_startup_permission_or_release_failed`，
  未进入站立保持或模型交权阶段。Thor 随后失去身体/手部回执，计划过期。
- 源码确认：旧布尔释放流程把“此刻无适用动作行”、操作员/LowState 条件、RPC 失败都压成 false；
  调用方对 false 一律 fault。RPC 返回后的瞬时行空档也可触发该缺陷。
  现有日志没有细分阶段，尚不能唯一确认本次究竟是哪一个许可条件触发，不能把它直接归因于网络或串口。

### 本地改动

- 新增 `native/md_wla/startup_sequence.hpp`：await_request/query/release/settle/confirm/authorize/started/failed。
  每阶段 RPC 至多一次，缺当前行时等待并保留已完成阶段；5 秒 settle 改为非阻塞阶段计时。
  最终提交仍要在控制锁与 Guard::PublishIfApplicable 下重新验证新 ticket。
- STOP、撤销、LowState 失效、guard 的传输/计划/时钟故障、RPC 非零或异常保持不可恢复；
  不重置 guard、不续租、不复用旧 ticket、不重复已执行 RPC。SDK 单次 5 秒超时及原 500 ms 传输保护未改。
- `prepare_md_wla_native.py` 接入新状态机；移除两个笼统的误故障路径，增加逐 RPC 返回码、
  startup_phase/startup_wait 与 failed_from/last_rpc/rpc_returned/rpc_code 诊断。
  build-info 增加 startup_sequence_revision=14，保留 standing_transition_revision=13。
- 新增 `tests/native/startup_sequence_check.cpp`、`tests/native/test_startup_sequence.py`，
  覆盖 RPC 前后行空档、提交竞争、一次性释放/确认、每个阶段的停止/LowState/guard 故障、
  返回错误和异常来源；有 JSON 头文件时还覆盖真实 guard 的短暂空档与不可恢复传输超时。

### 验证和部署边界

- 执行通道先前没有返回输出，最新一次本地 pytest 调用明确返回
  `[deadline_exceeded] Workspace Disconnected`。本轮**没有新增测试通过、原生构建或部署完成的结果**。
  r13 的 236 项回归不能用于声称 r14 已通过。
- 操作者已离开办公室，本轮不再发起机器人连接、启动控制器或发送按键/动作。
  现役启动器与手部 pin 未改，现场仍 r13 + 895d45a7…。
- 本地实现、未执行测试及恢复后的构建/现场分阶段步骤见当时的 r14 启动诊断（该文档已清理）。

## 2026-10-21：冻结已验收 r17d，清理旧 native 候选

- 操作者确认 r17d 本地站立通过。先将精确 16 文件源码覆盖包、二进制、构建/提升回执及成功运行证据
  固定在 `releases/native-standing-r17d/`；机器人 r17d 资产同时保留源码覆盖包与验收标记。
  不宣称 Thor 或双手验收通过，不新增 Git commit。
- 检查 `/proc` 的可见 exe/cwd/maps、机器人 tools、systemd 单元和保留二进制的 ldd 引用后，
  删除 11 个未引用旧控制器资产（64,649,924 字节）：20261014-r1、20261015-r1、
  20261016-r1/r7/r8/r9/r10/r11、20261020-r16c/r17b/r17c。
  保留 r17d 与仍被旧通用入口引用的 r13；新 Thor 接入另建 r18。
- 本地删除 19 个已废弃 `/tmp/md_wla-native-*` 候选（27,116,145 字节）；冻结完成后，
  另删除 r17d 本地和机器人临时构建树。最终二进制/动态库不引用这些临时路径。
- 未删除任何实验运行记录、decoder/encoder/相机资产、手部 checkout、Python 环境或模型 checkpoint。
  Thor 已检查没有此类临时原生候选；模型服务未变，NAS 未操作，不声称全面清理完成。
- 精确删除清单：机器人 `service/cleanup-native-20261021.json`，工作站冻结目录下
  `cleanup-local.json`；新 r18 的临时构建树保留用于首次交权验收，不为每次实验复制代码。
- r18 实现、验证和现场步骤见当时的 r18 接入说明（该文档已清理，冻结证据在 `deploy/g1/snapshots/pre-native-v4-20261021/source/frozen-standing/`）。

## 2026-10-31：推理调度与动作连续性修复（本地完成，等待确认后同步）

- 用户确认训练数据回放正常、使用 SONIC v1.1。本轮以部署链路为修复对象，没有修改 checkpoint、
  归一化、sampler、decoder 或 G1 原生控制器。尚不能声称大幅摆臂已经由实机验证消除。
- 移除连续控制、录制预览和内存捕获中的 400 ms 最小请求间隔；上一轮完成且有新观测即可提交。
  同一时刻仍最多一个准备/推理任务，未完成的超时任务不会被另一个任务覆盖。
  重复观测被跳过，不重复编码/推理，也不因此中断会话。
- 本地复现并修复：HTTP 异常、模型预热或重复观测的结果处理提前返回，跳过当次仍有效的身体发送。
  现在推理结果处理和身体 tick 独立；1 秒有效期、30 Hz 计划行和 50 Hz 身体调度均保留，过期行不重播。
- 监控取样由控制循环每轮调用改为 20 Hz。缓存最后一次实际发送的行用于显示，并保留其原始时间，
  避免两次发包之间画面反复清空。推理服务默认使用 4 个 CPU 线程，可通过
  `MD_WLA_TORCH_NUM_THREADS` 调整，实际值写入服务 state。
- `plan_coverage` 记录响应年龄、第一条可用行、覆盖空档、正在持续的空档、发包间隔，
  以及实际切换 token 差异和同一时刻的新旧计划差异。token L2 不是关节角，不能直接解释为摆臂幅度。

### 断连前的基线证据

- Thor 上 job77636 step500 的现场运行
  `experiments/md_wla-thor-fixed-20261030T134850.286288Z-19d8552f/capture`
  记录推理往返平均约 565 ms、响应距观测平均约 582 ms；保存的包中存在 120–600 ms 空档。
  400 ms 原来是最小间隔，推理超过它时并不会额外再等 400 ms，因此只删限速不足以解释或解决所有空档。
- 同一模型、录制输入、仅 MemorySink 的更新前 30 秒基线：59 份有效计划；去掉前 3 份后响应年龄
  平均 462.824 ms、最大 553.886 ms，2 次覆盖空档、最大 22.727 ms，最大发包间隔 46.470 ms。
  原始报告：Thor 部署根下
  `experiments/operations/stream-bench-before-c794e718566a4191851ee7fc8f187a02.json`。
- 14/4/14/4 线程交替测试：四组预热后均值分别为 441.080、336.931、333.712、337.883 ms。
  后一组 14 线程同样稳定，因此线程数不是已证实的唯一延迟原因。
  跨配置最大输出差异 0.0078125，与同配置重复运行的最大差异相同；没有证明逐位一致。
  原始报告：`experiments/operations/thread-latency-86f9a957e30f49fcacc7c24b9ea397fc.json`。
  这两轮均未建立机器人命令连接。

### 本地验证与待办

- 分批覆盖 Thor 操作、部署同步、监控页面和 native 暂停/token 播放回归，最终测试集合
  **549 passed、2 skipped**；跳过的是需要当前训练 serving 包的真实 codec 集成测试、
  以及需要显式提供完整 Revo2 源码的关联性测试。模型线程设置与 serving 路由使用替身完成单元验证。
  本地旧 reference 环境缺少 `md_wla.deploy.serving`，不能替代 Thor 当前运行时验证。
- 监控服务测试最初被沙箱禁止本地端口监听；在允许 localhost 监听后 25 项全部通过。
  五个部署脚本通过 Python 3.10 语法检查，`git diff --check` 无错误。
- 同步尝试在 SSH 建连阶段超时，没有成功更新部署脚本，也没有重启模型服务。
  用户明确要求先本地修复、等其确认 Thor 和 G1 可连接后再同步；本轮遵循此要求，不继续尝试远程连接。
- 恢复后的工作：重新核对当前进程和文件差异，同步五个 Thor 脚本，保持同一模型/配置重启空闲服务，
  先做无动作连续推理对比，再结合现场动作日志核对摆臂是否消除。本轮没有 G1 二进制变更需要安装。

## 2026-11-01：推理连续性修复已同步，实机测试交由操作者

- 用户确认 Thor/G1 可连接并要求同步后自行测试。通过 `mondo-thor`、`mondo-g1-6514`
  核对两端没有运行模型服务、动作发送器或机器人控制器；未启动、停止或重启这些进程。
- Thor 的五个待更新文件均与仓库 HEAD 基线完全一致，没有设备独有修改。已同步
  `launch_thor_model_service.py`、`thor_model_service.py`、`md_wla_stream_runtime.py`、
  `md_wla_continuous_control.py`、`md_wla_viewer_recorded.py` 到
  `/home/nvidia/lsy/md_wla_depoly/g1_brainco/tools/`。
  同步后 30 个部署文件全部通过 SHA-256 复核。
  `tools/source-receipt.json` SHA-256：
  `bd497d1ece5f5d31e482f2ccdf7696e615b3ec3037c8185225831907351687da`。
- G1 `/home/unitree/lsy/md_wla_deploy/tools/` 的 10 个部署文件已经完全一致，无需覆盖；
  本次没有 G1 二进制或 decoder 修改。
- Thor bridge 环境通过五个脚本的语法检查；模型环境成功导入当前 Revo2 serving，
  `torch_num_threads=4`。所选 job77636 step500 bundle、backbone 和两套 Python 路径均存在。
  此检查没有加载模型权重、执行推理或建立机器人命令连接，不能视为动作效果验收。
- 现场网络尚需操作者恢复：Thor 管理网 `192.168.103.188` 可达，但有线接口均为 NO-CARRIER，
  `192.168.123.222` 未配置；到 G1 `192.168.123.164` 的路由落在 Wi-Fi 默认网关。
  G1 有线地址仍为 `192.168.123.164`。未擅自更改地址或将动作通道切换到 Wi-Fi。
- 操作者恢复原有线控制网后，按 README 的模型服务、G1 会话、Thor 发送器顺序启动测试。
  新发送器的启动提示应包含 `inference=on_completion_with_fresh_observation`；
  暂停/恢复继续使用 G1 终端的 `p` / `[`。本次实机效果留待操作者验证。

## 2026-11-01：手部启动被被动串口占用服务阻断

- 操作者运行 `native-fixed-f0d35fde66b04dc1b88850ffff381ddd` 时，手部代理因
  `configured tty is already open` 退出；`result.json` 确认 `controller_started=false`。
- G1 PID 3940 / 3953 均为 `/usr/bin/sleep infinity`，分别由用户级
  `revo2-serial-keeper-left.service` / `revo2-serial-keeper-right.service` 管理，
  FD 3 持有 `/dev/ttyACM0` / `/dev/ttyACM1`。服务定义仅打开设备后 sleep，不读写设备，
  与前台代理的独占预检冲突。真正的 `revo2-physical-agent.service` 为 inactive/disabled，
  没有其他手部代理或身体控制进程在运行。
- 停止两个已核对 PID、可执行文件、cgroup 和设备 FD 的 keeper 服务后，发现其同名 `.path`
  单元仍 active/enabled，会在精确 USB by-id 设备出现时重新启动 keeper。
  已对这两个 `.path` 执行 `systemctl --user disable --now`，并再次停止对应 keeper 服务。
  单元定义文件保留在 `/home/unitree/.config/systemd/user/`，没有删除或绕过代理的独占检查。
- 最终复核：两个 `.path` inactive/disabled，两个 `.service` inactive、MainPID=0；
  两个 tty 节点仍存在，当前用户可见的进程没有持有它们。未启动代理、控制器或发送动作。
  操作者可重新运行原前台会话命令；双手初始化和实机效果仍由这次重试确认。

## 2026-11-01：准备复用常驻手部代理，保留现场正在运行的会话

- 用户要求复用手部服务。入口现有 `--hand-mode none` 已允许外部代理独立存活，
  没有必要再创建第二份代理或放宽串口独占检查。手部运行时的 body boot guard 会在
  身体控制器重启时 `force_disarm("body_controller_restarted")`；心跳租约超时也解除使能，
  代理进程本身可继续运行，恢复需要重新 arm / enable。
- 系统级 `revo2-physical-agent.service` 为 inactive/disabled，配置缺固定 body run id 和
  有线 Thor 地址。SSH 用户没有免密 sudo，采用同一启动器的用户级服务，未更改系统级单元。
  新模板 `src/md_wla_deploy_kit/revo2-physical-agent.user.service` 已安装为 G1 的
  `/home/unitree/.config/systemd/user/revo2-physical-agent.service`，固定 run id、controller id、
  Thor `192.168.123.222` 均与当前前台会话一致；不设置开机自启。
- 用户单元通过 G1 `systemd-analyze --user verify`，已 daemon-reload，但**尚未启动**。
  安装前发现操作者 18:10 启动了新的前台会话：session PID 6239、手部 launcher PID 6246、
  controller PID 6289，运行目录 `native-fixed-fe64cc2d66654f098945061595991152`。
  该子进程归会话所有，不能在身体控制仍运行时将其停止再迁移到 systemd；保留当前运行。
- 只读订阅当前代理约 4 秒收到 188 个反馈包；末包双手 valid=true、fault 为空，
  accepted_mode=enable、lease_valid=true，双手最新命令均已应用。此为操作者当前会话的状态，
  不是新常驻单元的启动验证；本轮未启动身体控制器、未发送手部命令。
- 入口补充检查用户级同名服务，避免默认 agent 模式重复打开串口，并提示使用
  `--hand-mode none` 复用。24 项入口测试通过，G1 十个 tools 文件 SHA-256 全部一致；
  README 补充通用模板和具体示例。新服务的首次启动及跨身体控制器重启验证待当前测试结束后进行。

## 2026-11-01：实机日志暴露暂停闭环衰减及 viewer 阻塞，修复已同步

- 本次证据来自 Thor `md_wla-thor-fixed-20261101T101040.419169Z-19ae87de`、
  G1 `native-fixed-fe64cc2d66654f098945061595991152`。580 个返回计划中累计记录 483 次
  计划断档（末次包括操作者停止后的尾段），停止前最大包间隔 2505.7 ms。
  G1 多次打印 `local_reference` / `thor_token` 来源切换；同一计划内部的发送间隔最大
  269 ms，说明不只是模型计划之间没有覆盖。模型设备阶段约 300–320 ms，不能把
  HTTP/主循环额外等待归为 decoder 版本或训练数据问题。
- 暂停缺陷：`native_v4_blend_` 原先对 29 关节全部使用 3 秒冻结起点混合，alpha 从 0
  开始，相当于压低腿/腰实时平衡修正。改为仅手臂使用混合结果，腿/腰使用当前策略输出，
  `ArmPause` 仍只保持 15–28 号电机的测量姿态。生成代码测试使用真实 PolicyHandover，
  验证暂停、混合首帧、全过程和恢复时交替变化的腿部修正均原样通过；遥测测试也区分
  手臂混合与腿/腰实时目标。没有修改 SONIC v1.1 权重、观察契约、增益或 token 超时。
- viewer 缺陷：浏览器每 200 ms 请求 `after=0` 全量历史，3000 行约 5.6 MB，Thor
  单次 JSON 序列化约 97 ms，并阻塞共享 GIL。页面改为 cursor 增量读取、禁止重叠请求；
  HTTP 每页硬限 128 行，旧页面也不能再次请求巨量历史；分页游标只前进到实际返回行，
  保留重启复位与历史环上限。需刷新浏览器以启用增量页面。
- 同一模型的无动作对比使用录制输入、真实 HTTP 推理、MemorySink：每种运行 12 秒，
  旧全量 viewer 14 次计划缺口、包间隔最大 293.9 ms；新分页 0 次缺口、最大 41.8 ms。
  主循环最大停顿 209.8 → 31.5 ms。旧组首次 prepare 含导入预热，不能将两组完整耗时
  直接解释成实机吞吐提升；序列化单独复现和计划内断档提供独立证据。无动作结果不等于
  手臂、暂停或抓取的物理验收。
- 手部 SDK 记录覆盖约 376 秒：左右各 25 次 stop；左 1849 次位置写入，右 1847 次。
  实际写入左手目标范围 `[56..99,879..925,0,0,0,0..33]`，右手
  `[0..222,869..922,0..85,0..85,0..73,0..68]`（SDK raw 0–1000）。
  执行过位置写入，但四指没有收到明显闭合目标；写入间隔最大约 1.66 s。
  因此前次代理 ready 不能视为抓取成功，触觉 degraded 日志也不能单独证明电机故障。
  增加每个计划完整/剩余行的手部 min/max 诊断、服务总耗时和代理 mode_reject_reason /
  lease_valid，下一次可区分原计划无闭合目标、闭合行已过期和执行被联锁中断。
  没有强制合手、修改模型手部输出或把未验证的训练/观测问题宣称为已修复。
- 本地 native/viewer 套件原 119 项中 118 项通过，1 项旧遥测断言要求全身混合；按新的
  仅手臂语义修订后，该项与新增 HTTP 上限回归通过。相关后续套件 23 项、发送器 29 项
  均通过，JS 语法和 diff 检查通过。G1 隔离构建、SONIC 契约和 CUDA 引擎自检通过。
- 已安装 G1 二进制 `eb6ca0ae…`（完整摘要见部署记录），旧 `12a5f410…` 保留于
  `assets/native-controller-rollback-20261101-arm-feedback-r1`。
  已同步 Thor 的 `md_wla_viewer.py`、`md_wla_stream_runtime.py`、
  `md_wla_continuous_control.py` 和 `tools/viewer_static/app.mjs`。
  安装前后核对控制器已退出；未启动控制器、手部服务或动作发送器。现有模型服务保留运行。
  实机效果由操作者复测，手指完整闭合原因仍需新的逐计划证据确认。

### 2026-11-02：三路姿态年龄、暂停提示与手指目标排查

- 本次留存的 752 份计划中，全部 30 帧四指目标最大值左手 0.04074、右手 0.06492；
  没有明显闭合目标被延迟裁剪的证据。SDK 日志存在两侧数千次成功写入；离线训练/部署
  解码对比一致。结论限于计划输出接近张开，尚未定位上游原因。
- 修复 viewer 的 freshness 字段不匹配，按实测时间戳计算年龄并隐藏超过 500 ms 的姿态；
  双手使用较老侧时间。增加暂停说明，并在发送停止后保存最近三路关节历史。
- 87 项相关回归、JS 语法、diff 检查通过；两份 Python 文件和前端已同步 Thor，
  哈希复核通过。未更换 G1 控制器，未启动机器人动作。
- 详细证据和未解决项见 `docs/md_wla_20261102_inference_diagnosis.md`。

### 2026-11-02：恢复 Revo2 训练提示词并验证手指闭合链路

- 原服务只给模型任务句子，训练使用 Robot / Control mode / Task 三行提示词。
  新增 `md_wla_revo2_prompt.py`，通过 policy 的 predictor 扩展复用训练渲染器；
  服务 receipt 增加 `revo2_training_static_task_v1` 标记，并纳入 Thor 同步清单。
- 用户明确授权复制实际训练视图的 episode 0 / 6 到 Thor；校验源文件哈希后，
  两段抓取前后 12 点对照的右手 MAE 算术平均由 0.04146 降到 0.03469。
  四指尚张开的真实输入能预测约 0.83 的闭合。旧提示词在这些输入上也能闭合，
  故本修复不能被表述为现场不闭合问题的唯一原因已查明。
- 真实 HTTP 服务、模拟 500 ms 延迟选帧和手部报文构造验证了闭合目标保留，
  报文目标等于对应模型输出。没有启动机器人控制、手部代理或动作发布器。
- 本地 30 项通过、2 项训练依赖测试跳过；Thor 实际环境对应集成测试 14 项通过。
  已同步两份服务代码，31 项部署文件哈希复核一致；同一 bundle 的模型服务已恢复。
  详细路径、对照范围和实机待验证项见同日诊断文档。

### 2026-11-02：Thor 模型服务切换到 wb173 step1100

- 按用户指定 checkpoint
  `/data/nas_ray/home/allen.he/md_wla_revo2_runs/wb173-public-20e-8g-7508-20261030-r1/checkpoints/step-1100`
  导出并通过既有 OSS 通道部署到 Thor
  `/home/nvidia/lsy/md_wla_depoly/g1_brainco/releases/md_wla-revo2-wb173-step1100/bundle`。
  bundle ID 为 `ebfe5d4614228e2f6fc0c74a1b59abf0f0538d77e3f6f1eeb5e6399917f853d4`。
- 导出使用干净的 `37e70143f989ce8a9d46573df2226f935cdf43c0` 源码副本；训练源码
  `7508a769670b65b6f5509edcb7e1df3f3ff9e08d`。保留原本地未提交修改。
  归一化含训练 episode 列表，无需 waiver；骨干和 SONIC 资产沿用相同版本。
- 用户明确批准后，仅删除 Thor 上旧 `md_wla-revo2-job76639-step540` 副本以腾空间；
  H100 `/root/md_wla_relay/md_wla-revo2-job76639-step540/bundle` 备份仍在，
  Thor 留存 manifest 于 `experiments/operations/retired-step540-20261102/`。
  step500 权重和共享 backbone 保留。
- 确认没有动作发送器运行后，通过身份校验停止旧 step500 服务并启动新服务。
  新进程 PID `1581213`，运行目录
  `experiments/service/20261102T045126.470600Z-c55504037a284604801ffd79338d3ce8`。
  `model_loaded=true`、`interface_ready=true`，HTTP 身份与目标 bundle 一致，
  保留 `revo2_training_static_task_v1` 提示词修复。
- 录制输入首次冷启动返回计划过期；工具按既有逻辑预热重试后通过。
  成功证据：`experiments/operations/20261102T045257.606411Z-recorded-smoke.json`；
  部署回执：`experiments/relay-20261102T045258.329126Z/deployment.json`。
  `robot_commands_sent=0`、`robot_command_sockets=0`，未启动机器人控制或手部代理。
  发送器须显式使用 `MD_WLA_BUNDLE=releases/md_wla-revo2-wb173-step1100/bundle`。
