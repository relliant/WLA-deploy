# 本地 experiments 清理记录（2026-10-14，共三轮）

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
