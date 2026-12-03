#!/usr/bin/env python3
"""
ucdsl_diagram.py - gera um diagrama legível a partir de um ficheiro UcDsl (use cases).

Uso:
    python3 ucdsl_diagram.py usecases.ucdsl
    python3 ucdsl_diagram.py usecases.ucdsl --req modelo.reqdsl     # mostra descrições dos requirements
    python3 ucdsl_diagram.py usecases.ucdsl -o diagrama --keep-order

Layout em 3 colunas:   Actors --- Use Cases ..> Requirements (refine)
- Sem dependências (só biblioteca padrão do Python 3.8+).
- Cada ligação tem o seu ponto próprio no nó (nunca duas linhas sobrepostas).
- Cada linha tem a cor do Use Case a que pertence (associação e refine).
- No .html: passa o rato (ou clica) num nó para isolar as suas ligações.
"""
import argparse
import colorsys
import re
from html import escape
from pathlib import Path

STR = r'"(?:[^"\\]|\\.)*"'
ITEM = STR + r'|\w+'


def unq(s):
    s = s.strip()
    if s.startswith('"') and s.endswith('"'):
        s = s[1:-1].replace('\\"', '"').replace('\\\\', '\\')
    return s


def get_str(body, key):
    m = re.search(r'\b' + key + r'\s+(' + STR + r'|\w+)', body or "")
    return unq(m.group(1)) if m else None


def get_list(body, key):
    m = re.search(r'\b' + key + r'\s*\(([^)]*)\)', body or "")
    return [unq(x) for x in re.findall(ITEM, m.group(1))] if m else []


# ----------------------------------------------------------------- parsing
BLOCK = re.compile(r'\b(UseCase|Actor)\s+(' + STR + r'|\w+)\s*(?:\{(.*?)\})?', re.S)


def parse_uc(text):
    ucs, actors = {}, {}
    for kw, name, body in BLOCK.findall(text):
        name = unq(name)
        if kw == "UseCase":
            ucs[name] = dict(desc=get_str(body, "description") or "",
                             refine=[r.rsplit(".", 1)[-1] for r in get_list(body, "refine")],
                             actors=get_list(body, "actors"))
        else:
            actors[name] = dict(usecases=get_list(body, "usecases"))
    m = re.search(r'displayRefine\s+(true|false)', text)
    return ucs, actors, (m.group(1) == "true") if m else False


def parse_req(text):
    reqs = {}
    for name, body in re.findall(r'\bRequirement\s+(' + STR + r'|\w+)\s*\{(.*?)\}', text, re.S):
        reqs[unq(name)] = dict(desc=get_str(body, "description") or "",
                               category=get_str(body, "category"),
                               priority=get_str(body, "priority"))
    return reqs


# ------------------------------------------------------------------- graph
def build(ucs, actors, with_refine, reqs):
    pairs = []  # (actor, uc) únicos, vindos dos dois lados (como no conversor Java)
    seen = set()
    for uc, d in ucs.items():
        for a in d["actors"]:
            if (a, uc) not in seen:
                seen.add((a, uc)); pairs.append((a, uc))
    for a, d in actors.items():
        for uc in d["usecases"]:
            if (a, uc) not in seen:
                seen.add((a, uc)); pairs.append((a, uc))
    names_a = list(actors)
    for a, uc in pairs:
        if uc not in ucs:
            print(f"[aviso] Actor {a} refere UseCase inexistente '{uc}'")
        if a not in names_a:
            names_a.append(a)  # ator implícito
    pairs = [(a, u) for a, u in pairs if u in ucs]

    req_names = []
    if with_refine:
        for d in ucs.values():
            for r in d["refine"]:
                if r not in req_names:
                    req_names.append(r)
                    if reqs and r not in reqs:
                        print(f"[aviso] requirement '{r}' não existe no ficheiro --req")

    nodes = {"A": [], "U": [], "Q": []}
    for a in names_a:
        ucl = [u for x, u in pairs if x == a]
        nodes["A"].append(dict(key=f"A:{a}", kind="A", name=a, sub="",
                               tip=f"Actor {a}\nUse cases: {', '.join(ucl)}"))
    for u, d in ucs.items():
        al = [a for a, x in pairs if x == u]
        rl = d["refine"] if with_refine else []
        tip = f"{u}: {d['desc']}\nActors: {', '.join(al)}"
        if rl:
            tip += f"\nRefine: {', '.join(rl)}"
        nodes["U"].append(dict(key=f"U:{u}", kind="U", name=u, sub=d["desc"], tip=tip))
    for r in req_names:
        info = (reqs or {}).get(r, {})
        tip = r + (f"\n{info['desc']}" if info.get("desc") else "")
        if info.get("priority"):
            tip += f"\nPriority: {info['priority']}"
        used = [u for u, d in ucs.items() if r in d["refine"]]
        tip += f"\nRefinado por: {', '.join(used)}"
        nodes["Q"].append(dict(key=f"Q:{r}", kind="Q", name=r, sub=info.get("desc", ""),
                               right=info.get("category") or "", tip=tip,
                               crit=info.get("priority") == "Critical"))
    edges = [(f"A:{a}", f"U:{u}", "assoc") for a, u in pairs]
    if with_refine:
        edges += [(f"U:{u}", f"Q:{r}", "refine") for u, d in ucs.items() for r in d["refine"]]
    return nodes, edges


def order(cols, edges, keep_order, iters=12):
    adj = {}
    for s, d, _ in edges:
        adj.setdefault(s, []).append(d)
        adj.setdefault(d, []).append(s)

    def pos():
        return {n["key"]: (i + .5) / len(l) for l in cols.values() for i, n in enumerate(l)}

    def sort(k):
        p = pos()
        cols[k].sort(key=lambda n: sum(p[x] for x in adj[n["key"]]) / len(adj[n["key"]])
                     if n["key"] in adj else p[n["key"]])

    for _ in range(iters):
        sort("A")
        if "Q" in cols and cols["Q"]:
            sort("Q")
        if not keep_order:
            sort("U")


# ------------------------------------------------------------------ layout
TOP, PAD, MINGAP = 90, 40, 10


def layout(cols, edges, has_q, wq):
    XA, WA = 40, 230
    XU, WU = XA + WA + 260, 340
    XQ = XU + WU + 300
    geo = {"A": (XA, WA), "U": (XU, WU), "Q": (XQ, wq)}
    total_w = (XQ + wq if has_q else XU + WU) + 40

    deg = {}  # grau por lado
    for s, d, k in edges:
        deg[(s, "R")] = deg.get((s, "R"), 0) + 1
        deg[(d, "L")] = deg.get((d, "L"), 0) + 1
    for k, lst in cols.items():
        for n in lst:
            m = max(deg.get((n["key"], "L"), 0), deg.get((n["key"], "R"), 0))
            n["h"] = max(46 if k == "U" else 40, 7 * m + 14)
            n["x"], n["w"] = geo[k]
    cl = [l for l in cols.values() if l]
    hmax = max(sum(n["h"] for n in l) + MINGAP * (len(l) - 1) for l in cl)
    pos = {}
    for lst in cl:
        gap = (hmax - sum(n["h"] for n in lst)) / (len(lst) - 1) if len(lst) > 1 else 0
        y = TOP
        for n in lst:
            n["y"] = y
            pos[n["key"]] = n
            y += n["h"] + gap
    return pos, TOP + hmax + PAD, total_w, geo


def ports(pos, edges):
    cy = lambda k: pos[k]["y"] + pos[k]["h"] / 2
    groups, out = {}, {}
    for i, (s, d, _) in enumerate(edges):
        groups.setdefault((s, "R"), []).append((cy(d), i, "src"))
        groups.setdefault((d, "L"), []).append((cy(s), i, "dst"))
    for (key, side), lst in groups.items():
        n = pos[key]
        lst.sort()
        for j, (_, i, end) in enumerate(lst):
            out[(i, end)] = (n["x"] + (n["w"] if side == "R" else 0),
                             n["y"] + n["h"] * (j + 1) / (len(lst) + 1))
    return out


# --------------------------------------------------------------- rendering
def clip(s, n):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


STYLE = {"A": ("#e8daef", "#6c3483"), "U": ("#fdfefe", "#2c3e50"), "Q": ("#d6eaf8", "#2874a6")}


def node_svg(n):
    x, y, w, h, k = n["x"], n["y"], n["w"], n["h"], n["kind"]
    fill, stroke = STYLE[k]
    if n.get("crit"):
        stroke = "#c0392b"
    sub = clip(n["sub"], 52 if k == "U" else 64)
    cy = y + h / 2
    l1 = cy - 3 if sub else cy + 4
    o = [f'<g class="node" data-k="{escape(n["key"])}"><title>{escape(n["tip"])}</title>',
         f'<rect x="{x}" y="{y:.1f}" width="{w}" height="{h:.1f}" rx="{h / 2 if k == "A" and h < 50 else 6}" '
         f'fill="{fill}" stroke="{stroke}" stroke-width="{2 if n.get("crit") else 1.3}"/>',
         f'<text x="{x + 10}" y="{l1:.1f}" font-size="11.5" font-weight="700" fill="#222">{escape(n["name"])}</text>']
    if n.get("right"):
        o.append(f'<text x="{x + w - 8}" y="{l1:.1f}" font-size="9.5" text-anchor="end" fill="#555">'
                 f'{escape(clip(n["right"], 28))}</text>')
    if sub:
        o.append(f'<text x="{x + 10}" y="{l1 + 14:.1f}" font-size="10" fill="#333">{escape(sub)}</text>')
    return "".join(o) + "</g>"


CSS = """
text{font-family:Segoe UI,Helvetica,Arial,sans-serif;pointer-events:none}
.node{cursor:pointer}
.edge{fill:none;stroke-width:1.3;opacity:.6}
.edge.refine{stroke-dasharray:5 3}
.col{font-size:15px;font-weight:700;fill:#333}
.sub{font-size:11px;fill:#777}
.focus .edge{opacity:.05}
.focus .edge.on{opacity:1;stroke-width:2.8}
.focus .node{opacity:.22}
.focus .node.on{opacity:1}
"""

JS = """
const svg=document.querySelector('svg'),E=[...svg.querySelectorAll('.edge')],N=[...svg.querySelectorAll('.node')];
let lock=null;
function focus(k){const keep=new Set([k]);svg.classList.add('focus');
 E.forEach(e=>{const on=e.dataset.s===k||e.dataset.t===k;e.classList.toggle('on',on);if(on){keep.add(e.dataset.s);keep.add(e.dataset.t)}});
 N.forEach(n=>n.classList.toggle('on',keep.has(n.dataset.k)));}
function clear(){svg.classList.remove('focus')}
N.forEach(n=>{n.addEventListener('mouseenter',()=>{if(!lock)focus(n.dataset.k)});
 n.addEventListener('mouseleave',()=>{if(!lock)clear()});
 n.addEventListener('click',ev=>{ev.stopPropagation();if(lock===n.dataset.k){lock=null;clear()}else{lock=n.dataset.k;focus(lock)}})});
document.addEventListener('click',()=>{lock=null;clear()});
"""


def render(cols, edges, pos, prt, height, width, geo, title, interactive, has_q):
    ucs_sorted = sorted(cols["U"], key=lambda n: n["y"])
    color = {}
    for i, n in enumerate(ucs_sorted):
        r, g, b = colorsys.hls_to_rgb((i * 0.618033988) % 1.0, 0.42, 0.65)
        color[n["key"]] = "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))

    p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height:.0f}" '
         f'viewBox="0 0 {width} {height:.0f}"><style>{CSS}</style>',
         '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
         'markerUnits="userSpaceOnUse" orient="auto"><path d="M0,1 L10,5 L0,9 z" fill="context-stroke"/></marker></defs>',
         '<rect width="100%" height="100%" fill="#fff"/>',
         f'<text x="40" y="30" font-size="20" font-weight="700" fill="#111">{escape(title)}</text>',
         f'<text x="{geo["A"][0]}" y="64" class="col">Actors</text>',
         f'<text x="{geo["U"][0]}" y="64" class="col">Use Cases</text>'
         f'<text x="{geo["U"][0]}" y="78" class="sub">cor das linhas = Use Case</text>']
    if has_q:
        p.append(f'<text x="{geo["Q"][0]}" y="64" class="col">Requirements</text>'
                 f'<text x="{geo["Q"][0]}" y="78" class="sub">← refine (tracejado)</text>')
    for i, (s, d, kind) in enumerate(edges):
        (x1, y1), (x2, y2) = prt[(i, "src")], prt[(i, "dst")]
        xm = (x1 + x2) / 2
        c = color[d if kind == "assoc" else s]
        mk = ' marker-end="url(#arr)"' if kind == "refine" else ""
        p.append(f'<path class="edge {kind}" data-s="{escape(s)}" data-t="{escape(d)}" stroke="{c}"{mk} '
                 f'd="M{x1:.1f},{y1:.1f} C{xm:.1f},{y1:.1f} {xm:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"/>')
    for lst in cols.values():
        p += [node_svg(n) for n in lst]
    p.append("</svg>")
    svg = "".join(p)
    if not interactive:
        return svg
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{escape(title)}</title>'
            f'<style>body{{margin:0;background:#fff}}</style></head><body>{svg}<script>{JS}</script></body></html>')


def main():
    ap = argparse.ArgumentParser(description="UcDsl -> diagrama SVG/HTML")
    ap.add_argument("input", help="ficheiro do modelo de use cases")
    ap.add_argument("--req", help="ficheiro .reqdsl (opcional) para mostrar descrições dos requirements")
    ap.add_argument("--refine", choices=["auto", "yes", "no"], default="auto",
                    help="mostrar requirements refinados (auto = segue displayRefine do modelo)")
    ap.add_argument("--keep-order", action="store_true",
                    help="manter os Use Cases pela ordem do ficheiro (só reordena atores e requirements)")
    ap.add_argument("-o", "--output", help="prefixo dos ficheiros de saída")
    a = ap.parse_args()

    src = Path(a.input)
    text = src.read_text(encoding="utf-8")
    m = re.search(r'UCModel\s+(' + STR + r'|\w+)', text)
    title = unq(m.group(1)) if m else src.stem

    ucs, actors, disp = parse_uc(text)
    with_refine = disp if a.refine == "auto" else a.refine == "yes"
    reqs = parse_req(Path(a.req).read_text(encoding="utf-8")) if a.req else None

    nodes, edges = build(ucs, actors, with_refine, reqs)
    cols = {k: v for k, v in nodes.items() if k != "Q" or with_refine}
    order(cols, edges, a.keep_order)
    wq = 380 if reqs else 150
    pos, height, width, geo = layout(cols, edges, with_refine, wq)
    prt = ports(pos, edges)

    base = Path(a.output) if a.output else src.with_suffix("")
    for ext, inter in ((".svg", False), (".html", True)):
        base.with_suffix(ext).write_text(
            render(cols, edges, pos, prt, height, width, geo, title, inter, with_refine), encoding="utf-8")
    print(f"{len(nodes['A'])} actors, {len(nodes['U'])} use cases, {len(nodes['Q']) if with_refine else 0} "
          f"requirements, {len(edges)} ligações (refine {'ligado' if with_refine else 'desligado'})")
    print(f"-> {base.with_suffix('.svg')}\n-> {base.with_suffix('.html')}")


if __name__ == "__main__":
    main()
