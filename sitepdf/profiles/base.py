"""The Profile type: everything that depends on the tool that built a site."""
from dataclasses import dataclass
from typing import Callable

from sitepdf.sidebar import NavNode


@dataclass(frozen=True)
class Profile:
    name: str
    generator_prefix: str | None  # lower-case start of <meta name="generator">
    content_selector: str          # CSS selector of the main article content
    hide_css: str                  # CSS that hides site parts when printing
    static_content: bool           # main content is in the server's HTML
    expand_js: str | None          # JS run before reading the sidebar
    parse_sidebar: Callable[[str, str], list[NavNode]]       # (html, base_url)
    default_excludes: Callable[[str, str, str], list[str]]   # (start_url, html, scope_prefix)
    # text that identifies the site's tool when there is no generator tag
    markers: tuple[str, ...] = ()
    # other tools whose generator tag starts differently but write the same markup
    other_generators: tuple[str, ...] = ()


# cookie and consent notices from common providers; fixed in place, they would
# cover text on every printed page of any kind of site
CONSENT_HIDE_CSS = """
#onetrust-consent-sdk, #onetrust-banner-sdk, #CybotCookiebotDialog, #usercentrics-root,
#didomi-host, #truste-consent-track, .osano-cm-window, .cc-window, .cc-banner,
#transcend-consent-manager, #lanyard_root, .fc-consent-root, #qc-cmp2-container,
[id^=sp_message_container], #iubenda-cs-banner, #cmplz-cookiebanner-container,
#cookie-banner, #cookie-consent, .cookie-banner, .cookie-consent,
[data-testid=cookies-dialog], [role=dialog][aria-label*=ookie],
[role=dialog][aria-label*=onsent] { display: none !important; }
"""

# code blocks scroll sideways on screen; on paper the hidden part is lost
CODE_WRAP_CSS = """
pre, pre code { white-space: pre-wrap !important; overflow-wrap: anywhere !important; }
"""


def no_sidebar(html: str, base_url: str) -> list[NavNode]:
    return []


def no_excludes(start_url: str, html: str, scope_prefix: str) -> list[str]:
    return []
