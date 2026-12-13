# ScanImageCrop 技术设计与实施规范 V1.0

> 状态：待开发；本文为 Codex 实施依据，合并 V0.1/V0.2 已确认需求。文中建议参数是初始值，不代表生产验证结果。不得将示例输出或测试桩当作真实推理结果。

## 1. 目标与边界

Windows x64 本地扫描件加工工具，利用扫描仪背景板颜色（RGB 223,232,237）检测纸张并裁剪、校正几何倾斜，再按 OCR 文本块多数方向旋转。批量执行、逐张复核、人工修正。图片通常小于 5 MB，均为静态单页文件。只扫描当前目录，不递归。输入目录只读；输出同名、同扩展名、同编码格式，不降低原始分辨率。拒绝自动操作或人工放弃修改时，必须逐字节复制原始文件，而非重新编码。自动裁剪和旋转作为整体提交；任一必要判断不可靠即全部拒绝。运行完全离线，不自动下载模型或上传数据。

非目标：PDF、动图、多页 TIFF、透视展开、内容修复、文字生成、图层编辑、云服务、数据库服务器。识别到不支持的多帧文件时明确报错，不静默丢页。

## 2. 技术栈与结构

- GUI：C#、WPF、MVVM，.NET 10 LTS Windows x64，自包含发布；可采用 CommunityToolkit.Mvvm。GUI 不加载 OCR 模型。
- CLI：Python 3.11 x64 为候选基线，OpenCV、NumPy、Pillow、PaddleOCR 3.x、兼容的 PaddlePaddle 本地推理运行时、sqlite3、logging。优先 CPU 可运行，GPU 为可选加速；不能假定任意 CUDA 版本兼容。
- 模型：PP-OCRv5_mobile_det（候选）、PP-LCNet_x1_0_textline_ori（候选）、PP-LCNet_x1_0_doc_ori（可选辅助）、PP-OCRv5_mobile_rec（可选识别辅助）。先完成 Windows 实机兼容性验证再锁定版本与模型文件 SHA256。Paddle 原生模型目录优先；不强制 GGUF，GGUF 不作为首版验收项。不得虚构 GGUF 转换或加载能力。
- 持久化：SQLite WAL + JSON 配置；CLI 独占业务数据库写入职责（独立 CLI 实例用 SQLite 事务及文件锁协调），GUI 经协议读取/操作。普通运行异常日志使用 LOG 文件。
- 打包：先验证 PyInstaller onedir 与 Paddle 原生 DLL、模型加载兼容；若失败采用嵌入式 Python 运行时加 CLI 启动器，仍须对外提供 ScanImageCrop.CLI.exe。禁止依赖用户全局 Python、网络或全局模型缓存。

```text
ScanImageCrop/                     # 源码仓库
├── README.md
├── docs/ScanImageCrop_技术方案.md
├── ScanImageCrop.sln
├── src/ScanImageCrop.Gui/
│   ├── Views/                    # MainWindow, SettingsWindow
│   ├── ViewModels/               # Main, Settings, FileItem, Log
│   ├── Services/                 # WorkerClient, Batch, FileCatalog, Preview, EditSession
│   ├── Interop/                  # JobObject, NativeProcessLauncher
│   └── Models/                   # DTO, settings, state
├── engine/
│   ├── pyproject.toml
│   ├── requirements.lock
│   └── scanimagecrop/
│       ├── __main__.py           # argparse, process, worker, doctor
│       ├── config.py
│       ├── protocol.py
│       ├── worker.py
│       ├── pipeline.py
│       ├── imaging/io.py
│       ├── imaging/background.py
│       ├── imaging/geometry.py
│       ├── imaging/render.py
│       ├── ocr/base.py
│       ├── ocr/paddle_backend.py
│       ├── ocr/orientation.py
│       ├── persistence/db.py
│       └── persistence/logging.py
├── tests/                       # Python 单元/集成；WPF 服务测试
├── scripts/                     # bootstrap, prepare-models, build, smoke-test
└── fixtures/                    # 合成测试图；禁止提交真实敏感档案
```

发布目录：ScanImageCrop.exe、ScanImageCrop.CLI.exe、runtime/、models/、config/settings.json、data/processing.db、cache/（preview、history、temp）、logs/、licenses/、README.md。所有路径以 GUI/CLI 共同的发布根目录为基准，不以当前工作目录为准；开发态通过显式 --app-root 指定。目录不可写时明确提示，禁止悄悄迁移到 AppData。安装目录解压即用；退出后可删除整个目录。模型授权和第三方许可证随包分发。

## 3. 配置契约

全局设置分 OCR、背景板、图形学、批处理、日志缓存五页；支持保存、取消、恢复默认、模型验证、原图取色、路径查看、清理。参数优先级为 CLI 显式参数 > settings.json > 内置默认值；批处理开始时冻结有效配置，模型参数变更后重启 Worker。配置保存使用临时文件+原子替换，schema_version=1；非法值明确报错，不静默修正。

```json
{
  "schema_version": 1,
  "ocr": {
    "backend": "paddle", "device": "cpu",
    "det_model_dir": "models/PP-OCRv5_mobile_det",
    "line_ori_model_dir": "models/PP-LCNet_x1_0_textline_ori",
    "doc_ori_model_dir": null, "rec_model_dir": null,
    "direction_ratio": 0.6, "min_valid_blocks": 3,
    "min_detection_score": 0.5, "min_orientation_score": 0.8,
    "min_valid_fraction": 0.5, "min_aspect_ratio": 1.5,
    "max_axis_deviation_deg": 15.0
  },
  "background": {
    "rgb": [223,232,237], "color_space": "lab", "delta_e": 20.0,
    "detect_max_side": 2048, "morph_kernel": 5,
    "min_page_ratio": 0.05, "min_rectangularity": 0.85,
    "min_boundary_support": 0.7, "max_secondary_ratio": 0.1,
    "min_background_ratio": 0.02
  },
  "geometry": {
    "padding_px": 5, "min_deskew_deg": 0.2,
    "max_deskew_deg": 15.0, "enable_deskew": true,
    "enable_direction": true, "jpeg_quality": 95,
    "max_decoded_pixels": 100000000
  },
  "batch": {"timeout_sec": 120, "startup_timeout_sec": 180,
    "cancel_grace_sec": 3, "existing_output": "skip", "log_view_limit": 2000},
  "history": {"max_steps": 10}
}
```

约束：ratio ∈ (0.5,1] 对方向阈值，其他占比 ∈ [0,1]；RGB 整数 0..255；Delta E 非负；核为奇数且 >=1；padding 非负；超时为正；JPEG 质量 1..100；内存像素上限为正；所有模型路径可绝对或相对，必须存在且适配后端。禁用方向或倾斜时仅跳过对应阶段，不视为低置信度；默认全部开启。无有效文本时默认拒绝，不用整页分类器绕过门槛。以上除已明确的 0.6、RGB、10步外均为建议初始值。

## 4. 自动处理算法

### 4.1 输入及坐标系统

读入前验证文件真实编码、单帧属性、尺寸及解码资源限制；支持 JPEG/JPG、PNG、TIFF/TIF、BMP、静态 WebP（依实际编解码能力验收）。扩展名大小写保留。EXIF Orientation 在解码逻辑中只应用一次；记录原始像素坐标到逻辑正向坐标的变换。输出编辑结果 EXIF Orientation 归一为 1，避免二次旋转。原图复制绝不改 EXIF。使用 Pillow 或等价保真 I/O，OpenCV 只做计算；16-bit、CMYK、带 alpha 等必须保留位深/通道与色彩语义，否则拒绝修改并复制原图，不能静默转换。原始 ICC/DPI 尽可能保留；90°/270°时交换非等轴 DPI，更新尺寸标签；不要原样写入失效的缩略图和方向元数据。日志记录无法保留的元数据。所有角度统一为图像坐标下顺时针正值；OpenCV getRotationMatrix2D 传相反符号。

### 4.2 背景板颜色分割

检测图最长边缩至 2048，保存精确 x/y 缩放比例。使用 float32 RGB/255 -> cv2.COLOR_RGB2Lab，L 为 0..100，a/b 为有符号值；基准 RGB 用同一转换。计算 CIE76：D=sqrt(sum((Lab-Lab_ref)^2))；D<=delta_e 为背景候选。不要对 OpenCV uint8 Lab 直接用同样的 Delta E 阈值。二值掩膜形态学操作仅用于检测，不用于改变原图像素。

```python
rgb = preview.astype('float32') / 255.0
lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2Lab)
ref = cv2.cvtColor(np.array([[cfg.rgb]], np.float32)/255,
                   cv2.COLOR_RGB2Lab)[0, 0]
mask = (np.linalg.norm(lab-ref, axis=2) <= cfg.delta_e).astype('uint8')
# 保守闭运算；必须保留原始 mask 用于独立边界验证
closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
num, labels = cv2.connectedComponents(closed, connectivity=4)
ids = set(np.concatenate([labels[0],labels[-1],labels[:,0],labels[:,-1]])) - {0}
external_bg = np.isin(labels, list(ids))
foreground = (~external_bg).astype('uint8')
```

只将边界连通的背景候选作为外部背景；纸张内部相似色不得挖空。用外轮廓/填充轮廓、面积筛选、minAreaRect 估计纸张；对候选四边采样，比较边缘内外背景响应及原始图梯度；检查是否触图边、是否存在显著第二候选、前景丢失、轮廓断裂、纸色与背景过近、背景覆盖太少。检测图上的轮廓不得直接作为最终裁剪坐标。

### 4.3 几何置信度与拒绝条件

不把启发式分数称为校准概率。记录 area_ratio=A_page/A_image、rectangularity=A_contour/A_min_rect、boundary_support=有效外侧背景且内侧为纸张或存在明确边缘的采样比例、secondary_ratio=A_second/A_first、background_ratio=A_external_bg/A_image。每边至少有足量采样且分别满足支持阈值，避免三边好一边坏。纸张与图像边界相接且无法可靠确定完整范围时拒绝；未找到背景/边界时拒绝；次候选明显时拒绝；外接矩形无法覆盖有效前景时拒绝。形态学导致的边界穿透用原掩膜与原始梯度核查，歧义拒绝。所有阈值必须可测、可记录。面积、矩形度、边缘支持、次候选和背景占比均通过才进入下一阶段。裁剪后被排除区域若有独立文字检测证据或可信前景，拒绝（边缘污点误拒绝可接受）。

### 4.4 几何校正

取 minAreaRect 四顶点，以实际边向量计算相对最近水平/垂直方向的偏角，而不是依赖不同 OpenCV 版本的 angle 定义。将水平/竖直边角折算到 [-45°,45°)，使用边长加权的稳健中位数，记录四边一致性。若 |偏角| > max_deskew_deg 或四边明显不一致，拒绝；低于 min_deskew_deg 不旋转。四边形只用于检测，不做透视拉伸。用仿射旋转扩展画布避免截断；将候选轮廓全部顶点变换后取包围框，加原始像素安全外扩，裁剪不得切入纸张；外扩超出图像时仅允许减少外扩而不切纸。若关闭倾斜校正，使用原轴对齐包围框。

OCR 在几何校正后的候选页面预览上执行；保存预览到原始逻辑坐标的逆变换。最终渲染将倾斜、裁剪、90°倍数变换组合或先一次仿射再无插值正交旋转，不重复有损编码。使用高质量插值，正交旋转用数组转置/翻转；背景填充使用匹配背景板颜色并保持色彩格式。严禁将缩小预览当结果。

### 4.5 OCR 文本方向统计（核心）

PaddleOCR 的文本行分类是 0/180 两类，不是四方向。整页模型虽为四类，但不能代替用户要求的逐块计数。使用独立检测与方向分类 API，禁止 pipeline 自动整页旋转、自动去畸变改变坐标；若实际 API 不支持所需字段，先在适配层验证，不可伪造置信度。

每个检测四边形只计一次：去重（如 IoU>0.8 的近重复保留高分），按长轴和四点确定无歧义的有向局部坐标。长轴主要水平时，令局部 +x 朝原图右方；主要竖直时，令 +x 朝原图下方。将四点按该局部坐标排序并透视采样为横向文本行输入（此操作只用于 OCR，不用于输出图像）。记录用于归一化的顺时针方向 base=0 或90。分类器若判断横向行已正向，flip=0；倒向 flip=180。适配层通过真实四方向旋转样例验证其标签含义后映射。

```python
# 示意；rectify_line 必须返回经测试的正向坐标基准
for poly in deduplicate(detections):
    if not valid_geometry(poly):
        record_invalid(poly, 'AMBIGUOUS_GEOMETRY'); continue
    line, base, inverse = rectify_line(poly, preview)
    label, score, raw = classifier.predict(line)
    save_raw(poly, base, label, score, raw)
    if score < cfg.min_orientation_score:
        continue
    direction = (base + map_label_to_flip(label)) % 360
    counts[direction] += 1
N = sum(counts.values())
if N < cfg.min_valid_blocks or N / max(1, eligible_count) < cfg.min_valid_fraction:
    return reject('INSUFFICIENT_TEXT_EVIDENCE')
dominant = max(counts, key=counts.get)
ratio = counts[dominant] / N
if ratio < cfg.direction_ratio:
    return reject('DIRECTION_RATIO_TOO_LOW')
correction_cw = (-dominant) % 360
```

检测分数存在时按阈值筛选；若模块未输出检测分数则记 null，并记录使用的检测内部阈值，不填造分数。有效文本块必须满足几何、方向分类置信度条件；eligible_count 为去重后通过基础检测筛选的块数（含几何/分类无效块），避免仅少量高分块通过投票。零有效块直接拒绝。方向占比按有效块数而非字符数、面积、权重计算，达到 0.6 即通过。竖排中文、方形印章、短文本、图纸混排无法仅凭长轴确定阅读方向；长宽比、近轴角度不合格的块排除，原生竖排识别存在明显冲突时拒绝。可选整页分类仅做一致性检查，高置信冲突拒绝；不参与计票。可选文字识别用于补充方向可靠性，不是首版强依赖。若 Paddle 对竖排和混排无法满足真实样本安全要求，保守拒绝，不能声称已完全解决。

### 4.6 提交与异常

```python
def process(req):
    task = db.begin(req, effective_config, model_identity)
    try:
        image = decode_and_validate(req.input)
        plan = detect_crop_and_deskew(image)
        if not plan.accepted: return commit_original(task, plan.reason)
        if cfg.enable_direction:
            ocr = infer_orientation(plan.preview)
            db.save_ocr(task, ocr.raw, ocr.blocks, ocr.counts)
            if not ocr.accepted: return commit_original(task, ocr.reason)
        else: ocr = disabled_orientation()
        result = render_once(image, plan, ocr.correction)
        return commit_edited(task, result)
    except Cancelled:
        return mark_cancelled(task)
    except Exception as exc:
        log_exception(task, exc)
        return try_copy_original_as_error(task, exc)
```

每次写出先创建目标目录内独占临时文件（保留编码扩展名），flush/fsync、重新验证可解码及格式、原子替换；复制原图可使用 shutil.copyfile/copy2 并校验 SHA256；源文件在处理期间变化则中止并记录，不覆盖输出。失败后可尝试复制原图，但状态仍为 error；若复制失败明确标记 output_committed=false，不能声称成功。取消不提交新结果；已有结果保留。提交阶段定义为不可取消的短临界区，取消已提交的任务返回真实状态。输入与输出路径 canonicalize，拒绝同目录、同文件、硬链接/重解析点导致的源覆盖；拒绝遍历路径，输出必须是目标目录下同名文件。若输出目录内有额外文件，不自动删除。

文件系统与 SQLite 不存在跨资源原子事务：先记录 prepared（含临时文件/预期哈希），再替换，最后记录 committed；崩溃重启核对目标哈希和任务状态，无法确认标记待复核。禁止把未确认的记录自动算成功。SQLite 无法写入时不开始自动修改，尽量保留原图与异常日志。

## 5. CLI 契约与 Worker 生命周期

### 5.1 命令入口

```powershell
ScanImageCrop.CLI.exe doctor
ScanImageCrop.CLI.exe process --input "D:\raw\0001.tif" --output "D:\result\0001.tif"
ScanImageCrop.CLI.exe process --input "D:\raw\0001.tif" --output "D:\result\0001.tif" --direction-threshold 0.6 --background-rgb 223,232,237 --background-tolerance 20 --crop-padding 5 --device cpu --existing-output overwrite
ScanImageCrop.CLI.exe worker --protocol ndjson --parent-pid 1234
```

`doctor` 检查运行时、模型目录、配置、数据库可写性、实际推理 smoke test 与离线状态；失败给出诊断而不是尝试联网。process 支持 --config、--app-root、--det-model-dir、--line-ori-model-dir、--doc-ori-model-dir、--device、--direction-threshold、--background-rgb、--background-tolerance、--crop-padding、--no-deskew、--no-direction、--existing-output、--set dotted.key=JSON 等覆盖方式。完整配置可用 --help 查看。独立调用默认 stdout 只输出最终 JSON；--events 可输出 NDJSON。退出码 0=已编辑/无需变换，10=拒绝并成功复制，11=跳过已有结果，20=处理异常（即使原图复制成功），21=参数或启动错误，22=取消。结果包含 task_id、status、reason_code、output_action、output_committed、elapsed_ms、有效参数与摘要。

### 5.2 NDJSON v1

UTF-8，每行一个 JSON 对象，禁止换行未转义；stdout 专用协议，模型普通输出重定向到 stderr/日志（包括 native DLL 输出，打包实测）。每条事件即时 flush，GUI 异步同时读取 stdout/stderr；记录协议非法行并终止失效 Worker。所有消息含 v=1；任务 ID 全局唯一，事件带 seq、ISO8601 时间和 elapsed_ms；未识别命令返回明确错误。一次只运行一个图像任务，接收线程独立于推理线程，允许取消与退出。

```jsonl
{"v":1,"action":"process","task_id":"t-001","batch_id":"b-001","input":"D:/raw/0001.tif","output":"D:/result/0001.tif","overrides":{"ocr.direction_ratio":0.6},"existing_output":"overwrite"}
{"v":1,"action":"cancel","task_id":"t-001"}
{"v":1,"action":"shutdown"}
```

示例事件（实际事件均附 time、seq；以下为接口示意）：

```jsonl
{"v":1,"event":"ready","worker_id":"w-001","model_loaded":true}
{"v":1,"event":"log","task_id":"t-001","level":"INFO","stage":"crop","message":"纸张轮廓检测","data":{"area_ratio":0.782,"deskew_cw":6.02}}
{"v":1,"event":"log","task_id":"t-001","level":"WARN","stage":"ocr","message":"主方向占比不足","data":{"direction_ratio":0.54,"threshold":0.6}}
{"v":1,"event":"result","task_id":"t-001","status":"rejected","reason_code":"DIRECTION_RATIO_TOO_LOW","output_action":"copy_original","output_committed":true,"elapsed_ms":1820}
```

事件：ready、log、progress（stage+可选百分比，不伪造推理内部进度）、result、error（非终态诊断）、heartbeat、shutdown_ack。每个已接收任务仅有一个终态 result（含 cancelled/error）；进程崩溃由 GUI 标记 interrupted，不伪造 CLI result。Worker 还支持 query_tasks、manual_save、copy_original、clear_data、begin_batch、end_batch，均使用 request_id 回应；人工编辑的几何操作可由 GUI 生成计划交 CLI 执行保存，保证同一编码与日志规则。手工操作不得运行 OCR。

### 5.3 Windows 进程安全

GUI 启动后创建一个常驻 Worker，可延迟至首次模型验证/批处理；模型只初始化一次，任务结束后仍驻留。推荐 Windows 10/11 使用 STARTUPINFOEX + PROC_THREAD_ATTRIBUTE_JOB_LIST 在 CreateProcessW 创建时即加入 Job Object，避免先创建再加入的崩溃窗口。GUI 持有唯一不可继承 Job handle；设置 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE；不允许 breakaway。标准管道句柄通过明确 handle list 继承；Job handle 不继承。若创建或绑定失败，禁止不受监管地运行 Worker，显示错误。备用的 CREATE_SUSPENDED + AssignProcessToJobObject 存在创建后绑定前的窗口，不能作为严格无孤儿的默认方案。Worker 辅助监测父进程句柄和 stdin EOF，不仅比较 PID（PID 可复用）；独立 process 模式不需要 GUI 监控。GUI 单实例锁按发布根目录建立，避免并行实例清理或互相覆盖。

正常退出：停止派发任务 -> cancel -> shutdown -> 有限等待 -> TerminateJobObject/关闭句柄 -> 释放管道。停止批处理：立即停止派发；若当前任务无法协作取消，在 grace 秒后终止整个 Job 并重建 Worker；已提交结果不撤销。任务超时同理；区分心跳存在与推理卡死，使用每任务墙钟硬超时。GUI 关闭、崩溃、任务管理器结束均需实机测试整个子进程树被回收。重启后先执行 prepared 状态恢复与清理过期临时文件。模型变更等待当前任务结束后重新加载，不在任务中热切换。

## 6. GUI 设计

```text
┌ ScanImageCrop ───────────────────────────────────────────┐
│ 文件 | 编辑 | 批处理 | 全局设置 | 帮助                    │
│ 原始文件夹 [..................................] [浏览]   │
│ 结果文件夹 [..................................] [浏览]   │
│ 开始 停止 | 裁剪 左旋 右旋 任意角 | 撤回 重做 保存 使用原图 │
├ 文件列表 ──┬────── 原始图片 ──────┬────── 结果图片 ──────┤
│ 搜索/筛选  │                     │                     │
│ 0001.tif ✓ │     只读预览        │    可编辑预览        │
│ 0002.tif ! │                     │                     │
│ 0003.jpg … │                     │                     │
├────────────┴─────────────────────┴─────────────────────┤
│ 实时工作日志 [自动滚动] [筛选] [清空显示] [折叠]          │
│ 10:23:01 INFO crop 0003.jpg 背景阈值=20                  │
│ 10:23:02 WARN ocr 主方向54% < 60%，拒绝操作               │
├────────────────────────────────────────────────────────┤
│ 3/1000 进度条 | 成功/拒绝/异常/跳过 | 耗时 | Worker 状态  │
└────────────────────────────────────────────────────────┘
```

主窗体可调整大小，左侧及底部使用 GridSplitter。列表虚拟化，自然文件名排序（2 在 10 前），非递归扫描支持的扩展名，忽略目录、临时文件及隐藏内部文件；用真实格式验证避免假扩展名。切换目录先检查未保存编辑、停止现有批处理。输出目录可以新建，但禁止与源目录同一真实路径。原始与结果同名配对；历史数据库记录和结果存在性/哈希不一致时标记外部修改或待核验，不假定已成功。

上下方向键切换文件（文本输入框、裁剪操作时不抢占）；批处理自动选中当前文件并滚动定位，完成后立即刷新其右侧；批处理期间禁用路径变更、人工保存和放弃修改，避免并发覆盖，允许浏览日志；停止后人工复核。左右预览支持缩放、拖动、适应窗口、1:1、可选联动。结果不存在时显示原图工作副本并标注未生成。异步解码，释放文件句柄；对当前与相邻图片有限预加载，内存按解码像素字节量管理，不以压缩文件大小估算。避免过时异步预览覆盖当前选择。

人工编辑：矩形框选裁剪、90°左/右旋、任意角旋转（扩展画布）、撤回/重做、保存、使用原图。编辑坐标由屏幕逆变换至全分辨率图像坐标；历史保存几何操作计划与必要基准，当前会话最多10个可撤回动作；新动作清空 redo；切换前未保存提示保存/放弃未保存动作/取消切换，区别于工具栏“放弃修改（使用原图）”。建议快捷键 Ctrl+Z、Ctrl+Y、Ctrl+S。保存以当前会话初始图片为不可变基准（需要保留临时副本或从原始图重建已有变换），尽量合成变换，只编码一次；会话关闭释放历史缓存。用户点击使用原图时确认覆盖已有编辑，调用 copy_original，逐字节复制源文件、清空历史、刷新状态、持久化记录。人工修改结果允许再次编辑。

文件状态：pending、processing、edited、unchanged（已可靠判断无需变换）、rejected（已复制原图）、manual_original、manual_edited、skipped、error、cancelled、interrupted、external_modified。拒绝与异常分开统计；失败复制不可算输出成功；可筛选拒绝/异常；批处理默认跳过已存在结果，可显式覆盖，不静默重做人工结果。批处理计数以实际终态计算。结束报告列出未生成文件，绝不承诺磁盘故障下文件数量必然相等。

实时日志：时间（本地显示）、级别、文件、阶段、实际参数、拒绝原因、当前耗时；总耗时用单调时钟计算，支持自动滚动、复制、级别筛选、折叠、调整高度、清空显示；最近2000条（可配置），完整模型数据不依赖 UI。日志必须在阶段发生时流式发出；UI Dispatcher 批量更新，禁止阻塞推理或界面。

## 7. 持久化与可追溯性

SQLite 存在 data/processing.db，首次启动迁移 schema，foreign_keys=ON、WAL、busy_timeout；事务短小，写入线程串行化，使用参数化 SQL。所有时间保存带时区的 ISO8601 UTC，耗时用 monotonic。建议最小 DDL：

```sql
CREATE TABLE batch_task (
 id TEXT PRIMARY KEY, input_dir TEXT NOT NULL, output_dir TEXT NOT NULL,
 config_json TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL
);
CREATE TABLE image_task (
 id TEXT PRIMARY KEY, batch_id TEXT REFERENCES batch_task(id),
 input_path TEXT NOT NULL, output_path TEXT NOT NULL, input_sha256 TEXT,
 output_sha256 TEXT, config_json TEXT NOT NULL, model_identity_json TEXT,
 status TEXT NOT NULL, reason_code TEXT, reason_detail TEXT,
 output_action TEXT, output_committed INTEGER NOT NULL DEFAULT 0,
 temp_path TEXT, expected_sha256 TEXT, started_at TEXT NOT NULL,
 ended_at TEXT, elapsed_ms INTEGER, parent_task_id TEXT REFERENCES image_task(id)
);
CREATE TABLE ocr_result (
 id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES image_task(id),
 stage TEXT NOT NULL, raw_json TEXT NOT NULL, normalized_json TEXT,
 created_at TEXT NOT NULL
);
CREATE TABLE crop_result (
 task_id TEXT PRIMARY KEY REFERENCES image_task(id), metrics_json TEXT NOT NULL,
 polygon_json TEXT, transform_json TEXT, accepted INTEGER NOT NULL
);
CREATE TABLE rotation_result (
 task_id TEXT PRIMARY KEY REFERENCES image_task(id), counts_json TEXT NOT NULL,
 valid_count INTEGER NOT NULL, eligible_count INTEGER NOT NULL,
 dominant_deg INTEGER, ratio REAL, threshold REAL NOT NULL,
 correction_cw REAL, accepted INTEGER NOT NULL
);
CREATE TABLE manual_edit (
 id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES image_task(id),
 action TEXT NOT NULL, operations_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE task_event (
 id INTEGER PRIMARY KEY, task_id TEXT REFERENCES image_task(id),
 time_utc TEXT NOT NULL, level TEXT NOT NULL, stage TEXT NOT NULL,
 message TEXT NOT NULL, data_json TEXT
);
CREATE INDEX ix_task_input ON image_task(input_path, started_at);
CREATE INDEX ix_ocr_task ON ocr_result(task_id);
CREATE INDEX ix_event_task ON task_event(task_id, id);
```

模型每次实际返回后尽快持久化原始结构化输出（包括坐标、标签、分数、文字内容若运行识别、方向分类原始响应），保留拒绝与异常前已获得的推理记录；NumPy 数组转 JSON 数组、非有限数值明确编码，不能用摘要替代原始输出。无需把原始图片像素重复存入日志；若 API 返回图像中间件，记录其形状与关联信息，保留实际预测数据。记录模型名称、版本、文件哈希、后端版本、设备、有效参数与坐标变换。运行崩溃可能导致尚未返回或尚未落盘的输出丢失，明确记录 interrupted，禁止补造输出。每次重跑新建记录。普通 LOG 存 logs/ 按日分文件，包含异常堆栈与 task_id，不必重复全部 OCR 文本。所有日志视为敏感本地数据，不上传。

缓存和日志设置显示绝对路径、占用大小、打开目录、分别清理。清空缓存不得删模型、数据库、原始/结果图片；清理 LOG 不影响 SQLite；清理长期数据库需单独二次确认，提示不可恢复且影响结果状态追溯，关闭/协调写入者、事务清理并按需 checkpoint/VACUUM。不得在任务运行或编辑历史依赖缓存时清理；清理范围仅发布根目录白名单，不跟随符号链接。崩溃恢复仅删除经验证属于本软件的未引用临时文件。

## 8. 开发与验收计划（Codex 执行顺序）

P0-1：建立仓库、锁定依赖、模型兼容性 spike；实现 doctor、离线模型目录加载、真实模型四方向样例验证。记录 Windows/CPU/GPU 实际测试版本。若模型无法部署，不用模拟推理冒充完成；提供明确阻塞和可复现日志。

P0-2：实现配置、单页图像 I/O、Lab 背景算法、轮廓置信度、坐标和变换、原子提交/原图复制；使用合成样本单测。

P0-3：实现 OCR adapter、四向计票、低置信拒绝、SQLite 全量日志、CLI process、worker 协议、恢复和取消。禁止默认联网。

P0-4：实现 WPF GUI、Job Object 安全启动、目录与预览、批处理与日志、人工编辑、设置与清理。所有自动处理统一走 CLI，禁止 GUI 复制一套自动算法。

P0-5：打包、离线 Windows 验收；更新 README 实际构建命令、模型准备步骤、版本、已知限制。提供 build/smoke 脚本和测试报告。

P1（不阻塞核心）：可选 GPU 配置、整页方向一致性辅助、日志导出、联动预览优化、样本驱动参数标定工具。不能以 P1 名义跳过用户明确要求的人工编辑、实时日志和清理。

### 必测矩阵

| 类别 | 场景与通过标准 |
|---|---|
| 背景 | RGB 精确及偏差、内部背景同色插图、阴影、无背景、纸张触边、多个页面、边缘污点；不可靠时原图 SHA256 一致 |
| 几何 | 0、±0.2、±3、±10、超限角；旋转符号正确、完整纸边、输出不使用缩小图、无透视拉伸 |
| OCR | 同一横排文字页面旋转0/90/180/270；混排、竖排、零块、低分、重复框、3/5=0.6 通过、低于0.6拒绝；真实模型集成测试不得被 mock 替代 |
| 文件 | 中文/空格路径、不同扩展名大小写、单页 TIFF、JPEG EXIF、ICC/DPI、16-bit、格式不匹配、多页文件、目标同源、目标已存在、磁盘满、源修改 |
| 人工 | 框选在缩放平移下准确；10步撤回/重做、新编辑清空 redo；放弃修改与原图哈希相同；切换未保存提示 |
| 进程 | GUI 正常退出、强杀、启动期间崩溃、模型卡死、停止、Worker 崩溃、管道断开；无关联孤儿进程、无损坏输出、可重启 |
| 日志 | 阶段实时到达、拒绝理由及参数、原始预测可查询；拒绝非异常；重复处理保留全部记录；清理三类数据隔离 |
| 恢复 | prepared 前后强杀、输出替换前后强杀、SQLite 锁/写入失败；恢复后状态真实，不覆盖原始文件 |
| 离线 | 无网络且无系统 Python/开发环境的 Windows 测试机运行；模型缺失只报错不下载；业务数据写入发布根目录 |
| 性能 | 代表性 100/1000 张批量压测；模型加载一次，记录吞吐、P50/P95、峰值内存、日志响应；无实测前不承诺速度 |

合成测试验证确定性算法；真实样本按纸色、扫描仪、图纸、正文、混排、方向分层，人工标注正确边界和方向，统计自动通过率、错误裁剪率、错误旋转率及拒绝率。实际业务样本由用户在本地提供；不得把合成样本成绩当真实生产效果。验收样本中如发生内容截断应阻断发布并修正策略。无真实样本时只能声明工程功能通过、生产参数待标定。

## 9. 参考与已知决策

- PaddleOCR 文本行方向分类：https://www.paddleocr.ai/main/en/version3.x/module_usage/textline_orientation_classification.html
- PaddleOCR OCR pipeline：https://www.paddleocr.ai/latest/en/version3.x/pipeline_usage/OCR.html
- Windows Job Objects：https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
- 创建时加入 Job Object：https://devblogs.microsoft.com/oldnewthing/20230209-00/?p=107812

文档依据上述官方资料确定两类/四类方向区别及进程管理机制，但没有运行模型、编译 WPF 或验证扫描样本。WPF/.NET、Python、模型候选、CPU 优先、颜色距离算法、初始置信门槛、默认跳过已有输出、历史会话范围与 NDJSON 属于实施建议；Codex 应按 P0 spike 验证兼容性，必要变更记录到 docs/decisions.md，不得擅自放松原图保护、拒绝复制、离线和日志要求。
