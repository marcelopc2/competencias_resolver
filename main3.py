import streamlit as st
import requests
from urllib.parse import urljoin
import re

# ==== CONFIGURACIÓN: ya las tienes definidas, las dejo aquí como recordatorio ====
TOKEN = "15510~KhhtnctuRzYXD2frxvfyDG7GtPZLAkQfJNZt82JNCFmVa6Tz4r2PmPR7N2fHkUkt"
BASE_URL  = "https://canvas.uautonoma.cl"  # sin slash final

# ==== HTTP helpers (paginación por Link header) ====
def _auth_headers():
    return {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}

def _extract_next_link(link_header: str):
    if not link_header:
        return None
    parts = link_header.split(",")
    for part in parts:
        if 'rel="next"' in part:
            m = re.search(r'<([^>]+)>', part)
            if m:
                return m.group(1)
    return None

def canvas_get(url, params=None):
    if url.startswith("/"):
        url = urljoin(BASE_URL, url)
    items = []
    while url:
        r = requests.get(url, headers=_auth_headers(), params=params, allow_redirects=True, timeout=30)
        r.raise_for_status()
        data = r.json()
        if isinstance(data, list):
            items.extend(data)
        else:
            if not items:
                return [data]
            else:
                items.append(data)
        next_url = _extract_next_link(r.headers.get("Link"))
        url = next_url
        params = None
    return items

# ==== OUTCOME GROUPS ====
def get_root_outcome_group(context: str, context_id: str):
    path = f"/api/v1/{context}/{context_id}/root_outcome_group"
    resp = requests.get(urljoin(BASE_URL, path), headers=_auth_headers(), allow_redirects=True, timeout=30)
    resp.raise_for_status()
    return resp.json()

def list_subgroups_for(group, context: str, context_id: str):
    sub_url = group.get("subgroups_url") or f"/api/v1/{context}/{context_id}/outcome_groups/{group['id']}/subgroups"
    return canvas_get(sub_url)

def list_outcomes_for_group(group, context: str, context_id: str, outcome_style="abbrev"):
    """
    Devuelve los OutcomeLink inmediatos del grupo (no recursivo).
    """
    out_url = group.get("outcomes_url") or f"/api/v1/{context}/{context_id}/outcome_groups/{group['id']}/outcomes"
    # Puedes pedir "full" si luego quieres más metadatos de cada outcome.
    return canvas_get(out_url + ("" if "?" in out_url else f"?outcome_style={outcome_style}"))

def walk_groups_with_counts(group, context: str, context_id: str, path_prefix=""):
    title = group.get("title") or "(Sin título)"
    current_path = title if not path_prefix else f"{path_prefix} › {title}"
    # contar outcomes inmediatos del grupo
    try:
        outcomes = list_outcomes_for_group(group, context, context_id, outcome_style="abbrev")
        outcome_count = len(outcomes)
    except requests.HTTPError as e:
        # si no tienes permisos o algo falla, lo marcamos como -1 para identificar
        outcome_count = -1

    rows = [{
        "group_id": group.get("id"),
        "name": title,
        "path": current_path,
        "outcomes_count": outcome_count,
        "url": group.get("url"),
    }]

    # recorrer hijos
    subgroups = list_subgroups_for(group, context, context_id)
    for sg in subgroups:
        rows.extend(walk_groups_with_counts(sg, context, context_id, current_path))
    return rows

# ==== UI STREAMLIT ====
st.set_page_config(page_title="Outcome Groups Explorer", page_icon="📚", layout="centered")
st.title("📚 Outcome Groups (Competencias) – con conteo de outcomes por grupo")

context = st.radio("Contexto Canvas", options=["courses", "accounts"], index=0, horizontal=True)
context_id = st.text_input(f"Ingrese el { 'Course ID' if context=='courses' else 'Account ID' }", value="", placeholder="Ej: 12345")

if st.button("Listar y contar"):
    if not TOKEN or not BASE_URL or not context_id.strip():
        st.error("Falta configurar TOKEN, BASE_URL o el ID.")
    else:
        try:
            root = get_root_outcome_group(context, context_id.strip())
            data = walk_groups_with_counts(root, context, context_id.strip())

            st.subheader("Grupos encontrados (todos)")
            st.caption("Incluye el root y todos los subgrupos; outcomes_count = -1 indica error de permisos o consulta.")
            st.dataframe(
                [{"path": r["path"], "outcomes_count": r["outcomes_count"]} for r in data],
                use_container_width=True
            )

            # solo los que tienen competencias (>=1)
            with_outcomes = [r for r in data if isinstance(r["outcomes_count"], int) and r["outcomes_count"] > 0]
            st.subheader("Solo grupos que tienen competencias (≥ 1)")
            if with_outcomes:
                st.dataframe(
                    [{"path": r["path"], "outcomes_count": r["outcomes_count"]} for r in with_outcomes],
                    use_container_width=True
                )
                st.success(f"{len(with_outcomes)} grupos tienen competencias vinculadas.")
            else:
                st.info("Ningún grupo tiene competencias vinculadas (o no hay permisos).")

        except requests.HTTPError as e:
            st.error(f"Error HTTP: {e.response.status_code} – {e.response.text}")
        except Exception as ex:
            st.error(f"Ocurrió un error: {ex}")
