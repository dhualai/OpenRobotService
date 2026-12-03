"""看图前的图像预处理：小图放大（VLM 对输入分辨率敏感）。

实测（1203，生产同款 qwen3-vl-plus）：
- 242×527 的调度地图截图，原图只能读出「蓝线/绿线/红点」，看不出路网拓扑；
- 同图 Lanczos 放大到约 968×2108 后，能读出路径走向、禁用节点，并给出
  「是否存在本可直连却被绕开的通道」的判断。

放大不增加信息，但显著改善视觉编码器对小字/细线的辨识。只用于 VLM 输入；
附件落库与前端展示仍使用原图。
"""
from __future__ import annotations

import base64
import io
from typing import List

MIN_LONG_SIDE = 1024   # 长边低于此值才放大
MAX_LONG_SIDE = 2048   # 放大后长边上限（视觉 token 与体积折中）
MAX_SCALE = 4.0


def upscale_data_uri(
    data_uri: str,
    *,
    min_long_side: int = MIN_LONG_SIDE,
    max_long_side: int = MAX_LONG_SIDE,
    max_scale: float = MAX_SCALE,
) -> str:
    """把 data:image/...;base64 里的小图按 Lanczos 放大；失败或无需处理时原样返回。"""
    if not data_uri or not data_uri.startswith("data:") or "," not in data_uri:
        return data_uri
    try:
        _header, b64 = data_uri.split(",", 1)
        raw = base64.b64decode(b64)
        from PIL import Image

        im = Image.open(io.BytesIO(raw))
        w, h = im.size
        long_side = max(w, h)
        if long_side <= 0 or long_side >= min_long_side:
            return data_uri
        scale = min(max_scale, max_long_side / long_side)
        if scale <= 1.0:
            return data_uri
        nw = max(1, round(w * scale))
        nh = max(1, round(h * scale))
        im = im.convert("RGB").resize((nw, nh), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        # 任何解码/处理失败都退回原图，绝不让预处理影响看图主流程
        return data_uri


def upscale_data_uris(data_uris: List[str]) -> List[str]:
    """批量版本；逐张处理，单张失败只影响该张（原样返回）。"""
    return [upscale_data_uri(u) for u in data_uris]
