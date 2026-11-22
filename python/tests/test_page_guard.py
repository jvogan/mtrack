"""The page guard in ``scripts/e2e_smoke.py`` lets two XML namespace names through and nothing else.

A viewer page is one offline file, so the guard refuses any ``http://`` address
in it. The viewer's script names the SVG namespace, ``http://www.w3.org/2000/svg``,
to ``createElementNS``. That is an identifier the browser never requests, so the
guard allows exactly it and the XLink namespace as whole quoted string literals
inside a script. Every other address, and either name in any other form, is
still refused.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import e2e_smoke  # noqa: E402

SVG = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"


def page(script: str, body: str = "") -> str:
    return f"<!DOCTYPE html><html><body>{body}<script>{script}</script></body></html>"


@pytest.mark.parametrize(
    "script",
    [
        f"const SVG_NS = '{SVG}';\ndocument.createElementNS(SVG_NS, 'svg');",
        f'const SVG_NS = "{SVG}";',
        f"const XLINK_NS = '{XLINK}';",
        f"const a = '{SVG}', b = \"{XLINK}\", c = `{SVG}`;",
    ],
)
def test_the_two_namespace_names_pass_as_script_literals(script):
    assert e2e_smoke.outside_references(page(script)) == []


@pytest.mark.parametrize(
    "script",
    [
        "fetch('http://evil.example/x');",
        'const u = "http://127.0.0.1:8000/a.js";',
        "import('http://cdn.example/lib.js');",
        # Near misses of the two names are addresses.
        f"const u = '{SVG}/evil';",
        f"const u = '{SVG}.evil.example';",
        f"const u = '{SVG}#x';",
        "const u = 'http://www.w3.org/2000/svg2';",
        "const u = 'http://www.w3.org/1999/xhtml';",
        "const u = 'http://www.w3.org/';",
        # The name inside a longer string, or not quoted at all, is not a bare literal.
        f"const u = 'go to {SVG}';",
        f"const u = {SVG};",
        # A mismatched pair of quotes is not a literal.
        f"""const u = '{SVG}";""",
    ],
)
def test_any_other_address_in_a_script_is_still_refused(script):
    found = e2e_smoke.outside_references(page(script))
    assert ("http://", "external request") in found, script


def test_an_address_beside_an_allowed_literal_is_still_refused():
    script = f"const SVG_NS = '{SVG}';\nfetch('http://evil.example/x');"
    assert e2e_smoke.outside_references(page(script)) == [("http://", "external request")]


@pytest.mark.parametrize(
    "body",
    [
        f'<img src="{SVG}">',
        f'<a href="{XLINK}">x</a>',
        f'<link rel="stylesheet" href="{SVG}">',
        f"<p>{SVG}</p>",
        f'<svg xmlns="{SVG}"></svg>',
    ],
)
def test_a_namespace_name_outside_a_script_is_refused(body):
    found = e2e_smoke.outside_references(page("const x = 1;", body))
    assert ("http://", "external request") in found, body


def test_the_other_guards_still_hold():
    assert ("https://cdn", "external CDN") in e2e_smoke.outside_references(page("const u = 'https://cdn.example/a.js';"))
    assert ("<script src=", "external script tag") in e2e_smoke.outside_references(
        '<script src="a.js"></script>'
    )


def test_only_the_literal_is_removed():
    script = f"const SVG_NS = '{SVG}';\nconst keep = 'x';"
    cleaned = e2e_smoke.without_namespace_literals(page(script))
    assert SVG not in cleaned
    assert "const keep = 'x';" in cleaned
    # Outside a script nothing is removed.
    assert e2e_smoke.without_namespace_literals(f"<p>'{SVG}'</p>") == f"<p>'{SVG}'</p>"


def test_the_built_viewer_script_passes_the_guard():
    """The viewer's own script, which is what tripped the guard, is clean."""
    from mtrack import _viewer_assets

    script = _viewer_assets.VIEWER_JS
    assert SVG in script, "the viewer no longer names the SVG namespace; remove this test's premise"
    assert e2e_smoke.outside_references(page(script)) == []
