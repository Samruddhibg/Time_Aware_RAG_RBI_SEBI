/**
 * components/AnswerPanel.jsx — Streaming answer with clickable citations,
 * F4 figure verification badge, timing bar, and feedback buttons.
 */
import React, { useEffect, useRef } from 'react';

function VerificationBadge({ verification }) {
  if (!verification || verification.status === 'not_checked') return null;
  const map = {
    verified: { cls: 'verif--ok', icon: '✓', label: 'All figures verified against sources' },
    partially_verified: {
      cls: 'verif--warn',
      icon: '⚠',
      label: `Partially verified (${(verification.unverified || []).join(', ')})`,
    },
    unverified: {
      cls: 'verif--bad',
      icon: '✗',
      label: `Unverified figure(s): ${(verification.unverified || []).join(', ')}`,
    },
  };
  const cfg = map[verification.status] || map.verified;
  return (
    <div className={`verif-badge ${cfg.cls}`} role="status">
      <span>{cfg.icon}</span>
      <span>{cfg.label}</span>
    </div>
  );
}

function ParsedAnswer({ text }) {
  const parts = text.split(/(\[\d+\])/g);
  const jumpToSource = (idx) => {
    const el = document.getElementById(`source-${idx}`);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      el.classList.add('source-card--highlight');
      setTimeout(() => el.classList.remove('source-card--highlight'), 1500);
    }
  };

  return (
    <div className="answer-text" role="region" aria-label="Answer">
      {parts.map((part, i) => {
        if (/^\[\d+\]$/.test(part)) {
          const num = part.slice(1, -1);
          return (
            <button
              key={i}
              type="button"
              className="citation-ref"
              title={`Jump to Source ${num}`}
              onClick={() => jumpToSource(num)}
            >
              {part}
            </button>
          );
        }
        return <span key={i}>{part}</span>;
      })}
    </div>
  );
}

function TimingBar({ timings, mode, asOf }) {
  if (!timings) return null;
  return (
    <div className="timing-bar" role="status" aria-label="Performance timings">
      <span className="timing-item">
        <span className="timing-label">Mode</span>
        <span className="timing-value">{mode}{asOf ? ` (${asOf})` : ''}</span>
      </span>
      <span className="timing-item">
        <span className="timing-label">Retrieval</span>
        <span className="timing-value">{timings.retrieval_ms}ms</span>
      </span>
      {timings.ttft_ms != null && (
        <span className="timing-item">
          <span className="timing-label">First token</span>
          <span className="timing-value">{timings.ttft_ms}ms</span>
        </span>
      )}
      <span className="timing-item">
        <span className="timing-label">Total</span>
        <span className="timing-value">{timings.total_ms}ms</span>
      </span>
    </div>
  );
}

export function AnswerPanel({ state, onFeedback, onSampleClick }) {
  const { status, answer, refused, timings, verification, mode, asOf, error } = state;
  const cursorRef = useRef(null);

  useEffect(() => {
    if (status === 'streaming' && cursorRef.current) {
      cursorRef.current.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }, [answer, status]);

  if (status === 'idle') {
    const samples = [
      'What is the KYC cash transaction limit?',
      'What was the equity settlement cycle in 2019?',
      'What changed in RBI KYC rules?',
      'What is the IRDAI guideline for bancassurance?',
    ];
    return (
      <div className="answer-panel answer-panel--empty">
        <div className="answer-empty-icon">⚖️</div>
        <h2 className="answer-empty-title">RegTime — Point-in-Time Regulatory Intelligence</h2>
        <p className="answer-empty-subtitle">
          Ask what an RBI or SEBI rule is today, what it was on any past date, or what
          changed between versions. Every answer is cited and checked for numeric faithfulness.
        </p>
        <div className="answer-chips">
          {samples.map(chip => (
            <button
              key={chip}
              type="button"
              className="answer-chip answer-chip--btn"
              onClick={() => onSampleClick?.(chip)}
            >
              {chip}
            </button>
          ))}
        </div>
      </div>
    );
  }

  if (status === 'loading') {
    return (
      <div className="answer-panel answer-panel--loading" role="status" aria-live="polite">
        <div className="pulse-loader">
          <span /><span /><span />
        </div>
        <p>Searching bitemporal regulatory index…</p>
      </div>
    );
  }

  if (status === 'error') {
    return (
      <div className="answer-panel answer-panel--error" role="alert">
        <div className="error-icon">⚠️</div>
        <h3>Connection Error</h3>
        <p>{error}</p>
        <p className="error-hint">Make sure the backend is running at <code>/api</code>.</p>
      </div>
    );
  }

  return (
    <div className={`answer-panel ${refused ? 'answer-panel--refused' : ''}`}>
      {refused && (
        <div className="refusal-badge" role="alert">
          <span>🚫</span>
          <span>Refusal gate triggered — insufficient grounded evidence in corpus.</span>
        </div>
      )}

      {!refused && status === 'done' && (
        <VerificationBadge verification={verification} />
      )}

      <div className="answer-body">
        <ParsedAnswer text={answer} />
        {status === 'streaming' && (
          <span ref={cursorRef} className="streaming-cursor" aria-hidden="true">▋</span>
        )}
      </div>

      {status === 'done' && (
        <>
          <TimingBar timings={timings} mode={mode} asOf={asOf} />
          {!refused && onFeedback && (
            <div className="feedback-bar">
              <span className="feedback-label">Was this helpful?</span>
              <button
                id="feedback-up"
                type="button"
                className="feedback-btn feedback-btn--up"
                onClick={() => onFeedback(1)}
                aria-label="Thumbs up"
              >
                👍
              </button>
              <button
                id="feedback-down"
                type="button"
                className="feedback-btn feedback-btn--down"
                onClick={() => onFeedback(-1)}
                aria-label="Thumbs down"
              >
                👎
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
