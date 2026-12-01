# SPDX-License-Identifier: Unlicense
"""Build packages.overpressure.org: overpressure's .deb and .rpm as signed apt and dnf repositories, two channels.

    uv run python -m pkgrepo plan                 which releases the channels take now (JSON), without downloading
    uv run python -m pkgrepo build                download them, build and sign the repositories into _site
    uv run python -m pkgrepo build --from DIR     take DIR/stable/ and DIR/beta/ (a .deb and an .rpm each) instead
    uv run python -m pkgrepo build --test-key     sign with a key made for this build (tests, pull requests)

The channels are the app's: stable takes the newest stable release with packages, beta the newest release with
packages, a beta or a stable one. Older versions stay on the releases. The key is PACKAGES_SIGNING_KEY (an armored
OpenPGP secret key) unless --test-key; its public half must be keys/overpressure.asc, so that the page and the
repositories never show another key than the one owners added.

apt: one pool, and per channel a suite (dists/stable, dists/beta) with its Packages and a Release signed inline
(InRelease) and apart (Release.gpg), by apt-ftparchive and gpg. dnf: per channel a folder with its .rpm, signed by
rpmsign, and createrepo_c's repodata with repomd.xml signed apart. Building needs apt-ftparchive, dpkg-deb,
createrepo_c, rpmsign and gpg (Debian or Ubuntu: apt-utils dpkg-dev createrepo-c rpm gnupg).
"""

from __future__ import annotations

import argparse
import gzip
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "page"
KEY = ROOT / "keys" / "overpressure.asc"
API = "https://api.github.com"
APP = "overpressure/overpressure"
CHANNELS = ("stable", "beta")
#: The release's packages, by format.
ASSETS = {"deb": "overpressure-app-linux-x86_64.deb", "rpm": "overpressure-app-linux-x86_64.rpm"}
SITE = "https://packages.overpressure.org"
FAILED = 1


def github(token: str | None) -> Callable[[str], Any]:
    """Return a reader of GitHub's API, signed in with @p token when there is one."""

    def get(path: str) -> Any:  # noqa: ANN401  # JSON
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "packages.overpressure.org-build"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(API + path, headers=headers)  # noqa: S310  # always https://api.github.com
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310  # the same
            return json.load(response)

    return get


def plan(releases: list[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """Return each channel's release: the newest (stable: newest stable) carrying both packages, or None."""
    usable = []
    for release in releases:
        assets = {a["name"]: a["browser_download_url"] for a in release.get("assets", [])}
        if release.get("draft") or not all(name in assets for name in ASSETS.values()):
            continue
        usable.append(
            {
                "tag": release["tag_name"],
                "beta": bool(release.get("prerelease")),
                "published": release["published_at"],
                "page": release["html_url"],
                "files": {kind: assets[name] for kind, name in ASSETS.items()},
            }
        )
    usable.sort(key=lambda r: str(r["published"]), reverse=True)
    stable = next((r for r in usable if not r["beta"]), None)
    return {"stable": stable, "beta": usable[0] if usable else None}


def tool(*command: str, cwd: Path | None = None, env: dict[str, str] | None = None, data: bytes | None = None) -> bytes:
    """Run @p command and return its output; fail with its error output."""
    done = subprocess.run(command, cwd=cwd, env=env, input=data, capture_output=True, check=False)  # noqa: S603  # fixed tools
    if done.returncode:
        message = f"{' '.join(command[:2])}: {done.stderr.decode(errors='replace').strip()}"
        raise RuntimeError(message)
    return done.stdout


@dataclass
class Signer:
    """A gpg home with the one signing key, and its fingerprint."""

    home: Path
    fingerprint: str

    @property
    def env(self) -> dict[str, str]:
        """Return the environment gpg and rpmsign run in."""
        return {**os.environ, "GNUPGHOME": str(self.home)}

    def gpg(self, *args: str, data: bytes | None = None) -> bytes:
        """Run gpg in batch mode with this home and key."""
        return tool(
            "gpg", "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase", "", *args, env=self.env, data=data
        )

    @classmethod
    def made(cls, home: Path, secret: bytes | None) -> Signer:
        """Return a signer in @p home with @p secret imported, or a key made here (None: tests, pull requests)."""
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        signer = cls(home, "")
        if secret is None:
            signer.gpg("--quick-gen-key", "overpressure packages (test)", "ed25519", "sign", "1d")
        else:
            signer.gpg("--import", data=secret)
        listing = signer.gpg("--with-colons", "--list-secret-keys").decode()
        signer.fingerprint = next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))
        return signer

    def public(self, *, armor: bool) -> bytes:
        """Return the public key, armored or binary (apt's signed-by takes either; .gpg for old apt)."""
        return self.gpg(*(["--armor"] if armor else []), "--export", self.fingerprint)


def published_fingerprint() -> str:
    """Return the fingerprint of keys/overpressure.asc, the key owners add."""
    listing = tool("gpg", "--batch", "--show-keys", "--with-colons", str(KEY)).decode()
    return next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))


def field(package: Path, name: str) -> str:
    """Return one field of a .deb's control file."""
    return tool("dpkg-deb", "-f", str(package), name).decode().strip()


def stanzas(text: str) -> list[str]:
    """Return the paragraphs of a Packages file."""
    return [s.strip() for s in text.split("\n\n") if s.strip()]


def apt(out: Path, debs: dict[str, Path | None], signer: Signer) -> None:
    """Write out/apt: the pool, and a signed suite per channel listing its .deb (an empty one without)."""
    root = out / "apt"
    pool = root / "pool" / "main"
    pool.mkdir(parents=True)
    names: dict[str, str] = {}
    for channel, deb in debs.items():
        if deb is None:
            continue
        name = f"{field(deb, 'Package')}_{field(deb, 'Version')}_{field(deb, 'Architecture')}.deb"
        if not (pool / name).exists():
            shutil.copy2(deb, pool / name)
        names[channel] = f"pool/main/{name}"
    every = stanzas(tool("apt-ftparchive", "packages", "pool", cwd=root).decode())
    for channel in debs:
        mine = [s for s in every if f"\nFilename: {names.get(channel)}\n" in f"\n{s}\n"]
        folder = root / "dists" / channel / "main" / "binary-amd64"
        folder.mkdir(parents=True)
        listing = ("\n\n".join(mine) + "\n").lstrip() if mine else ""
        (folder / "Packages").write_text(listing, encoding="utf-8", newline="\n")
        (folder / "Packages.gz").write_bytes(gzip.compress(listing.encode(), mtime=0))
        suite = root / "dists" / channel
        options = [
            f"-oAPT::FTPArchive::Release::{key}={value}"
            for key, value in (
                ("Origin", "overpressure"),
                ("Label", "overpressure"),
                ("Suite", channel),
                ("Codename", channel),
                ("Components", "main"),
                ("Architectures", "amd64"),
                ("Description", f"overpressure's app, {channel} channel"),
            )
        ]
        release = tool("apt-ftparchive", *options, "release", ".", cwd=suite)
        (suite / "Release").write_bytes(release)
        (suite / "InRelease").write_bytes(signer.gpg("--local-user", signer.fingerprint, "--clearsign", data=release))
        (suite / "Release.gpg").write_bytes(
            signer.gpg("--local-user", signer.fingerprint, "--armor", "--detach-sign", data=release)
        )


def repo_file(channel: str) -> str:
    """Return the .repo file that adds @p channel's dnf repository."""
    suffix = "" if channel == "stable" else f"-{channel}"
    return (
        f"[overpressure{suffix}]\n"
        f"name=overpressure ({channel})\n"
        f"baseurl={SITE}/rpm/{channel}\n"
        "enabled=1\n"
        "gpgcheck=1\n"
        "repo_gpgcheck=1\n"
        f"gpgkey={SITE}/overpressure.asc\n"
    )


def rpm(out: Path, rpms: dict[str, Path | None], signer: Signer) -> None:
    """Write out/rpm: per channel its .rpm signed, its repodata, repomd.xml signed apart, and its .repo file."""
    for channel, package in rpms.items():
        folder = out / "rpm" / channel
        folder.mkdir(parents=True)
        if package is not None:
            copy = folder / package.name
            shutil.copy2(package, copy)
            tool(
                "rpmsign",
                "--define",
                f"_gpg_name {signer.fingerprint}",
                "--addsign",
                str(copy),
                env=signer.env,
            )
        tool("createrepo_c", "--quiet", str(folder))
        repomd = folder / "repodata" / "repomd.xml"
        signature = signer.gpg("--local-user", signer.fingerprint, "--armor", "--detach-sign", data=repomd.read_bytes())
        repomd.with_name("repomd.xml.asc").write_bytes(signature)
        suffix = "" if channel == "stable" else f"-{channel}"
        (out / "rpm" / f"overpressure{suffix}.repo").write_text(repo_file(channel), encoding="utf-8", newline="\n")


def spaced(fingerprint: str) -> str:
    """Return a fingerprint in groups of four, as gpg shows it."""
    return " ".join(fingerprint[i : i + 4] for i in range(0, len(fingerprint), 4))


def page(out: Path, chosen: dict[str, dict[str, Any] | None], fingerprint: str) -> None:
    """Write the setup page and its files into @p out."""
    shutil.copytree(PAGE, out, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.html"))

    def version(channel: str) -> str:
        release = chosen[channel]
        if not release:
            return "<em>none yet</em>"
        return f'<a href="{html.escape(release["page"])}">{html.escape(release["tag"])}</a>'

    fields = {"stable": version("stable"), "beta": version("beta"), "fingerprint": spaced(fingerprint), "site": SITE}
    for template in PAGE.glob("*.html"):
        text = Template(template.read_text(encoding="utf-8")).substitute(fields)
        (out / template.name).write_text(text, encoding="utf-8", newline="\n")


def state(chosen: dict[str, dict[str, Any] | None], fingerprint: str) -> dict[str, Any]:
    """Return what the live site is built from: each channel's tag and the key (the workflow compares it)."""
    return {"fingerprint": fingerprint, **{c: (r["tag"] if r else None) for c, r in chosen.items()}}


def download(url: str, target: Path) -> Path:
    """Download @p url (one of overpressure's release files) to @p target."""
    if not url.startswith(f"https://github.com/{APP}/releases/download/"):
        message = f"not a file of overpressure's releases: {url}"
        raise ValueError(message)
    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "packages.overpressure.org-build"})  # noqa: S310  # checked above
    with urllib.request.urlopen(request, timeout=600) as response, target.open("wb") as file:  # noqa: S310  # the same
        shutil.copyfileobj(response, file)
    return target


def build(
    out: Path, chosen: dict[str, dict[str, Any] | None], files: dict[str, dict[str, Path | None]], signer: Signer
) -> None:
    """Write the whole site into @p out (emptied first)."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    apt(out, files["deb"], signer)
    rpm(out, files["rpm"], signer)
    (out / "overpressure.asc").write_bytes(signer.public(armor=True))
    (out / "overpressure.gpg").write_bytes(signer.public(armor=False))
    page(out, chosen, signer.fingerprint)
    (out / "state.json").write_text(json.dumps(state(chosen, signer.fingerprint), indent=2) + "\n", encoding="utf-8")


def stand_ins(folder: Path) -> tuple[dict[str, dict[str, Any] | None], dict[str, dict[str, Path | None]]]:
    """Return channels and files from @p folder/stable and @p folder/beta (a .deb and an .rpm each, or nothing)."""
    chosen: dict[str, dict[str, Any] | None] = {}
    files: dict[str, dict[str, Path | None]] = {"deb": {}, "rpm": {}}
    for channel in CHANNELS:
        debs = sorted((folder / channel).glob("*.deb"))
        rpms = sorted((folder / channel).glob("*.rpm"))
        files["deb"][channel] = debs[0] if debs else None
        files["rpm"][channel] = rpms[0] if rpms else None
        chosen[channel] = {"tag": f"{channel}-stand-in", "page": SITE} if debs else None
    return chosen, files


def downloaded(chosen: dict[str, dict[str, Any] | None], work: Path) -> dict[str, dict[str, Path | None]]:
    """Download each channel's packages into @p work; return them by format and channel."""
    files: dict[str, dict[str, Path | None]] = {kind: {} for kind in ASSETS}
    for kind, name in ASSETS.items():
        for channel, release in chosen.items():
            files[kind][channel] = download(release["files"][kind], work / release["tag"] / name) if release else None
    return files


def signing(home: Path, *, test: bool) -> Signer:
    """Return the signer: a key made here (@p test), or PACKAGES_SIGNING_KEY, which must be keys/overpressure.asc's."""
    if test:
        return Signer.made(home, None)
    secret = os.environ.get("PACKAGES_SIGNING_KEY", "").encode()
    if not secret:
        message = "no PACKAGES_SIGNING_KEY: sign with --test-key, or set the key"
        raise RuntimeError(message)
    signer = Signer.made(home, secret)
    if signer.fingerprint != published_fingerprint():
        message = f"PACKAGES_SIGNING_KEY ({signer.fingerprint}) is not the key in keys/overpressure.asc"
        raise RuntimeError(message)
    return signer


def main(argv: list[str] | None = None, *, get: Callable[[str], Any] | None = None) -> int:
    """Plan or build the site; @p get is the tests' way in."""
    parser = argparse.ArgumentParser(prog="python -m pkgrepo", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan")
    building = commands.add_parser("build")
    building.add_argument("--from", dest="source", type=Path, metavar="DIR", help="DIR/stable, DIR/beta: stand-ins")
    building.add_argument("--test-key", action="store_true", help="sign with a key made for this build")
    building.add_argument("--out", type=Path, default=ROOT / "_site", metavar="DIR")
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    try:
        if args.command == "plan" or not args.source:
            chosen = plan((get or github(token))(f"/repos/{APP}/releases?per_page=100"))
        if args.command == "plan":
            print(json.dumps({c: (r["tag"] if r else None) for c, r in chosen.items()}))
            return 0
        with tempfile.TemporaryDirectory() as work:
            if args.source:
                chosen, files = stand_ins(args.source)
            else:
                files = downloaded(chosen, Path(work))
            build(args.out, chosen, files, signing(Path(work) / "gnupg", test=args.test_key))
    except (OSError, urllib.error.URLError, RuntimeError, ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return FAILED
    print(f"{args.out}: " + ", ".join(f"{c} {r['tag'] if r else 'none'}" for c, r in chosen.items()))
    return 0
