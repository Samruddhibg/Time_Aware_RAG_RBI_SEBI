/**
 * components/CorpusView.jsx — Corpus documents, lineages, and bitemporal validity intervals.
 */
import React, { useEffect, useState } from 'react';
import { fetchDocuments } from '../api/askStream.js';

export function CorpusView() {
  const [docs, setDocs] = useState([]);
  const [filterReg, setFilterReg] = useState('ALL');
  const [filterStatus, setFilterStatus] = useState('ALL');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetchDocuments()
      .then(d => setDocs(d.documents || []))
      .catch(e => setError(e.message))
      .finally(() => setLoading(false));
  }, []);

  const filtered = docs.filter(d => {
    if (filterReg !== 'ALL' && d.regulator !== filterReg) return false;
    if (filterStatus !== 'ALL' && d.status !== filterStatus) return false;
    return true;
  });

  return (
    <div className="panel-page">
      <div className="panel-toolbar">
        <div>
          <h2 className="panel-title">Corpus &amp; Rule Lineages ({filtered.length})</h2>
          <p className="panel-sub">Every document carries a bitemporal validity interval (effective_from → effective_to) and lineage ID.</p>
        </div>
        <div className="panel-actions">
          <select className="rt-select" value={filterReg} onChange={e => setFilterReg(e.target.value)}>
            <option value="ALL">All Regulators</option>
            <option value="RBI">RBI</option>
            <option value="SEBI">SEBI</option>
          </select>
          <select className="rt-select" value={filterStatus} onChange={e => setFilterStatus(e.target.value)}>
            <option value="ALL">All Statuses</option>
            <option value="active">Active</option>
            <option value="superseded">Superseded</option>
            <option value="withdrawn">Withdrawn</option>
          </select>
        </div>
      </div>

      {error && <div className="rt-alert">{error}</div>}
      {loading && <p className="panel-muted">Loading corpus…</p>}

      <div className="rt-table-wrap">
        <table className="rt-table">
          <thead>
            <tr>
              <th>Regulator</th>
              <th>Document / Circular</th>
              <th>Lineage</th>
              <th>Valid From</th>
              <th>Valid To</th>
              <th>Status</th>
              <th>Chunks</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map(d => (
              <tr key={d.document_id}>
                <td><span className="reg-pill">{d.regulator}</span></td>
                <td>
                  <div className="td-main">{d.circular_no || d.document_id}</div>
                  <div className="td-sub">{d.title || 'Untitled'}</div>
                </td>
                <td className="mono-cell">{d.lineage_id || d.document_id}</td>
                <td className="mono-cell">
                  {d.effective_from || d.issue_date || '—'}
                  {d.effective_date_inferred && <span className="inferred-tag" title="Inferred from issue date">*</span>}
                </td>
                <td className="mono-cell">{d.effective_to || 'present'}</td>
                <td>
                  <span className={`source-status status--${d.status}`}>
                    {d.status}
                  </span>
                </td>
                <td className="mono-cell">{d.chunk_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
