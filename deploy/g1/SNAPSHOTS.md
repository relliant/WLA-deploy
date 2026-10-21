# 回退快照索引

本目录下的 `snapshots/` 保存改造前可回退的完整载荷。快照体积大（数百 MB），按本机载荷处理，
不入版本库；每个快照自带 `README.md`（回退步骤与能力边界）和 `CONTENTS.txt`（逐文件
mode/size/mtime，不含摘要）。

## 可用快照

### pre-native-v4-20261021

- 创建：2026-10-21T08:21:48Z
- 用途：把身体控制器从自造 `--input-type sonic_thor` 改为原生 SONIC `zmq` + protocol v4 之前的回退点
- 控制器二进制：`bf6dc4ee…946ea`，5,936,000 字节，aarch64
- 协议：`wla_pose` + `md_wla.lease.v1` 头（1280B）+ 264B 载荷
- 支持命令：机器人 `python3 -B tools/md_wla_robot_session.py --enable-hands`；Thor `bash tools/md_wla_thor_live.sh '<instruction>'`
- 回退要点：`assets/native-controller/` 与 `tools/` 必须成对替换；Thor 侧还需还原 `thor-tools/`
- 机器人侧对应目录：`assets/native-controller-rollback-20261021/`（同一 `bf6dc4ee…` 二进制）

```bash
# 查看
sed -n '1,60p' deploy/g1/snapshots/pre-native-v4-20261021/README.md
```
