/**
 * App.jsx — RegTime Root Layout: Ask, What Changed, Corpus & Lineages, Insights, Admin Review.
 */
import React, { useState, useCallback } from 'react';
import { useAsk } from './hooks/useAsk.js';
import { SearchBar } from './components/SearchBar.jsx';
import { AnswerPanel } from './components/AnswerPanel.jsx';
import { SourceList } from './components/SourceList.jsx';
import { ModeToggle } from './components/ModeToggle.jsx';
import { ChangeDiffView } from './components/ChangeDiffView.jsx';
import { CorpusView } from './components/CorpusView.jsx';
import { InsightsView } from './components/InsightsView.jsx';
import { AdminView } from './components/AdminView.jsx';
import './styles/components.css';

const TABS = [
  { id: 'ask', label: 'Ask' },
  { id: 'changes', label: 'What Changed' },
  { id: 'corpus', label: 'Corpus' },
  { id: 'insights', label: 'Insights' },
  { id: 'admin', label: 'Admin Queue' },
];

export default function App() {
  const [activeTab, setActiveTab] = useState('ask');
  const [mode, setMode] = useState('current');
  const [asOf, setAsOf] = useState('2022-04-01');
  const [currentQuestion, setCurrentQuestion] = useState('');
  const [feedbackGiven, setFeedbackGiven] = useState(false);
  const { ask, cancel, feedback, state } = useAsk();

  const handleSubmit = useCallback(
    (question) => {
      setCurrentQuestion(question);
      setFeedbackGiven(false);
      ask(question, { mode, asOf: mode === 'as_of' ? asOf : null });
    },
    [ask, mode, asOf]
  );

  const handleFeedback = useCallback(
    (rating) => {
      if (feedbackGiven) return;
      feedback(rating);
      setFeedbackGiven(true);
    },
    [feedback, feedbackGiven]
  );

  const isActive = state.status === 'loading' || state.status === 'streaming';

  return (
    <div className="app">
      {/* Header */}
      <header className="app-header" role="banner">
        <div className="header-inner">
          <div className="header-brand">
            <div className="brand-logo" aria-hidden="true">
              <svg width="32" height="32" viewBox="0 0 32 32" fill="none">
                <circle cx="16" cy="16" r="14" fill="url(#grad)" />
                <path d="M16 9v7l4 3" stroke="white" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />
                <defs>
                  <linearGradient id="grad" x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse">
                    <stop offset="0%" stopColor="#6366f1" />
                    <stop offset="100%" stopColor="#06b6d4" />
                  </linearGradient>
                </defs>
              </svg>
            </div>
            <div className="brand-text">
              <span className="brand-name">RegTime</span>
              <span className="brand-sub">Point-in-Time Regulatory Intelligence (RBI &amp; SEBI)</span>
            </div>
          </div>

          <nav className="header-nav" aria-label="Primary navigation">
            {TABS.map(t => (
              <button
                key={t.id}
                type="button"
                className={`nav-tab ${activeTab === t.id ? 'nav-tab--active' : ''}`}
                onClick={() => setActiveTab(t.id)}
              >
                {t.label}
              </button>
            ))}
          </nav>
        </div>
      </header>

      {/* Main */}
      <main className="app-main" id="main-content">
        {activeTab === 'ask' && (
          <>
            <section className="search-section" aria-label="Search">
              <div className="search-section-inner">
                <ModeToggle
                  mode={mode}
                  onModeChange={setMode}
                  asOf={asOf}
                  onAsOfChange={setAsOf}
                />
                {currentQuestion && (
                  <div className="current-question" role="status">
                    <span className="current-question-label">Q:</span>
                    <span className="current-question-text">{currentQuestion}</span>
                  </div>
                )}
                <SearchBar
                  onSubmit={handleSubmit}
                  onCancel={cancel}
                  isLoading={isActive}
                  mode={mode}
                  asOf={asOf}
                />
              </div>
            </section>

            {(state.status !== 'idle' || state.sources?.length > 0) && (
              <div className="results-layout">
                <div className="results-answer">
                  <AnswerPanel
                    state={state}
                    onFeedback={feedbackGiven ? null : handleFeedback}
                  />
                  {feedbackGiven && (
                    <div className="feedback-thanks" role="status">
                      ✓ Thank you for your feedback!
                    </div>
                  )}
                </div>
                {state.sources?.length > 0 && (
                  <div className="results-sources">
                    <SourceList sources={state.sources} />
                  </div>
                )}
              </div>
            )}

            {state.status === 'idle' && (
              <div className="results-layout results-layout--idle">
                <div className="results-answer">
                  <AnswerPanel state={state} onSampleClick={handleSubmit} />
                </div>
              </div>
            )}
          </>
        )}

        {activeTab === 'changes' && <ChangeDiffView />}
        {activeTab === 'corpus' && <CorpusView />}
        {activeTab === 'insights' && <InsightsView />}
        {activeTab === 'admin' && <AdminView />}
      </main>

      {/* Footer with research disclaimer */}
      <footer className="app-footer" role="contentinfo">
        <div className="footer-inner">
          <span>RegTime — Bitemporal RAG for RBI &amp; SEBI Circulars</span>
          <span className="footer-sep">·</span>
          <span>Research aid only — not legal advice. Every answer links to source circulars.</span>
        </div>
      </footer>
    </div>
  );
}
