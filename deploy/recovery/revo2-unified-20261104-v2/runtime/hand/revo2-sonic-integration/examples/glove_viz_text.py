"""Text constants for examples/glove_viz.py overlays."""

KEY_LEGEND = (
    "1 手套/2 机械手 (Tab 切换) | F Studio场景/摊平五指 | "
    "J 点线手来源(auto/SDK position/四元数/articulated) | "
    "K Revo2来源(SDK position默认/四元数) | T 翻转手心 | R 重置相机 | "
    "L 切换当前校准侧 | C/V/B/G 校准当前侧 | "
    "H 帮助 | [ ] 双手间距 | P 打印参数 | "
    "方向键/WASD 转视角 | Q/E 或 +/- 缩放")

HELP_TEXT = (
    "<div style='font-family:monospace; font-size:18px; color:#eee; "
    "background:rgba(0,0,0,0.78); padding:18px; border-radius:8px;'>"
    "<b>按键说明 (Keyboard)</b><br><br>"
    "<b>F</b>&nbsp;&nbsp;切换 默认真实手部朝向 / 摊平正视(手掌朝相机, 五指清晰展开)<br>"
    "<b>J</b>&nbsp;&nbsp;循环点线手来源: auto(SDK优先) / SDK position直连 / 四元数FK / articulated四元数FK<br>"
    "<b>K</b>&nbsp;&nbsp;循环Revo2映射来源: SDK position映射(默认) / 四元数映射(Tab2/teleop/drive)<br>"
    "<b>L</b>&nbsp;&nbsp;切换当前校准侧 LEFT / RIGHT；HUD 始终显示当前侧<br>"
    "<b>C/V/B/G</b>&nbsp;&nbsp;只校准 HUD 当前侧: rest / 拇指对掌 / 拇指弯 / 4指握拳<br>"
    "<b>Shift+R</b>&nbsp;&nbsp;只重置并删除 HUD 当前侧校准文件<br>"
    "<b>R</b>&nbsp;&nbsp;重置当前模式相机视角<br>"
    "<b>H</b>&nbsp;&nbsp;显示/隐藏本帮助<br>"
    "<b>[ / ]</b>&nbsp;&nbsp;减小 / 增大 双手间距<br>"
    "<b>P</b>&nbsp;&nbsp;打印当前相机参数 (固化用)<br>"
    "<b>方向键 / WASD</b>&nbsp;&nbsp;旋转相机 (方位角 / 仰角)<br>"
    "<b>Q / E</b> 或 <b>+ / -</b>&nbsp;&nbsp;缩放 (相机距离)<br><br>"
    "Tab1无需校准: 默认 auto 骨架解析 (SDK position有效则优先, 否则四元数FK)<br>"
    "Tab2左右手统一显示实际6通道映射；--ignore-revo2-calibration 会忽略保存校准并禁用校准写入<br>"
    "节点颜色: 绿=Well 黄=BadMag 灰=其它 &nbsp; 青=右手 橙=左手 &nbsp; 紫=指尖<br>"
    "只读, 不会驱动真手 (READ-ONLY)"
    "</div>")
