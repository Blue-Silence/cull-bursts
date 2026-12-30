"""Optional Meta SAM 3.1 backend. Only the segmentation command loads PyTorch."""

from pathlib import Path

import numpy as np
from PIL import Image


def _objects(output: dict) -> dict[int, np.ndarray]:
    ids = np.asarray(output["out_obj_ids"])
    masks = np.asarray(output["out_binary_masks"])
    if ids.ndim != 1 or masks.ndim != 3 or len(ids) != len(masks) or masks.dtype != bool:
        raise ValueError("SAM 3.1 返回的对象或二值蒙版格式异常")
    return {int(i): mask for i, mask in zip(ids, masks) if mask.any()}


def _box_iou(mask: np.ndarray, xywh: list[float]) -> float:
    """A visual exemplar may match several instances. Prefer the prompted one."""
    h, w = mask.shape
    x, y, width, height = xywh
    l, t, r, b = round(x * w), round(y * h), round((x + width) * w), round((y + height) * h)
    overlap = np.count_nonzero(mask[t:b, l:r])
    return overlap / (np.count_nonzero(mask) + (r - l) * (b - t) - overlap)


def _track(model, state, prompt: dict, tensors: dict, count: int) -> list[Image.Image]:
    index, first = model.add_prompt(inference_state=state, frame_idx=0, **tensors)
    objects = _objects(first)
    if index != 0 or not objects:
        raise ValueError("SAM 3.1 在提示帧未找到主体，请调整提示或改用 Direct")
    if "boxes_xywh" in prompt:
        box = prompt["boxes_xywh"][0]
        scores = {i: _box_iou(mask, box) for i, mask in objects.items()}
        target = max(scores, key=scores.get)
        if not scores[target]:
            raise ValueError("SAM 3.1 蒙版与提示框没有重叠")
    else:
        target = prompt["obj_id"]
        if target not in objects:
            raise ValueError("SAM 3.1 未返回采样点对应的主体")

    results = {0: Image.fromarray(objects[target])}
    if count > 1:
        for offset, output in model.propagate_in_video(
            inference_state=state, start_frame_idx=0, reverse=False
        ):
            if offset == 0:
                continue
            if not 0 < offset < count or offset in results:
                raise ValueError("SAM 3.1 跟踪返回重复或越界帧")
            mask = _objects(output).get(target)
            if mask is None:
                raise ValueError(f"跟踪到第 {offset + 1} 张时丢失主体，请缩短跟踪范围或重新提示")
            results[offset] = Image.fromarray(mask)
    if len(results) != count:
        raise ValueError("SAM 3.1 返回的跟踪帧不完整")
    return [results[i] for i in range(count)]


class Sam31:
    def __init__(self, checkpoint: Path | None):
        if not checkpoint or not checkpoint.is_file():
            raise ValueError("请用 --checkpoint 或 SAM31_CHECKPOINT 指定官方 sam3.1_multiplex.pt")
        try:
            import torch
            from sam3.model_builder import build_sam3_predictor
        except ImportError as error:
            raise RuntimeError(f"需要安装支持 SAM 3.1 的 Meta 官方 sam3 及 PyTorch 环境：{error}") from error
        if not torch.cuda.is_available():
            raise RuntimeError("SAM 3.1 需要可用的 CUDA 设备")
        self.torch = torch
        self.predictor = build_sam3_predictor(
            checkpoint_path=str(checkpoint.resolve()), version="sam3.1", compile=False,
            warm_up=False, use_fa3=False, async_loading_frames=False,
        )

    def __call__(self, directory: Path, prompt: dict, count: int) -> list[Image.Image]:
        torch = self.torch
        inputs = dict(prompt)
        for key in ("points", "point_labels", "boxes_xywh", "box_labels"):
            if key in inputs:
                dtype = torch.int32 if key.endswith("_labels") else torch.float32
                inputs[key] = torch.tensor(inputs[key], dtype=dtype)
        model = self.predictor.model
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
            # Initialise the multiplex model directly with its supported session options.
            state = model.init_state(resource_path=str(directory), offload_video_to_cpu=True,
                                     async_loading_frames=False)
            try:
                return _track(model, state, prompt, inputs, count)
            finally:
                model.reset_state(state)
