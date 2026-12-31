# 在连拍内比较局部锐度

[指标与加权公式](../design/sharpness.md) · [导出与元数据设计](../design/export.md) · [Reblur 决策](../design/decisions/001-reblur.md)

从同一份[区域请求](regions.md)读取每帧的整体和重点区域。所有 Direct 形状、部位并集和分割蒙版共用同一套锐度计算。评分只读取本地全分辨率 JPEG 或 8 位 PNG，逐帧处理，保留清单中的组号、帧号和文件名。默认返回 JSON。可同时另存带评分的全尺寸 JPEG 或 PNG，原片保持不变。

## 当前选片约定

比较同一连拍的整体、重点和各部位时，先看 **Tenengrad**，再用**拉普拉斯方差**辅助复核，注意噪声可能抬高分数。两者冲突或差异很小时，可抽查对应部位的原始像素。证据不足时保留并列。

**Reblur 仅用于实验**。`reblur_sharpness` 继续随 JSON 输出，不参与排序、投票、推荐或打破平局。此约定只影响结果解读，三项指标的计算方式和输出格式保持不变。

## 调用

在仓库根目录运行。下面的请求已经为两张实拍照片指定了对应区域。

```powershell
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request ..\archive\2026-12-30\sample_region_previews\region_request_0001.json
```

- 默认只将 JSON 写到标准输出。加 `-o ..\sample_scores\trial.json` 可以写入新文件，拒绝覆盖。所有请求帧都计算成功后才创建结果文件。
- `--list` 可指定其他清单，默认读取照片根目录下的 `burst_list.txt`。区域请求中的 `source` 可用于检查手改清单后的错位。
- 评分无需运行裁切或预览命令。换一组照片时，使用对应的组号和逐帧标框，沿用相同的部位 ID。

```python
from pathlib import Path
from ai_culling.manifest import read_bursts
from ai_culling.regions import read_region_request
from ai_culling.sharpness import score_burst

root = Path("../sample")
groups = read_bursts(Path("../archive/2026-12-30/sample-lists/burst_list.txt"))
request = read_region_request(Path("../archive/2026-12-30/sample_region_previews/region_request_0001.json"))
result = score_burst(root, groups, **request)
for frame in result["frames"]:
    print(frame["source"], frame["weighted_key_score"], frame["ranks"])
```

## 主体相似度与补切

标注前先查阅[适用题材](../spec/README.md)，区分完整主体和适合测锐度的范围。用同一帧的 `exclude` 从所有 General 和 Key 扣除独立运动部位，主体补切也使用扣除后的 General。排除区不参与评分，扣空的部位按缺失处理。详见[蒙版组合规则](regions.md#主体与锐度的范围)。

`score_sharpness` 默认在本次请求内复核主体。初分组时看全画面，这一步只看已经指定的 General 区域。两步只会拆组。主体阈值独立于初分阈值，初值暂取 0.80。

```powershell
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request ..\archive\2026-12-30\sample_region_previews\region_request_polygon_0001.json --min-subject-similarity 0.80 --refined-list ..\subject_review.txt
```

1. 每帧在本地读取一次原片窗口，同时提取主体小图和原始锐度指标。主体是扣除排除区后显式 General 区域的并集，保留相对位置和孔洞。支持所有 Direct 形状、`union` 和本地分割蒙版。越出 General 的 Key 像素仍参与整体锐度计算，但不扩大主体。
2. 默认按蒙版的最小外接矩形裁切。只有一个 General 且来自分割蒙版时，先沿横纵两轴分别取前景像素累计分布的 2% 至 98% 范围，再向四边各扩展该范围长边的 10%，限制在原外接矩形内。这样能减少零散像素和细桨叶漏分造成的对齐偏差。此窗口仅用于相似度，评分、轮廓和透明裁切继续使用扣除后的全部有效像素。等比例统一到长边 96 像素并居中，不旋转。先排除背景，再对灰度和蒙版分别做高斯模糊（11 × 11，标准差 1.5），用模糊后的蒙版覆盖率归一化灰度。间隙和孔洞中的背景不会渗入。矩形内选中的背景仍会参与比较。
3. 在水平和垂直各 ±3 像素内尝试平移。每次同时比较轮廓重合度 `shape`（按覆盖率计算交并比）和内部相似度 `content`（以重叠区域为权重，计算整体亮度和对比度、结构的 SSIM 项，结果限制到 0 至 1）。取两项中较低的值，再取所有位移的最高值作为 `score`，只用于分组。
4. 新照片与当前子组每一张都要高于阈值。若最低值不达标，从新照片起另开子组。原片上的测量值保持不变。三项汇总和每个部位均在子组内独立排名，部位归一化也只使用本子组的最高值。

`--min-subject-similarity` 可设为 0 至 1。`--no-subject-split` 或 Python 接口的 `min_subject_similarity=None` 跳过此步。请求中若有帧缺少显式 General，则整个请求沿用原有排名范围，`subject_split.missing_general` 列出缺失帧号。不会拿 Key 或全画面替代。

- 评分报告保留输入清单的组号和帧号。`subject_groups` 列出各子组的 `id`、`frame_ids` 和 `key_maxima`。有多个子组时顶层 `key_maxima` 为空。每帧的 `subject_group` 从 1 起算，首帧之后的 `subject_match` 记录入组前最低分、两项分值及参考帧号。新子组首帧的参考帧来自上一子组，可用于检查切分理由。
- 可选的 `--refined-list` 将原清单另存为新文件，只在本次请求新子组首帧前插入分界，保留所有照片和既有组界。若只标了部分照片，未标帧不参与比较。换用新清单后，请先核对新的组号、帧号及文件名，避免直接复用旧坐标请求。
- 实拍示例中，DSC_5513 和 DSC_5514 的主体相似度为 0.978。用旧清单对照 DSC_5469 和 DSC_5470，贴合机身的多边形得到 0.917，较宽的矩形得到 0.550。建议优先检查标注范围是否一致，再考虑调整阈值。

## 加权特征分与排名

评分图左上角的三行分别排序。前两行取整体和重点并集的原始 Tenengrad，第三行衡量各重点部位相对本组最佳表现的加权结果。三项都在本次请求的最终子组内比较，不改变清单顺序。

- 按[有效细节原则](../spec/general.md#有效细节原则)选取有稳定判别线索的部位。次要但有独立价值的特征可给较小的正权重，保留它对主体其他位置的取样。某帧失焦时保留可定位的原部位参与比较。按[信息独立性原则](../spec/general.md#信息独立性原则)检查同一局部的累计权重。加权特征分按 ID 计算，不会自动合并相似细节。
- Agent 在评分前[按拍摄意图分配权重](../spec/general.md#按拍摄意图分配权重)，整段一致。例如侧面识别照优先看编号，其次看徽标，驾驶舱辅助判断。写入 `"key_weights": {"number": 12, "emblem": 6, "cockpit": 2}` 后，三者分别占 60%、30%、10%。整数比例由 Agent 自定，例子只适用于这一拍摄意图。
- 权重须覆盖所有重点部位的 `region_id`，每项为有限非负数，至少一项为正。程序按总和归一化。省略时各重点部位等权。权重为零的部位照常测量，计算加权分时跳过。
- 每个部位的相对分为 `100 × 本帧该部位 Tenengrad / 本子组该部位最高 Tenengrad`。以归一化权重求加权平均，范围为 0 到 100。各部位的最佳帧可以不同，因此第一名未必达到 100。更换参评帧或权重后应重新比较，分数不能跨组使用。
- 本帧缺少任一正权重部位时，加权分留空，其他部位权重不变。没有重点部位，或任一正权重部位的组内最高值为零时，也无法计算加权分。前两项仍按各自有效帧排名。
- 各项按未舍入的分数降序排列，相同值并列，如 1、1、3。图上保留两位小数。`已评 2/20 张` 表示整组 20 张中本次评了两张，`#1/2` 表示这一项在两张有效照片中排第一。缺值及其名次显示 `--`。

## 可选美学评分

评分时按 `source` 匹配[首轮美学评分表](aesthetics.md)，默认查找照片根目录的 `aesthetics.json`，也可传 `--aesthetics 路径`。`get_region_previews --scores` 可用相同参数给旧报告补图。美学绝对分不参与锐度计算或主体补切，只在最终子组内独立排名。单张组里的 75 分仍为 75 分，名次是 `#1/1`。

## 最终组名

使用[逐组工作流](workflow.md#逐组导出和断点续跑)时，每个初始组完成补切及必要抽查后立即导出，返工以 `-R1`、`-R2-01` 等后缀保留历史。`tools.workflow finalize` 只校验和汇总最新版本。无需再执行下面的独立命令。

独立使用评分工具时，先保存各组评分，等 Agent 复核和本地主体相似度检查都完成，再运行一次 `tools.finalize_groups`。输入为评分时的清单、同批评分报告及需要出图的原区域请求。下例复用原始 58 组清单中两组的实拍报告。

```powershell
.\.venv\Scripts\python.exe -m tools.finalize_groups ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt `
  --scores ..\archive\2026-12-30\sample_subjects\5469_5470_boxes_scores.json ..\archive\2026-12-30\sample_ranked\burst_0004_scores.json `
  --previews ..\archive\2026-12-30\sample_subjects\5469_5470_boxes_request.json ..\archive\2026-12-30\sample_ranked\burst_0004_request.json `
  -o ..\review_final
```

- `--list` 指定 Agent 复核后、主体补切前的清单。各组评分报告都应引用这份清单。按清单和原帧顺序汇总补切，报告传入顺序不限。每组最多一份报告。未提供报告的组沿用原分界，未评分帧保留在清单中。运行前请确认所有需要补切的组都已提交。
- [批次标识](burst-list.md#生成与检查)取自初分清单旁的 `.batch.json`。缺失时沿用报告中的批次，二者都没有时按收尾当天生成新批次。组名由初分日期、三位随机数和最终序号组成，例如 `261230-113-0005`。整批从 `0001` 连续编号。旧版长批次号仍按原值核对，重新汇总时取两位年份和随机数末三位显示。上例中第 1 组拆成两组，原第 4 组顺延至第 5 组。
- `-o` 指定新的目标目录。每个有评分图的最终组各占一个子目录，里面只放照片，例如 `261230-113-0003/DSC_5513.JPG`。同一输入组拆成两组时会分开保存。只生成有图的目录，未出图的组仍参与编号。
- 目标目录顶层的 `burst_list.txt` 是补切后的清单，`final_groups.json` 按最终顺序列出组名和原片路径。`scores_XXXX.json` 和 `manifest_XXXX.json` 的文件编号保留输入组号，方便复用原请求。图片索引中的 `preview` 为相对于目标目录的路径。每帧的 `group_name`、`final_group_id` 和 `final_group_size` 分别表示最终组名、序号和张数。原评分、原清单与照片不变。
- `--previews` 可省略，或传入一个或多个请求 JSON 或蒙版 ZIP。最终组名显示在评分图左上角，同时进入图片索引和全尺寸 JPEG 或 PNG 的 EXIF 摘要和 XMP 评分。可用 `--max-side` 改出不含评分元数据的小图。重新出图时用 `get_region_previews --scores` 读取带组名的报告、**评分时的清单**和原请求，无需重新测量或编号。补图时指定新目录也会按已保存的组名分目录。
- 单组 `score_sharpness --previews` 供过程复核，尚未分配最终组名。修改分界后请重新汇总整批结果，避免使用旧编号。

## 保存评分预览

给摄影师复核时，评分命令加 `--previews`。请求中的各帧全部算完后，直接从每张原片解码、转正，保留完整背景，在原尺寸上绘制轮廓和评分。默认输出全尺寸 JPEG（质量 100、4:4:4，无色度降采样）。需要无损保存时加 `--format png`，标注之外的 RGB 像素与本地解码结果相同。两种格式都保留 ICC 色彩配置。查看被文字或线条遮住的细节时仍需打开原片。Direct 请求和 SAM 蒙版包都能使用。

```powershell
$req = '..\archive\2026-12-30\sample_region_previews\region_request_5513_5514.json'
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request $req --previews ..\sample_score_photos\pair
```

- 全尺寸评分图在文件夹和 ZIP 中都保留原文件名。JPEG 转 JPEG 保留 `.JPG`、`.jpeg` 等原后缀及大小写，PNG 同理。仅转换格式时换成 `.jpg` 或 `.png`。不同最终组可有同名照片。
- 同目录或同一扁平 ZIP 内重名时，优先保留无需转格式的原名，其次按清单先后，其他文件加 `__2`、`__3` 等后缀，跳过已占用的名称。以 `manifest*.json` 中的 `source` 和 `preview` 对照原片与结果。缩略图和裁切图仍带帧号。
- 传入无扩展名的新目录，可直接逐张对比。也可指定 `.zip` 文件。只加 `--previews` 而不传路径时，有 `-o report.json` 则生成同目录的 `report.previews.zip`，否则生成照片根目录旁的 `<目录名>_score_previews/burst_XXXX.zip`。不会覆盖已有文件或目录。
- `score_sharpness --previews`、`finalize_groups --previews` 和 `get_region_previews --scores` 统一支持 `--format jpeg`（默认）和 `--format png`。Python 调用使用 `preview_format="PNG"` 选择无损输出。图片索引记录 `format`，JPEG 还记录 `jpeg_quality` 和 `jpeg_subsampling`。
- JPEG 质量 100 仍有损。四张 8256 × 5504 的实拍评分图合计 166.04 MiB，同批 PNG 为 274.07 MiB。评分计算在导出前已完成，切换格式不改变分数或排名。
- 需要轻量副本时加 `--max-side 1536`，缩略图不含 EXIF 和 XMP，默认 JPEG 质量 90。普通缩略图和标框抽查仍默认长边 1536。
- 左上角标出文件名、已评张数与整组张数（拆组时改为子组序号），以及整体锐度、重点锐度、加权特征分各自的数值和名次。若匹配到美学记录，紫色第四行显示美学分和名次。标签用短线连接实际轮廓，青色 G 表示整体区域，橙色 K 表示一般重点区域。使用[单参考定位](workflow.md#单参考定位与复核)时，左上角显示主参考文件名及参考帧身份，青绿色 K 标出参考模板，粉色 K 标出邻帧重试成功的部位并在左上角注明重试来源。一个 `union` 共用一个标签。
- 重点标签的部位名后显示归一化权重，例如 `cockpit (11.4%)`。整体区域不显示权重。零权重部位显示 `(0%)`，仍可独立评分。显示保留至多一位小数，实际计算使用未舍入的权重。
- 左上角红条如「缺失权重 9.1% · tailmark」表示本帧缺少相应的正权重部位，或该部位已被完全排除。缺多项时显示合计比例，名称放不下时显示项数。该帧加权分与名次仍为 `--`，不会把缺失权重转给其他部位。
- 有 Key 但未指定权重时，黄条显示「未指定权重 · 已等权」。明确指定相同权重、只标 General 或仅缺少零权重部位不会因此出现红条。红条优先于黄条。显式提供不完整的权重表仍在输入校验时报错。
- 部位排名只比较当前子组中类型和 `region_id` 相同的帧。仅有一张可比时，部位标签省略名次，左上角的有效汇总项仍标 `#1/1`。部位排名仅供复核，选片建议仍需结合其他证据。
- `manifest.json` 和评分报告都记录归一化权重 `key_weights`、参与加权部位的最高值 `key_maxima`、每帧的锐度汇总、可选美学分与理由、各项名次 `ranks`。清单还保留选区轮廓和每个部位的 `score`，其中 `tenengrad`、`rank` 和 `count` 分别是原值、名次和可比帧数。标注图只在本地保存。

已有评分 JSON 可以直接补图，沿用报告内的子组。旧报告也能补算名次和加权分。没有子组记录的旧报告按原请求范围排名，如需主体补切，请重新运行评分。优先使用请求指定的权重，其次沿用报告权重，两者都缺省时使用等权。补图不会改写原报告。工具会核对组号、帧顺序、文件名、部位、类型、外接矩形和有效像素数。改过原片或蒙版后请重新评分，即使文件名、外接矩形和像素数仍然相同。

```powershell
.\.venv\Scripts\python.exe -m tools.get_region_previews ..\sample --list ..\archive\2026-12-30\sample-lists\burst_list.txt --request $req --scores ..\archive\2026-12-30\sample_scores\sharpness_5513_5514.json -o ..\sample_score_photos\pair_review
```

### 评分副本的 EXIF 和 XMP

[工作流推荐](workflow.md#组内推荐)只在入选帧上增加 `selection`，包含 `tier` 与 `reason`。评分图左上角单独一行显示，精确值见 XMP、评分 JSON 和图片索引。推荐不会改变测量和名次。

采用 D 定位时，评分 JSON 和图片索引各帧的 `key_location` 以及 XMP 的同名字段记录 `reference`、`is_reference` 和按特征 ID 列出的邻帧来源 `via`。照片内只写文件名，不带目录。`reviewed` 和 `absent` 分别列出补标和确认缺失的部位，仅在有记录时出现。

全尺寸 JPEG、PNG 的 EXIF 评论只显示中文摘要。Honeyview 5.38 按 `Tab` 展开评论，Windows 文件属性中查看“备注”。例如 DSC_5964 的一份评分副本显示以下六行。

```text
美学 75/100 #13/20
机身位置均衡，左伸桨叶稍缺。
整体锐度 4315.29 #12/20
重点锐度 5973.86 #11/20
加权特征 72.27 #12/20
组号 261230-053-0062
```

| 字段 | 保存内容 |
| --- | --- |
| EXIF `UserComment` | 有推荐时首行显示档位与推荐理由。其后为换行分隔的美学分、理由、三项锐度和组号。使用单参考定位时追加主参考文件名、段内帧号及适用的重试来源和特征 ID。无推荐且没有美学记录时从锐度开始。采用 `UNICODE` 标记、无 BOM 的 UTF-16BE 和大端 TIFF 目录 |
| EXIF `XPComment` | 同一份中文摘要，UTF-16LE 编码 |
| EXIF `ImageDescription` | ASCII 评分、名次及部位明细 |
| XMP `aic:Scores` | UTF-8 XML 内的完整 `ai_culling_scores_v1` JSON，包含摘要、保留原有换行的评语、帧号、文件名、组名、版本、权重、原始指标、各部位原片坐标与排名等 |

全尺寸评分副本沿用原片可读取的 EXIF 拍摄数据，包括相机、镜头、拍摄时间及亚秒、快门、光圈、ISO、焦距、作者和版权。GPS、序列号和厂商 MakerNote 也可能随图保留，分享前请检查隐私。MakerNote 按原字节复制，依赖原文件绝对偏移的私有格式不保证能被厂商软件完整解析。像素已转正，方向写为 1，更新图像宽高。表中三个 EXIF 文本字段由评分内容替换，不复制旧缩略图、图像数据偏移或原片 XMP。原片不变，缩略图和裁切包继续不带拍摄 EXIF。

XMP 命名空间为 `urn:ai-culling:scores:1.0/`。JPEG 使用独立的 APP1 段，PNG 使用 `XML:com.adobe.xmp` 文本块。数据随图片一起复制，无需额外的 `.xmp` 文件。保留可用的 ICC 色彩配置。若 EXIF 或 XMP 超过 JPEG 单段容量，改用 `--format png` 保留完整记录。

用以下命令从单张评分图读取完整 JSON。读取器只识别 XMP 中的 `aic:Scores`。缩略图、只有 EXIF 的图片、被其他软件清除 XMP 的副本均无法提供完整记录。

```powershell
.\.venv\Scripts\python.exe -m tools.read_score_metadata ..\review_final\261230-113-0003\DSC_5513.JPG
```

```python
from PIL import Image
from ai_culling.score_metadata import read_score_metadata

with Image.open("../review_final/261230-113-0003/DSC_5513.JPG") as image:
    detail = read_score_metadata(image)
    print(detail["summary"])
```

## 如何读结果

| 每帧字段 | 含义 |
| --- | --- |
| `general_sharpness` | 整体框和重点框的并集。未提供整体框时为 `null` |
| `key_sharpness` | 全部重点框的并集。未提供重点框时为 `null` |
| `weighted_key_score` | 各重点部位的加权相对分，无法比较时为 `null` |
| `aesthetic_score` | 首轮美学绝对分，范围为 0 到 100，未评为 `null`。无美学记录时省略 |
| `aesthetic_reason` | 首轮看图时写下的评价理由，随美学评分保存 |
| `ranks` | 以 `general_sharpness`、`key_sharpness`、`weighted_key_score` 和可选的 `aesthetic_score` 为键。每项为 `{"rank": 1, "count": 2}` 形式的名次与有效帧数，缺值为 `null` |
| `region_scores` | 每个部位按实际蒙版单独统计，含 `region_id`、类型、原片上的半开外接矩形 `source_box` 和截短标志 `clipped` |
| `key_outside_general_pixels` | 重点框超出整体框的像素数。若大于零，建议查看标框预览。没有整体框时为 `null` |

整体、重点和各部位的原始评分包含参与统计的像素数 `pixels` 和下列三个独立值。并集内重叠部分只算一次，分部位统计则各自保留。一个部位用 `union` 合并多个形状时，直接在合并后的像素上计算，避免平均各子形状的分数。重点 Tenengrad 对重点区域并集内的每个像素等权，重叠部分只计一次。部位权重只用于加权特征分。按同一部位、同一指标在相近内容和导出设置下比较，三项均为越高越锐。不能把分差当成可见细节增加的百分比。

| 指标 | `masked_sharpness_v1` 的定义 |
| --- | --- |
| `tenengrad` | 3×3 Sobel 横、纵梯度平方和在有效区域的均值，无阈值 |
| `laplacian_variance` | OpenCV Laplacian（`ksize=1`）在有效区域的总体方差 |
| `reblur_sharpness` | 水平和垂直各做一次 11 像素的一维均值滤波。按方向统计正向梯度损失比例，取有信号方向中较小的值，范围 0 到 1 |

按 EXIF 转正后，通过 OpenCV `COLOR_RGB2GRAY` 得到 8 位灰度。滤波使用 32 位浮点响应。窗口四周多读 6 个原图像素，画幅边界用 `BORDER_REFLECT`。运算时框间保留真实像素，框外邻居只提供滤波上下文。蒙版仅在统计时生效，因此拆框、交叠或框间空隙不会制造透明黑边。框内误收的真实背景纹理仍会影响分数。

Reblur 参考 [Crété 等人的方法](https://doi.org/10.1117/12.702790) 和 [scikit-image 的 blur_effect](https://scikit-image.org/docs/stable/api/skimage.measure.html#skimage.measure.blur_effect)。后者的接口只接受整幅图像。为对任意蒙版做统计，项目用 OpenCV 的 `boxFilter` 和 `Sobel` 计算响应。对每个方向，记原始梯度幅值为 A，二次模糊后为 B。对蒙版内像素累加 `max(A - B, 0)`，除以 A 的总和。跳过总和为零的方向，两个方向都没有梯度时返回 `null`。本工具输出锐度，与原库的模糊度方向相反，取样边界和无信号处理也有差别。

## 首轮验证

在首组第 13、14 帧，分别标注机舱、机身、尾梁、机尾四个整体框，以及驾驶舱、编号和徽标三个重点框。两张照片的重点框均落在整体区域内。

| 文件 | 范围 | 有效像素 | Tenengrad | 拉普拉斯方差 | Reblur 锐度 |
| --- | --- | ---: | ---: | ---: | ---: |
| DSC_5469.JPG | 整体 | 7,294,792 | 3006.09 | 78.04 | 0.5292 |
| DSC_5470.JPG | 整体 | 7,483,442 | 2469.26 | 61.34 | 0.5148 |
| DSC_5469.JPG | 重点 | 792,543 | 6306.93 | 144.16 | 0.5601 |
| DSC_5470.JPG | 重点 | 792,284 | 4682.98 | 105.54 | 0.5382 |

- 标框偏移实验。每帧的全部框一起平移，在 1536 × 1024 预览上，横纵偏移都取 −5、0、+5 像素。两帧各有 9 个位置，交叉比较得到 81 个组合。整体和重点三项指标都始终支持第 13 帧。单看驾驶舱，Reblur 仅在 32 个组合中支持第 13 帧。81 个组合来自同一对照片，不能用来估计选片准确率。
- 模糊与噪声实验。在第 13 帧驾驶舱周围保留 24 像素，用灰度图测试。单独施加标准差 0、0.5、1、2 像素的高斯模糊，三项指标逐级下降。给未模糊灰度图叠加标准差 2 灰阶的高斯噪声（NumPy 随机种子 13，四舍五入后截到 0–255），三项分数分别从 5128.41、119.36、0.5344 升至 5226.66、201.56、0.5699。加噪会造成虚高，尤其要留意拉普拉斯方差。

## 暂停使用 Reblur 做决策的依据

第 4 组第 15、16 帧的驾驶舱使用多边形选区。11 像素滤波核下，水平和垂直方向给出了相反的排序。

| 驾驶舱 | 水平方向 | 垂直方向 | 当前取较低值 |
| --- | ---: | ---: | ---: |
| DSC_5513.JPG | 0.6020 | 0.4816 | 0.4816 |
| DSC_5514.JPG | 0.5144 | 0.4973 | 0.4973 |

在同一选区把滤波核从 7 像素改到 9 像素，Reblur 排序也从 DSC_5513 领先变为 DSC_5514 领先。这两组直升机样本不足以确定通用参数。保留原算法供对照，后续用更多题材的同部位盲测检验它能否在主辅指标判断失误时提供额外信息。
