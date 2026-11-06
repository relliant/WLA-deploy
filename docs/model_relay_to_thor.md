# 切换 Thor 上的模型（使用方法）

给一个训练 checkpoint 路径，一条命令走完：**h100 导出 → OSS 中转 → Thor 拉取校验 → 打印启用命令**。
入口在工作站，它自己不搬模型字节，只编排三台机器上的程序。

模型推理服务是**前台命令行进程**，由你在专用终端里起、Ctrl+C 停；本工具从不启动、重启或停止它，
也不开机自启。工具最后打印一条 `start` 命令（含需要的许可环境变量），你照着起即可。

## 1. 一条命令

```bash
cd /home/sia_luo/Project/md_wla_brainco
python3 src/md_wla_deploy_kit/relay_model_to_thor.py \
  --checkpoint /data/nas_ray/home/allen.he/md_wla_revo2_runs/<run>/checkpoints/step-540 \
  --release-name md_wla-revo2-job76639-step540 \
  --thor-root /home/nvidia/lsy/md_wla_depoly/g1_brainco
```

- `--checkpoint` 是 **h100 上的** checkpoint 目录（NAS 路径），不是工作站上的副本。
- `--release-name` 用 `md_wla-revo2-job<job id>-step<step>`；省略时按路径派生
  （`<run>/checkpoints/step-540` → `md_wla-revo2-<run>-step540`）。**同一个模型请始终用同一个名字**，
  release 目录不可覆盖。
- `--thor-root` 是 Thor 部署根。
- `--backbone-config` 默认是 **h100 上**的 `/data/nas_ray/home/sia.luo/mondo_wla/configs/deploy/export_model/config.json`，对应 Qwen3.5-4B revision `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a`。其他配置可显式传入匹配 revision 的远端绝对路径。仅新导出/v1 迁移读取配置；已有 v2 缓存、`--verify-only`、`--repair-release` 不读取。
- 本地训练仓库 `configs/deploy/export_model/` 保存同一配置及 `.cache/huggingface/trees/` 下的 revision 回执，随源码同步保留在 H100。更换训练源码根目录时，按需显式覆盖配置路径。
- checkpoint 声明 `source_dirty` 时，工具自动从导出结果携带资产身份并记录到回执；
  部署端无需为此设置环境变量。

跑完在终端打印一份 JSON 摘要和成功横幅；权威回执在 Thor
`experiments/relay-<UTC时间戳>/deployment.json`，其中的 `service.start` / `service.stop`
就是启用和停止这两条命令。

## 2. 日常切换流程

| 步 | 做什么 | 怎么确认 |
| --- | --- | --- |
| 1 | 确认 checkpoint 已训练完 | h100 上 `test -f <checkpoint>/_SUCCESS`；缺这个标记工具直接拒绝 |
| 2 | 跑上面那条命令 | 全程 40–75 分钟，拉取段占大头；每段都有进度行 |
| 3 | 看回执 | `deployment.json` 里 `bundle_id`、`service.start`、`episode_waiver` 符合预期 |
| 4 | 在 Thor 上起模型进程 | 照抄 `service.start` 在专用终端运行；加载完成后另开终端跑 `--verify-only --smoke` 复核 |
| 5 | 现场起链路 | 机器人 `]` 站好 → Thor 起发送器（`MD_WLA_BUNDLE` 指同一个 release）→ 机器人 `[` 交权 |

第 4 步与换模型无关的门不变，见 [双机检查与分阶段启动](md_wla_thor_robot_startup.md)；发送器默认
`releases/md_wla-revo2-job76639-step540/bundle`，换模型时用 `MD_WLA_BUNDLE` 覆盖，不必改脚本。

## 3. 常用场景

| 场景 | 命令 |
| --- | --- |
| 正常切一个新模型 | 上面那条；跑完按打印的 `start` 命令人工起进程 |
| 只落盘不校验服务 | 本来就是这样：工具不碰服务；`--stage-only` 仅为兼容保留 |
| 模型进程已经在跑，想复核这个 release | 加 `--verify-only --smoke`（仍要传同一个 `--checkpoint` 与 `--thor-root`，release 名由它派生）：重读 Thor 上的 release 并跑 recorded-smoke，不重跑 22G |
| 拉取成功但缺文件 / 校验不过 | 加 `--repair-release`：先补齐 OSS（上传器幂等），再逐个文件核对，只补缺失或损坏的那些 |
| 中途断了 | **原命令重跑**：源码同步幂等、已导出的 bundle 跳过、已传对象跳过、下载从 `.relay-partial/<release>/` 续传 |
| 旧 v1 缓存升级为独立 v2 | 默认使用上述配置，其他 revision 显式传入 `--backbone-config`；工具调用现有 `md_wla.cli.migrate_revo2_bundle` 普通复制到本次 work 目录的独立输出，原 v1 不改、不硬链接，上传迁移后的 v2 |
| 新 release 复用旧缓存 | 加 `--cached-bundle /h100/absolute/old/bundle`；缓存路径与 `--release-name` 解耦。显式源永不被本次 cleanup 删除 |
| 切回旧模型 | Ctrl+C 停当前进程，再用旧 release 的 `service.start`（回执或 `--verify-only`)起一次 |
| 本地导出代码有未提交改动 | 默认拒绝；确要用就加 `--allow-dirty-exporter`（bundle 会记 `adapter_dirty=true`，Thor 随后会拒绝，只适合先看导出结果） |
| 新 v2 导出使用匹配 backbone 结构 | 默认使用上述配置，也可用 `--backbone-config` 覆盖；配置会进入 bundle |
| 启动旧 v1 release | 显式 `--model-path <Thor 上的绝对路径>`；没有共享默认值 |
| 想先看它要做什么 | `--dry-run`，不连任何主机 |

## 4. 参数速查

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--checkpoint` | 必填 | h100 上的 checkpoint 绝对路径 |
| `--release-name` | 按路径派生 | Thor `releases/` 下的目录名，不可复用 |
| `--thor-root` | 必填 | Thor 部署根（含 `releases/`、`tools/`） |
| `--allow-dirty-training-source` | 无 | checkpoint 声明脏源码时的资产身份（SHA-256） |
| `--verify-only`（别名 `--activate-only`） | 关 | 复用 Thor 上已有的 release：只校验、打印启动命令；`--checkpoint` 仍必填，用来确定 release 名 |
| `--repair-release` | 关 | 补齐已有 release 的缺失/损坏文件；修复源 manifest 必须与已发布身份一致 |
| `--repair-source` | 默认该 release 的 work 缓存 | 仅 repair 使用；迁移发布可显式指向当时实际上传的 v2 bundle，不能误用原 v1 |
| `--stage-only` | 关 | 兼容保留；工具本来就不碰服务 |
| `--allow-missing-episodes` | 无 | 旧式 normalization 缺 episode 列表时的 statistics hash |
| `--smoke` | 关 | 对**已经在跑**的模型进程跑 recorded-smoke |
| `--backbone-config` | `/data/nas_ray/home/sia.luo/mondo_wla/configs/deploy/export_model/config.json` | h100 上匹配训练 revision 的 HF `config.json`；复制进 v2 bundle |
| `--cached-bundle` | 无 | h100 上已有 bundle 的绝对路径；仅普通 deploy 可用，可用新 release 名复用旧缓存 |
| `--model-path` | 无 | 仅 legacy v1 的显式外部 backbone；v2 会拒绝 |
| `--keep-work` | 关 | 保留 h100 上的导出中间产物（默认成功后删除） |
| `--bucket` / `--prefix` / `--oss-auth-file` | `md-ai-kit-train-sh` / `models/thor_relay` / h100 上的 auth.json | OSS 位置与凭证 |
| `--endpoint-internal` / `--endpoint-public` | 上海内网 / 上海公网 | 上传走内网，Thor 只能走公网 |
| `--transfer-timeout` | 7200s | 导出/上传/下载单段超时 |
| `--thor-host` / `--h100-host` | `mondo-thor` / `mondo-aliyun-h100` | ssh 别名；换机时显式传 |
| `--local-training-repo` / `--training-source` | 工作站 `~/Project/mondo_wla` / h100 上 `/data/nas_ray/home/sia.luo/mondo_wla` | 源码同步的两端 |
| `--export-python` / `--work-root` | `/data/nas_ray/home/sia.luo/mondo_wla/.venv-export/bin/python` / `/root/md_wla_relay` | 导出解释器与 h100 scratch 目录 |
| `--adapter-source` | 本地 `git rev-parse HEAD` | 写进 `bundle.json` 的导出代码版本 |

## 5. 它到底做了什么

```mermaid
flowchart LR
  ws[工作站<br/>md_wla_brainco] -->|tar src/ configs/ over ssh| h100[mondo-aliyun-h100]
  ws -->|ssh 编排| thor[mondo-thor]
  nas[(NAS checkpoint 24.7G)] -->|本地读| h100
  h100 -->|export_revo2_bundle| work[/root/md_wla_relay/&lt;release&gt;/bundle]
  work -->|oss2 内网端点| oss[(OSS cn-shanghai)]
  oss -->|公网端点 标准库 Range| rel[Thor releases/&lt;release&gt;/bundle]
  rel -->|load_selection 校验| sel[bundle_id / schema]
  sel -->|写回执 + 打印 start 命令| receipt[experiments/relay-&lt;stamp&gt;/deployment.json]
```

| 段 | 谁跑 | 端点 | 实测 |
| --- | --- | --- | --- |
| 上传 | h100（在 VPC 内，NAS 本地挂载） | `oss-cn-shanghai-internal.aliyuncs.com` | 约 69 MB/s，22G 约 6 分钟，走内网不计公网流量 |
| 下载 | Thor（不在 VPC） | `oss-cn-shanghai.aliyuncs.com` | WiFi 8–18 MB/s，22G 约 20–45 分钟 |

**Thor 连不上 `-internal` 端点**，所以下载必须走公网并产生下行流量费（22G 约十几元）。

### 5.1 训练源码同步

导出用的是 h100 上那份训练仓库（默认 `/data/nas_ray/home/sia.luo/mondo_wla`）。工具把本地
`src/`、`configs/` **直接覆盖**过去（远端 `rm -rf` 后从一个 tar 流解包，h100 上没有 rsync），
然后两端各算一遍逐文件 SHA-256 清单比对（missing/extra/differing），不一致就停。
`--no-sync-source` 跳过这一步。`--adapter-source` 默认取本地 `git rev-parse HEAD`。

### 5.2 导出（h100）

复用仓库里已审过的 [export_thor_revo2_bundle.py](../src/md_wla_deploy_kit/export_thor_revo2_bundle.py)，
不另造一套。工具把它和依赖 [md_wla_revo2_compat.py](../scripts/md_wla_revo2_compat.py) 按
`src/md_wla_deploy_kit` + `scripts` 的目录形状投到 `<work>/<release>/tool/` 再执行。
导出把 24.7G 分片读进 CPU 内存（约需 50G RAM）再一次性写 22G safetensors，全程静默，
工具每 30 秒打一行 staging 体积。新导出生成 `g1.revo2.bundle.v2`，把明确指定的
`--backbone-config` 复制为 `backbone/config.json` 并纳入 manifest；运行时不再访问该源路径、共享权重或网络。
已有 v2 缓存经过完整 manifest、内嵌 config 大小/hash 与 provenance 校验后直接复用。已有 v1 缓存则调用训练仓库现成迁移 CLI，输出名绑定源 manifest identity；已有迁移输出只有在源 manifest、权重 identity 和 config provenance 全部匹配时才复用，否则拒绝覆盖。回执的 `delivery.action` 明确区分 `export`、`reuse`、`migrate`，并记录实际源与上传目录。

两个「脏」是分开的：

| 脏的对象 | 开关 | 效果 |
| --- | --- | --- |
| 导出代码本身（本仓库 `src/`、`configs/` 有未提交改动） | `--allow-dirty-exporter` | 追加 `--adapter-dirty`；本工具随后停住，因为 Thor 端的 `wla_model_selection` 拒绝 `adapter_dirty=true` |
| 训练 checkpoint（`revisions.source_dirty=true`） | `--allow-dirty-training-source <身份>` | 导出时自动携带并记录资产身份；部署端不需要手工导出环境变量 |

### 5.3 上传（h100 → OSS 内网）

```
oss://<bucket>/<prefix>/<release>/bundle/<bundle 内相对路径>
oss://<bucket>/<prefix>/<release>/relay-manifest.json     # 最后写，写了才算上传完整
```

上传前逐个文件按 `bundle.json` 的 sha256 复核本地内容；对象大小已存在即跳过（续传）。
凭证只在内存里流转，不落盘、不打印。

### 5.4 拉取（Thor，纯标准库）

Thor 运行时是冻结的、没有 `oss2`，下载器 `relay_thor_puller.py` 用标准库自签 OSS V1 请求
（三级域名寻址），脚本源码通过 ssh 一次性喂给 `/usr/bin/python3 -I -B`，不落脚本文件。

取 manifest → 预检剩余空间（不足即拒绝）→ 下载到 `releases/.relay-partial/<release>/`
（断线续传，每 1GB 一行进度）→ 逐文件校验长度与 sha256 → `os.rename` 原子落到
`releases/<release>/`。已存在的 release 目录永不覆盖。

### 5.5 校验与交付启动命令

1. 用 Thor 的 `.venv-md_wla-thor` 跑 `tools/wla_model_selection.py::load_selection` 核对 schema 与 `bundle_id`；
2. 读 `bundle/normalization.json` 判断是否需要 `MD_WLA_ALLOW_MISSING_REVO2_EPISODES`；
3. 生成两条命令并写进回执：
   - `service.start`：`cd <root> && [许可环境变量] .venv-md_wla-thor/bin/python -B
     tools/launch_thor_model_service.py --root … --bundle … --python …`（v2 不含 `--model-path`）
   - `service.stop`：`tools/md_wla_thor_ops.py stop --root … --bundle …`
4. 加 `--smoke` 时对你**已经起好**的进程跑
   `recorded-smoke --request assets/inputs/recorded-request.json`（首次推理是冷启动，会自动重试一次）。

工具到此结束：不写 systemd 单元、不重启任何服务、不改 `service/current-run.json`。
`md_wla-thor.service` 在现场已 `stop` + `disable`（文件保留），开机不会自启。

## 6. 怎么判断这次切换成功

分两步，缺一步都不算完成。

**第一步：交付成功**（工具打印 `**************done*****************` 就是这一步）

- `receipt.bundle_id` 与预期模型一致；
- `receipt.service.start` 指向的 release 与 `bundle` 同名；
- `receipt.episode_waiver` 为 `null`，或等于你传的 `--allow-missing-episodes`。

**第二步：进程与推理成功**（人工，工具不代劳）

- 照 `service.start` 起进程后，日志出现加载完成；
- 另开终端 `--verify-only --smoke`，`recorded_smoke.passed=true`（只推理，不发机器人动作）；
- `tools/md_wla_thor_ops.py status` 里 `model_loaded`、`interface_ready` 均为 true。

**这些都不等于实机任务验收。** 物理动作仍按现场流程确认。

## 7. 常见故障

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 导出阶段长时间无输出 | 正常：读 24.7G 进内存后一次性写 22G | 工具每 30s 打一行 staging 体积；也可在 h100 看 `ps`/`du -sh` |
| `403 SecondLevelDomainForbidden` | 该桶要求三级域名寻址 | 工具已自动用 `<bucket>.<endpoint>`；若自己写脚本，别用 path-style |
| `insufficient free space` | Thor 剩余空间 < bundle×1.02+0.5G | 删无用 release（工具不会自己删） |
| `release already exists` | release 目录不可覆盖 | 换 `--release-name`，或用 `--verify-only` 复用已有 release |
| `Missing/escaping bundle asset: bundle.json` | 早期版本上传器漏传了 `bundle.json` 本身（它不被自己的清单列出） | 用 `--repair-release`：会补传并只下载这一个文件 |
| `model service is not running or unreachable` | 加了 `--smoke` 但进程还没起 | 先照 `service.start` 起进程，再跑 `--verify-only --smoke` |
| 起了进程但 status 一直不 ready | 服务加载失败（多为许可或权重问题） | 看前台终端日志与 Thor `experiments/service/<run>/state.json` 的 `error` |
| 手动 import 成功，进程却报 `No module named 'md_wla'` | 手动检查用了另一个环境目录 | 核对 `.venv-md_wla-thor`（下划线）与 `.venv-md-wla-thor`（连字符），见下节 |
| `source trees differ ... after the transfer` | h100 上那份训练仓库没同步成功 | 重跑；仍失败则手动确认 `/data/nas_ray/home/sia.luo/mondo_wla` 可写 |
| `ssh: connect ... Network is unreachable` | 飞连/tailscale 抖动 | 工具对 ssh 有 5 次退避重试（5/10/20/40s）；整段失败时重跑即可续 |

### 环境路径必须与启动命令一致

正式模型环境是 **`.venv-md_wla-thor`**，不是 `.venv-md-wla-thor`。两者是不同目录；
在后者安装或测试成功，并不能证明前者可用。先在 Thor 上只读核对：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
.venv-md_wla-thor/bin/python -I -B -c \
  'import sys, torch, md_wla, md_wla.deploy.revo2; print(sys.executable); print(md_wla.__file__); print(torch.__version__, torch.cuda.is_available())'
```

进程失败时查看 `service/current-run.json` 指向的运行目录中的 `state.json.error`，
不要把进程还活着当成模型就绪，也不要不断重启或仅凭目录名猜测“环境被删”。
从 uv 缓存恢复依赖时必须匹配冻结版本和平台，不能按缓存目录排序随意选择同名包。

2026-10-30 本次恢复后，正式环境的依赖按仓库冻结清单核对通过，`md-wla==0.1.1`、
`torch==2.11.0+cu130`，CUDA 实测通过。新实例的无动作验证证据在 Thor：

- `experiments/operations/20261030T110344.269472Z-recorded-smoke.json`：`passed=true`；
- `experiments/operations/20261030T110613.296578Z-status.json`：`model_loaded`、
  `interface_ready`、`recorded_inference_checked` 均为 true。

这仅证明该模型服务实例与录制输入推理通过，未启动机器人动作。

## 8. 硬前提与成本

1. **Thor 剩余空间 ≥ bundle 大小 × 1.02 + 0.5 GB**（22G bundle 约需 23G）。
2. **h100 上凭证文件可读且对该 bucket 有读写权限**（默认
   `/data/nas_ray/home/sia.luo/.oss-genrobot/auth.json`）。
3. 成本：公网下行 22G 约十几元/次；重复跑靠 manifest 跳过已传/已下，不重复计费。

## 9. 明确不做

- 不启动、重启、停止模型进程，也不写 systemd 单元：进程由人起停。
- 不做热换权重：换模型就是 Ctrl+C 停旧进程、用新 release 的 `service.start` 起新进程。
- 不写 `scripts/`、不改 `sync_deployment.py`：模型是 L4 资产，与代码走不同通道。
- 不自动删 Thor 上的旧 release，不改 NAS 上其他任务可能引用的共享代码副本。

## 10. 相关

- 部署分层与每层验证：[md_wla_deployment_chain.md](md_wla_deployment_chain.md)
- 手工换模型 / 服务契约：[model_switching.md](model_switching.md)
- 双机启动与现场门：[md_wla_thor_robot_startup.md](md_wla_thor_robot_startup.md)

---

## 附：为什么是这个形状

- **两段两个端点**：h100 在 Aliyun VPC 内，能用内网端点（约 69MB/s，不计公网流量）；Thor 不在
  VPC、只连得上公网端点，所以上传和下载必须由不同机器发起。让工作站直接传公网等于把 22G 挤过
  办公网出口，没有意义。
- **Thor 侧纯标准库**：Thor 的模型运行时是冻结的（`deploy/thor-runtime.txt`），没有 `oss2`，
  也不该为了一次搬模型往那个 venv 里装包，所以下载器自己签 OSS V1 请求。
- **release 目录不可覆盖**：`releases/<name>` 一旦落下就是某个模型的身份；要换就是新名字，
  想复用已落盘的那份就用 `--verify-only`。
- **服务不交给 systemd**：模型是前台进程，日志直接在你眼前，Ctrl+C 就是停；不出开机自启，
  也就没有“重启后悄悄起了旧模型”这类事。
- **回执在主机上**：`experiments/` 是可以整目录删的运行证据，仓库里不留部署记录。
