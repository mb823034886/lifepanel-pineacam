# LifePanel 松果 CAM

**LifePanel，你的人生面板。** 了解你，也了解你的家人。一个能陪你探索世界，也能帮你陪伴家人的 Personal Agent。

LifePanel 让松果 CAM 成为一位能用语音和镜头交流、能在不同模式间接着聊，并能替你了解家人近况的个人助手。

**LifePanel for PineaCAM is a personal assistant that speaks, sees on request, carries recent context across modes, and can ask family agents for updates.**

## 最新版 0.9.17

[发布说明](https://github.com/grant1edward/lifepanel-pineacam/releases/tag/v0.9.17) · [下载松果 CAM 安装包](https://github.com/grant1edward/lifepanel-pineacam/releases/download/v0.9.17/lifepanel_cam_v0.9.17.zip) · [历次发布](https://github.com/grant1edward/lifepanel-pineacam/releases)

[查看新版演示文稿](https://github.com/grant1edward/lifepanel-pineacam/releases/download/v0.9.17/LifePanel-PineaCAM-Pitch-v0.9.17.pdf) · [下载新版演示视频](https://github.com/grant1edward/lifepanel-pineacam/releases/download/v0.9.17/LifePanel-PineaCAM-Demo-v0.9.17.mp4)

- 首次打开可选简体中文或 English，支持双语语音导览，并可在设置或对话中切换语言。
- 桌面可用唤醒词或点按小龙虾开始对话。小龙虾用不同动效提示收音和回复，语音回复可伴随文字气泡。
- 中英文实时探索均显示实时取景。视频送帧量限制在约 12 帧每秒，探索期间释放桌面唤醒模型的内存，退出后恢复。播报缓冲按到达的音频时长调节。
- 真机已验证持续取景与 O5 音频返回。长句播报仍可能偶有停顿。

## OpenClaw 与参赛演示

LifePanel 已在真机上接入实际运行的 OpenClaw Gateway。松果 CAM 负责唤醒、触控、摄像头和播放，MiniCPM-O5 负责实时语音与视觉。电脑上的 OpenClaw Gateway 运行个人小龙虾、爸爸和妈妈三个 Agent。LifePanel 通过本地工具和桥接分派个人任务与家庭提问，推理使用松果已有的 MAP 设备授权。

[0.9.6 OpenClaw 预览版、参赛文稿与视频](https://github.com/grant1edward/lifepanel-pineacam/releases/tag/v0.9.6-openclaw) · [技术支持、启动方式与真机验证](OPENCLAW.md)

现场已确认家庭页显示「OpenClaw 已连接」，开口询问爸妈周六的安排也收到了答复。现阶段的家人角色使用示例资料；OpenClaw Gateway 通过 USB/SSH 跟松果连接。同行演示时请保留配套电脑和连接。

## 评委体验

1. 在 LifePanel 首页点悬浮小龙虾，对它说「今晚要修蓝色收音机，只有二十五分钟」。
2. 切到「实时探索」，问「刚才我说今晚要修什么，有多少时间？」。
3. 在纯语音或语音＋画面里问「我爸妈在做什么？」。进「家庭」查看滚动群聊和代问记录。
4. 回到桌面，把明显的物品放到镜头前，说「帮我看看这个是什么颜色」。设备按请求取景，回复显示为语音和文字。

桌面和实时探索使用同一份个人档案、生活记录和最近一小时要点。首次打开时可通过图文导览开始。档案支持在同一 Wi-Fi 下扫码导入文字版 PDF、DOCX 或文本文件。

家庭群默认使用预置示例近况和角色，生理趋势也是示例数据。真实家人 Agent 可通过授权的 OpenClaw 配对。腕戴设备接入及真实家庭长期使用仍待验证。

## 安装与构建

- 硬件使用松果 CAM，机上需有已绑定 MAP 的 MiniCPM-O Harness，并能访问互联网。实机验证使用预装的 Harness 1.1.3。
- 下载 [v0.9.17 安装包](https://github.com/grant1edward/lifepanel-pineacam/releases/download/v0.9.17/lifepanel_cam_v0.9.17.zip) 到电脑。按下方命令传给设备并安装，把 `BOARD_IP` 换成设备地址，在 `scp` 提示时使用该设备自己的 SSH 凭据。装好后从松果首页打开 LifePanel。
- 本地运行 `python build-package.py` 可重新构建 Maix App Store 格式的 ZIP。`native/demo.json` 已随源码提供。
- 要使用内置家庭示例，安装后在板上运行 `mkdir -p "$HOME/.local/state/lifepanel-cam"` 与 `touch "$HOME/.local/state/lifepanel-cam/desktop-family-demo"`。应用只在该标记存在、且尚无 `family-gateway.json` 时启用内置角色。

```sh
scp lifepanel_cam_v0.9.17.zip root@BOARD_IP:/tmp/
ssh root@BOARD_IP 'app_store_cli install /tmp/lifepanel_cam_v0.9.17.zip'
```

安装包 SHA-256 为 `f383118ee7b43f33d45a38fa874c067f54245da467697c2725b708bc39828c9f`。

## 实现

[中文开发指南](DEVELOPMENT.zh-CN.md) 按演示顺序列出桌面对话、实时探索、跨模式记忆和家庭代问的源码入口。

设备端界面、摄像头、唤醒与语音会话在 `native/`。MiniCPM-O5 负责实时交流和按需视觉识别。设备用本地工具读取个人档案与 SQLite 记录，并在会话中注入相关近况。最近要点有一小时滚动有效期，重启设备会清空该窗口。长期饮食和活动只在用户明确要求归档时写入。

`family_bridge.py` 可把设备的家庭问答交给事先配对的 OpenClaw Agent。桥接配置字段为 `gateway`、`gateway_token`、`bridge_token`、`owner_agent` 与 `agents`，角色键为 `mom` 和 `dad`。主机运行 `python family_bridge.py --config <本机配置文件>`。设备的 `$HOME/.local/state/lifepanel-cam/family-gateway.json` 使用 `url` 和 `token` 两个字段。桥接服务默认监听主机回环地址，可通过 SSH 反向隧道或设备可访问的 HTTPS 地址使用。只配置家人授权使用的 Agent。问答只转达相应的问题。

## 设备验证

- 桌面看图请求实际打开摄像头、取景、返回文字并播报。另用已知颜色测试图检查了颜色识别链路。
- 真机调用真实语音模型，在桌面写入近况，在另一场实时探索会话读取。视频探索调用爸爸、妈妈两位示例 Agent，并在会话内收到回复。
- 家庭群、滚动与「代问记录」均在板端渲染检查。

## 致谢

硬件与 Harness 来自 [OpenBMB 松果 CAM](https://openbmb.cn/docs/hardware/pineacam/introduction)。Molty 小龙虾图形来自 OpenClaw，许可证见 [`native/openclaw-license.txt`](native/openclaw-license.txt)。本地双语唤醒使用 [sherpa-onnx 双语关键词模型](native/wake-model/README.md)。随包提供的第三方 Python 组件在各自的 wheel 内附许可证。
