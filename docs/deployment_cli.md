# 多 checkpoint 部署编排：当前实现与接口

本文件描述 **当前代码**，不是全部执行方案已完成的声明。原始目标与验收纪律见 `job61877_brainco_deployment_handoff.md`。

## 当前范围

已实现 P0/P1 的源码与 CPU 功能，以及 P2 的模拟进程生命周期基础。模型包仍为独立的 `md_wla`；新的 `md_wla_deploy` 只使用 Python 标准库，不导入模型、torch 或机器人 SDK。
旧 `README.md`、`config/`、B1 bundle 与 Thor venv 保持原样。没有初始化 Git、提交、启动模型、使用 GPU、提交集群任务或控制机器人。

以下命令当前可用：

- `delivery-inventory --output FILE`：读取旧交付的小文件并保存当前大小/SHA-256 清单，不执行旧 venv。
- `checkpoints inspect --bundle PATH --scope metadata|full [--output FILE]`。
- `checkpoints register --bundle PATH --id ID --identity FILE`。
- `checkpoints list/show` 与 `checkpoints alias --name NAME --target EXACT_ID`。
- `resolve --checkpoint ID --runtime ID --site ID --mode recorded_shadow --output NEW_RUN [--allow-alias]`。
- `verify --run RUN --scope metadata|full`。
- `status/stop --run RUN`：仅管理拥有 Linux pidfd 所有权证明的本次进程；尚未启动的运行显示 resolved。

**`checkpoints import`、`compare`、`serve`、`switch` 当前明确拒绝执行。** 这些命令的参数和错误码已提供，但生产训练来源核验、完整 DCP 分片验证、数值验收门禁、backbone 完整性、正式模型服务及切换/回退尚未接通。不能把保留的接口当成可部署能力。`serve` 返回未就绪，其他保留能力返回不支持，不会停止其他进程。

## 安装与首次使用

编排包要求 Python ≥3.11，运行时无外部依赖。构建依赖固定为 setuptools 83.0.0；这不是模型运行环境或 torch 依赖锁。

本次已在全新的 `.venv-deploy/` 中离线安装 wheel，未使用 `venv-32d4d52871/`。从仓库根目录运行：

```bash
.venv-deploy/bin/wla-deploy --help
.venv-deploy/bin/wla-deploy --root "$PWD" checkpoints list
.venv-deploy/bin/wla-deploy checkpoints inspect \
  --bundle "$PWD/bundles/b1-step5000-b21d320938" --scope metadata
```

没有从历史 receipt 自动注册模型，因而初始列表为空。B1 已有本次完整 bundle 哈希检查，但其 job/task 来源及推理语义没有在本轮独立认证。Job 61877 尚无固定 step，不创建占位注册记录。

新机器的通常安装流程：

```bash
python3 -m venv .venv-deploy
.venv-deploy/bin/python -m pip install .
```

若包索引不可达，使用已经具备 **setuptools 83.0.0** 的构建 Python 生成 wheel，再向干净 venv 离线安装：

```bash
python3 -m pip wheel --no-build-isolation --no-deps --wheel-dir /absolute/new-build-dir .
.venv-deploy/bin/python -m pip install --no-index --no-deps \
  /absolute/new-build-dir/md_wla_deploy-0.1.0-py3-none-any.whl
```

本次两次在线构建分别因代理 HTTP403/HTTP502 失败，最终采用以上离线方式通过安装。所有 wheel/运行证据放入 `experiments/`。

## 身份输入和注册

模型身份 sidecar 使用 `wla.deploy.identity.v1`，包括：

- `family`：仅 `brainco-baseline-v1`。
- `origin`：整数 job/task/step 和 owner，必须来自实际核验的元数据，不能猜测。
- `contract`：明确的推理合同；见 `configs/templates/brainco_identity.json.example`。模板中的 null origin 故意无法通过 schema；模板中的合同也必须逐项与精确训练源码核对，不能直接当成 Job 61877 的已验证默认值。
- `provenance`：当前仅接收 `status=declared`，可以保存 `scope`/`sha256` 证据引用；`verified` 的证据导入尚未实现，会明确拒绝。声明 SHA、提供一条证据引用或通过文件哈希检查均不能提升来源状态。
- 可选 `predecessor`：已存在的确切注册 ID。

注册将读取完整 bundle 的全部文件，包括约22GB B1 权重，并检查清单、文件大小、SHA-256、路径边界及 BrainCo 元数据。bundle ID 严格为 **原始 `bundle.json` 文件 SHA-256**。成功注册不等于来源认证、推理验收或服务就绪。

```bash
.venv-deploy/bin/wla-deploy --root /absolute/repo checkpoints register \
  --bundle /absolute/bundle --id exact-reviewed-id --identity /absolute/identity.json
```

注册输出为 `configs/checkpoints/<id>.json`，保存 training/exporter source、backbone、dataset/split/statistics、完整文件清单及模型身份。重复 ID 一律拒绝，不能用新权重覆盖旧记录；纠错使用新 ID 和 predecessor。

已有 bundle 中的 `sampling_strategy`、`target_epochs` 等已分类训练参数保留原文件，不经过旧训练 parser，不会删除字段。未知 top-level 字段因无法确定是否影响推理而拒绝，新增分类需审阅与测试；不会按字段名猜测后静默接受。外层未知版本、未知推理合同、EMA、recurrent belief、source-static-v1 prompt 均拒绝。

## Runtime 记录

`configs/runtimes/<id>.json` 的必需字段：

- `schema=wla.deploy.runtime.v1`、`id`、`family=brainco-baseline-v1`。
- `source` 为实际 runtime 源码的完整40字符 SHA，`wheel_sha256` 为真实 wheel 文件哈希。
- `module_files`：完整 `md_wla` Python 文件清单，每项为相对路径及 `bytes`/`sha256`。
- `architecture`：x86_64 或 aarch64；`python_version` 为精确三段版本。
- `dependencies`：名称→精确版本，至少 torch/transformers；CUDA/kernels 身份的独立证据仍待 P2 接入。
- `environment`：当前 BrainCo bundle 中五个已支持 diagnostic flags，必须全部明确填写；不接受任意环境变量或模型元数据提供的 shell/module。
- `provenance`：当前只接收 declared。

Runtime 文件不含 Python/venv 路径。全量验证将比较实际模块与所选 wheel，随后执行指定可信 Python 的 `-I -B -c` 固定探针：只读取平台、包版本和 `md_wla` 模块位置，不导入 torch/md_wla、不初始化 CUDA。此探针不构成 CUDA kernels 或训练源兼容性验收。

## Site/host 绑定

`configs/sites/<id>.json` 的必需字段：

- `schema=wla.deploy.site.v1`、`id`、`host=127.0.0.1`、`port`、`device=cpu|cuda`。
- `artifact_root` 与 `bundles`：bundle ID→该 root 内的 locator。换挂载点只更换 site，不更改模型身份；越界路径/链接拒绝。
- `runtimes`：runtime ID→`python`/`module_root`/`wheel`/`environment_receipt` 路径。
- `backbones`：revision→本地 snapshot 路径。
- `trace`：绑定的录制 trace 路径，不能冒用旧 trace 身份。
- `source_lock_template`：非正式旧 schema 模板，其 md_wla source/wheel 必须与选定 runtime 一致。

除 bundle locator 外，相对路径统一从 `configs/sites/` 解析。私有绑定使用被忽略的 `*.private.json`；不保存凭据。此版本没有 site 模板中的实机端点扩展，也不接收 actuation permission。

解析只执行小元数据/大小核验，编译为现有严格 `brainco.g1.profile.v1` 和 `brainco.g1.source_lock.v1`。原模板的 SONIC/Revo2/decoder/SDK/calibration 声明不会被认证或自动更新；model-owned 的 bundle/source/backbone/dataset/split/weights/normalization 从新 bundle/registration 生成。

## 不可变运行与证据范围

`resolve` 的输出目录必须不存在，先写隐藏 staging，再在并发锁内发布。其内容：

- `resolved.json`：checkpoint/runtime/site 的内容哈希、实际绝对路径、固定 argv/env、run_id、无机器人授权范围、编排源码树文件哈希。
- `seal.json`：原始 resolved 文件哈希，用于意外篡改检测；不是签名，也不防同一用户恶意同时重写配置与 seal。
- `profile.yaml`：JSON 格式的有效 YAML，保持旧严格 schema。
- `source-lock.json` 与 `resolution-receipt.json`。

启动意图仅允许 loopback、recorded_shadow/no-robot，不继承父进程的 PYTHONPATH、LD_PRELOAD、行为 overrides 或凭据。别名必须显式 `--allow-alias`，启动前只解析一次；之后更新别名不改变已有运行。

`verify` 每次写入独立 `verifications/<uuid>/report.json`，不会覆盖前次结果：

- metadata：检查所有文件存在/大小，哈希小型训练 JSON 和 bundle manifest，不读取大权重/tokenizer 内容。
- full：哈希全部 bundle、核对实际 runtime 源码与 wheel/固定探针，检查 backbone 目录存在。**当前还未核验 backbone 文件内容、精确训练源码、完整环境/CUDA 和数值报告，因此 `ready_for_serve=false`、`source_provenance_verified=false` 始终保留。**

测试用 tiny bundle 可以通过元数据检查，不能成为正式模型或真实 runtime；全量/生产门禁仍拒绝它们。

## 进程生命周期基础（CPU 模拟与单 checkpoint 本地实测）

`process.py` 提供 serve/status/stop 底层 API。可信调用方必须先做 full/来源/数值验收门禁；当前 CLI 尚未把它接为生产启动能力。

它管理真实前台子进程，检查端口占用与 `/receipt` 监听者所有权；每次写独立 attempt 的 snapshot、owner、stdout/stderr、实际 receipt、smoke 和状态。所有权绑定 run_id、attempt token、PID、启动 ticks、UID、boot ID、argv。通过 Linux pidfd 发信号，不使用 bare PID、进程组 kill、pkill 或通用 shutdown 接口。仅管理直接 worker，不管理其任意子进程。

状态区分 starting/ready/failed/stopped；receipt 通过但未提供 smoke callback 时仍不 ready。`protocol.py` 提供已捕获完整 JSON 请求的 HTTP smoke，以及旧 bundle、重复请求、错误 session、缺历史、未知合同的拒绝检查；`recorded_warm_smoke` 至少保存并完整检查20份响应。2026-10-10 已通过独立实验助手对 Job 61877 step55000 执行真实本地无机器人服务检查、ready→所属进程 stop，另有8个样本的严格原始 DCP 数值对照。详见 [本地验证状态与证据](../experiments/job61877-d2-local-20261009-r1/handoff_status.md)。这不代替生产统一 CLI/source-lock 集成、完整 D2 或 Thor 验收，`wla-deploy serve` 仍保持拒绝。

回调使用有界前台监控与 daemon thread；Python 无法强制取消 callback，调用方仍需给网络 I/O 设置超时。任何模拟结果均不证明真实模型冷启动、显存、时延或任务成功率。

## CPU 测试与错误码

```bash
python3 -m pytest -q
```

默认只运行 `tests/unit/` 与 `tests/integration/`；`tests/gpu/` 不在默认路径中。

CLI 返回结构化 JSON。错误码：2 配置错误，3 资产缺失，4 完整性失败，5 能力不支持，6 未就绪，7 推理/非预期退出，8 进程所有权错误。每次校验/进程尝试产生独立证据。

下一步按 P2→P3→P4 接通真实证据门禁、DCP importer、生产服务与切换/授权回退。Job 61877 本轮已固定 step55000、认证训练源码并通过本地录制数值与实验服务链路；Thor 与独立原训练参考环境等完整验收仍待完成。后续 checkpoint 仍须分别补齐 J0/J1 的目标设备、资源预算、明确 step 和可认证训练源；禁止自动选择 latest 或绕过严格检查。
