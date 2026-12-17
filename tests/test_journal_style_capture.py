from app.journal_style_capture import JournalStyleCaptureService


def test_extracts_inline_article_style_without_copying_body():
    html = """
    <html><head><meta name="theme-color" content="#faf7f2"></head>
    <body><article>
      <h1 style="font-size:32px;color:#263238;text-align:center;
                 font-weight:700;line-height:1.25">Source title</h1>
      <p style="font-size:17px;color:#37474f;line-height:1.82;
                margin:0 0 18px">Private source body</p>
      <h2 style="font-size:22px;color:#b04d63;border-left:4px solid #b04d63;
                 padding-left:10px">Section</h2>
      <blockquote style="background-color:#fff0f2;color:#5f5256;
                         padding:14px">Quote</blockquote>
      <img style="border-radius:12px">
    </article></body></html>
    """

    result = JournalStyleCaptureService().capture_html(
        "https://example.com/article",
        html,
    )

    assert result["name"] == "example.com"
    assert "font-size: 32px" in result["css"]
    assert "text-align: center" in result["css"]
    assert "border-left: 4px solid #b04d63" in result["css"]
    assert "Private source body" not in result["css"]


def test_rejects_non_http_urls():
    service = JournalStyleCaptureService()

    try:
        service.capture_html("file:///etc/passwd", "<p>test</p>")
    except ValueError as error:
        assert str(error) == "Only public HTTP URLs are supported."
    else:
        raise AssertionError("unsafe URL was accepted")


def test_ignores_unsafe_css_values():
    html = """
    <article>
      <p style="color:red;background-color:url(https://tracking.invalid/a.png);
                font-size:17px;position:fixed">Body</p>
    </article>
    """

    result = JournalStyleCaptureService().capture_html(
        "https://example.com/article",
        html,
    )

    assert "url(" not in result["css"]
    assert "position:" not in result["css"]
    assert "font-size: 17px" in result["css"]


def test_uses_injected_fetcher_without_network():
    calls = []
    service = JournalStyleCaptureService(
        fetcher=lambda url: calls.append(url) or (
            '<meta property="og:site_name" content="Reference">'
            '<p style="font-size:16px;line-height:1.75">Body</p>'
        )
    )

    result = service.capture("https://example.com/post")

    assert calls == ["https://example.com/post"]
    assert result["name"] == "Reference"
    assert "font-size: 16px" in result["css"]


def test_combines_external_stylesheet_signals():
    service = JournalStyleCaptureService(
        fetcher=lambda _url: (
            '<link rel="stylesheet" href="/article.css">'
            "<article><p>Body</p></article>"
        ),
        resource_fetcher=lambda _url: (
            ".article__body { --size-ArticleBody:18px; "
            "--line-height-ArticleBody:1.9; color:#333; } "
            ".article__body .article__body__extend__item__title { "
            "font-size:var(--size-ArticleH3); color:#8a4256; }"
        ),
    )

    result = service.capture("https://example.com/post")

    assert "font-size: 18px" in result["css"]
    assert "line-height: 1.9" in result["css"]
    assert "--ink: #333" in result["css"]
