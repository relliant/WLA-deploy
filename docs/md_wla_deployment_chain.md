# md_wla 部署链路

这份文档回答一个问题：**一段代码或一个资产，从本仓库到机器人上跑起来，中间经过哪些环节，
每一环由谁负责、怎么验证、坏了怎么退。**

它不是启动手册。现场逐步操作看
[README 快速开始](../README.md#快速开始) 与
[正式控制器操作说明](md_wla_native_v4_controller.md)。

**2026-10-26 正式部署记录**已移至 [本地归档索引](archive_index.md) 所列仓库外本地归档。
发布仍叫 `md_wla-g1-controller-native-v4`，二进制仍在 `assets/native-controller/`；
新增身体目标只读遥测，不另建日常入口。**2026-10-30 起模型推理服务改为前台命令行进程**，
不再由 systemd 管理：`md_wla-thor.service` 与旧 `md-wla-brainco-approved-r2.service`
均已停止并禁用（单元文件保留），进程由操作者在专用终端前台起、Ctrl+C 停。
本次通过构建、无设备引擎/argv 和录制输入推理检查，不代表新二进制已物理验收。

---

## 1. 一句话概括

链路是**五个互不叠加的层**，每层有独立的投递手段和独立的验证方式：

```
本仓库（唯一源）
   │
   ├─ L1 代码   sync_deployment.py  ──►  <host>/tools/*.py
   ├─ L2 资产   归档 + 专用脚本/rsync  ──►  <host>/assets/…
   ├─ L3 环境   uv + deploy/*-runtime.txt ─►  <host>/.venv-* / runtime/*
   ├─ L4 模型   bundle + backbone      ──►  <thor>/releases/…
   └─ L5 执行   入口脚本 + 系统安全门    ──►  进程
```

**这五层不能混用投递手段。** 最常见的误操作是以为 `sync_deployment.py` 会把二进制、
ONNX、venv 或 viewer 静态页一起送过去——它按设计只投扁平 `.py`。

---

## 2. 主机与数据面

| 角色 | 部署根 | 说明 |
| --- | --- | --- |
| 工作站 | `/home/sia_luo/Project/md_wla_brainco` | 唯一源；只在此编辑 |
| Thor | `/home/nvidia/lsy/md_wla_depoly/g1_brainco` | 模型服务 + 发送端 + 可选 viewer |
| G1 机器人 | `/home/unitree/lsy/md_wla_deploy` | 身体控制器 + 手部代理 + 相机 |

数据面（全部 TCP，地址来自 `deploy/site.json`，当前 `192.168.123.x` 有线）：

| 端口 | 方向 | 内容 |
| --- | --- | --- |
| 5555 | 机器人 → Thor | 相机帧 |
| 5556 | Thor → 机器人 | 身体 token（ZMQ，topic `wla_pose`，protocol v4） |
| 5557 | 机器人 → Thor | 身体观测 29 关节 + 心跳 |
| 5560 | Thor → 机器人 | 手部命令 `revo2.command.v3`（200 ms 租约） |
| 5561 | 机器人 → Thor | 手部实测反馈 |
| 18077 | Thor 本地回环 | 模型服务（仅 `127.0.0.1`） |

端口常量定义在 `scripts/md_wla_addresses.py`。**两端 `--thor-address` 必须相等**，
否则 5556/5560 连不上。

---

## 3. L1：代码层

```bash
python3 src/md_wla_deploy_kit/sync_deployment.py --host thor \
  --target-root /home/nvidia/lsy/md_wla_depoly/g1_brainco --check
python3 src/md_wla_deploy_kit/sync_deployment.py --host robot \
  --target-root /home/unitree/lsy/md_wla_deploy --jump mondo-thor --check
```

**它做什么**：把 `scripts/` 下**白名单里的扁平入口文件**（Thor 25 个、机器人 10 个，
加上 Thor 的手部映射 JSON）写入 `<root>/tools/`，逐文件比 SHA-256，成功后写
`tools/source-receipt.json`（含 git commit 与每文件哈希）。

**它不做什么**：不写 `tools/` 之外任何路径；不传二进制、模型、venv、静态页；
不删除目标文件；不安装、daemon-reload、enable、启动或重启服务。robot 清单虽包含
`md_wla_hand_source.py`、`md_wla_hand_health.py` 与两份惰性 unit 模板，模板也只作为 tools 资产落盘。
新 feedback `capabilities` 还要求同时更新 G1 runtime 和 Thor 环境的 `sonic_contract.py`；tools-only
同步不会完成协议迁移。

**拒绝策略**：目标内容与本地不同则 `refused`，除非显式 `--replace`。这是防误覆盖的
唯一一道门，**不要习惯性加 `--replace`**——先取回主机那版做 diff，确认本地是超集
（删除行数为 0）再覆盖。

新增随主机发布的模块时，唯一要改的地方是 `sync_deployment.py` 里的
`THOR_FILES` / `ROBOT_FILES`。漏加的表现是「本地跑得好、主机上 ImportError」。

---

## 4. L2：资产层

资产按体积和用途分成三条**互不相通**的投递路径。

### 4.1 控制器与运行时归档 → `deploy/g1/`

`deploy/g1/` 是整个 `md_wla_deploy` 的迁移存档，内容与仓库代码同源但**不入 git**
（`.gitignore` 排除 `components/`、`source/`、`evidence/`、`tools/`、`thor-tools/`、
`snapshots/`）。

| 路径 | 内容 |
| --- | --- |
| `assets/native-controller/` | 正式 ARM64 控制器 + 随包 `lib/` + 发布 manifest |
| `assets/sonic/` | encoder/decoder ONNX、TRT 缓存、观测配置 |
| `tools/`、`thor-tools/` | 两侧入口的精确副本，用于离线核对 |
| `components/` | 手部/相机 venv、CPython、原始 SONIC 源码与构建依赖 |
| `source/` | 与最终编译对应的生成源码覆盖包 |
| `evidence/` | 验收记录、构建回执 |
| `snapshots/` | 改造前可回退快照 |

投递方式：

- **新机器或迁移** → 使用 `src/md_wla_deploy_kit/unified_recovery.py` 生成、验证并恢复单独的统一恢复包；精确 CLI 以工具实现后的 `--help` 为准，不沿用旧参数
- **旧 `deploy/g1/restore.py`** → hand payload 属于旧架构，当前在任何写入前 fail closed；仅保留历史只读检查与基线材料
- **已有机器换控制器** → `install-native-v4.sh <构建目录>`（见 §6）

**正式发布名**：`md_wla-g1-controller-native-v4`，profile `native_v4`，机器人路径固定为
`assets/native-controller/g1_deploy_onnx_ref`。2026-10-21 身体链路现场验收对应历史二进制
`a47055f5…`、5,772,176 字节、RUNPATH `$ORIGIN/lib`；后续遥测构建仍沿用正式发布名，
不能把该历史哈希或验收范围当作新构建的证明。当前字节身份与投递完成状态应核对构建、同步回执及
`deploy/g1/assets/native-controller/manifest.json`。

### 4.2 Viewer 载荷 → `rsync` 手工投递

`scripts/viewer_static/` 与 `assets/viewer/`（约 16 MB，含 71 个 `.STL.gz`）
不在同步白名单内，必须手工投：

```bash
rsync -av scripts/viewer_static/ <thor>:<root>/tools/viewer_static/
rsync -av assets/viewer/         <thor>:<root>/assets/viewer/
```

`assets/viewer/` 由 `src/md_wla_deploy_kit/prepare_viewer_assets.py` 生成，同样被
gitignore；克隆仓库得不到它。

### 4.3 手部映射 → 跟代码一起走

`deploy/logs/diagnose/md_wla_brainco_hand_mapping.json` 是 Thor 侧的 `ASSETS` 条目，与代码同批投递，
落在 `tools/` 里，因为入口按 `Path(__file__).with_name(...)` 找它。

---

## 5. L3：运行时环境层

四个环境，**互不复用**，因为解释器版本与 CUDA 栈不同：

| 环境 | 位置 | 解释器 | 用途 | 冻结清单 |
| --- | --- | --- | --- | --- |
| Thor 模型 | `<thor>/.venv-md_wla-thor` | 3.12 | 加载 bundle、跑推理 | `deploy/thor-runtime.txt` |
| Thor 桥接 | `<thor>/.venv-md_wla-bridge` | 3.12（CPU） | 发送端、相机/观测订阅 | `deploy/bridge-runtime.txt` |
| 手部代理 | `<robot>/runtime/hand/venv` | 3.10.20（随包） | 双手串口与租约 | 归档 |
| 相机 | `<robot>/runtime/camera/venv` | 3.8 | RealSense 服务 | 归档 |
| 工作站参考 | `.venv-md_wla-reference` | 3.11 | 本地跑训练侧检查 | `deploy/environments/local-reference-runtime.txt` |

重建用 `uv`，命令写在每个清单文件的头部注释里。清单记录的是**已验证的精确版本**，
不要用 `pip install -U` 顺手升级：`md_wla` 轮子版本决定支持哪个 bundle 契约
（0.1.1 起一个轮子同时支持 BrainCo 与 Revo2）。

**模型服务必须用 `.venv-md_wla-thor`，发送端必须用 `.venv-md_wla-bridge`。**
`md_wla_thor_live.sh` 自己 `source` 桥接环境，操作者不需要激活。

---

## 6. L4：模型层与控制器构建

### 6.1 模型 bundle（Thor）

```
<thor>/releases/md_wla-revo2-job65887-step2200/
    bundle/      # bundle.json + 归一化描述符 + 契约声明
    backbone/    # 权重
```

`releases/` 被 gitignore，**从不由同步工具投递**。bundle 的身份由
`wla_model_selection.load_selection()` 读取，入口用它决定契约（BrainCo vs Revo2）、
观测宽度（43 vs 41）、请求/响应 schema。换模型必须 `stop` 再启动，没有热切换。

投递手段是 **OSS 中转**，一条命令从训练 checkpoint 走到「落盘 + 校验 + 启动命令」，详见
[切换 Thor 上的模型（使用方法）](model_relay_to_thor.md)：

```
NAS checkpoint --(h100 导出)--> OSS 内网上传 --(Thor 公网拉取)--> releases/<release>/
   --(load_selection 校验)--> 回执里的 service.start（人工前台起进程）--> status + recorded-smoke
```

上传段必须在 VPC 内（NAS 本地读、内网端点），下载段必须在 Thor（它连不上 `-internal`）。
每个文件按 `bundle.json` 的 sha256 校验，release 目录不可覆盖，空间不足直接拒绝。

### 6.2 控制器二进制（机器人）

控制器**只能在 G1 上编译**（GCC9 / CUDA 11.4 / TensorRT 8.5），工作站编不出来。
流程是分三段的工作站工具链：

```
prepare_native_v4.py         生成候选源码（从原始 vendor 树，不打补丁链）
        ↓
build_md_wla_native_remote.py  在机器人 /tmp 下编译
        ↓
stage_md_wla_native_remote.py  无设备检查（不构造控制器）
        ↓
install-native-v4.sh           原子替换 assets/native-controller/
```

`install-native-v4.sh` 的每一步都是硬门：RUNPATH 必须含 `$ORIGIN/lib`、`ldd` 不得
指向 `/tmp` 或 `sonic-build-deps`、不得有 `not found`、`--md-wla-build-info` 必须
报告 `native_v4`、`--local-policy-engine-check` 必须加载成功。全过才换，并把旧版本
重命名为 `assets/native-controller-rollback-<UTC 日期>`。

> `patchelf --set-rpath '$ORIGIN/lib'` 必须用**单引号**。用 `\$ORIGIN` 会写成字面量，
> 加载器静默回落到 `/usr/local/lib`，运行期才炸。

---

## 7. L5：执行层

两侧各一个入口，Thor 再有一个前台模型服务进程。三者都不启动对方，模型进程由人起停。

### 7.1 机器人：一个前台会话

```bash
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/md_wla_robot_session.py --enable-hands --thor-address <thor>
```

`md_wla_robot_session.py` 默认 `--hand-mode reuse`：查相机帧 → 用 `md_wla_hand_health.py`
确认常驻通用执行器具备新 feedback capabilities 且实测持续新鲜 → 启动本次 policy source child →
前台运行身体控制器。会话结束时停止 source 并清缓存，不关闭执行器 USB。
`agent` 才创建临时 executor child；`none` 是 deprecated 的 reuse 别名；`disabled` 是纯身体。
它不申请 sudo、不改 systemd、不改控制器二进制。

资产路径由 `md_wla_controller.configure()` 注入，指向
`assets/native-controller/g1_deploy_onnx_ref`。

### 7.2 Thor：模型服务（前台）与发送端（前台）

模型服务是**前台进程**，由操作者在专用终端起、`Ctrl+C` 停；不上 systemd，开机不自启。
`--bundle` 与需要的 `MD_WLA_ALLOW_*` 许可由 `relay_model_to_thor.py`
打印（回执里的 `service.start`）。新的 `g1.revo2.bundle.v2` 自带
`backbone/config.json`，不使用外部 model path：

```bash
python tools/launch_thor_model_service.py --root "$PWD" \
  --bundle releases/…/bundle --python <venv>
```

`--model-path` 只保留给 legacy v1，且必须由操作者显式提供。

只绑 `127.0.0.1:18077`，声明 `no_robot` / `actuation: false`。

发送端（前台，入口自激活环境）：

```bash
bash tools/md_wla_thor_live.sh '<任务指令>' 0 \
  --thor-address <thor> --robot-address <robot>
```

`md_wla_thor_live.sh` 把 bundle 和两个 `--permit-*` **写死在文件里**；两个 permit
是操作者的授权声明，不该由便利参数隐含。指令之后的参数原样转发给
`md_wla_thor_start.py`。

`run_entry.py` 只是把 `tools/` 加进导入路径后转交同名脚本，方便从部署根直接跑。

---

## 8. 启动顺序与门

先确认模型服务就绪，再按下列步骤操作；**过早的操作不会排队**：

| 步 | 位置 | 动作 | 门 |
| --- | --- | --- | --- |
| 1 | 机器人 | `md_wla_robot_session.py` | 需要 `--permit-controller-start`（session 入口已转发） |
| 2 | 机器人 | 按 `]` | 此时才 ramp 到默认站姿并进 CONTROL；按键前不是站立保持 |
| 3 | Thor | `md_wla_thor_live.sh` | 需要 `--permit-body-actuation`（脚本已含）；日志出现 `BODY_STREAM_PUBLISHING` |
| 4 | 机器人 | 按 `[README 快速开始](../README.md#快速开始) — 现场逐步操作
- [正式控制器：SONIC 原生 protocol v4](md_wla_native_v4_controller.md) — 权威控制语义
- [Revo2 手部命令链](md_wla_revo2_hand_control.md) — 手部契约与租约
- [模型投递与切换](model_relay_to_thor.md) — 换 bundle
- [只读 Web 监控页](md_wla_web_viewer.md) — viewer 与 CSV 回放
- [迁移归档说明](../deploy/g1/README.md) — `deploy/g1/` 逐项内容
## Canonical source and deployment layout

Runtime implementation is authoritative under `src/md_wla_robot`, `src/md_wla_thor/{wla,gr00t}`, and `src/md_wla_common`. Stable board-side command names are thin wrappers from `entrypoints/g1` and `entrypoints/thor`; viewer frontend files are in `web/viewer`. Host delivery is selected only by `deploy/manifests/g1.json` and `deploy/manifests/thor.json`; sync materializes wrappers plus `tools/lib/` packages without recursively copying all source. Service templates and environment specifications/install helpers are in `deploy/services` and `deploy/environments`; removed historical receipts are listed in `archive_index.md`. Deployed `tools/*.py` command names remain the compatibility ABI. Offline verification does not imply hardware acceptance.

Offline manifest operations do not contact a host:

```bash
python src/md_wla_deploy_kit/sync_deployment.py --host robot --list
python src/md_wla_deploy_kit/sync_deployment.py --host thor --list
python src/md_wla_deploy_kit/sync_deployment.py --host robot --export /new/g1-code-package
python src/md_wla_deploy_kit/sync_deployment.py --host thor --export /new/thor-code-package
```

`--export` refuses an existing output and delegates build plus strict verification to `portable_deployment`; it contains only the manifest-selected code delivery candidate, not credentials, site configuration, models, runtime environments, or a complete recovery package. `--check` remains the read-only target comparison and requires an explicit absolute `--target-root` plus host transport options. Sync preflights the whole selected generation and writes nothing if any divergence, symlink ancestor, or stale temporary is refused.
