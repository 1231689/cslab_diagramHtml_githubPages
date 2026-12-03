#!/usr/bin/env python3
"""
reqdsl_diagram.py - gera um diagrama legível a partir de um ficheiro ReqDSL.

Uso:
    python reqdsl_diagram.py modelo.reqdsl                 # -> modelo.svg + modelo.html
    python reqdsl_diagram.py modelo.reqdsl -o diagrama     # -> diagrama.svg + diagrama.html

Layout em 3 colunas:   Hazards --leadsTo--> Risks <--mitigates-- Requirements
- Sem dependências (só biblioteca padrão do Python 3.8+).
- Cada ligação sai/chega a um ponto próprio do nó (nunca duas linhas sobrepostas).
- Os nós são ordenados para minimizar cruzamentos (heurística do baricentro).
- Cada ligação tem a cor do Risk de destino, para ser fácil de seguir.
- No .html: passa o rato (ou clica) num nó para isolar as suas ligações.
"""
import argparse
import colorsys
import re
from html import escape
from pathlib import Path

# ----------------------------------------------------------------- parsing
STR = r'"(?:[^"\\]|\\.)*"'
BLOCK = re.compile(r'\b(Requirement|Hazard|Risk)\s+(' + STR + r'|\w+)\s*\{(.*?)\}', re.S)


def unq(s):
    s = s.strip()
    if s.startswith('"') and s.endswith('"'):
        s = s[1:-1].replace('\\"', '"').replace('\\\\', '\\')
    return s


def get_str(body, key):
    m = re.search(r'\b' + key + r'\s+(' + STR + r'|\w+)', body)
    return unq(m.group(1)) if m else None


def get_list(body, key):
    m = re.search(r'\b' + key + r'\s*\(([^)]*)\)', body)
    if not m:
        return []
    return [unq(x) for x in re.findall(STR + r'|\w+', m.group(1))]


def parse(text):
    nodes = {"H": [], "R": [], "Q": []}
    kind_map = {"Requirement": "Q", "Hazard": "H", "Risk": "R"}
    for kw, name, body in BLOCK.findall(text):
        name = unq(name)
        desc = get_str(body, "description") or ""
        rest = body.replace(f'description "{desc}"', "", 1) if desc else body
        n = dict(kind=kind_map[kw], name=name, desc=desc,
                 level=get_str(rest, "level"), priority=get_str(rest, "priority"),
                 status=get_str(rest, "status"), type=get_str(rest, "type"),
                 category=get_str(rest, "category"),
                 verification=get_str(rest, "verificationMethod"),
                 mitigates=get_list(rest, "mitigates"),
                 leadsTo=get_list(rest, "leadsTo"),
                 dependsOn=get_list(rest, "dependsOn"))
        nodes[n["kind"]].append(n)
    return nodes


# ------------------------------------------------------------------ layout
XH, WH = 40, 290
XR, WR = 40 + 290 + 270, 290
XQ, WQ = XR + WR + 310, 380
TOP, BOTTOM_PAD, MINGAP = 90, 40, 10
W_TOTAL = XQ + WQ + 40


def build_edges(nodes):
    risks = {r["name"]: r for r in nodes["R"]}
    reqs = {q["name"]: q for q in nodes["Q"]}
    edges = []  # (src, dst, kind) ; chaves "H:nome", "R:nome", "Q:nome"
    for h in nodes["H"]:
        for t in h["leadsTo"]:
            if t in risks:
                edges.append((f"H:{h['name']}", f"R:{t}", "leadsTo"))
            else:
                print(f"[aviso] {h['name']} leadsTo '{t}' inexistente")
    for q in nodes["Q"]:
        for t in q["mitigates"]:
            if t in risks:
                edges.append((f"Q:{q['name']}", f"R:{t}", "mitigates"))
            else:
                print(f"[aviso] {q['name']} mitigates '{t}' inexistente")
        for t in q["dependsOn"]:
            if t in reqs:
                edges.append((f"Q:{q['name']}", f"Q:{t}", "dependsOn"))
    return edges


def reduce_crossings(nodes, edges, iters=12):
    """Ordena as colunas pelo baricentro dos vizinhos (H e Q <-> R)."""
    cols = {k: list(nodes[k]) for k in "HRQ"}
    adj = {}
    for s, d, k in edges:
        if k == "dependsOn":
            continue
        adj.setdefault(s, []).append(d)
        adj.setdefault(d, []).append(s)

    def frac():
        pos = {}
        for k, lst in cols.items():
            for i, n in enumerate(lst):
                pos[f"{k}:{n['name']}"] = (i + 0.5) / len(lst)
        return pos

    def sort_col(k):
        pos = frac()
        def bc(n):
            key = f"{k}:{n['name']}"
            nb = adj.get(key)
            return sum(pos[x] for x in nb) / len(nb) if nb else pos[key]
        cols[k].sort(key=bc)

    for _ in range(iters):
        sort_col("R")
        sort_col("H")
        sort_col("Q")
    return cols


def layout(cols, edges):
    deg = {}
    for s, d, k in edges:
        deg[s] = deg.get(s, 0) + 1
        deg[d] = deg.get(d, 0) + 1
    for k, lst in cols.items():
        for n in lst:
            d = deg.get(f"{k}:{n['name']}", 0)
            n["h"] = max(42, 7 * d + 14) if k == "R" else max(42, 6 * d + 12)
    hmax = max(sum(n["h"] for n in l) + MINGAP * (len(l) - 1) for l in cols.values() if l)
    pos = {}
    for k, lst in cols.items():
        if not lst:
            continue
        gap = (hmax - sum(n["h"] for n in lst)) / max(len(lst) - 1, 1) if len(lst) > 1 else 0
        y = TOP
        for n in lst:
            n["y"] = y
            n["x"] = {"H": XH, "R": XR, "Q": XQ}[k]
            n["w"] = {"H": WH, "R": WR, "Q": WQ}[k]
            pos[f"{k}:{n['name']}"] = n
            y += n["h"] + gap
    return pos, TOP + hmax + BOTTOM_PAD


def assign_ports(pos, edges):
    """Dá a cada ligação um ponto próprio no lado do nó, ordenado pela altura
    do outro extremo (evita cruzamentos junto aos nós)."""
    def cy(k):
        n = pos[k]
        return n["y"] + n["h"] / 2

    ports = {}   # (edge_idx, 'src'|'dst') -> (x, y)
    groups = {}  # (node_key, side) -> [(other_y, edge_idx, end)]
    for i, (s, d, kind) in enumerate(edges):
        if kind == "leadsTo":          # H(dir) -> R(esq)
            groups.setdefault((s, "R"), []).append((cy(d), i, "src"))
            groups.setdefault((d, "L"), []).append((cy(s), i, "dst"))
        elif kind == "mitigates":      # Q(esq) -> R(dir)
            groups.setdefault((s, "L"), []).append((cy(d), i, "src"))
            groups.setdefault((d, "R"), []).append((cy(s), i, "dst"))
        else:                          # dependsOn: Q(dir) -> Q(dir), arco
            groups.setdefault((s, "R"), []).append((cy(d), i, "src"))
            groups.setdefault((d, "R"), []).append((cy(s), i, "dst"))
    for (key, side), lst in groups.items():
        n = pos[key]
        lst.sort()
        for j, (_, i, end) in enumerate(lst):
            y = n["y"] + n["h"] * (j + 1) / (len(lst) + 1)
            x = n["x"] + (n["w"] if side == "R" else 0)
            ports[(i, end)] = (x, y)
    return ports


# --------------------------------------------------------------- rendering
LEVEL = {"Critical": ("#c0392b", "#ffffff"), "High": ("#f5b7b1", "#222"),
         "Medium": ("#fcf3cf", "#222"), "Low": ("#d5f5e3", "#222")}


def clip(s, n):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def title_of(desc):
    return desc.split(":", 1)[0] if ":" in desc[:80] else desc


def tooltip(n):
    parts = [n["name"], n["desc"]]
    for lbl, key in [("Status", "status"), ("Priority", "priority"), ("Type", "type"),
                     ("Verification", "verificationMethod"), ("Level", "level"),
                     ("Category", "category")]:
        v = n.get(key if key != "verificationMethod" else "verification")
        if v:
            parts.append(f"{lbl}: {v}")
    return "\n".join(p for p in parts if p)


def node_svg(k, n):
    x, y, w, h = n["x"], n["y"], n["w"], n["h"]
    key = f"{k}:{n['name']}"
    if k == "H":
        fill, stroke, tc = "#fff3b0", "#b7950b", "#222"
        l2 = clip(title_of(n["desc"]), 46)
        right = ""
    elif k == "R":
        fill, tc = LEVEL.get(n["level"], ("#eee", "#222"))
        stroke = "#922b21"
        l2 = clip(title_of(n["desc"]), 46)
        right = n["level"] or ""
    else:
        fill, stroke, tc = "#d6eaf8", "#2874a6", "#222"
        l2 = clip(n["desc"], 62)
        right = n["category"] or ""
        if n["priority"] == "Critical":
            stroke = "#c0392b"
    top = y + h / 2 - 7 if h <= 44 else y + 17
    out = [f'<g class="node" data-k="{escape(key)}"><title>{escape(tooltip(n))}</title>',
           f'<rect x="{x}" y="{y:.1f}" width="{w}" height="{h:.1f}" rx="6" fill="{fill}" '
           f'stroke="{stroke}" stroke-width="{2 if n.get("priority") == "Critical" else 1.2}"/>',
           f'<text x="{x + 8}" y="{top:.1f}" font-size="11.5" font-weight="700" fill="{tc}">{escape(n["name"])}</text>']
    if right:
        out.append(f'<text x="{x + w - 8}" y="{top:.1f}" font-size="9.5" text-anchor="end" '
                   f'fill="{tc}" opacity=".75">{escape(clip(right, 30))}</text>')
    out.append(f'<text x="{x + 8}" y="{top + 14:.1f}" font-size="10" fill="{tc}">{escape(l2)}</text></g>')
    return "".join(out)


def risk_colors(cols):
    n = len(cols["R"]) or 1
    cmap = {}
    for i, r in enumerate(sorted(cols["R"], key=lambda r: r["y"])):
        h = (i * 0.618033988) % 1.0          # tons bem espaçados
        rgb = colorsys.hls_to_rgb(h, 0.42, 0.65)
        cmap[f"R:{r['name']}"] = "#%02x%02x%02x" % tuple(int(c * 255) for c in rgb)
    return cmap


def edge_svg(i, e, ports, cmap, pos):
    s, d, kind = e
    (x1, y1), (x2, y2) = ports[(i, "src")], ports[(i, "dst")]
    if kind == "dependsOn":
        bulge = 40 + abs(y2 - y1) * 0.08
        path = f"M{x1:.1f},{y1:.1f} C{x1 + bulge:.1f},{y1:.1f} {x2 + bulge:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"
        color, dash = "#7f8c8d", ' stroke-dasharray="5 3"'
    else:
        xm = (x1 + x2) / 2
        path = f"M{x1:.1f},{y1:.1f} C{xm:.1f},{y1:.1f} {xm:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"
        color, dash = cmap[d], ""
    return (f'<path class="edge" data-s="{escape(s)}" data-t="{escape(d)}" d="{path}" '
            f'stroke="{color}"{dash} marker-end="url(#arr)"/>')


CSS = """
text{font-family:Segoe UI,Helvetica,Arial,sans-serif;pointer-events:none}
.node{cursor:pointer}
.edge{fill:none;stroke-width:1.3;opacity:.55}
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


def render(cols, edges, pos, ports, height, title, interactive):
    cmap = risk_colors(cols)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W_TOTAL}" height="{height:.0f}" '
             f'viewBox="0 0 {W_TOTAL} {height:.0f}"><style>{CSS}</style>',
             '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
             'markerUnits="userSpaceOnUse" orient="auto"><path d="M0,1 L10,5 L0,9 z" fill="context-stroke"/></marker></defs>',
             f'<rect width="100%" height="100%" fill="#ffffff"/>',
             f'<text x="40" y="30" font-size="20" font-weight="700" fill="#111">{escape(title)}</text>',
             f'<text x="{XH}" y="64" class="col">Hazards</text>'
             f'<text x="{XH}" y="78" class="sub">leadsTo →</text>',
             f'<text x="{XR}" y="64" class="col">Risks</text>'
             f'<text x="{XR}" y="78" class="sub">cor das linhas = Risk de destino</text>',
             f'<text x="{XQ}" y="64" class="col">Requirements</text>'
             f'<text x="{XQ}" y="78" class="sub">← mitigates</text>']
    parts += [edge_svg(i, e, ports, cmap, pos) for i, e in enumerate(edges)]
    for k in "HRQ":
        parts += [node_svg(k, n) for n in cols[k]]
    parts.append("</svg>")
    svg = "".join(parts)
    if not interactive:
        return svg
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{escape(title)}</title>'
            f'<style>body{{margin:0;background:#fff}}</style></head><body>{svg}'
            f'<script>{JS}</script></body></html>')


def main():
    ap = argparse.ArgumentParser(description="ReqDSL -> diagrama SVG/HTML")
    ap.add_argument("input", help="ficheiro .reqdsl")
    ap.add_argument("-o", "--output", help="prefixo dos ficheiros de saída")
    a = ap.parse_args()

    src = Path(a.input)
    text = src.read_text(encoding="utf-8")
    m = re.search(r'ReqModel\s+(' + STR + r'|\w+)', text)
    title = unq(m.group(1)) if m else src.stem

    nodes = parse(text)
    edges = build_edges(nodes)
    cols = reduce_crossings(nodes, edges)
    pos, height = layout(cols, edges)
    ports = assign_ports(pos, edges)

    base = Path(a.output) if a.output else src.with_suffix("")
    base.with_suffix(".svg").write_text(render(cols, edges, pos, ports, height, title, False), encoding="utf-8")
    base.with_suffix(".html").write_text(render(cols, edges, pos, ports, height, title, True), encoding="utf-8")
    print(f"{len(nodes['Q'])} requirements, {len(nodes['H'])} hazards, {len(nodes['R'])} risks, "
          f"{len(edges)} ligações")
    print(f"-> {base.with_suffix('.svg')}\n-> {base.with_suffix('.html')}")


if __name__ == "__main__":
    main()
