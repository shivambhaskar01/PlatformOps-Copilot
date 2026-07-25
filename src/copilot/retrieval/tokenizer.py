"""Analyzer shared by BM25 and TF-IDF.

Deliberately hand-written rather than pulled from a library: infra vocabulary
needs specific handling. ``CrashLoopBackOff`` must match ``crashloop backoff``,
``OOMKilled`` must survive as a unit, and versioned identifiers such as
``1.29.4`` must not be shredded into digits.
"""

from __future__ import annotations

import re
from functools import lru_cache

_TOKEN = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

# Small, targeted stoplist. Removing infra-relevant words like "not", "down" or
# "failed" would destroy recall on incident queries, so they stay.
STOPWORDS = frozenset(
    """
a an the and or of to in on for with without at by from as is are was were be been being
this that these those it its into over under about we you they i my our your their there
what which who whom how why when where do does did doing done have has had having
can could should would may might must shall will just also very much more most other some
any all each both few than too then so such only own same s t don now
""".split()
)

# Domain synonyms folded at analysis time so a query and a runbook that use
# different names for the same failure still meet in the inverted index.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "oomkilled": ("oom", "memory", "killed"),
    "oom": ("memory",),
    "crashloopbackoff": ("crashloop", "backoff", "restart"),
    "crashloop": ("restart",),
    "imagepullbackoff": ("image", "pull", "backoff"),
    "hpa": ("autoscaler", "autoscaling"),
    "pvc": ("volume", "storage"),
    "5xx": ("error", "errors"),
    "503": ("unavailable", "5xx"),
    "504": ("timeout", "5xx"),
    "mttr": ("recovery", "time"),
    "k8s": ("kubernetes",),
    "tf": ("terraform",),
    "rds": ("database",),
    "sg": ("security", "group"),
    "iam": ("permission", "permissions"),
    "argocd": ("argo", "gitops"),
    "svc": ("service",),
    "ns": ("namespace",),
    "deploy": ("deployment",),
    "cpu": ("throttling",),
}

_SUFFIXES = ("ings", "ing", "edly", "ies", "es", "ed", "s")


@lru_cache(maxsize=100_000)
def stem(token: str) -> str:
    """Very light suffix stripping. Aggressive stemming hurts identifiers."""
    if len(token) <= 4 or not token.isalpha():
        return token
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            root = token[: -len(suffix)]
            if suffix == "ies":
                return root + "y"
            if suffix in {"ing", "ings", "ed"} and root.endswith(("bb", "dd", "gg", "mm", "nn", "pp", "tt")):
                return root[:-1]
            return root
    return token


def split_identifiers(text: str) -> str:
    """``CrashLoopBackOff`` -> ``Crash Loop Back Off`` while keeping the original."""
    return _CAMEL_BOUNDARY.sub(" ", text)


def tokenize(text: str, *, expand_synonyms: bool = True, apply_stemming: bool = True) -> list[str]:
    if not text:
        return []
    lowered = f"{text} {split_identifiers(text)}".lower()
    tokens: list[str] = []
    for raw in _TOKEN.findall(lowered):
        if raw in STOPWORDS or len(raw) < 2:
            continue
        base = stem(raw) if apply_stemming else raw
        tokens.append(base)
        # Dotted/underscored identifiers also contribute their parts, so
        # "payments-api" matches a runbook that writes "payments api".
        if any(sep in raw for sep in "._-"):
            for part in re.split(r"[._-]", raw):
                if len(part) >= 2 and part not in STOPWORDS:
                    tokens.append(stem(part) if apply_stemming else part)
        if expand_synonyms:
            for extra in SYNONYMS.get(raw, ()):
                tokens.append(stem(extra) if apply_stemming else extra)
    return tokens


def unique_terms(text: str) -> set[str]:
    return set(tokenize(text))
