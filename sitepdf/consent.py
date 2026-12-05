"""Click away cookie consent notices before a page is printed.

This runs at print time, not during capture. Printing is offline, so a click
cannot send a consent choice to the real site or navigate away, and it works
on archives that already exist. A notice dismissed during capture would come
back anyway, because each printed page starts with no consent cookie.

The steps, run only when a cheap look finds a notice:
1. consent manager calls that record a choice from script (OneTrust, Didomi,
   Usercentrics, Cookiebot, Klaro, consentmanager);
2. a generic search in every frame and open shadow root for an overlay that
   makes a statement about cookies, pressing reject, else OK, else accept;
3. cleanup: hide what is left, hide empty backdrops, remove blur and release
   scroll locks.
The hide CSS in profiles/base.py stays as the last fallback.
"""
MODES = ("reject", "accept", "hide", "off")
VERSION = 1  # part of the print settings key; raise it when the steps change
from dataclasses import dataclass, field

# One script, two uses. With act=false it only looks (the cheap probe). With
# act=true it marks the button it would press with data-sitepdf-consent so the
# caller can press it with a real Playwright click.
FIND_JS = r"""
({act, mode}) => {
  const t0 = performance.now(), BUDGET = 60;
  const vw = innerWidth, vh = innerHeight;
  // a statement about cookies or consent, not just a "Cookie policy" link
  const STRONG = /\b(we|this (web)?site|our (web)?site|wir|nous|nosotros|usamos|utilizamos|utilisons|verwenden|utilizziamo)\b[^.]{0,80}\bcookies?\b|\bcookies?\b[^.]{0,100}\b(consent|accept|agree|allow|einwillig|zustimm|akzeptier|accepter|consentement|aceptar|consentimiento|accett|consenso)|\b(your|ihre|votre|su|tu) (consent|einwilligung|consentement|consentimiento)|store and\/or access information|\bgdpr\b|\bdsgvo\b|\brgpd\b/i;
  const BLOCK = /newsletter|subscribe|sign ?up|log ?in|abonnier|anmelden|s'inscrire|inscri|suscr/i;
  const LABELS = {
    reject: /^(reject|decline|deny|refuse|disagree)( all| all cookies| cookies| optional cookies| non-essential( cookies)?)?$|^(only|use only|accept only|allow only|continue with only) (the )?(necessary|essential|required|strictly necessary)( cookies)?$|^(necessary|essential|required) (cookies )?only$|^do not (accept|consent)$|^no,? thanks$|^(alle )?ablehnen$|^alle ablehnen$|^nur (notwendige|essenzielle|erforderliche)( cookies)?( akzeptieren| zulassen)?$|^tout refuser$|^refuser( tout| les cookies)?$|^continuer sans accepter$|^rechazar( todo| todas| cookies)?$|^rifiuta( tutto| tutti)?$|^rejeitar( tudo| todos)?$|^weigeren$|^alles weigeren$|^avvisa alla$|^afvis alle$|^odrzuć wszystkie$/,
    ack: /^(ok|okay|got it|i understand|understood|close|dismiss|continue|verstanden|schließen|j'ai compris|fermer|entendido|cerrar|ho capito|chiudi)$/,
    accept: /^(accept|allow|agree|i agree|i accept|yes,? i agree)( all| all cookies| cookies| and close| & close)?$|^(alle )?(akzeptieren|zustimmen|annehmen)$|^alle (akzeptieren|zulassen)$|^tout accepter$|^(j'accepte|accepter)( tout)?$|^aceptar( todo| todas| cookies)?$|^accetta( tutto| tutti)?$|^aceitar( tudo| todos)?$|^(alles )?accepteren$|^godkänn alla$|^accepter alle$/,
  };
  const ORDER = mode === 'accept' ? ['accept', 'ack'] : ['reject', 'ack', 'accept'];

  const clean = s => (s || '').toLowerCase().replace(/[“”"'‘’→×✕✗›«»<>!.]+/g, '')
                                   .replace(/\s+/g, ' ').trim();
  const visible = el => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0.05;
  };
  // every element, open shadow roots included
  const all = [];
  const walk = root => {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      all.push(n);
      if (n.shadowRoot) walk(n.shadowRoot);
      if (performance.now() - t0 > BUDGET) return;
    }
  };
  walk(document.documentElement);
  if (act) all.forEach(e => e.removeAttribute('data-sitepdf-consent'));
  const deepText = el => {
    let out = '';
    const visit = n => {
      if (out.length > 6000) return;
      if (n.nodeType === 3) { out += n.nodeValue + ' '; return; }
      if (n.nodeType !== 1 || /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE)$/.test(n.tagName)) return;
      if (n.shadowRoot) n.shadowRoot.childNodes.forEach(visit);
      n.childNodes.forEach(visit);
    };
    visit(el);
    return out.replace(/\s+/g, ' ').trim();
  };
  const deepQuery = (el, sel) => {
    const found = [];
    const visit = root => {
      root.querySelectorAll(sel).forEach(e => found.push(e));
      root.querySelectorAll('*').forEach(e => { if (e.shadowRoot) visit(e.shadowRoot); });
    };
    if (el.matches(sel)) found.push(el);
    visit(el);
    if (el.shadowRoot) visit(el.shadowRoot);
    return found;
  };
  const deepContains = (outer, inner) => {
    for (let n = inner; n; n = n.parentNode || n.host) if (n === outer) return true;
    return false;
  };
  const isFramed = window !== window.top;
  const overlayLike = el => {
    if (el.tagName === 'DIALOG' && el.open) return true;
    if (el.getAttribute('role') === 'dialog' || el.getAttribute('role') === 'alertdialog'
        || el.getAttribute('aria-modal') === 'true') return true;
    const pos = getComputedStyle(el).position;
    if (pos === 'fixed') return true;
    // sticky only as a bar along the bottom edge; sticky headers and sidebars are page parts
    if (pos === 'sticky') { const r = el.getBoundingClientRect(); return r.bottom >= vh - 4 && r.top >= vh / 2; }
    return false;
  };

  let candidates = all.filter(el => el.tagName !== 'BODY' && el.tagName !== 'HTML'
                                     && overlayLike(el) && visible(el));
  candidates = candidates.filter(el => !candidates.some(o => o !== el && deepContains(o, el)));
  if (isFramed && candidates.length === 0 && document.body && visible(document.body))
    candidates = [document.body];  // a consent iframe is the banner itself

  const results = [];
  for (const box of candidates) {
    const text = deepText(box);
    if (!text || text.length > 5000 || !STRONG.test(text)) continue;
    // navigation (many links to other pages) is a site part, not a notice
    const pageLinks = deepQuery(box, 'a[href]').filter(a => !/^(#|javascript:)/i.test(a.getAttribute('href')));
    if (pageLinks.length > 8) continue;
    // a form that asks for typing is a newsletter or login prompt, never a consent notice
    const typing = deepQuery(box, 'input[type=email],input[type=password],input[type=text],input:not([type]),textarea')
                   .filter(visible);
    if (typing.length || (BLOCK.test(text) && !/cookie/i.test(text))) {
      results.push({text: text.slice(0, 120), skipped: 'form'});
      continue;
    }
    const buttons = deepQuery(box, 'button,[role=button],input[type=button],input[type=submit],a')
      .filter(b => visible(b) && !b.disabled && !b.hasAttribute('disabled'))
      .map(b => ({el: b, label: clean(b.innerText || b.value || b.getAttribute('aria-label') || '')}))
      .filter(b => b.label && b.label.length <= 40);
    const safe = b => {
      if (b.el.tagName !== 'A' || b.el.getAttribute('role') === 'button') return true;
      const href = (b.el.getAttribute('href') || '').trim();
      // a real link would leave the page; only in-page or script links are pressed
      return href === '' || href.startsWith('#') || href.toLowerCase().startsWith('javascript:');
    };
    let choice = null;
    for (const kind of ORDER) {
      const hit = buttons.find(b => LABELS[kind].test(b.label) && safe(b));
      if (hit) { choice = {kind, ...hit}; break; }
    }
    box.setAttribute('data-sitepdf-consent-box', '1');  // CLEANUP_JS hides it if it stays
    results.push({text: text.slice(0, 120), kind: choice && choice.kind,
                  label: choice && choice.label});
    if (act && choice) {
      choice.el.setAttribute('data-sitepdf-consent', 'press');
      break;  // one press per call; the caller looks again afterwards
    }
  }
  return results;
}
"""

# Release what a dismissed or hidden banner leaves behind: the banner itself if
# it is still showing, a dimming backdrop, a blur on the page, and a scroll lock.
CLEANUP_JS = r"""
() => {
  const vw = innerWidth, vh = innerHeight, done = [];
  const hide = (el, why) => { el.style.setProperty('display', 'none', 'important'); done.push(why); };
  const fixedEls = [];
  const walk = root => root.querySelectorAll('*').forEach(el => {
    if (el.shadowRoot) walk(el.shadowRoot);
    const s = getComputedStyle(el);
    if (s.position === 'fixed' && s.display !== 'none') fixedEls.push(el);
  });
  walk(document);
  for (const el of fixedEls) {
    const r = el.getBoundingClientRect();
    const text = (el.innerText || '').trim();
    const coversAll = r.width >= vw * 0.9 && r.height >= vh * 0.9;
    if (coversAll && text.length < 30) hide(el, 'backdrop');
  }
  const marked = [];
  const mark = root => root.querySelectorAll('*').forEach(el => {
    if (el.shadowRoot) mark(el.shadowRoot);
    if (el.hasAttribute('data-sitepdf-consent-box')) marked.push(el);
  });
  mark(document);
  for (const el of marked) {
    if (el.isConnected && el.getBoundingClientRect().height > 1 && getComputedStyle(el).display !== 'none')
      hide(el, 'banner');
  }
  for (const el of [document.documentElement, document.body]) {
    if (!el) continue;
    const s = getComputedStyle(el);
    if (/hidden|clip/.test(s.overflow + s.overflowY)) {
      el.style.setProperty('overflow', 'visible', 'important'); done.push('scroll-lock');
    }
    if (el === document.body && s.position === 'fixed') {
      el.style.setProperty('position', 'static', 'important');
      el.style.setProperty('top', 'auto', 'important'); done.push('body-fixed');
    }
  }
  for (const el of [document.documentElement, document.body, ...(document.body ? document.body.children : [])]) {
    if (el && /blur/.test(getComputedStyle(el).filter)) {
      el.style.setProperty('filter', 'none', 'important'); done.push('blur');
    }
  }
  return done;
}
"""

# Consent managers that record a choice from script. Each line runs only if
# its global exists; none of them needs the network to close its notice.
CMP_API_JS = r"""
(mode) => {
  const reject = mode !== 'accept', used = [];
  const tryCall = (name, f) => { try { if (f() !== false) used.push(name); } catch (e) {} };
  if (window.OneTrust && OneTrust.RejectAll)
    tryCall('onetrust', () => reject ? OneTrust.RejectAll() : OneTrust.AllowAll());
  if (window.Didomi && Didomi.setUserDisagreeToAll)
    tryCall('didomi', () => reject ? Didomi.setUserDisagreeToAll() : Didomi.setUserAgreeToAll());
  if (window.__ucCmp && __ucCmp.denyAllConsents)
    tryCall('usercentrics', () => reject ? __ucCmp.denyAllConsents() : __ucCmp.acceptAllConsents());
  else if (window.UC_UI && UC_UI.denyAllConsents)
    tryCall('usercentrics-v2', () => (reject ? UC_UI.denyAllConsents() : UC_UI.acceptAllConsents())
                                      .then(() => UC_UI.closeCMP && UC_UI.closeCMP()));
  if (window.Cookiebot && Cookiebot.submitCustomConsent && !Cookiebot.hasResponse)
    tryCall('cookiebot', () => { Cookiebot.submitCustomConsent(!reject, !reject, !reject); Cookiebot.hide(); });
  if (window.klaro && klaro.getManager)
    tryCall('klaro', () => { const m = klaro.getManager(); m.changeAll(!reject); m.saveAndApplyConsents(); });
  if (typeof window.__cmp === 'function' && window.__cmp('consentStatus'))
    tryCall('consentmanager', () => window.__cmp('setConsent', reject ? 0 : 1));
  return used;
}
"""


@dataclass
class ConsentReport:
    found: bool = False
    steps: list[str] = field(default_factory=list)
    reloaded: bool = False  # pressing the notice's button loaded the page again


def _live_frames(page):
    """Frames that hold a document.

    A frame with no address has not loaded one yet, e.g. a loading="lazy"
    frame that was never scrolled to; a script sent to it never answers.
    """
    return [f for f in page.frames if not f.is_detached() and f.url]


# set on the page before a button is pressed; a page that loaded again has lost it
MARK_JS = "() => { window.__sitepdfConsentPage = true; }"
MARKED_JS = "() => window.__sitepdfConsentPage === true"


def _reloaded(page) -> bool:
    try:
        return not page.main_frame.evaluate(MARKED_JS)
    except Exception:
        return True  # the page is loading again right now


def _look(page, *, act: bool, mode: str):
    """Run FIND_JS in every frame; return [(frame, results)] where something was seen."""
    seen = []
    for frame in _live_frames(page):
        try:
            results = frame.evaluate(FIND_JS, {"act": act, "mode": mode})
        except Exception:
            continue  # detached or navigating frame
        if any(not r.get("skipped") for r in results):
            seen.append((frame, results))
    return seen


def dismiss_consent(page, *, mode: str = "reject", settle_ms: int = 400,
                    rounds: int = 2) -> ConsentReport:
    """Click away a cookie consent notice, then release what it left behind.

    Cheap when there is nothing: one small script per frame, no waiting.
    """
    report = ConsentReport()
    if mode == "off" or not _look(page, act=False, mode=mode):
        return report
    report.found = True
    if mode != "hide":
        try:
            used = page.main_frame.evaluate(CMP_API_JS, mode)
        except Exception:
            used = []
        if used:
            report.steps.append("api:" + ",".join(used))
            page.wait_for_timeout(settle_ms)
        try:
            page.main_frame.evaluate(MARK_JS)
        except Exception:
            pass
        for _ in range(rounds):
            pressed = False
            for frame, results in _look(page, act=True, mode=mode):
                target = frame.locator("[data-sitepdf-consent=press]").first
                label = next((r["label"] for r in results if r.get("label")), "")
                try:
                    target.click(timeout=1500)
                except Exception:
                    try:  # covered or moving: a script click still runs the handler
                        target.evaluate("el => el.click()", timeout=1000)
                    except Exception:
                        continue
                report.steps.append(f"click:{label}")
                pressed = True
            if not pressed:
                break
            page.wait_for_timeout(settle_ms)
            if _reloaded(page):
                # e.g. GitBook reloads after a choice. The page is new: nothing
                # here applies to it, and pressing again would reload again.
                report.reloaded = True
                return report
    # the top page, plus any frame that showed a notice
    frames = [page.main_frame] + [f for f, _ in _look(page, act=False, mode=mode)
                                  if f != page.main_frame]
    for frame in frames:
        try:
            done = frame.evaluate(CLEANUP_JS)
        except Exception:
            continue
        report.steps += [f"cleanup:{d}" for d in done]
    return report
