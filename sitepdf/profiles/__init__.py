"""Site profiles and detection from <meta name="generator">."""
from bs4 import BeautifulSoup

from sitepdf.profiles.base import Profile
from sitepdf.profiles.docusaurus import DOCUSAURUS
from sitepdf.profiles.generic import GENERIC
from sitepdf.profiles.gitbook import GITBOOK
from sitepdf.profiles.mediawiki import MEDIAWIKI
from sitepdf.profiles.mintlify import MINTLIFY
from sitepdf.profiles.mkdocs import MKDOCS
from sitepdf.profiles.quarto import QUARTO
from sitepdf.profiles.sphinx import SPHINX
from sitepdf.profiles.writerside import WRITERSIDE

PROFILES: dict[str, Profile] = {p.name: p for p in (QUARTO, DOCUSAURUS, GITBOOK, MKDOCS,
                                                    MINTLIFY, SPHINX, WRITERSIDE, MEDIAWIKI,
                                                    GENERIC)}


def get_profile(name: str) -> Profile:
    try:
        return PROFILES[name]
    except KeyError:
        raise ValueError(f"unknown profile {name!r}; choose from "
                         f"{', '.join(sorted(PROFILES))}") from None


def detect_profile(html: str) -> Profile:
    soup = BeautifulSoup(html, "lxml")
    meta = soup.find("meta", attrs={"name": "generator"})
    generator = (meta.get("content") or "").lower() if meta else ""
    for profile in PROFILES.values():
        prefixes = (profile.generator_prefix, *profile.other_generators)
        if any(prefix and generator.startswith(prefix) for prefix in prefixes):
            return profile
    for profile in PROFILES.values():
        if any(marker in html for marker in profile.markers):
            return profile
    return GENERIC
