# md_wla 命名统一映射表

单一真源，逐项列出旧名 → 新名。规则：`job61877` → `md_wla`（脚本、目录、
schema、C++ 命名空间、fault 字符串、flag、服务名）；手部相关 → `md_wla_brainco`。

## 脚本（scripts/）

| 旧名 | 新名 |
| --- | --- |
| `job61877_thor_start.py` | `md_wla_thor_start.py` |
| `job61877_body_control.py` | `md_wla_body_control.py` |
| `job61877_stream_runtime.py` | `md_wla_stream_runtime.py` |
| `job61877_plan_bridge.py` | `md_wla_plan_bridge.py` |
| `job61877_live_control.py` | `md_wla_live_control.py` |
| `job61877_observations.py` | `md_wla_observations.py` |
| `job61877_clock_probe.py` | `md_wla_clock_probe.py` |
| `job61877_robot_start.py` | `md_wla_robot_start.py` |
| （新增，无可映射旧名） | `md_wla_robot_session.py`、`md_wla_robot_mode.py`、`md_wla_addresses.py`、`md_wla_revo2_live.py` |
| `job61877_thor_ops.py` | `md_wla_thor_ops.py` |
| `job61877_confirmed_mapping.py` | `md_wla_brainco_confirmed_mapping.py` |
| `inspect_job61877_run.py` | `inspect_md_wla_run.py` |
| `compare_job61877_thor_evidence.py` | `compare_md_wla_thor_evidence.py` |
| `job61877_passive_sensors_r1.py`（仅存在远端） | `md_wla_passive_sensors_r1.py` |
| `prepare_job61877_native.py` | `prepare_md_wla_native.py` |
| `build_job61877_native_remote.py` | `build_md_wla_native_remote.py` |
| `stage_job61877_native_remote.py` | `stage_md_wla_native_remote.py` |
| `observe_job61877_native_remote.py` | `observe_md_wla_native_remote.py` |
| `launch_job61877_thor_service.py` | `launch_md_wla_thor_service.py` |
| `job61877-thor.service.example` | `md_wla-thor.service.example` |

## 原生控制器头文件（native/）

| 旧路径 | 新路径 |
| --- | --- |
| `native/job61877/*.hpp` | `native/md_wla/*.hpp` |
| `namespace job61877` | `namespace md_wla` |
| `JOB61877_LEASE_GUARD_HPP` | `MD_WLA_LEASE_GUARD_HPP` |
| `JOB61877_BODY_OBSERVATION_HPP` | `MD_WLA_BODY_OBSERVATION_HPP` |

## 文档（docs/）

| 旧名 | 新名 |
| --- | --- |
| `job61877_thor_robot_startup.md` | `md_wla_thor_robot_startup.md` |
| `job61877_software_stop.md` | `md_wla_software_stop.md` |

## schema / flag / fault 字符串

| 旧 | 新 |
| --- | --- |
| `job61877.lease.v1` | `md_wla.lease.v1` |
| `job61877.body_observation.v1` | `md_wla.body_observation.v1` |
| `job61877.native_build_info.v1` | `md_wla.native_build_info.v1` |
| `job61877.native_candidate.v1` | `md_wla.native_candidate.v1` |
| `job61877.clock_mapping.v1` | `md_wla.clock_mapping.v1` |
| `job61877.observation_binding.v1/.v2` | `md_wla.observation_binding.v1/.v2` |
| `job61877.clock_probe.*` | `md_wla.clock_probe.*` |
| `job61877.thor_start.v1` 等报告 schema | 对应 `md_wla.*` |
| `--job61877-build-info` | `--md_wla-build-info` |
| `job61877_*` fault 字符串（如 `job61877_invalid_row`） | `md_wla_*` |

## 手部相关（→ `md_wla_brainco`）

| 旧 | 新 |
| --- | --- |
| `job61877_confirmed_mapping.py` | `md_wla_brainco_confirmed_mapping.py` |
| `hand_mapping.json` | `md_wla_brainco_hand_mapping.json` |
| `job61877.user_confirmed_hand_mapping.v1` | `md_wla_brainco.user_confirmed_hand_mapping.v1` |

## 服务与运行时环境

| 旧 | 新 |
| --- | --- |
| `md-wla-job61877-brainco-approved-r2.service` | `md-wla-brainco-approved-r2.service` |
| `.venv-job61877-thor` | `.venv-md_wla-thor` |
| `.venv-job61877-bridge` | `.venv-md_wla-bridge` |
| `.job61877-native-5557.lock` | `.md_wla-native-5557.lock` |

## 部署副本与环境（2026-10-14 落地状态）

- 每台主机只保留一份受管代码副本：Thor `$ROOT/tools/`、机器人 `/home/unitree/lsy/md_wla_deploy/tools/`。
  由 `src/md_wla_deploy_kit/sync_deployment.py` 按 SHA-256 同步，落地端只有一个 `tools/source-receipt.json`（仓库 commit + 每文件哈希）。
  `--check` 是“远端是否一致”的唯一判据；`experiments/` 只放运行/构建证据，不再放代码快照。
- 工作站本机环境（2026-10-14 重建）：`.venv-job61877-reference` → `.venv-md_wla-reference`
  （uv 管理的 CPython 3.11，74 个包的版本清单在 `deploy/local-reference-runtime.txt`），
  `.venv-deploy` → `.venv-md_wla-deploy`（CPython 3.14，`md_wla_deploy==0.1.0`，清单在
  `deploy/local-deploy-runtime.txt`）。旧名环境已删除。
  参考环境的原始轮子原先在已删除的 `experiments/job61877-d2-local-20261009-r1/` 下，现按 uv 缓存中
  未打包的档案逐包重建成持久轮子集 `runtime-deps/20261014-local-reference/`（带 `receipt.json`：
  每包选取的缓存档案、标签选择与哈希）；`md_wla_deploy` 的轮子从 Thor `wheels-r1/` 取回，
  存档在 `releases/md_wla_deploy-0.1.0-py3-none-any.whl`。
- 目录职责：`tools/` 只放仓库代码副本（含 `stop_native.py`），`assets/` 放被代码引用的不可变载荷
  （每个目录带 `promotion.json`；`assets/agx-sonic-source-20261012-r1/`、
  `assets/native-controller-20261014-r1/`、`assets/decoder-engine-20261012-r1/`），
  `service/` 放可变运行状态（机器人启动锁、Thor 的 `current-run.json` 与 `launcher.lock`），
  `experiments/` 只放可弃证据（入口按需创建父目录，可随时整目录删除）。
  录制输入放 Thor `assets/inputs/`；代码与脚本不再随候选目录写进 `experiments/`。
- 选包模块按契约泛化后改名：`brainco_model_selection.py` → `wla_model_selection.py`
  （同一 `load_selection` 接口；内部按 bundle schema 选择 BrainCo 或 Revo2 契约表）。
- 工作站工具迁到 `src/md_wla_deploy_kit/`（`sync_deployment.py`、四个原生候选工具、`compare_md_wla_thor_evidence.py`、
  `inspect_md_wla_run.py`、`fit_brainco_calibration.py`、`portable_deployment.py`、`recover_dependency_wheels.py`
  与三个 systemd 模板）；`scripts/` 只保留人执行入口与必须扁平发布的运行时模块。
- 测试集中到仓库根目录 `tests/`（`tests/thor_ops/` 覆盖 `scripts/` 下的入口与契约表，
  `tests/deploy_kit/` 覆盖 `src/md_wla_deploy_kit/` 的工作站工具）；测试模块用
  `Path(__file__).resolve().parents[2]` 定位仓库根，不再依赖自己被放在被测目录旁边。
  原 `scripts/thor_ops_tests/` 与 `src/md_wla_deploy_kit/*_tests/` 已删除。
- 训练仓库新增 Revo2 部署契约包 `mondo_wla/src/md_wla/deploy/revo2/`（与 `deploy/brainco/` 同构）与
  统一分派 `md_wla/deploy/serving.py`；本仓库通过它按 bundle 选择服务实现。`md_wla` wheel 随之升到 0.1.1。
- Revo2 实时路径（2026-10-15）落在本仓库 `scripts/`：`md_wla_revo2_live.py` 负责 `raw_state41` 装配与
  `revo2.command.v3` 手部命令发送，`md_wla_body_control.py` 增加显式手部许可与 `arm/enable/hold/stop`
  操作台，`revo2_physical_agent_launcher.py` 增加 `--command-source policy` 模式。
- 本机工作区（`/home/sia_luo/Project/md_wla_brainco`）**不保留 `experiments/`**：一次性产物写 `/tmp`，
  相关脚本只要求输出目录是新的；历史三轮清理记录移到受 git 跟踪的 `docs/cleanup_log.md`，不会再随一次性目录丢失。
  两台部署主机仍各自持有自己的 `experiments/`（纯运行证据，可随时整目录删除）。文档中 `experiments/…` 的
  历史链接已改为纯文本路径并加删除说明。
- 环境用 uv 重建：`.venv-md_wla-thor`、`.venv-md_wla-bridge` 由本仓库 `deploy/thor-runtime.txt`、
  `deploy/bridge-runtime.txt` 安装（清单即解析结果，用 `--no-deps`；本地与自建轮子在 `wheels-r1/`）。
  旧名 `.venv-job61877-thor`、`.venv-job61877-bridge` 仍在，服务切到新入口后再删除。
- systemd：`md-wla-brainco-approved-r2.service`（新入口，指向 `tools/launch_thor_model_service.py`
  与 `--bundle releases/md_wla-revo2-job65887-step2200/bundle`）已 enable；旧名
  `md-wla-job61877-brainco-approved-r2.service` 已 enable 但不再运行。2026-10-15 由新入口前台的
  job65887 Revo2 服务已完成 `status` 与 `recorded-smoke` 检查（见 [双机启动说明](md_wla_thor_robot_startup.md) §4）。
- `md_wla_passive_sensors_r1.py` 取自远端归档 `experiments/_archive-20261014/tools/job61877_passive_sensors_r1.py`，
  内容未改（SHA-256 `7d997cefbfd142e5d3adcfaff3c4de856293e3906ed094fb4134071f9441991c`）。
- `md_wla_brainco_hand_mapping.json` 的规范副本在仓库 `deploy/`（SHA-256
  `1d6c8a6781d7fa259df1580894b6b608537e60e4f4544a5a3fc2a8ceba3ec508`），随代码同步到 `tools/`。

## 保持不变（历史证据 / hash-pinned 模型 payload）

- `experiments/job61877-*` 历史实验目录（本地保留原名）。远端/归档侧若仍有
  `releases/job61877-step55000-r1/` 一类模型 bundle，同样保留原名，阶段 4 远端
  归档时另行处理；本地 `releases/` 现无该目录，无法在此处核对。
- `experiments/job61877-decoder-engine-20261012-r1/`（hash-pinned decoder 模型
  payload，不得改名）。
- 指向真实训练任务的叙述与数值身份：正文中的 `Job 61877`、证据回执里的
  `"job": 61877`（`src/md_wla_deploy_kit/compare_md_wla_thor_evidence.py` 的期望值）、
  `experiments/job61877_*` 一类历史引用。这些是任务本体身份而非本仓库命名，
  改写会与已冻结的远端证据冲突，因此保持原值。
- 注册 ID 示例 `brainco-job61877-step-<已核验步数>`（该 checkpoint 的训练血统名，
  与 `brainco-b1-step5000` 同类）。
- `experiments/*/` 内已归档的文档副本不做就地改写；旧名只随下一次重新打包更新。
- `wla_pose` topic、`--wla-fixed-endpoint`、`--wla-session`（本身不含 job61877）。

## 已知缺口（本次不改，记录在此）

- `docs/md_wla_brainco_deployment_handoff.md` 有 4 个历史链接指向本地不存在的目标
  （`../../experiments/job61877_inspection_20261009/…`、
  `../docs_legacy/checkpoint_evaluation_runbook.md` 等）。它们在本次改名之前就
  已失效，属旧仓库布局残留，需对应证据重新落盘后再修。
