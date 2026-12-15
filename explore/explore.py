"""Scout run: clicks through the booking flow and saves what it sees to out/."""
import json, pathlib, re, traceback
from playwright.sync_api import sync_playwright

CFG = json.load(open("explore/steps.json", encoding="utf-8"))
OUT = pathlib.Path("out"); OUT.mkdir(exist_ok=True)
log = []

ELEMENTS_JS = """() => Array.from(document.querySelectorAll(
  'a,button,input,select,option,textarea,label,[onclick],[role=button],[role=option],[role=gridcell],td,th,li'))
  .slice(0, 800).map(e => ({tag: e.tagName, id: e.id, name: e.getAttribute('name'),
    type: e.getAttribute('type'), cls: (typeof e.className === 'string' ? e.className : ''),
    text: (e.innerText || e.value || '').trim().replace(/\\s+/g, ' ').slice(0, 100),
    href: e.getAttribute('href'), title: e.getAttribute('title'), aria: e.getAttribute('aria-label'),
    data: Object.fromEntries(Array.from(e.attributes).filter(a => a.name.startsWith('data-')).map(a => [a.name, a.value.slice(0, 80)])),
    bg: getComputedStyle(e).backgroundColor, deco: getComputedStyle(e).textDecorationLine,
    visible: !!(e.offsetWidth || e.offsetHeight)}))"""


def dump(page, tag):
    try:
        page.wait_for_timeout(1500)
        (OUT / f"{tag}.html").write_text(page.content(), encoding="utf-8")
        page.screenshot(path=str(OUT / f"{tag}.png"), full_page=True)
        (OUT / f"{tag}.elements.json").write_text(
            json.dumps(page.evaluate(ELEMENTS_JS), ensure_ascii=False, indent=1), encoding="utf-8")
        log.append({"dump": tag, "url": page.url, "title": page.title()})
    except Exception as e:
        log.append({"dump": tag, "error": repr(e)})


def run_office(p, office):
    net = []
    ctx = p.chromium.launch().new_context(locale="de-DE", timezone_id="Europe/Berlin",
                                          viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    n = [0]

    def on_response(r):
        try:
            req = r.request
            item = {"method": req.method, "url": r.url, "status": r.status, "type": req.resource_type,
                    "post": (req.post_data or "")[:3000], "ctype": r.headers.get("content-type", "")}
            if req.resource_type in ("xhr", "fetch", "document") and "text" in item["ctype"] or "json" in item["ctype"]:
                n[0] += 1
                f = OUT / f"{office}_body_{n[0]:03d}.txt"
                f.write_text(r.text()[:300000], encoding="utf-8")
                item["body_file"] = f.name
            net.append(item)
        except Exception as e:
            net.append({"url": r.url, "error": repr(e)})

    page.on("response", on_response)
    page.on("console", lambda m: net.append({"console": m.type, "text": m.text[:500]}))
    page.goto(CFG["start"], wait_until="networkidle", timeout=60000)
    dump(page, f"{office}_00_start")
    for i, step in enumerate(CFG["steps"], 1):
        try:
            if "select" in step:
                page.select_option(step["select"], CFG["ids"][office])
                log.append({"office": office, "step": i, "spec": step, "selected": CFG["ids"][office]})
                continue
            if "css" in step:
                loc = page.locator(step["css"].replace("{office}", office))
            elif "text" in step:
                target = step["text"].replace("{office}", office)
                loc = page.get_by_text(target, exact=False)
            else:
                loc = page.get_by_role("button", name=re.compile(step["button"]))
                if loc.count() == 0:
                    loc = page.get_by_role("link", name=re.compile(step["button"]))
            cnt = loc.count()
            log.append({"office": office, "step": i, "spec": step, "matches": cnt})
            if cnt == 0:
                if step.get("optional"):
                    continue
                dump(page, f"{office}_{i:02d}_notfound")
                break
            loc.first.scroll_into_view_if_needed(timeout=5000)
            loc.first.click(timeout=10000)
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            dump(page, f"{office}_{i:02d}_after")
        except Exception:
            log.append({"office": office, "step": i, "error": traceback.format_exc()[-1500:]})
            dump(page, f"{office}_{i:02d}_error")
            break
    (OUT / f"{office}_network.json").write_text(json.dumps(net, ensure_ascii=False, indent=1), encoding="utf-8")
    ctx.close()


with sync_playwright() as p:
    for office in CFG["offices"]:
        try:
            run_office(p, office)
        except Exception:
            log.append({"office": office, "fatal": traceback.format_exc()[-2000:]})
(OUT / "log.json").write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(log, ensure_ascii=False, indent=1))
