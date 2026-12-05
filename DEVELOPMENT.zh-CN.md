# LifePanel 中文开发指南

本文按中文版演示的操作顺序组织，源码链接指向当前分支。板端入口 `main()` 创建桌面助手、近期要点和长期记录，启动面板进程，并在进入实时探索时把同一份记忆和家庭服务交给新会话。[应用入口](native/main.py#L69) · [共享对象的创建](native/main.py#L94)

## 1. 桌面对话 · 点小龙虾，说出时间限制

在「我的档案」点一下小龙虾，或用唤醒词叫它，再说「今晚要修蓝色收音机，只有二十五分钟」。可以分别观察收音动效、语音答复和文字气泡。

1. **从触控或唤醒进入。** `Panel.touch_sample()` 区分拖动和短点。桌面短点会按当前状态发送 `talk` 或 `stop`。语音唤醒由 `wake_monitor()` 写入触发标记。两种输入都由 `DesktopAssistant.run()` 接收，随后调用 `voice()`。[桌宠触控](native/panel.py#L785) · [唤醒词监听](native/wake_words.py#L235) · [桌面事件循环](native/desktop.py#L517)
2. **建立会话。** `DesktopAssistant.voice_once()` 装入档案、状态、近期要点和可用工具，启动后台 O5 Harness。要改桌面的连接、停止或重连行为，从这个函数入手。[桌面会话](native/desktop.py#L697)
3. **呈现回复。** 会话从 `AudioRelay` 读取字幕和听说状态，面板的 `desktop_overlay()` 绘制小龙虾、状态和气泡。能听到答复却看不到文字时，先看字幕有没有传到面板，再看绘制逻辑。[接收字幕](native/desktop.py#L753) · [绘制桌宠与气泡](native/panel.py#L369)

## 2. 实时探索 · 边看边聊，再回桌面辨色

| 演示操作 | 从哪里跟代码 |
| --- | --- |
| 点「开始纯语音」或「打开相机并开始对话」 | `Panel.explore()` 提供 `audio`、`video` 两个入口。主进程从面板退出码读出选择，暂停桌面助手，为探索建立独立的 Harness 会话，结束探索后恢复桌面助手。[两个按钮](native/panel.py#L743) · [返回模式](native/panel.py#L1111) · [暂停与切换](native/main.py#L106) · [退出与恢复](native/main.py#L170) |
| 在探索中对着镜头提问 | `build_config()` 设置取景尺寸和发送帧率上限（12 fps）。`prepare_harness()` 接入摄像头采集和显示脚本。采集端决定模型收到的画面，显示端负责用户在屏幕上看到的桌宠和字幕。纯语音模式有单独的会话界面。[视频参数](native/explore.py#L175) · [装配 Harness](native/video_runtime.py#L17) · [连续采帧](native/video_camera.py#L10) · [视频显示](native/video_worm.py#L55) · [纯语音界面](native/live_view.py#L44) |
| 回桌面问「帮我看看这是什么颜色」 | 模型调用 `use_desktop_camera`，`DesktopAssistant.camera_tool()` 将 `snapshot` 请求入队。`DesktopAssistant.snapshot()` 调用 `capture()` 取一张 JPEG，再由 `describe()` 识别，最后调用 `say()` 播报。绿色色卡的演示走这条单帧路径。[相机工具](native/life_memory.py#L246) · [请求入队](native/desktop.py#L478) · [取景与播报](native/desktop.py#L678) · [采集 JPEG](native/desk_media.py#L166) · [图像识别](native/desk_media.py#L147) |

## 3. 跨模式记忆 · 追问「刚才我要修什么，有多少时间？」

桌面与探索分别建立会话。让它们接上同一句话的是板端保存的对话要点。用「蓝色收音机、二十五分钟」排查时，依次看写入、注入和查回。

1. **写入。** `build_config()` 提示模型在用户说出新事实或限制时调用 `remember_recent_context`。工具把文字要点交给 `RecentContext.remember()`，写入板端运行目录的 SQLite。每条有效一小时，设备重启会清空这个窗口。[保存规则](native/explore.py#L99) · [工具定义](native/life_memory.py#L219) · [存储位置与有效期](native/recent_context.py#L9) · [写入实现](native/recent_context.py#L37)
2. **注入和查回。** 桌面和探索建会话时，各取最多 8 条有效要点、4 条长期记录，连同个人档案和当前状态传给 `build_config()`。追问上一轮内容时，模型可调用 `get_recent_context`，由 `RecentContext.recent()` 过滤过期项并查询。[桌面注入](native/desktop.py#L712) · [探索注入](native/main.py#L133) · [共用上下文](native/explore.py#L68) · [查回工具](native/life_memory.py#L222) · [查询实现](native/recent_context.py#L62)
3. **在界面核对。** 「个人记忆」显示近期要点。如果页面已有收音机和时间限制，下一处就看探索会话的注入与查回。「已归档」读取 `LifeMemory` 中明确要求长期保存的饮食和活动，分别标记计划与已完成。「生活时间线」展示预置演示事件。[个人记忆页](native/panel.py#L592) · [长期记录写入](native/life_memory.py#L47) · [已归档页](native/panel.py#L614) · [演示时间线](native/panel.py#L635)

## 4. 家庭代问 · 问「爸妈周六什么时候方便视频？」

1. **从语音到两项任务。** 桌面和探索共用 `ask_family_agent`。模型传入 `parents` 后，板端 `FamilyLink.submit()` 先建立一个提问编号 `request_id`，再分别为爸爸和妈妈提交任务。桌面随即返回，探索最多等待 4.5 秒。用户稍后问「回了吗」时，`get_family_reply` 可按编号查回原问题；只传 `parents` 时读取最近一次合问爸妈的记录，省略参数时读取最近一次提问。[家庭意图规则](native/explore.py#L113) · [工具定义](native/life_memory.py#L228) · [提交与查询处理](native/life_memory.py#L129) · [按家人拆分](native/desktop.py#L208)
2. **从板端到电脑。** 实连时，板端 `FamilyLink.run()` 向电脑桥接服务提交任务并轮询结果。电脑端 `FamilyBridge.run()` 先让个人 Agent 转达用户的问题，再向相应家人 Agent 取答复。三个 Agent 的工作区和 Gateway 由 `openclaw_runtime.launch()` 创建和启动。[板端提交与轮询](native/desktop.py#L354) · [电脑端转达与取答](family_bridge.py#L88) · [Gateway 启动](openclaw_runtime.py#L25) · [实机连接说明](OPENCLAW.md)
3. **查看回信。** 演示中，示例爸爸回复周六上午方便，示例妈妈回复下午三点以后方便。进「家庭 → 代问记录」可查看每个任务的问题、状态和答复，桌面也会播报待转达的回信。旁边「家庭群」的滚动消息来自预置示例。启用板端示例模式时，代问答复也有独立的生成函数。代问记录按条显示「本机示例」或「OpenClaw」。连接切换时，仍在等待的旧任务会标记为失败并停止重试。恢复 OpenClaw 后重新提问会创建新的真实任务。[代问记录](native/panel.py#L690) · [桌面播报](native/desktop.py#L568) · [家庭群示例](native/desktop.py#L82) · [板端示例答复](native/desktop.py#L90) · [连接与回退判断](native/desktop.py#L154)
