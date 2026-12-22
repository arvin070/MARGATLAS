"""M26 detector device and batch size from the *measured* GPU state.

* No usable CUDA (no driver, or the CPU-only torch build used here): CPU, batch 1, with the reason.
* CUDA: free VRAM is read with ``torch.cuda.mem_get_info``; the detector is loaded and one forward pass at batch 1 on
  a frame of the model's input size is profiled with ``torch.cuda.max_memory_allocated``; the batch is the largest
  that fits in 80 % of the free VRAM (at most 8). If even batch 1 does not fit, CPU.
Results are cached per model and device state for the life of the process.
"""

from __future__ import annotations

import json
from pathlib import Path

from .resources import gpu_devices, torch_cuda

_CHOICE: dict[str, dict] = {}
HEADROOM = 0.8
MAX_BATCH = 8


def choose_detector_config(model_dir: Path, allow_gpu: bool = True) -> dict:
    model_dir = Path(model_dir)
    tc = torch_cuda()
    base = {"nvidia_smi": gpu_devices(), "torch_cuda": tc}
    if not allow_gpu:
        return base | {"device": "cpu", "batch_size": 1, "reason": "GPU use not allowed by configuration"}
    if not tc["available"]:
        return base | {"device": "cpu", "batch_size": 1, "reason": tc["reason"]}
    key = f"{model_dir}|{(model_dir / 'model.pt').stat().st_mtime_ns}"
    if key in _CHOICE:
        return _CHOICE[key]
    import numpy as np
    import torch

    from ..damage.model import cached_detector

    card = json.loads((model_dir / "model_card.json").read_text())
    free0, _total = torch.cuda.mem_get_info()
    torch.cuda.reset_peak_memory_stats()
    det = cached_detector(model_dir / "model.pt", card["input"]["min_size"], card["input"]["max_size"],
                          classes=tuple(card["classes"]), backbone=card.get("backbone", "mobilenet_v3_large_fpn"),
                          device="cuda")  # fmt: skip
    model_mib = torch.cuda.memory_allocated() / 2**20
    side = int(card["input"]["max_size"])
    det.predict([np.zeros((side * 9 // 16, side, 3), np.uint8)])
    peak_mib = torch.cuda.max_memory_allocated() / 2**20
    per_image = max(peak_mib - model_mib, 1.0)
    budget = free0 / 2**20 * HEADROOM - model_mib
    batch = int(budget // per_image)
    if batch < 1:
        out = base | {"device": "cpu", "batch_size": 1, "reason": f"profiled {per_image:.0f} MiB per image + "
                      f"{model_mib:.0f} MiB model exceed {HEADROOM:.0%} of {free0 / 2**20:.0f} MiB free"}  # fmt: skip
    else:
        out = base | {"device": "cuda", "batch_size": min(batch, MAX_BATCH),
                      "reason": f"profiled {per_image:.0f} MiB per image, model {model_mib:.0f} MiB, "
                      f"{free0 / 2**20:.0f} MiB free (80 % headroom)"}  # fmt: skip
    _CHOICE[key] = out
    return out
