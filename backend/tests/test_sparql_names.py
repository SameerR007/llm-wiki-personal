from app.agent.query import expand_res_names

R = "http://kg.local/resource/"
KNOWN = {R + "ent/project_phoenix", R + "ent/tom_becker"}


def test_slash_name_expanded():
    q = "SELECT ?x WHERE { res:ent/project_phoenix kg:owner ?x . }"
    assert expand_res_names(q, KNOWN) == f"SELECT ?x WHERE {{ <{R}ent/project_phoenix> kg:owner ?x . }}"


def test_missing_path_resolved_to_known_iri():
    q = "SELECT ?x WHERE { res:project_phoenix kg:owner ?x }"
    assert f"<{R}ent/project_phoenix>" in expand_res_names(q, KNOWN)


def test_literals_and_full_iris_untouched():
    q = f'SELECT ?x WHERE {{ <{R}ent/tom_becker> rdfs:label "res:ent/x" }}'
    assert expand_res_names(q, KNOWN) == q
