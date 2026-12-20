"""Local vector retrieval over the current runbook rules (retired rules are never indexed)."""
import csv
from functools import lru_cache

from .. import config
from . import providers


def current_rules():
    with (config.DATA / "runbook.csv").open() as file:
        return [(r["id"], r["rule"]) for r in csv.DictReader(file) if r["status"] == "current"]


@lru_cache(maxsize=1)
def titan_index():
    """Bedrock embeddings of every current rule, built once per process."""
    return [(k, v, providers.titan_embed(v)) for k, v in current_rules()]


def retrieve(question):
    """Return ([(id, rule, vector)] ranked by similarity, provider label)."""
    def titan():
        return providers.titan_embed(question), titan_index()

    def on_host():
        rules = current_rules()
        # Embed the question and the tiny rule set together, in the same vector space.
        result = providers.local(texts=[question] + [rule for _, rule in rules])
        vectors = result["value"]
        return (vectors[0], [(k, v, vec) for (k, v), vec in zip(rules, vectors[1:], strict=True)]), result["model"]

    (query, rows), provider = providers.primary_or_local(titan, on_host, config.embed_model())
    ranked = sorted(rows, key=lambda r: sum(a * b for a, b in zip(query, r[2], strict=True)), reverse=True)
    return ranked, provider
