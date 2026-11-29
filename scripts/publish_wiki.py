"""Export docs/wiki/*.md to a GitHub <repo>.wiki.git working tree.

Rewrites intra-wiki page links (`Page-Name.md` -> `Page-Name`) while converting
relative repository asset/code links (`../../artifacts/...`, `../specs/...`)
into canonical GitHub `raw.githubusercontent.com` (for images) or `github.com/blob`
URLs so that `docs/wiki/*.md` passes local `tests/document_contract.py` AND
renders natively inside GitHub's hosted Wiki tab.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
WIKI_SRC = ROOT / "docs" / "wiki"
DEFAULT_REPO = "ChaosOrderAI/dsh-edge-agent-ros"
DEFAULT_REF = "main"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}


def rewrite_markdown(text: str, *, source_file: Path, wiki_pages: set[str], repo: str, ref: str) -> str:
    """Rewrite markdown links outside fenced code blocks for GitHub Wiki hosting."""
    pattern = re.compile(r"(!?\[[^\]]*\])\(([^\s)]+)\)")

    def replace_link(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2)
        is_image = label.startswith("!")
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or not parsed.path:
            return match.group(0)

        resolved = (source_file.parent / parsed.path).resolve()
        frag = f"#{parsed.fragment}" if parsed.fragment else ""

        # Intra-wiki markdown page link -> native GitHub Wiki slug
        if not is_image and resolved.parent == WIKI_SRC.resolve() and resolved.name in wiki_pages:
            return f"{label}({resolved.stem}{frag})"

        # Repository-tracked file or directory -> GitHub raw (images) or blob/tree URL
        if resolved.is_relative_to(ROOT):
            rel = resolved.relative_to(ROOT).as_posix()
            if is_image or resolved.suffix.lower() in IMAGE_EXTS:
                return f"{label}(https://raw.githubusercontent.com/{repo}/{ref}/{rel})"
            kind = "tree" if resolved.is_dir() else "blob"
            return f"{label}(https://github.com/{repo}/{kind}/{ref}/{rel}{frag})"

        return match.group(0)

    out_chunks: list[str] = []
    in_fence = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            out_chunks.append(line)
            continue
        out_chunks.append(line if in_fence else pattern.sub(replace_link, line))
    return "".join(out_chunks)


def export_wiki(out_dir: Path, *, repo: str = DEFAULT_REPO, ref: str = DEFAULT_REF) -> list[str]:
    if not WIKI_SRC.is_dir():
        raise FileNotFoundError(f"Wiki source directory missing: {WIKI_SRC}")
    out_dir.mkdir(parents=True, exist_ok=True)
    md_files = sorted(WIKI_SRC.glob("*.md"))
    wiki_pages = {p.name for p in md_files}
    written: list[str] = []
    for src in md_files:
        converted = rewrite_markdown(
            src.read_text(encoding="utf-8"),
            source_file=src,
            wiki_pages=wiki_pages,
            repo=repo,
            ref=ref,
        )
        dst = out_dir / src.name
        dst.write_text(converted, encoding="utf-8", newline="\n")
        written.append(src.name)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wiki-repo",
        type=Path,
        required=True,
        help="Target directory of cloned <repo>.wiki.git (or staging output directory)",
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo slug for asset & blob links")
    parser.add_argument("--ref", default=DEFAULT_REF, help="Git branch or tag ref for hosted assets (e.g. main or v1.0.0)")
    args = parser.parse_args()
    written = export_wiki(args.wiki_repo.resolve(), repo=args.repo, ref=args.ref)
    print(f"Exported {len(written)} wiki pages to {args.wiki_repo.resolve()}: {', '.join(written)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
