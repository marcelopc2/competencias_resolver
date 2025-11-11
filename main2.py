import streamlit as st
import requests
import pandas as pd
from collections import defaultdict
from urllib.parse import urljoin
import re


# ======== CONFIGURA TUS CONSTANTES AQUÍ ========
TOKEN = "15510~KhhtnctuRzYXD2frxvfyDG7GtPZLAkQfJNZt82JNCFmVa6Tz4r2PmPR7N2fHkUkt"
BASE_URL  = "https://canvas.uautonoma.cl"  # sin slash final
# ==============================================

st.set_page_config(page_title="Canvas Outcomes – Suma por Subcategoría", layout="wide")
st.title("Outcomes por estudiante (suma por subcategoría)")

# ================== LÓGICA API CANVAS ==================

def _auth_headers():
    return {"Authorization": f"Bearer {TOKEN}"}

def _get_with_pagination(url, params=None, per_page=100):
    """
    Llama GET con paginación (Link headers).
    Para /outcome_rollups Canvas devuelve objetos con 'rollups' y 'linked'.
    Concatenamos todas las páginas.
    """
    if params is None:
        params = {}
    params.setdefault("per_page", per_page)

    out_rollups = []
    linked_agg = defaultdict(list)

    while True:
        resp = requests.get(url, headers=_auth_headers(), params=params, timeout=60)
        if resp.status_code != 200:
            raise RuntimeError(f"Error {resp.status_code}: {resp.text}")

        data = resp.json()
        out_rollups.extend(data.get("rollups", []))

        linked = data.get("linked", {}) or {}
        for k, items in linked.items():
            # Evita duplicados simples por id si vienen repetidos
            existing_ids = {x.get("id") for x in linked_agg[k]}
            for it in items:
                if it.get("id") not in existing_ids:
                    linked_agg[k].append(it)

        # Link header
        link = resp.headers.get("Link", "")
        next_url = None
        for part in link.split(","):
            if 'rel="next"' in part:
                start = part.find("<") + 1
                end = part.find(">")
                if start > 0 and end > start:
                    next_url = part[start:end]
                break
        if not next_url:
            break
        url = next_url
        params = {}

    return {"rollups": out_rollups, "linked": dict(linked_agg)}

def fetch_outcome_rollups(course_id: str, per_page: int = 100):
    """
    GET /api/v1/courses/:course_id/outcome_rollups
    incluye: outcomes, users, outcome_paths (vigente)
    """
    url = urljoin(BASE_URL, f"/api/v1/courses/{course_id}/outcome_rollups")
    params = [
        ("include[]", "outcomes"),
        ("include[]", "users"),
        ("include[]", "outcome_paths"),
    ]
    # convertimos a dict para requests; al paginar pasamos absolute next links
    return _get_with_pagination(url, params=dict(params), per_page=per_page)


# ================== TRANSFORMACIÓN DE DATOS ==================

def _part_name(p):
    # Canvas a veces usa 'name' y otras 'display_name'
    return (p.get("display_name") or p.get("name") or "").strip()

def build_subcategory_map(linked: dict):
    """
    outcome_id -> subcategoría (p.ej., 'RA(D)2.2' o 'RA(G)2.2').
    Regla: tomar la penúltima 'part' del outcome_path (padre del outcome).
    Fallback: extraer RA(...) del título del outcome; si no, 'Sin subcategoría'.
    """
    outcomes = {o["id"]: o for o in (linked.get("outcomes") or [])}
    subcat_by_outcome = {}

    for path in (linked.get("outcome_paths") or []):
        oid = path.get("id")
        parts = path.get("parts") or []
        subcat = None

        if len(parts) >= 2:
            subcat = _part_name(parts[-2])

        if not subcat:
            # Fallback por título
            title = (outcomes.get(oid, {}) or {}).get("title") or ""
            m = re.search(r"RA\([A-Za-z]\)[\w\.\-]*", title)
            subcat = m.group(0) if m else "Sin subcategoría"

        subcat_by_outcome[oid] = subcat

    # outcomes sin path: fallback
    for oid, o in outcomes.items():
        if oid not in subcat_by_outcome:
            title = (o or {}).get("title") or ""
            m = re.search(r"RA\([A-Za-z]\)[\w\.\-]*", title)
            subcat_by_outcome[oid] = m.group(0) if m else "Sin subcategoría"

    return subcat_by_outcome

def build_user_map(linked: dict):
    """user_id -> nombre (sortable_name/name)"""
    umap = {}
    for u in (linked.get("users") or []):
        uid = u.get("id")
        umap[uid] = u.get("sortable_name") or u.get("name") or f"User {uid}"
    return umap

def rollups_to_dataframe(payload: dict) -> pd.DataFrame:
    """
    DataFrame final:
      - Filas: Estudiante
      - Columnas: Subcategorías (p.ej., RA(D)2.2, RA(G)2.2, …)
      - Valores: suma de 'score' de todos los outcomes bajo cada subcategoría
    """
    rollups = payload.get("rollups", [])
    linked = payload.get("linked", {}) or {}
    subcat_map = build_subcategory_map(linked)
    user_map = build_user_map(linked)

    aggregates = defaultdict(lambda: defaultdict(float))
    all_subcats = set()

    for r in rollups:
        uid = (r.get("links") or {}).get("user")
        if not uid:
            continue

        for sc in (r.get("scores") or []):
            outcome_id = (sc.get("links") or {}).get("outcome")
            # score None => 0.0
            try:
                score = float(sc.get("score") or 0.0)
            except Exception:
                score = 0.0

            subcat = subcat_map.get(outcome_id, "Sin subcategoría")
            aggregates[uid][subcat] += score
            all_subcats.add(subcat)

    subcats_sorted = sorted(all_subcats, key=lambda x: str(x))
    rows = []
    for uid, subs in aggregates.items():
        row = {"Estudiante": user_map.get(uid, f"User {uid}"), "User ID": uid}
        total = 0.0
        for s in subcats_sorted:
            val = subs.get(s, 0.0)
            row[s] = val
            total += val
        row["Total"] = total
        rows.append(row)

    df = pd.DataFrame(rows)
    if not df.empty:
        ordered = ["Estudiante", "User ID"] + subcats_sorted + ["Total"]
        df = df[ordered].sort_values(["Estudiante"]).reset_index(drop=True)
    return df


# -------- Inputs UI --------
course_id = st.text_input("Course ID", placeholder="Ej: 12345")
per_page = st.number_input("Elementos por página (API Canvas)", min_value=10, max_value=100, value=100, step=10)
if st.button("Procesar"):
    if not course_id.strip():
        st.error("Debes ingresar un Course ID.")
    else:
        try:
            with st.spinner("Consultando Canvas y construyendo sumatorias..."):
                payload = fetch_outcome_rollups(course_id.strip(), per_page=per_page)
                df = rollups_to_dataframe(payload)

            if df.empty:
                st.warning("No se encontraron rollups de outcomes para este curso o no hay estudiantes con resultados.")
            else:
                st.success("¡Listo! Abajo están las sumas por subcategoría (1 alumno por fila).")
                st.dataframe(df, use_container_width=True)
                st.download_button(
                    "Descargar CSV",
                    df.to_csv(index=False).encode("utf-8"),
                    file_name=f"outcomes_rollups_course_{course_id}.csv",
                    mime="text/csv",
                )

            with st.expander("Ver payload 'linked' para auditoría (outcomes y outcome_paths)"):
                st.json({k: payload.get("linked", {}).get(k) for k in ["outcomes", "outcome_paths"]})

        except Exception as e:
            st.error(f"Ocurrió un error: {e}")
            st.info("Verifica TOKEN/BASE_URL y permisos. También valida que el curso tenga Outcomes con resultados.")


