"""Export docs/wiki/*.md to a GitHub <repo>.wiki.git working tree.

1. Auto-detects `<owner>/<repo>` from `<wiki-repo>`'s Git `origin` remote when
   `--repo` is omitted (preventing accidental 404 links to a different/private repo).
2. Copies all referenced repository images into `<wiki-repo>/images/` (preferring
   sibling `.png` rasters over `.svg` since GitHub Wiki natively embeds PNG/JPG/GIF)
   and rewrites image embeds to Gollum root-anchored `[[/images/...]]` tags so
   images render reliably on `/wiki` (Home), subpages, GFM tables, and both public
   and private repositories without depending on `raw.githubusercontent.com`.
3. Rewrites intra-wiki page links (`Page-Name.md` -> `Page-Name`) and repository
   code/evidence links into canonical `https://github.com/<repo>/blob/<ref>/...` URLs.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
WIKI_SRC = ROOT / "docs" / "wiki"
DEFAULT_REPO = "SUSTechWLA/edge-agent-ros"
DEFAULT_REF = "main"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}


def parse_github_repo_slug(remote_url: str) -> str | None:
    """Extract 'owner/repo' from a GitHub HTTPS or SSH (.wiki).git remote URL."""
    cleaned = remote_url.strip().rstrip("/")
    match = re.search(
        r"github\.com[:/](?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.wiki)?(?:\.git)?$",
        cleaned,
    )
    if not match:
        return None
    return f"{match.group('owner')}/{match.group('repo')}"


def detect_repo_slug(wiki_dir: Path, fallback: str = DEFAULT_REPO) -> str:
    """Detect GitHub owner/repo from target <repo>.wiki.git remote if available."""
    if wiki_dir.is_dir():
        remotes_proc = subprocess.run(
            ["git", "-C", str(wiki_dir), "remote"],
            capture_output=True,
            text=True,
            check=False,
        )
        if remotes_proc.returncode == 0:
            remotes = [r.strip() for r in remotes_proc.stdout.splitlines() if r.strip()]
            ordered = (["origin"] if "origin" in remotes else []) + [r for r in remotes if r != "origin"]
            for remote_name in ordered:
                url_proc = subprocess.run(
                    ["git", "-C", str(wiki_dir), "remote", "get-url", remote_name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if url_proc.returncode == 0:
                    slug = parse_github_repo_slug(url_proc.stdout)
                    if slug:
                        return slug
    return fallback


def _allocate_asset_name(src_image: Path, asset_sources: dict[str, Path]) -> str:
    candidate = src_image.name
    existing = asset_sources.get(candidate)
    if existing is None or existing == src_image:
        asset_sources[candidate] = src_image
        return candidate
    prefixed = f"{src_image.parent.name}-{src_image.name}"
    asset_sources[prefixed] = src_image
    return prefixed


def rewrite_markdown(
    text: str,
    *,
    source_file: Path,
    wiki_pages: set[str],
    repo: str,
    ref: str,
    asset_sources: dict[str, Path] | None = None,
) -> str:
    """Rewrite markdown links outside fenced code blocks for GitHub Wiki hosting."""
    pattern = re.compile(r"(!?\[[^\]]*\])\(([^\s)]+)\)")
    if asset_sources is None:
        asset_sources = {}

    def replace_in_line(line: str) -> str:
        in_table = line.lstrip().startswith("|")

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

            # Repository-tracked file or directory
            if resolved.is_relative_to(ROOT):
                if is_image:
                    actual_img = resolved
                    if actual_img.suffix.lower() == ".svg":
                        png_sibling = actual_img.with_suffix(".png")
                        if png_sibling.is_file():
                            actual_img = png_sibling
                    if actual_img.is_file():
                        asset_name = _allocate_asset_name(actual_img, asset_sources)
                        alt_text = re.sub(r"[\[\]|]+", " ", label[2:-1]).strip()
                        if in_table or not alt_text:
                            return f"[[/images/{asset_name}]]"
                        return f"[[/images/{asset_name}|alt={alt_text}]]"
                rel = resolved.relative_to(ROOT).as_posix()
                if is_image:
                    return f"{label}(https://raw.githubusercontent.com/{repo}/{ref}/{rel})"
                kind = "tree" if resolved.is_dir() else "blob"
                return f"{label}(https://github.com/{repo}/{kind}/{ref}/{rel}{frag})"

            return match.group(0)

        return pattern.sub(replace_link, line)

    out_chunks: list[str] = []
    in_fence = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            out_chunks.append(line)
            continue
        out_chunks.append(line if in_fence else replace_in_line(line))
    return "".join(out_chunks)


def export_wiki(out_dir: Path, *, repo: str | None = None, ref: str = DEFAULT_REF) -> list[str]:
    if not WIKI_SRC.is_dir():
        raise FileNotFoundError(f"Wiki source directory missing: {WIKI_SRC}")
    out_dir.mkdir(parents=True, exist_ok=True)
    effective_repo = repo or detect_repo_slug(out_dir)
    md_files = sorted(WIKI_SRC.glob("*.md"))
    wiki_pages = {p.name for p in md_files}
    asset_sources: dict[str, Path] = {}
    written: list[str] = []
    # Research navigation is edited separately in the Wiki repository.
    # Preserve it on refresh, while still bootstrapping an empty export.
    for src in md_files:
        dst = out_dir / src.name
        if src.name in {"Home.md", "_Sidebar.md", "_Footer.md"} and dst.exists():
            continue
        converted = rewrite_markdown(
            src.read_text(encoding="utf-8"),
            source_file=src,
            wiki_pages=wiki_pages,
            repo=effective_repo,
            ref=ref,
            asset_sources=asset_sources,
        )
        dst.write_text(converted, encoding="utf-8", newline="\n")
        written.append(src.name)

    if asset_sources:
        images_dir = out_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        for asset_name, src_img in sorted(asset_sources.items()):
            shutil.copy2(src_img, images_dir / asset_name)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wiki-repo",
        type=Path,
        required=True,
        help="Target directory of cloned <repo>.wiki.git (or staging output directory)",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="GitHub owner/repo slug for code/evidence links (auto-detected from --wiki-repo origin remote by default)",
    )
    parser.add_argument("--ref", default=DEFAULT_REF, help="Git branch or tag ref for hosted assets (e.g. main or v1.1.0)")
    args = parser.parse_args()
    target_dir = args.wiki_repo.resolve()
    effective_repo = args.repo or detect_repo_slug(target_dir)
    written = export_wiki(target_dir, repo=effective_repo, ref=args.ref)
    images_dir = target_dir / "images"
    img_count = len(list(images_dir.glob("*"))) if images_dir.is_dir() else 0
    print(
        f"Exported {len(written)} wiki pages and {img_count} images "
        f"(repo={effective_repo}, ref={args.ref}) to {target_dir}: {', '.join(written)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
