"""Build the link-preview image: assets/social-preview.svg (the source) and assets/social-preview.png (1200 x 630).

Run it once per release (not on the weekly scan), after the data and the template are final:

  python tools/build_preview.py

It builds the page into a temporary folder, opens it in Chromium (Playwright) in the dark theme at 1440 x 900, and
copies the start ring exactly as the page draws it: the same data, bubble sizes, counts, icons and labels. The ring's
computed styles are written onto its elements, so the SVG stands on its own. The left side quotes the scenario count
from the data. Then it renders the SVG to the PNG, checks that no text leaves the image or runs into the ring, and
copies the PNG to dist/ (build_page.py copies it there too, and the deploy workflow publishes it next to the page).

Needs Python Playwright with Chromium (pip install playwright; python -m playwright install chromium). This is a
release tool, so it is not part of scanner/, which stays standard library only. The page never loads the image.
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scanner"))
import build_page  # noqa: E402

W, H = 1200, 630
DARK = {"bg": "#171513", "ink": "#ece8e2", "mute": "#a49d94", "rule": "#3b3631"}
FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif'   # the page's body stack
RING_BOX = (612, 22, 1180, 608)   # x0, y0, x1, y1: where the ring (with its labels) is fitted
LEFT = 64
SITE = "thatm365guy.github.io"

# Copies the start ring from the live page: every visible element under #vp, with its computed styles as attributes.
EXTRACT_JS = r"""() => {
  const vp = document.querySelector('#vp');
  const props = ['fill','fill-opacity','stroke','stroke-width','stroke-dasharray','stroke-opacity','stroke-linecap',
                 'stroke-linejoin','paint-order','font-family','font-size','font-weight'];
  const skip = new Set(['links', 'tags', 'route']);
  function copy(el){
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return null;
    if (el.getAttribute('opacity') === '0' || skip.has(el.id)) return null;
    const c = document.createElementNS('http://www.w3.org/2000/svg', el.tagName);
    for (const a of el.attributes) if (!/^(class|id|style|tabindex|role|data-|aria-|display)/.test(a.name)) c.setAttribute(a.name, a.value);
    if (parseFloat(cs.opacity) < 1) c.setAttribute('opacity', cs.opacity);
    if (el.tagName !== 'g') for (const p of props) { const v = cs.getPropertyValue(p); if (v && v !== 'normal') c.setAttribute(p, v); }
    for (const n of el.childNodes) {
      if (n.nodeType === 3) c.appendChild(document.createTextNode(n.data));
      else if (n.nodeType === 1) { const k = copy(n); if (k) c.appendChild(k); }
    }
    return c;
  }
  const out = copy(vp), ser = new XMLSerializer();
  const b = vp.getBBox();
  const labels = [...document.querySelectorAll('#items .it.svc')].filter(g => g.style.display !== 'none').length;
  return {markup: [...out.childNodes].map(n => ser.serializeToString(n)).join(''), box: {x: b.x, y: b.y, w: b.width, h: b.height}, services: labels};
}"""

# Wraps the description, sizes the pills and checks that every piece of text stays inside the image and clear of the ring.
LAYOUT_JS = r"""(args) => {
  const svg = document.querySelector('svg'), NS = 'http://www.w3.org/2000/svg';
  const d = svg.querySelector('#desc'), words = d.textContent.split(' '); d.textContent = '';
  let line = document.createElementNS(NS, 'tspan'); line.setAttribute('x', args.left); d.appendChild(line);
  let lines = 1;
  for (const w of words) {
    const before = line.textContent; line.textContent = before ? before + ' ' + w : w;
    if (line.getComputedTextLength() > args.width && before) {
      line.textContent = before; line = document.createElementNS(NS, 'tspan');
      line.setAttribute('x', args.left); line.setAttribute('dy', args.lh); line.textContent = w; d.appendChild(line); lines++;
    }
  }
  let x = args.left; const py = +d.getAttribute('y') + (lines - 1)*args.lh + 34;
  svg.querySelectorAll('.pill').forEach(g => {
    const t = g.querySelector('text'), r = g.querySelector('rect'), w = t.getComputedTextLength() + 36;
    r.setAttribute('x', x); r.setAttribute('y', py); r.setAttribute('width', w);
    t.setAttribute('x', x + w/2); t.setAttribute('y', py + 26); x += w + 12;
  });
  const ring = svg.querySelector('#ring').getBoundingClientRect(), bad = [];
  svg.querySelectorAll('text').forEach(t => {
    const r = t.getBoundingClientRect();
    if (r.left < 0 || r.top < 0 || r.right > args.W || r.bottom > args.H) bad.push('outside the image: ' + t.textContent.trim().slice(0, 40));
    if (!t.closest('#ring') && r.right > ring.left - 8) bad.push('runs into the ring: ' + t.textContent.trim().slice(0, 40));
  });
  svg.querySelectorAll('[class]').forEach(e => e.removeAttribute('class'));
  svg.querySelectorAll('[id]').forEach(e => { if (e.id !== 'mgc-mark') e.removeAttribute('id'); });
  return {bad, lines, svg: svg.outerHTML};
}"""


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def compose(ring: dict, mark: str, scenarios: int) -> str:
    x0, y0, x1, y1 = RING_BOX
    b = ring["box"]
    k = min((x1 - x0) / b["w"], (y1 - y0) / b["h"])
    tx = (x0 + x1) / 2 - (b["x"] + b["w"] / 2) * k
    ty = (y0 + y1) / 2 - (b["y"] + b["h"] / 2) * k
    c = DARK
    desc = f"Every Microsoft Graph API on one map, with {scenarios} security and Purview scenarios."
    pill = lambda t: (f'<g class="pill"><rect height="40" rx="20" fill="none" stroke="{c["mute"]}" stroke-width="1.5"/>'
                      f'<text text-anchor="middle" font-size="18" font-weight="600" fill="{c["ink"]}">{esc(t)}</text></g>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="{esc(FONT)}">'
            f'<title>M365 Graph Cartographer</title><defs>{mark}</defs>'
            f'<rect width="{W}" height="{H}" fill="{c["bg"]}"/>'
            f'<use href="#mgc-mark" x="{LEFT - 4}" y="44" width="56" height="56" color="{c["ink"]}"/>'
            f'<text x="{LEFT + 62}" y="79" font-size="20" font-weight="600" fill="{c["mute"]}">Free community tool</text>'
            f'<text font-size="62" font-weight="800" fill="{c["ink"]}" letter-spacing="-0.5">'
            f'<tspan x="{LEFT}" y="196">M365 Graph</tspan><tspan x="{LEFT}" y="266">Cartographer</tspan></text>'
            f'<text id="desc" x="{LEFT}" y="326" font-size="26" fill="{c["ink"]}">{esc(desc)}</text>'
            f'{pill("Least-privilege permissions")}{pill("Read-only scripts")}'
            f'<text x="{LEFT}" y="588" font-size="18" fill="{c["mute"]}">{SITE} · no sign-up · no tracking</text>'
            f'<g id="ring" transform="translate({tx:.1f} {ty:.1f}) scale({k:.4f})">{ring["markup"]}</g></svg>')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", default=os.path.join(ROOT, "data", "graph-map.json"))
    ap.add_argument("--out", default=os.path.join(ROOT, "assets"), help="folder for social-preview.svg and .png")
    ap.add_argument("--dist", default=os.path.join(ROOT, "dist"), help="also copy the PNG here (empty to skip)")
    a = ap.parse_args(argv)
    from playwright.sync_api import sync_playwright   # a release dependency only

    with open(a.data, encoding="utf-8") as f:
        scenarios = build_page.head_values(json.load(f))["scenarios"]
    with open(os.path.join(ROOT, "web", "template.html"), encoding="utf-8") as f:
        mark = re.search(r'<symbol id="mgc-mark".*?</symbol>', f.read(), re.S).group(0)
    tmp = tempfile.mkdtemp(prefix="mgc-preview-")
    try:
        page_file = os.path.join(tmp, "index.html")
        build_page.main(["--data", a.data, "--out", page_file, "--preview", ""])
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark", device_scale_factor=1)
            page = ctx.new_page()
            page.goto(pathlib.Path(page_file).as_uri())
            page.wait_for_function("document.querySelectorAll('#items .it.svc').length > 0 && !!document.querySelector('#items .it.hub').getAttribute('transform')")
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(600)   # the first layout is instant; this lets the font re-layout settle
            ring = page.evaluate(EXTRACT_JS)
            svg = compose(ring, mark, scenarios)
            out = ctx.new_page()
            out.set_viewport_size({"width": W, "height": H})
            out.set_content(f'<!DOCTYPE html><html><body style="margin:0;background:{DARK["bg"]}">{svg}</body></html>')
            out.evaluate("document.fonts.ready")
            res = out.evaluate(LAYOUT_JS, {"left": LEFT, "width": RING_BOX[0] - LEFT - 40, "lh": 36, "W": W, "H": H})
            if res["bad"]:
                raise SystemExit("build_preview: " + "; ".join(res["bad"]))
            os.makedirs(a.out, exist_ok=True)
            svg_path, png_path = os.path.join(a.out, "social-preview.svg"), os.path.join(a.out, build_page.PREVIEW_NAME)
            with open(svg_path, "w", encoding="utf-8", newline="\n") as f:
                f.write('<?xml version="1.0" encoding="UTF-8"?>\n<!-- Made by tools/build_preview.py from the start ring. '
                        'Rebuild it, don\'t edit it. -->\n' + res["svg"] + "\n")
            out.locator("svg").screenshot(path=png_path)
            browser.close()
        if a.dist:
            os.makedirs(a.dist, exist_ok=True)
            shutil.copyfile(png_path, os.path.join(a.dist, build_page.PREVIEW_NAME))
        print(f"wrote {svg_path} and {png_path} ({W} x {H}; {ring['services']} services, {scenarios} scenarios, "
              f"description on {res['lines']} lines)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
