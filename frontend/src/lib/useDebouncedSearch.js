import { useCallback, useEffect, useState } from "react";

// Debounces `term` and calls `fetchFn(term)` 300ms after it stops
// changing, skipping entirely while `enabled` is false (e.g. the caller
// wants to skip fetching for an empty term). Used by the horse search in
// SimulationSetup. Returns a [results, setResults] pair (like useState) so
// callers can still clear the list immediately on selection, without
// waiting for the next debounce.
//
// A response is dropped if the term changed (or the search was disabled)
// before it arrived, so a slow reply for "ab" can't overwrite the results
// for "abc", and a reply landing after the user picked a horse can't
// re-open the list. While disabled the results are empty.
export function useDebouncedSearch(term, enabled, fetchFn, delay = 300) {
  const [items, setItems] = useState([]);

  useEffect(() => {
    if (!enabled) return;
    let ignore = false;
    const timer = setTimeout(() => {
      fetchFn(term)
        .then((found) => {
          if (!ignore) setItems(found);
        })
        .catch(() => {});
    }, delay);
    return () => {
      ignore = true;
      clearTimeout(timer);
    };
  }, [term, enabled, fetchFn, delay]);

  const setResults = useCallback((next) => setItems(next), []);
  return [enabled ? items : [], setResults];
}
