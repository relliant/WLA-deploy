# md_wla 部署链路

这份文档回答一个问题：**一段代码或一个资产，从本仓库到机器人上跑起来，中间经过哪些环节，
每一环由谁负责、怎么验证、坏了怎么退。**

它不是启动手册。现场逐步操作看
[双机检查与分阶段启动](md_wla_thor_robot_startup.md) 与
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
| 4 | 机器人 | 按 `[` | 交权：decoder 的 token 来源切到 Thor v4；状态行出现 `source=thor_token` |
| 5 | Thor/G1 source | 新手部计划行单发 | 只需要显式 `--permit-hand-actuation`；不需要 arm 或身体交权 |

完成第 2 步站稳后、尚未做第 4 步时，身体由**本地静止参考闭环**控制；按 `[` 之后才消费身体 token。
`[` 必须由操作者在机器人终端手动按，但它不再是手部发送前置。手部 200 ms 无新有效命令时
cancel + SDK stop；不保证物理保持，不发送零目标，不关闭串口。
没有新 token 时自动回到本地参考，**不停机、无总时长限制**。

`--token-max-age-ms`（默认 500）是「一个 token 还能用多久」，不是会话寿命。

本部署在机器人 `deploy/site.json` 里把它设为 **1000**：Thor 侧每 ~64 秒的时钟续期会重建观测源、
行流出现 0.5–1 s 空窗，500 ms 的阈值会让身体在每次续期都掉回本地参考（现场表现为"做着做着
软一下再继续"）。1000 ms 仍远小于接收端 1 s 的 `kRowHoldSlack` 与 3 s 的 `kTransport`。

---

### 7.3 通用手部离线恢复包

从冻结 bundle 重建固定源码基线，再生成完整统一 runtime 与 robot/Thor 配套文件。所有输入和输出
都必须是本地绝对路径，output 必须不存在；不连接 G1：

```bash
python3 src/md_wla_deploy_kit/unified_recovery.py build \
  --output /absolute/new/package-dir \
  --assets /absolute/local/assets-dir \
  --site /absolute/local/site.json \
  --robot-runtime /absolute/local/robot-runtime.tar.gz
python3 src/md_wla_deploy_kit/unified_recovery.py verify \
  --package /absolute/new/package-dir
python3 src/md_wla_deploy_kit/unified_recovery.py restore \
  --package /absolute/new/package-dir \
  --destination /absolute/new/root \
  --camera-python /absolute/python3.8
```

`build` 默认使用 `deploy/g1/components/revo2-source.bundle`、`aarch64`、`cpython-310`；可显式覆盖
`--baseline-bundle`、`--machine`、`--python-abi`。`restore` 可用 `--expected-machine` /
`--expected-abi` 加严校验。成功分别打印 `UNIFIED_RECOVERY_BUILT`、
`UNIFIED_RECOVERY_VERIFIED` 与恢复 JSON；任何拒绝打印 `UNIFIED_RECOVERY_REFUSED`。

恢复后的完整源码树位于 `runtime/hand/revo2-sonic-integration`，不带 `.git`；不能只把 launcher
或一个 `sonic_contract.py` 塞进旧 venv。manifest/回执记录实际工具字节及 dirty/untracked 来源，
选定的 assets/site/runtime 只是显式本地输入，不能称为当前板端快照。manifest 证明清单内完整性，
**不证明包的来源真实性**；build/verify/restore 只接受操作者已通过可信本地渠道取得并核对的包，
使用前还必须在包外认证 package/manifest 来源并信任显式本地输入。Thor contract 是带哈希交付物，
结果明确标为 `pending-environment-installation`；外部 Python、模型和 viewer 环境不在包内。restore
会为 ABI 检查与 venv provisioning 执行包内 `runtime/python3.10` 和操作者提供的 camera Python；
verify 通过不表示这些可执行文件可信。restore 绝不调用 executor main、SDK 或设备入口。该工具不安装/启动服务，不做设备或网络测试，因此不声称物理通过。
ARM 目标上的真实 restore 尚未执行，当前只用合成离线恢复测试覆盖目录结构与拒绝条件。

2026-11-04 的首个候选 `deploy/recovery/revo2-unified-20261104/` 已被后续验证修复取代；该目录是
保留的 **v1 历史产物，不得恢复或发布**（约 570 MB，605 个 manifest 文件记录）。
v1 的 `manifest.json` SHA-256 是
`c8136d44e06f41ccff7244aaf8a174291c8fde817f51958536b0d490ee958e32`，只用于识别并拒绝旧产物。

验证修复后的当前离线候选是 `deploy/recovery/revo2-unified-20261104-v2/`（约 570 MB，605 个
manifest 文件记录）。它不是独立自包含归档：`unified_recovery.py` 不在 payload 内，verify/restore 必须
组合使用**当前仓库侧** `src/md_wla_deploy_kit/unified_recovery.py` 与该 v2 payload；单独复制 payload
不能得到恢复工具。其 `manifest.json` SHA-256 是
`db60ac969fa7c3595254737a1d251d336191ebd3632b04dcf2bacaa29c083687`，协议 SHA-256 是
`48ba1d1f5a3389964689616e5e0e608fd45ccd8dfbe2af2c46904ed2d421c83d`。离线 verify 通过，当前
robot/Thor `build_sources()` 均为 `MATCH`。`tests/deploy_kit/` 结果为 187 passed、1 skipped，包含
合成成功恢复、合法 camera 外部解释器链接、staging 到最终路径重定位、晚发现悬空链接清理/拒绝，
以及 ABI/平台/既有目标/篡改/来源检查。ABI 探测使用临时 staging，失败会清理且不会发布最终
destination；这不等于执行过程完全没有临时写入。

v2 的 build 输入明确选自 `deploy/g1/assets/`、`deploy/g1/deploy/site.json` 和
`deploy/g1/components/robot-runtime.tar.gz`；它们是归档/本地输入，不是经认证的当前板端状态。
候选没有在 ARM 目标实际恢复，未安装、未启动、未连接硬件或网络、未做服务或物理验收；Thor 环境待安装。

## 9. 每层怎么验证

| 层 | 命令 | 证明什么 | 不证明什么 |
| --- | --- | --- | --- |
| L1 | `sync_deployment.py --check` | 主机代码与本仓库逐字节一致 | 运行中的进程已重载新代码 |
| L2 | `unified_recovery.py` 的离线 verify / restore 校验或 `install-native-v4.sh` 的内建检查 | manifest、哈希、协议/平台契约或控制器资产检查通过 | 物理动作正确、服务已安装或启动 |
| L3 | `uv pip freeze` 与清单比对 | 依赖版本符合冻结值 | 运行时无 CUDA 错误 |
| L4 | `md_wla_thor_ops.py status` | bundle 已加载、接口就绪 | 推理正确、任务有效 |
| L4 | `md_wla_thor_ops.py recorded-smoke` | 录制输入能得到响应 | 数值一致性、物理控制 |
| L5 | 机器人 `--dry-run` | 相机、手部代理 argv、控制器 argv 全部通过校验 | 真的能站 |
| L5 | `--local-policy-engine-check` | encoder/decoder 与 CUDA graph 可加载 | 真的能站 |

**没有一条命令能替代现场验收。** 当前验收范围只有「身体 token 交权与断流回退」，
历史验收记录已移至 `docs/archive_index.md` 所列仓库外本地归档；双手实际动作、`o`/`O` 停止、
长时间运行、跨机器人迁移都未验证。

---

## 10. 能力边界（刻意没有的东西）

| 缺失 | 后果 |
| --- | --- |
| 远端 STOP | Thor 终端的 `STOP` 只停发布，不动机器人；停机器人只有机器人本地 `o`/`O` 与硬件急停 |
| 会话身份 | 任何能连 5556 并按 v4 发包的进程都能驱动身体 |
| 反重放 | 不做序号/时间校验，重复包被当作新动作 |
| 跨机时钟 | 身体只用本地接收时间判断 token 新鲜度 |
| 运行期摘要校验 | 入口只查结构（存在、非符号链接、在根内、可执行）与编译期能力，不提供字节级防篡改证明 |

「保持不动」是闭环跟踪静止参考姿态，**不是冻结关节**；从大幅伸手姿态回退会主动动作。

---

## 11. 已知陷阱

1. **`md_wla_robot_start.py` 里的 `BINARY` 常量是过期的**
   （`assets/native-controller-20261019-r13/…`）。走 `md_wla_robot_session.py` 时会被
   `md_wla_controller.configure()` 覆盖成 `assets/native-controller/…`，所以正常路径无碍；
   **直接调 `md_wla_robot_start.py` 会找错二进制**。改路径时只改
   `md_wla_controller.controller_assets()`。

2. **同步工具只投扁平 `.py`。** 新增子目录（如 `viewer_static/`）不会跟着走，也不会报错，
   表现为主机上 404。

3. **`releases/`、`assets/`、`runtime-deps/` 都被 gitignore。** 克隆仓库只得到代码；
   迁移必须整目录复制或另打 tarball。README 里也写明了这一点。

4. **`pgrep -x g1_deploy_onnx_ref` 永远匹配不到**：Linux `comm` 截断到 15 字符
   （`g1_deploy_onnx_`）。用 `pgrep -f` 或 `ps -eo comm` 看。

5. **控制器必须与入口成对替换。** 二进制与 `tools/` 的参数名是配对的，只换一个会出现
   `unknown argument`。

6. **网络是 Tailscale subnet router**，`192.168.103.x` 抖动时会 `Network is unreachable`
   而 `ping` 仍通。大文件传输要重试或改用 LAN 直连。

---

## 12. 改动落在哪一层

| 你要改的东西 | 改哪里 | 投递方式 |
| --- | --- | --- |
| 发送端 / 入口逻辑 | `scripts/*.py` | `sync_deployment.py` |
| 新增随主机发布的模块 | 同上 + `sync_deployment.py` 白名单 | 同上 |
| 控制器行为（C++） | `src/md_wla_deploy_kit/prepare_native_v4.py` 等生成器 | 在机器人上重建 + `install-native-v4.sh` |
| viewer 页面 | `scripts/viewer_static/` | `rsync` |
| viewer 资产 / URDF 变了 | `prepare_viewer_assets.py` 重新生成 | `rsync` |
| 手部映射 | `deploy/logs/diagnose/md_wla_brainco_hand_mapping.json` | `sync_deployment.py`（Thor） |
| 端口 / 地址 | `scripts/md_wla_addresses.py`、`deploy/site.json` | `sync_deployment.py` |
| 依赖版本 | `deploy/*-runtime.txt` + 重建 venv | `uv` |

**回退**：控制器与 `tools/` 成对退；代码层 `git checkout` 后重新 `--check` 再同步。
快照索引见 `deploy/g1/SNAPSHOTS.md`。

---

## 13. 文件索引

| 文件 | 作用 |
| --- | --- |
| `src/md_wla_deploy_kit/sync_deployment.py` | L1 代码投递与核对 |
| `src/md_wla_deploy_kit/relay_model_to_thor.py` | L4 模型投递：checkpoint -> OSS -> Thor -> 校验 + 启动命令 |
| `src/md_wla_deploy_kit/relay_h100_uploader.py` | L4 上传段（VPC 内主机，oss2，内网端点） |
| `src/md_wla_deploy_kit/relay_thor_puller.py` | L4 下载段（Thor，纯标准库，公网端点） |
| `src/md_wla_deploy_kit/prepare_native_v4.py` | 生成 protocol-v4 控制器源码候选 |
| `src/md_wla_deploy_kit/build_md_wla_native_remote.py` | 在机器人上编译 |
| `src/md_wla_deploy_kit/stage_md_wla_native_remote.py` | 编译产物无设备检查 |
| `src/md_wla_deploy_kit/observe_md_wla_native_remote.py` | 单次 DISARMED 观察（不接管） |
| `src/md_wla_deploy_kit/prepare_viewer_assets.py` | URDF → viewer JSON + gzip STL |
| `src/md_wla_deploy_kit/prepare_viewer_replay.py` | 控制器 CSV 日志 → 回放时间线 |
| `deploy/g1/install-native-v4.sh` | 控制器原子安装与回滚备份 |
| `src/md_wla_deploy_kit/unified_recovery.py` | 统一执行器离线包的 build / verify / restore（精确 CLI 以实现为准） |
| `deploy/g1/restore.py` | 旧载荷历史入口；当前恢复在写入前 fail closed |
| `deploy/*-runtime.txt` | 四个环境的冻结清单 |
| `scripts/md_wla_robot_session.py` | 机器人侧唯一入口 |
| `scripts/md_wla_thor_live.sh` | Thor 侧唯一入口（许可证写在文件里） |
| `scripts/launch_thor_model_service.py` | 模型服务所有者（`-I -B`，锁 + 端口先绑） |
| `scripts/md_wla_thor_ops.py` | 模型 `status` / `stop` / `recorded-smoke` |
| `src/md_wla_deploy_kit/*.service.example` | systemd 模板（占位符由安装脚本替换） |

---

## 14. 相关文档

- [双机检查与分阶段启动](md_wla_thor_robot_startup.md) — 现场逐步操作
- [正式控制器：SONIC 原生 protocol v4](md_wla_native_v4_controller.md) — 权威控制语义
- [Revo2 手部命令链](md_wla_revo2_hand_control.md) — 手部契约与租约
- [模型切换说明](model_switching.md) — 换 bundle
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
