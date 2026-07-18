"""Unit tests cho PromptCompressor.compress_heuristic (task 12.1, R8.1/R8.2)."""

from app.components.prompt_compressor import PromptCompressor


def make() -> PromptCompressor:
    return PromptCompressor()


# ---------------------------------------------------------------------------
# R8.1 — thu gọn khoảng trắng + trim
# ---------------------------------------------------------------------------


def test_collapses_consecutive_spaces():
    assert make().compress_heuristic("a    b") == "a b"


def test_collapses_tabs_and_newlines():
    assert make().compress_heuristic("a\t\tb\n\n\nc") == "a b c"


def test_trims_leading_and_trailing_whitespace():
    assert make().compress_heuristic("  \n hello world \t ") == "hello world"


def test_empty_and_whitespace_only():
    assert make().compress_heuristic("") == ""
    assert make().compress_heuristic("   \n\t  ") == ""


def test_mixed_whitespace_between_words():
    assert make().compress_heuristic("one \t\n  two") == "one two"


# ---------------------------------------------------------------------------
# R8.2 — bảo toàn vùng được bảo vệ
# ---------------------------------------------------------------------------


def test_preserves_inline_code_verbatim():
    src = "run   `a    b\tc`   now"
    assert make().compress_heuristic(src) == "run `a    b\tc` now"


def test_preserves_fenced_code_block_verbatim():
    src = "before\n\n```py\ndef f():\n    return  1\n```\n\nafter"
    out = make().compress_heuristic(src)
    assert "```py\ndef f():\n    return  1\n```" in out
    assert out == "before ```py\ndef f():\n    return  1\n``` after"


def test_preserves_double_quoted_string_verbatim():
    src = 'say    "keep   these    spaces"   please'
    assert make().compress_heuristic(src) == 'say "keep   these    spaces" please'


def test_double_quote_inside_fenced_block_not_treated_as_string():
    src = '```\nx = "a   b"   c\n```   tail    text'
    out = make().compress_heuristic(src)
    # Toàn bộ nội dung fenced (kể cả dấu nháy) giữ nguyên; chỉ đuôi bị thu gọn.
    assert out == '```\nx = "a   b"   c\n``` tail text'


def test_escaped_quote_inside_string_is_preserved():
    src = 'a   "he said \\"hi\\"   ok"   b'
    assert make().compress_heuristic(src) == 'a "he said \\"hi\\"   ok" b'


def test_unterminated_quote_is_normal_text():
    # Dấu nháy đơn lẻ không mở/đóng thành chuỗi -> coi là văn bản thường.
    src = 'a    "   b'
    assert make().compress_heuristic(src) == 'a " b'


def test_multiple_protected_regions():
    src = 'x   `code   1`   y   "str   2"   z'
    assert make().compress_heuristic(src) == 'x `code   1` y "str   2" z'
