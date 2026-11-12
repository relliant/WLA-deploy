# 从 NAS 交付 WLA 模型到 Thor

在**开发机**运行 [relay_model_to_thor.py](../src/md_wla_deploy_kit/relay_model_to_thor.py)，指定 H100 上可见的 NAS checkpoint 路径：

**开发机编排 → H100 读取 NAS 并导出 bundle → OSS 内网上传 → Thor 公网下载、校验 → 打印人工启动命令。**

这不是 Thor 直接挂载 NAS，也不是在 Mac 上搬运模型。工具不会启动、停止或切换模型服务；普通拉取不覆盖已有 release。此流程仅适用于 WLA/Revo2，不是 GR00T checkpoint 下载工具。

## 1. 开发机准备（一次）

当前开发机是 `/home/sia_luo/Project/md_wla_brainco` 所在的 Linux 主机。使用项目固定开发环境 `.venv-md-wla-dev`，不要用另一套 Conda 的裸 `python3`。

已有该环境时跳过创建；新建前需安装 Python 3.12、uv、SSH 和 tar。本机已有 Python 和依赖缓存，优先离线安装：

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
uv venv --offline --python 3.12 .venv-md-wla-dev &&
uv pip install --offline \
  --python .venv-md-wla-dev/bin/python \
  -r deploy/environments/dev-test.txt -e .
```

这里仅安装项目和 pytest 等开发依赖，**不安装 Torch/CUDA、训练源码或 OSS SDK**。离线缺包时先确认可用网络/代理，不自动切换镜像，不修改全局代理。不要覆盖或复用其他用途的环境。

开发机需已有 `mondo-aliyun-h100` 和 `mondo-thor` SSH 别名、登录权限和已确认的主机密钥。工具严格校验主机密钥；不能通过关闭校验解决连接错误。H100 导出环境和 Thor 模型环境是另外两套环境，开发机安装不负责重建它们。

## 2. 日常拉取命令

**以下命令在开发机执行。** 先把 `CHECKPOINT` 换成实际 NAS 路径；不是选择默认 step，也不是路径通配搜索。

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
CHECKPOINT='/data/nas_ray/home/allen.he/md_wla_revo2_runs/<run>/checkpoints/step-<step>' &&
.venv-md-wla-dev/bin/python -I -B src/md_wla_deploy_kit/relay_model_to_thor.py \
  --checkpoint "$CHECKPOINT" \
  --thor-root /home/nvidia/lsy/mondo-wla-deploy
```

- `--checkpoint` 是 **H100 上**可见的绝对路径。checkpoint 必须完成写入并有 `_SUCCESS`。
- `--release-name` 可选。默认从 `<run>/checkpoints/step-540` 派生 `md_wla-revo2-<run>-step540`；如自定义，后续验证/修复也传相同名称。
- `--thor-root` 使用当前项目根，不使用旧部署根。它需要 `releases/`、当前 `entrypoints/thor/` 和固定模型环境 `.venv-md_wla-thor`。
- **默认不同步训练源码，也不校验源码身份**，直接使用 H100 现有源码目录；不要求它是 Git checkout。新导出沿用 `CODE_REVISION` 中的声明版本，不将其视为已验证的 Git HEAD。
- `--backbone-config` 默认是 H100 训练树中的 `configs/deploy/export_model/config.json`，必须与目标模型匹配。更换训练根或 backbone 时显式传正确远端绝对路径。只有新导出/v1 迁移使用它。
- `--architecture-environment 'KEY=value,KEY=value'` 可选：声明 checkpoint 训练时使用的架构开关（例如 `MD_WLA_DIAGNOSTIC_BLOCK0_QK_NORM_BLEND=1.0`）。省略时记录包内默认集合；声明值写进 `bundle.json`、参与 bundle 身份，服务启动时原样应用。没有白名单，也不与本地常量比较。

只想预览时，在相同命令末尾加 `--dry-run`：不连接主机、不读凭据、不上传或下载，也不查询本地或远端 Git。未提供的版本元数据保持为空。

跑完会打印 JSON 摘要、成功横幅和 `service.start` / `service.stop`。回执保存于 Thor 的 `experiments/relay-<UTC时间戳>/deployment.json`。**交付成功不代表模型进程已经启动或通过推理验收。**

## 3. 常用场景

以下参数加在第 2 节的命令后，仍使用相同 checkpoint、项目根和 release 名。

| 场景 | 参数与行为 |
| --- | --- |
| 拉取新模型 | 默认流程；成功后只打印人工启动命令 |
| 预览 | `--dry-run`；零远端操作 |
| 复查已落盘 release | `--verify-only`；检查结构、语义、全部文件大小和小文件哈希，不重新计算两个大文件的 SHA-256；会写新回执，不是完全只读 |
| 修复坏文件 | `--repair-release`；源 manifest 必须与已有 release 相同；当前前置检查要求文件齐全且 manifest/normalization 可读，缺失文件会提前拒绝 |
| 指定修复源 | `--repair-source /h100/absolute/bundle`；应选实际发布的 bundle，不能把原 v1 当作迁移后的 v2 |
| 下载中断、尚未落盘 | 原命令重跑，复用已有 bundle/对象并从 `.relay-partial/<release>/` 续传；若 release 已落盘，用 `--verify-only` 或按需 repair |
| 新 release 复用已有 bundle | `--cached-bundle /h100/absolute/bundle`；沿用 bundle 的 adapter/source 身份，不冒充重新导出；仍须指定与它对应的已完成 checkpoint |
| 旧 v1 缓存迁移为 v2 | 显式选择缓存和匹配的 `--backbone-config`；原 v1 不改、不硬链接，迁移回执单独记录 |
| 保留 H100 中间结果 | `--keep-work`；否则成功后清理该 release 的 work 目录 |
| 明确要求覆盖 H100 训练源码 | `--sync-source`；见下节，日常拉取不需要 |
| 兼容旧命令 | `--no-sync-source` 仍接受；与 `--sync-source` 互斥 |
| 只交付、不操作服务 | 本来就是默认行为，`--stage-only` 仅为兼容保留 |
| 启动 legacy v1 release | 生成启动命令时需显式 `--model-path`；v2 自包含，不允许外部 backbone |
| 非默认训练开关的 checkpoint | 导出时传 `--architecture-environment`；生成的启动命令不再注入任何环境，服务按 manifest 声明应用 |
| Revo2 tail-hands codec | 同一 v2 schema，`codec.json` 名为 `g1-revo2-motion64-hands12-tail-v1`；契约从 bundle 读取，50 行 @ 50 Hz，无需额外参数 |

### 源码不做身份校验，保留版本元数据

**不要为了拉取模型顺手加 `--sync-source`。** 它会先删除 H100 源码目录的 `src/`、`configs/`，再从开发机 tar 流替换，并逐文件比较 SHA-256。只有明确要覆盖该远端副本时才使用；传输一致性检查仍保留。

relay 不再执行 Git HEAD/dirty 查询，也不比较源码版本：

- **新导出、默认不同步**：读取 H100 `--training-source/CODE_REVISION` 作为快照自带的声明版本，开发机不需要训练仓库。
- **新导出、显式同步**：改读开发机 `--local-training-repo/CODE_REVISION`，不使用远端旧副本的版本声明。
- **显式 `--adapter-source <40位SHA>`**：作为新导出的声明元数据直接传入 exporter，不与 Git 或快照比较；调用者负责填写真实来源，不应使用占位 SHA。
- **缓存、验证和修复**：保留 bundle 本身的版本字段，忽略本轮 `--adapter-source`，不因声明不一致拒绝，也不重标现有 bundle。

现有 bundle 格式仍要求 40 位版本字段，所以没有 `CODE_REVISION` 时需显式提供真实的 `--adapter-source`；不能用 checkpoint 的训练版本冒充导出器版本。这里只保留格式所需元数据，**不证明当前源码与该提交一致**。新导出的 relay code 记录包含 `commit=null`、`source_identity_checked=false` 和元数据来源；由于未检查源码内容，保守设置 `adapter_dirty=true`，避免误称干净 checkout。`--allow-dirty-exporter` 仅为兼容保留，不改变这一行为。

缓存复用仍会探测本轮 `--checkpoint`，要求存在且有 `_SUCCESS`；OSS relay manifest 和交付回执的 checkpoint 字段仍记录本轮参数，training revisions 来自该 checkpoint。因此必须选择与缓存 bundle 对应的 checkpoint，不能拿无关路径占位。缓存/修复不伪造本轮导出命令。

**文件存在性、长度、SHA-256、bundle 格式/模型契约和 release 防覆盖不变。** checkpoint 的 `revisions.source_dirty` 与 exporter 标记不同；现有资产兼容逻辑和 `--allow-dirty-training-source <SHA-256>` 参数仍保留，不在此次 Git 身份检查删除范围内。

## 4. 远端具体执行什么

### Thor 提前预检

在源码同步、写入 H100 helper、导出、OSS 操作、读取凭据、修改 release 或写回执之前，先检查当前 Thor 布局：

- 项目根、`releases/` 和可执行的 `.venv-md_wla-thor/bin/python`；
- `entrypoints/thor/launch_thor_model_service.py`、`md_wla_thor_ops.py`、`thor_model_service.py`；
- 固定解释器下的包限定 selector 导入及实际模块来源。

缺失即拒绝，不回退到旧 `tools/` 或另一套环境。这个预检不创建远端目录、不启动服务。容量预检仍分别使用估算大小和实际 bundle 大小。

### H100 导出和 OSS 上传

复用 [export_thor_revo2_bundle.py](../src/md_wla_deploy_kit/export_thor_revo2_bundle.py) 和 [md_wla_revo2_compat.py](../src/md_wla_thor/wla/md_wla_revo2_compat.py)，按 wrapper 需要的 scratch 目录形状投递到本次 H100 work 目录。**关闭训练源码同步不等于整次交付只读**：helper、导出结果和 OSS 对象仍会写入。

导出在 H100 读取 checkpoint，生成自包含 `g1.revo2.bundle.v2`，把匹配的 backbone config 纳入 manifest。大模型可能需要约 50 GB CPU 内存；工具定期报告 staging 体积。

上传器逐文件校验后经上海 OSS 内网端点上传。当前实现会按已有对象大小跳过上传；这不是对远端已有对象内容的完整哈希复核，最终下载仍按 manifest 校验。凭据仅在执行实际交付时由现有流程在内存中使用，不写日志或回执。

### Thor 下载和验证

Thor 使用标准库下载器，经 OSS 公网端点拉取，**不向模型环境安装 `oss2`**。

下载暂存于 `releases/.relay-partial/<release>/`，支持续传；核对文件长度和 SHA-256 后原子落到 `releases/<release>/`。普通拉取拒绝覆盖已有 release。repair 的底层下载器支持补文件，但当前顶层命令会先拒绝文件缺失的 release；目前只适用于文件齐全、manifest/normalization 可读而部分普通文件校验失败的情况。该既有限制未在本次布局适配中改动。

随后固定模型解释器直接调用 `md_wla_thor.wla.wla_model_selection.load_selection`。资源根显式绑定所选 Thor 项目，不依赖旧源码搜索路径。

### 人工启动和停止

回执生成的命令使用当前 `entrypoints/thor/` 入口、`-I -B` 和明确的 bundle/解释器；v2 不含外部 `--model-path`。由操作者在 **Thor** 终端执行 `service.start`，日志留在前台，Ctrl+C 停止。

relay 本身不执行这些命令，不改 `service/current-run.json`，不安装 systemd 单元、不停止其他服务。旧 release 仍保留；切回旧模型也必须由操作者手动停止/启动。

### 可选 `--smoke` 的当前限制

`--smoke` 参数仍保留，但**不属于本次布局适配已验证、可直接推荐的流程**。当前 Thor ops 的 recorded-smoke 路径存在桥接脚本未解析及旧桥接环境名的问题，需要单独修复并部署对应 ops 代码后再验收。

不要把 `--verify-only --smoke` 当作当前必做步骤，也不要把曾经旧目录中的 smoke 成功记录当作新项目已通过。单纯 `--verify-only` 使用 selector 的快速校验：检查结构、语义、全部文件存在性和大小，以及除 `model.safetensors`、`processor/tokenizer.json` 以外的文件哈希；不会重新完整计算这两个大文件的 SHA-256。它会写回执，但不证明在线服务或推理成功。真实服务/推理验收与机器人实机验收都另行进行。

## 5. 其他参数和前提

| 参数 | 默认/用途 |
| --- | --- |
| `--thor-host` / `--h100-host` | `mondo-thor` / `mondo-aliyun-h100` |
| `--training-source` | H100 的 `/data/nas_ray/home/sia.luo/mondo_wla` |
| `--local-training-repo` | `/home/sia_luo/Project/mondo_wla`；仅显式同步时需要 |
| `--export-python` | H100 的 `/data/nas_ray/home/sia.luo/mondo_wla/.venv-export/bin/python`，需已有导出依赖 |
| `--work-root` | H100 的 `/root/md_wla_relay`，成功后清理本次 release 子目录，除非 `--keep-work` |
| `--backbone-config` | H100 的 `/data/nas_ray/home/sia.luo/mondo_wla/configs/deploy/export_model/config.json` |
| `--bucket` / `--prefix` | `md-ai-kit-train-sh` / `models/thor_relay` |
| `--oss-auth-file` | H100 既有 OSS 认证配置；需对所选位置具有相应权限，不复制进项目 |
| `--endpoint-internal` / `--endpoint-public` | 上海 OSS 内网 / 公网端点 |
| `--operation-timeout` / `--transfer-timeout` | 180 秒 / 7200 秒 |
| `--allow-missing-episodes` | 保留的 normalization 兼容参数；实际 bundle 身份和回执中的 waiver 必须匹配 |

- Thor 空间要求至少为 bundle 大小 × 1.02 + 0.5 GB；22 GB 模型约需 23 GB，不含已保留 release。
- H100 必须能访问 NAS、导出依赖和匹配配置；这些不是开发机安装成功就能保证的。
- Thor 公网下载产生 OSS 下行流量费用，按实际存储服务费率计；不把历史速度或费用当作当前保证。
- 网络失败先确认连接/代理，不关闭主机密钥校验，也不不断重跑整条命令。

## 6. 本地开发验证（不传模型）

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
.venv-md-wla-dev/bin/python -I -B src/md_wla_deploy_kit/relay_model_to_thor.py --help
```

专项测试使用 mock 和临时文件，不联系 SSH 主机或 OSS：

```bash
cd /home/sia_luo/Project/md_wla_brainco &&
TEST_TMP=$(mktemp -d /tmp/wla-relay-test.XXXXXX) &&
PYTHONDONTWRITEBYTECODE=1 .venv-md-wla-dev/bin/python -I -B -m pytest \
  -p no:cacheprovider --basetemp="$TEST_TMP/pytest" \
  tests/deploy_kit/test_relay_model_to_thor.py -q
```

本地测试和只读 Thor 布局检查只能证明脚本接口与环境对接；不等于真实 NAS→OSS→Thor 传输、模型推理或机器人动作验收。

相关说明：[安装说明](install.md)、[部署分层](md_wla_deployment_chain.md)、[双机现场流程](../README.md#quickstart)。
