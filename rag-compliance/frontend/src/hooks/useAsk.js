/**
 * hooks/useAsk.js — Streaming state management hook for RegTime.
 */
import { useState, useRef, useCallback } from 'react';
import { askStream, submitFeedback } from '../api/askStream.js';

const INITIAL_STATE = {
  status: 'idle',        // 'idle' | 'loading' | 'streaming' | 'done' | 'error'
  tokens: [],
  answer: '',
  sources: [],
  queryId: null,
  refused: false,
  mode: 'current',
  asOf: null,
  verification: null,
  timings: null,
  error: null,
};

export function useAsk() {
  const [state, setState] = useState(INITIAL_STATE);
  const controllerRef = useRef(null);

  const cancel = useCallback(() => {
    if (controllerRef.current) {
      controllerRef.current.abort();
      controllerRef.current = null;
    }
    setState(prev => ({ ...prev, status: 'done' }));
  }, []);

  const ask = useCallback(async (question, { mode = 'current', asOf = null } = {}) => {
    if (controllerRef.current) controllerRef.current.abort();
    const controller = new AbortController();
    controllerRef.current = controller;

    setState({
      ...INITIAL_STATE,
      status: 'loading',
      mode,
      asOf,
    });

    try {
      const tokens = [];
      let finalAnswer = null;
      let sources = [];
      let verification = null;

      for await (const event of askStream({
        question,
        historical: mode === 'historical',
        mode,
        asOf,
        controller,
      })) {
        if (controller.signal.aborted) break;

        switch (event.type) {
          case 'sources':
            sources = event.data;
            setState(prev => ({
              ...prev,
              status: 'streaming',
              sources,
            }));
            break;

          case 'token':
            tokens.push(event.data);
            setState(prev => ({
              ...prev,
              status: 'streaming',
              tokens: [...tokens],
              answer: tokens.join(''),
            }));
            break;

          case 'replace':
            finalAnswer = event.data;
            setState(prev => ({
              ...prev,
              answer: finalAnswer,
            }));
            break;

          case 'verification':
            verification = event.data;
            setState(prev => ({
              ...prev,
              verification,
            }));
            break;

          case 'done':
            setState(prev => ({
              ...prev,
              status: 'done',
              queryId: event.data.query_id,
              refused: event.data.refused,
              mode: event.data.mode || mode,
              asOf: event.data.as_of || asOf,
              verification: verification || {
                status: event.data.verification_status || 'not_checked',
                unverified: event.data.unverified_figures || [],
              },
              timings: {
                retrieval_ms: event.data.retrieval_ms,
                ttft_ms: event.data.ttft_ms,
                total_ms: event.data.total_ms,
              },
              answer: finalAnswer !== null ? finalAnswer : tokens.join(''),
            }));
            break;

          case 'error':
            throw new Error(event.data);
        }
      }
    } catch (err) {
      if (err.name === 'AbortError') return;
      setState(prev => ({
        ...prev,
        status: 'error',
        error: err.message,
      }));
    } finally {
      controllerRef.current = null;
    }
  }, []);

  const feedback = useCallback(async (rating, comment = null) => {
    if (!state.queryId) return;
    try {
      await submitFeedback({ queryId: state.queryId, rating, comment });
    } catch (e) {
      console.error('Feedback error:', e);
    }
  }, [state.queryId]);

  return { ask, cancel, feedback, state };
}
