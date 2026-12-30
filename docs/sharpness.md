# 在连拍内比较局部锐度

从同一份[区域请求](regions.md)读取每帧的整体和重点区域。矩形、多边形和部位内的并集共用同一套锐度计算。评分只读取本地全分辨率 JPEG，逐帧处理，保留清单中的组号、帧号和文件名。默认返回 JSON。可同时另存带评分的缩略图，原片保持不变。

## 调用

在仓库根目录运行。下面的请求已经为两张实拍照片指定了对应区域。

```powershell
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --request ..\sample_region_previews\region_request_0001.json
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
groups = read_bursts(root / "burst_list.txt")
request = read_region_request(Path("../sample_region_previews/region_request_0001.json"))
result = score_burst(root, groups, **request)
for frame in result["frames"]:
    print(frame["source"], frame["general_sharpness"], frame["key_sharpness"])
```

## 保存评分预览

给摄影师复核时，评分命令加 `--previews`。等请求中的各帧全部算完，工具再把分数和排名画到保留完整背景的独立缩略图上，每组一个 ZIP。使用 Direct 区域 JSON 或 SAM 蒙版 ZIP 均可，不重新运行分割或锐度计算。

```powershell
$req = '..\sample_region_previews\region_request_5513_5514.json'
.\.venv\Scripts\python.exe -m tools.score_sharpness ..\sample --request $req --previews ..\sample_score_previews\pair.zip
```

- 省略 ZIP 路径时，若同时有 `-o report.json`，预览保存在同目录的 `report.previews.zip`。否则保存在照片根目录旁的 `<目录名>_score_previews/burst_XXXX.zip`。不会覆盖已有文件。可用 `--max-side` 修改默认的 1536 像素长边上限。
- 左上角标出文件名、已评分张数与整组张数、整体和重点的 Tenengrad 分数。没有对应区域时用 `--`。标签用短线连接实际轮廓，青色 G 表示整体区域，橙色 K 表示重点区域。一个 `union` 共用一个标签。
- 部位排名只比较本次请求中类型和 `region_id` 相同的帧。按未舍入的 Tenengrad 降序排列，显示两位小数。相同分数并列，例如 1、1、3。只有一张时不显示名次。若 20 张中只评了两张，`#1/2` 表示在这两张中领先。部位排名仅供复核，选片建议仍需结合其他证据。
- `manifest.json` 保留每帧的整体与重点评分、选区轮廓和每个部位的 `score`，其中 `tenengrad`、`rank` 和 `count` 分别是原值、名次和可比帧数。标注图只在本地保存，评分 JSON 格式不变。

如果已有同一份请求的评分 JSON，可以直接补图。工具会核对组号、帧顺序、文件名、部位、类型、外接矩形和有效像素数。改过原片或蒙版后请重新评分，即使文件名、外接矩形和像素数仍然相同。

```powershell
.\.venv\Scripts\python.exe -m tools.get_region_previews ..\sample --request $req --scores ..\sample_scores\sharpness_5513_5514.json -o ..\sample_score_previews\pair_review.zip
```

## 如何读结果

| 每帧字段 | 含义 |
| --- | --- |
| `general_sharpness` | 整体框和重点框的并集。未提供整体框时为 `null` |
| `key_sharpness` | 全部重点框的并集。未提供重点框时为 `null` |
| `region_scores` | 每个部位按实际蒙版单独统计，含 `region_id`、类型、原片上的半开外接矩形 `source_box` 和截短标志 `clipped` |
| `key_outside_general_pixels` | 重点框超出整体框的像素数。若大于零，建议查看标框预览。没有整体框时为 `null` |

每个有效评分包含参与统计的像素数 `pixels` 和下列三个独立值。并集内重叠部分只算一次，分部位统计则各自保留。一个部位用 `union` 合并多个形状时，直接在合并后的像素上计算，避免平均各子形状的分数。按同一部位、同一指标在相近内容和导出设置下比较，三项均为越高越锐。不能把分差当成可见细节增加的百分比。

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

当前不加权、不投票、不预测胜率。后续用更多题材的同部位盲测确认指标可靠性和可视为并列的差异范围。
