# SPDX-License-Identifier: Unlicense
"""Which releases the channels take, the page, and (with apt's, dnf's and gpg's tools) the signed repositories."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any

from pkgrepo import build


def made(tag: str, published: str, *, beta: bool = False, packages: bool = True, draft: bool = False) -> dict:
    """Return a release as GitHub's API lists it."""
    names = [*build.ASSETS.values()] if packages else []
    return {
        "tag_name": tag,
        "prerelease": beta,
        "draft": draft,
        "published_at": f"{published}T12:00:00Z",
        "html_url": f"https://github.com/overpressure/overpressure/releases/tag/{tag}",
        "assets": [
            {
                "name": n,
                "browser_download_url": f"https://github.com/overpressure/overpressure/releases/download/{tag}/{n}",
            }
            for n in [*names, "overpressure-app.json"]
        ],
    }


def tags(chosen: dict[str, Any]) -> dict[str, str | None]:
    """Return each channel's tag."""
    return {channel: (release["tag"] if release else None) for channel, release in chosen.items()}


class PlanTests(unittest.TestCase):
    def test_stable_takes_stable_releases_beta_the_newest(self):
        releases = [made("2027.1.0b0", "2027-01-02", beta=True), made("2026.12.0", "2026-12-20")]
        self.assertEqual(tags(build.plan(releases)), {"stable": "2026.12.0", "beta": "2027.1.0b0"})

    def test_beta_takes_a_stable_release_once_it_is_the_newest(self):
        releases = [made("2026.12.0", "2026-12-20"), made("2026.12.0b3", "2026-12-10", beta=True)]
        self.assertEqual(tags(build.plan(releases)), {"stable": "2026.12.0", "beta": "2026.12.0"})

    def test_no_stable_release_yet_and_releases_without_packages(self):
        releases = [
            made("2026.12.0b2", "2026-12-15", beta=True, packages=False),
            made("2026.12.0b1", "2026-12-10", beta=True),
            made("2026.12.0b0", "2026-12-01", beta=True, draft=True),
        ]
        self.assertEqual(tags(build.plan(releases)), {"stable": None, "beta": "2026.12.0b1"})
        self.assertEqual(tags(build.plan([])), {"stable": None, "beta": None})

    def test_plan_prints_the_channels_without_downloading(self):
        out = io.StringIO()
        fake = lambda _path: [made("2026.12.0b1", "2026-12-10", beta=True)]  # noqa: E731  # a one-line fake
        with contextlib.redirect_stdout(out):
            self.assertEqual(build.main(["plan"], get=fake), 0)
        self.assertEqual(json.loads(out.getvalue()), {"stable": None, "beta": "2026.12.0b1"})


class PageTests(unittest.TestCase):
    def test_the_page_names_the_channels_and_the_key(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            chosen = build.plan([made("2026.12.0b1", "2026-12-10", beta=True)])
            build.page(out, chosen, "B4D05A53AF93FDE6F3665D63670458DA457B1E73")
            text = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("B4D0 5A53 AF93 FDE6 F366  5D63 6704 58DA 457B 1E73".replace("  ", " "), text)
            self.assertIn(">2026.12.0b1</a>", text)
            self.assertIn("<em>none yet</em>", text)  # no stable release yet
            self.assertIn("https://packages.overpressure.org/apt stable main", text)
            self.assertTrue((out / "style.css").is_file())

    def test_the_repo_files_name_their_channel(self):
        self.assertIn("baseurl=https://packages.overpressure.org/rpm/beta", build.repo_file("beta"))
        self.assertIn("[overpressure]", build.repo_file("stable"))
        self.assertIn("repo_gpgcheck=1", build.repo_file("stable"))

    def test_downloads_come_from_overpressures_releases_only(self):
        with self.assertRaises(ValueError):
            build.download("https://example.com/x.deb", Path("x.deb"))


TOOLS = ("apt-ftparchive", "dpkg-deb", "createrepo_c", "rpmsign", "rpmbuild", "gpg", "gpgv")


@unittest.skipUnless(all(shutil.which(t) for t in TOOLS), "needs " + ", ".join(TOOLS) + " (CI installs them)")
class RepositoryTests(unittest.TestCase):
    """The whole build with stand-in packages and a key of its own, checked the way apt and rpm check it."""

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for channel, version in (("stable", "2026.12.0"), ("beta", "2027.1.0~beta.0")):
            self.deb(self.work / "in" / channel, version)
            self.rpm(self.work / "in" / channel, version.split("~")[0], "beta.0" if "~" in version else None)
        self.out = self.work / "site"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                build.main(["build", "--from", str(self.work / "in"), "--test-key", "--out", str(self.out)]), 0
            )

    def run_tool(self, *command: str) -> str:
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603  # test tools

    def deb(self, folder: Path, version: str) -> None:
        tree = self.work / f"deb-{version}"
        (tree / "DEBIAN").mkdir(parents=True)
        (tree / "usr" / "bin").mkdir(parents=True)
        (tree / "usr" / "bin" / "overpressure").write_text("#!/bin/sh\n", encoding="utf-8")
        control = (
            f"Package: overpressure\nVersion: {version}\nArchitecture: amd64\nMaintainer: test\nDescription: test\n"
        )
        (tree / "DEBIAN" / "control").write_text(control, encoding="utf-8")
        folder.mkdir(parents=True, exist_ok=True)
        self.run_tool("dpkg-deb", "--root-owner-group", "--build", str(tree), str(folder / "overpressure.deb"))

    def rpm(self, folder: Path, version: str, pre: str | None) -> None:
        top = self.work / f"rpmbuild-{version}-{pre}"
        (top / "SPECS").mkdir(parents=True)
        rpm_version = f"{version}~{pre}" if pre else version
        spec = textwrap.dedent(f"""\
            Name: overpressure
            Version: {rpm_version}
            Release: 1
            Summary: test
            License: Unlicense
            BuildArch: noarch
            %description
            test
            %files
            """)
        (top / "SPECS" / "o.spec").write_text(spec, encoding="utf-8")
        self.run_tool("rpmbuild", "--define", f"_topdir {top}", "-bb", str(top / "SPECS" / "o.spec"))
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copy2(next((top / "RPMS").rglob("*.rpm")), folder / "overpressure.rpm")

    def test_each_suite_is_signed_and_lists_its_channels_deb(self):
        keyring = self.out / "overpressure.gpg"
        for channel, version in (("stable", "2026.12.0"), ("beta", "2027.1.0~beta.0")):
            suite = self.out / "apt" / "dists" / channel
            self.run_tool("gpgv", "--keyring", str(keyring), str(suite / "InRelease"))
            self.run_tool("gpgv", "--keyring", str(keyring), str(suite / "Release.gpg"), str(suite / "Release"))
            listing = (suite / "main" / "binary-amd64" / "Packages").read_text(encoding="utf-8")
            self.assertIn(f"Version: {version}\n", listing)
            self.assertEqual(listing.count("Package: overpressure"), 1)
            self.assertIn("Packages", (suite / "Release").read_text(encoding="utf-8"))

    def test_apt_reads_the_repository_with_its_key(self):
        if not shutil.which("apt-get"):
            self.skipTest("needs apt-get")
        root = self.work / "apt-root"
        for sub in ("lists/partial", "cache/archives/partial", "etc/sources.list.d", "etc/preferences.d"):
            (root / sub).mkdir(parents=True)
        source = f"deb [signed-by={self.out / 'overpressure.gpg'}] file:{self.out / 'apt'} beta main\n"
        (root / "etc" / "sources.list").write_text(source, encoding="utf-8")
        options = [
            f"-oDir::State::Lists={root / 'lists'}",
            f"-oDir::Cache={root / 'cache'}",
            f"-oDir::Etc::SourceList={root / 'etc' / 'sources.list'}",
            f"-oDir::Etc::SourceParts={root / 'etc' / 'sources.list.d'}",
            f"-oDir::Etc::PreferencesParts={root / 'etc' / 'preferences.d'}",
            "-oDebug::NoLocking=1",
            "-oAPT::Sandbox::User=root",
        ]
        self.run_tool("apt-get", *options, "update")
        shown = self.run_tool("apt-cache", *options, "policy", "overpressure")
        self.assertIn("2027.1.0~beta.0", shown)

    def test_each_rpm_and_its_repodata_are_signed(self):
        keyring = self.out / "overpressure.gpg"
        db = self.work / "rpmdb"
        db.mkdir()
        self.run_tool("rpm", "--dbpath", str(db), "--import", str(self.out / "overpressure.asc"))
        for channel in ("stable", "beta"):
            folder = self.out / "rpm" / channel
            package = next(folder.glob("*.rpm"))
            checked = self.run_tool("rpm", "--dbpath", str(db), "--checksig", "-v", str(package))
            self.assertIn("OK", checked)
            self.assertNotIn("NOKEY", checked)
            repodata = folder / "repodata"
            self.run_tool(
                "gpgv", "--keyring", str(keyring), str(repodata / "repomd.xml.asc"), str(repodata / "repomd.xml")
            )
            self.assertTrue(
                (
                    self.out / "rpm" / ("overpressure.repo" if channel == "stable" else "overpressure-beta.repo")
                ).is_file()
            )
        state = json.loads((self.out / "state.json").read_text(encoding="utf-8"))
        self.assertEqual((state["stable"], state["beta"]), ("stable-stand-in", "beta-stand-in"))


if __name__ == "__main__":
    unittest.main()
