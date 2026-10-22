# G1 正式部署存档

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
| `tools/` | 机器人侧入口的精确副本（与仓库 `scripts/` 同源） |
| `thor-tools/` | Thor 侧入口与发送端的精确副本（与仓库 `scripts/` 同源） |
| `deploy/site.json` | 机器人 IP、DDS 网卡、双手串口拓扑/序列号和相机身份；迁移时编辑 |
| `thor-deploy/site.json` | Thor 地址 |
| `components/robot-runtime.tar.gz` | 手部 venv、CPython 3.10.20、相机 venv，以及原始 SONIC 源码/构建依赖/模型快照 |
| `components/revo2-source.bundle` | 手部代理源码 bundle（restore 会校验其 HEAD 与钉住值一致） |
| `source/controller-overlay.tar.gz` | 与最终编译对应的生成源码及头文件 |
| `source/frozen-standing/` | 原 r17d 二进制、源码覆盖包、物理站立验收及冻结证据 |
| `evidence/` | `native-v4/`（验收记录、构建回执、迭代史）与 `thor-status.json`（Thor 模型身份） |
| `snapshots/` | 改造前的可回退快照；索引见 [SNAPSHOTS.md](SNAPSHOTS.md) |
| `restore.py` | 结构检查 + 恢复到新目录；不比对摘要 |
| `install-native-v4.sh` | 在机器人上安装新构建：校验 RUNPATH/库/build-info/引擎后原子替换，并保留可回滚备份 |

**当前发布版本：`md_wla-g1-controller-native-v4`（release `native-v4`）**，
二进制 `a47055f5…`、5,772,176 字节，已在机器人上编译并经操作者现场确认身体 token 交权可用。
发布清单见 `assets/native-controller/manifest.json`，验收记录见
`evidence/native-v4/ACCEPTANCE.md`。

归档已完整：`assets/native-controller/g1_deploy_onnx_ref`（5,772,176 字节，`a47055f5…`）
与发布清单逐字节一致，`restore.py` 的结构检查通过。二进制是打过 `$ORIGIN/lib` 补丁的版本，
`NEEDED` 只含 soname，可随目录迁移。

**未验证**：双手动作、`o`/`O` 停止、长时间运行、跨机器人迁移。断流回退已验证。

本包不含 SSH 私钥、完整运行目录、触觉 WAL 或 Thor 大模型权重。`evidence/` 只保留当前发布
所需的验收记录与构建回执；r13–r18 迭代期的一次性回执与报文抓包已清理（快照里另有冻结副本）。

## 线路协议

- 身体 token：ZeroMQ 5556，topic `wla_pose`，1280 字节 protocol-v4 JSON 头 + 264 字节载荷。
  头部多余的 `wla` 键被原生解码器忽略，不参与任何授权。
- 手部命令：`revo2.command.v3`，5560，200 ms 租约。
- 身体心跳：`sonic.body_control_status.v1`，5557。

**没有远端 STOP、没有会话身份、没有反重放、没有跨机时钟。** 停止只有机器人本地 `o/O`
与硬件急停。

## 核对及恢复

在工作站或目标机先做结构检查（不比对摘要）：

```bash
python3 -B restore.py --destination /home/unitree/lsy/md_wla_deploy \
  --site /path/to/target-site.json --check-engines
```

目标目录必须不存在。恢复会复制正式资产、克隆手部源码、从归档重建手部/相机 venv，
修复解释器及脚本路径。它不安装或启动 systemd 服务，不运行身体控制器或手部代理。
`--check-engines` 只加载/重建 TensorRT 缓存，不改 ONNX 或本存档。

要求目标匹配 **ARM64、Ubuntu 20.04 / JetPack 5 系列、CUDA 11.4、TensorRT 8.5.2.2** 及系统共享库。
相机环境要求与归档一致的 CPython 3.8 补丁版本；手部使用包内 CPython 3.10.20。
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
将 `source/controller-overlay.tar.gz` 覆盖到 SONIC 树的 `src/g1/g1_deploy_onnx_ref/`，
按 `evidence/native-v4/robot-build-receipt.json` 重定位 CMake 配置后编译。
运行 ELF 使用 `$ORIGIN/lib` 查找随包库，代码段与构建产物相同，仅调整库查找路径。

新构建不要原地覆盖 `assets/native-controller/`：先落到独立目录，验证通过后再 rename。

r17d 冻结包保留原字节与原历史名称；它不是本次持续运行/Thor/双手控制器。
本次归档证明软件结构与无动作验证，不代替不同机器人上的物理验收。
