"""The logo: every image the READMEs, the Docker Hub page and the MCP Registry entry show by URL
(from `main`, so that PyPI, Docker Hub and the registry show it too) is a file of the
repository."""

from __future__ import annotations

import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
BASE = "https://raw.githubusercontent.com/AKKO-p/akko-mcp-atlas/main/"


def test_the_images_shown_outside_github_name_files_that_exist():
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    urls = [icon["src"] for icon in server["icons"]]
    for name in ("README.md", "README.fr.md", "DOCKERHUB.md"):
        urls += re.findall(r"https://[^\s\"')<>]+", (ROOT / name).read_text(encoding="utf-8"))
    images = [url.removeprefix(BASE) for url in urls if url.startswith(BASE)]
    assert "docs/images/logo-icon.png" in images and "docs/images/logo-light.svg" in images
    assert "docs/images/logo-dark.svg" in images and "docs/images/logo-icon.svg" in images
    assert [image for image in images if not (ROOT / image).is_file()] == []


def test_the_documentation_index_shows_the_logo_by_relative_paths():
    for language in ("en", "fr"):
        text = (ROOT / "docs" / language / "index.md").read_text(encoding="utf-8")
        for name in re.findall(r'(?:src|srcset)="\.\./images/([^"]+)"', text):
            assert (ROOT / "docs" / "images" / name).is_file()
