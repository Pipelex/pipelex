"""The stuff viewer page shows an image or a PDF from the url its data carries, exactly as written.

The page's script builds the media node in the browser, so these tests run that script under node with a
small stand-in for the DOM: it records the elements the script creates and the properties it sets on them,
and keeps any markup the script assigns through `innerHTML` as a string, which the test then parses the way a
browser would read it. Either way, the url has to come out as the whole of one `src` value, with no other
attribute beside the expected ones.
"""

import json
import re
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import]
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from pipelex.core.stuffs.stuff_template_set import STUFF_TEMPLATE_SET
from pipelex.core.stuffs.stuff_viewer import render_stuff_content_viewer
from pipelex.tools.jinja2.jinja2_template_loader import TemplateLoader
from pipelex.tools.jinja2.jinja2_template_registry import TemplateRegistry

DOUBLE_QUOTE_IMAGE_URL = 'https://example.com/a"b.png'
SINGLE_QUOTE_IMAGE_URL = "https://example.com/it's.png"
DOUBLE_QUOTE_PDF_URL = 'https://example.com/a"b.pdf'
SINGLE_QUOTE_PDF_URL = "https://example.com/it's.pdf"

DOM_DRIVER_JS = r"""
const fs = require('fs');
const vm = require('vm');

const [scriptPath, expression] = process.argv.slice(2);

const INTERNAL_KEYS = new Set(['tagName', 'childNodes', 'markup', 'props', 'style', 'classList', 'dataset', 'innerHTML', 'textContent']);

class FakeElement {
    constructor(tagName) {
        this.tagName = tagName.toLowerCase();
        this.childNodes = [];
        this.markup = null;
        this.props = {};
        this.style = {};
        this.dataset = {};
        this.classList = { add() {}, remove() {}, toggle() {} };
    }
    set innerHTML(value) { this.markup = String(value); this.childNodes = []; }
    get innerHTML() {
        if (this.markup !== null) return this.markup;
        // A text node serializes the way the HTML serialization algorithm writes text: only `&`, `<`, `>`
        // and the no-break space are escaped.
        return this.childNodes
            .map(child => child.text === undefined ? '' : child.text
                .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/ /g, '&nbsp;'))
            .join('');
    }
    set textContent(value) { this.markup = null; this.childNodes = [{ text: value === null || value === undefined ? '' : String(value) }]; }
    get textContent() { return ''; }
    appendChild(child) { this.childNodes.push(child); return child; }
    replaceChildren(...children) { this.markup = null; this.childNodes = children; }
    setAttribute(name, value) { this.props[name] = String(value); }
    addEventListener() {}
    querySelectorAll() { return []; }
}

function createElement(tagName) {
    return new Proxy(new FakeElement(tagName), {
        set(target, key, value) {
            if (INTERNAL_KEYS.has(key)) {
                target[key] = value;
            } else {
                target.props[key] = String(value);
            }
            return true;
        },
    });
}

function describe(node) {
    if (node.text !== undefined) return { text: node.text };
    return { tag: node.tagName, props: node.props, markup: node.markup, children: node.childNodes.map(describe) };
}

const elementsById = {};
const context = vm.createContext({
    document: {
        getElementById(id) {
            if (!(id in elementsById)) elementsById[id] = createElement('div');
            return elementsById[id];
        },
        querySelectorAll() { return []; },
        createElement,
        addEventListener() {},
        body: createElement('body'),
    },
    window: {},
    navigator: {},
    DOMPurify: { sanitize(markup) { return markup; } },
    describe,
});

vm.runInContext(fs.readFileSync(scriptPath, 'utf8'), context);
process.stdout.write(JSON.stringify(vm.runInContext(expression, context)));
"""


class _MarkupElements(HTMLParser):
    """The elements of a markup string with their attributes, read the way a browser's parser reads them."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, list[tuple[str, str | None]]]] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, attrs))


def _elements_of(node: dict[str, Any]) -> list[tuple[str, dict[str, str | None], int]]:
    """Every element under a described node, as (tag, attributes, number of attributes written)."""
    found: list[tuple[str, dict[str, str | None], int]] = []
    if "text" in node:
        return found
    markup = node["markup"]
    if markup:
        parser = _MarkupElements()
        parser.feed(markup)
        parser.close()
        for tag, attrs in parser.elements:
            found.append((tag, dict(attrs), len(attrs)))
    for child in node["children"]:
        if "text" in child:
            continue
        props: dict[str, str | None] = {("class" if key == "className" else key): value for key, value in child["props"].items()}
        found.append((child["tag"], props, len(props)))
        found.extend(_elements_of({"markup": child["markup"], "children": child["children"]}))
    return found


def _node_or_skip() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH, so the viewer page's script cannot run")
    return str(Path(node).absolute())


def _page_script(page: str) -> str:
    """The page's own inline script, the one that renders the content."""
    scripts = [match.group(1) for match in re.finditer(r"<script>(.*?)</script>", page, flags=re.DOTALL)]
    assert len(scripts) == 1, f"expected one inline script in the viewer page, found {len(scripts)}"
    return scripts[0]


def _run_page_script(*, page: str, expression: str, workdir: Path) -> Any:
    node = _node_or_skip()
    script_path = workdir / "page_script.js"
    script_path.write_text(_page_script(page), encoding="utf-8")
    driver_path = workdir / "dom_driver.js"
    driver_path.write_text(DOM_DRIVER_JS, encoding="utf-8")
    completed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [node, str(driver_path), str(script_path), expression],
        capture_output=True,
        text=True,
        check=False,
        cwd=workdir,
        timeout=60,
    )
    assert completed.returncode == 0, f"the viewer script failed under node:\n{completed.stderr}"
    return json.loads(completed.stdout)


@pytest.mark.asyncio(loop_scope="class")
class TestStuffViewerMediaRendering:
    """A media url holding quotes renders as written in the stuff viewer."""

    @pytest.fixture(autouse=True)
    def setup_templates(self) -> None:
        TemplateRegistry.clear()
        TemplateLoader.reset()
        stuff_name, stuff_package, stuff_templates = STUFF_TEMPLATE_SET
        TemplateLoader.register_set(
            name=stuff_name,
            package=stuff_package,
            templates=stuff_templates,
        )
        TemplateLoader.load("stuff")

    @pytest.mark.parametrize(
        ("content_type", "url", "wrapper_class", "media_tag", "media_attrs"),
        [
            pytest.param("image/png", DOUBLE_QUOTE_IMAGE_URL, "stuff-content-image", "img", {"alt": "Image content"}, id="image-double-quote"),
            pytest.param("image/png", SINGLE_QUOTE_IMAGE_URL, "stuff-content-image", "img", {"alt": "Image content"}, id="image-single-quote"),
            pytest.param("application/pdf", DOUBLE_QUOTE_PDF_URL, "stuff-content-pdf", "embed", {"type": "application/pdf"}, id="pdf-double-quote"),
            pytest.param("application/pdf", SINGLE_QUOTE_PDF_URL, "stuff-content-pdf", "embed", {"type": "application/pdf"}, id="pdf-single-quote"),
        ],
    )
    async def test_media_url_with_quotes_is_one_src_value(
        self,
        tmp_path: Path,
        content_type: str,
        url: str,
        wrapper_class: str,
        media_tag: str,
        media_attrs: dict[str, str],
    ) -> None:
        """The url is the whole `src` of the one media element, and no attribute appears beside the expected ones."""
        page = await render_stuff_content_viewer(
            stuff_data={"url": url},
            stuff_data_text=url,
            stuff_data_html="",
            content_type=content_type,
        )

        container = _run_page_script(
            page=page,
            expression="switchFormat('html'); describe(document.getElementById('stuff-content'))",
            workdir=tmp_path,
        )

        elements = _elements_of(container)
        assert [(tag, attrs) for tag, attrs, _ in elements] == [
            ("div", {"class": wrapper_class}),
            (media_tag, {"src": url, **media_attrs}),
        ]
        assert [count for _, _, count in elements] == [1, 1 + len(media_attrs)]

    async def test_escape_html_escapes_both_quotes(self, tmp_path: Path) -> None:
        """`escapeHtml` escapes the five characters that matter in HTML text and in a quoted attribute."""
        page = await render_stuff_content_viewer(stuff_data="text", stuff_data_text="text", stuff_data_html="")

        escaped = _run_page_script(
            page=page,
            expression="[escapeHtml(`a\"b'c<d>&e`), escapeHtml(null), escapeHtml(undefined), escapeHtml(42)]",
            workdir=tmp_path,
        )

        assert escaped == ["a&quot;b&#39;c&lt;d&gt;&amp;e", "", "", "42"]

    async def test_media_src_is_never_written_into_markup(self) -> None:
        """The page sets a media url as a property, never by writing it into a `src` attribute of markup."""
        page = await render_stuff_content_viewer(
            stuff_data={"url": DOUBLE_QUOTE_IMAGE_URL},
            stuff_data_text=DOUBLE_QUOTE_IMAGE_URL,
            stuff_data_html="",
            content_type="image/png",
        )

        script = _page_script(page)
        assert 'src="${' not in script
        assert "src='${" not in script
        assert "src=\"' +" not in script
