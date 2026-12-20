# tests/test_line_client.py
# tools/line_client.py の長文分割テスト

from tools.line_client import MAX_TEXT_LENGTH, _split_text


class TestSplitText:
    def test_short_text_is_unchanged(self):
        assert _split_text("こんにちは\n\n田ノ原") == ["こんにちは\n\n田ノ原"]

    def test_long_report_is_split_at_blank_lines(self):
        section = "【湿度(%)】\n" + "\n".join(["01-18 avg:90 min:82 max:97"] * 20)
        text = "\n\n".join([section] * 20)
        chunks = _split_text(text)
        assert len(chunks) > 1
        assert all(len(c) <= MAX_TEXT_LENGTH for c in chunks)
        assert all(c.startswith("【湿度(%)】") for c in chunks)
        assert "\n\n".join(chunks) == text

    def test_text_without_newline(self):
        chunks = _split_text("あ" * 10000)
        assert all(len(c) <= MAX_TEXT_LENGTH for c in chunks)
        assert "".join(chunks) == "あ" * 10000
