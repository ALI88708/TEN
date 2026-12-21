"""GPU/tuning choices shared with the runtime (mirrors tek_runtime.gpu/tuning).

The runtime re-validates every value server-side; these lists only drive the UI.
"""
from __future__ import annotations

GPU_MODES = ("auto", "off", "passthrough-compute", "passthrough-display", "virgl")
TUNING_PRESETS = ("balanced", "performance", "stability", "isolation")

GPU_MODE_LABELS = {
    "auto": "Auto (best available on the host)",
    "off": "Off (virtual adapter only)",
    "passthrough-compute": "PCI passthrough — compute (CUDA/ROCm, VNC keeps working)",
    "passthrough-display": "PCI passthrough — primary display (needs monitor/Looking Glass)",
    "virgl": "virtio-gpu / virgl (host-accelerated OpenGL, not CUDA)",
}

GPU_MODE_HELP = (
    "PCI passthrough needs a Linux host with IOMMU, /dev/vfio, root and a "
    "secondary GPU. On container-based hosts (hosted notebook and cloud "
    "container platforms) the GPU is host-only and cannot be passed into "
    "the VM; the runtime reports this instead of pretending otherwise."
)
