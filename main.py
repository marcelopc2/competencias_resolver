import os
import requests
import pandas as pd
import streamlit as st
from collections import deque

API_TOKEN = "15510~KhhtnctuRzYXD2frxvfyDG7GtPZLAkQfJNZt82JNCFmVa6Tz4r2PmPR7N2fHkUkt"
BASE_URL  = "https://canvas.uautonoma.cl"  # sin slash final

SESSION = requests.Session()
TIMEOUT = 30

def _auth_headers():
    return {"Authorization": f"Bearer {API_TOKEN}"}

def _next_link(link_header):
    if not link_header:
        return None
    for part in [p.strip() for p in link_header.split(",")]:
        if 'rel="next"' in part:
            lt = part.find("<"); gt = part.find(">")
            if lt != -1 and gt != -1:
                return part[lt+1:gt]
    return None

def _safe_get(url, params=None):
    r = SESSION.get(url, headers=_auth_headers(), params=params, timeout=TIMEOUT)
    if r.status_code in (403, 404):
        return None
    r.raise_for_status()
    return r

def _parse_json(resp):
    try:
        return resp.json()
    except Exception:
        return {}

def _get_with_pagination(url, params=None):
    pages = []
    r = _safe_get(url, params=params)
    if r is None:
        return pages
    pages.append(_parse_json(r))
    while True:
        nxt = _next_link(r.headers.get("Link"))
        if not nxt:
            break
        r = _safe_get(nxt)
        if r is None:
            break
        pages.append(_parse_json(r))
    return pages

# =========================
# Normalizadores de respuesta
# =========================
def _extract_list(pg, keys):
    """
    Dado un payload 'pg' (dict/list), devuelve lista de ítems buscando las
    claves en 'keys' o interpretando listas planas.
    """
    if isinstance(pg, list):
        return pg
    if not isinstance(pg, dict):
        return []
    for k in keys:
        if k in pg and isinstance(pg[k], list):
            return pg[k]
    # Algunos tenants devuelven 'linked' con arrays
    linked = pg.get("linked")
    if isinstance(linked, dict):
        for k in keys:
            if k in linked and isinstance(linked[k], list):
                return linked[k]
    # fallback: si pg parece ya ser un item único
    return []

# =========================
# 1) Outcome Results
# =========================
@st.cache_data(show_spinner=False, ttl=300)
def get_outcome_results(course_id):
    url = f"{BASE_URL}/api/v1/courses/{course_id}/outcome_results"
    params = {"include[]": ["outcomes", "users"], "per_page": 100}
    pages = _get_with_pagination(url, params=params)

    user_map, outcome_map = {}, {}
    rows = []

    for pg in pages:
        if not isinstance(pg, (dict, list)):
            continue

        # users
        for u in _extract_list(pg, ["users"]):
            uid = u.get("id") or u.get("user_id")
            if uid is not None:
                user_map[uid] = {
                    "name": u.get("name") or u.get("short_name") or u.get("sortable_name"),
                    "login_id": u.get("login_id")
                }

        # outcomes (definiciones)
        for o in _extract_list(pg, ["outcomes"]):
            oid = o.get("id")
            if oid is not None:
                outcome_map[oid] = {
                    "display": o.get("display_name") or o.get("title") or f"Outcome {oid}",
                    "title": o.get("title"),
                }

        # results
        results = []
        if isinstance(pg, dict) and isinstance(pg.get("outcome_results"), list):
            results = pg["outcome_results"]
        elif isinstance(pg, list):
            # algunos tenants devuelven directamente listas (raro)
            # intentamos filtrar si parecen 'outcome_results'
            results = [x for x in pg if isinstance(x, dict) and "links" in x and "score" in x]

        for r in results:
            links = r.get("links", {})
            uid = links.get("user")
            oid = links.get("outcome")
            rows.append({
                "user_id": uid,
                "usuario": user_map.get(uid, {}).get("name"),
                "login_id": user_map.get(uid, {}).get("login_id"),
                "outcome_id": oid,
                "outcome_name": outcome_map.get(oid, {}).get("display"),
                "score": r.get("score"),
                "percent": r.get("percent"),
                "mastery": r.get("mastery"),
                "attempt": r.get("attempt"),
                "submitted_at": r.get("submitted_at"),
            })

    df = pd.DataFrame(rows)
    if not df.empty:
        cols = ["usuario","login_id","user_id","outcome_name","outcome_id","score","percent","mastery","attempt","submitted_at"]
        df = df[[c for c in cols if c in df.columns]]
    return df

# =========================
# 2) Árbol de grupos (CG / subcompetencias)
# =========================
def get_root_outcome_group(course_id):
    url = f"{BASE_URL}/api/v1/courses/{course_id}/root_outcome_group"
    r = _safe_get(url)
    return _parse_json(r) if r is not None else None

@st.cache_data(show_spinner=False, ttl=300)
def list_subgroups(group_id):
    url = f"{BASE_URL}/api/v1/outcome_groups/{group_id}/subgroups"
    pages = _get_with_pagination(url, params={"per_page": 100})
    items = []
    for pg in pages:
        items.extend(_extract_list(pg, ["outcome_groups", "groups"]))
    return items

@st.cache_data(show_spinner=False, ttl=300)
def list_outcomes(group_id):
    url = f"{BASE_URL}/api/v1/outcome_groups/{group_id}/outcomes"
    pages = _get_with_pagination(url, params={"per_page": 100})
    items = []
    for pg in pages:
        # Canvas estándar: {"outcomes": [...]}
        arr = _extract_list(pg, ["outcomes"])
        if not arr and isinstance(pg, list):
            arr = pg
        # si viniera un envoltorio raro, intentamos detectar ítems con 'id'
        if not arr and isinstance(pg, dict):
            # algunos devuelven {"outcomes":[{"outcome": {...}}]}
            maybe = pg.get("outcomes")
            if isinstance(maybe, list):
                for el in maybe:
                    if isinstance(el, dict) and "outcome" in el and isinstance(el["outcome"], dict):
                        items.append(el["outcome"])
                continue
        items.extend(arr)
    # normaliza posibles envoltorios outcome -> outcome
    norm = []
    for it in items:
        if isinstance(it, dict) and "outcome" in it and isinstance(it["outcome"], dict):
            norm.append(it["outcome"])
        else:
            norm.append(it)
    return norm

def gather_all_outcomes_under(group_id):
    result = []
    q = deque([group_id])
    seen = {group_id}
    while q:
        gid = q.popleft()
        result.extend(list_outcomes(gid) or [])
        for sg in list_subgroups(gid) or []:
            sgid = sg.get("id")
            if sgid and sgid not in seen:
                seen.add(sgid)
                q.append(sgid)
    return result

@st.cache_data(show_spinner=False, ttl=300)
def build_outcome_to_subcompetency_map(course_id):
    """
    Mapea outcome_id -> (subcompetencia, competencia_general)
    Recorre: root -> CGs -> subcompetencias. Soporta estructuras "planas" y fallbacks.
    """
    outcome_rows = []

    root = get_root_outcome_group(course_id)
    if root and root.get("id"):
        root_id = root["id"]
        cgs = list_subgroups(root_id) or []

        # Caso sin CGs: outcomes directos del root como "subcompetencias"
        if not cgs:
            for o in list_outcomes(root_id) or []:
                oid = o.get("id")
                name = (o.get("display_name") or o.get("title") or f"Outcome {oid}").strip()
                if oid is not None:
                    outcome_rows.append({
                        "outcome_id": oid,
                        "subcompetencia": name,
                        "competencia_general": "(Sin CG)"
                    })
        else:
            # CGs presentes
            for cg in cgs:
                cg_id = cg.get("id")
                cg_name = (cg.get("title") or cg.get("name") or f"CG {cg_id}").strip()
                subcomps = list_subgroups(cg_id) or []

                if subcomps:
                    for sc in subcomps:
                        sc_id = sc.get("id")
                        sc_name = (sc.get("title") or sc.get("name") or f"Subcomp {sc_id}").strip()
                        for o in gather_all_outcomes_under(sc_id) or []:
                            oid = o.get("id")
                            if oid is not None:
                                outcome_rows.append({
                                    "outcome_id": oid,
                                    "subcompetencia": sc_name,
                                    "competencia_general": cg_name
                                })
                else:
                    # Outcomes directos como subcompetencias
                    for o in list_outcomes(cg_id) or []:
                        oid = o.get("id")
                        name = (o.get("display_name") or o.get("title") or f"Outcome {oid}").strip()
                        if oid is not None:
                            outcome_rows.append({
                                "outcome_id": oid,
                                "subcompetencia": name,
                                "competencia_general": cg_name
                            })

    # Fallback 1: algunos tenants niegan root_outcome_group pero permiten listar grupos del curso
    if not outcome_rows:
        url = f"{BASE_URL}/api/v1/courses/{course_id}/outcome_groups"
        pages = _get_with_pagination(url, params={"per_page": 100})
        groups = []
        for pg in pages:
            groups.extend(_extract_list(pg, ["outcome_groups", "groups"]))
        # Tomamos cada grupo como CG y sus subgrupos como subcompetencias
        for g in groups:
            gid = g.get("id")
            gname = (g.get("title") or g.get("name") or f"Group {gid}").strip()
            subcomps = list_subgroups(gid) or []
            if subcomps:
                for sc in subcomps:
                    sc_id = sc.get("id")
                    sc_name = (sc.get("title") or sc.get("name") or f"Subcomp {sc_id}").strip()
                    for o in gather_all_outcomes_under(sc_id) or []:
                        oid = o.get("id")
                        if oid is not None:
                            outcome_rows.append({
                                "outcome_id": oid,
                                "subcompetencia": sc_name,
                                "competencia_general": gname
                            })
            # outcomes directos del grupo como subcompetencias
            for o in list_outcomes(gid) or []:
                oid = o.get("id")
                oname = (o.get("display_name") or o.get("title") or f"Outcome {oid}").strip()
                if oid is not None:
                    outcome_rows.append({
                        "outcome_id": oid,
                        "subcompetencia": oname,
                        "competencia_general": gname
                    })

    map_df = pd.DataFrame(outcome_rows).drop_duplicates(subset=["outcome_id","subcompetencia"])
    return map_df

# =========================
# 3) Pivot Alumno x Subcompetencia
# =========================
def build_pivot(df_results, map_df, metric="score"):
    if df_results.empty:
        return pd.DataFrame()

    # Si no hay mapa (no accesible árbol), fallback: usar outcome_name como subcompetencia
    if map_df is None or map_df.empty:
        tmp = df_results.rename(columns={"outcome_name": "subcompetencia"}).copy()
        tmp["competencia_general"] = "(Desconocida)"
        df = tmp
    else:
        df = df_results.merge(map_df, on="outcome_id", how="left")
        # Si tras el merge muchas subcompetencias quedan NaN, también aplicamos fallback para esas filas
        missing = df["subcompetencia"].isna()
        if missing.any():
            df.loc[missing, "subcompetencia"] = df.loc[missing, "outcome_name"]
            df.loc[missing, "competencia_general"] = "(Derivado)"

    if metric not in df.columns:
        metric = "score"
    df[metric] = pd.to_numeric(df[metric], errors="coerce")

    pivot = pd.pivot_table(
        df,
        index="usuario",
        columns="subcompetencia",
        values=metric,
        aggfunc="sum",
        fill_value=0
    )
    pivot = pivot.reindex(sorted(pivot.columns), axis=1)
    pivot["TOTAL"] = pivot.sum(axis=1)
    return pivot.reset_index()

# =========================
# Streamlit UI
# =========================
st.set_page_config(page_title="Canvas: Suma por Subcompetencia", page_icon="📊", layout="wide")
st.title("Suma de resultados por Subcompetencia (todas las CG y sus subcompetencias)")

with st.sidebar:
    st.subheader("Credenciales")
    st.caption("Usa variables de entorno o st.secrets")
    st.code('export API_TOKEN="..." \nexport BASE_URL="https://tu-dominio.instructure.com"', language="bash")
    metric = st.selectbox("Métrica a sumar", ["score", "percent"], index=0)
    force_fallback = st.checkbox("Forzar fallback si no hay árbol de grupos", value=True)
    st.divider()
    st.caption(f"BASE_URL: {BASE_URL}")

course_id = st.text_input("Course ID", placeholder="Ej: 12345")
run_btn = st.button("Generar tabla")

if run_btn:
    if not API_TOKEN or not BASE_URL:
        st.error("Falta configurar API_TOKEN y/o BASE_URL.")
    elif not course_id.strip():
        st.error("Debes ingresar un Course ID.")
    else:
        try:
            with st.spinner("Consultando outcome results..."):
                df_res = get_outcome_results(course_id.strip())

            if df_res.empty:
                st.info("No se encontraron outcome results (o no hay permisos).")
            else:
                with st.spinner("Mapeando outcome → subcompetencia..."):
                    map_df = build_outcome_to_subcompetency_map(course_id.strip())
                    if force_fallback and (map_df is None or map_df.empty):
                        st.warning("Árbol de grupos no accesible/vacío. Aplicando fallback con nombres de outcomes como subcompetencias.")
                        map_df = pd.DataFrame()  # activará fallback interno del pivot

                pivot = build_pivot(df_res, map_df, metric=metric)
                if pivot.empty:
                    st.info("No hubo coincidencias ni con fallback.")
                else:
                    st.success(f"Tabla generada (métrica: {metric}).")
                    st.dataframe(pivot, use_container_width=True)

                    csv = pivot.to_csv(index=False).encode("utf-8")
                    st.download_button(
                        "Descargar CSV",
                        data=csv,
                        file_name=f"alumno_x_subcompetencia_{course_id}_{metric}.csv",
                        mime="text/csv"
                    )

                # Debug panel
                with st.expander("🛠️ Debug (árbol de grupos)"):
                    try:
                        root = get_root_outcome_group(course_id.strip())
                        st.write("root_outcome_group:", root if root else "(no accesible)")
                        if root and root.get("id"):
                            cgs = list_subgroups(root["id"])
                            st.write(f"CG detectadas: {len(cgs)}")
                            if cgs:
                                sample_cg = cgs[0]
                                st.write("Ejemplo CG:", sample_cg)
                                scs = list_subgroups(sample_cg.get("id"))
                                st.write(f"Subcompetencias en CG[0]: {len(scs)}")
                                if scs:
                                    st.write("Ejemplo subcompetencia:", scs[0])
                                outs_in_cg = list_outcomes(sample_cg.get("id"))
                                st.write(f"Outcomes directos en CG[0]: {len(outs_in_cg)}")
                    except Exception as _:
                        st.write("No se pudo mostrar debug.")
        except requests.HTTPError as e:
            st.error(f"Error HTTP: {e.response.status_code}")
            with st.expander("Ver detalle del error"):
                try:
                    st.write("URL:", e.response.request.url)
                    st.write("Respuesta:", e.response.text)
                except Exception:
                    st.write("Sin detalle.")
        except Exception as e:
            st.error(f"Ocurrió un error: {e}")
