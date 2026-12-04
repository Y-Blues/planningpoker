"""The deployment's files agree: the release lock satisfies the floors pyproject.toml asks, the host's loading levers are on."""
import os
import re
import tomllib
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _version(text):
    return tuple(int(part) for part in text.lstrip("v").split("."))


def _lock():
    with open(os.path.join(ROOT, "deploy", "releases.lock"), encoding="utf-8") as file:
        pins = [line.split("#", 1)[0].split() for line in file]
    return {repo.replace("_", "-"): tag for repo, tag in (pin for pin in pins if pin)}


class DeployTest(unittest.TestCase):
    def test_lock_satisfies_floors(self):
        with open(os.path.join(ROOT, "pyproject.toml"), "rb") as file:
            requires = tomllib.load(file)["project"]["dependencies"]
        lock = _lock()
        checked = 0
        for requirement in requires:
            match = re.match(r"ycappuccino-([\w-]+)>=([\d.]+)", requirement)
            if not match:
                continue
            repo = {"permissions": "permissions-app", "ui-content": "ui-content"}.get(match[1], match[1])
            self.assertIn(repo, lock, f"{repo} has a floor but no pin in releases.lock")
            self.assertGreaterEqual(_version(lock[repo]), _version(match[2]), f"{repo}: the pin is under the floor")
            checked += 1
        self.assertGreaterEqual(checked, 10)

    def test_lock_pins_every_installed_repository(self):
        lock = _lock()
        for repo in ("api", "core", "client", "ui-web", "hosts", "build"):
            self.assertIn(repo, lock)

    def test_host_loading_levers_are_on(self):
        with open(os.path.join(ROOT, "deploy", "conf", "application.yml"), encoding="utf-8") as file:
            text = file.read()
        self.assertRegex(text, r"(?m)^client_imports: learn$")
        self.assertRegex(text, r"(?m)^client_zips: stored$")

    def test_image_runs_the_levers(self):
        with open(os.path.join(ROOT, "deploy", "Dockerfile"), encoding="utf-8") as file:
            text = file.read()
        for needed in ("uv python install 3.13", "playwright install", "--no-sources", "--strict"):
            self.assertIn(needed, text)


if __name__ == "__main__":
    unittest.main()
