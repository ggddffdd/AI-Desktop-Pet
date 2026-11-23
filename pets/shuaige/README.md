# shuaige（帅哥）桌宠素材

这是 `shuaige-desktop-pet.zip` 的运行时子集，保留了透明 GIF 和静态底图，去掉原始 30 帧 PNG、MP4 和缩略图以控制项目体积。

## 运行时文件

- `pet.png`：1600×1600 透明底图，GIF 不可用时作为静态回退
- `gif/idle.gif`：待机呼吸
- `gif/wave.gif`：挥手打招呼
- `gif/happy.gif`：点击开心
- `gif/sleep.gif`：睡觉
- `gif/think.gif`：思考

5 个 GIF 均为 320×320、15 帧、200ms/帧、透明循环。原始素材见下载包 `shuaige-desktop-pet.zip`。

## 在程序中的状态映射

| 窗口状态 | GIF |
| --- | --- |
| idle / hover / pressed | idle |
| wave | wave |
| happy / success | happy |
| thinking | think |
| sleep | sleep |

`wave` 在鼠标进入时播放约 3 秒；`sleep` 在连续 5 分钟无交互后进入，移动鼠标或点击会唤醒。SVG 桌宠不启用这两个额外状态。
