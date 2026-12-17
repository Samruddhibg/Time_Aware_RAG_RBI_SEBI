/**
 * components/ChangeDiffView.jsx — F2 Side-by-side clause change diff across lineages.
 */
import React, { useEffect, useState } from 'react';
import { computeChanges, fetchChanges, fetchLineages } from '../api/askStream.js';

export function ChangeDiffView() {
  const [lineages, setLineages] = useState([]);
  const [selectedLineage, setSelectedLineage] = useState('');
  const [changes, setChanges] = useState([]);
  const [loading, setLoading] = useState(false);
  const [computing, setComputing] = useState(false);
  const [error, setError] = useState(null);

  const loadLineages = async () => {
    try {
      const data = await fetchLineages();
      const list = data.lineages || [];
      setLineages(list);
      const multiVersion = list.find(l => l.versions.length > 1) || list[0];
      if (multiVersion && !selectedLineage) {
        setSelectedLineage(multiVersion.lineage_id);
      }
    } catch (e) {
      setError(e.message);
    }
  };

  useEffect(() => {
    loadLineages();
  }, []);

  useEffect(() => {
    if (!selectedLineage) return;
    setLoading(true);
    fetchChanges(selectedLineage)
      .then(d => setChanges(d.changes || []))
      .catch(e => setError(e.message))
      .finally(() => setLoading(false));
  }, [selectedLineage]);

  const handleCompute = async () => {
    setComputing(true);
    setError(null);
    try {
      await computeChanges(false);
      await loadLineages();
      if (selectedLineage) {
        const d = await fetchChanges(selectedLineage);
        setChanges(d.changes || []);
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setComputing(false);
    }
  };

  return (
    <div className="panel-page">
      <div className="panel-toolbar">
        <div>
          <h2 className="panel-title">What Changed — Clause-Level Diff</h2>
          <p className="panel-sub">Compare aligned clauses and numeric/date changes across superseded regulatory versions.</p>
        </div>
        <div className="panel-actions">
          <select
            className="rt-select"
            value={selectedLineage}
            onChange={(e) => setSelectedLineage(e.target.value)}
            aria-label="Select regulatory lineage"
          >
            {lineages.map(l => (
              <option key={l.lineage_id} value={l.lineage_id}>
                [{l.regulator}] {l.lineage_id} ({l.versions.length} ver · {l.modified_count + l.added_count + l.removed_count} diffs)
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn--primary"
            onClick={handleCompute}
            disabled={computing}
          >
            {computing ? 'Computing…' : 'Compute Diffs'}
          </button>
        </div>
      </div>

      {error && <div className="rt-alert">{error}</div>}
      {loading && <p className="panel-muted">Loading clause diffs…</p>}

      {!loading && changes.length === 0 && (
        <div className="empty-box">
          No clause diffs found for this lineage yet. Ensure you have supersession links in the corpus and click <strong>Compute Diffs</strong>.
        </div>
      )}

      <div className="diff-list">
        {changes.map(ch => (
          <div key={ch.id} className={`diff-card diff-card--${ch.change_type}`}>
            <div className="diff-card-header">
              <span className={`diff-badge diff-badge--${ch.change_type}`}>
                {ch.change_type.toUpperCase()}
              </span>
              <span className="diff-pair">
                {ch.old_circular_no || ch.old_doc_id || '—'} → {ch.new_circular_no || ch.new_doc_id || '—'}
              </span>
              {ch.similarity != null && ch.similarity > 0 && (
                <span className="diff-sim">sim {(ch.similarity * 100).toFixed(0)}%</span>
              )}
            </div>

            {ch.summary && <p className="diff-summary">{ch.summary}</p>}

            {(ch.old_values?.length > 0 || ch.new_values?.length > 0) && (
              <div className="diff-values">
                {ch.old_values?.length > 0 && (
                  <div className="diff-val-group">
                    <span className="diff-val-label">Old values:</span>
                    {ch.old_values.map((v, idx) => (
                      <span key={idx} className="val-pill val-pill--old">{v}</span>
                    ))}
                  </div>
                )}
                {ch.new_values?.length > 0 && (
                  <div className="diff-val-group">
                    <span className="diff-val-label">New values:</span>
                    {ch.new_values.map((v, idx) => (
                      <span key={idx} className="val-pill val-pill--new">{v}</span>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div className="diff-columns">
              <div className="diff-col diff-col--old">
                <div className="diff-col-title">Previous ({ch.old_doc_id || 'None'})</div>
                <div className="diff-col-text">{ch.old_text || '— Clause not present in earlier version —'}</div>
              </div>
              <div className="diff-col diff-col--new">
                <div className="diff-col-title">Updated ({ch.new_doc_id || 'None'})</div>
                <div className="diff-col-text">{ch.new_text || '— Clause removed in newer version —'}</div>
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
