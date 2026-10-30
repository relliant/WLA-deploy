# 切换 Thor 上的模型（使用方法）

给一个训练 checkpoint 路径，一条命令走完：**h100 导出 → OSS 中转 → Thor 拉取校验 → 换单元 →
重启模型服务 → status + recorded-smoke**。入口在工作站，它自己不搬模型字节，只编排三台机器上的程序。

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
- checkpoint 自己声明 `source_dirty` 时必须补
  `--allow-dirty-training-source <64位资产身份>`；不给时工具会在导出前停住并把这个身份打印出来。

跑完在终端打印一份 JSON 摘要；权威回执在 Thor
`experiments/relay-<UTC时间戳>/deployment.json`，旧单元备份在同目录 `md_wla-thor.service.prev`。

## 2. 日常切换流程

| 步 | 做什么 | 怎么确认 |
| --- | --- | --- |
| 1 | 确认 checkpoint 已训练完 | h100 上 `test -f <checkpoint>/_SUCCESS`；缺这个标记工具直接拒绝 |
| 2 | 跑上面那条命令 | 全程 40–75 分钟，拉取段占大头；每段都有进度行 |
| 3 | 看回执 | `deployment.json` 里 `status.model_loaded`、`status.interface_ready`、`recorded_smoke.passed` 全为 true |
| 4 | 现场起链路 | 机器人 `]` 站好 → Thor 起发送器（`MD_WLA_BUNDLE` 指同一个 release）→ 机器人 `[` 交权 |

第 4 步与换模型无关的门不变，见 [双机检查与分阶段启动](md_wla_thor_robot_startup.md)；发送器默认
`releases/md_wla-revo2-job76639-step540/bundle`，换模型时用 `MD_WLA_BUNDLE` 覆盖，不必改脚本。

## 3. 常用场景

| 场景 | 命令 |
| --- | --- |
| 正常切一个新模型 | 上面那条（默认会激活） |
| 只落盘校验、不动服务 | 加 `--stage-only`；跑完自己决定何时激活 |
| 拉取成功但激活失败过 | 加 `--activate-only`：对已有 release 重做「校验 + 切服务」，不重跑 22G |
| 拉取成功但缺文件 / 校验不过 | 加 `--repair-release`：先补齐 OSS（上传器幂等），再逐个文件核对，只补缺失或损坏的那些 |
| 中途断了 | **原命令重跑**：源码同步幂等、已导出的 bundle 跳过、已传对象跳过、下载从 `.relay-partial/<release>/` 续传 |
| 切回旧模型 | `--rollback --bundle releases/<旧 release>/bundle --model-path releases/<backbone 目录>` |
| 本地导出代码有未提交改动 | 默认拒绝；确要用就加 `--allow-dirty-exporter`（bundle 会记 `adapter_dirty=true`，Thor 随后会拒绝，只适合先看导出结果） |
| 想换 backbone | `--model-path <Thor 上的绝对路径>`；默认沿用 `releases/md_wla-revo2-job65887-step2200/backbone` |
| 想先看它要做什么 | `--dry-run`，不连任何主机 |

## 4. 参数速查

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--checkpoint` | 必填 | h100 上的 checkpoint 绝对路径 |
| `--release-name` | 按路径派生 | Thor `releases/` 下的目录名，不可复用 |
| `--thor-root` | 必填 | Thor 部署根（含 `releases/`、`tools/`） |
| `--allow-dirty-training-source` | 无 | checkpoint 声明脏源码时的资产身份（SHA-256） |
| `--stage-only` / `--activate-only` / `--repair-release` | 关 | 见上一节 |
| `--allow-missing-episodes` | 无 | 旧式 normalization 缺 episode 列表时的 statistics hash |
| `--no-smoke` | 关 | 跳过激活后的 recorded-smoke |
| `--replace-unit` | 关 | Thor 上单元与模板存在模型路径之外的差异时，强制覆盖 |
| `--model-path` | 共享 backbone | 传给服务启动器的 backbone 目录 |
| `--keep-work` | 关 | 保留 h100 上的导出中间产物（默认成功后删除） |
| `--bucket` / `--prefix` / `--oss-auth-file` | `md-ai-kit-train-sh` / `models/thor_relay` / h100 上的 auth.json | OSS 位置与凭证 |
| `--endpoint-internal` / `--endpoint-public` | 上海内网 / 上海公网 | 上传走内网，Thor 只能走公网 |
| `--transfer-timeout` | 7200s | 导出/上传/下载单段超时 |
| `--activate-timeout` | 300s | 重启后等待 `status` 就绪的时间 |
| `--thor-host` / `--h100-host` | `mondo-thor` / `mondo-aliyun-h100` | ssh 别名；换机时显式传 |
| `--local-training-repo` / `--training-source` | 工作站 `~/Project/mondo_wla` / h100 上 `/data/nas_ray/home/sia.luo/mondo_wla` | 源码同步的两端 |
| `--export-python` / `--work-root` | h100 上的 isaacray python / `/root/md_wla_relay` | 导出解释器与 h100 scratch 目录 |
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
  rel -->|systemd 换 --bundle 并重启| svc[md_wla-thor.service]
  svc -->|status + recorded-smoke| receipt[experiments/relay-&lt;stamp&gt;/deployment.json]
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
工具每 30 秒打一行 staging 体积。

两个「脏」是分开的：

| 脏的对象 | 开关 | 效果 |
| --- | --- | --- |
| 导出代码本身（本仓库 `src/`、`configs/` 有未提交改动） | `--allow-dirty-exporter` | 追加 `--adapter-dirty`；本工具随后停住，因为 Thor 端的 `wla_model_selection` 拒绝 `adapter_dirty=true` |
| 训练 checkpoint（`revisions.source_dirty=true`） | `--allow-dirty-training-source <身份>` | 透传给包装脚本，并在激活时写进服务单元与 Thor 侧查询命令 |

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

### 5.5 激活

1. 用 Thor 的 `.venv-md_wla-thor` 跑 `tools/wla_model_selection.py::load_selection` 核对 schema 与 `bundle_id`；
2. 从仓库 `deploy/md_wla-thor.service` 渲染单元：只改写 `--bundle`、`--model-path`，以及
   `MD_WLA_ALLOW_MISSING_REVO2_EPISODES` / `MD_WLA_ALLOW_DIRTY_REVO2_SOURCE` 这两条许可
   （模型不需要时删掉，避免把上一个模型的许可带过去）；
3. 备份旧单元 → 原子写入 → `systemctl --user daemon-reload && restart`；
4. 轮询 `tools/md_wla_thor_ops.py status` 到 `model_loaded && interface_ready`；
5. 默认跑 `recorded-smoke --request assets/inputs/recorded-request.json`；
6. 写回执，含新旧路径、bundle_id、checkpoint、OSS 位置、status/smoke 摘要与回滚命令。

Thor 上已安装单元若与模板在模型路径之外还有差异（现场手改过），默认**拒绝**而不是覆盖；
确认后加 `--replace-unit`。

## 6. 怎么判断这次切换成功

终端最后一份 JSON 里看三项：`activated`、`selection.bundle_id`、`receipt.status`。权威判断看回执：

- `status.model_loaded=true`、`status.interface_ready=true`：服务真的加载了新 bundle；
- `recorded_smoke.passed=true`：录制输入能得到响应（只推理，不发机器人动作）；
- `receipt.rollback`：给出回滚所需的两条路径。

**这些都不等于实机任务验收。** 物理动作仍按现场流程确认。

## 7. 常见故障

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 导出阶段长时间无输出 | 正常：读 24.7G 进内存后一次性写 22G | 工具每 30s 打一行 staging 体积；也可在 h100 看 `ps`/`du -sh` |
| `403 SecondLevelDomainForbidden` | 该桶要求三级域名寻址 | 工具已自动用 `<bucket>.<endpoint>`；若自己写脚本，别用 path-style |
| `insufficient free space` | Thor 剩余空间 < bundle×1.02+0.5G | 删无用 release（工具不会自己删） |
| `release already exists` | release 目录不可覆盖 | 换 `--release-name`，或用 `--activate-only` 复用已有 release |
| `Missing/escaping bundle asset: bundle.json` | 早期版本上传器漏传了 `bundle.json` 本身（它不被自己的清单列出） | 用 `--repair-release`：会补传并只下载这一个文件 |
| `installed unit differs ... beyond the model selection` | 现场手改过单元 | 先 diff，再决定 `--replace-unit` |
| 激活后 status 一直不 ready | 服务加载失败（多为许可或权重问题） | 看 Thor `experiments/service/<run>/`；`journalctl --user -u md_wla-thor.service` |
| `source trees differ ... after the transfer` | h100 上那份训练仓库没同步成功 | 重跑；仍失败则手动确认 `/data/nas_ray/home/sia.luo/mondo_wla` 可写 |
| `ssh: connect ... Network is unreachable` | 飞连/tailscale 抖动 | 工具对 ssh 有 5 次退避重试（5/10/20/40s）；整段失败时重跑即可续 |

## 8. 硬前提与成本

1. **Thor 剩余空间 ≥ bundle 大小 × 1.02 + 0.5 GB**（22G bundle 约需 23G）。
2. **h100 上凭证文件可读且对该 bucket 有读写权限**（默认
   `/data/nas_ray/home/sia.luo/.oss-genrobot/auth.json`）。
3. 成本：公网下行 22G 约十几元/次；重复跑靠 manifest 跳过已传/已下，不重复计费。

## 9. 明确不做

- 不做热换权重：仍是「停服务 → 换 bundle → 起服务 → status → smoke」。
- 不写 `scripts/`、不改 `sync_deployment.py`：模型是 L4 资产，与代码走不同通道。
- 不给 `md_wla_thor_ops.py` 加 systemd 能力。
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
  想复用已落盘的那份就用 `--activate-only`。
- **回执在主机上**：`experiments/` 是可以整目录删的运行证据，仓库里不留部署记录。
