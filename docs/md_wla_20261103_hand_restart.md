# 2026-11-03 手部代理退出后重启失败

> **迁移提示（不改写历史证据）：** 本文记录的是当日旧架构 incident 与现场状态，以下
> `--hand-mode none`、launcher Thor 地址/body run id、身体 heartbeat、旧 unit 与 source 行为均不是
> 当前操作方法。当前通用 physical executor 固定 `tcp://127.0.0.1:5560`，独立
> `md_wla_hand_source.py` 选择唯一 policy（Thor:5560）或 glove（AGX）来源，默认 hand mode 为 reuse，
> `none` 仅为 deprecated 别名。切源不关闭 USB、不 heartbeat 重发；200 ms 超时 cancel + SDK stop，
> 不保证保持、不发零目标、不关闭串口。当前说明见 [Revo2 手部命令链](md_wla_revo2_hand_control.md)。

当前状态（15:56 CST）：生命周期修复 `636c2eb7` 已配套安装到 G1。操作者恢复
USB 后启动了常驻代理，双手均已 ready，电机反馈持续更新；右手触觉采集降级。
底层串口完全关闭后的重连故障仍未解决。以下候选、驱动及未启动状态为各次实验
当时的记录；最新服务状态见文末。

## 本次证据

失败会话：`native-fixed-fe18f8dbfb2a4babb06fe616a4d7a91e`。
SDK 日志：G1 `runtime/hand/runs/physical-service-20261103T114357Z/sdk-operations.jsonl`。

- 两只适配器路径存在，左右身份配置正确，启动预检没有串口占用者。
- 两边 `sdk.modbus_open` 分别用时约 5.069 / 5.072 秒。加上 0.5 秒等待后，
  `sdk.get_device_info` 只运行约 2.43 秒，就被共享的 8 秒连接超时取消。
- 取消后进入 `sdk.modbus_close`，两边都没有完成记录。最终是父代理报告
  `startup_ready_timeout`，身体控制器没有启动。
- 不带该 8 秒取消的只读 SDK 身份探针，在 25 秒内仍未完成；右手明确停在
  `get_device_info`。绕过 SDK 对寄存器 901 发起功能码 03 的只读查询，两个串口
  均未在 2 秒内收到响应。探针串口操作期间观察到 `D / usb_start_wait_urb`。
- 两只 USB 设备的 runtime power 状态为 `active`，control 为 `on`。本次检查
  没有证明手部供电异常，也没有确定导致 USB 通信进入此状态的最初触发因素。

因此这是两个层面的现象：代理连接/清理流程存在可复现的软件问题，同时当前 USB
串口通信本身也已无应答。修复超时流程不能被当成 USB 问题已经解决的证据。

## 软件修复

手部运行库候选由 `src/md_wla_deploy_kit/revo2_agent_lifecycle_patch.py` 从干净的
`895d45a7f8945dc398b280cdee9ce4040f3bd8ff` 生成，保留原来的 ACK 关联修复。
新版本为 `636c2eb7d56b66f208be72921bcffbd976005b88`。

1. 连接不再使用 `asyncio.wait_for` 在原生 SDK 事务中途触发取消，再进入可能阻塞的关闭。
   超时由父进程监督；启动与重连均使用配置的 READY 窗口（现场仍为 20 秒）。
2. 连接阶段不再误用普通恢复的 5 秒无进展阈值，避免尚未完成约 5.1 秒的打开操作
   就被结束。普通执行与恢复的监测阈值保持原有含义。
3. 正常退出发送 `shutdown\n`，代理执行既有停止/关闭流程并正常退出；未收到该请求
   的意外 EOF 仍按 `launcher_owner_channel_lost` 处理。
4. 会话退出检查自己的整个进程组。即使 launcher 已退出，也会清理其遗留子进程；
   如果 USB 内核等待导致 SIGKILL 后仍未退出，报告 `cleanup_unconfirmed`，禁止把它
   当成已清理成功来重试。不会结束其他服务的串口进程。

未修改身体控制器、动作目标、手部映射、运动租约或速度限制。

## 验证与尚未完成的部分

- 候选运行库及新增回归：123 项通过（包含慢握手、卡死进程不重叠打开、正常关闭、意外 EOF）。
- 会话编排与真实本地子进程清理：26 项通过。
- 手部命令路径与地址回归：59 项通过。
- 检查均未启动机器人控制器，未发送运动命令。

操作者已重新插拔两只适配器。随后只读对照复现：

- 第一次双手打开约 3 ms、读身份约 5 ms、SDK 关闭约 3 ms，校验身份成功。
- 关闭并退出读取进程后，第二次双手打开约 5.15 s，读身份再次不返回。
- 此复现没有身体控制器、没有运动指令、也没有 8 秒连接取消。
- 证据：G1 `experiments/hand-readonly-reconnect-20261103.json`。

这证明上述流程修复不足以解决底层关闭后再打开的问题。运行库新版本目前只是
G1 独立候选目录，尚未替换正式 checkout。本地 launcher 已改为候选版本的 pin，
不能单独同步；正式启用时须将 launcher 与运行库配套切换。

## 第二次重新插拔后的关闭方式对照

证据：G1 `experiments/hand-readonly-close-ab-20261103.json`。

| 手 | 第一次读取后的关闭方式 | 第二次结果 |
| --- | --- | --- |
| 左 | 清除 SDK 串口 fd 的 `HUPCL`，再正常 SDK close | open 5.193 s；身份读取在 25 s 探针预算内未返回 |
| 右 | 跳过 SDK close，读取完成后 `os._exit(0)`，由内核回收 fd | open 5.185 s；身份读取在 25 s 探针预算内未返回 |

第一次两手打开约 4.7–4.8 ms、身份读取约 4.9–5.5 ms，身份校验均成功。
第二次失败后探针退出，没有继续重连。全程没有运动命令。

因此显式 SDK close 并不是复现的必要条件，仅保留 HUPCL 控制线也没有消除故障。
目前定位到最后一次串口关闭后，再次打开的 USB/驱动/设备通信路径；尚未证明是
CDC-ACM 内核驱动、适配器固件还是两者交互的具体缺陷。

## 临时厂商驱动对照（重连未通过；已随重启恢复原驱动）

G1 使用 `5.10.104-tegra`，两只 `1a86:55d3` 适配器当前绑定 `cdc_acm`。
[WCH 官方说明](https://github.com/WCHSoftGroup/ch343ser_linux/tree/b5515b91110f30b8c1a7423674c2dc88f1069a29)
说明 CH343 支持通用 CDC-ACM 和厂商驱动；这只是选择对照方案的依据，并不能证明
更换驱动就能修复此次故障。

已在 G1 对官方源码 `b5515b91110f30b8c1a7423674c2dc88f1069a29` 完成编译：

- 模块：`runtime/hand/ch343-driver-test-20261103/driver/ch343.ko`。
- SHA256：`225cedcff8596dbf2c4d9a8c6b0e5231dbc3800148953cfd4dc010123bd52714`。
- vermagic：`5.10.104-tegra SMP preempt mod_unload modversions aarch64`。
- USB 驱动名 `usb_ch343`，tty 名称变为 `ttyCH343USB*`。

`scripts/md_wla_hand_usb_driver.py` 是本次现场专用诊断工具，部署后位于 G1 `tools/`。
默认 `inspect` 只读；`apply` 和 `rollback` 需要 sudo。它只允许下面两只适配器，
拒绝额外的 WCH 设备；持有身体控制器使用的同一把启动锁，检查控制器/代理进程
和串口/USB fd 占用者，有占用就退出，不结束任何进程。

- 左：`1-2.3.2`，适配器序列号 `5C7C006296`。
- 右：`1-2.3.1`，适配器序列号 `5CFE010235`。

`apply` 直接单独切换两只适配器接口的驱动，不再发起 USB reset。
不卸载整个 CDC-ACM、不重置 hub、不安装永久模块、不写黑名单、不打开手部 tty。
临时规则放在 `/run/udev/rules.d/`，按适配器序列号和物理路径匹配，保留原来的
`/dev/serial/by-path/` 及左右身份校验。失败时尝试自动回退，失败详情会明确记录，
不会把不完整的回退报告为成功。结果位于 `/run/md-wla-revo2-ch343-test/receipt.json`。

保持控制器退出，若适配器已经处于关闭后无应答的状态，先在原插口重新插拔；
随后直接在 G1 执行临时对照准备，不先用旧驱动打开/关闭手部串口：

```bash
sudo python3 -B /home/unitree/lsy/md_wla_deploy/tools/md_wla_hand_usb_driver.py apply
```

需要撤销时，同样保持控制器/手部代理退出，再执行：

```bash
sudo python3 -B /home/unitree/lsy/md_wla_deploy/tools/md_wla_hand_usb_driver.py rollback
```

这两条命令仅切换驱动，不进行抓取或启动控制器。切换成功后，仍须通过多轮
“读取身份→正常关闭→重新连接”的只读测试，再考虑启用和持久化。
重启系统会移除临时模块和 `/run` 规则，恢复默认驱动选择。

新增诊断工具的 10 项无硬件测试通过，覆盖错误/缺失身份、额外 WCH 设备、运行中
控制器/真实 fd 占用、规则作用范围、切换失败进入回退、回退失败明确报告、未知驱动
不被解除绑定，以及原始异常保留、设备消失时继续处理另一只手、udev stderr 保留。
G1 sudo 需要操作者输入密码。首次 `apply` 失败，详见下一节；随后新版已切换成功，
但无动作重连对照未通过，不能将厂商驱动当成已验证的修复，不应持久化安装。

## 首次 apply 的失败与诊断工具修正

操作者在 G1 执行首版工具后，停在 `Resetting adapter: left`，随后输出
`rollback_incomplete`。检查内核日志得到：

- 12:29:38：左侧 `1-2.3.2` USB device 10 开始 reset。
- 12:29:54 至 12:30:41：多次 `device descriptor read/64, error -110`。
- 随后出现 `Device not responding to setup address` 和 `error -71`。
- 12:30:46：旧设备断开，临时 sysfs 路径消失。此时旧工具用非严格 `resolve()`
  构造不存在的 udev parent 路径，回退报错；回退异常又遮住了 reset ioctl 的原始异常。
- 12:31:48：内核日志记录该 hub 端口 `attempt power cycle`。
- 12:31:49：同一左手适配器以 USB device 14 重新枚举，序列号仍为 `5C7C006296`。

检查时左右两手的物理路径和身份均正确，仍绑定 `cdc_acm`；`ch343` 未加载，临时
udev 规则不存在，控制器/手部代理均未运行。udev trigger 对现有两个真实路径的
dry-run 均成功。`rollback_incomplete` 在此次不代表新驱动已切换一半。

修正后的工具：

1. 移除 USB reset，不再尝试用已失败的软重置恢复适配器。
2. 保留原始异常类型、errno、子进程 stderr；回退失败单独记录，不能覆盖原始失败。
3. inspect/rollback 允许报告缺失设备；跳过不存在的 udev parent，继续处理还在的
   手和清理本工具创建的规则，缺失设备仍明确报告为回退未完成。
4. 一侧 udev 失败不阻止另一侧刷新或模块清理。
5. 只有核实两侧原始绑定与身份、且新模块/规则都不存在，才允许从旧失败记录重试。
   之前的 receipt 存入 `/run/md-wla-revo2-ch343-test/history.jsonl`，不会丢失。

原始 reset ioctl 的 errno 已被首版工具覆盖，无法从输出恢复；上述超时和掉线是
内核日志直接证明的事实，不应把某个推测 errno 当成已测得的原始异常。

## 厂商驱动加载后的无动作验证

13:16 两侧成功绑定 `usb_ch343`，节点分别为 `ttyCH343USB0/1`，原有 by-path
路径、序列号与 dialout 组权限均保留，控制器和手部代理未运行。

- `experiments/hand-vendor-readonly-reconnect-20261103T051807Z/report.json`：
  第一轮两手身份正确，打开约 5.5 ms，读身份约 4.4 ms，正常关闭约 3 ms。
  第二轮两手打开约 6.05 s，身份读取超过 25 s 预算，终止探针；原计划五轮因此中止。
  内核同时记录 `failed to set dtr/rts`。不启动控制器、不发送动作。
- `experiments/hand-sdk-close-trace-20261103/`：仅 SDK 打开/关闭左侧串口的跟踪。
  这次 open 约 2 ms；close 依次执行 drain (`TCSBRK, 1`)、取消独占和 close。
  没有显式 DTR/RTS ioctl，没有设为 B0。此检查没有读取身份，不能据此认定通信恢复。
- `experiments/hand-vendor-traced-reconnect-20261103T052327Z/report.json`：
  不插拔 USB 的两轮带 strace 身份对照。第一轮双手成功，第二轮右手成功、左手
  约 0.206 s 后报告两次寄存器 901 读取超时；各次 open 约 2 s。
  说明状态并非永久不可恢复，但普通关闭/重连仍不稳定。
- 同一跟踪中，右侧首个寄存器查询一次 read 收到 14 字节，即两份相同的 7 字节
  回复；SDK 打开流程未见 tcflush。旧回复残留属于直接观测，但尚未证明是全部故障的根因。
- `experiments/hand-vendor-keeper-reconnect-20261103T052455Z/report.json`：
  额外保留一个不读写数据的串口 fd，SDK 子进程正常连接/关闭。第一轮左手成功
  （出现一次 FunctionCodeMismatch 并重试成功），右手读取 901 超时；未进入后续轮。
  此测试从已有异常状态开始，不能据此证明或否定“从健康状态保持打开”的效果。

strace 来自 G1 已配置 Ubuntu 软件源的 `5.5-3ubuntu1` arm64 包，仅解压到
`/tmp/md-wla-hand-strace-20261103/`，没有安装系统包；下载内容按 apt 元数据的 SHA512 校验。
当前厂商模块和 udev 规则仍是临时状态。生命周期候选仍未激活；不把这些诊断当成
完整的控制器退出/重启验收。

### 后续对照：没有形成可部署的串口修复

下列目录均位于 G1 `experiments/`，全部仅查询身份，`robot_commands_sent=0`。

| 对照 | 证据目录 | 结果 |
| --- | --- | --- |
| 原始 Modbus，查询类型和序列号；左清 HUPCL、右保留 HUPCL | `hand-raw-flush-hupcl-reconnect-20261103T052635Z` | 双手三轮通过，但只覆盖两条寄存器查询，不能外推完整链路 |
| 原 SDK，只在第一次读取前清缓冲 | `hand-sdk-flush-reconnect-20261103T052811Z` | 首轮成功；第二轮双手打开约 6.04 s，读取超过探针预算 |
| 原 SDK，打开后设置标准波特率和原始终端参数 | `hand-sdk-termios-reconnect-20261103T052928Z` | VMIN=0 干扰异步读取，出现 BrokenPipe；该原型不适用于 SDK，未部署 |
| 上述参数对照改为 VMIN=1 | `hand-sdk-termios-vmin1-reconnect-20261103T053053Z` | 右手成功，左手寄存器 901 超时，仍不稳定 |
| 观测 SDK 超时时的内核接收队列 | `hand-sdk-rxqueue-reconnect-20261103T053248Z` | 左手重试后成功，右手超时；右侧失败时 FIONREAD=0，未证明是 SDK 不消费内核已有字节 |
| SDK 使用 PTY，由独立线程配置、转发真实串口 | `hand-sdk-pty-reconnect-20261103T053609Z` | 首轮双手成功，次轮均超时；次轮转发 16 字节请求、收到 0 字节响应，未部署此原型 |
| 原始 Modbus，扩展成与 SDK 相同的完整五条身份查询 | `hand-raw-full-identity-reconnect-20261103T053755Z` | 前两轮双手成功，每条查询约 0.5–1.1 ms；第三轮打开约 4.03 s，后续 I/O 卡住，被 25 s 监督预算终止 |
| 原 SDK，取消封装的 0.5 s 打开 / 1 s 关闭等待 | `hand-sdk-no-settle-reconnect-20261103T053845Z` | 首轮成功，第二轮左手超时；未修改正式等待配置 |
| 原 SDK，左右手依次打开、读身份、关闭 | `hand-sdk-sequential-reconnect-20261103T053956Z` | 左手成功、右手超时；测试从已有异常状态开始，不能代替恢复后重新进行的串行基线 |

串口快照显示，虽然 SDK 调用了 TCSETS2/BOTHER，内核随后报告的 ispeed/ospeed 都是
460800，cflag 已归一为标准 B460800。不能把 BOTHER 直接认定为根因。

拓扑只读检查：两只 12 Mbps 设备位于同一 `1-2.3` hub 下，该 hub 的 speed=480、
bDeviceClass=09、bDeviceProtocol=01。共享 USB 路径是后续隔离方向之一，尚未证明它
就是根因。ModemManager 在运行，但日志只记录枚举时设备不受插件支持，未观察到与
13:18 重连失败同时发生的探测事件，不能据此归因于 ModemManager。

Python SDK 2.0.2 暴露了外部 Modbus 回调接口，但在无硬件、全假回调检查中，
`init_device_handler(Modbus, 1)` 直接触发 SDK 的 `DeviceContext::new() cannot be used
with Modbus protocol` panic；没有打开串口，没有把此接口接入正式链路。

本轮结论是：更换厂商驱动没有通过验收；短查询成功不能排除底层 USB/串口故障；
现有证据不足以把问题归因于供电、SDK 单独关闭、波特率或某个确定的驱动缺陷。
所有探针已退出，未启用上述任何参数/转发原型。已请求操作者执行现有 `rollback`
工具恢复原 CDC-ACM，恢复结果待核对。正式手部 checkout 仍是 `895d45a7`。


## 重启后的单手基线与保持串口打开对照

操作者重启机器人后，boot ID 为 `4abacdf3-85d0-4581-b902-ebfd3feec3ca`。
已确认两只适配器恢复 `cdc_acm`，临时模块和 `/run` udev 规则均不存在，左右物理
路径、适配器序列号正确，控制器及两个 systemd 管理器下的手部服务均未运行。
无需再次执行 rollback。

全部测试持有身体控制器启动锁，未启动控制器或完整手部代理，只读取身份：

- 左手正常打开、读取、关闭：首次身份读取约 9.2 ms，关闭成功；第二次打开约
  3.8 ms，但寄存器 901 查询约 204 ms 后失败。此时右手尚未打开。
  证据：`experiments/hand-postboot-single-left-20261103T061701Z/report.json`。
- 右手另持有一个不读写的串口 fd，三个独立 SDK 进程分别读取身份并正常关闭、退出：
  三轮均成功，打开约 3.1–4.6 ms，身份读取约 5.0–5.7 ms。
- 随后关闭该保留 fd，再启动第四个 SDK 读取进程：打开约 5.036 s，身份读取未在
  25 s 监督预算内完成。SIGKILL 后 3 s 时进程尚未退出，因此报告的 returncode 为 null；
  随后的独立 `/proc/3149` 检查确认进程已消失，没有遗留该探针。
  证据：`experiments/hand-postboot-keeper-right-20261103T061737Z/report.json`。

这次从恢复后的状态出发，支持“最后一个串口 fd 关闭后的重连”是触发条件，且
单侧也能复现，不依赖双手同时初始化。尚未区分 CDC-ACM、USB 控制传输、适配器
固件的具体责任。右手保留 fd 三轮通过也不等于完整双手代理和控制器重启验收通过。
保留 fd 仅是对照工具，已退出，不部署独立 serial-keeper。

现场运行方式改用已有常驻手部代理与 `--hand-mode none --enable-hands` 配合，
让身体控制器退出时不关闭手部连接，保留既有身体心跳失效后的解除使能及恢复时的
arm/enable 条件。用户服务模板更新到现场 Thor 地址 `192.168.103.188`，使用
`Restart=no`，避免失败后持续触发关闭/重开。未启用开机自启、未启动该服务。
测试再次触发无应答，下一次启动手部服务前仍需恢复两只适配器。

## 生命周期修复的配套部署

14:22 CST，持有身体启动锁、确认控制器/代理均退出后完成配套更新：

- 正式手部 checkout：`636c2eb7d56b66f208be72921bcffbd976005b88`，已核对完整 tree 与干净状态。
- 同时更新 `tools/revo2_physical_agent_launcher.py` 和 `tools/md_wla_robot_session.py`；
  launcher pin 与 checkout 一致，保留已有 ACK 关联修复。
- 用户服务更新为 Thor `192.168.103.188`、`Restart=no`，只执行 daemon-reload。
  机器人端 systemd unit verify 与 launcher `--print-argv` 均通过；未启动任何控制服务。
- 前期验证：运行库 123 项、会话 26 项、手部路径/地址 59 项测试通过。
- 旧 checkout 保留于 `runtime/hand/revo2-before-lifecycle-20261103T062245Z`；
  脚本和 unit 的原文件及逐文件哈希位于下面的部署记录目录。

部署证据：G1 `experiments/hand-lifecycle-install-20261103T062245Z/report.json`，状态
`installed_not_started`，`robot_commands_sent=0`，`serial_reconnect_fault_resolved=false`。
`tools/source-receipt.json` 只更新本次两份脚本的哈希，并记录此次部分更新，保留其余来源字段。

恢复适配器后，使用 README 2.2 的常驻方式。`systemctl --user start` 对已经运行的服务
不会重启；身体会话使用 `--enable-hands --hand-mode none --thor-address 192.168.103.188`。
该模式仍需人工检查本次服务 ready 和后续故障日志；没有把右手三轮只读成功等同于
完整控制器退出/再启动验收，也没有部署独立串口占用进程。

## 常驻服务已启动；修正 journal 查看方式

操作者启动用户服务后，`journalctl --user -u revo2-physical-agent.service` 显示
`No journal files were found`。只读现场检查确认：

- 服务为 `active/running`，launcher PID 3471，启动时间 15:54:55 CST。
- 本次 InvocationID 为 `937a281a48e242959e59753920958f39`。
- 15:55:00 出现 `revo2.physical_agent_ready.v3`，左右 `hands_ready` 均为 true。
  agent boot ID 为 `b4751ba4-7ef2-4a1a-ac02-1b070b1b40e3`。
- 仅订阅现有 5561 反馈 3 秒，共 143 帧；左右测量最大年龄分别约 26.51 / 25.81 ms，
  global_fault 与两侧 fault 均为空，处于 disarm/disarmed。
  反馈中的 valid 同时要求运动模式、身体心跳及命令租约，因此此时 false 不能等同于
  串口测量失败；这是 `sonic_agent_state._side_feedback` 的协议语义。
- 右手触觉状态为 degraded：启用掩码期望 `0x1f`，实际 `0x0f`，随后报告
  `tactile_acquisition_disabled_after_transport_recovery`。日志明确 motor_control_continues，
  当前电机反馈无故障；未将其称为全功能健康，也未重启服务处理该独立问题。

日志实际可从系统 journal 按用户单元字段读取，无需 sudo：

```bash
journalctl _SYSTEMD_USER_UNIT=revo2-physical-agent.service -b -n 30 -f
```

已据此修正 README。此次检查没有启停服务、打开串口或发送运动指令。
