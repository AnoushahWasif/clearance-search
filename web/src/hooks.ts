import { useCallback, useEffect, useRef, useState } from 'react';

export const messageOf = (error: unknown) => (error instanceof Error ? error.message : 'Something went wrong.');

/** Loads once, and again on reload(). `load` has to stay the same function between renders. */
export function useLoaded<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState('');
  const latest = useRef(0);

  const reload = useCallback(() => {
    const mine = ++latest.current;
    // A slow older answer must not replace a newer one.
    const ifLatest = (change: () => void) => {
      if (mine === latest.current) change();
    };
    return load().then(
      (fresh) =>
        ifLatest(() => {
          setData(fresh);
          setError('');
        }),
      (problem: unknown) => ifLatest(() => setError(messageOf(problem))),
    );
  }, [load]);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { data, error, reload };
}

/** Runs one change at a time and keeps its error for showing. Resolves to whether it worked. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const run = useCallback(async (change: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    try {
      await change();
      return true;
    } catch (problem) {
      setError(messageOf(problem));
      return false;
    } finally {
      setBusy(false);
    }
  }, []);

  return { busy, error, run };
}
