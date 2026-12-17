"""
tests/test_regtime.py — Unit tests for RegTime foundation fixes & F1-F5 core logic (no DB required).
"""
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.temporal import is_change_query, parse_as_of_date, resolve_temporal_params
from app.services.verifier import verify_answer
from eval.calibrate_threshold import find_optimal_threshold
from eval.metrics import bootstrap_ci, cohens_kappa, faithfulness_rate
from ingest.diff_engine import align_chunks_for_pair
from ingest.extract_metadata import (
    detect_supersessions,
    extract_dates,
    normalize_circular_no,
)
from ingest.extract_obligations import validate_obligation_row


# ── 1. Supersession Regex (10+ real regulatory sentences) ──────────────────────

@pytest.mark.parametrize(
    "sentence,expected_rel,expected_ref_substr",
    [
        ("This Master Direction supersedes RBI/2015-16/100 on KYC norms.", "supersedes", "RBI/2015-16/100"),
        ("Issued in supersession of circular RBI/2019-20/45 dated May 10, 2019.", "supersedes", "RBI/2019-20/45"),
        ("Earlier circular RBI/2018-19/12 stands superseded with immediate effect.", "supersedes", "RBI/2018-19/12"),
        ("Circular SEBI/HO/IMD/DF3/CIR/2020/110 stands replaced by this framework.", "supersedes", "SEBI/HO/IMD/DF3/CIR/2020/110"),
        ("The directions in RBI/2017-18/55 are hereby rescinded.", "withdraws", "RBI/2017-18/55"),
        ("SEBI hereby withdraws circular SEBI/HO/CFD/CMD/CIR/2019/50.", "withdraws", "SEBI/HO/CFD/CMD/CIR/2019/50"),
        ("RBI cancels circular RBI/2016-17/22 effective immediately.", "withdraws", "RBI/2016-17/22"),
        ("In partial modification of RBI/2021-22/88, banks shall maintain...", "supersedes", "RBI/2021-22/88"),
        ("This circular amends Master Direction RBI/2020-21/14.", "amends", "RBI/2020-21/14"),
        ("SEBI modifies circular SEBI/HO/MRD/DP/CIR/2021/33 regarding T+1 settlement.", "amends", "SEBI/HO/MRD/DP/CIR/2021/33"),
    ],
)
def test_supersession_regex_real_sentences(sentence, expected_rel, expected_ref_substr):
    hits = detect_supersessions(sentence, "NEW-DOC-01")
    assert hits, f"Expected match for: {sentence}"
    assert any(
        h["relation"] == expected_rel and expected_ref_substr.upper() in h["old_ref"].upper()
        for h in hits
    )


def test_normalize_circular_no():
    assert normalize_circular_no("RBI / 2023-24 / 100") == "RBI/2023-24/100"


# ── 2. Date Extraction (issue_date vs effective_from) ─────────────────────────

def test_extract_dates_separate_effective_date():
    text = (
        "RESERVE BANK OF INDIA\n"
        "RBI/2023-24/10\n"
        "Date: 15 January 2024\n"
        "These directions shall come into force on 1 April 2024."
    )
    d = extract_dates(text)
    assert d["issue_date"] == date(2024, 1, 15)
    assert d["effective_from"] == date(2024, 4, 1)
    assert d["effective_date_inferred"] is False
    assert d["date_confidence"] >= 0.9


def test_extract_dates_inferred_fallback():
    text = "RESERVE BANK OF INDIA\nDate: 04 September 2020\nPriority Sector Lending."
    d = extract_dates(text)
    assert d["issue_date"] == date(2020, 9, 4)
    assert d["effective_from"] == date(2020, 9, 4)
    assert d["effective_date_inferred"] is True


# ── 3. F1 Point-in-Time Temporal Parser ───────────────────────────────────────

def test_parse_as_of_date():
    assert parse_as_of_date("What was the KYC limit as on 1 April 2022?") == date(2022, 4, 1)
    assert parse_as_of_date("What was the rule as of 2020-06-30?") == date(2020, 6, 30)
    assert parse_as_of_date("What was CRR in 2019?") == date(2019, 12, 31)
    assert parse_as_of_date("What was the rule before 2020?") == date(2019, 12, 31)
    mode, dt = resolve_temporal_params("What is the current KYC limit?")
    assert mode == "current" and dt == date.today()


def test_change_intent_detection():
    assert is_change_query("What changed in KYC limits since 2022?")
    assert not is_change_query("What is the KYC cash transaction limit?")


# ── 4. F4 Figure Verifier ─────────────────────────────────────────────────────

def test_verifier_passes_grounded_figures():
    chunks = [{"text": "The cash transaction threshold is Rs. 50,000 and CRAR is 11.5%."}]
    res = verify_answer("The limit is Rs 50,000 and CRAR is 11.5% [1].", chunks)
    assert res["ok"] is True
    assert res["status"] == "verified"


def test_verifier_flags_hallucinated_figures():
    chunks = [{"text": "The cash transaction threshold is Rs. 50,000."}]
    res = verify_answer("The cash transaction threshold is Rs 75,000 [1].", chunks)
    assert res["ok"] is False
    assert res["status"] == "unverified"
    assert any("75,000" in u for u in res["unverified"])


# ── 5. F2 Clause Alignment ────────────────────────────────────────────────────

def test_align_chunks_modified_added_removed():
    v1 = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    v2 = np.array([0.99, 0.14, 0.0], dtype=np.float32)  # cosine ~0.99 > 0.80
    v_new = np.array([0.0, 0.0, 1.0], dtype=np.float32)  # orthogonal < 0.80
    v_old_only = np.array([0.0, 1.0, 0.0], dtype=np.float32)

    old_chunks = [
        {"id": 1, "text": "The KYC limit is Rs 10,000.", "embedding": v1},
        {"id": 2, "text": "Legacy paper reporting rule.", "embedding": v_old_only},
    ]
    new_chunks = [
        {"id": 10, "text": "The KYC limit is Rs 50,000.", "embedding": v2},
        {"id": 11, "text": "Video KYC onboarding permitted.", "embedding": v_new},
    ]

    aligned = align_chunks_for_pair(old_chunks, new_chunks, sim_threshold=0.80)
    types = {a["change_type"] for a in aligned}
    assert types == {"modified", "added", "removed"}


# ── 6. F3 Obligation Hallucination Guard ──────────────────────────────────────

def test_obligation_guard_rejects_hallucination():
    chunk = "Banks must maintain a minimum CRAR of 11.5% including CCB."
    bad = {"subject": "CRAR", "kind": "limit", "value_text": "14%", "value_num": 14}
    good = {"subject": "CRAR", "kind": "limit", "value_text": "11.5%", "value_num": 11.5}
    assert validate_obligation_row(bad, chunk) is None
    ok = validate_obligation_row(good, chunk)
    assert ok is not None and ok["value_text"] == "11.5%"


# ── 7. Eval Metrics & Calibration ─────────────────────────────────────────────

def test_eval_metrics_ci_kappa_calibration():
    ci = bootstrap_ci([1.0, 1.0, 0.0, 1.0, 1.0])
    assert 0.0 <= ci["ci_low"] <= ci["mean"] <= ci["ci_high"] <= 1.0
    assert cohens_kappa([1, 0, 1, 0], [1, 0, 1, 0]) == 1.0
    assert faithfulness_rate([{"ok": True}, {"ok": False}]) == 0.5

    cal = find_optimal_threshold([0.75, 0.80, 0.65], [0.20, 0.25, 0.30])
    assert 0.30 <= cal["optimal_threshold"] <= 0.65
    assert cal["optimal_refusal_f1"] == 1.0


def test_lineage_manifests_have_10_plus_chains():
    from ingest.build_index import _load_manifest_map
    from ingest.discover_lineages import match_lineage

    m = _load_manifest_map()
    lineages = {}
    edges = 0
    for doc_id, item in m.items():
        lid = item.get("lineage_id")
        if lid:
            lineages.setdefault(lid, []).append(doc_id)
        for k in ("supersedes", "amends", "withdraws"):
            edges += len(item.get(k) or [])

    multi = [k for k, v in lineages.items() if len(v) > 1]
    assert len(multi) >= 10
    assert edges >= 20
    assert match_lineage("SEBI", "Master Circular for Mutual Funds 2024") == "SEBI-MF"
    assert match_lineage("RBI", "Master Direction - Know Your Customer Direction") == "RBI-KYC"
