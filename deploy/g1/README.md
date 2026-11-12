# G1 正式部署存档

> **2026-11-03 手部迁移边界：本目录不是统一手部执行器的新恢复包。**
> 以下入口副本、源码 bundle 与恢复说明对应存档时的旧手部链路，
> 不与当前仓库 `scripts/` 自动同步。旧 controller ID、来源模式和身体联锁仍可能存在。
> 本次没有重写 bundle、恢复载荷或历史收据，也没有部署实机。
> 当前统一执行器入口及离线候选生成方式见
> [手部迁移说明](../../docs/md_wla_revo2_hand_control.md)。
> 不能只把新 launcher 复制进此包：它会拒绝旧 runtime；必须配套生成并验证新的
> runtime 恢复载荷、机器人/Thor 工具和两侧 `sonic_contract.py`，再发布新的恢复包。
> 下文的“正式/当前”均指此存档版本，不表示统一手部改造已进入该载荷。

本目录是工作站上的迁移存档，不是运行日志目录。启动操作见 [OPERATION.md](OPERATION.md)，
控制语义与能力边界见 [控制器说明](../../docs/md_wla_native_v4_controller.md)。

正式控制器与模型使用稳定目录名；**本链路不做运行期 SHA-256 或 Git 校验**。入口只检查
结构（文件存在、非符号链接、位于部署根内、二进制可执行）和编译期能力（build-info、
无设备 argv 校验）。这意味着本存档不再提供字节级防篡改证明：它的可信度取决于你对这份
目录本身的保管。

大体积载荷保存在本机并被 Git 忽略；迁移请复制整个目录，只克隆代码仓库不会得到这些载荷。

| 路径 | 内容 |
| --- | --- |
| `assets/native-controller/` | 正式 ARM64 控制器、相对 RPATH 的 DDS/ONNX Runtime 库及运行资产 manifest |
| `assets/sonic/` | encoder/decoder ONNX、TRT 缓存、观测配置、参考动作 |
| `tools/` | **已于源码重整时移出本目录**；历史副本仅在独立备份中，现行机器人入口由 `entrypoints/g1` 和 `deploy/manifests/g1.json` 生成 |
| `thor-tools/` | **已于源码重整时移出本目录**；历史副本仅在独立备份中，现行 Thor 入口由 `entrypoints/thor` 和 `deploy/manifests/thor.json` 生成 |
| `deploy/site.json` | 机器人 IP、DDS 网卡、双手串口拓扑/序列号和相机身份；迁移时编辑 |
| `thor-deploy/site.json` | Thor 地址 |
| `components/robot-runtime.tar.gz` | 手部 venv、CPython 3.10.20、相机 venv，以及原始 SONIC 源码/构建依赖/模型快照 |
| `components/revo2-source.bundle` | 手部代理源码 bundle（restore 会校验其 HEAD 与钉住值一致） |
| `source/controller-overlay.tar.gz` | 与最终编译对应的生成源码及头文件 |
| `source/frozen-standing/` | 原 r17d 二进制、源码覆盖包、物理站立验收及冻结证据 |
| `evidence/` | **已清理**；历史验收、构建回执与 Thor 状态已移至 `../../docs/archive_index.md` 所列仓库外本地归档 |
| `snapshots/` | 改造前的可回退快照；索引见 [SNAPSHOTS.md](SNAPSHOTS.md) |
| `restore.py` | 旧载荷的只读历史检查入口；当前恢复会在任何写入前 fail closed |
| `install-native-v4.sh` | **已迁移**到 `deploy/environments/install-native-v4.sh`；本历史目录不再提供该路径 |

**本目录是历史归档，不是当前安装。** 归档内的 `assets/native-controller/` 是 2026-10-26 的
`b5ce53a4…`（5,777,120 字节），与 `manifest.json` 一致；机器人上当前运行的是 2026-11-12
构建的 `73fa071c…`（5,782,256 字节），说明见
[正式控制器文档](../../docs/md_wla_native_v4_controller.md)。
`a47055f5…`（5,772,176 字节）是 2026-10-21 经现场确认身体 token 交权的版本。
历史验收记录已移至 `../../docs/archive_index.md` 所列仓库外本地归档。

归档内的 `assets/native-controller/g1_deploy_onnx_ref`（5,777,120 字节，`b5ce53a4…`）
与归档 `manifest.json` 逐字节一致，`restore.py` 的结构检查通过。二进制是打过 `$ORIGIN/lib`
补丁的版本，`NEEDED` 只含 soname，可随目录迁移。

**未验证**：双手动作、`o`/`O` 停止、长时间运行、跨机器人迁移。断流回退已验证。

本包不含 SSH 私钥、完整运行目录、触觉 WAL 或 Thor 大模型权重。原 `evidence/` 已清理并按
`../../docs/archive_index.md` 移至仓库外本地归档；r13–r18 迭代期的一次性回执与报文抓包此前已清理（快照里另有冻结副本）。

## 线路协议

- 身体 token：ZeroMQ 5556，topic `wla_pose`，1280 字节 protocol-v4 JSON 头 + 264 字节载荷。
  头部多余的 `wla` 键被原生解码器忽略，不参与任何授权。
- 手部命令：`revo2.command.v3`，5560，200 ms 租约。
- 身体心跳：`sonic.body_control_status.v1`，5557。

**没有远端 STOP、没有会话身份、没有反重放、没有跨机时钟。** 停止只有机器人本地 `o/O`
与硬件急停。

## 核对及恢复

`restore.py` 所引用的 hand bundle/runtime 是旧架构基线。当前入口在创建目录、解包、克隆或执行
任何载荷前 fail closed；不得再用它恢复可运行目录。旧 bundle、runtime 压缩包、tools 回执与历史
证据保留原字节，只用于重建基线和追溯，不能重新标记为统一执行器发布物。

统一恢复包必须由 `src/md_wla_deploy_kit/unified_recovery.py` 构建并校验：它从旧 bundle 重建固定
源码基线，再生成完整统一 runtime，配套当前 robot/Thor tools、两侧协议文件、明确选择的模型、
控制器、site 与依赖来源。恢复后的源码必须位于 launcher 预期的
`runtime/hand/revo2-sonic-integration`；只替换旧 venv 中一个 contract 文件会形成混合环境，禁止使用。

构建到一个不存在的新目录；`--assets`、`--site` 和 `--robot-runtime` 都是操作者明确选择的
本地输入，不能称为当前板端快照：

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

`build` 默认读取迁移后的 `deploy/components/revo2-source.bundle`；本目录原始 ignored bundle 仍按原字节保留但不再是默认消费者。目标为 `aarch64` / `cpython-310`；
需要覆盖时显式使用 `--baseline-bundle`、`--machine`、`--python-abi`。`restore` 可用
`--expected-machine` / `--expected-abi` 加严平台检查，且 destination 必须不存在。成功标记分别是
`UNIFIED_RECOVERY_BUILT`、`UNIFIED_RECOVERY_VERIFIED` 和恢复 JSON；拒绝统一打印
`UNIFIED_RECOVERY_REFUSED`。

新工具验证 manifest、哈希、执行器版本、robot/Thor contract 一致性及目标平台/ABI。manifest 只能证明
包内字节与清单一致，**不能证明来源真实性**；build、verify 和 restore 只应处理操作者已经通过可信本地
渠道取得并核对的包，不能把校验成功当作接纳不受信输入的依据。使用前还必须在包外认证 package/manifest
来源，并信任 build 时显式选择的本地输入。restore 为 ABI 检查与 venv provisioning 会执行包内
`runtime/python3.10` 以及操作者提供的 camera Python；verify 通过不表示这些可执行文件可信。restore
绝不调用手部 executor main、SDK 或设备入口；它也不安装或启动 systemd，
不做设备测试。Thor contract 只是带哈希的交付物，verify/restore 明确报告
`thor_environment=pending-environment-installation`；外部 Python、模型和 viewer 环境不在包内，不能宣称
已经恢复出完整 Thor 运行环境。ARM 目标上的实际 restore 尚未执行；当前结构恢复结论只来自合成离线测试。


> **2026-11-06 清理状态：** recovery v1/v2 的 578 个 tracked 归档文件已在解除当前消费者依赖并回归后从工作树移除；其中原本 ignored、不能由 Git 恢复的 `assets/` 与 generated `tests/` 唯一载荷仍原位保留，未删除，也不构成可验证恢复包。下述 v1/v2 哈希和测试结论只是删除前的历史记录。

2026-11-04 的首个工作站候选 `deploy/recovery/revo2-unified-20261104/` 已被后续验证修复取代；
该目录为保留的 **v1 历史产物，不得恢复或发布**。它约 570 MB，manifest 记录 605 个文件。
v1 的 `manifest.json` SHA-256 为
`c8136d44e06f41ccff7244aaf8a174291c8fde817f51958536b0d490ee958e32`；仅用于辨认并拒绝该旧产物。

验证修复后的 **v2 历史候选** 为 `deploy/recovery/revo2-unified-20261104-v2/`（约 570 MB，manifest
记录 605 个文件）；它不代表本次源码重整后的当前交付，也不得因下述历史验证记录重新标记为当前候选。该 payload **不是独立自包含的恢复归档**：`unified_recovery.py` 不在包内，必须使用
当前仓库的 `src/md_wla_deploy_kit/unified_recovery.py` 对 v2 payload 执行 verify/restore；不能把 payload
单独复制后视为带恢复工具的发布物。其 `manifest.json` SHA-256 为
`db60ac969fa7c3595254737a1d251d336191ebd3632b04dcf2bacaa29c083687`，配套协议 SHA-256 为
`48ba1d1f5a3389964689616e5e0e608fd45ccd8dfbe2af2c46904ed2d421c83d`。离线 `verify` 通过；以下 `build_sources() MATCH` 与测试数字均是 2026-11-04 当时的历史证据，源码重整后不得作为当前状态。历史记录为：
robot/Thor `build_sources()` 均为 `MATCH`，`tests/deploy_kit/` 结果为 187 passed、1 skipped，覆盖
合成成功恢复、合法 camera 外部解释器链接、staging 到最终路径重定位、晚发现悬空链接的清理/拒绝，
以及 ABI/平台/既有目标/篡改/来源检查。ABI 探测会创建临时 staging 并在失败时清理；保证的是失败时
不发布最终 destination，不能表述为完全没有临时写入。
构建时明确选择了本存档的 `assets/`、
`deploy/site.json` 与 `components/robot-runtime.tar.gz`；这些是本地归档输入，不是经认证的当前板端状态。
该结果未在 ARM 目标真实恢复，未安装、未启动、未连接硬件或网络、未做服务或物理验收；Thor 环境仍待安装。

目标仍须匹配 **ARM64、Ubuntu 20.04 / JetPack 5 系列、CUDA 11.4、TensorRT 8.5.2.2** 及系统共享库。
相机环境要求与归档一致的 CPython 3.8 补丁版本；手部依赖环境使用包内 CPython 3.10.20。
不把 venv 或 TRT 文件视作跨系统/跨架构通用资产。

恢复后相机可在独立终端手动启动（将序列号换为目标 `deploy/site.json` 的值）：

```bash
cd /home/unitree/lsy/md_wla_deploy
runtime/camera/venv/bin/python -I -B tools/realsense_ego_server.py \
  --device-id <目标相机序列号> --port 5555 --width 640 --height 480 --fps 30 --quality 80
```

随后运行 `python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run`，通过后按
OPERATION.md 操作。

## 重建与回退

原始 SONIC 树和构建依赖位于 `components/robot-runtime.tar.gz` 的
`home/unitree/lsy/md_wla_deploy/{sonic-controller,sonic-build-deps}`。
将 `source/controller-overlay.tar.gz` 覆盖到 SONIC 树的 `src/g1/g1_deploy_onnx_ref/`。
原 `evidence/native-v4/robot-build-receipt.json` 已移至仓库外本地归档；恢复并验证该回执后才能按其重定位 CMake 配置编译。
运行 ELF 使用 `$ORIGIN/lib` 查找随包库，代码段与构建产物相同，仅调整库查找路径。

新构建不要原地覆盖 `assets/native-controller/`：先落到独立目录，验证通过后再 rename。

r17d 冻结包保留原字节与原历史名称；它不是本次持续运行/Thor/双手控制器。
本次归档证明软件结构与无动作验证，不代替不同机器人上的物理验收。
