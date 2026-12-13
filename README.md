# ScanImageCrop 2.1 离线人工复核版

Windows x64，WPF、常驻 Python Worker、本地 Qwen3-VL-4B 和 PaddleOCR。**实测有主体内容丢失，暂停默认批量发布。请逐页对照原件，特别检查表格边线、页码、图件、签章和批注。** 详见 [V2.1 验收记录](docs/V2.1验收记录.md)。

## 使用

1. 在可写的便携目录中打开 `ScanImageCrop.exe`，保留同目录的 DLL、engine、runtime、models、config 和 licenses。全局设置可分别编辑和恢复两套提示词，程序始终附加固定坐标及 JSON 规则。模型缺失时可浏览和人工编辑。程序不会联网下载模型。
2. 选择不同的原始和结果目录，点击“加载 / 刷新”。只读取当前目录，每本报告独立输出。默认跳过已有结果。选择 overwrite 会覆盖同名文件，包括人工保存的结果。
3. 批处理时逐页执行两次独立的单图请求，复用一份模型。初裁去除扫描环境，二裁仅排除可安全分离的邻页。关闭二裁时只执行初裁。停止按钮可中断任务，已提交结果保留。
4. 左栏可分别显示红色初裁框 B1、绿色主体框 B、黄色输出框 E。三框可能重合。右栏显示实际输出。左侧候选框不代表已提交。二裁不确定时保留初裁并标记待复核。初裁拒绝或启用的 OCR 证据不足时逐字节复制原图。用“仅看待复核”筛选自动标记，人工复核结论另存。
5. 上下键翻页，滚轮缩放，拖动平移。“裁剪”在右图操作。“从原图框选”可直接在左侧重选，覆盖当前编辑起点。正角度为顺时针。Ctrl+Z、Ctrl+Y、Ctrl+S 分别撤回、重做、保存，最多 10 步。“使用原图”经确认后用原始文件的逐字节副本覆盖结果。
6. “详情”查看分阶段信息，“复核”保存人工判断，“导出清单”导出当前筛选范围内的已记录任务。未标记待复核的页面仍可能误裁。请先核对，后归档。

## 处理与数据

- 仅在读取时归一化 EXIF。所有框采用逻辑原图半开区间。初裁全幅仍会二裁。KEEP、关闭或回退时 B 和 E 都等于 B1。CROP 仅对改变的边按主体尺寸向外取整，默认 1%，限定在 B1 内。
- OCR 只读 B。默认最少 3 个有效块，有效比例至少 50%，主方向占比至少 60%。方向和小角度纠偏可独立关闭。按 E 从原图一次裁剪、纠偏和正交旋转，校验后同卷原子提交。无变换时直接复制原件。
- 支持 JPEG、PNG、BMP、单页 TIFF、静态 WebP。多帧、损坏或编码不符的输入报错。无法保证位深或通道保真时不自动编辑。变换后的 JPEG 需要重新编码。
- 程序设置 `config/settings.json` 和数据库 `data/processing.db` 各自升级至版本 4。首次升级前保留原文件备份。旧定位模式、专用几何阈值、提示词和像素外扩退出运行配置，旧背景 RGB 仅用于旋转画布。显式指定的外部配置只读，按需在内存转换。
- 每张自动任务的阶段图仅用于推理，保存在 `cache/tasks/<uuid>`，结束时清理。清理失败记录 CACHE_CLEANUP_PENDING，下次启动仅回收可验证且未锁定的任务目录。SQLite 保存阶段耗时、提示词哈希、模型响应、坐标、OCR 统计和编辑历史。日志、数据库和备份可能含敏感信息，均留在本机。
- 本地模型文件为 Qwen3-VL-4B-Instruct-Q4_K_M.gguf、mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf。检测和行方向模型目录为 PP-OCRv5_mobile_det、PP-LCNet_x1_0_textline_ori，需要各自的 inference.json、inference.pdiparams 和 inference.yml。视觉后端 llama.cpp CUDA0，OCR 为 Paddle Inference CPU。

## 便携版命令

在便携目录运行 PowerShell。完整 doctor 会强制验证两阶段定位及 OCR。单图命令的显式参数优先于设置和内置值。

```powershell
.\ScanImageCrop.CLI.exe doctor
.\ScanImageCrop.CLI.exe doctor --part ocr
.\ScanImageCrop.CLI.exe doctor --part vlm
.\ScanImageCrop.CLI.exe process --input "D:\raw\0001.jpg" --output "D:\out\0001.jpg" --stage2-padding-percent 1
.\ScanImageCrop.CLI.exe process --input "D:\raw\0001.jpg" --output "D:\first\0001.jpg" --no-stage2
.\ScanImageCrop.CLI.exe worker --protocol ndjson
.\ScanImageCrop.CLI.exe --help
```

单图标准输出为 UTF-8 JSON，增加 `--events` 产生 NDJSON v1。退出码 0 表示已处理，仍需检查 `needs_review`、`review_reasons` 和 `output_committed`。10 表示拒绝并复制原件，11 跳过，20 执行异常，21 配置或启动失败，22 取消。旧模式、背景、像素外扩和保留标注图参数返回 21。二裁外扩可设整数 0 至 5。单次模型请求超时使用 batch.timeout_sec，整页预算为三倍，GUI 另为终态留出 15 秒。

## 源码验证

使用 .NET 10 SDK、PowerShell 7 和现有离线运行时。开发环境初始化脚本为 scripts/bootstrap.ps1。模型需预先备齐。完整构建输出到 dist/ScanImageCrop，已有运行时与模型时可追加 -CodeOnly。进程回收测试仅结束它自己启动的隐藏测试实例。

```powershell
.\scripts\prepare-models.ps1
.\scripts\build.ps1
.\scripts\smoke-test.ps1
.\scripts\test-job.ps1
.\runtime\python\python.exe -X utf8 tests/stress.py
.\runtime\python\python.exe -X utf8 tests/benchmark.py experiments/new-comparison
.\runtime\python\python.exe -X utf8 tests/report.py experiments/new-comparison/v21
.\runtime\python\python.exe -X utf8 tests/stability.py experiments/new-repeat experiments/v2-4b-144/hybrid/predictions.jsonl
```

实验命令使用新目录、独立数据库和实际原图，不覆盖既有结果。对照时从同一任务的 B1 和 E 还原区域。稳定性脚本仅在测试中读取与原件哈希匹配的历史初裁框。常规任务不会复用历史预测。发布脚本 scripts/package.py 排除工作站缓存、日志、数据库、样本和个人配置，当前验收未通过，未发布 2.1 分发包。
