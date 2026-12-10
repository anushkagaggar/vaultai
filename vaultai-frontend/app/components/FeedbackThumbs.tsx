'use client';

import { useEffect, useState } from 'react';
import { ThumbsDown, ThumbsUp } from 'lucide-react';
import { apiFetch } from '../../lib/backend';

type Rating = 'up' | 'down';

/**
 * "Was this helpful?" thumbs for an AI answer (a plan's explanation or an insight).
 *
 * PUT /feedback/{targetType}/{targetId}. Voting again changes the vote. A thumbs down opens an optional one-line
 * comment ("What was wrong?"). The server checks the answer belongs to the user and attaches the vote to the
 * Langfuse trace that produced it; nothing here knows about traces.
 */
export default function FeedbackThumbs({
  targetType,
  targetId,
  compact = false,
}: {
  targetType: 'plan' | 'insight';
  targetId: number | string | null | undefined;
  compact?: boolean;
}) {
  const [rating, setRating] = useState<Rating | null>(null);
  const [comment, setComment] = useState('');
  const [askComment, setAskComment] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const id = targetId === null || targetId === undefined || targetId === '' ? null : Number(targetId);
  const path = id !== null && Number.isFinite(id) ? `/feedback/${targetType}/${id}` : null;

  useEffect(() => {
    if (!path) return;
    let cancelled = false;
    apiFetch(path)
      .then((data) => {
        if (cancelled || !data) return;
        setRating(data.rating ?? null);
        setComment(data.comment ?? '');
      })
      .catch(() => {});                     // no vote shown is fine; voting still works
    return () => {
      cancelled = true;
    };
  }, [path]);

  if (!path) return null;

  async function send(next: Rating, withComment?: string) {
    if (!path || busy) return;
    setBusy(true);
    setNote(null);
    const previous = rating;
    setRating(next);                         // optimistic
    try {
      await apiFetch(path, {
        method: 'PUT',
        body: JSON.stringify({ rating: next, comment: withComment?.trim() || null }),
      });
      setNote(withComment ? 'Thanks, noted.' : 'Thanks for the feedback.');
      setAskComment(next === 'down' && withComment === undefined);
    } catch {
      setRating(previous);
      setNote('Could not save your feedback. Try again.');
    } finally {
      setBusy(false);
    }
  }

  const size = compact ? 13 : 15;
  const button = (value: Rating) => {
    const active = rating === value;
    const color = value === 'up' ? '#22C55E' : '#F87171';
    const Icon = value === 'up' ? ThumbsUp : ThumbsDown;
    return (
      <button
        type="button"
        onClick={() => send(value)}
        disabled={busy}
        aria-pressed={active}
        aria-label={value === 'up' ? 'Helpful' : 'Not helpful'}
        title={value === 'up' ? 'Helpful' : 'Not helpful'}
        style={{
          display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
          width: compact ? 26 : 30, height: compact ? 26 : 30, borderRadius: 8,
          border: `1px solid ${active ? color : '#2E3248'}`,
          background: active ? `${color}1F` : 'transparent',
          color: active ? color : '#64748B', cursor: busy ? 'wait' : 'pointer',
        }}
      >
        <Icon size={size} />
      </button>
    );
  };

  return (
    <div style={{ marginTop: compact ? 8 : 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ fontSize: compact ? 11 : 12, color: '#64748B' }}>Was this helpful?</span>
        {button('up')}
        {button('down')}
        {note && <span style={{ fontSize: 11, color: '#64748B' }}>{note}</span>}
      </div>
      {askComment && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            send('down', comment);
          }}
          style={{ display: 'flex', gap: 8, marginTop: 8 }}
        >
          <input
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            maxLength={500}
            placeholder="What was wrong? (optional)"
            style={{
              flex: 1, background: '#0F1219', border: '1px solid #2E3248', borderRadius: 8,
              padding: '6px 10px', fontSize: 12, color: '#E2E8F0',
            }}
          />
          <button
            type="submit"
            disabled={busy}
            style={{
              background: '#6366F1', color: 'white', border: 'none', borderRadius: 8,
              padding: '6px 12px', fontSize: 12, fontWeight: 600, cursor: 'pointer',
            }}
          >
            Send
          </button>
        </form>
      )}
    </div>
  );
}
