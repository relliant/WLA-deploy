# Job 61877 部署与多 checkpoint 部署仓库改造：执行交接

编写日期：2026-10-09（UTC+8）。以下保留当时的**执行方案**，其中“尚未实施”和路径/环境描述均为历史状态。

后续操作请使用 [Thor + G1 双机检查与分阶段启动](md_wla_thor_robot_startup.md)，并查看其链接的实验交接记录；本文不作为当前服务状态或实机就绪证明。

> **说明（2026-10-14）：** 本文引用的 `experiments/…` 证据快照已随本地工作区的一次性目录一并删除，相关链接已改为纯文本路径。需要复核时按正文记录的身份重新取得，不要把它们当作仍然存在的文件。

## 0. 接手人先读

### 0.1 目标与授权边界

本次用户明确选择“只生成执行交接文档”。本文交接两个后续工作目标：

1. 将 Job 61877 的一个明确、完整发布的 checkpoint 部署为经过验证的 BrainCo 推理服务。
2. 将 `/home/sia_luo/Project/md_wla_brainco` 改造成通过统一命令选择 checkpoint、自动解析对应资产与运行环境的部署仓库，摆脱对 B1 step5000 的默认绑定。

本次没有修改部署代码、导出权重、启动服务、使用 GPU、提交作业或控制机器人。本文不是上述操作的自动授权；后续实施者应确认代码改造、目标设备、资源预算、服务启停的执行范围。实机动作需要单独显式授权。

“丝滑切换”的第一版定义：**新增受支持的 checkpoint 后，只需注册一次，再选择 checkpoint ID 即可完成校验、启动和回退；不需要编辑 Python 源码、复制整套 venv 或手工修改多处模型路径。** 第一版采用进程级切换，允许可控停机，不承诺零停机热换权重。

### 0.2 阅读材料与证据边界

- Job 61877 配置快照（`../../experiments/job61877_inspection_20261009/inspection.json`）：采集时间为 2026-10-09 12:27 UTC+8。
- 部署静态检查报告（`../../experiments/job61877_brainco_deployment_audit_20261009/report.md`）：现有代码、配置、已知限制的详细证据。
- checkpoint evaluation runbook（原路径 `../docs_legacy/checkpoint_evaluation_runbook.md`，该目录已删除）。
- G1 rollout setup（原路径 `../docs_legacy/g1_rollout_setup.md`，该目录已删除）。

上述 runbook 的旧 Aloha/G1 示例不是 BrainCo 的通用模型配置；只复用其来源核验、输入一致性、录制控制与评估纪律。不要把 SONIC66、夹爪 aperture 或旧量化归一化参数移植到 BrainCo。

当时 run manifest 中确认到 step45000，但**本文不指定它为当前最新或最终部署 step**，也没有完成其全部分片核验。执行时重新检查并固定一个 step，整个验收过程中不得自动追随训练中新发布的 checkpoint。

现有 Thor 测试属于 B1 step5000，不能作为 Job 61877 的部署验收。历史报告也没有请求原始 DCP checkpoint 对照。

### 0.3 文档与产物位置

- 本文是可执行工作说明，放在 `mondo_wla/docs/my_docs/`。
- 改造对象是相邻的 `md_wla_brainco`，不是当前 `mondo_wla` 的训练代码。
- 输入、模型包、运行时配置、receipt、日志、trace、视频和结果报告放在执行仓库的 `experiments/` 或已批准的 NAS experiment root，不能放入 `docs/`。
- 现有 B1 配置、模型、环境、报告均保留；新产物使用独立目录。
- 当前 `mondo_wla` 中已有未提交的 checkpoint/训练改动，不属于本任务，不能覆盖、提交或打包成 Job 61877 的训练源码。

## 1. 已知系统与固定身份

### 1.1 Job 61877

- Owner：`allen.he`；Task ID：`73099`。
- 训练源码：`95cfdf86194a148684fb8971d4c12a112b26c655`。
- 训练 workspace：`/data/nas_ray/md-ai-kit/allen.he/md_wla/brainco-source-95cfdf86194a148684fb8971d4c12a112b26c655/md_wla`。
- Run root：`/data/nas_ray/home/allen.he/md_wla_brainco_sonic10_runs/brainco-exact10-32g-95cfdf86-20261008-r1`。
- Checkpoint root：上述 run root 下的 `checkpoints/step-<N>`。
- 训练配置：`configs/train/brainco_sonic10_action_only_stage_c_exact10.yaml`。
- 数据配置：`configs/data/brainco_psi_sonic10_v1.yaml`。
- Cluster profile：`configs/clusters/h100_brainco_psi.yaml`。
- 训练环境记录：H100、torch `2.8.0+cu128`、transformers `5.3.0`。

训练 workspace 的 `CODE_REVISION` 与 run manifest 一致，但此前没有独立验证完整文件树；归档没有 `.git`。当前本地 Git 也没有上述训练提交对象。接手人必须取得可验证的源码/发布清单，不能把写着 SHA 的文本当成完整源码认证。

### 1.2 当前部署交付

`/home/sia_luo/Project/md_wla_brainco` 当前是 Thor 交付副本，不是完整 Git checkout。实际 Python 实现位于：

`venv-32d4d52871/lib/python3.12/site-packages/md_wla/`

下文“现有安装实现”均指这个目录。

- 运行源码声明：`32d4d528717502293c86e5afd02f7c53b128bac7`。
- B1 训练源码：`781906b61cc93e9ae0a99c9d9f3b4e0f185611a1`。
- B1 模型目录：`bundles/b1-step5000-b21d320938/`。
- B1 profile：`config/thor_brainco_shadow.yaml`。
- B1 source-lock：`config/brainco_g1_b1_shadow.source-lock.json`。
- 现场模板：`config/thor_g1_brainco_site.example.yaml`。

现有 venv 创建于 `/home/nvidia/md_wla_brainco`，且 `.pth` 还引用 `/home/nvidia/md_wla-venv/lib/python3.12/site-packages`。历史平台是 Thor/aarch64、Python3.12、torch2.11+CUDA13。不要直接使用复制过来的 venv 作为当前主机可运行环境。

### 1.3 Job 61877 必须保留的推理约定

以下是现有快照和部署实现的对应项；仍须对所选 checkpoint 的实际资产逐项核验：

- `mode=brainco-action`，belief 为 `baseline`。
- Backbone：Qwen3.5-4B，revision `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a`。
- Action expert：`n17-v2-pi05-16`，16 blocks。
- State64，4 帧 RGB/state，oldest-first；目标时间偏移 -1.5、-1.0、-0.5、0 秒；RGB/state/validity 同步。
- 图像最长边640；原始部署 state 输入为 `[4,43]`，经训练对应映射和归一化转换为 `[4,64]`。
- Action128，前30步有效、补齐50步，原生30Hz；动作有效 slots 为 `0:64`、`65:71`、`72:78`。
- Codec：`brainco-psi-sonic10-action128-v1`；motion 列为 `action.body_token`。
- 原生30Hz动作窗口与50Hz控制时钟是不同概念，不能重解释为50个有效模型动作。
- 部署基线：raw 权重、BF16 模型、FP32 state/noise、无外层 autocast、Euler4步。训练完整 forward 精度和所有行为开关需单独对照。
- 实际 prompt 文本、模板、video chat/processor 行为须来自该 checkpoint 的训练源码；不能改写任务文本或默认禁用 thinking。

固定的数据身份：

- Dataset revision：`e78fb93cc28912a3031a10b8656d32d7f0a2b867`。
- Split hash：`34a74026a02258b86a755934401994b81a7a181c76e1f6db677210dadd55154d`。
- Statistics hash：`54e437e8d875598a804c2588b9934732c8de6e9b0ca2786e078dc3de2ce10692`。
- SONIC decoder 记录的 SHA-256：`c7241a123eaa36b5d64bad19540efde93cac1ad443bd4572fd12ca99898118ed`；实机还需核验实际安装产物。

Motion 是 fixed FSQ64 endpoints [-1, 0.9375]；手和状态是 mean/std、clip5。Statistics hash 与 normalization JSON 的文件 SHA-256 是不同身份，两个都要保留。

## 2. 交付拆分与完成定义

把任务拆成三个明确交付，避免把“服务起来了”当成全部完成：

1. **D1：可维护部署仓库。** 小型源码仓库、依赖与运行环境声明、统一 CLI、checkpoint 注册与隔离配置、自动校验、可追溯启停和回退；无需真实 GPU 的测试通过。
2. **D2：Job 61877 无机器人部署验收。** 固定 checkpoint 完整性与来源可核验，生成新 bundle，通过精确训练语义/录制输入/服务数值对照，并记录目标设备资源和延迟。
3. **D3：实机阶段。** 完成现场设备、标定、时钟与控制验收后才考虑。D1/D2 完成不自动授权或证明 D3。

第一版“其他 checkpoint”保证范围是**受支持的 BrainCo 模型族**。同一训练 job 的其他 step，以及满足同一推理合同的其他 job，通过注册切换。不同 backbone、recurrent belief、动作编码、具身或 prompt 语义需要新的 adapter/runtime 验收；不得通过删除校验来假装通用。

## 3. Job 61877 部署完成事项

按 J0 → J6 顺序执行；任一步证据不齐应标为 blocked，不跳过检查。

### J0：确认执行目标并固定 checkpoint

- [ ] 确认部署机是 Thor 还是 H100，获得该设备上推理/导出的授权与资源预算。
- [ ] 重新查询 Job/Task 与 checkpoint 列表；记录观察时间，显式选定 `step-N`。
- [ ] 核验 `_SUCCESS`、`.metadata`、`checkpoint.json`、所有引用的 DCP 分片与 portable assets；目录存在不算发布完成。
- [ ] 保存 run manifest、所选 checkpoint 元数据、resolved config、source identity 和文件清单，保存副本时不改原文件。
- [ ] 指定 raw/EMA。本次现有 BrainCo loader 只支持 raw；要求 EMA 的 checkpoint 必须明确拒绝或走已实现并验证的扩展，禁止静默回退。

产物：`experiments/<run>/inputs/checkpoint_inventory.json`、`selection.json`、原始元数据副本。清单中的检查状态与时间必须来自实际检查，不填预期结果。

### J1：精确训练源、prompt 与运行时兼容性

- [ ] 获取 `95cfdf…` 的完整可验证训练源码，保留获取位置、发布清单/提交对象及核验结果。
- [ ] 核验所选 checkpoint 的 training source、source_dirty、backbone、codec、数据与统计身份。
- [ ] 对照安装实现的模型、processor、data mapping、normalizer、builder 和行为相关环境开关。
- [ ] 核实 `brainco_prompt_format` 的实际值或训练源码默认值。部署 encoder 目前固定走 `_prompt(description)`；若训练为 `source-static-v1`，必须实现并验证正确模板或拒绝该模型。
- [ ] 核验 BF16/FP32/no-autocast、Euler 步数、有效 masks 与完整诊断环境，不仅检查五项 architecture flags。
- [ ] 为执行源码/依赖差异保留审阅和数值验证证据，不把 strict state_dict 加载成功当成语义一致。

已有 `replay.verify_inference_source` 可检查文件和 builder/helper 定义闭包，但它不在普通 loader 中自动执行。精确源码检查失败时先分析差异：若训练无关文件导致保守拒绝，也不能直接关闭检查；需要有范围说明、变更审阅及回归测试的独立兼容运行时。

Job 61877 新增 `sampling_strategy`、`target_epochs` 不在旧训练配置白名单中，但现有 bundle 导出/加载不走该训练 parser。不要删除 checkpoint 配置字段来规避这个与部署无关的校验。

产物：`source_verification.json`、`inference_contract.json`、`compatibility_review.md`；不能把未验证身份标成 verified。

### J2：构建运行环境并导出新 bundle

- [ ] 从可追溯源码/wheel 安装新的隔离环境，不编辑旧 venv/site-packages，不向训练任务注入新源码。
- [ ] 区分导出环境和服务环境；优先在原训练依赖或已验证兼容环境读取 DCP，避免首次就依赖 PyTorch2.8→2.11跨版本读取。
- [ ] 核验本地 Qwen snapshot、model YAML、processor 和 CUDA fast kernels；现有 builder 即使随后加载完整训练权重，仍需要本地 backbone snapshot。
- [ ] 导出新目录，包含 `model.safetensors`、`model_config.yaml`、五份 checkpoint JSON 资产、`processor/`、`bundle.json`。
- [ ] 权重、processor 和元数据完整校验大小/SHA-256；staging 完成后再发布，不覆盖既有 bundle。
- [ ] 分别记录 training source、exporter source、实际推理 runtime source、部署编排仓库 revision；四者不是同一个概念。

现有工具：`md_wla.cli.export_brainco_bundle`。`--adapter-source` 表示实际导出实现的源码 SHA，不能随意填训练 SHA。声明 SHA 不等于验证了安装文件，需有实际 wheel/source 核验。

产物：新不可变 bundle、导出日志、完整性清单、导出/runtime 环境 receipt。

### J3：生成新锁与部署配置

- [ ] 为该 checkpoint 新建注册记录、source-lock 和运行配置，保留旧 B1 版本。
- [ ] 从 bundle 读取 training_source、backbone、split、weights/normalization 文件 hash，不能手抄旧锁。
- [ ] decoder、SONIC/Revo2 组件、SDK、标定、site 身份来自真实兼容性检查，不因为更换模型就自动沿用或伪造。
- [ ] 将设备路径从 checkpoint 身份中分离；统一解析成一次运行的绝对路径快照。
- [ ] 执行只读完整性和 profile 预检；记录校验范围、拒绝原因。

现有 operator 会检查 source-lock；直接启动底层 policy_server 不自动执行该锁检查。新的统一入口必须为所有启动方式执行同等身份验证。

`formal=true` 不能作为“希望正式运行”的开关，必须有对应全套资产与环境证据；缺真实标定时保持非正式状态。

### J4：录制输入与数值验收

- [ ] 使用与新 bundle 绑定的 holdout 录制 trace；记录 episode/anchor、split、选帧、任务文本、RGB/state、有效 masks 和 FP32 fixed noise。
- [ ] 现有 trace 含 bundle_id；不能把旧 trace.json 的 ID 改掉后冒充新证据。可重新 capture；若实现输入重用，要单独记录原始输入 hash 与新派生产物来源。
- [ ] 明确 processor tensors 的对照、state 归一化对照和 raw/decoded action 对照，不能只看输出有限或机器人会动。
- [ ] 显式执行 checkpoint/训练源对照；现有 `run_brainco_operator --no-robot` 的 recorded replay 不传原始 checkpoint，单跑它不足以验收 DCP→bundle。
- [ ] 同设备采用现有严格数值规则：processor tensors 相等，各组 action 的 max_abs=0；state 对照使用现有 `rtol=0, atol=1e-6`。
- [ ] 对所有已 capture 的 anchor 完成 DCP→bundle、dataset-call→target-free、repeat、direct→HTTP 检查；4任务各首个 episode 的 first/midpoint 8 anchors 是最小工程 smoke，不是任务 benchmark。
- [ ] 完成至少现有默认20次 warm HTTP 请求，检查每次 response 的模型身份、时序和成功状态，并保存延迟和资源记录。

重要边界：现有 `compare_brainco_deployment --checkpoint --training-source-root` 在同一个安装 runtime/model 中分别载入 DCP 与 bundle，辅以源码对照。它不会自动启动原训练环境，也不是 H100→Thor 的独立跨设备验证。若部署依赖/设备不同，还要在精确训练参考环境生成相同输入/噪声的预测，进行跨环境对照。误差指标与容差须在看结果前写入验收协议；不得用跨设备容差替换同设备的严格检查或事后调阈值。

产物：输入 trace、processor tensors、逐样本预测、checkpoint 对照报告、跨环境对照报告（适用时）、实际 runtime/source/环境身份。

### J5：服务启动与可操作验收

- [ ] 通过统一入口启动本次拥有的模型服务；默认 loopback、no-robot，不开启物理命令通道。
- [ ] 对比配置解析结果、启动 receipt 和 `/receipt` 返回的 bundle_id/training_source，确认真正加载的模型是所选 checkpoint。
- [ ] 使用协议完整的 `/infer` 请求进行 smoke；HTTP200不代表业务成功，必须检查 `status=ok` 和响应身份。
- [ ] 验证旧 bundle_id、重复请求、错误 session/reset、缺历史和错误模型合同均被拒绝。
- [ ] 记录冷启动、端到端 p50/p95/p99、内存/显存、持续请求成功率；对目标控制周期另设经过认可的时延预算，历史 B1 延迟不是 Job 61877 的预算或测量值。
- [ ] 验证进程退出、启动失败和回退；确保只管理本次拥有的进程，不停止其他服务。

现有底层服务只有 `GET /receipt`、`POST /infer`；没有通用 `/health`、`/switch`、`/shutdown` 接口。不要按其他 WLA 服务的接口猜测。新的状态/停止能力优先放在编排进程中。

### J6：仅在额外授权后进入现场阶段

先做 live_shadow，即读取真实观测、只预测、不下发动作。需真实 camera/body/hand feedback 端点、实际 body joint order 和可追溯输入转换。

live_control 另需真实标定、设备 serial/SDK/decoder 版本、mapped_source 捕获时钟映射、body/hand owner、显式 actuation permission 和现场停止验收。`receiver_local` 或 synthetic calibration 只能作为明确标注的诊断，不能进入正式控制。

切换 checkpoint 后所有 session、旧动作计划和 armed 状态重置。启停进程不等于物理 disable。解释任务失败前，须在相同标定场景和初始化下完成有意义的录制 grasp/lift/place 控制；工程调试样本不自动成为 held-out 成功率证据。

## 4. 将交付目录改造成部署仓库

### 4.1 源码与权重分离

先盘点并保护现有交付，再在独立 staging 目录构建可维护源码树。确认来源和回退方式后，才按授权迁移到目标目录。无需为了文档执行初始化、提交或推送。

建议仓库包含：

- `pyproject.toml`、`src/md_wla_deploy/`：轻量部署编排包，命令名建议 `wla-deploy`。
- `src/md_wla_deploy/cli.py`：统一入口与错误码。
- `registry.py`、`schemas.py`：注册记录、严格 schema 和别名解析。
- `resolve.py`、`verify.py`：不可变运行快照、完整性与兼容性校验。
- `profiles.py`：将 model/runtime/site 三类配置编译为现有 adapter 接受的严格格式。
- `process.py`、`receipts.py`：进程所有权、状态、停止、回退与证据。
- `adapters/base.py`、`adapters/brainco.py`：模型族接口与现有 BrainCo 工具接入。
- `configs/checkpoints/`：小型模型身份与来源记录；不存权重、凭据或大份数据。
- `configs/runtimes/`：版本化 runtime 声明与平台依赖锁。
- `configs/sites/`：无凭据现场/目标主机模板；本机私有绑定另行存放并忽略。
- `tests/unit/`、`tests/integration/`、`tests/gpu/`：纯元数据、模拟生命周期和显式GPU测试分层。
- `docs/`：接口、使用和故障排查文档；`experiments/`：运行产物。

包名使用 `md_wla_deploy`，避免遮蔽实际模型包 `md_wla`。编排器通过选定的 runtime Python 启动 `-m md_wla...` 子进程；不要在一个 Python 进程里通过 sys.path/PYTHONPATH 切换多个 md_wla 版本。

模型语义的修改应落到可追溯的 md_wla adapter/runtime 源码发布中，不能由编排仓库 monkey-patch 安装包。依赖不允许指向当前 dirty 的训练工作区。

权重、DCP、视频、venv、cache、大二进制、私有 site 配置不进 Git。推荐模型产物存入 `experiments/artifacts/<bundle-id>/`，或由管理员配置的外部不可变 artifact store；registry 只保存内容身份和逻辑引用。首次导入 B1 要实际完整性验证，不能把历史 receipt 直接转成当前 verified 状态。

### 4.2 四类身份各自负责什么

1. **Checkpoint registration**：描述模型是谁。至少包含不可重复的 ID、family、job/task/owner/step、raw/EMA、training source、bundle manifest/weights hash、backbone/processor、normalization/codec/split、prompt/history/precision/sampler 合同，以及来源核验记录。
2. **Runtime registration**：描述用什么实现执行。包含平台架构、Python、md_wla source/wheel、依赖锁、torch/CUDA/transformers/kernels、行为环境变量、模型源码兼容证据；环境路径是主机绑定，不是模型身份。
3. **Site/host profile**：描述在哪里运行和接什么观测。包含 artifact/backbone/runtime 路径绑定、设备、端口；实机模式额外绑定 decoder、标定、设备与时钟。更换 step 不应要求改现场传感器配置。
4. **Resolved deployment receipt**：一次运行的不可变快照。包含上面三者的内容 hash、编排仓库 revision、实际模块/环境身份、mode、全部绝对路径、最终 argv/env、日志路径、run_id、授权范围和检查结果。

所有 schema 要版本化，缺字段或未知版本明确拒绝。未知训练超参数可原样保存而不参与推理判断；未知的推理语义字段不得静默忽略。新增外层 schema 不能把额外字段塞进当前严格校验的 `brainco.g1.source_lock.v1` 或 `brainco.g1.profile.v1`；通过编译器生成有效的旧 schema，或实现有测试的版本迁移。

### 4.3 注册与解析规则

- 注册 ID 示例为 `brainco-b1-step5000`、`brainco-job61877-step-<已核验步数>`。示例不是预先选定 checkpoint。
- 一旦 ID 指向某个 bundle ID，禁止覆盖为另一权重；纠错/重导出使用新版本 ID，并记录 predecessor。
- bundle ID 是现有 bundle.json 文件的 SHA-256；其他内容/文件 hash 保留原定义，不能拿路径名代替。
- artifact locator 与内容 hash 分离；换 NAS 挂载点无需改变模型身份。
- `latest`/`candidate` 仅可作显式管理的别名。默认要求确切 ID；别名在启动前解析一次写入 receipt，运行中不重新解析，也不自动追随训练目录。
- alias 更新使用原子写和并发锁；多个部署进程有独立 run_id、端口和状态，不共享可被后续修改的 resolved profile。
- importer 对不完整 DCP、路径穿越、越界链接、checksum 不匹配、已有目标目录一律失败；导出先 staging、完整验证再原子发布。
- schema 字段或 hash 自洽不等于真实来源已验证；记录 declared/verified 状态和证据范围。
- 启动前重新核验实际资产和环境；启动后检查 receipt 与解析结果一致，降低配置与实际加载对象发生变化的风险。
- checkpoint 元数据只描述模型，不得携带自动执行的安装命令、任意 Python 模块或 shell 片段。可执行入口与环境变量由可信、版本化的 adapter/runtime 白名单产生，argv 使用参数数组传递。

### 4.4 模型族 adapter 与能力声明

第一版只实现 `brainco-baseline-v1` adapter。adapter 至少提供 inspect、validate、export/import、compile-profile、launch、capture/compare 和 receipt 校验能力。

兼容判断使用实际元数据，而不是模型名或目录名前缀。应覆盖 backbone、action expert、belief、输入/输出布局、mask、normalization、prompt、采样、历史顺序、精度和依赖。

- 同架构不同 step：共享经过验证的 runtime，使用各自 immutable bundle 与 checkpoint-owned processor/normalization。
- 同模型族但统计量/任务/源码变化：按实际合同核验与重新 capture/验收，不能默认复用旧 trace/标定兼容结论。
- 模型族/具身变化：选择新的已注册 adapter/runtime；不存在时返回 unsupported，禁止退回 BrainCo。
- 当前 task-v1 之外的 prompt、EMA、recurrent belief 等未支持能力必须明确列出并拒绝。

“可切换其他 checkpoint”不意味着支持任意 md-wla 模型。未来扩展以 adapter 能力与实测兼容记录为准。

### 4.5 CLI 与操作体验（拟新增，当前不存在）

统一命令建议如下，接口名称是实现目标，不是当前可执行命令：

- `wla-deploy checkpoints list/show`：列出模型、验证状态与支持能力，不加载GPU。
- `wla-deploy checkpoints import --checkpoint PATH --id ID --runtime EXPORT_RUNTIME`：检查完整 DCP 并导出、注册不可变模型包；显式授权写入产物，不隐式提交训练。
- `wla-deploy checkpoints register --bundle PATH --id ID`：导入既有 bundle，完整核验；不隐式下载、安装依赖或修改已注册内容。
- `wla-deploy resolve --checkpoint ID --runtime RUNTIME --site SITE --mode MODE --output RUN_DIR`：只解析配置，生成不可变快照，不启动模型/网络服务。
- `wla-deploy verify --run RUN_DIR --scope metadata|full`：明确报告校验范围；metadata-only 不能作为 serve 通过条件。
- `wla-deploy compare --run RUN_DIR --trace TRACE --checkpoint DCP --training-source-root SOURCE`：明确GPU/参考源需要，产出数值对照证据。
- `wla-deploy serve --run RUN_DIR --no-robot`：验证快照及完整资产后启动模型服务，前台管理真实进程；返回/记录实际 receipt。
- `wla-deploy status/stop --run RUN_DIR`：只查询/停止属于该 run 的进程。
- `wla-deploy switch --from-run OLD --to-run NEW --no-robot`：按下节的可控流程切换，必须由用户显式执行。

`--run` 指向首次 resolve 创建的唯一目录，之后只追加执行状态/证据，不覆盖既有解析配置。每次失败和重试产生独立 attempt 记录并关联前次，不静默覆盖日志。具体退出码要测试：配置错误、资产缺失、完整性失败、能力不支持、未就绪、推理失败应能区分。

编排器的纯列表/解析/元数据校验不得 import torch、初始化CUDA、打开串口或机器人命令 socket。可能读大权重的 full verify 要明确显示，避免把耗时哈希当作卡死。

### 4.6 切换与回退的生命周期

第一版采用“固定产物 + 新进程 + 新 session”，不实现模型对象内原位热换：

1. 离线解析并完整校验新 checkpoint/runtime/site；保留旧运行的不可变 receipt。
2. 确认当前为 no-robot 或已按现场流程安全 disarm；活动实机控制期间拒绝切换。
3. 只停止本次有所有权证明的旧 worker；端口被其他服务占用时失败，不自动 kill。
4. 清空旧请求队列、旧动作窗口/plan、RNG/session/sequence 和后续模型可能具有的 recurrent carry。新运行使用新的身份和 reset。
5. 启动新 worker，核对实际 receipt，执行协议 smoke；确认 ready 后才对客户端公布新选择。
6. 保留请求和响应的 bundle_id guard；旧模型请求/迟到响应必须拒绝，不得把稳定端点等同于模型身份不变。
7. 失败时记录阶段和原因。只有用户本次已授权回退，才用旧 resolved receipt 启动旧 worker；否则安全停止并报告。任何回退都不自动 re-arm。

状态应区分 resolved、verified、starting、ready、failed、stopped；状态只按实际事件推进。“注册成功”不能显示为“运行中”。进程所有权至少绑定 run_id、PID/启动时间和启动 receipt，防止 PID 重用或误停他人进程。

若未来需要无停机切换，再单独设计双 worker、资源容量、路由和请求排空；不在第一版隐式占用第二份 GPU/模型内存。

## 5. 建议实施工作包与依赖

### P0：保护旧交付并建立源码工程

盘点旧文件/环境/来源，明确 staging 与回退路径；建立 `md_wla_deploy` 工程、忽略规则、测试骨架和固定依赖。旧 B1 作为兼容样本，旧目录保持可追溯。完成后应能在干净环境安装编排包，执行 help/list 而不加载模型。

### P1：schema、registry、resolver 与校验

实现第4节的身份分离、不可变ID/别名解析、runtime/site绑定、完整性检查、确定性配置编译。先用微型测试资产验证，再导入真实 B1；测试资产只能用于测试，不能发布为正式模型。

### P2：BrainCo adapter 与生命周期

接入已存在的 export/model/operator/capture/compare 工具；统一 source-lock 校验，验证训练源和真实 runtime 身份；实现状态、进程管理、启动receipt、切换/回退。用 fake worker 完成绝大部分集成测试，不借测试启动机器人。

### P3：Job 61877 第一次注册与数值验收

依照 J0–J5 执行。固定一个 step，生成新 bundle、锁、trace、环境和对照报告。P3 遇到源码/依赖不兼容时返回相应工作包修正，不降低校验要求。

### P4：证明不是只支持两个硬编码模型

注册第二个符合合同的真实 checkpoint：可使用经重新核验的旧 B1 或另一个完整发布的 step。验证 A→B→A 的选择、进程重建、身份和回退，不修改源码，不改现场配置；新增第三个纯元数据测试记录也能由同一解析逻辑处理。

P0→P1→P2→P3→P4 是建议顺序；CPU测试可在前期执行，真实GPU与现场验收按授权分阶段开展。不要为了加速而把多个未经验证的现场步骤并行启动。

## 6. 必须覆盖的测试与验收

### 6.1 无GPU单元/集成测试

- [ ] registry ID重复、别名并发更新、启动后别名变化、解析快照不可变。
- [ ] 缺 `_SUCCESS`、缺分片/processor、错误hash/大小、路径穿越/越界链接、部分导出失败不产生可见完整bundle。
- [ ] model/runtime/site 分离；仓库换根目录、不同主机路径绑定不改变模型身份，不出现隐含 `/home/nvidia` 默认。
- [ ] training source、exporter、runtime、编排源码身份不混淆；verified有证据，声明值不能冒充。
- [ ] 61877 的额外训练字段原样保留；未知推理合同、unsupported prompt/EMA/架构明确拒绝。
- [ ] source-lock 从正确bundle生成；错误normalization/processor/mask/history/decoder绑定不能通过。
- [ ] fake worker 的启动失败、receipt不符、端口占用、超时、退出、PID重用、A→B→A和回退；只停止本run进程。
- [ ] no-robot/resolve/verify 不获得实机控制权限；切换不继承armed状态，不重放旧plan。
- [ ] CLI帮助和结构化错误码可用；每次尝试都有独立日志与receipt。

### 6.2 GPU验收与明确限制

- [ ] B1重新验证与Job 61877新验证各有独立证据；GPU测试显式标记，默认CI不运行。
- [ ] 新checkpoint strict load成功，精确训练源/processor/normalization/precision合同已核验。
- [ ] J4同设备数值验收全部通过，`reference_checkpoint.status=compared`，不是 `not_requested`。
- [ ] 适用时有独立训练参考环境→目标设备对照，误差协议在运行前固定。
- [ ] 请求包含bundle_id，响应和receipt与指定模型一致；错误身份、session、时序请求被拒绝。
- [ ] 相同site下切换受支持checkpoint不需要改源码，旧worker、旧请求和旧动作状态没有残留。
- [ ] 报告明确工程smoke、held-out范围、是否真实控制以及尚未完成事项；不把推理一致性写成任务成功率。

完成 D1+D2 的最终交接包至少包含：源码 revision、安装说明、所有注册/配置schema、Job 61877固定step与新bundle ID、运行时身份、输入/数值报告、启动/停止/回退记录和已知限制。任一关键项缺失，就保留对应未完成状态。

## 7. 现有工具命令模板（后续授权执行）

本节使用已检查的现有 CLI；与第4.5节拟新增命令区分。命令模板不是本次执行记录。各片段按顺序在同一已配置 shell 中使用；换 shell 或主机时重新设置全部变量。所有变量须由接手人按真实目标机设置，输出目录必须不存在；跨主机时先校验传输后的资产和路径，不能直接复用另一台主机的字符串。模板启用遇错即停，任何前置检查失败后不得继续启动下一阶段。

### 7.1 固定输入与导出

选择完成 J0/J1 后再设置 `STEP`，不能把下面变量机制替换为自动找 latest。

```bash
set -euo pipefail
export JOB_RUN='/data/nas_ray/home/allen.he/md_wla_brainco_sonic10_runs/brainco-exact10-32g-95cfdf86-20261008-r1'
export TRAIN_SOURCE='/data/nas_ray/md-ai-kit/allen.he/md_wla/brainco-source-95cfdf86194a148684fb8971d4c12a112b26c655/md_wla'
: "${STEP:?设置已核验的明确 step 数字}"
: "${RUN:?设置本次 experiments 下的唯一绝对运行目录}"
: "${EXPORT_PYTHON:?设置含已核验导出实现及兼容依赖的 Python 绝对路径}"
: "${EXPORTER_SOURCE:?设置实际导出实现的完整源码 SHA}"
export CHECKPOINT="$JOB_RUN/checkpoints/step-$STEP"
export BUNDLE="$RUN/bundle"

"$EXPORT_PYTHON" -m md_wla.cli.export_brainco_bundle \
  --checkpoint "$CHECKPOINT" \
  --output "$BUNDLE" \
  --model-config "$TRAIN_SOURCE/configs/model/qwen35_4b.yaml" \
  --adapter-source "$EXPORTER_SOURCE"
```

该入口在现有安装实现中存在，不表示 `95cfdf…` 的训练环境已经安装它。先确认实际导出工具、模型配置和依赖来源；不向活动训练环境现场补丁安装。

### 7.2 Capture 与完整checkpoint对照

`DATA_CLUSTER_PROFILE` 应是本次run中的路径解析副本，保留精确训练数据/split/normalization内容；不能直接借用一份同名但指向不同数据的profile。

```bash
set -euo pipefail
: "${CAPTURE_PYTHON:?设置经核验的录制输入工具 Python}"
: "${DATA_CLUSTER_PROFILE:?设置与本checkpoint一致的数据路径profile}"
: "${DEPLOY_PYTHON:?设置候选部署runtime的Python绝对路径}"
: "${MODEL_PATH:?设置已核验的本地Qwen snapshot绝对路径}"

"$CAPTURE_PYTHON" -m md_wla.cli.capture_brainco_deployment \
  --bundle "$BUNDLE" \
  --cluster-profile "$DATA_CLUSTER_PROFILE" \
  --data-profile "$TRAIN_SOURCE/configs/data/brainco_psi_sonic10_v1.yaml" \
  --split holdout --seed 20261001 \
  --output "$RUN/trace"

"$DEPLOY_PYTHON" -m md_wla.cli.compare_brainco_deployment \
  --bundle "$BUNDLE" --trace "$RUN/trace" \
  --model-path "$MODEL_PATH" --device cuda \
  --checkpoint "$CHECKPOINT" --training-source-root "$TRAIN_SOURCE" \
  --warm-requests 20 --output "$RUN/parity"
```

capture 不加载模型权重作推理，但会检查bundle文件存在/大小和输入元数据。compare 会使用GPU并启动内部localhost HTTP测试服务。若精确源码校验失败则停止排查；不能去掉 `--checkpoint` 来获得一个看似通过的结果。

### 7.3 预检与模型服务

在 J3 生成新的 `PROFILE` / `SOURCE_LOCK`，且J4通过后，才执行以下对应步骤。底层服务示例必须由前置的完整锁/资产核验约束；最终应由新统一CLI管理，避免用户绕过验证。

```bash
set -euo pipefail
: "${PROFILE:?设置本次生成的recorded_shadow profile绝对路径}"
: "${SOURCE_LOCK:?设置本次生成的source-lock绝对路径}"
: "${PORT:?设置已确认可用且属于本次运行的服务端口}"

"$DEPLOY_PYTHON" -m md_wla.cli.run_brainco_operator \
  --profile "$PROFILE" --source-lock "$SOURCE_LOCK" \
  --preflight-only --output "$RUN/preflight"

"$DEPLOY_PYTHON" -m md_wla.deploy.brainco.policy_server \
  --bundle "$BUNDLE" --model-path "$MODEL_PATH" --device cuda \
  --host 127.0.0.1 --port "$PORT" --no-robot
```

服务保持前台，由本次编排/终端管理真实进程；不要用宽泛pkill或假定存在shutdown HTTP接口。新profile的模型路径、runtime、trace、receipt都应对应本次运行，而不是旧B1。

## 8. 远程执行、日志与交接纪律

- mondo集群执行前阅读当前 Mondo job 手册并核验安装版本；导出可考虑CPU shell/独立任务，推理按明确预算申请GPU，不继承训练的32卡资源设置。
- 本文不附可直接提交的Job YAML。执行时从当前已固定的服务/入口生成并验证配置，不复制历史嵌入payload；保存不可变workspace/source manifest、请求资源、实际Job/Task IDs、提交时间和日志路径。
- 区分requested、accepted/queued、running和completed；服务ready与数值验收完成也分开记录。失败重试产生新attempt并关联前次。
- 将本地与NAS实验产物索引/receipt按约定同步；同步失败保留并报告，不能声称双端一致。
- 本任务不涉及继续训练。如后续确需训练/恢复，重新取得授权，按 `experiments/TRAINING_LOG.md` 规则记录并同步，使用新不可变workspace和原生GC periodic/20；不得因部署问题擅自重启Job 61877。
- 凭据留在现有认证机制中，registry、配置、日志和Git中不保存token、私钥或带凭据URL。

## 9. 下一位执行者的起始清单

1. 确认收到的是“实施D1/D2”的授权，而不只是本文；确认目标设备和允许的服务影响范围。
2. 阅读第0节链接，盘点现有B1与本地未提交工作，保持原样。
3. 开始P0/P1的纯源码和CPU测试工作；先明确支持范围，不把“通用”解释为取消模型合同校验。
4. 同时准备J0/J1所需的具体step、完整训练源码和来源核验材料；不足时明确blocked。
5. 每完成一个工作包，在新的 `experiments/<run>/handoff_status.md` 记录完成项、实际命令/版本、证据链接、失败与下一步。
6. 最终汇报分别列出D1、D2、D3状态，以及“其他checkpoint切换”实际验证过的范围；不要仅汇报所有脚本退出码为0。
