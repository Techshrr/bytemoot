from apps.web.templatetags.discussion_text import discussion_markdown


def test_discussion_markdown_supports_code_and_restricts_user_markup():
    html = discussion_markdown(
        "~~~python\nprint(1)\n~~~\n\n"
        "<script>bad()</script>\n\n"
        "[unsafe](javascript:alert%281%29)\n\n"
        "![pixel](https://example.com/pixel.png)\n\n"
        "[docs](https://example.com/docs)"
    )
    assert '<code class="language-python">print(1)' in html
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert 'href="javascript:' not in html
    assert "<img" not in html
    assert 'href="https://example.com/docs"' in html
