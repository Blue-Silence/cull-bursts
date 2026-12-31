# 首轮美学评分

[美学评价的职责与数据流](../design/aesthetics.md)

Agent 在复核初分组的独立缩略图时，逐张看完整画面，给出 0 到 100 的绝对分和一句具体理由。先判断拍摄意图，记录美学分后再看局部锐度结果。本地程序只负责保存、匹配和排名，不会自行调用模型或根据锐度猜分。

## 看图时如何打分

综合判断主体完整性、构图和留白、姿态、背景干扰、光线色彩、瞬间价值。各维度随题材取舍，不设固定权重。不要把对焦、噪声或锐度指标算进美学分。组里即使只有一张，也按同一尺度评分。

| 分数 | 判断参考 |
| --- | --- |
| 90–100 | 构图、光线或瞬间有突出表现，具有作品价值 |
| 75–89 | 表现良好，有少量干扰 |
| 60–74 | 正常可用，有可见不足 |
| 40–59 | 构图或内容有明显缺陷 |
| 20–39 | 主体严重意外截断或遮挡，破坏拍摄意图 |
| 0–19 | 基本失去保留价值 |

看过缩略图后按[题材索引](../spec/README.md)查阅适用经验，根据用户意图判断哪些元素值得保留。以[直升机](../spec/aviation/helicopter.md)为例，全机照需区分桨尖贴边与桨叶意外出框。确认出框时按专篇的构图缺陷分档，理由开头写清受损部位和方向。蒙版缺失不能证明画面出框。无法从缩略图确认时标记待复核，分数留空。

## 保存与复用

导出缩略图时加 `--aesthetics-template`，在照片根目录创建 `aesthetics.json`。也可紧跟新文件路径。用 `--all` 可以一次生成整批记录，按组复核时逐步填写。单组或分页只收录本次导出的原片。已有文件不会被覆盖。

```powershell
$photos = '..\sample'
$list = '..\archive\2026-12-30\sample-lists\burst_list_similarity_080.txt'
.\.venv\Scripts\python.exe -m tools.get_burst_previews $photos --list $list --burst-id 27 --aesthetics-template -o ..\first_pass_0027.zip
```

Agent 按缩略图包 `manifest.json` 中的 `source` 写回评分表。路径相对于照片根目录，包含子目录及扩展名。每个路径只填一条，保留其余照片的记录。组号、帧号和缩略图文件名都可能随补切改变，不用于匹配。

```json
{
  "frames": [
    {
      "source": "DSC_5513.JPG",
      "aesthetic_score": 79,
      "aesthetic_reason": "机身与旋翼完整，机头前方留白充足，桨叶展开有层次。蓝白厂房与尾部重叠，略显杂乱。"
    },
    {
      "source": "DSC_5514.JPG",
      "aesthetic_score": 75,
      "aesthetic_reason": "机身与旋翼完整，低空姿态清楚。右侧桨尖与厂房标牌重叠，尾部背景较抢眼。"
    }
  ]
}
```

- `aesthetic_score` 可为 0–100 的数值或 `null`。0 是有效低分，未评用 `null`，显示 `--` 并跳过排名。`aesthetic_reason` 为简短文字。
- `tools.score_sharpness` 自动读取照片根目录的 `aesthetics.json`，也可用 `--aesthetics 路径` 指定另一份评分表。显式指定的表若完全匹配不到本次照片，程序会报错。没有美学记录时沿用原三行评分图。
- 完成主体补切后，只重算美学名次。名次按当前子组内有效分数从高到低排列，同分并列。分数和理由独立保留，不参与补切、锐度计算或自动淘汰。
- `tools.get_region_previews --scores` 复用报告内的评分。没有美学字段的旧报告可读取默认评分表。显式传入 `--aesthetics` 时按路径更新匹配项，未列出的原有记录保留，原报告不变。
- 左上角紫色第四行显示百分制分数和子组名次。评分 JSON、图片清单及全尺寸 JPEG 或 PNG 的 EXIF 均包含分数、理由和名次。[评分图注释](sharpness.md#评分副本的-exif-和-xmp)的前两行显示美学分、名次和理由。原始理由随完整 JSON 写入 XMP。缩略图不写 EXIF 和 XMP，原片保持不变。

下面的实拍示例直接使用单独保存的第 27 组评分表与区域请求。

```powershell
.\.venv\Scripts\python.exe -m tools.score_sharpness $photos --list $list --request ..\archive\2026-12-30\sample_subjects\5513_5514_request.json --aesthetics ..\archive\2026-12-30\sample_aesthetics\aesthetics.json -o ..\aesthetic_result.json --previews ..\aesthetic_review
```
