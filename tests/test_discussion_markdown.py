from apps.web.templatetags.discussion_text import discussion_markdown


def test_discussion_markdown_supports_code_and_restricts_user_markup():
    html = discussion_markdown(
        "~~~python\nprint(1)\n~~~\n\n"
        "<script>bad()</script>\n\n"
        "<img src=x onerror=alert(1)>\n\n"
        "<svg onload=alert(1)>\n\n"
        "[unsafe1](javascript:alert%281%29)\n\n"
        "[unsafe2](JaVaScRiPt:alert(1))\n\n"
        "[unsafe3](java\tscript:alert(1))\n\n"
        "[unsafe4](data:text/html,<script>alert(1)</script>)\n\n"
        "[unsafe5](vbscript:msgbox(1))\n\n"
        "[unsafe6](https://user:pass@example.com/secret)\n\n"
        "![pixel](https://example.com/pixel.png)\n\n"
        "[docs](https://example.com/docs)"
    )
    assert '<code class="language-python">print(1)' in html
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "&lt;img " in html and "<img" not in html
    assert "&lt;svg " in html and "<svg" not in html
    assert 'href="javascript:' not in html.lower()
    assert 'href="data:' not in html.lower()
    assert 'href="vbscript:' not in html.lower()
    assert 'href="https://user:pass@' not in html
    assert 'href="https://example.com/docs"' in html
    assert 'rel="nofollow ugc"' in html
