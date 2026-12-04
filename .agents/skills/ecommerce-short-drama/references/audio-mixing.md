# 音频同步、响度规范与零漂移三轨混音指南

本指南总结了多段短剧本地 FFmpeg 合成时必须严格遵守的四条音频工程规范。

## 规则 1：纯视频与纯音频分离母带（禁止带音轨 concat copy）
- 严禁把每镜混好 AAC 音频的 MP4 直接 `ffmpeg -f concat -c copy` 拼接——单镜哪怕差 0.08s~1.24s，多段累加后尾部必然错位好几秒。
- 正确做法：先逐镜导出无音轨纯 25fps 视频（`-an`），用 `ffprobe` 读取每镜真实视频流时长 `exact_dur`，再把每条对白按绝对时间轴 `cursor + offset` 或采样级 PCM 母带对齐，最后单次混音封装。

## 规则 2：绝对时间轴 `adelay` + 禁用 `dropout_transition`
- `adelay=<ms>|<ms>` 必须使用从全片 `0.000s` 起算的**绝对毫秒值**（前面所有已规范化视频片段真实时长之和 + 段内起点偏移）。
- `amix` 必须显式关闭默认 2 秒淡入，否则每句台词开头 2 秒会被吃掉：
  ```text
  amix=inputs=N:normalize=0:dropout_transition=0
  ```

## 规则 3：单句响度统一与主次分层
- **人声对白**：每条 TTS 先做 `loudnorm=I=-19:TP=-2:LRA=7`，再微调 `volume=-1dB`，保证不同角色（如少女声 vs 老年婆婆声）听感响度一致。
- **一次性点缀音效**（如猫叫“喵～”、门锁咔哒声）：不做 `loudnorm`，单独设 `volume=-12dB ~ -14dB`，避免盖过人声。
- **背景配乐 BGM**：`volume=-22dB`（或开启 Sidechain 人声闪避），片尾最后 2~3 秒平滑淡出 `afade=t=out`。
- **总轨母带响度**：混音后统一 `loudnorm=I=-16:TP=-1.5:LRA=11` 输出，符合抖音 / TikTok 播放标准。

## 规则 4：交付前必须通过 `scripts/check_mix.py` 质检
运行 `python3 scripts/check_mix.py manifest.json final.mp4 --json`，确认：
1. `ok == true`；
2. 音视频流时长差 `av_drift_sec < 0.15`；
3. 没有任何台词重叠（`overlaps` 为空）或超出片尾（`overrun_sec == 0`）；
4. 每句台词在其时间窗口内的峰值电平 `peak_db > -35 dB`（无静音丢字）。
