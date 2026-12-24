"""Contracts for passive outlines of HTML, Vue and Svelte source text."""

import json
import socket

import pytest

from anaconda_harness import forensics


@pytest.fixture(scope="module", autouse=True)
def web_grammars():
    for name in (
        "tree_sitter",
        "tree_sitter_language_pack.bindings.vue",
        "tree_sitter_html",
        "tree_sitter_css",
        "tree_sitter_javascript",
        "tree_sitter_typescript",
    ):
        pytest.importorskip(name)


def function_spans(info):
    assert info["mode"] == "tree_sitter"
    return {
        (span["name"], span["line"], span["end_line"])
        for span in info["spans"]
        if span.get("kind") == "function"
    }


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_script_functions_use_global_physical_lines(tmp_path, newline):
    sources = {
        "index.html": newline.join(
            [
                "<!doctype html>",
                "<html>",
                "<body>",
                "<script>",
                "function htmlFirst() {",
                "  return 1;",
                "}",
                "</script>",
                "<p>Between scripts</p>",
                "<script>",
                "function htmlSecond() {",
                "  return 2;",
                "}",
                "</script>",
                "</body>",
                "</html>",
                "",
            ]
        ),
        "Counter.vue": newline.join(
            [
                "<template>",
                "  <div>Counter</div>",
                "</template>",
                '<script setup lang="ts">',
                "function vueCount(value: number): number {",
                "  return value + 1;",
                "}",
                "</script>",
                "",
            ]
        ),
        "Widget.svelte": newline.join(
            [
                "<script>",
                "function svelteReady() {",
                "  return true;",
                "}",
                "</script>",
                "<p>Ready</p>",
                "",
            ]
        ),
    }

    result = forensics.outlines(sources, tmp_path)

    assert function_spans(result["index.html"]) == {
        ("htmlFirst", 5, 7),
        ("htmlSecond", 11, 13),
    }
    assert function_spans(result["Counter.vue"]) == {("vueCount", 5, 7)}
    assert function_spans(result["Widget.svelte"]) == {("svelteReady", 2, 4)}


def test_scripts_in_html_comments_are_not_extracted(tmp_path):
    source = (
        "<!--\n"
        "<script>\n"
        "function commentedOut() {\n"
        "  return 1;\n"
        "}\n"
        "</script>\n"
        "-->\n"
        "<script>\n"
        "function visible() {\n"
        "  return 2;\n"
        "}\n"
        "</script>\n"
    )
    sources = {f"Comment.{suffix}": source for suffix in ("html", "vue", "svelte")}

    result = forensics.outlines(sources, tmp_path)

    for path in sources:
        assert function_spans(result[path]) == {("visible", 9, 11)}


def test_data_and_external_scripts_are_ignored_without_fetching(tmp_path):
    (tmp_path / "external.js").write_text("function externalOnly() {}\n", encoding="utf-8")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/external.js"
        source = (
            "<!-- Data and external scripts -->\n"
            '<script type="application/json">\n'
            "function jsonPretendsScript() {}\n"
            "</script>\n"
            f'<script src="{url}">\n'
            "function remoteSrcBody() {}\n"
            "</script>\n"
            '<script src="external.js">\n'
            "function localSrcBody() {}\n"
            "</script>\n"
            "<script>\n"
            "function normal() {\n"
            "  return 3;\n"
            "}\n"
            "</script>\n"
        )
        sources = {f"External.{suffix}": source for suffix in ("html", "vue", "svelte")}

        result = forensics.outlines(sources, tmp_path)

        try:
            connection, _ = listener.accept()
        except BlockingIOError:
            pass
        else:
            connection.close()
            pytest.fail("the analyzer requested a remote script")

    for path in sources:
        assert function_spans(result[path]) == {("normal", 12, 14)}


def test_javascript_imports_are_not_followed_or_executed(tmp_path):
    marker = tmp_path / "executed.txt"
    imported = tmp_path / "side_effect.mjs"
    imported.write_text(
        'import { writeFileSync } from "node:fs";\n'
        f'writeFileSync({json.dumps(str(marker))}, "executed");\n'
        "function importedOnly() {}\n",
        encoding="utf-8",
    )
    source = (
        "<script>\n"
        f"import({json.dumps(imported.as_uri())});\n"
        "function localOnly() {\n"
        "  return 1;\n"
        "}\n"
        "</script>\n"
    )
    sources = {f"Import.{suffix}": source for suffix in ("html", "vue", "svelte")}

    result = forensics.outlines(sources, tmp_path)

    for path in sources:
        assert function_spans(result[path]) == {("localOnly", 3, 5)}
    assert not marker.exists()
