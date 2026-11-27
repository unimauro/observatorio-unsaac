#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Presupuesto del comedor universitario / bienestar estudiantil UNSAAC (pliego 511), 2018-2026.

Fuente: Consulta Amigable MEF (apps5.mineco.gob.pe/transparencia/Navegador/), modo Actividades+Proyectos.
(La API SQL de Datos Abiertos MEF respondía 404 "Recurso no encontrado" el 16-nov-2026, por eso no se usa.)

Drill: Año -> Nivel E (Gob. Nacional) -> Sector 10 -> Pliego 511 -> ...
  A) ProdProy "SERVICIOS ADECUADOS DE APOYO AL ESTUDIANTE" -> AAO  (actividades de bienestar)
  B) ... -> AAO "BIENESTAR Y ASISTENCIA SOCIAL" -> Genérica/Sub/Det/Específica/Det (árbol completo)
  C) ... -> AAO Bienestar -> 2.3.1.1.1.1 alimentos consumo humano -> Mes
  D) Pliego -> 2.3.1.1.1.1 alimentos consumo humano (todo el pliego) -> ProdProy -> AAO

CAVEAT: la Consulta Amigable no muestra el nombre de la META, así que "comedor" se aproxima como
la específica 2.3.1.1.1.1 (alimentos y bebidas para consumo humano) dentro de la actividad 5005863
BIENESTAR Y ASISTENCIA SOCIAL. Ver _meta.caveats.

Uso: etl/venv/bin/python etl/build_comedor_presupuesto.py [desde] [hasta]
Salida: data/comedor-presupuesto-unsaac.json (también sirve de caché: los años cerrados no se re-scrapean salvo REFRESH=1;
2026 siempre se refresca). Noticias: lista NOTICIAS de este archivo.
"""
import json, os, re, sys, time, datetime
from bs4 import BeautifulSoup

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from scraper_ca_unsaac import new_session, post, rows_with_grp1, BASE, num  # noqa: E402

OUT = os.path.join(HERE, "..", "data", "comedor-presupuesto-unsaac.json")
# cache = el propio JSON de salida (detalle_anual); no se crean archivos auxiliares
CORTE = os.environ.get("CORTE", datetime.date.today().isoformat())
COLS = ["pia", "pim", "cert", "comp_anual", "comp_mensual", "dev", "gir", "avance_pct"]
MCOLS = ["cert", "comp_anual", "comp_mensual", "dev", "gir"]
MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto",
         "Setiembre", "Octubre", "Noviembre", "Diciembre"]

ALIM = [("Generica", "5-23"), ("SubGenerica", "1"), ("SubGenericaDetalle", "1"),
        ("Especifica", "1"), ("EspecificaDetalle", "1")]  # 2.3.1.1.1.1


# ---------------------------------------------------------------- navegación CA
def to_pliego(y):
    s = new_session()
    s.get(f"{BASE}default.aspx?y={y}&ap=ActProy", timeout=40)
    soup = BeautifulSoup(s.get(f"{BASE}Navegar.aspx?y={y}&ap=ActProy", timeout=40).text, "lxml")
    sel = soup.select_one("#ctl00_CPH1_DrpYear option[selected]")
    if not sel or sel.get_text(strip=True) != str(y):
        raise RuntimeError("año no fijado")
    g = soup.select_one("input[name=grp1]").get("value")
    soup = post(s, soup, "ctl00$CPH1$BtnTipoGobierno", "Nivel de Gobierno", g, y)
    e = next(v for l, v in rows_with_grp1(soup) if l and l.strip().upper().startswith("E:"))
    soup = post(s, soup, "ctl00$CPH1$BtnSector", "Sector", e, y)
    sec = next(v for l, v in rows_with_grp1(soup) if l and re.match(r"^0*10\s*:", l.strip()))
    soup = post(s, soup, "ctl00$CPH1$BtnPliego", "Pliego", sec, y)
    pl = next(v for l, v in rows_with_grp1(soup) if l and re.match(r"^0*511\s*:", l.strip()))
    return s, soup, pl


def table(soup):
    out = []
    for tr in soup.find_all("tr"):
        radio = tr.find("input", {"name": "grp1"})
        if not radio:
            continue
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        lbl = next((c for c in cells if re.match(r"^'?[\wÑ\-]+:\s?", c)), None)
        if lbl is None:
            continue
        i = cells.index(lbl)
        nums = [num(c) for c in cells[i + 1:] if re.match(r"^-?[\d,]+(\.\d+)?$", c)]
        code, _, name = lbl.partition(":")
        out.append({"code": code.strip(), "name": name.strip().lstrip("'"), "grp1": radio.get("value"), "nums": nums})
    return out


def buttons(soup):
    return {i.get("name"): i.get("value") for i in soup.select("input[type=submit]")}


def match(rows, pref):
    """pref: código exacto o 're:REGEX' sobre el nombre."""
    for r in rows:
        if pref.startswith("re:"):
            if re.search(pref[3:], r["name"], re.I):
                return r
        elif r["code"] == pref:
            return r
    return None


def walk(y, steps, final=None, tries=4):
    for attempt in range(tries):
        try:
            s, soup, g = to_pliego(y)
            for btn, pref in steps:
                b = "ctl00$CPH1$Btn" + btn
                soup = post(s, soup, b, buttons(soup)[b], g, y)
                r = match(table(soup), pref)
                if r is None:
                    return None
                g = r["grp1"]
            if final:
                b = "ctl00$CPH1$Btn" + final
                soup = post(s, soup, b, buttons(soup)[b], g, y)
                return table(soup)
            return []
        except Exception as e:  # Incapsula / timeouts
            print(f"   [{y}] {steps[-1:] if steps else ''}->{final} intento {attempt}: {repr(e)[:90]}", flush=True)
            time.sleep(5 + 3 * attempt)
    raise RuntimeError(f"walk falló {y} {steps} {final}")


def rec(r):
    d = dict(zip(COLS, r["nums"]))
    return {"code": r["code"], "name": r["name"], **d}


def mrec(r):
    m = int(r["code"].strip("'"))
    return {"mes": m, "nombre": MESES[m - 1], **dict(zip(MCOLS, r["nums"]))}


APOYO = ("ProdProy", "re:APOYO AL ESTUDIANTE")
BIEN = ("AAO", "re:BIENESTAR Y ASISTENCIA SOCIAL")


def tree(y, prefix, levels, depth=0):
    """Árbol genérica->específica detalle bajo `prefix` (lista de steps)."""
    btn = levels[0]
    rows = walk(y, prefix, btn) or []
    out = []
    for r in rows:
        node = rec(r)
        if len(levels) > 1:
            node["hijos"] = tree(y, prefix + [(btn, r["code"])], levels[1:], depth + 1)
        out.append(node)
        time.sleep(0.5)
    return out


def scrape_year(y, full=False):
    d = {"year": y}
    rows = walk(y, [APOYO], "AAO")
    d["actividades_apoyo_estudiante"] = [rec(r) for r in rows] if rows else []
    rows = walk(y, [], "ProdProy")
    pliego_prod = [rec(r) for r in rows]
    d["producto_apoyo_estudiante"] = next((p for p in pliego_prod if re.search("APOYO AL ESTUDIANTE", p["name"])), None)
    # alimentos consumo humano dentro de Bienestar
    rows = walk(y, [APOYO, BIEN] + ALIM[:-1], "EspecificaDetalle")
    d["bienestar_alimentos_detalle"] = [rec(r) for r in rows] if rows else []
    rows = walk(y, [APOYO, BIEN] + ALIM, "Mes")
    d["bienestar_alimentos_mes"] = [mrec(r) for r in rows] if rows else []
    rows = walk(y, [APOYO, BIEN], "Mes")
    d["bienestar_mes"] = [mrec(r) for r in rows] if rows else []
    rows = walk(y, [APOYO, BIEN], "Generica")
    d["bienestar_generica"] = [rec(r) for r in rows] if rows else []
    # alimentos consumo humano en todo el pliego, por actividad
    rows = walk(y, ALIM[:-1], "EspecificaDetalle")
    d["pliego_alimentos_detalle"] = [rec(r) for r in rows] if rows else []
    if full:
        prods = walk(y, ALIM, "ProdProy") or []
        acts = []
        for p in prods:
            for a in walk(y, ALIM + [("ProdProy", p["code"])], "AAO") or []:
                acts.append({"producto": p["code"] + " " + p["name"], **rec(a)})
        d["pliego_alimentos_por_actividad"] = acts
        d["bienestar_fuente"] = [rec(r) for r in (walk(y, [APOYO, BIEN], "FuenteAgregada") or [])]
        d["bienestar_arbol"] = tree(y, [APOYO, BIEN],
                                    ["Generica", "SubGenerica", "SubGenericaDetalle", "Especifica", "EspecificaDetalle"])
        d["pliego_mes_alimentos"] = [mrec(r) for r in (walk(y, ALIM, "Mes") or [])]
    return d


# ---------------------------------------------------------------- análisis
def g(lst, code):
    return next((x for x in lst if x["code"] == code), None)


def bien(d):
    return next((a for a in d["actividades_apoyo_estudiante"] if "BIENESTAR" in a["name"]), None)


def alim_bien(d):
    return g(d["bienestar_alimentos_detalle"], "1")


def proyeccion(d26, hist):
    """Saldo PIM-devengado vs ritmo de gasto, para alimentos (comedor) y para Bienestar total."""
    out = {}
    corte_mes = 11  # noviembre en curso (corte 16-nov): meses cerrados = ene-oct
    for key, base, mes in [("alimentos_bienestar", alim_bien(d26), d26["bienestar_alimentos_mes"]),
                           ("bienestar_total", bien(d26), d26["bienestar_mes"])]:
        if not base:
            continue
        dev_ene_oct = sum(m["dev"] for m in mes if m["mes"] <= 10)
        prom = dev_ene_oct / 10
        meses_activos = [m for m in mes if m["mes"] <= 10 and m["dev"] > 0]
        prom_activos = dev_ene_oct / len(meses_activos) if meses_activos else 0
        saldo_pim = base["pim"] - base["dev"]
        saldo_cert = base["cert"] - base["dev"]
        comp_por_devengar = base["comp_anual"] - base["dev"]
        sin_certificar = base["pim"] - base["cert"]
        # meses restantes desde el corte hasta el 31-dic
        c = datetime.date.fromisoformat(CORTE)
        necesidad = prom * ((datetime.date(c.year, 12, 31) - c).days / 30.4)
        # patrón histórico: % del devengado anual que se registró en nov+dic
        pat = []
        for y, dy in sorted(hist.items()):
            if y == 2026:
                continue
            mm = dy["bienestar_alimentos_mes"] if key == "alimentos_bienestar" else dy["bienestar_mes"]
            tot = sum(m["dev"] for m in mm)
            nd = sum(m["dev"] for m in mm if m["mes"] >= 11)
            if tot > 0:
                pat.append({"year": y, "dev_anual": round(tot, 2), "dev_nov_dic": round(nd, 2),
                            "pct_nov_dic": round(100 * nd / tot, 1)})
        out[key] = {
            "pim": base["pim"], "certificado": base["cert"], "compromiso_anual": base["comp_anual"],
            "devengado": base["dev"], "avance_pct": base.get("avance_pct"),
            "devengado_ene_oct": round(dev_ene_oct, 2),
            "promedio_mensual_ene_oct": round(prom, 2),
            "promedio_mensual_meses_con_gasto": round(prom_activos, 2),
            "saldo_pim_menos_devengado": round(saldo_pim, 2),
            "saldo_certificado_por_devengar": round(saldo_cert, 2),
            "compromisos_por_devengar": round(comp_por_devengar, 2),
            "pim_sin_certificar": round(sin_certificar, 2),
            "necesidad_estimada_corte_31dic": round(necesidad, 2),
            "meses_cubiertos_por_saldo_pim": round(saldo_pim / prom, 1) if prom else None,
            "alcanza_a_diciembre_en_papel": saldo_pim >= necesidad,
            "patron_historico_nov_dic": pat,
        }
    return out


NOTICIAS = [
    {"fecha": "2025-12-01", "medio": "UNSAAC (oficial)", "tipo": "hecho_oficial",
     "titulo": "UNSAAC inicia servicio de cena en el comedor universitario",
     "url": "https://www.unsaac.edu.pe/unsaac-inicia-servicio-de-cena-en-el-comedor-universitario-en-beneficio-de-los-estudiantes-antonianos/",
     "resumen": "Primera fase: 500 raciones diarias de cena, 6:30-8:00 p. m., sin reserva, hasta agotar raciones."},
    {"fecha": "2026-04-13", "medio": "UNSAAC (oficial)", "tipo": "hecho_oficial",
     "titulo": "UNSAAC inicia atención del comedor universitario para el semestre 2026-I",
     "url": "https://www.unsaac.edu.pe/unsaac-inicia-atencion-del-comedor-universitario-para-el-semestre-academico-2026-i/",
     "resumen": "Aprox. 2,200 estudiantes beneficiarios en la primera etapa y ampliación prevista de 600 cupos (becarios y vivienda "
                "universitaria). Servicio también en filiales Sicuani, Espinar, Santo Tomás, Canas, Puerto Maldonado y Andahuaylas."},
    {"fecha": "2026-04-22", "medio": "Wayka", "tipo": "reclamo_estudiantil",
     "titulo": "Estudiantes de la UNSAAC intensifican medidas de lucha (pronunciamiento FUC)",
     "url": "https://wayka.pe/cusco-estudiantes-de-la-unsaac-intensifican-medidas-de-lucha-y-exigen-condiciones-dignas-no-vamos-a-parar-hasta-tener-respuestas/",
     "resumen": "La FUC califica el comedor como insuficiente frente a la demanda; exige cena inmediata y mantenimiento del comedor de Kayra."},
    {"fecha": "2026-06-18", "medio": "Evidencia.pe", "tipo": "reclamo_estudiantil",
     "titulo": "Estudiantes toman la UNSAAC y exigen intervención del comedor universitario",
     "url": "https://evidencia.pe/estudiantes-toman-la-unsaac-y-exigen-intervencion-del-comedor-universitario-en-cusco/",
     "resumen": "Estudiantes de Agronomía y Zootecnia toman la granja Kayra y Perayoc por deterioro del comedor de Kayra "
                "(infraestructura, equipos y utensilios en mal estado)."},
    {"fecha": "2026-07-20", "medio": "Infobae", "tipo": "reclamo_estudiantil",
     "titulo": "Toma del campus en la UNSAAC continúa; estudiantes exigen laboratorios, comedor y obras",
     "url": "https://www.infobae.com/peru/2026/07/20/toma-del-campus-en-la-unsaac-continua-mientras-estudiantes-exigen-laboratorios-comedor-universitario-y-obras-de-infraestructura/",
     "resumen": "Toma del campus principal desde el 20-jul con respaldo de la FUC; la plataforma incluye ampliar el presupuesto de "
                "la Beca Comedor y las vacantes del servicio alimentario."},
    {"fecha": "2026-08-10", "medio": "UNSAAC (oficial)", "tipo": "hecho_oficial",
     "titulo": "UNSAAC inicia construcción de nuevo comedor universitario en Kayra (S/ 10.6 M)",
     "url": "https://www.unsaac.edu.pe/unsaac-inicia-construccion-de-nuevo-comedor-universitario-en-kayra-con-una-inversion-superior-a-los-10-millones-de-soles/",
     "resumen": "Obra por S/ 10,599,376.29 en 300 días calendario (inversión, genérica 2.6; no financia víveres)."},
    {"fecha": "2026-09-29", "medio": "UNSAAC (oficial)", "tipo": "hecho_oficial",
     "titulo": "UNSAAC asegura el abastecimiento de alimentos y confirma atención normal del comedor desde el 30 de setiembre",
     "url": "https://www.unsaac.edu.pe/unsaac-asegura-el-abastecimiento-de-alimentos-y-confirma-la-atencion-normal-del-comedor-universitario-desde-el-miercoles-30-de-setiembre/",
     "resumen": "La propia universidad reconoce una 'pausa transitoria' el 29-set por la culminación de los contratos de víveres; "
                "se emitieron adicionales y contratos complementarios mientras concluye el procedimiento de selección anual."},
    {"fecha": "2026-11-16", "medio": "Reporte de estudiantes (sin verificar)", "tipo": "reclamo_estudiantil",
     "titulo": "Estudiantes reportan que el comedor no atendió hoy y temen desabastecimiento en diciembre",
     "url": None,
     "resumen": "Reporte recibido por el observatorio; no se encontró nota de prensa ni comunicado oficial al corte."},
]


def main():
    lo = int(sys.argv[1]) if len(sys.argv) > 1 else 2018
    hi = int(sys.argv[2]) if len(sys.argv) > 2 else 2026
    cache = json.load(open(OUT)).get("detalle_anual", {}) if os.path.exists(OUT) else {}
    for y in range(lo, hi + 1):
        if str(y) in cache and y != 2026 and os.environ.get("REFRESH") != "1":
            print(f"[{y}] cache", flush=True)
            continue
        print(f"[{y}] scraping…", flush=True)
        cache[str(y)] = scrape_year(y, full=(y == 2026))
        b = bien(cache[str(y)]); a = alim_bien(cache[str(y)])
        print(f"   Bienestar PIM {b and b['pim']:,} dev {b and b['dev']:,} | alimentos PIM {a and a['pim']:,} dev {a and a['dev']:,}", flush=True)

    hist = {int(k): v for k, v in cache.items()}
    serie = []
    for y in sorted(hist):
        d = hist[y]
        b, a = bien(d), alim_bien(d)
        pa = g(d["pliego_alimentos_detalle"], "1")
        p = d["producto_apoyo_estudiante"]
        serie.append({
            "year": y,
            "comedor_alimentos": {k: a[k] for k in ("pia", "pim", "cert", "comp_anual", "dev", "gir", "avance_pct")} if a else None,
            "bienestar_asistencia_social": {k: b[k] for k in ("pia", "pim", "cert", "comp_anual", "dev", "gir", "avance_pct")} if b else None,
            "producto_apoyo_estudiante": {k: p[k] for k in ("pia", "pim", "cert", "dev", "avance_pct")} if p else None,
            "alimentos_consumo_humano_todo_pliego": {k: pa[k] for k in ("pia", "pim", "cert", "dev", "avance_pct")} if pa else None,
            "parcial": y == 2026,
        })
    d26 = hist.get(2026)
    noticias = NOTICIAS
    out = {
        "_meta": {
            "titulo": "Presupuesto del comedor universitario y bienestar estudiantil — UNSAAC (pliego 511)",
            "fuente": "Consulta Amigable MEF (apps5.mineco.gob.pe/transparencia/Navegador/), modo Actividades y Proyectos; "
                      "Gobierno Nacional > Sector 10 Educación > Pliego 511 U.N. de San Antonio Abad del Cusco.",
            "url": "https://apps5.mineco.gob.pe/transparencia/Navegador/default.aspx",
            "corte": CORTE,
            "extraido": datetime.date.today().isoformat(),
            "unidad": "S/ corrientes",
            "definiciones": {
                "comedor_alimentos": "Específica 2.3.1.1.1.1 'Alimentos y bebidas para consumo humano' dentro de la actividad 5005863 "
                                     "BIENESTAR Y ASISTENCIA SOCIAL (producto 3000786 SERVICIOS ADECUADOS DE APOYO AL ESTUDIANTE, PP 0066). "
                                     "Es la mejor aproximación pública a los víveres del comedor.",
                "bienestar_asistencia_social": "Actividad 5005863 completa (incluye comedor, pero también salud, servicio social, "
                                               "deporte/cultura, personal CAS, etc.).",
                "columnas": "pia=Presupuesto Inicial de Apertura, pim=Presupuesto Institucional Modificado, cert=certificado, "
                            "comp_anual=compromiso anual, dev=devengado (gasto reconocido), gir=girado (pagado).",
            },
            "caveats": [
                "La Consulta Amigable no muestra el nombre de la META presupuestal; 'comedor' se infiere por actividad (Bienestar) + "
                "específica (alimentos consumo humano). Gastos del comedor en otras específicas (gas, menaje, personal CAS, servicios "
                "de terceros) quedan dentro de 'bienestar_asistencia_social' pero mezclados con otros servicios de bienestar.",
                "Hay alimentos para consumo humano también en otras actividades (Gestión Administrativa, Unidades de Enseñanza y "
                "Producción, etc.) que NO se cuentan como comedor (pueden ser refrigerios, eventos, centros de producción).",
                "Devengado = gasto reconocido contablemente, no raciones servidas. Las compras de víveres pueden ser por lotes; un mes "
                "sin devengado no implica que no se haya servido comida, ni viceversa.",
                f"2026 es parcial (corte {CORTE}). Noviembre está incompleto. La proyección es aritmética simple (promedio ene-oct), "
                "no considera calendario académico, vacaciones, ni contratos ya comprometidos con entregas programadas.",
                "La API SQL de Datos Abiertos MEF devolvió 404 el 16-nov-2026; no se pudieron obtener nombres de meta ni detalle por "
                "META_NOMBRE. Reintentar para confirmar la meta del comedor.",
            ],
        },
        "serie": serie,
        "detalle_anual": hist,
        "proyeccion_2026": proyeccion(d26, hist) if d26 else None,
        "noticias": noticias,
    }
    json.dump(out, open(OUT, "w"), ensure_ascii=False, indent=1)
    print("OK ->", os.path.abspath(OUT))
    if d26:
        print(json.dumps(out["proyeccion_2026"], ensure_ascii=False, indent=1)[:3000])


if __name__ == "__main__":
    main()
