/**
 * components/AdminView.jsx — F3 Human-in-the-Loop review queue for obligations & supersessions.
 */
import React, { useEffect, useState } from 'react';
import {
  fetchObligations,
  fetchSupersessions,
  verifyObligation,
  verifySupersession,
} from '../api/askStream.js';

export function AdminView() {
  const [obligations, setObligations] = useState([]);
  const [supersessions, setSupersessions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const loadAll = async () => {
    setLoading(true);
    try {
      const [obRes, supRes] = await Promise.all([
        fetchObligations(),
        fetchSupersessions(),
      ]);
      setObligations(obRes.obligations || []);
      setSupersessions(supRes.supersessions || []);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const toggleOb = async (id, nextVal) => {
    await verifyObligation(id, nextVal);
    setObligations(prev => prev.map(o => (o.id === id ? { ...o, verified: nextVal } : o)));
  };

  const toggleSup = async (id, nextVal) => {
    await verifySupersession(id, nextVal);
    setSupersessions(prev => prev.map(s => (s.id === id ? { ...s, verified: nextVal } : s)));
  };

  return (
    <div className="panel-page">
      <div className="panel-toolbar">
        <div>
          <h2 className="panel-title">Admin Verification Queue</h2>
          <p className="panel-sub">Human-in-the-loop verification for extracted regulatory obligations (F3) and supersession links.</p>
        </div>
      </div>

      {error && <div className="rt-alert">{error}</div>}
      {loading && <p className="panel-muted">Loading review queues…</p>}

      <h3 className="section-heading">Supersession Links ({supersessions.length})</h3>
      <div className="rt-table-wrap">
        <table className="rt-table">
          <thead>
            <tr>
              <th>New Document</th>
              <th>Relation</th>
              <th>Old Document</th>
              <th>Evidence</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {supersessions.length === 0 ? (
              <tr><td colSpan="5" className="panel-muted">No supersession edges in database.</td></tr>
            ) : supersessions.map(s => (
              <tr key={s.id}>
                <td className="mono-cell">{s.new_circular_no || s.new_doc_id}</td>
                <td>{s.relation}</td>
                <td className="mono-cell">{s.old_circular_no || s.old_doc_id}</td>
                <td className="td-sub">{s.evidence_text}</td>
                <td>
                  <button
                    type="button"
                    className={`btn btn--sm ${s.verified ? 'btn--verified' : 'btn--primary'}`}
                    onClick={() => toggleSup(s.id, !s.verified)}
                  >
                    {s.verified ? '✓ Verified' : 'Mark Verified'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h3 className="section-heading" style={{ marginTop: '2rem' }}>
        Extracted Obligations ({obligations.length})
      </h3>
      <div className="rt-table-wrap">
        <table className="rt-table">
          <thead>
            <tr>
              <th>Document</th>
              <th>Kind</th>
              <th>Subject</th>
              <th>Value (verbatim)</th>
              <th>Effective From</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {obligations.length === 0 ? (
              <tr>
                <td colSpan="6" className="panel-muted">
                  No obligations extracted yet. Run <code>python -m ingest.extract_obligations</code>.
                </td>
              </tr>
            ) : obligations.map(o => (
              <tr key={o.id}>
                <td className="mono-cell">{o.circular_no || o.doc_id}</td>
                <td><span className="reg-pill">{o.kind}</span></td>
                <td>{o.subject}</td>
                <td className="mono-cell">{o.value_text}</td>
                <td className="mono-cell">{o.effective_from || '—'}</td>
                <td>
                  <button
                    type="button"
                    className={`btn btn--sm ${o.verified ? 'btn--verified' : 'btn--primary'}`}
                    onClick={() => toggleOb(o.id, !o.verified)}
                  >
                    {o.verified ? '✓ Verified' : 'Verify'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
