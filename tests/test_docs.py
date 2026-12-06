from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


def local_links(path):
    text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S)
    targets = re.findall(r"\]\(([^)\s]+)\)", text)
    return {t.split("#")[0] for t in targets if not re.match(r"(https?:|mailto:|#)", t) and t.split("#")[0]}


def slug(heading):
    heading = re.sub(r"`|\*|\[([^\]]*)\]\([^)]*\)", r"\1", heading).strip().lower()
    return re.sub(r" ", "-", re.sub(r"[^\w\- ]", "", heading))


def anchors(path):
    text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S)
    found, seen = set(), {}
    for heading in re.findall(r"^#{1,6}\s+(.+?)\s*$", text, re.M):
        base = slug(heading)
        count = seen.get(base, 0)
        seen[base] = count + 1
        found.add(base if count == 0 else f"{base}-{count}")
    return found


def code_blocks(path):
    return re.findall(r"```[^\n]*\n(.*?)```", path.read_text(encoding="utf-8"), flags=re.S)


class DocumentationCase(unittest.TestCase):
    def test_relative_links_resolve(self):
        for page in [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")]:
            for target in local_links(page):
                # SECURITY.md links to the GitHub advisory form with a repository-relative path.
                if target.startswith("../../"):
                    continue
                self.assertTrue((page.parent / target).exists(), f"{page.name} links to missing {target}")

    def test_anchor_links_resolve(self):
        for page in [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")]:
            text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.S)
            for target in re.findall(r"\]\(([^)\s]*#[^)\s]+)\)", text):
                if re.match(r"(https?:|mailto:)", target) or target.startswith("../../"):
                    continue
                name, fragment = target.split("#", 1)
                destination = page if not name else page.parent / name
                if destination.suffix == ".md":
                    self.assertIn(fragment, anchors(destination), f"{page.name} links to missing anchor {target}")

    def test_portuguese_walkthrough_tracks_the_english_walkthrough(self):
        english, portuguese = ROOT / "docs/walkthrough.md", ROOT / "docs/walkthrough.pt-BR.md"
        count = lambda path: len(re.findall(r"^## ", re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S), re.M))
        self.assertEqual(count(english), count(portuguese), "walkthrough.pt-BR.md must have the same sections")
        self.assertEqual(code_blocks(english), code_blocks(portuguese),
                         "walkthrough.pt-BR.md code blocks must match walkthrough.md")

    def test_portuguese_readme_tracks_the_english_readme(self):
        english = (ROOT / "README.md").read_text(encoding="utf-8")
        portuguese = (ROOT / "README.pt-BR.md").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"^## ", english, re.M)), len(re.findall(r"^## ", portuguese, re.M)),
                         "README.pt-BR.md must have the same sections as README.md")
        self.assertEqual(local_links(ROOT / "README.md") - {"README.pt-BR.md"},
                         local_links(ROOT / "README.pt-BR.md") - {"README.md"},
                         "README.pt-BR.md must link to the same documents as README.md")


if __name__ == "__main__":
    unittest.main()
