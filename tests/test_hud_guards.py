from PIL import Image

from cwagent.vision.hud import gold_from_boxes, read_hp
from cwagent.vision.ocr import TextBox


class _FakeOcr:
    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    def __call__(self, image):
        self.calls += 1
        return [TextBox(self.text, 0.5, 0.5, 0.2, 0.2, 0.99)] if self.text else []


def _hp_box(text: str) -> TextBox:
    return TextBox(text, 0.755, 0.070, 0.02, 0.02, 0.9)


def _gold_box(text: str) -> TextBox:
    return TextBox(text, 0.860, 0.845, 0.03, 0.02, 0.9)


def test_read_hp_rechecks_crop_when_box_hp_is_low_or_jumps():
    img = Image.new("RGB", (1920, 1080), (0, 0, 0))
    ocr = _FakeOcr("71")
    # 整屏把 71 误识成 17（<20 且相对 last_hp=73 跳变 >35），应触发裁剪重读
    assert read_hp(img, [_hp_box("17")], ocr, last_hp=73) == 71
    assert ocr.calls == 1

    # 正常值（如 73→71）不额外触发裁剪 OCR
    ocr2 = _FakeOcr("99")
    assert read_hp(img, [_hp_box("71")], ocr2, last_hp=73) == 71
    assert ocr2.calls == 0

    # 掉位成个位（73→3）触发重读
    ocr3 = _FakeOcr("73")
    assert read_hp(img, [_hp_box("3")], ocr3, last_hp=73) == 73
    assert ocr3.calls == 1


def test_read_hp_falls_back_to_box_when_crop_empty_or_shop_open():
    img = Image.new("RGB", (1920, 1080), (0, 0, 0))
    empty_ocr = _FakeOcr("")
    assert read_hp(img, [_hp_box("15")], empty_ocr, last_hp=20) == 15
    assert empty_ocr.calls == 1

    # 商店展开时不走裁剪 OCR
    shop_btn = TextBox("收起", 0.85, 0.90, 0.05, 0.03, 0.95)
    ocr = _FakeOcr("88")
    assert read_hp(img, [_hp_box("12"), shop_btn], ocr, last_hp=88) == 12
    assert ocr.calls == 0


def test_gold_from_boxes_rejects_leading_one_border_artifact():
    # 上一帧 31，整屏 OCR 多识出一个首位 1 成 131，应拒收
    assert gold_from_boxes([_gold_box("131")], last_gold=31) is None
    assert gold_from_boxes([_gold_box("154")], last_gold=42) is None
    # 正常涨幅或无 last_gold 时仍正常返回
    assert gold_from_boxes([_gold_box("45")], last_gold=31) == 45
    assert gold_from_boxes([_gold_box("131")], last_gold=120) == 131
    assert gold_from_boxes([_gold_box("131")], last_gold=None) == 131
