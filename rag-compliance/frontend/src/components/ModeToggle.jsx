/**
 * components/ModeToggle.jsx — Selector for Current, As-Of Date, Historical, and Naive Baseline modes.
 */
import React from 'react';

const MODES = [
  { id: 'current', label: 'Current Rules', icon: '🟢' },
  { id: 'as_of', label: 'As-Of Date', icon: '📅' },
  { id: 'historical', label: 'Historical', icon: '🕐' },
  { id: 'naive', label: 'Naive Baseline', icon: '⚠️' },
];

export function ModeToggle({ mode, onModeChange, asOf, onAsOfChange }) {
  return (
    <div className="mode-controls">
      <div className="mode-toggle" role="group" aria-label="Query mode">
        {MODES.map(m => (
          <button
            key={m.id}
            id={`mode-${m.id}`}
            type="button"
            className={`mode-btn ${mode === m.id ? 'mode-btn--active' : ''}`}
            onClick={() => onModeChange(m.id)}
            aria-pressed={mode === m.id}
          >
            <span className="mode-icon">{m.icon}</span>
            <span className="mode-label">{m.label}</span>
          </button>
        ))}
      </div>

      {mode === 'as_of' && (
        <div className="asof-picker">
          <label htmlFor="as-of-date" className="asof-label">Valid on:</label>
          <input
            id="as-of-date"
            type="date"
            className="asof-input"
            value={asOf || ''}
            onChange={(e) => onAsOfChange(e.target.value)}
          />
        </div>
      )}
    </div>
  );
}
