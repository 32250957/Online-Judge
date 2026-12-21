"""Versioned GOJ Markdown. Media travels with its parent, including in private groups and backups."""
import base64
import html
import re

import mistune
from markupsafe import Markup
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import CLexer, CppLexer, JavaLexer, PythonLexer

MARK = "<!--goj-md-1-->"
LIMIT = 800_000
LEXERS = {"python": PythonLexer, "py": PythonLexer, "cpp": CppLexer, "c++": CppLexer,
          "c": CLexer, "java": JavaLexer}
IMAGE = re.compile(r"data:image/webp;base64,([a-zA-Z0-9+/]{1,400000}={0,2})")


def summary(value):
    if not value or not value.startswith(MARK):
        return value
    return re.sub(r"!\[([^\]\n]*)\]\(data:[^)]*\)", r"[\1]", value[len(MARK):]).strip()


class Renderer(mistune.HTMLRenderer):
    def link(self, text, url, title=None):
        if not re.match(r"^(?:https?://|/(?![/\\])|#)", url, re.I) or "\\" in url:
            return text
        return '<a rel="noreferrer nofollow ugc" href="{}">{}</a>'.format(html.escape(url), text)

    def image(self, text, url, title=None):
        match = IMAGE.fullmatch(url)
        if match:
            try:
                raw = base64.b64decode(match[1], validate=True)
            except ValueError:
                raw = b""
            if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" and int.from_bytes(raw[4:8], "little") == len(raw)-8:
                return f'<img loading="lazy" src="{url}" alt="{html.escape(html.unescape(text))}">'
        return '<span class="dim">[지원하지 않는 이미지]</span>'

    def block_code(self, code, info=None):
        lang = (info or "").strip().lower()
        lexer = LEXERS.get(lang)
        if lexer and len(code) <= 32000:
            body = highlight(code, lexer(stripnl=False, ensurenl=False), HtmlFormatter(nowrap=True))
        else:
            body = html.escape(code)
        label = html.escape(lang) if lexer or lang in {"input", "output", "text"} else "code"
        return f'<div class="snippet"><small>{label}</small><pre><code>{body}</code></pre></div>'

    def block_spoiler(self, text):
        return f'<details class="md-spoiler"><summary>스포일러 보기</summary>{text}</details>'

    def inline_spoiler(self, text):
        return f'<button type="button" class="md-reveal">스포일러 보기</button><span hidden>{text}</span>'


def problem_link(inline, match, state):
    if state.in_link or state.in_image:
        return None
    pid = match.group("problem_number")
    state.append_token({"type": "link", "attrs": {"url": "/problems/" + pid},
                        "children": [{"type": "text", "raw": "#" + pid}]})
    return match.end()


def render(value):
    source = value[len(MARK):].lstrip("\r\n")
    if len(source) > LIMIT:
        return Markup('<p class="hint">편집 가능한 길이를 초과했습니다.</p>')
    md = mistune.create_markdown(renderer=Renderer(escape=True), hard_wrap=True,
                                 plugins=["table", "strikethrough", "spoiler", "math"])
    md.inline.register("problem_link", r"(?<![\w&])#(?P<problem_number>[1-9][0-9]{0,8})(?![0-9])",
                       problem_link, before="link")
    try:
        body = md(source)
    except (RecursionError, ValueError):
        body = "<pre>" + html.escape(source) + "</pre>"
    return Markup('<div class="rich-text math-content goj-md">' + body + '</div>')
