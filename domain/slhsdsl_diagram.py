#!/usr/bin/env python3
"""
slhsdsl_diagram.py - gera um diagrama legível a partir de um modelo SlhsDsl.

Uso:
    python3 slhsdsl_diagram.py SmartLighteningAndHeatingSystem.slhsdsl
    python3 slhsdsl_diagram.py modelo.slhsdsl -o diagrama --no-checks

Gera <nome>.svg (imagem) e <nome>.html (interativo: passa o rato / clica num
servidor ou numa sala para isolar as suas ligações).

Disposição (esquerda -> direita):
    Servidores (Node-RED, broker MQTT, servidor de serviço mínimo)  ->  Salas
    Cada sala é um cartão: os 2 ESP32 (MAIN / REDUNDANT) com sensores e estado,
    a ligação BLE entre eles, e os atuadores + preferências.

Ligações desenhadas (cada uma com o seu ponto próprio, sem sobreposições):
    Node-RED --mqttBrokerConnection--> broker
    sala --deviceData--> broker          (tópico, a cheio, verde-azulado)
    broker --userPreferences--> sala     (tópico, tracejado, laranja)
    ESP32 ativo --controla--> atuadores  (verde)
    ESP32 <-BLE-> ESP32                  (verde = ligado, vermelho = falhou)

Verificações: aplica ao modelo as mesmas regras das invariantes OCL do metamodelo
(ex.: um MAIN e um REDUNDANT por sala, só um ESP32 ativo, failover consoante o BLE,
histerese do heater, convenção dos tópicos...). Falhas aparecem com um aviso no
diagrama e na consola. Sem dependências (só biblioteca padrão do Python 3.8+).
"""
import argparse
import re
import sys
from html import escape as esc
from pathlib import Path

# tipos de objeto da gramática SlhsDsl (distinguem "chave Tipo Nome {" de "chave valor")
TYPES = {"MQTTBroker", "MinimumServiceServer", "NodeRedServer", "Room", "ESP32Device",
         "TemperatureSensor", "LuminositySensor", "BlindActuator", "ArtificialLight",
         "Heater", "Preferences"}

# ================================================================== parser
TOKEN = re.compile(
    r'''\s+|//[^\n]*|/\*.*?\*/
        |(?P<STR>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
        |(?P<NUM>-?\d+(?:\.\d+)?(?:[eE]-?\d+)?)
        |(?P<ID>\^?[A-Za-z_][A-Za-z0-9_]*)
        |(?P<L>\{)|(?P<R>\})''', re.S | re.X)


def tokenize(text):
    out, pos = [], 0
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            line = text.count("\n", 0, pos) + 1
            raise SyntaxError(f"carácter inesperado {text[pos]!r} na linha {line}")
        pos = m.end()
        if m.lastgroup:
            out.append((m.lastgroup, m.group(m.lastgroup)))
    return out


def conv(tok):
    kind, v = tok
    if kind == "STR":
        return v[1:-1].replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\")
    if kind == "NUM":
        return float(v) if re.search(r"[.eE]", v) else int(v)
    if v in ("true", "false"):
        return v == "true"
    return v.lstrip("^")


def parse_obj(t, i):
    """Tipo Nome { corpo }  ->  (dict, índice a seguir ao '}')"""
    typ, name = t[i][1], conv(t[i + 1])
    if t[i + 2][0] != "L":
        raise SyntaxError(f"esperava '{{' depois de {typ} {name}")
    body, j = parse_body(t, i + 3)
    if j >= len(t) or t[j][0] != "R":
        raise SyntaxError(f"falta '}}' no fim de {typ} {name}")
    body.update(type=typ, name=name)
    return body, j + 1


def parse_body(t, i):
    d = {"p": {}, "o": {}, "l": {}}
    while i < len(t) and t[i][0] != "R":
        key = t[i][1]
        if i + 1 >= len(t):
            raise SyntaxError(f"fim inesperado depois de '{key}'")
        if t[i + 1][0] == "L":                                  # rooms { ... } / devices { ... }
            items, j = [], i + 2
            while j < len(t) and t[j][0] != "R":
                obj, j = parse_obj(t, j)
                items.append(obj)
            d["l"][key] = items
            i = j + 1
        elif t[i + 1][1] in TYPES and i + 3 < len(t) and t[i + 3][0] == "L":   # chave Tipo Nome {
            d["o"][key], i = parse_obj(t, i + 1)
        else:                                                    # chave valor
            d["p"][key] = conv(t[i + 1])
            i += 2
    return d, i


def parse_model(text):
    t = tokenize(text)
    if not t or t[0][1] != "SlhsModel":
        raise SyntaxError("o ficheiro tem de começar por 'SlhsModel <nome> {'")
    obj, _ = parse_obj(t, 0)
    return obj


def P(d, k, default=None):
    return d["p"].get(k, default) if d else default


def O(d, k):
    return d["o"].get(k) if d else None


def L(d, k):
    return d["l"].get(k, []) if d else []


# ================================================================ verificações
NAME_RE = r"[A-Za-z0-9_-]+"
MAC_RE = r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}"


def run_checks(m):
    res = {"n": 0, "bad": []}

    def chk(scope, inv, ok, msg=""):
        res["n"] += 1
        if not ok:
            res["bad"].append((scope, inv, msg))

    def num(v, default=0.0):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else default

    broker, backup, node = O(m, "mqttBroker"), O(m, "minimumServiceServer"), O(m, "nodeRedServer")
    rooms = L(m, "rooms")
    bname = P(m, "buildingName")

    if bname is not None:
        chk("sys", "ValidBuildingName", re.fullmatch(NAME_RE, bname) is not None, f"'{bname}'")
    names = [r["name"] for r in rooms]
    chk("sys", "UniqueRoomNames", len(names) == len(set(names)), "há nomes de sala repetidos")
    for s in (broker, backup, node):
        if s and P(s, "port") is not None:
            chk(f"S:{s['name']}", "ValidPort", 0 < num(P(s, "port")) <= 65535, f"porta {P(s, 'port')}")
    if broker and backup:
        same = P(broker, "host") == P(backup, "host") and P(broker, "port") == P(backup, "port")
        chk(f"S:{backup['name']}", "DistinctServers", not same, "mesmo host e porta que o broker")
    if node:
        chk(f"S:{node['name']}", "NodeRedUsesSystemBroker",
            broker is not None and P(node, "mqttBrokerConnection") == broker["name"],
            f"liga a '{P(node, 'mqttBrokerConnection')}'")

    for r in rooms:
        R = f"R:{r['name']}"
        devs = L(r, "devices")
        dn = [d["name"] for d in devs]
        mains = [d for d in devs if P(d, "role") == "MAIN"]
        reds = [d for d in devs if P(d, "role") == "REDUNDANT"]
        chk(R, "ValidRoomName", re.fullmatch(NAME_RE, r["name"]) is not None, f"'{r['name']}'")
        chk(R, "HasActuatorsAndPreferences",
            all(O(r, k) for k in ("blindActuator", "artificialLight", "heater", "preferences")),
            "falta persiana, luz, heater ou preferências")
        chk(R, "ExactlyTwoDevices", len(devs) == 2, f"tem {len(devs)}")
        chk(R, "OneMainOneRedundant", len(mains) == 1 and len(reds) == 1,
            f"{len(mains)} MAIN e {len(reds)} REDUNDANT")
        actives = [d for d in devs if P(d, "active", False)]
        chk(R, "SingleActiveController", len(actives) == 1, f"{len(actives)} ESP32 ativos")
        ad = P(r, "activeDevice")
        chk(R, "ActiveDeviceBelongsToRoom", ad in dn, f"activeDevice = {ad}")
        ad_dev = next((d for d in devs if d["name"] == ad), None)
        if ad_dev:
            link_up = all(P(d, "bleConnected", False) for d in devs)
            want = "MAIN" if link_up else "REDUNDANT"
            chk(R, "ActiveFollowsBleLink", P(ad_dev, "role") == want,
                f"BLE {'ligado' if link_up else 'falhou'}: devia mandar o {want}")
        margins = {num(P(d, "temperatureMargin", 3.0)) for d in devs}
        chk(R, "SameTemperatureMargin", len(margins) <= 1, f"margens {sorted(margins)}")
        if bname is not None:
            chk(R, "TopicsFollowConvention",
                P(r, "userPreferencesTopic") == f"/{bname}/{r['name']}/userPreferences" and
                P(r, "deviceDataTopic") == f"/{bname}/{r['name']}/deviceData",
                f"esperado /{bname}/{r['name']}/(userPreferences|deviceData)")
        # gamas
        b, lt, ht, pf = O(r, "blindActuator"), O(r, "artificialLight"), O(r, "heater"), O(r, "preferences")
        if b and P(b, "angle") is not None:
            chk(R, "ValidServoAngle", 0 <= num(P(b, "angle")) <= 180, f"ângulo {P(b, 'angle')}")
        if lt and P(lt, "brightness") is not None:
            chk(R, "ValidDutyCycle", 0 <= num(P(lt, "brightness")) <= 100, f"brilho {P(lt, 'brightness')}")
        if pf and P(pf, "targetTemperature") is not None:
            chk(R, "ValidTargetTemperature", 10 <= num(P(pf, "targetTemperature")) <= 30,
                f"alvo {P(pf, 'targetTemperature')}")
        if pf and P(pf, "targetLuminosity") is not None:
            chk(R, "ValidTargetLuminosity", num(P(pf, "targetLuminosity")) >= 0,
                f"alvo {P(pf, 'targetLuminosity')}")
        # histerese do heater (usa o sensor do ESP32 ativo)
        ts = O(ad_dev, "temperatureSensor") if ad_dev else None
        if ad_dev and ts and P(ts, "working", False) and pf and ht:
            t, tgt = num(P(ts, "temperature")), num(P(pf, "targetTemperature"))
            mg, on = num(P(ad_dev, "temperatureMargin", 3.0)), P(ht, "on", False)
            chk(R, "HeaterOffAboveUpperLimit", not (t >= tgt + mg) or not on,
                f"{t} >= {tgt}+{mg} mas o heater está ligado")
            chk(R, "HeaterOnBelowLowerLimit", not (t <= tgt - mg) or on,
                f"{t} <= {tgt}-{mg} mas o heater está desligado")

        for d in devs:
            D = f"D:{d['name']}"
            role, status, active = P(d, "role"), P(d, "status"), P(d, "active", False)
            chk(D, "HasSensors", bool(O(d, "temperatureSensor") and O(d, "luminositySensor")), "falta um sensor")
            if P(d, "temperatureMargin") is not None:
                chk(D, "ValidTemperatureMargin", num(P(d, "temperatureMargin")) > 0,
                    f"margem {P(d, 'temperatureMargin')}")
            if P(d, "macAddress") is not None:
                chk(D, "ValidMacAddress", re.fullmatch(MAC_RE, P(d, "macAddress")) is not None,
                    f"'{P(d, 'macAddress')}'")
            chk(D, "ActiveMustBeOnline", not active or status == "ONLINE", f"ativo mas {status}")
            chk(D, "MainNeverSleeps", not (role == "MAIN" and status == "SLEEPING"), "MAIN em SLEEPING")
            chk(D, "IdleRedundantSleeps",
                not (role == "REDUNDANT" and not active and status != "OFFLINE") or status == "SLEEPING",
                f"redundante inativo está {status}")
            chk(D, "ActiveFlagMatchesRoom", active == (ad == d["name"]),
                f"active={active} mas Room.activeDevice={ad}")
            peer = P(d, "peer")
            if peer is not None:
                pd = next((x for x in devs if x["name"] == peer), None)
                chk(D, "ValidPeer", bool(pd and pd is not d and P(pd, "peer") == d["name"]
                                         and P(pd, "role") != role),
                    f"peer '{peer}' inválido, não simétrico ou com o mesmo papel")
            ts_, ls_ = O(d, "temperatureSensor"), O(d, "luminositySensor")
            if ts_ and P(ts_, "working", False) and P(ts_, "temperature") is not None:
                chk(D, "PlausibleTemperature", -40 <= num(P(ts_, "temperature")) <= 125,
                    f"{P(ts_, 'temperature')} °C")
            if ls_ and P(ls_, "luminosity") is not None:
                chk(D, "NonNegativeLuminosity", num(P(ls_, "luminosity")) >= 0, f"{P(ls_, 'luminosity')}")
    return res


# ================================================================ desenho
XS, WS = 40, 270                  # coluna dos servidores
XR = XS + WS + 170                # início dos cartões das salas
DEV_W, DEV_H, DEV_GAP = 320, 104, 40
PANEL_W, CHIP_H, CHIP_GAP = 250, 54, 10
PANEL_H = 4 * CHIP_H + 3 * CHIP_GAP
PAD, HEAD_H, ROOM_GAP = 14, 74, 30
ROOM_W = PAD + DEV_W + 80 + PANEL_W + PAD
W_TOTAL = XR + ROOM_W + 40
TOP = 110

C_DD, C_UP, C_NR, C_CTRL = "#17a589", "#e67e22", "#34495e", "#27ae60"
STATUS_COL = {"ONLINE": "#27ae60", "SLEEPING": "#5d6d7e", "OFFLINE": "#c0392b",
              "IN_SERVICE": "#27ae60", "NON_ACTIVE": "#7f8c8d"}


def T(x, y, s, size=11, weight=None, fill="#222", anchor=None):
    a = f' text-anchor="{anchor}"' if anchor else ""
    w = f' font-weight="{weight}"' if weight else ""
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}"{w} fill="{fill}"{a}>{esc(str(s))}</text>'


def clip(s, n):
    s = " ".join(str(s if s is not None else "—").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def fmt(v, unit="", nd=1):
    if v is None:
        return "—"
    s = f"{v:.{nd}f}" if isinstance(v, float) else str(v)
    return f"{s} {unit}".strip()


def pillw(text):
    return 6.3 * len(text) + 14


def pill(x, y, text, fill, fg="#fff"):
    w = pillw(text)
    return (f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="16" rx="8" fill="{fill}"/>'
            f'<text x="{x + w / 2:.1f}" y="{y + 11.5:.1f}" font-size="9.5" font-weight="700" '
            f'fill="{fg}" text-anchor="middle">{esc(text)}</text>')


def badge(cx, cy, n):
    return (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="8" fill="#c0392b"/>'
            f'<text x="{cx:.1f}" y="{cy + 3.6:.1f}" font-size="10" font-weight="700" fill="#fff" '
            f'text-anchor="middle">{n}</text>')


def draw_dev(d, x, y, is_ref, iss):
    role, status = P(d, "role") or "?", P(d, "status") or "?"
    active = P(d, "active", False) or is_ref
    stroke = C_CTRL if active else "#7f8c8d"
    ble = P(d, "bleConnected", False)
    tip = [f"{d['name']}  ({role})", f"status: {status}", f"active: {P(d, 'active', False)}",
           f"bleConnected: {ble}", f"temperatureMargin: {P(d, 'temperatureMargin', 3.0)}"]
    tip += ["⚠ " + i for i in iss]
    o = [f'<g><title>{esc(chr(10).join(tip))}</title>',
         f'<rect x="{x}" y="{y:.1f}" width="{DEV_W}" height="{DEV_H}" rx="8" fill="#fdfefe" '
         f'stroke="{stroke}" stroke-width="{3 if active else 1.3}"/>',
         T(x + 10, y + 21, d["name"], 12.5, 700)]
    xr = x + DEV_W - 8
    w = pillw(role)
    xr -= w
    o.append(pill(xr, y + 9, role, "#2874a6" if role == "MAIN" else "#8e44ad"))
    xr -= 6
    if active:
        w = pillw("ACTIVE")
        xr -= w
        o.append(pill(xr, y + 9, "ACTIVE", C_CTRL))
        xr -= 6
    if iss:
        o.append(badge(xr - 8, y + 17, len(iss)))
    sp = pillw(status)
    o.append(pill(x + 10, y + 30, status, STATUS_COL.get(status, "#7f8c8d")))
    o.append(T(x + 10 + sp + 10, y + 42, "BLE ✓" if ble else "BLE ✗", 10.5, 600,
               "#1e8449" if ble else "#c0392b"))
    o.append(T(x + DEV_W - 10, y + 42, f"margem {fmt(P(d, 'temperatureMargin', 3.0), '°C')}", 10, fill="#555",
               anchor="end"))
    o.append(T(x + 10, y + 61, P(d, "macAddress") or "—", 10, fill="#777"))
    for yy, label, s, unit, key in ((y + 79, "T", O(d, "temperatureSensor"), "°C", "temperature"),
                                    (y + 96, "L", O(d, "luminositySensor"), "lx", "luminosity")):
        if not s:
            o.append(T(x + 10, yy, f"{label}  — sem sensor", 10.5, fill="#c0392b"))
            continue
        ok = P(s, "working", False)
        o.append(f'<circle cx="{x + 14}" cy="{yy - 3.5}" r="4" fill="{C_CTRL if ok else "#c0392b"}"/>')
        o.append(T(x + 26, yy, f"{label}  {fmt(P(s, key), unit)}" + ("" if ok else "  (avariado)"), 10.5,
                   fill="#222" if ok else "#c0392b"))
        o.append(T(x + DEV_W - 10, yy, clip(s["name"], 26), 9, fill="#999", anchor="end"))
    return "".join(o) + "</g>"


def chip(x, y, title, line2, fill, stroke, bar=None, right_pill=None):
    o = [f'<rect x="{x}" y="{y:.1f}" width="{PANEL_W}" height="{CHIP_H}" rx="8" fill="{fill}" stroke="{stroke}" '
         f'stroke-width="1.2"/>',
         T(x + 10, y + 20, title, 11.5, 700), T(x + 10, y + 35, line2, 10, fill="#444")]
    if right_pill:
        text, col = right_pill
        o.append(pill(x + PANEL_W - 8 - pillw(text), y + 7, text, col))
    if bar is not None:
        frac, col = bar
        o.append(f'<rect x="{x + 10}" y="{y + 42}" width="{PANEL_W - 20}" height="6" rx="3" fill="#d5d8dc"/>'
                 f'<rect x="{x + 10}" y="{y + 42}" width="{(PANEL_W - 20) * max(0, min(1, frac)):.1f}" '
                 f'height="6" rx="3" fill="{col}"/>')
    return "".join(o)


def draw_room(c, x0, y0, ISS):
    r, devs, h = c["r"], c["devs"], c["h"]
    key = f"R:{r['name']}"
    ad = P(r, "activeDevice")
    dev_iss = {d["name"]: ISS.get(f"D:{d['name']}", []) for d in devs}
    all_iss = ISS.get(key, []) + [i for v in dev_iss.values() for i in v]
    tip = [f"Room {r['name']}", f"deviceData: {P(r, 'deviceDataTopic')}",
           f"userPreferences: {P(r, 'userPreferencesTopic')}", f"activeDevice: {ad}"] + ["⚠ " + i for i in all_iss]
    o = [f'<g class="node" data-k="{esc(key)}"><title>{esc(chr(10).join(tip))}</title>',
         f'<rect x="{x0}" y="{y0:.1f}" width="{ROOM_W}" height="{h:.1f}" rx="10" fill="#fbfcfc" '
         f'stroke="#aab7b8" stroke-width="1.4"/>',
         T(x0 + PAD, y0 + 25, r["name"], 15, 700),
         T(x0 + PAD, y0 + 42, "▲ deviceData  " + clip(P(r, "deviceDataTopic"), 72), 10, fill="#117864"),
         T(x0 + PAD, y0 + 58, "▼ userPreferences  " + clip(P(r, "userPreferencesTopic"), 66), 10, fill="#a04000"),
         f'<circle cx="{x0}" cy="{y0 + 38:.1f}" r="3.5" fill="{C_DD}"/>',
         f'<circle cx="{x0}" cy="{y0 + 54:.1f}" r="3.5" fill="{C_UP}"/>']
    xr = x0 + ROOM_W - PAD
    if all_iss:
        o.append(badge(xr - 8, y0 + 22, len(all_iss)))
        xr -= 26
    act = [d for d in devs if P(d, "active", False)]
    if act and P(act[0], "role") == "REDUNDANT":
        w = pillw("FAILOVER")
        o.append(pill(xr - w, y0 + 13, "FAILOVER", "#e67e22"))

    dy = y0 + HEAD_H
    dx = x0 + PAD
    mids = {}
    for i, d in enumerate(devs):
        y = dy + i * (DEV_H + DEV_GAP)
        o.append(draw_dev(d, dx, y, d["name"] == ad, dev_iss[d["name"]]))
        mids[d["name"]] = y + DEV_H / 2
    if len(devs) == 2:                                           # ligação BLE entre os dois
        both = all(P(d, "bleConnected", False) for d in devs)
        has_peer = any(P(d, "peer") for d in devs)
        if not has_peer:
            col, dash, label = "#95a5a6", ' stroke-dasharray="2 3"', "sem peer"
        elif both:
            col, dash, label = C_CTRL, "", "BLE ligado"
        else:
            col, dash, label = "#c0392b", ' stroke-dasharray="5 3"', "BLE falhou"
        bx, y1, y2 = dx + 36, dy + DEV_H, dy + DEV_H + DEV_GAP
        o.append(f'<line x1="{bx}" y1="{y1:.1f}" x2="{bx}" y2="{y2:.1f}" stroke="{col}" stroke-width="2.6"{dash}/>')
        o.append(T(bx + 10, (y1 + y2) / 2 + 4, label, 10.5, 700, col))

    px = x0 + PAD + DEV_W + 80
    blind, light, heater, pref = (O(r, "blindActuator"), O(r, "artificialLight"), O(r, "heater"),
                                  O(r, "preferences"))
    cy = lambda i: dy + i * (CHIP_H + CHIP_GAP)
    tick_ys = []
    if blind:
        a = P(blind, "angle")
        o.append(chip(px, cy(0), blind["name"], f"BlindActuator · {fmt(a, '°')}", "#f4ecf7", "#6c3483",
                      bar=((a or 0) / 180, "#8e44ad")))
        tick_ys.append(cy(0) + CHIP_H / 2)
    if light:
        b = P(light, "brightness")
        o.append(chip(px, cy(1), light["name"], f"ArtificialLight · {fmt(b, '%')}", "#f4ecf7", "#6c3483",
                      bar=((b or 0) / 100, "#8e44ad")))
        tick_ys.append(cy(1) + CHIP_H / 2)
    if heater:
        on = P(heater, "on", False)
        o.append(chip(px, cy(2), heater["name"], "Heater", "#f4ecf7", "#6c3483",
                      right_pill=("ON", "#e74c3c") if on else ("OFF", "#95a5a6")))
        tick_ys.append(cy(2) + CHIP_H / 2)
    if pref:
        o.append(chip(px, cy(3), pref["name"],
                      f"alvo {fmt(P(pref, 'targetTemperature'), '°C')} · {fmt(P(pref, 'targetLuminosity'), 'lx')}",
                      "#fef9e7", "#b7950b"))
    ctrl = ad if ad in mids else (act[0]["name"] if act else None)
    if ctrl and tick_ys:                                          # ESP32 ativo -> atuadores
        jy, bx = mids[ctrl], px - 16
        ys = tick_ys + [jy]
        o.append(f'<line x1="{bx}" y1="{min(ys):.1f}" x2="{bx}" y2="{max(ys):.1f}" stroke="{C_CTRL}" stroke-width="2"/>')
        for ty in tick_ys:
            o.append(f'<line x1="{bx}" y1="{ty:.1f}" x2="{px}" y2="{ty:.1f}" stroke="{C_CTRL}" stroke-width="2"/>')
        o.append(f'<path d="M{dx + DEV_W},{jy:.1f} H{bx}" stroke="{C_CTRL}" stroke-width="2.4" fill="none" '
                 f'marker-end="url(#arr)"/>')
        o.append(T((dx + DEV_W + bx) / 2, jy - 6, "controla", 9.5, 700, C_CTRL, "middle"))
    return "".join(o) + "</g>"


def draw_server(key, s, x, y, h, ISS):
    typ = s["type"]
    fill, stroke = {"NodeRedServer": ("#fdebd0", "#ca6f1e"), "MQTTBroker": ("#d6eaf8", "#2874a6"),
                    "MinimumServiceServer": ("#d1f2eb", "#117a65")}.get(typ, ("#eee", "#555"))
    iss = ISS.get(key, [])
    tip = [f"{typ} {s['name']}", f"host: {P(s, 'host')}", f"port: {P(s, 'port')}"] + ["⚠ " + i for i in iss]
    o = [f'<g class="node" data-k="{esc(key)}"><title>{esc(chr(10).join(tip))}</title>',
         f'<rect x="{x}" y="{y:.1f}" width="{WS}" height="{h:.1f}" rx="10" fill="{fill}" stroke="{stroke}" '
         f'stroke-width="1.6"/>',
         T(x + 12, y + 24, s["name"], 13, 700), T(x + 12, y + 40, typ, 10, fill="#555"),
         T(x + 12, y + 60, f"{P(s, 'host') or '—'}:{P(s, 'port') if P(s, 'port') is not None else '—'}", 11.5)]
    xr = x + WS - 10
    st = P(s, "status")
    if st:
        w = pillw(st)
        o.append(pill(xr - w, y + 10, st, STATUS_COL.get(st, "#7f8c8d")))
        xr -= w + 6
    if iss:
        o.append(badge(xr - 8, y + 18, len(iss)))
    if typ == "MinimumServiceServer" and P(s, "dataSynchronized") is not None:
        ok = P(s, "dataSynchronized")
        o.append(T(x + 12, y + 80, "dados sincronizados ✓" if ok else "dados sincronizados ✗", 10.5, 600,
                   "#1e8449" if ok else "#c0392b"))
    if typ == "NodeRedServer":
        o.append(T(x + 12, y + 80, "db: " + clip(P(s, "dbConnection"), 36), 10, fill="#555"))
    return "".join(o) + "</g>"


CSS = """
text{font-family:Segoe UI,Helvetica,Arial,sans-serif;pointer-events:none}
.node{cursor:pointer}
.edge{fill:none;stroke-width:1.8;opacity:.8}
.edge.up{stroke-dasharray:6 4}
.col{font-size:15px;font-weight:700;fill:#333}
.sub{font-size:11px;fill:#777}
.focus .edge{opacity:.06}
.focus .edge.on{opacity:1;stroke-width:3}
.focus .node{opacity:.25}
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


def scope_label(scope):
    return {"sys": "Modelo"}.get(scope, scope[2:] + {"S": " (servidor)", "R": " (sala)", "D": " (ESP32)"}.get(scope[:1], ""))


def render(m, res, title, interactive, show_checks):
    ISS = {}
    if show_checks:
        for scope, inv, msg in res["bad"]:
            ISS.setdefault(scope, []).append(f"{inv}: {msg}" if msg else inv)
    broker, backup, node = O(m, "mqttBroker"), O(m, "minimumServiceServer"), O(m, "nodeRedServer")
    rooms = L(m, "rooms")

    cards = []
    for r in rooms:
        devs = sorted(L(r, "devices"), key=lambda d: 0 if P(d, "role") == "MAIN" else 1)
        n = len(devs)
        body = max(n * DEV_H + max(n - 1, 0) * DEV_GAP, PANEL_H)
        cards.append(dict(r=r, devs=devs, h=HEAD_H + body + PAD))
    h_rooms = sum(c["h"] for c in cards) + ROOM_GAP * max(len(cards) - 1, 0)

    deg = 2 * len(cards)
    servers = [("S:" + s["name"], s, hh) for s, hh in
               ((node, 100), (broker, max(100, 8 * deg + 30)), (backup, 100)) if s]
    SG = 56
    h_serv = sum(x[2] for x in servers) + SG * max(len(servers) - 1, 0)
    hc = max(h_rooms, h_serv, 200)
    y_rooms = TOP + (hc - h_rooms) / 2
    y_serv = TOP + (hc - h_serv) / 2

    body, y = [], y_rooms
    for c in cards:
        c["y"] = y
        y += c["h"] + ROOM_GAP
    pos = {}
    y = y_serv
    for key, s, hh in servers:
        pos[key] = (y, hh)
        y += hh + SG

    edges = []

    def edge(s, d, x1, y1, x2, y2, color, cls):
        xm = (x1 + x2) / 2
        edges.append(f'<path class="edge {cls}" data-s="{esc(s)}" data-t="{esc(d)}" stroke="{color}" '
                     f'marker-end="url(#arr)" d="M{x1:.1f},{y1:.1f} C{xm:.1f},{y1:.1f} {xm:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"/>')

    if node and broker and P(node, "mqttBrokerConnection") == broker["name"]:
        ny, nh = pos["S:" + node["name"]]
        by, _ = pos["S:" + broker["name"]]
        cx = XS + WS / 2
        edges.append(f'<path class="edge nr" data-s="S:{esc(node["name"])}" data-t="S:{esc(broker["name"])}" '
                     f'stroke="{C_NR}" marker-end="url(#arr)" d="M{cx},{ny + nh} L{cx},{by - 2}"/>')
        edges.append(T(cx + 8, (ny + nh + by) / 2 + 4, "mqttBrokerConnection", 9.5, 600, C_NR))
    if broker and cards:
        by, bh = pos["S:" + broker["name"]]
        ports = sorted([(c["y"] + 38, "dd", c) for c in cards] + [(c["y"] + 54, "up", c) for c in cards],
                       key=lambda e: e[0])
        for j, (ty, kind, c) in enumerate(ports):
            pyb = by + bh * (j + 1) / (len(ports) + 1)
            sk, rk = "S:" + broker["name"], "R:" + c["r"]["name"]
            if kind == "dd":
                edge(rk, sk, XR, ty, XS + WS, pyb, C_DD, "dd")
            else:
                edge(sk, rk, XS + WS, pyb, XR, ty, C_UP, "up")

    for key, s, hh in servers:
        body.append(draw_server(key, s, XS, pos[key][0], hh, ISS))
    for c in cards:
        body.append(draw_room(c, XR, c["y"], ISS))

    n_dev = sum(len(c["devs"]) for c in cards)
    nbad = len(res["bad"]) if show_checks else 0
    if show_checks:
        summ = (f"✓ {res['n']} verificações OK" if not nbad else f"⚠ {nbad} de {res['n']} verificações falharam")
        summ_col = "#1e8449" if not nbad else "#c0392b"
    else:
        summ, summ_col = "verificações desligadas", "#777"
    bottom = TOP + hc + 30
    extra = []
    if nbad:
        extra.append(T(XS, bottom, "Verificações falhadas", 13, 700, "#c0392b"))
        for k, (scope, inv, msg) in enumerate(res["bad"]):
            extra.append(T(XS + 8, bottom + 20 + 16 * k, f"• {scope_label(scope)} · {inv}" + (f" — {msg}" if msg else ""),
                           11, fill="#7b241c"))
        bottom += 20 + 16 * len(res["bad"])
    height = bottom + 30

    legend = [(C_DD, "", "deviceData (sala → broker)"), (C_UP, "6 4", "userPreferences (broker → sala)"),
              (C_NR, "", "mqttBrokerConnection"), (C_CTRL, "", "controla (ESP32 ativo → atuadores)")]
    lg = []
    for i, (col, dash, label) in enumerate(legend):
        lx, ly = XR + (i % 2) * 300, 24 + (i // 2) * 20
        d = f' stroke-dasharray="{dash}"' if dash else ""
        lg.append(f'<line x1="{lx}" y1="{ly - 4}" x2="{lx + 34}" y2="{ly - 4}" stroke="{col}" stroke-width="2.4"{d} '
                  f'marker-end="url(#arr)"/>' + T(lx + 42, ly, label, 10.5, fill="#444"))

    svg = "".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W_TOTAL}" height="{height:.0f}" '
        f'viewBox="0 0 {W_TOTAL} {height:.0f}"><style>{CSS}</style>',
        '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" '
        'markerUnits="userSpaceOnUse" orient="auto"><path d="M0,1 L10,5 L0,9 z" fill="context-stroke"/></marker></defs>',
        '<rect width="100%" height="100%" fill="#fff"/>',
        T(XS, 30, title, 20, 700, "#111"),
        T(XS, 52, f"{len(cards)} salas · {n_dev} ESP32 · " + summ, 12, 600, summ_col),
        "".join(lg),
        T(XS, TOP - 14, "Infraestrutura", 15, 700, "#333"),
        T(XR, TOP - 14, "Salas", 15, 700, "#333"),
        "".join(edges), "".join(body), "".join(extra), "</svg>"])
    if not interactive:
        return svg
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{esc(title)}</title>'
            f'<style>body{{margin:0;background:#fff}}</style></head><body>{svg}<script>{JS}</script></body></html>')


def main():
    ap = argparse.ArgumentParser(description="SlhsDsl -> diagrama SVG/HTML")
    ap.add_argument("input", help="ficheiro do modelo (.slhsdsl)")
    ap.add_argument("-o", "--output", help="prefixo dos ficheiros de saída")
    ap.add_argument("--no-checks", action="store_true", help="não verificar as invariantes nem mostrar avisos")
    a = ap.parse_args()

    src = Path(a.input)
    try:
        m = parse_model(src.read_text(encoding="utf-8"))
    except (SyntaxError, IndexError) as e:
        sys.exit(f"[erro] não consegui ler {src.name}: {e if isinstance(e, SyntaxError) else 'fim de ficheiro inesperado'}")
    res = run_checks(m)
    title = f"{m['name']}" + (f" — {P(m, 'buildingName')}" if P(m, "buildingName") else "")

    base = Path(a.output) if a.output else src.with_suffix("")
    for ext, inter in ((".svg", False), (".html", True)):
        base.with_suffix(ext).write_text(render(m, res, title, inter, not a.no_checks), encoding="utf-8")

    rooms = L(m, "rooms")
    print(f"{len(rooms)} salas, {sum(len(L(r, 'devices')) for r in rooms)} ESP32, "
          f"{res['n']} verificações, {len(res['bad'])} falhadas")
    for scope, inv, msg in res["bad"]:
        print(f"  [aviso] {scope_label(scope)} · {inv}" + (f": {msg}" if msg else ""))
    print(f"-> {base.with_suffix('.svg')}\n-> {base.with_suffix('.html')}")


if __name__ == "__main__":
    main()
