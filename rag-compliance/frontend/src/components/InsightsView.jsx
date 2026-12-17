/**
 * components/InsightsView.jsx — F5 Analyst layer: usage, quality, latency, calibration chart,
 * regulatory change feed, and CSV export.
 */
import React, { useEffect, useState } from 'react';
import { fetchInsightsSummary, getExportUrl } from '../api/askStream.js';

export function InsightsView() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetchInsightsSummary()
      .then(setData)
      .catch(e => setError(e.message))
      .finally(() => setLoading(false));
  }, []);

  if (loading) return <div className="panel-page"><p className="panel-muted">Loading analytics…</p></div>;
  if (error) return <div className="panel-page"><div className="rt-alert">{error}</div></div>;
  if (!data) return null;

  const { usage, quality, performance, calibration, regulatory_feed } = data;
  const offlineHist = calibration?.offline_calibration?.histogram || [];
  const histRows = offlineHist.length > 0 ? offlineHist : (calibration?.live_histogram || []);

  return (
    <div className="panel-page">
      <div className="panel-toolbar">
        <div>
          <h2 className="panel-title">Insights &amp; Calibration Dashboard</h2>
          <p className="panel-sub">Operational telemetry from query_log, feedback, refusal calibration, and regulatory supersessions.</p>
        </div>
        <div className="panel-actions">
          <a className="btn btn--secondary" href={getExportUrl('query_log')} download>Export Query Log CSV</a>
          <a className="btn btn--secondary" href={getExportUrl('obligations')} download>Export Obligations CSV</a>
          <a className="btn btn--secondary" href={getExportUrl('documents')} download>Export Documents CSV</a>
        </div>
      </div>

      {/* KPI Grid */}
      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">Total Queries</div>
          <div className="kpi-value">{usage.total_queries}</div>
          <div className="kpi-sub">Refusal rate: {(usage.refusal_rate * 100).toFixed(1)}%</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Verified Answers (F4)</div>
          <div className="kpi-value">{quality.verified_answers}</div>
          <div className="kpi-sub">Unverified: {quality.unverified_answers} · Partial: {quality.partial_answers}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Thumbs-Down Rate</div>
          <div className="kpi-value">{(quality.thumbs_down_rate * 100).toFixed(1)}%</div>
          <div className="kpi-sub">{quality.thumbs_up} up / {quality.thumbs_down} down</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Corpus &amp; Lineages</div>
          <div className="kpi-value">{regulatory_feed.corpus.total_docs}</div>
          <div className="kpi-sub">
            {regulatory_feed.corpus.active_docs} active · {regulatory_feed.corpus.superseded_docs} superseded · {regulatory_feed.corpus.total_lineages} lineages
          </div>
        </div>
      </div>

      <div className="insights-grid">
        {/* Latency */}
        <div className="insight-card">
          <h3>Performance Latency (ms)</h3>
          <table className="rt-table">
            <thead>
              <tr><th>Stage</th><th>p50</th><th>p95</th></tr>
            </thead>
            <tbody>
              <tr>
                <td>Retrieval</td>
                <td className="mono-cell">{performance.retrieval_p50_ms ?? '—'}</td>
                <td className="mono-cell">{performance.retrieval_p95_ms ?? '—'}</td>
              </tr>
              <tr>
                <td>First Token (TTFT)</td>
                <td className="mono-cell">{performance.ttft_p50_ms ?? '—'}</td>
                <td className="mono-cell">{performance.ttft_p95_ms ?? '—'}</td>
              </tr>
              <tr>
                <td>Total Response</td>
                <td className="mono-cell">{performance.total_p50_ms ?? '—'}</td>
                <td className="mono-cell">{performance.total_p95_ms ?? '—'}</td>
              </tr>
            </tbody>
          </table>
          <div className="insight-foot">
            Lexical empty rate: <strong>{(usage.lexical_empty_rate * 100).toFixed(1)}%</strong>
          </div>
        </div>

        {/* Calibration Histogram */}
        <div className="insight-card">
          <h3>Refusal Gate Calibration (Threshold: {calibration.threshold})</h3>
          {histRows.length === 0 ? (
            <p className="panel-muted">Run queries or <code>python -m eval.calibrate_threshold</code> to populate the similarity histogram.</p>
          ) : (
            <div className="hist-list">
              {histRows.map((h, i) => {
                const label = h.bucket;
                const a = h.answerable ?? h.answered ?? 0;
                const u = h.unanswerable ?? h.refused ?? 0;
                const maxBar = Math.max(1, a + u);
                return (
                  <div key={i} className="hist-row">
                    <span className="hist-label">{label}</span>
                    <div className="hist-bars">
                      <span className="hist-bar hist-bar--ans" style={{ width: `${Math.min(100, a * 12)}px` }} title={`Answerable: ${a}`} />
                      <span className="hist-bar hist-bar--unans" style={{ width: `${Math.min(100, u * 12)}px` }} title={`Unanswerable: ${u}`} />
                    </div>
                    <span className="hist-count">{a} / {u}</span>
                  </div>
                );
              })}
              <div className="insight-foot">Green: answerable/answered · Red: unanswerable/refused</div>
            </div>
          )}
        </div>

        {/* Mode split & Regulatory Change Feed */}
        <div className="insight-card">
          <h3>Query Mode Split</h3>
          <ul className="simple-list">
            {usage.mode_split.map(m => (
              <li key={m.mode}>
                <span>{m.mode}</span>
                <span className="mono-cell">{m.count}</span>
              </li>
            ))}
          </ul>
          <h3 style={{ marginTop: '1rem' }}>Obligations Extracted</h3>
          <p className="panel-muted">
            {regulatory_feed.obligations.verified_obligations} verified / {regulatory_feed.obligations.total_obligations} total
          </p>
        </div>

        <div className="insight-card">
          <h3>Regulatory Change Feed</h3>
          {regulatory_feed.recent_supersessions.length === 0 ? (
            <p className="panel-muted">No supersession edges detected yet.</p>
          ) : (
            <ul className="simple-list">
              {regulatory_feed.recent_supersessions.map(s => (
                <li key={s.id}>
                  <span>
                    <strong>{s.new_circular_no || s.new_doc_id}</strong> {s.relation}{' '}
                    {s.old_circular_no || s.old_doc_id}
                  </span>
                  <span className="mono-cell">{s.new_effective_from || '—'}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}
