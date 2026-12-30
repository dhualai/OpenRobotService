"""Vision 2.0 看图提示词测试（正式上传 /upload 链路）。

覆盖：
- 系统提示：允许受约束判读 + 抽字段，保留防编造约束
- 用户提示：结构齐全（画面类型/可见要点/字段/回应），对话背景与图鉴块按需拼接
- 开发者模式对照页与正式链路共用同一份 prompt（不再各写一份）
"""

from ai.core.vision_prompts import (
    CHAT_UPLOAD_VISION_SYSTEM,
    SCREEN_TYPES,
    SCREENSHOT_HINTS,
    build_chat_upload_vision_user_prompt,
    format_screenshot_hints,
)


def test_system_prompt_allows_grounded_reading():
    sys_prompt = CHAT_UPLOAD_VISION_SYSTEM
    # 允许受约束判读 + 抽字段
    assert "受约束" in sys_prompt
    assert "抽取字段" in sys_prompt
    assert "画面显示" in sys_prompt
    # 防编造约束仍在
    assert "禁止写" in sys_prompt or "禁止" in sys_prompt
    assert "看不清" in sys_prompt
    # 旧版「只做客观转述、不做分析判断」已退场
    assert "只做客观转述" not in sys_prompt


def test_prompt_without_context():
    prompt = build_chat_upload_vision_user_prompt(image_name="shot.png")
    assert "分析图片 shot.png" in prompt
    assert "对话记录只用于理解场景" in prompt
    assert "以下是最近的对话记录" not in prompt
    assert "【画面类型】" in prompt and "【可见要点】" in prompt
    assert "【字段】" in prompt and "【回应】" in prompt
    assert "只能选一个" in prompt
    assert "未显示" in prompt
    assert "禁止反问用户意图" in prompt
    assert "不要给排查步骤" in prompt
    for scene in (
        "地图编辑",
        "区域属性",
        "监控大屏",
        "任务列表",
        "错误弹窗",
        "配置页面",
        "机器人报表/车端",
        "设备现场照",
        "聊天截图",
        "文档表格",
        "其他",
    ):
        assert scene in prompt
    # 字段按画面类型分支，不要求非地图画面套用路网字段
    assert "只按【画面类型】对应的一行抽取" in prompt
    # 非地图/监控画面不输出路网判读段
    assert "其他画面类型不要输出【路网判读】" in prompt


def test_prompt_network_reading_rules():
    """地图类截图需要路网判读指引（1203：用户反馈绕路问题只看得出「蓝线绿线」）。"""
    prompt = build_chat_upload_vision_user_prompt(image_name="shot.png")
    assert "【路网判读】" in prompt
    assert "禁用节点" in prompt
    assert "方向箭头" in prompt
    assert "本可直连" in prompt
    # 证据不足时必须明说，而不是猜
    assert "画面不足以判断" in prompt
    # 分辨率不足时的处理：明确标注 + 请用户补原图/框选
    assert "分辨率不足" in prompt
    assert "上传原图" in prompt and "框选" in prompt


def test_prompt_targeted_screenshot_hints():
    """看不出目的/字段缺失时按画面类型指名补哪张截图，而不是笼统「补充截图」。"""
    prompt = build_chat_upload_vision_user_prompt(image_name="shot.png")
    assert "补图参考" in prompt
    assert "区域属性面板" in prompt
    assert "任务列表" in prompt
    assert "错误码" in prompt
    assert "不要在输出中单独成段" in prompt
    # 每种画面类型都有明确补图提示
    for st in ("调度界面-地图编辑", "错误弹窗", "设备现场照"):
        assert st in SCREENSHOT_HINTS
        assert SCREENSHOT_HINTS[st]
    assert "调度界面-地图编辑" in format_screenshot_hints()
    assert "调度界面-机器人报表" in format_screenshot_hints()


def test_prompt_with_dialog_context():
    ctx = "用户：两台车在通道交汇处互相等待\nAI：需要看区域配置"
    prompt = build_chat_upload_vision_user_prompt(image_name="shot.png", dialog_context=ctx)
    assert "以下是最近的对话记录，供你理解图片背景：" in prompt
    assert ctx in prompt
    # 前缀只出现一次
    assert prompt.count("以下是最近的对话记录") == 1


def test_prompt_with_atlas_block():
    prompt = build_chat_upload_vision_user_prompt(
        image_name="shot.png", atlas_block="【界面图鉴参考】标准界面：USP · 地图编辑"
    )
    assert "【界面图鉴参考】" in prompt
    assert prompt.index("【界面图鉴参考】") < prompt.index("【画面类型】")


def test_screen_types_enum():
    for t in ("调度界面-地图编辑", "调度界面-区域属性", "错误弹窗", "设备现场照", "文档表格", "其他"):
        assert t in SCREEN_TYPES


def test_vision_chat_shares_formal_prompt():
    """开发者模式对照页左栏必须与正式链路同源，避免漂移。"""
    from ai.core import vision_chat

    assert vision_chat.CHAT_UPLOAD_VISION_SYSTEM is CHAT_UPLOAD_VISION_SYSTEM
    dev_prompt = vision_chat.build_chat_upload_vision_user_prompt(
        image_name="shot.png", dialog_context="用户：帮忙看下"
    )
    formal_prompt = build_chat_upload_vision_user_prompt(
        image_name="shot.png", dialog_context="用户：帮忙看下"
    )
    assert dev_prompt == formal_prompt
