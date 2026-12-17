from __future__ import annotations

from collections import Counter, defaultdict
from html.parser import HTMLParser
import ipaddress
import re
import socket
from typing import Callable
from urllib.parse import urljoin, urlparse

import httpx


MAX_HTML_BYTES = 2 * 1024 * 1024
USER_AGENT = "XiaoyingJournalStyleCapture/1.0"
STYLE_TAGS = {
    "body",
    "h1",
    "h2",
    "h3",
    "p",
    "blockquote",
    "img",
    "a",
}
STYLE_PROPERTIES = {
    "background-color",
    "border",
    "border-bottom",
    "border-color",
    "border-left",
    "border-radius",
    "border-right",
    "border-style",
    "border-top",
    "border-width",
    "color",
    "display",
    "font-family",
    "font-size",
    "font-style",
    "font-weight",
    "height",
    "letter-spacing",
    "line-height",
    "margin",
    "margin-bottom",
    "margin-left",
    "margin-right",
    "margin-top",
    "max-width",
    "object-fit",
    "padding",
    "padding-bottom",
    "padding-left",
    "padding-right",
    "padding-top",
    "text-align",
    "text-decoration",
    "text-indent",
    "width",
}
DEFAULT_STYLE = {
    "font-family": '"Noto Sans SC", "PingFang SC", sans-serif',
    "font-size": "17px",
    "line-height": "1.8",
    "color": "#302b2d",
    "background-color": "#fbf9f6",
}


class JournalStyleCaptureError(RuntimeError):
    pass


def _normalize_url(value: str) -> str:
    raw = str(value or "").strip()
    parsed = urlparse(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Only public HTTP URLs are supported.")
    if parsed.port not in {None, 80, 443}:
        raise ValueError("Only standard HTTP and HTTPS ports are supported.")
    return parsed.geturl()


def _public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _assert_public_host(hostname: str) -> None:
    try:
        addresses = {
            row[4][0]
            for row in socket.getaddrinfo(
                hostname,
                None,
                type=socket.SOCK_STREAM,
            )
        }
    except OSError as exc:
        raise JournalStyleCaptureError(
            "Could not resolve the article host."
        ) from exc
    if not addresses or any(not _public_address(value) for value in addresses):
        raise ValueError("Only public internet articles are supported.")


def _fetch_public_html(url: str) -> str:
    return _fetch_public_resource(url, "text/html")


def _fetch_public_resource(url: str, expected_type: str) -> str:
    with httpx.Client(
        follow_redirects=False,
        timeout=12,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/124 Safari/537.36"
            ),
            "Accept": (
                "text/css,*/*;q=0.1"
                if expected_type == "text/css"
                else "text/html,application/xhtml+xml"
            ),
        },
    ) as client:
        current = url
        response = None
        for _ in range(4):
            parsed = urlparse(current)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError("Only public HTTP URLs are supported.")
            _assert_public_host(parsed.hostname)
            response = client.get(
                current,
                headers={"Referer": url} if expected_type == "text/css" else None,
            )
            if response.is_redirect:
                current = urljoin(current, response.headers["location"])
                continue
            response.raise_for_status()
            break
        if response is None or response.is_redirect:
            raise JournalStyleCaptureError("Too many article redirects.")
        content = response.content
        if len(content) > MAX_HTML_BYTES:
            raise ValueError("The article page is too large to analyze.")
        content_type = response.headers.get("content-type", "")
        if expected_type not in content_type.lower():
            raise ValueError(f"The URL did not return {expected_type}.")
        return response.text


def _safe_declarations(value: str) -> dict[str, str]:
    declarations: dict[str, str] = {}
    for raw in str(value or "").split(";"):
        separator = raw.find(":")
        if separator <= 0:
            continue
        name = raw[:separator].strip().lower()
        css_value = re.sub(
            r"\s*!important\s*$",
            "",
            raw[separator + 1 :].strip(),
            flags=re.IGNORECASE,
        )
        if (
            name not in STYLE_PROPERTIES
            or not css_value
            or len(css_value) > 240
            or re.search(
                r"(?:url|expression)\s*\(|javascript\s*:|behavior\s*:",
                css_value,
                flags=re.IGNORECASE,
            )
        ):
            continue
        declarations[name] = css_value
    return declarations


def _safe_css_value(value: str) -> str:
    clean = str(value or "").strip()
    if (
        not clean
        or len(clean) > 240
        or re.search(
            r"(?:url|expression)\s*\(|javascript\s*:|behavior\s*:",
            clean,
            flags=re.IGNORECASE,
        )
    ):
        return ""
    return clean


class _StyleSignalParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.candidates: dict[str, list[dict[str, str]]] = defaultdict(list)
        self.theme_color = ""
        self.site_name = ""
        self.stylesheet_urls: list[str] = []
        self.style_blocks: list[str] = []
        self._in_style = False

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        lowered = tag.lower()
        attributes = {
            key.lower(): value or ""
            for key, value in attrs
        }
        if lowered == "meta":
            meta_name = (
                attributes.get("name")
                or attributes.get("property")
                or ""
            ).lower()
            content = attributes.get("content", "").strip()
            if meta_name in {"theme-color", "og:theme-color"} and content:
                self.theme_color = _safe_css_value(content)[:80]
            if meta_name in {"og:site_name", "application-name"} and content:
                self.site_name = content[:160]
            return
        if lowered == "link":
            rel = attributes.get("rel", "").lower()
            href = attributes.get("href", "").strip()
            if "stylesheet" in rel and href:
                self.stylesheet_urls.append(href[:2_000])
            return
        if lowered == "style":
            self._in_style = True
            return
        declarations = _safe_declarations(attributes.get("style", ""))
        if lowered in STYLE_TAGS and declarations:
            self.candidates[lowered].append(declarations)
        elif lowered in {"span", "section"}:
            body_properties = {
                key: value
                for key, value in declarations.items()
                if key in {
                    "color",
                    "font-family",
                    "font-size",
                    "line-height",
                }
            }
            if body_properties:
                self.candidates["p"].append(body_properties)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.style_blocks.append(data)

    def signals(self) -> dict[str, dict[str, str]]:
        merged: dict[str, dict[str, str]] = {}
        for tag, rows in self.candidates.items():
            values: dict[str, Counter[str]] = defaultdict(Counter)
            for row in rows:
                for name, value in row.items():
                    values[name][value] += 1
            merged[tag] = {
                name: counter.most_common(1)[0][0]
                for name, counter in values.items()
            }
        return merged


def _resolve_css_value(
    value: str,
    variables: dict[str, str],
    depth: int = 0,
) -> str:
    if depth > 4:
        return value

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        replacement = variables.get(name, "")
        return (
            _resolve_css_value(replacement, variables, depth + 1)
            if replacement
            else match.group(0)
        )

    return re.sub(
        r"var\(\s*(--[a-zA-Z0-9_-]+)\s*(?:,[^)]*)?\)",
        replace,
        value,
    )


def _selector_signal(selector: str) -> str | None:
    lowered = selector.lower()
    article_content = any(
        marker in lowered
        for marker in (
            "article__body",
            "post__body",
            "#js_content",
            ".entry-content",
            "rich_media_content",
        )
    )
    if "article__title" in lowered or "post__title" in lowered:
        return "article_title"
    exact_body = all(
        re.match(
            r"^\s*[.#][^{},]*(?:article__body|post__body|entry-content)"
            r"(?:\[[^\]]+\])?\s*$",
            part,
            flags=re.IGNORECASE,
        )
        for part in selector.split(",")
        if part.strip()
    )
    if exact_body:
        return "article_body_base"
    if article_content and "title" in lowered:
        return "article_h3"
    if article_content and re.search(r"(?:^|[ >+~,])(?:h1)\b", lowered):
        return "article_h1"
    if article_content and re.search(r"(?:^|[ >+~,])(?:h2)\b", lowered):
        return "article_h2"
    if article_content and re.search(r"(?:^|[ >+~,])(?:h3|h4)\b", lowered):
        return "article_h3"
    if article_content and re.search(r"(?:^|[ >+~,])(?:blockquote|q)\b", lowered):
        return "article_blockquote"
    if article_content and re.search(r"(?:^|[ >+~,])(?:p|li)\b", lowered):
        return "article_p"
    if article_content:
        return "article_body"
    if re.search(r"(?:^|[ >+~,])body\b", lowered):
        return "body"
    if re.search(r"(?:^|[ >+~,])(?:h1)\b", lowered):
        return "css_h1"
    if re.search(r"(?:^|[ >+~,])(?:h2)\b", lowered):
        return "css_h2"
    if re.search(r"(?:^|[ >+~,])(?:h3|h4)\b", lowered):
        return "css_h3"
    if re.search(r"(?:^|[ >+~,])(?:blockquote|q)\b", lowered):
        return "css_blockquote"
    if re.search(r"(?:^|[ >+~,])(?:p|li)\b", lowered):
        return "css_p"
    return None


def _extract_css_signals(
    css: str,
    candidates: dict[str, list[dict[str, str]]],
) -> dict[str, dict[str, str]]:
    token_styles: dict[str, dict[str, str]] = defaultdict(dict)
    source = re.sub(
        r"/\*[\s\S]*?\*/",
        "",
        str(css or "")[:4_000_000],
    )
    variables: dict[str, str] = {}
    for match in re.finditer(
        r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;}]+)",
        source,
    ):
        variables[match.group(1)] = match.group(2).strip()
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", source):
        selector = match.group(1).strip()
        declarations = _safe_declarations(match.group(2))
        if not declarations:
            continue
        resolved = {
            name: _resolve_css_value(value, variables)
            for name, value in declarations.items()
        }
        signal = _selector_signal(selector)
        if signal:
            candidates[signal].append(resolved)
    for variable, property_name in (
        ("--size-ArticleBody", "font-size"),
        ("--line-height-ArticleBody", "line-height"),
        ("--size-ArticleTitle", "font-size"),
        ("--size-ArticleH1", "font-size"),
        ("--size-ArticleH2", "font-size"),
        ("--line-height-ArticleH2", "line-height"),
        ("--size-ArticleH3", "font-size"),
        ("--line-height-ArticleH3", "line-height"),
        ("--space-ArticleElement", "margin"),
        ("--radius-ArticleImg", "border-radius"),
    ):
        value = variables.get(variable)
        if not value:
            continue
        value = _resolve_css_value(value, variables)
        normalized_variable = variable.lower()
        if property_name in {"font-size", "line-height"}:
            if "articlebody" in normalized_variable:
                token_styles["article_body"][property_name] = value
            elif "h1" in normalized_variable:
                token_styles["article_h1"][property_name] = value
            elif "h2" in normalized_variable:
                token_styles["article_h2"][property_name] = value
            elif "h3" in normalized_variable:
                token_styles["article_h3"][property_name] = value
            elif "title" in normalized_variable:
                token_styles["article_h1"][property_name] = value
            else:
                token_styles["article_body"][property_name] = value
        elif property_name == "margin":
            token_styles["article_p"]["margin-bottom"] = value
        else:
            token_styles["article_img"][property_name] = value
    return token_styles


def _pick(
    style: dict[str, str],
    *names: str,
    default: str,
) -> str:
    for name in names:
        value = style.get(name)
        if value:
            return value
    return default


def _selector_css(
    selector: str,
    style: dict[str, str],
    properties: tuple[str, ...],
) -> str:
    declarations = [
        f"{name}: {style[name]};"
        for name in properties
        if style.get(name)
    ]
    if not declarations:
        return ""
    return f"{selector} {{ {' '.join(declarations)} }}"


def _build_css(
    signals: dict[str, dict[str, str]],
    theme_color: str,
    token_styles: dict[str, dict[str, str]] | None = None,
) -> str:
    tokens = token_styles or {}
    article_body = {
        **signals.get("article_body_base", {}),
        **signals.get("article_body", {}),
        **tokens.get("article_body", {}),
    }
    body = {
        **DEFAULT_STYLE,
        **signals.get("body", {}),
        **article_body,
        **{
            key: value
            for key, value in signals.get("p", {}).items()
            if key in {"font-family", "font-size", "line-height", "color"}
        },
    }
    paper = (
        body.get("background-color")
        or signals.get("body", {}).get("background-color")
        or theme_color
        or DEFAULT_STYLE["background-color"]
    )
    ink = body.get("color") or DEFAULT_STYLE["color"]
    h2 = {
        **signals.get("css_h2", {}),
        **signals.get("h2", {}),
        **signals.get("article_h2", {}),
        **tokens.get("article_h2", {}),
    }
    accent = _pick(
        h2,
        "color",
        "border-left",
        default="#985063",
    )
    if "solid" in accent:
        color_match = re.search(r"#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)", accent)
        accent = color_match.group(0) if color_match else "#985063"
    quote = {
        **signals.get("css_blockquote", {}),
        **signals.get("article_blockquote", {}),
    }
    quote_background = quote.get("background-color") or paper
    rules = [
        (
            ".journal-document[data-theme] { "
            f"--paper: {paper}; --paper-raised: {paper}; "
            f"--ink: {ink}; --ink-secondary: {ink}; "
            f"--accent: {accent}; --accent-soft: {quote_background}; "
            "--line: #e2dadd; --media-radius: 10px; "
            f"font-family: {body['font-family']}; "
            f"font-size: {body['font-size']}; "
            f"line-height: {body['line-height']}; "
            "background: var(--paper); color: var(--ink); "
            "padding: 18px 16px; border: 1px solid var(--line); "
            "border-radius: 10px; }"
        )
    ]
    generic_p = {
        **signals.get("css_p", {}),
        **signals.get("p", {}),
    }
    if article_body.get("font-size") and not signals.get("article_p"):
        generic_p = {
            key: value
            for key, value in generic_p.items()
            if key not in {"font-size", "font-weight", "line-height", "color"}
        }
    p_style = {
        **generic_p,
        **signals.get("article_p", {}),
        **tokens.get("article_p", {}),
    }
    h1_style = {
        **signals.get("css_h1", {}),
        **signals.get("article_title", {}),
        **signals.get("h1", {}),
        **signals.get("article_h1", {}),
        **tokens.get("article_h1", {}),
    }
    h3_style = {
        **signals.get("css_h3", {}),
        **signals.get("h3", {}),
        **signals.get("article_h3", {}),
        **tokens.get("article_h3", {}),
    }
    img_style = {
        **signals.get("img", {}),
        **tokens.get("article_img", {}),
    }
    selectors = (
        ("p", p_style, ("font-size", "font-weight", "line-height",
                        "text-align", "text-indent", "margin",
                        "letter-spacing", "color")),
        ("h1", h1_style, ("font-size", "font-weight", "line-height",
                          "text-align", "letter-spacing", "margin",
                          "color")),
        ("h2", h2, ("font-size", "font-weight", "line-height", "text-align",
                    "letter-spacing", "margin", "padding", "color",
                    "background-color", "border-left")),
        ("h3", h3_style, ("font-size", "font-weight", "line-height",
                          "text-align", "margin", "color")),
        ("blockquote", quote, ("font-size", "font-weight", "line-height",
                               "margin", "padding", "color",
                               "background-color", "border", "border-left",
                               "border-radius")),
        ("img", img_style, ("width", "max-width", "height", "margin",
                            "border-radius", "object-fit")),
        ("a", signals.get("a", {}), ("color", "text-decoration",
                                     "font-weight")),
    )
    for selector, style, properties in selectors:
        rule = _selector_css(
            selector,
            style,
            properties,
        )
        if rule:
            rules.append(rule)
    return "\n".join(rules)


class JournalStyleCaptureService:
    def __init__(
        self,
        fetcher: Callable[[str], str] | None = None,
        resource_fetcher: Callable[[str], str] | None = None,
    ) -> None:
        self.fetcher = fetcher or _fetch_public_html
        self.resource_fetcher = resource_fetcher or (
            lambda resource_url: _fetch_public_resource(
                resource_url,
                "text/css",
            )
        )

    def capture(self, url: str) -> dict:
        normalized = _normalize_url(url)
        html = self.fetcher(normalized)
        parser = _StyleSignalParser()
        parser.feed(str(html or "")[:MAX_HTML_BYTES])
        css_parts = list(parser.style_blocks)
        for href in parser.stylesheet_urls[:8]:
            resource_url = urljoin(normalized, href)
            try:
                normalized_resource = _normalize_url(resource_url)
                css_parts.append(self.resource_fetcher(normalized_resource))
            except (ValueError, JournalStyleCaptureError, httpx.HTTPError):
                continue
        return self._result_from_html(
            normalized,
            html,
            "\n".join(css_parts),
            parser,
        )

    def capture_html(
        self,
        url: str,
        html: str,
        css: str = "",
    ) -> dict:
        normalized = _normalize_url(url)
        parser = _StyleSignalParser()
        parser.feed(str(html or "")[:MAX_HTML_BYTES])
        return self._result_from_html(normalized, html, css, parser)

    def _result_from_html(
        self,
        normalized: str,
        html: str,
        css_source: str,
        parser: _StyleSignalParser,
    ) -> dict:
        token_styles = _extract_css_signals(
            css_source,
            parser.candidates,
        )
        signals = parser.signals()
        css = _build_css(signals, parser.theme_color, token_styles)
        host = urlparse(normalized).hostname or "reference-style"
        return {
            "name": parser.site_name or host,
            "source_url": normalized,
            "css": css,
            "signals": signals,
        }
