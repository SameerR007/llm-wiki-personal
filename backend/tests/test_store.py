import pytest

from app.graph import vocab as V
from app.graph.store import GraphStore, add_from_clauses, iri, lit


def test_from_clauses_are_backend_controlled():
    q = "SELECT ?s FROM <http://evil/graph> WHERE { ?s ?p ?o }"
    out = add_from_clauses(q, ["http://kg.local/graph/ontology"])
    assert "evil" not in out and "FROM <http://kg.local/graph/ontology>" in out
    with pytest.raises(ValueError):
        add_from_clauses("INSERT DATA { <a> <b> <c> }", [])


def test_live_graphs_exclude_questions_meta_hidden_and_pending():
    st = GraphStore()
    st.add(V.file_iri("a"), V.RDFS_LABEL, lit("a"), V.g_source("a"))
    st.add(V.file_iri("b"), V.RDFS_LABEL, lit("b"), V.g_source("b"))
    st.add(V.question_iri("q"), V.RDFS_LABEL, lit("secret question"), V.G_QUESTIONS)
    st.set_status(V.file_iri("b"), V.REMOVED)
    st.add(V.g_enrich("r1"), V.kg("reviewStatus"), lit("pending"), V.G_META)
    st.add("http://kg.local/resource/ent/x", V.RDFS_LABEL, lit("x"), V.g_enrich("r1"))
    graphs = st.live_data_graphs()
    assert V.g_source("a") in graphs
    assert V.g_source("b") not in graphs
    assert V.G_QUESTIONS not in graphs and V.G_META not in graphs
    assert V.g_enrich("r1") not in graphs
    assert V.g_enrich("r1") in st.live_data_graphs(include_runs=["r1"])
    _, res = st.live_query("SELECT ?s ?l WHERE { ?s rdfs:label ?l }")
    labels = {r["l"].value for r in res[2]}
    assert labels == {"a"}
    # even GRAPH patterns cannot reach the questions graph
    _, res = st.live_query("SELECT ?l WHERE { GRAPH ?g { ?s rdfs:label ?l } }")
    assert "secret question" not in {r["l"].value for r in res[2]}
