# Revo2 控制与 Virdyn 手套集成

本仓是 SONIC + Revo2 真机链路中的手部控制仓，负责：

- Revo2 SDK 封装、身份读取、位置命令、反馈和 stop；
- Virdyn mHand Pro 双手套读取、七姿态标定和 6D 映射；
- 单手/双手 SONIC command、feedback、ACK 与触觉 WAL 协议；
- physical profile、commissioning 和 evidence-bound approval。

SONIC 身体控制、Pico、supervisor、正式采集和 OSS 发布位于相邻
[`sonic`](../sonic) 仓。

## 当前硬件状态

截至 2026-07-29，已确认的只有左 Revo2（下表）；右 Revo2 刚到货，
接入前必须先做只读身份探针拿到 SN、firmware、`hardware_type`、slave id 和
稳定串口路径，不得沿用下表或文档中的任何右手数值。

| 项目 | 已确认值 |
|---|---|
| side | `left` |
| slave | `126` |
| SN | `BCXTL1357J2500013` |
| firmware | `1.0.16.U` |
| hardware type | `Revo2Touch` |
| baudrate | `460800` |
| adapter | CH341 `1a86:7523` |
| stable path | `/dev/serial/by-path/platform-3610000.xhci-usb-0:2.3.4:1.0-port0` |

真实运动证据：

- `b3b596b`: `index 9 -> 109 -> 10`，真实 Applied ACK、双向回读和 stop
  通过，`passed=true`，身体未启动；
- `814c2a8`: `index 11 -> 109` 后 stop 并保持，最终六路速度为零，用户现场
  确认可见；
- 单向 hold 是开发诊断，不是 commissioning approval 证据；
- 右侧的零填充是 `actuated_sides` 的结果，不是这台设备的属性：只要右手未列入
  `actuated_sides`，右侧 6D 就是零并带 inactive mask 和 `valid=0`；一旦启用，
  右侧列承载真实数据。不为未启用的一侧创建虚假 worker。
- 接入右手前先读 [双手接入与拇指表重标定](../sonic/docs/运维/拇指表重标定.md)
  第 1 步和第 5 步：pose 表两侧必须一起重新生成（bundle schema 精确要求
  `left`+`right`，只改一侧会连左手一起失效），approval 也需要每侧各一份
  commissioning summary。

完整证据保存在 G1：

```text
/home/unitree/revo2-evidence/commission-left-20260722T132720Z
/home/unitree/revo2-evidence/hold-left-20260722T133746Z
```

## 运行拓扑

```text
Host
  写代码、静态测试、Git 管理
      |
      +-- fast dev bundle --> G1 /home/unitree/revo2-dev

Orin
  SONIC body + Pico + Virdyn + supervisor + exporter
      |
      +-- SSH owner --> G1 physical agent --> RS-485 --> left Revo2
```

真手 SDK 和串口只在 G1 运行。Host 可以运行无硬件单元测试；Orin 的脏工作区不是
部署来源，不要直接覆盖。

## 开发流程

### 快速真机迭代

用于短小、单人、主仓干净的硬件修复：

1. 直接修改当前主仓；
2. 只做语法或一个聚焦测试；
3. 生成 Git bundle，同步到固定 G1 checkout `/home/unitree/revo2-dev`；
4. 真机验证；
5. 验证通过后提交、推送并补文档。

不要为每次小改动创建 worktree、release、venv 或新 G1 checkout。

### 何时使用 worktree

只在以下情况使用：

- 同一仓同时存在其他人或 agent 的修改；
- 任务较长，需要独立分支或会切换版本；
- 主工作区不干净，无法明确文件所有权。

任务合并后删除已确认 clean 且已合并的临时 worktree/分支。

### 正式部署

正式摇操、采集或 approval 不使用 mutable dev checkout。必须使用：

- clean、已推送的完整 Git SHA；
- 与 commissioning summary 相同的 Revo2 commit；
- 固定 wheel、环境和 owner-only config；
- 不可覆盖的 evidence、run directory 和数据目录。

## 关键入口

| 目标 | 入口 |
|---|---|
| 单左身份、往返 commissioning、approval | [`docs/revo2_single_hand_commissioning_runbook.md`](docs/revo2_single_hand_commissioning_runbook.md) |
| Revo2 SDK 封装 | [`src/revo2_control/hand.py`](src/revo2_control/hand.py) |
| physical agent | [`src/revo2_control/sonic_physical_agent.py`](src/revo2_control/sonic_physical_agent.py) |
| motion profile/guard | [`src/revo2_control/physical_motion_guard.py`](src/revo2_control/physical_motion_guard.py) |
| commissioning core | [`src/revo2_control/single_hand_commissioning.py`](src/revo2_control/single_hand_commissioning.py) |
| Virdyn/映射 | [`src/revo2_control/virdyn.py`](src/revo2_control/virdyn.py) |
| 手套遥操作参考 | [`docs/TELEOP.md`](docs/TELEOP.md) |
| release wheel | [`docs/RELEASE_WHEEL.md`](docs/RELEASE_WHEEL.md) |

## 通道与数据

Revo2 规范通道顺序：

```text
[thumb_flex, thumb_opposition, index, middle, ring, pinky]
```

归一化 raw scale：

```text
[1000, 1000, 1000, 1000, 1000, 1000]
```

不要与旧文档中的厂商展示顺序或 Dex3 7D 手协议混用。

## 本地验证

常规无硬件测试：

```bash
python -m pytest -q
```

真机快速迭代只运行与改动相关的测试；最终合并或正式发布再扩大验证范围。硬件行为
必须以 G1 evidence 和现场观察为准，不能只凭 mock 测试宣称完成。

## 安全与数据边界

- 任何运动都需要当次、绑定 run ID 的明确确认；
- 身份、profile、范围、电流、反馈或 owner 不一致时停止；
- revoke、异常和退出必须调用真实 stop；
- raw evidence、WAL、commissioning summary 和采集数据不可覆盖；
- hold 诊断结果不能生成 physical approval；
- 正式数据只来自 validated run，上传后仍保留本地原始数据。
