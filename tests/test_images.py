from sitepdf.images import JPEG_QUALITY, MAX_WIDTH, SHRINK_JS, shrink_images


class FakePage:
    def __init__(self, result=2):
        self.calls = []
        self.result = result

    def evaluate(self, script, arg):
        self.calls.append((script, arg))
        return self.result


def test_shrink_images_skips_when_disabled():
    page = FakePage()
    assert shrink_images(page, 0) == 0
    assert shrink_images(page, -100) == 0
    assert page.calls == []


def test_shrink_images_runs_js_with_width_and_quality():
    page = FakePage(result=3)
    assert shrink_images(page) == 3
    assert page.calls == [(SHRINK_JS, {"cap": MAX_WIDTH, "quality": JPEG_QUALITY})]
    page2 = FakePage(result=1)
    assert shrink_images(page2, 1200) == 1
    assert page2.calls == [(SHRINK_JS, {"cap": 1200, "quality": JPEG_QUALITY})]
