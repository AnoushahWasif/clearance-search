import { useEffect, useRef, useState } from 'react';
import { api, type Answer, type Passage } from './api';
import { messageOf } from './hooks';
import { Problem } from './parts';

const MAX_QUESTION = 1000;

function Waiting() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((old) => old + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <>
      <p role="status">Reading the files you can open. This can take half a minute.</p>
      {/* Not in the status, or a screen reader would say every second. */}
      <p className="quiet" aria-hidden="true">
        {seconds} s
      </p>
    </>
  );
}

function place(passage: Passage) {
  if (passage.page) return `page ${passage.page}`;
  return passage.heading;
}

function Passages({ passages, active }: { passages: Passage[]; active: number[] }) {
  return (
    <ol className="passages">
      {passages.map((passage, index) => (
        <li
          key={`${passage.document_id}-${passage.ordinal}`}
          id={`passage-${index + 1}`}
          tabIndex={-1}
          className={active.includes(index + 1) ? 'active' : undefined}
        >
          <p className="from">
            <b>{index + 1}</b> {passage.title}
            {place(passage) && <span>{place(passage)}</span>}
          </p>
          <blockquote>{passage.body}</blockquote>
        </li>
      ))}
    </ol>
  );
}

function Result({ answer }: { answer: Answer }) {
  const [active, setActive] = useState<number[]>([]);

  if (answer.status === 'not_found') {
    return (
      <section aria-label="Answer" className="not-found">
        <h2>I couldn&rsquo;t find this in the files you can open.</h2>
        <p>Try other words. If you think a file should cover it, ask an admin whether it is shared with you.</p>
      </section>
    );
  }
  return (
    <div className="result">
      <section aria-label="Answer">
        {answer.status === 'unavailable' ? (
          <>
            <h2>No written answer right now</h2>
            <p>The model isn&rsquo;t available. These are the closest passages from your files.</p>
          </>
        ) : (
          <>
            <ul className="claims">
              {answer.claims.map((claim, index) => (
                <li
                  key={index}
                  onMouseEnter={() => setActive(claim.sources)}
                  onMouseLeave={() => setActive([])}
                >
                  {claim.text}{' '}
                  {claim.sources.map((number) => (
                    <button
                      key={number}
                      type="button"
                      className="source"
                      aria-label={`Show passage ${number}`}
                      onFocus={() => setActive([number])}
                      onClick={() => {
                        setActive([number]);
                        document.getElementById(`passage-${number}`)?.focus();
                      }}
                    >
                      {number}
                    </button>
                  ))}
                </li>
              ))}
            </ul>
            <p className="quiet">Written by an AI model. Check the passages before you rely on it.</p>
          </>
        )}
      </section>
      <section aria-label="Passages">
        <h2>From your files</h2>
        <Passages passages={answer.sources} active={active} />
      </section>
    </div>
  );
}

export function Ask({ isAdmin }: { isAdmin: boolean }) {
  const [question, setQuestion] = useState('');
  const [asked, setAsked] = useState<{ question: string; answer?: Answer; error?: string }>();
  const running = useRef<AbortController>(undefined);
  const waiting = asked && !asked.answer && !asked.error;

  useEffect(() => () => running.current?.abort(), []);

  async function ask(text: string) {
    running.current?.abort();
    const mine = new AbortController();
    running.current = mine;
    setAsked({ question: text });
    try {
      const answer = await api.ask(text, mine.signal);
      if (!mine.signal.aborted) setAsked({ question: text, answer });
    } catch (error) {
      if (!mine.signal.aborted) setAsked({ question: text, error: messageOf(error) });
    }
  }

  return (
    <main>
      <form
        className="ask"
        onSubmit={(event) => {
          event.preventDefault();
          if (question.trim()) void ask(question);
        }}
      >
        <label htmlFor="question">
          <h1>What do you want to know?</h1>
        </label>
        <div>
          <input
            id="question"
            value={question}
            maxLength={MAX_QUESTION}
            autoComplete="off"
            aria-describedby="logged"
            onChange={(event) => setQuestion(event.target.value)}
          />
          {waiting ? (
            <button
              type="button"
              onClick={() => {
                running.current?.abort();
                setAsked(undefined);
              }}
            >
              Stop waiting
            </button>
          ) : (
            <button disabled={!question.trim()}>Ask</button>
          )}
        </div>
        <p id="logged" className="quiet">
          Questions are saved with your name, and {isAdmin ? 'every admin' : 'admins'} can read them.
        </p>
      </form>
      {asked && (
        <div className="asked">
          <p className="question">{asked.question}</p>
          {waiting && <Waiting />}
          <Problem>{asked.error ?? ''}</Problem>
          <div aria-live="polite">{asked.answer && <Result answer={asked.answer} />}</div>
        </div>
      )}
    </main>
  );
}
