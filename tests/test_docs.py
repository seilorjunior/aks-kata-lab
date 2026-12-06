from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


def local_links(path):
    text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S)
    targets = re.findall(r"\]\(([^)\s]+)\)", text)
    return {t.split("#")[0] for t in targets if not re.match(r"(https?:|mailto:|#)", t) and t.split("#")[0]}


class DocumentationCase(unittest.TestCase):
    def test_relative_links_resolve(self):
        for page in [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")]:
            for target in local_links(page):
                # SECURITY.md links to the GitHub advisory form with a repository-relative path.
                if target.startswith("../../"):
                    continue
                self.assertTrue((page.parent / target).exists(), f"{page.name} links to missing {target}")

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
