import streamlit as st
import requests
from urllib.parse import urljoin
import re
from collections import defaultdict
from decouple import config

# ==== CONFIGURACIÓN: ya las tienes definidas, las dejo aquí como recordatorio ====
TOKEN = config('TOKEN')
BASE_URL  = config('URL')  # sin slash final

# ==== HTTP helpers (paginación por Link header) ====
def _auth_headers():
    return {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}

def _extract_next_link(link_header: str):
    if not link_header:
        return None
    for part in link_header.split(","):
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
        r = requests.get(url, headers=_auth_headers(), params=params, allow_redirects=True, timeout=90)
        r.raise_for_status()
        data = r.json()
        if isinstance(data, list):
            items.extend(data)
        else:
            if not items:
                return [data]
            items.append(data)
        url = _extract_next_link(r.headers.get("Link"))
        params = None
    return items

def canvas_get_json(url, params=None):
    if url.startswith("/"):
        url = urljoin(BASE_URL, url)
    r = requests.get(url, headers=_auth_headers(), params=params, allow_redirects=True, timeout=90)
    r.raise_for_status()
    return r.json()

# ==== OUTCOMES / GROUPS ====
def get_root_outcome_group(context: str, context_id: str):
    path = f"/api/v1/{context}/{context_id}/root_outcome_group"
    r = requests.get(urljoin(BASE_URL, path), headers=_auth_headers(), allow_redirects=True, timeout=60)
    r.raise_for_status()
    return r.json()

def list_subgroups_for(group, context: str, context_id: str):
    sub_url = group.get("subgroups_url") or f"/api/v1/{context}/{context_id}/outcome_groups/{group['id']}/subgroups"
    return canvas_get(sub_url)

def list_outcomes_for_group(group, context: str, context_id: str, outcome_style="abbrev"):
    out_url = group.get("outcomes_url") or f"/api/v1/{context}/{context_id}/outcome_groups/{group['id']}/outcomes"
    sep = "&" if "?" in out_url else "?"
    return canvas_get(out_url + f"{sep}outcome_style={outcome_style}")

def build_groups_with_outcomes(context: str, context_id: str):
    """
    Devuelve:
      groups: [{group_id, path, title, outcomes:[{outcome:{id,title}}]}] SOLO grupos con outcomes
      outcome_to_group_path: dict outcome_id -> path
      outcome_titles: dict outcome_id -> title
    """
    root = get_root_outcome_group(context, context_id)
    stack = [(root, None)]
    groups = []
    outcome_to_group_path = {}
    outcome_titles = {}

    while stack:
        group, prefix = stack.pop()
        title = group.get("title") or "(Sin título)"
        path = title if not prefix else f"{prefix} › {title}"

        outs = list_outcomes_for_group(group, context, context_id, outcome_style="abbrev")
        outs_clean = []
        for olink in outs:
            o = olink.get("outcome") or {}
            oid = o.get("id")
            if oid is None:
                continue
            outcome_titles[oid] = o.get("title") or f"Outcome {oid}"
            outcome_to_group_path[oid] = path
            outs_clean.append({"outcome": {"id": oid, "title": outcome_titles[oid]}})

        if outs_clean:
            groups.append({
                "group_id": group.get("id"),
                "title": title,
                "path": path,
                "outcomes": outs_clean
            })

        for sg in list_subgroups_for(group, context, context_id):
            stack.append((sg, path))

    return groups, outcome_to_group_path, outcome_titles

# ==== USERS ====
def list_course_students(course_id: str):
    url = f"/api/v1/courses/{course_id}/users"
    params = {"enrollment_type[]": "student", "per_page": 100}
    return canvas_get(url, params=params)

# ==== ROLLUPS (Plan A) ====
def get_outcome_rollups(course_id: str, user_ids, outcome_ids):
    """
    GET /api/v1/courses/:course_id/outcome_rollups
    Devuelve JSON con rollups por usuario (scores: [{score,count,links:{outcome}}])
    """
    url = f"/api/v1/courses/{course_id}/outcome_rollups"
    params = []
    for uid in user_ids:
        params.append(("user_ids[]", str(uid)))
    for oid in outcome_ids:
        params.append(("outcome_ids[]", str(oid)))
    # incluye usuarios para mapear nombres; no excluimos "missing_user_rollups" para mantener todos
    params.append(("include[]", "users"))
    r = requests.get(urljoin(BASE_URL, url), headers=_auth_headers(), params=params, timeout=90)
    r.raise_for_status()
    return r.json()

# ==== OUTCOME RESULTS (Plan B) ====
def get_outcome_results(course_id: str, user_ids, outcome_ids, include_hidden=True):
    """
    GET /api/v1/courses/:course_id/outcome_results
    Devuelve lista de OutcomeResult {score, links:{user,learning_outcome}, ...}
    """
    url = f"/api/v1/courses/{course_id}/outcome_results"
    params = []
    for uid in user_ids:
        params.append(("user_ids[]", str(uid)))
    for oid in outcome_ids:
        params.append(("outcome_ids[]", str(oid)))
    if include_hidden:
        params.append(("include_hidden", "true"))
    # Este endpoint es paginado
    return canvas_get(url, params=params)

# ==== STREAMLIT UI ====
st.set_page_config(page_title="Sumador de puntajes de competencias por alumno", page_icon="📊", layout="wide")
st.title("📊 Sumador de puntajes de competencias por alumno")

course_id = st.text_input("Course ID", value="", placeholder="Ej: 12345")

if st.button("Calcular"):
    if not TOKEN or not BASE_URL or not course_id.strip():
        st.error("Falta configurar TOKEN, BASE_URL o el Course ID.")
    else:
        try:
            # 1) Grupos con outcomes
            groups, outcome_to_group_path, outcome_titles = build_groups_with_outcomes("courses", course_id.strip())
            if not groups:
                st.info("No hay grupos con competencias en este curso.")
                st.stop()

            # 2) Estudiantes
            students = list_course_students(course_id.strip())
            if not students:
                st.info("No hay estudiantes (o faltan permisos).")
                st.stop()
            user_ids = [u["id"] for u in students]
            user_by_id = {u["id"]: u for u in students}

            # 3) outcome_ids
            outcome_ids = []
            group_outcome_sets = {}
            for g in groups:
                s = set()
                for ol in g["outcomes"]:
                    oid = ol["outcome"]["id"]
                    s.add(oid)
                    if oid not in outcome_ids:
                        outcome_ids.append(oid)
                group_outcome_sets[g["path"]] = s

            # ---------- PLAN A: ROLLUPS (sumar scores por grupo) ----------
            roll = get_outcome_rollups(course_id.strip(), user_ids, outcome_ids)
            rollups = roll.get("rollups", [])
            # user -> outcome_id -> score (del rollup, si existe)
            user_outcome_score = defaultdict(dict)
            for ru in rollups:
                uid = (ru.get("links") or {}).get("user")
                for sc in (ru.get("scores") or []):
                    oid = (sc.get("links") or {}).get("outcome")
                    score_val = sc.get("score", None)
                    if uid is not None and oid is not None and score_val is not None:
                        user_outcome_score[int(uid)][int(oid)] = float(score_val)

            # armar suma por grupo
            def build_sum_table_from_scores(uos: dict):
                rows = []
                group_paths = list(group_outcome_sets.keys())
                header = ["Estudiante"] + group_paths
                for uid in user_ids:
                    name = user_by_id.get(uid, {}).get("sortable_name") or user_by_id.get(uid, {}).get("name") or f"User {uid}"
                    row_vals = [name]
                    for gp in group_paths:
                        outcome_ids_group = group_outcome_sets[gp]
                        total = 0.0
                        for oid in outcome_ids_group:
                            if oid in uos.get(uid, {}):
                                total += uos[uid][oid]
                        row_vals.append(total)
                    rows.append(row_vals)
                rows.sort(key=lambda r: r[0].lower())
                data = {header[i]: [row[i] for row in rows] for i in range(len(header))}
                return data, group_paths

            table_data, group_paths = build_sum_table_from_scores(user_outcome_score)

            # ¿Todos en cero? fallback a outcome_results (PLAN B)
            all_zero = True
            for k in table_data:
                if k == "Estudiante":
                    continue
                if any(v != 0 for v in table_data[k]):
                    all_zero = False
                    break

            if all_zero:
                # ---------- PLAN B: OUTCOME RESULTS (sumar scores crudos por outcome) ----------
                results = get_outcome_results(course_id.strip(), user_ids, outcome_ids, include_hidden=True)
                # sumar por usuario y outcome (pueden existir múltiples alineaciones para un mismo outcome)
                uo_sum = defaultdict(lambda: defaultdict(float))
                for res in results:
                    links = res.get("links") or {}
                    uid = links.get("user")
                    oid = links.get("learning_outcome")
                    score = res.get("score")
                    if uid is not None and oid is not None and score is not None:
                        uo_sum[int(uid)][int(oid)] += float(score)

                table_data, group_paths = build_sum_table_from_scores(uo_sum)

            st.subheader("Suma de puntajes por estudiante y por grupo")
            #st.caption("Si inicialmente ves todo en 0, el app recurre automáticamente a 'outcome_results' (con include_hidden=true) para sumar los puntajes crudos por outcome.")
            st.dataframe(table_data, use_container_width=True)

            with st.expander("Grupos incluidos y outcomes"):
                for g in groups:
                    st.markdown(f"**{g['path']}**")
                    st.write(", ".join([f"{ol['outcome']['title']} (#{ol['outcome']['id']})" for ol in g["outcomes"]]))

            st.success("Listo.")

        except requests.HTTPError as e:
            st.error(f"Error HTTP: {e.response.status_code} – {e.response.text}")
        except Exception as ex:
            st.error(f"Ocurrió un error: {ex}")
