# V2 单图实验记录 · 2026-12-12

## 开发机配置

RTX 4060 Laptop 8 GB、驱动 621.14、Windows 10 x64、Python 3.14.10、Pillow 13.0.0。依据现有 4B GGUF 和开发机显存，单图实验采用 llama.cpp b13171 Windows CUDA 12.4。正式环境 8B Transformers 路线仍待验证。PaddleOCR-VL 文件没有参与本次推理，也没有用作经典模式的检测和方向分类器。

开发时补充 [Qwen 4B 官方视觉投影](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF/tree/main) 和 [llama.cpp b13171](https://github.com/ggml-org/llama.cpp/releases/tag/b13171)，校验下载文件 SHA256。运行时从本地加载，使用随机端口、随机密钥和 127.0.0.1，禁用下载与 Web UI。未在物理断网的干净系统验收。

| 文件 | SHA256 |
|---|---|
| 用户提供的 Qwen3-VL-4B-Instruct-Q4_K_M.gguf | d4dcd426bfba75752a312b266b80fec8136fbaca13c62d93b7ac41fa67f0492b |
| mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf | 30ba2c7dd3127a4561b6cba9d13d0f711c91bdb38742e2f56d73c8cb596bd06d |
| llama-b13171-bin-win-cuda-12.4-x64.zip | eeb76673d161f9711eccc069628d922ed2e21447f9204908a8b51c48bf07207b |
| cudart-llama-bin-win-cuda-12.4-x64.zip | 8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6 |

## 实测

使用整图，最长边 1536，最多 192 个新增 token，贪心解码。原始响应见 data/processing.db 的 vlm_result。模型原始输出与实际裁剪分开记录。以下路径相对项目根目录。

首轮 experiments/single-769b2e1ccc 使用技术方案 page_v1。合成图以白纸外边缘为真值。坐标采用左上含、右下不含的原图像素。

| 样张 | 期望框 | 预测框 | 期望顺时针角度 | 返回角度 |
|---|---|---|---:|---:|
| cw0 | 100,140,900,1260 | 97,135,903,1265 | 0 | 0 |
| cw90 | 140,100,1260,900 | 135,97,1265,903 | 90 | 0 |
| cw180 | 100,140,900,1260 | 94,137,906,1260 | 180 | 0 |
| cw270 | 140,100,1260,900 | 135,97,1265,903 | 270 | 0 |
| EXIF 6 归一后 | 100,140,900,1260 | 98,137,902,1263 | 0 | 0 |

5 张合成图的框都覆盖可见纸张，单边多留 0 到 6 像素。精确框匹配 0/5，四向校正 1/4。EXIF 样张单独计。严格匹配脚本返回 1。单独执行 process 重现 cw90 返回 0°。程序输出 edited 表示已生成待复核文件。

两组简化样本各取按文件名排序的首张 Z01_0001.jpg，分别写入不同目录。南江报告预测框为 [0,0,2151,3090]，南木达报告为 [0,0,2188,3045]。两张均返回 0°，推理分别耗时 2184 和 2181 毫秒。叠框预览中标题、印章或手写标记可见。缺少独立标注与留白容差，不计算合格率。所有样张处理前后源文件 SHA256 一致。

对照 experiments/single-b0bf116118 只调整提示词，去掉 0° 示例，先要求判断页顶位置并给出顺时针映射。仅跑同一组合成图。四向仍为 1/4，保留 page_v1 默认值。未启用 OCR 回退、边缘修正或自动重试。方向不可靠，不能无人值守使用。

## 验证边界

原图、EXIF 归一尺寸及传入服务的预览尺寸已记录。服务内部处理器的实际缩放尺寸和补边行为还未独立核实。缺少全格式保真验证、强杀后恢复、整批对照及正式部署测试。本次没有运行其余 142 张。

## V2.0 本机复核版

- 使用 llama.cpp b13171 和本地 Qwen3-VL-4B。原版 crop_v2 在 144 页中有 92 页照抄示例坐标，命中 PROMPT_EXAMPLE_ECHO 后拒绝处理。保留原版供对照。4B 默认配置使用 crop_v2_4b，以字段占位符替换数值示例。横竖图对照测试中两张图均不再复述示例。南江 Z01_0005 仍有误裁，必须人工复核。
- OCR 直接调用 Paddle Inference 3.2.2 CPU 版的 PP-OCRv5_mobile_det 和 PP-LCNet_x1_0_textline_ori，省去 PaddleOCR 高层 SDK 和 PaddleOCR-VL 的运行依赖。
- 便携运行时由 .NET CLI 启动内置 Python 3.11.9，未采用 PyInstaller。结果与限制见 V2验收记录.md。
