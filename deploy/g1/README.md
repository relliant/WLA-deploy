# G1 正式部署存档

本目录是工作站上的迁移存档，不是运行日志目录。完整启动操作见 [OPERATION.md](OPERATION.md)。
正式控制器和模型采用稳定目录名；构建身份由 SHA-256 清单记录。
大体积载荷保存在本机并被 Git 忽略；迁移请复制整个目录，仅克隆代码仓库不会得到这些载荷。

| 路径 | 内容 |
| --- | --- |
| `assets/native-controller/` | 正式 ARM64 控制器、相对 RPATH 的 DDS/ONNX Runtime 库及运行资产 manifest |
| `assets/sonic/` | encoder/decoder ONNX、TRT 缓存、观测配置、参考动作 |
| `tools/` | G1 启动、手部、相机、迁移恢复工具的精确副本 |
| `thor-tools/` | 对应版本的 Thor 入口和发送端代码，供双端同步 |
| `thor-deploy/site.json` | Thor 对应的数据面地址配置，部署到 Thor 根目录的 `deploy/site.json` |
| `deploy/site.json` | 当前机器人 IP、网卡、双手串口拓扑/序列号和相机身份；迁移时编辑 |
| `components/robot-runtime.tar.gz` | 手部 venv、CPython 3.10.20、相机 venv，以及原始 SONIC 源码/构建依赖/模型快照 |
| `components/revo2-source.bundle` | 手部代理完整 HEAD Git bundle，无本机 Git 配置、凭据及 hooks |
| `source/controller-overlay.tar.gz` | 与最终编译对应的生成源码及头文件 |
| `source/frozen-standing/` | 原 r17d 二进制、源码覆盖包、物理站立验收及冻结证据 |
| `evidence/` | 编译、部署和验证回执，以及 Thor 模型身份 |
| `archive-manifest.json` | 本目录逐文件大小、SHA-256；不包含清单自身 |

本包不含 SSH 私钥、完整运行目录、触觉 WAL 或 Thor 大模型权重；`evidence/` 保留必要的故障片段和测试记录。Thor 模型身份与权重来源见
`evidence/thor-status.json`。当前 model bundle 为 Revo2 job65887 step2200，训练身份保留在清单中。

## 核对及恢复

在工作站或目标机先检查完整性：

```bash
python3 -B verify.py
```

将本目录整体复制到目标 G1 的任意存档目录，再在该目录执行：

```bash
python3 -B restore.py --destination /home/unitree/lsy/md_wla_deploy \
  --site /path/to/target-site.json --check-engines
```

目标目录必须不存在。恢复会复制正式资产、克隆手部精确源码、从归档重建手部/相机 venv，
修复解释器及脚本路径。它不安装或启动 systemd 服务，不运行身体控制器或手部代理。
`--check-engines` 只加载/重建 TensorRT 缓存并更新目标 manifest 的缓存哈希，不改 ONNX 或本存档。
未提供 `--site` 时复制当前机器人设置；启动前必须核对目标机器的硬件身份。
当前包的地址是 Thor `192.168.123.222`、G1 `192.168.123.164`，使用直连网线。
`restore.py` 只恢复 G1；同步 Thor 时，将 `thor-tools/` 的内容放入 Thor 的 `tools/`，
将 `thor-deploy/site.json` 放入 Thor 的 `deploy/site.json`，并按目标机器人修改两端地址。

要求目标匹配 **ARM64、Ubuntu 20.04 / JetPack 5 系列、CUDA 11.4、TensorRT 8.5.2.2** 及系统共享库。
相机环境要求与归档一致的 CPython 3.8 补丁版本，恢复工具会检查，默认 `/usr/bin/python3`。
手部使用包内 CPython 3.10.20。不把 venv 或 TRT 文件视作跨系统/跨架构通用资产。

恢复后相机可在独立终端手动启动（将序列号换为目标 `deploy/site.json` 的值）：

```bash
cd /home/unitree/lsy/md_wla_deploy
runtime/camera/venv/bin/python -I -B tools/realsense_ego_server.py \
  --device-id <目标相机序列号> --port 5555 --width 640 --height 480 --fps 30 --quality 80
```

若目标已有相机服务，先确认同一设备和 5555 只有一个属主；当前机器人无需重启已有相机服务。
随后运行 `python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run`，通过后按 OPERATION.md 操作。

## 重建与回退

原始 SONIC 树和构建依赖位于 `components/robot-runtime.tar.gz` 的
`home/unitree/lsy/md_wla_deploy/{sonic-controller,sonic-build-deps}`。
将 `source/controller-overlay.tar.gz` 覆盖到 SONIC 树的 `src/g1/g1_deploy_onnx_ref/`，
按 `evidence/robot-build-receipt.json` 重定位 CMake 配置后编译。
运行 ELF 使用 `$ORIGIN/lib` 查找随包库，代码段与构建产物相同，仅调整库查找路径。

r17d 冻结包保留原字节与原历史名称；它不是本次持续运行/Thor/双手控制器。
正式控制器只按 `]`、不按 `[` 时即为本地 SONIC 静止参考控制，可用于分开验收本地站立。
本次归档证明完整性和软件验证，不代替不同机器人上的物理验收。
