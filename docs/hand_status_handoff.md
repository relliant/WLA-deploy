# G1 双手状态与服务使用说明

> **历史协议交接，非当前操作手册。** 本文保留 2026-10/早期 11 月的 USB 身份、旧 systemd、
> `controller_id`、`--command-source`、body run-id/heartbeat 与 arm/hold 原文用于追溯。
> 当前操作见 [Revo2 手部命令链](md_wla_revo2_hand_control.md) 和
> [README 快速开始](../README.md#快速开始)：physical executor 固定
> `tcp://127.0.0.1:5560`，独立 `md_wla_hand_source.py` 每次只选 policy（Thor:5560）或 glove（AGX），
> session 默认 reuse 并以新 feedback capabilities + 新鲜测量做 health；显式 hand permit 后新行单发，
> 无 arm/body interlock，200 ms 超时 cancel + SDK stop。切源不关闭 USB。本文以下命令不得直接复用。

> **说明（2026-10-14）：** 本文引用的 `experiments/…` 证据快照已随本地工作区的一次性目录一并删除，相关链接已改为纯文本路径。需要复核时按正文记录的身份重新取得，不要把它们当作仍然存在的文件。

## 已确认的状态

2026 年 10 月 13 日 16:28（北京时间），机器人上的强脑 Revo2 双手服务已正常启动并保持运行。左右手连接关系已经由现场确认，使用下文的对应关系即可。

这次确认包括：

- 服务为 `active/running`，重启计数为 `0`。
- 左右手均完成初始化，服务报告 `hands_ready` 两端均为 `true`。
- 左右手触觉均为 `ready`，触觉数据文件已准备好。
- 双手电机参数配置完成，每只手六个通道的动作时长均为 `50 ms`。
- USB 路径已更新为左手 `2.3.1`、右手 `2.3.3`，原来的旧路径错误已解决。

这是已经确认的双手服务状态。后续日常使用按本文操作，不需要重新确认左右手对应关系或重新拟合手部坐标映射。

### 2026-10-16 更换 USB hub 后的复核

当天现场更换了承载两只手的 USB hub 并重启机器人。重启后 `by-path` 名字回到 `2.3.1` / `2.3.3`（与上表一致），但名字只跟 hub 端口走、不跟手走，所以左右对应是**用只读探测重新确认**的，不是照旧文档沿用：对每个 `by-path` 端口分别以 `slave_id` 126/127 读设备信息，结果是

- `platform-3610000.xhci-usb-0:2.3.1:1.0-port0`（`ttyUSB0`）+ slave 126 → `BCXTL1357J2500013`，`sku_type=MediumLeft`，`Revo2Touch`，固件 `1.0.16.U`；该端口上 127 超时。
- `platform-3610000.xhci-usb-0:2.3.3:1.0-port0`（`ttyUSB1`）+ slave 127 → `BCXTR1357J2500010`，`sku_type=MediumRight`，`Revo2Touch`，固件 `1.0.22.U`；该端口上 126 超时。

两只手都在自己那一侧读出设备信息，因此映射保持“左手 2.3.1 / 右手 2.3.3”，启动器里的 `--left-port`/`--right-port` 与 `--*-adapter-id-path` 也已同步到这两个值（2026-10-16 之前那段时间启动器钉的是 `2.3.4`/`2.3.2`，在本次重启后这两个路径已不存在）。两根适配器都是 `1a86:7523`，其中 2.3.1 那根带 USB 序列号（`usb-1a86_USB_Serial-if00-port0`），2.3.3 那根没有，`by-id` 下只能看到前者。探测只读：只开串口读设备信息，不发动作、不写归一化模式。

以后只要动了插接位置（换 hub、换口、换线），先按这个方法重测一次再改启动器，不要凭 `by-path` 名字推断左右。

### 2026-10-26 适配器换成 WCH `1a86:55d3` 后的复核

这一天的启动失败（`HandIdentityError: left adapter path does not exist`）不是把手坏了，是**两根 USB 串口适配器被换成了不同芯片**，于是所有跟 udev 名字绑定的值一起失效：

| | 2026-10-16 记录 | 现在实测 |
| --- | --- | --- |
| 芯片 / 驱动 | `1a86:7523`（CH340，`ch341`） | `1a86:55d3`（WCH "USB Single Serial"，`cdc_acm`） |
| 节点 | `ttyUSB0` / `ttyUSB1` | `ttyACM0` / `ttyACM1` |
| `by-path` | `…:2.3.1:1.0-port0` | `…:2.3.1:1.0`（**无 `-port0` 后缀**） |
| `by-id` | 仅左手可见 `usb-1a86_USB_Serial-if00-port0` | 两侧都有 `usb-1a86_USB_Single_Serial_<chip serial>-if00` |
| `ID_PATH` | `platform-3610000.xhci-usb-0:2.3.1:1.0` | 未变，仍是 `2.3.1` / `2.3.3` |

`-port0` 后缀是 `ttyUSB`（usb-serial）的命名，CDC-ACM 设备不带；所以换芯片后**物理口没变、名字全变**。`ID_PATH` 是唯一没变的那一层，因此启动器现在由它派生节点名（`SERIAL_BY_PATH + "/" + ADAPTER_ID_PATH`），两者不会再各自漂移。

适配器的 VID/PID 也要跟着改：agent 在开串口前用 udev 的 `ID_VENDOR_ID`/`ID_MODEL_ID` 比对 `--*-adapter-vid/pid`，钉成 `1a86:7523` 会在路径修好之后紧接着报 VID:PID 不匹配。现在钉的是 `1a86:55d3`。

**左右对应仍需重测**：`by-path` 只跟 hub 端口走、不跟手走，换适配器属于"动了插接"，按上一节的方法对每个端口分别以 `slave_id` 126/127 读设备信息确认。好在 agent 会自己核对 `hand_serial`，如果左右接反会直接拒绝启动，而不是驱动错的那只手。

## 双手连接和数值含义

两只手都是 **Revo2Touch，每只手 6 个独立控制通道**。

左手：

- 手序列号：`BCXTL1357J2500013`。
- 串口设备地址（`slave_id`）：`126`；波特率：`460800`。
- 当前串口：`/dev/ttyUSB0`。
- 服务使用的固定 USB 路径：`/dev/serial/by-path/platform-3610000.xhci-usb-0:2.3.1:1.0-port0`。

右手：

- 手序列号：`BCXTR1357J2500010`。
- 串口设备地址（`slave_id`）：`127`；波特率：`460800`。
- 当前串口：`/dev/ttyUSB1`。
- 服务使用的固定 USB 路径：`/dev/serial/by-path/platform-3610000.xhci-usb-0:2.3.3:1.0-port0`。

服务按固定 USB 路径和手序列号识别左右手，而不是只依赖 `ttyUSB0/1` 的编号。保持现有 USB 插接位置即可沿用这些配置。

每只手的六维数据按以下顺序排列：

```text
thumb_flex, thumb_opposition, index, middle, ring, pinky
```

依次对应拇指弯曲、拇指对掌、食指、中指、无名指和小指。SDK（手部硬件软件接口）的归一化反馈、归一化命令和训练手动作使用同一顺序，数值范围都是 **`[0,1]`，不是弧度**。

训练坐标与 SDK 归一化坐标的转换是恒等映射：保持数值和顺序不变，只检查范围。读取反馈时使用 `position_norm`；`position_raw` 是硬件原始值，不能直接代替归一化手状态。部署代码中的 `left_radians`、`right_radians` 是历史字段名，其中的值仍按归一化 `[0,1]` 使用。

## 日常启动、查看和停止

以下命令都在机器人上，以 `unitree` 用户执行。可以先通过 SSH 登录：

```bash
ssh unitree@192.168.103.74
```

服务名是 `revo2-physical-agent.service`，已设置为开机启动。当前已经运行，日常查看状态即可，无需重复启动或重启。

查看服务状态和最近日志：

```bash
systemctl show revo2-physical-agent.service \
  -p ActiveState -p SubState -p NRestarts -p MainPID

sudo journalctl -u revo2-physical-agent.service -n 50 --no-pager
```

正常运行时，状态是 `ActiveState=active`、`SubState=running`。每次启动完成后，日志会输出 `revo2.physical_agent_ready.v3`，其中 `hands_ready` 的左右两项均为 `true`。重启计数持续增加表示服务反复退出，需要查看同一时段的错误日志。

持续观察日志，按 `Ctrl+C` 结束查看，服务会继续运行：

```bash
sudo journalctl -u revo2-physical-agent.service -f
```

服务未运行时启动：

```bash
sudo systemctl start revo2-physical-agent.service
```

需要停止双手服务时：

```bash
sudo systemctl stop revo2-physical-agent.service
```

停止操作通过启动器通知双手进程执行停止和退出清理，同时关闭手部反馈及触觉发布。这是双手服务的软件停止入口；身体控制器由独立服务或进程管理，整机硬件急停仍使用现场急停流程。

修改配置后，在结束当前手控操作的情况下重启服务：

```bash
sudo systemctl restart revo2-physical-agent.service
```

手部串口由这个服务统一管理。其他程序通过下文的网络接口读取反馈或发送命令；保持只有这一份程序直接连接双手，避免另外运行 SDK 测试程序或 `publish_hand_feedback_5561.py` 与它争用串口、反馈端口。

## 在程序中读取双手反馈

服务使用 ZeroMQ 发布/订阅通信，消息内容用 MessagePack 编码。这是二进制消息接口，不是 HTTP 接口。

- 双手电机反馈：机器人发布在端口 `5561`。远端程序连接 `tcp://192.168.103.74:5561`；机器人本机程序连接 `tcp://127.0.0.1:5561`。
- 触觉数据：机器人配置的发布端口为 `5562`，远端连接 `tcp://192.168.103.74:5562`。
- 电机反馈格式为 `revo2.feedback.v3`，左右手分别在 `hands.left`、`hands.right` 中。反馈是单帧 MessagePack 消息，订阅时使用空主题。

下面的例子在机器人上执行，只订阅反馈，不打开串口、不发送动作。用任一手部 venv 的解释器即可（例如 WLA 链的 `/home/unitree/lsy/md_wla_deploy/runtime/hand/venv/bin/python`），它已带 `msgpack` 与 `pyzmq`。最多等待 5 秒，打印 5 条双手反馈后退出。

```bash
/home/unitree/lsy/md_wla_deploy/runtime/hand/venv/bin/python -I -B - <<'PY'
import json
import time
import msgpack
import zmq

ctx = zmq.Context()
sock = ctx.socket(zmq.SUB)
sock.setsockopt(zmq.LINGER, 0)
sock.setsockopt(zmq.SUBSCRIBE, b"")
sock.connect("tcp://127.0.0.1:5561")
deadline = time.monotonic() + 5
count = 0
try:
    while count < 5 and time.monotonic() < deadline:
        if not sock.poll(200, zmq.POLLIN):
            continue
        packet = msgpack.unpackb(sock.recv(), raw=False)
        if packet.get("schema") != "revo2.feedback.v3":
            continue
        result = {
            "seq": packet["feedback_seq"],
            "mode": packet["accepted_mode"],
            "global_fault": packet["global_fault"],
        }
        for side in ("left", "right"):
            hand = packet["hands"][side]
            result[side] = {
                key: hand[key] for key in
                ("position_norm", "state", "valid", "fault", "reject_reason")
            }
        print(json.dumps(result, ensure_ascii=False), flush=True)
        count += 1
    if count == 0:
        raise SystemExit("5 秒内没有收到双手反馈，请检查服务状态和连接地址。")
finally:
    sock.close()
    ctx.term()
PY
```

读取手状态时，关注以下几项：

- `position_norm`：实际测量到的六维手状态，供观测和模型输入使用。
- `valid`、`state` 和 `fault`：服务对当前手状态的有效性判断、执行状态和硬件故障。这里的 `valid` 同时考虑动作模式、命令有效期和测量新鲜度；未使能时可能为 `false`，不能单凭这一项判断串口故障。
- `accepted_mode`：当前命令模式。`disarm` 表示未使能动作；它与双手连接正常、持续提供反馈可以同时成立。
- `lease_valid`：动作命令是否仍在允许的有效期内；没有手控命令时，不必把它为 `false` 解读成 USB 故障。
- `measured_agent_monotonic_ns`：服务记录的测量时间。程序需要结合时间和故障字段判断反馈新鲜度，不能把旧测量当作当前状态。
- `feedback_seq`：反馈序号；`agent_boot_id`：本次手部服务实例标识。服务重启后，使用新实例的反馈建立新的控制会话。

模型输入使用测量的 `position_norm`，而不是命令中的 `requested` 或 `applied` 目标值。

## 发送双手动作时怎样接入

当前服务的动作入口已经配置为：

- 从 `tcp://192.168.123.79:5560` 接收命令；这个地址属于 AGX。命令发布程序在该地址发布，机器人手部服务负责订阅。
- 命令格式是 `revo2.command.v3`，控制左右两只手。
- 接受的命令来源是 `glove`，即手套遥操作来源。
- 每条命令的有效期为 `200 ms`。发送端需要持续更新，过期命令不会作为持续动作依据。
- 开启了 `--native-sonic-body`：身体控制保持其原生流程，手部动作由手套命令及其有效期控制，不依赖端口 `5557` 的身体使能状态。

因此，当前手套遥操作发送端应继续使用 AGX 的 `5560` 发布入口。机器人上的 `5561` 是反馈端口，不是动作发送端口。

新接入的发送程序需要按 `revo2.command.v3` 构造单帧 MessagePack 消息，使用左右手各六维归一化目标，携带会话、控制者标识、递增序号、来源、模式和 `200 ms` 有效期。具体字段由机器人源码中的 `revo2_control/sonic_contract.py` 定义，不能仅向端口发送一个六维数组。

发送端的 `controller_id` 必须与本次启动日志 `revo2.physical_agent_ready.v3` 中的值一致。16:27:24 这次启动的值是 `pico-revo2-physical-service-20261013T162724Z`；启动器在每次启动时生成新值，重启后发送端也要更新，沿用旧值的命令会被拒绝。

动作会话的顺序是：先以新会话发送 `disarm`，再发送 `arm`（准备使能），收到模式确认后发送 `enable`（允许执行目标），随后持续发送新的有效目标。当前配置会抑制首次进入 `enable` 时的目标写入，后续有效目标才开始执行。`hold` 用于保持，`disarm` 或 `stop` 用于退出动作执行。反馈中的 `accepted_mode`、`mode_reject_reason` 和各手的 `last_applied_seq` 可用于判断模式是否被接受、命令是否已执行。

后续从 Thor 接入 WLA 模型动作时，手部六维数值仍使用上文已确认的归一化恒等映射。需要调整的是命令入口和控制来源：

1. 结束原手套发送会话，让模型发送端作为唯一动作来源。
2. 将启动器的 `--command-endpoint` 改为模型发送端实际发布的地址。
3. 将 `--command-source` 和 `--expected-command-source` 都设置为 `policy`。
4. 移除 `--native-sonic-body`。该版本明确禁止 `policy` 与这个选项同时使用；模型控制模式需要来自实际身体控制端的使能状态，配置对应的 `--body-control-endpoint`。
5. 保持命令协议、双手拓扑、归一化数值和有效期要求一致，结束旧会话后重启服务，再按新会话执行准备使能和动作使能。

这几项描述的是模型发送端的接入方法。当前已运行的配置仍是上述 `glove`/AGX 入口，本次 USB 路径更新没有切换动作来源。

## 配置、记录和常见日志

机器人上的启动器在**两处**，分属两套互不相干的链（2026-10-15 分层后的现状）：

| 链 | 启动器 | code checkout | venv | 运行目录 |
| --- | --- | --- | --- | --- |
| 手套遥操（AGX 驱动） | `/home/unitree/lsy/md_wla_deploy/revo2_physical_agent_launcher.py`（旧路径，由 AGX 的 field profile 钉住 `--command-source glove`） | `/home/unitree/revo2-sonic-integration` | `/home/unitree/venvs/revo2-hand-bbde633377f4-20261013` | `/home/unitree/revo2-runs/` |
| WLA 模型驱动（policy） | `/home/unitree/lsy/md_wla_deploy/tools/revo2_physical_agent_launcher.py`（随仓库同步，由 `revo2-physical-agent.service` 调用） | `/home/unitree/lsy/md_wla_deploy/runtime/hand/revo2-sonic-integration` | `/home/unitree/lsy/md_wla_deploy/runtime/hand/venv` | `/home/unitree/lsy/md_wla_deploy/runtime/hand/runs/` |

两套都是同一个提交 `bbde633377f4c2e1771595d34867392e449b7470`，`EXPECTED_COMMIT` 必须与该目录的
`git rev-parse HEAD` 一致且工作区干净，否则启动器拒绝启动（日志 `physical agent checkout HEAD mismatch`）。
**同一时刻只能有一套持有那两个串口**，否则会出现 `Failed to open Modbus: I/O error` 与超时。
WLA 那条链的完整启动顺序、run id 握手与工作空间布局见 [Revo2 手部命令链](md_wla_revo2_hand_control.md)。

`revo2-physical-agent.service` 里 policy 模式的 `ExecStart` 用手部 venv 的解释器运行
`tools/revo2_physical_agent_launcher.py`（要读控制器心跳，需要 zmq+msgpack），并在启动时把从
`sonic.body_control_status.v1` 读到的 `run_id` 作为代理的 `--run-id`；因此顺序是控制器先起、代理后起，
控制器每重启一次要重启一次代理（打上 2026-10-15 补丁后可用固定 run id 消除这一步）。USB 路径、手序列号、
命令入口与反馈端口都在启动器文件里；改完重启服务即可，只有改 systemd 定义才需要 `sudo systemctl daemon-reload`。

每次启动的手部运行文件位于对应链的运行根下（`physical-service-<启动时间>/`，触觉文件在 `tactile/` 子目录）；
准确目录以启动日志里的 `run_id` 与 `tactile_wal_path` 为准。WLA 链的证据写在 Thor 的 `experiments/` 下，
可随时整目录删除。

几条已解释清楚的日志：

- `enable_low_latency ... Inappropriate ioctl for device`：当前 USB 串口适配器不支持该低延迟设置。本次出现这条警告后，左右手仍成功就绪，无需为此修改路径。
- `launcher_owner_channel_lost`：主动停止或重启服务时，旧进程收到启动器关闭通知，会记录这条退出信息。查看它后面是否有对应的停止、重新启动记录即可。
- `adapter path does not exist`：配置的 USB 插接路径不存在。本次旧的 `2.2.*` 路径问题已经解决；以后如果移动 USB 插接位置，需要同步更新串口路径和 `adapter-id-path`，保持已确认的左右手及序列号对应关系。
- `unregister_netdevice ... eth0`：内核网络接口清理警告，属于网络问题，单独排查；本次双手服务已成功启动。

现场确认记录保存在 双手服务确认记录（`../experiments/revo2-usb-path-update-20261013-r1/robot-confirmation.json`）。本文的运行状态依据是现场贴回的机器人输出，没有额外触发动作或重启服务。
