"""小图放大预处理测试（VLM 输入前）。

背景（1203 实测）：242×527 的调度地图截图，原图只能读出「蓝线/绿线/红点」；
放大到约 2K 长边后能读出路径走向、禁用节点与直连通路判断。
"""

import base64
import io

from PIL import Image

from ai.core.vision_image import upscale_data_uri, upscale_data_uris


def _png_data_uri(w: int, h: int) -> str:
    im = Image.new("RGB", (w, h), (255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _decode(uri: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1])))


def test_small_image_upscaled_to_max_long_side():
    uri = _png_data_uri(242, 527)
    im = _decode(upscale_data_uri(uri))
    assert max(im.size) == 2048
    assert im.size[1] == 2048  # 竖图：长边放大到上限
    assert im.size[0] < 2048


def test_max_scale_cap():
    # 100×50 的长边若按 2048 目标会放大 20 倍；应被 4 倍上限挡在 400
    im = _decode(upscale_data_uri(_png_data_uri(100, 50)))
    assert max(im.size) == 400


def test_large_image_unchanged():
    uri = _png_data_uri(1500, 800)
    assert upscale_data_uri(uri) == uri


def test_at_min_long_side_unchanged():
    uri = _png_data_uri(1024, 600)
    assert upscale_data_uri(uri) == uri


def test_invalid_input_returned_as_is():
    assert upscale_data_uri("") == ""
    assert upscale_data_uri("not-a-uri") == "not-a-uri"
    bad = "data:image/png;base64,AAAA"
    assert upscale_data_uri(bad) == bad


def test_batch():
    small = _png_data_uri(200, 100)
    big = _png_data_uri(1500, 800)
    out = upscale_data_uris([small, big])
    assert len(out) == 2
    assert out[0] != small  # 小图被放大
    assert out[1] == big    # 大图原样
