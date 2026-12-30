"""Optional Meta SAM 3.1 backend. Load PyTorch only for AI-assisted regions."""

import logging
import sys
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path

import numpy as np
from PIL import Image


class _NoMatch(ValueError):
    """The model ran successfully but found no object at the prompt."""


@contextmanager
def _builder_messages():
    # The multiplex builder prints the entire key list while initializing
    # submodules. Keep diagnostics on stderr without dumping thousands of keys.
    output = StringIO()
    try:
        with redirect_stdout(output):
            yield
    finally:
        for line in output.getvalue().splitlines():
            if line.startswith(("Missing keys", "Unexpected keys")) and len(line) > 500:
                line = line[:500] + " …"
            print(line, file=sys.stderr)


@contextmanager
def _decoder_attention(torch):
    """SAM's tracker requests Flash-only SDPA even when use_fa3 is False."""
    if torch.backends.cuda.is_flash_attention_available():
        yield
        return

    # Some Windows builds lack Flash Attention. Scope the override to SAM's
    # decoder during this job, leaving PyTorch and the installed package intact.
    from sam3.model import decoder

    original = decoder.sdpa_kernel
    backend = decoder.SDPBackend

    def compatible_kernel(backends, *args, **kwargs):
        if backends == backend.FLASH_ATTENTION:
            backends = [backend.EFFICIENT_ATTENTION, backend.MATH]
        return original(backends, *args, **kwargs)

    decoder.sdpa_kernel = compatible_kernel
    try:
        yield
    finally:
        decoder.sdpa_kernel = original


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


def _segment(model, state, prompt: dict, tensors: dict, count: int) -> list[Image.Image]:
    index, first = model.add_prompt(inference_state=state, frame_idx=0, **tensors)
    objects = _objects(first)
    if index != 0:
        raise ValueError("SAM 3.1 返回的提示帧号异常")
    if not objects:
        raise _NoMatch("SAM 3.1 在提示帧未找到主体，请调整提示或改用 Direct")
    if "boxes_xywh" in prompt:
        box = prompt["boxes_xywh"][0]
        scores = {i: _box_iou(mask, box) for i, mask in objects.items()}
        target = max(scores, key=scores.get)
        if not scores[target]:
            raise _NoMatch("SAM 3.1 蒙版与提示框没有重叠")
    else:
        target = prompt["obj_id"]
        if target not in objects:
            raise ValueError("SAM 3.1 未返回采样点对应的主体")

    selected = Image.fromarray(objects[target])
    if count == 1:
        return [selected]

    # Only an explicit track_to can create a multi-photo job.
    results = {0: selected}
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
        self.checkpoint = checkpoint.resolve()
        with _builder_messages():
            self.predictor = build_sam3_predictor(
                checkpoint_path=str(self.checkpoint), version="sam3.1", compile=False,
                warm_up=False, use_fa3=False, async_loading_frames=False,
            )
        model = self.predictor.model
        # Accept the prompted instance from frame one. Requiring three consecutive
        # detections hides it on short bursts. Tracking still requires the same ID.
        model.masklet_confirmation_consecutive_det_thresh = 1
        # Avoid allocating a 16-frame detector batch for a short photo sequence.
        model.batched_grounding_batch_size = 1
        model.postprocess_batch_size = 1

    def __call__(self, directory: Path, prompt: dict, count: int) -> list[Image.Image]:
        # For text detection the box selects an instance by IoU, never a second
        # detector prompt. Keep it available for the geometric fallback below.
        encoded = {"text_str": prompt["text_str"]} if "text_str" in prompt else prompt
        try:
            return self._predict(directory, prompt, encoded, count)
        except _NoMatch:
            if count != 1 or "boxes_xywh" not in prompt:
                raise

        # boxes_xywh is a visual exemplar for SAM's detector. If it misses,
        # encode the same rectangle as SAM's geometric corner labels. Start
        # fresh and still validate the returned mask against the original box.
        logging.getLogger(__name__).info("SAM 3.1 粗框未命中，使用同一框的两角重新分割")
        x, y, width, height = prompt["boxes_xywh"][0]
        corners = {"points": [[x, y], [x + width, y + height]], "point_labels": [2, 3],
                   "obj_id": 1, "rel_coordinates": True}
        return self._predict(directory, prompt, corners, count)

    def _predict(self, directory: Path, prompt: dict, encoded: dict, count: int) -> list[Image.Image]:
        torch = self.torch
        inputs = dict(encoded)
        for key in ("points", "point_labels", "boxes_xywh", "box_labels"):
            if key in inputs:
                dtype = torch.int32 if key.endswith("_labels") else torch.float32
                inputs[key] = torch.tensor(inputs[key], dtype=dtype)
        model = self.predictor.model
        with (torch.inference_mode(), _decoder_attention(torch),
              torch.autocast("cuda", dtype=torch.bfloat16, cache_enabled=False)):
            # Initialise the multiplex model directly with its supported session options.
            state = model.init_state(resource_path=str(directory), offload_video_to_cpu=True,
                                     async_loading_frames=False)
            try:
                # Point-first interaction has no prior detector pass. The multiplex
                # merge drops new masks when a frame lacks a cache entry altogether.
                if "points" in inputs:
                    cache = state.setdefault("cached_frame_outputs", {})
                    for frame in range(count):
                        cache.setdefault(frame, {})
                return _segment(model, state, prompt, inputs, count)
            finally:
                model.reset_state(state)
