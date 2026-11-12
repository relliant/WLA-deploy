# 运行、检查与维护

首次安装见 [安装说明](install.md)，最短双端启动见 [README QUICKSTART](../README.md#quickstart)。本文命令在对应设备的源码仓库根执行，`MD_WLA_ROOT` 指向该设备已准备好的资产/site 根；`MD_WLA_BUNDLE` 为所选 bundle 的绝对路径。环境按安装说明创建，不复制工作站 venv。

## 启动顺序与安全边界

1. 准备支撑、现场安全操作和硬件急停；确认相机、观测、网络、双手反馈及模型接口就绪。
2. G1 启动前台会话，默认 `--hand-mode reuse` 复用已配置的常驻执行器。不会因健康检查失败自动重启服务。
3. G1 按 `]` 才开始 ramp 到默认站姿并进入 CONTROL；按键前的等待不是站立保持。
4. 确认站稳且双手可安全动作后启动 Thor 发送器。实时启动入口在 `--permit-body-actuation` 下默认允许手部动作，**手部不等待身体 `[` 即可能动作**。只发送身体动作时加 `--no-permit-hand-actuation`；不传身体 permit 仍进入无动作观测模式。便利 shell 自带动作许可，不可用于无动作检查。
5. 看到 `BODY_STREAM_PUBLISHING` 后在 G1 按 `[`，核对 `source=thor_token`。发布日志本身不是执行证明。

| 操作 | 行为 |
| --- | --- |
| G1 `p` / `P` | 暂停身体 token，捕获实测手臂姿态；腿/腰仍跑本地策略；**不暂停手部** |
| G1 `[` | 等待按键之后收到的新 token，再恢复身体模型动作；不是手部开关 |
| G1 `o` / `O` | 身体软件停止，不通过身体心跳联锁停止手部 |
| G1 `Ctrl+C` | 退出身体会话并清理本次 policy source；常驻执行器不退出 |
| Thor 发送器 `STOP` | 停止身体发布、尽力发送手部 stop；不发送身体停止指令 |

交权并接收 token 后，身体保持消费最后一个 token，不按 token 年龄自动切源。**这不是固定关节保持**：解码器仍使用实时状态与历史。独立故障门、观测/时钟检查、计划有效期、手部租约保持有效。

手部 200 ms 租约从执行器本机收到并出队有效命令计起，过期发起 cancel/SDK stop；不保证 200 ms 内物理停止，也不保证位置保持。不能用发送端单调时钟证明跨主机端到端年龄。不要把停止发包、身体暂停或模型进程退出当成双手已停止的证明。

重启 G1 会话后应重新启动 Thor 发送器，重新绑定观测身份；否则可能出现 `dual-hand measured feedback identity changed`。危险情况使用现场安全流程与硬件急停。

## 只读检查与录制输入检查

可选的手部健康诊断只订阅反馈，不打开串口、不发送目标、不启停服务，也不是正常会话的启动前置：

```bash
.venv-md-wla-g1-hand/bin/python -B entrypoints/g1/md_wla_hand_health.py --timeout-s 30
```

诊断得到 `healthy: true` 表示看到已知 capabilities 语义和连续递增且新鲜的双手实测；额外 boolean capability 可以共存。诊断失败用于排障，不阻断 session 自身启动；运行时仍会拒绝缺失或过期观测。租约过期后的 `stop/stopped`、`valid=false` 是命令状态，不等同于测量缺失；测量不得由目标或零值替代。

```bash
.venv-md-wla-g1-system/bin/python -B entrypoints/g1/md_wla_robot_session.py \
  --enable-hands --hand-mode reuse --thor-address "$THOR_IP" --dry-run
```

`--dry-run` 只打印会话计划并调用控制器已有的不动作参数校验；不连接相机或手部反馈，也不运行健康诊断。它不启动控制器、执行器或 policy source。

WLA 模型服务启动后，在另一 Thor 终端检查。以下 `$MODEL_PYTHON` 是安装说明中准备好的 GPU 模型环境解释器绝对路径，必须安装本仓库包；报告目录需先创建：

```bash
mkdir -p "$MD_WLA_ROOT/experiments/operations"
"$MODEL_PYTHON" -I -B -m md_wla_thor.md_wla_thor_ops status \
  --root "$MD_WLA_ROOT" --bundle "$MD_WLA_BUNDLE" \
  --output "$MD_WLA_ROOT/experiments/operations"

"$MODEL_PYTHON" -I -B -m md_wla_thor.md_wla_thor_ops recorded-smoke \
  --root "$MD_WLA_ROOT" --bundle "$MD_WLA_BUNDLE" \
  --request "$MD_WLA_ROOT/assets/inputs/recorded-request.json" \
  --output "$MD_WLA_ROOT/experiments/operations"
```

录制输入需自行提供且位于资产根的 assets 下；不读取当前机器人观测、不打开串口、不发送动作。冷推理过期可预热后重试，不得放宽计划有效期。`model_loaded` / `interface_ready` 和 `recorded_inference_checked` 只证明相应软件检查，不证明数值对齐或实机验收。

需要模型 canonical 原始诊断时，在模型启动前设置 `MD_WLA_CANONICAL_BODY_DIAGNOSTICS=1`。给另一个终端设置不会改变已运行模型。诊断字段不替代目标或实测值。

## 常驻手部执行器与维护

- 执行器只连接本机 `tcp://127.0.0.1:5560`；policy/glove 由独立 source 选择，同一时刻只能有一个 source。正常 G1 会话自动管理 policy source，不要另起第二份。
- 切源应停止旧 source、启动新 source，不关闭执行器 USB。source 退出或新 session 均清除旧命令状态，不重放旧目标、不发 heartbeat 续租。
- `reuse` 为默认；`none` 是 deprecated 的 reuse 别名；`agent` 创建维护用临时执行器；`disabled` 才是纯身体模式。
- 系统级和用户级 unit 是互斥安装方式，不是两份应同时运行的服务。模板不等于已安装/已启用；以目标设备实际配置为准。本仓库安装不会自动 enable 或启动。
- 锁拒绝 `launcher refused: another hand executor owns …` 表示已有执行器，不应通过删除锁或重复启动绕过。
- `serial-keeper` 不能代替执行器，也不能同时占用串口。

若设备选择了系统级服务，可只读查看：

```bash
systemctl status revo2-physical-agent.service --no-pager
sudo journalctl -u revo2-physical-agent.service -b -n 30 -f
```

`Ctrl+C` 仅退出日志查看。`active` 或历史 ready 日志不能代替新鲜反馈检查。仅在维护、已停止动作来源、设备安全且没有其他执行器占用时，人工执行一次服务 start；不要反复 start/restart。`Restart=no` 不会自动重试；enable 只控制开机行为，不表示当前运行状态。

2026-11-03 的对照观察显示保持串口打开可避免触发重连故障，不代表 USB/驱动问题已修复。若身份读取无应答，停止动作来源并确保机器人安全，确认执行器停止，再由现场人员在原插口重插适配器、单次启动并检查健康。详见 [手部重启诊断](md_wla_20261103_hand_restart.md)。

## 可选 RTC 前缀条件

`--rtc` 默认关闭；关闭同样是 checkpoint 训练过的无前缀模式。只用于在 `resolved_config` 里声明了 `rtc` 的 bundle（`rtc-training-v3` 以秒声明边界，`rtc-training-v2` 直接以整数步声明）；没有 rtc 配置时显式启用会在建立会话前报错，不静默降级。

- 服务端没有独立开关，语义由加载的 bundle 决定；发送器和服务必须选同一 bundle。回执里的 `rtc_version` / `rtc_prefix_steps` 就是加载到的版本和归一后的步数范围。
- 将上一计划尚未执行的行作为前缀。目标 10 行，限制在 checkpoint 的训练范围内；`pick_block_rtc_1105` 的范围为 6–18 行。剩余不足目标时使用实际剩余行；少于最小值时该请求不带前缀。
- 行数和控制频率来自所选契约（native 30 行 @ 30 Hz，tail-hands 50 行 @ 50 Hz），不再固定成 30。
- 不改变 permits、p/P、恢复隔离、停止和计划从观测时刻起 1 秒的有效期。

现场启动按 README 的 WLA 发送命令追加 `--rtc`。该命令仍可驱动身体和手部，不能当无动作测试。

```bash
curl -s http://127.0.0.1:18077/receipt | python3 -c \
  'import json,sys; d=json.load(sys.stdin); print(d["rtc_version"], d["rtc_prefix_steps"])'
```

发送端 capture/report.json 记录 `rtc_requested` 与 `rtc_prefix_conditioning`；后者为 true 才表明实际启用前缀。范围应与所选 checkpoint 一致，不能一律要求 6–18。

带前缀的无动作录制检查：

```bash
mkdir -p "$MD_WLA_ROOT/experiments/operations"
.venv-md-wla-thor-bridge/bin/python -I -B -m md_wla_thor.md_wla_stream_runtime recorded-smoke \
  --request "$MD_WLA_ROOT/assets/inputs/recorded-request.json" \
  --bundle "$MD_WLA_BUNDLE" \
  --output "$MD_WLA_ROOT/experiments/operations/$(date -u +%Y%m%dT%H%M%SZ)-rtc-smoke" \
  --duration-s 12 --rtc
```

`--output` 是将新建的目录，必须尚不存在；报告写入该目录的 report.json。

2026-11-06 Thor 同一录制输入曾测得 445 → 467 ms，不是通用性能保证。短窗口可能因无未过期计划失败；可以增加检查运行时长，不可延长计划有效期。模型服务的 recorded-smoke 不传 RTC 标志，不能替代本项。

## 停止模型与身体软件停止

先结束动作发送，再在前台模型终端按 Ctrl+C。也可对同一 bundle 用上述 ops 命令将 status 替换为 stop；它不会替你停止机器人。

在 G1 另一终端请求身体软件停止，二进制必须使用绝对路径：

```bash
.venv-md-wla-g1-system/bin/python -B entrypoints/g1/stop_native.py stop \
  --binary "$MD_WLA_ROOT/assets/native-controller/g1_deploy_onnx_ref"
```

更多边界见 [native v4 控制器](md_wla_native_v4_controller.md)、[手部链路](md_wla_revo2_hand_control.md) 和 [只读 viewer](md_wla_web_viewer.md)。
